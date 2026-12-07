"""Short-lived invitations are single-use and never stored as bearer secrets."""
from __future__ import annotations

import concurrent.futures
import socket
import threading
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import select

from pga.db.models import MeshInvitation, PermissionPolicy, User
from pga.mesh import pairing
from pga.mesh import setup
from pga.mesh.files import Files
from tests.test_mesh import node, serving


ALPHA = "https://alpha.example-tailnet.ts.net"
BETA = "https://beta.example-tailnet.ts.net"
GAMMA = "https://gamma.example-tailnet.ts.net"


def issue(hub, origin=ALPHA):
    with hub.factory.begin() as session:
        return pairing.issue(session, hub.cfg, origin)


def test_issue_decode_and_only_store_digest(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        remote, secret = pairing.decode(code, BETA)

        assert remote == ALPHA
        assert len(secret) == 43
        with hub.factory() as session:
            row = session.scalar(select(MeshInvitation))
            assert row.digest == pairing.digest(secret)
            assert secret not in row.digest
            assert row.origin == ALPHA
            assert row.peer_url is None


@pytest.mark.parametrize("origin", [
    "http://alpha.example-tailnet.ts.net",
    "https://alpha.other-tailnet.ts.net",
    "https://alpha.example-tailnet.ts.net/path",
    "https://user@alpha.example-tailnet.ts.net",
    "https://alpha.example-tailnet.ts.net#fragment",
])
def test_decode_rejects_non_private_or_malformed_origin(tmp_path, origin):
    with node(tmp_path, "alpha"):
        with pytest.raises(ValueError):
            pairing.decode(origin + "#pga1." + "x" * 43, BETA)


def test_invitation_is_bound_to_one_device_but_ack_retry_is_idempotent(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        _, secret = pairing.decode(code, BETA)
        claim = "a" * 43

        with hub.factory.begin() as session:
            result = pairing.redeem(session, hub.cfg, secret, claim, BETA)
        assert result == {"protocol": 1, "node": "alpha", "mesh_token": hub.cfg.mesh_token}

        # A client can safely retry if the server committed but its HTTP reply was lost.
        with hub.factory.begin() as session:
            assert pairing.redeem(session, hub.cfg, secret, claim, BETA) == result

        with hub.factory() as session:
            assert pairing.paired_urls(session, hub.cfg.node_id) == [BETA]
            row = session.scalar(select(MeshInvitation))
            assert row.claimant == pairing.digest(claim)

        with hub.factory.begin() as session, pytest.raises(ValueError, match="其他设备使用"):
            pairing.redeem(session, hub.cfg, secret, "b" * 43, GAMMA)


def test_concurrent_claims_allow_only_one_device(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        _, secret = pairing.decode(code, BETA)
        barrier = threading.Barrier(2)

        def redeem(secret_value, claim, peer_url):
            barrier.wait(timeout=5)
            try:
                with hub.factory.begin() as session:
                    return pairing.redeem(session, hub.cfg, secret_value, claim, peer_url)
            except ValueError:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda values: redeem(*values), [
                (secret, "a" * 43, BETA), (secret, "b" * 43, GAMMA),
            ]))

        assert sum(result is not None for result in results) == 1
        with hub.factory() as session:
            row = session.scalar(select(MeshInvitation))
            assert row.peer_url in (BETA, GAMMA)


def test_expired_invitation_cannot_be_redeemed(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        _, secret = pairing.decode(code, BETA)
        with hub.factory.begin() as session:
            row = session.scalar(select(MeshInvitation))
            row.expires = pairing.utcnow() - timedelta(seconds=1)

        with hub.factory.begin() as session, pytest.raises(ValueError, match="过期"):
            pairing.redeem(session, hub.cfg, secret, "a" * 43, BETA)


def test_peer_must_be_on_same_tailnet_and_use_different_machine(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        _, secret = pairing.decode(code, BETA)
        for own_url in (ALPHA, "https://beta.other-tailnet.ts.net"):
            with pytest.raises(ValueError):
                pairing.decode(code, own_url)
        with hub.factory.begin() as session, pytest.raises(ValueError):
            pairing.redeem(session, hub.cfg, secret, "a" * 43,
                           "https://alpha.example-tailnet.ts.net")


def test_pair_api_commits_membership_and_prevents_caching_token(tmp_path):
    with node(tmp_path, "alpha") as hub:
        code = issue(hub)
        _, secret = pairing.decode(code, BETA)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        with serving(hub, sock) as url:
            response = httpx.post(url + "/v1/mesh/pair", json={
                "code": secret, "claim": "a" * 43, "url": BETA,
            }, trust_env=False)

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["mesh_token"] == hub.cfg.mesh_token
        with hub.factory() as session:
            assert pairing.paired_urls(session, hub.cfg.node_id) == [BETA]


def test_join_retries_after_lost_ack_using_same_claim(tmp_path, monkeypatch):
    with node(tmp_path, "alpha") as issuer, node(tmp_path, "beta") as joiner:
        code = issue(issuer)
        config_file = tmp_path / "beta" / "mesh.yaml"
        config_file.parent.mkdir()
        monkeypatch.setattr(setup, "config_path", lambda: config_file)
        monkeypatch.setattr(setup, "get_sessionmaker", lambda: joiner.factory)
        monkeypatch.setattr(setup, "Files", lambda: Files(tmp_path / "empty-files"))

        class Response:
            status_code = 200

            def __init__(self, body):
                self.body = body

            def json(self):
                return self.body

            def raise_for_status(self):
                return None

        calls = []

        class Client:

            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def post(self, url, json):
                calls.append(json["claim"])
                with issuer.factory.begin() as session:
                    body = pairing.redeem(
                        session, issuer.cfg, json["code"], json["claim"], json["url"]
                    )
                if len(calls) == 1:
                    raise httpx.ReadTimeout("simulated lost HTTP response")
                return Response(body)

        attempt = config_file.with_name(".mesh.yaml.join")
        with patch("pga.mesh.setup.httpx.Client", Client):
            with pytest.raises(httpx.ReadTimeout):
                setup.join(code, BETA)
            saved_claim = attempt.read_text()
            cfg = setup.join(code, BETA)

        assert not attempt.exists()
        assert config_file.exists()
        assert cfg.mesh_token == issuer.cfg.mesh_token
        assert cfg.peers[0].normalized_url() == ALPHA
        with issuer.factory() as session:
            row = session.scalar(select(MeshInvitation))
            assert row.claimant == pairing.digest(saved_claim)
            assert row.peer_url == BETA


def test_join_refuses_existing_user_without_creating_config(tmp_path, monkeypatch):
    with node(tmp_path, "alpha") as issuer, node(tmp_path, "beta") as joiner:
        code = issue(issuer)
        with joiner.factory.begin() as session:
            user = User(permission_policy=PermissionPolicy(rules={}))
            session.add(user)

        config_file = tmp_path / "beta" / "mesh.yaml"
        config_file.parent.mkdir()
        monkeypatch.setattr(setup, "config_path", lambda: config_file)
        monkeypatch.setattr(setup, "get_sessionmaker", lambda: joiner.factory)
        monkeypatch.setattr(setup, "Files", lambda: Files(tmp_path / "empty-files"))

        with pytest.raises(ValueError, match="空数据库"):
            setup.join(code, BETA)
        assert not config_file.exists()


def test_invite_api_requires_valid_origin(tmp_path):
    with node(tmp_path, "alpha") as hub:
        with pytest.raises(ValueError):
            with hub.factory.begin() as session:
                pairing.issue(session, hub.cfg, "http://alpha.example-tailnet.ts.net")
