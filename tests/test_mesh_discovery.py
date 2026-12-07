"""Authenticated address discovery for one-click tailnet meshes."""
import asyncio
import hashlib
import hmac
import json
from types import SimpleNamespace

from pga.db.models import MeshPeerState
from pga.mesh.config import MeshConfig, PeerConfig
from pga.mesh.hub import MeshHub, events
from pga.mesh import setup
from tests.test_mesh import node


def test_learn_members_only_from_same_tailnet(tmp_path):
    with node(tmp_path, "alpha") as hub:
        hub.cfg.public_url = "https://alpha.example.ts.net"
        followed = []
        hub.follow = followed.append
        hub.learn_members("https://beta.example.ts.net", [
            "https://gamma.example.ts.net",
            "https://gamma.example.ts.net",
            "https://attacker.other.ts.net",
            "http://gamma.example.ts.net",
            "https://alpha.example.ts.net",
            "https://alpha.example.ts.net:8443",
            "https://gamma.example.ts.net/path",
            12,
        ])
        assert followed == ["https://gamma.example.ts.net"]


def test_legacy_manual_mesh_does_not_gossip(tmp_path):
    with node(tmp_path, "alpha") as hub:
        followed = []
        hub.follow = followed.append
        hub.learn_members("https://beta.example.ts.net", ["https://gamma.example.ts.net"])
        assert followed == []


def test_pull_learns_addresses_from_authenticated_peer(tmp_path):
    with node(tmp_path, "alpha") as hub:
        hub.cfg.public_url = "https://alpha.example.ts.net"
        hub.initialize()
        hub.trusted_urls.add("https://beta.example.ts.net")
        followed = []
        hub.follow = followed.append

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"protocol": 1, "node": "beta", "head": 0, "events": [], "members": [
                    "https://gamma.example.ts.net", "https://outside.example.org"]}

        class Client:
            async def get(self, *args, **kwargs):
                return Response()

        hub.client = Client()
        asyncio.run(hub.pull("https://beta.example.ts.net"))
        assert followed == ["https://gamma.example.ts.net"]
        with hub.factory() as session:
            state = session.get(MeshPeerState, "beta")
            assert state.peer_url == "https://beta.example.ts.net"


def test_config_accepts_legacy_and_validates_public_origin():
    assert MeshConfig(enabled=True).public_url is None
    assert MeshConfig(public_url="https://mac.example.ts.net").public_url == "https://mac.example.ts.net"
    for origin in ("http://mac.example.ts.net", "https://mac.example.ts.net/path",
                   "https://mac.example.org", "https://user@mac.example.ts.net"):
        try:
            MeshConfig(public_url=origin)
        except ValueError:
            continue
        raise AssertionError(f"accepted invalid public origin: {origin}")


def test_advertised_peer_must_prove_key_before_events_credentials(tmp_path):
    with node(tmp_path, "alpha") as hub:
        hub.cfg.public_url = "https://alpha.example.ts.net"
        hub.initialize()
        calls = []

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"protocol": 1, "node": "gamma", "origin": "https://gamma.example.ts.net",
                        "nonce": calls[-1][1]["params"]["nonce"], "proof": "invalid"}

        class Client:
            async def get(self, url, **kwargs):
                calls.append((url, kwargs))
                return Response()

        hub.client = Client()
        try:
            asyncio.run(hub.pull("https://gamma.example.ts.net"))
        except ValueError as exc:
            assert "matching mesh key" in str(exc)
        else:
            raise AssertionError("accepted an invalid peer proof")
        assert len(calls) == 1
        assert calls[0][0].endswith("/v1/mesh/prove")
        assert "headers" not in calls[0][1]


def test_verified_advertised_peer_receives_token_and_identity_is_bound(tmp_path):
    with node(tmp_path, "alpha") as hub:
        hub.cfg.public_url = "https://alpha.example.ts.net"
        hub.initialize()
        calls = []

        class JsonResponse:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        class Client:
            async def get(self, url, **kwargs):
                calls.append((url, kwargs))
                if url.endswith("/prove"):
                    nonce = kwargs["params"]["nonce"]
                    origin = "https://gamma.example.ts.net"
                    node = "gamma"
                    message = f"pga-mesh-proof-v1\n{nonce}\n{node}\n{origin}".encode()
                    proof = hmac.new(hub.cfg.mesh_token.encode(), message, hashlib.sha256).hexdigest()
                    return JsonResponse({"protocol": 1, "node": node, "origin": origin,
                                         "nonce": nonce, "proof": proof})
                return JsonResponse({"protocol": 1, "node": "gamma", "head": 0,
                                     "events": [], "members": []})

        hub.client = Client()
        asyncio.run(hub.pull("https://gamma.example.ts.net"))
        assert calls[1][0].endswith("/v1/mesh/events")
        assert calls[1][1]["headers"]["X-PGA-Mesh-Token"] == hub.cfg.mesh_token


def test_restart_restores_known_peers_and_disabled_peer_is_not_advertised(tmp_path):
    with node(tmp_path, "alpha") as hub:
        hub.cfg.public_url = "https://alpha.example.ts.net"
        hub.cfg.peers = [PeerConfig(url="https://disabled.example.ts.net", enabled=False)]
        hub.initialize()
        with hub.factory.begin() as session:
            session.add_all([
                MeshPeerState(peer_node_id="beta", peer_url="https://beta.example.ts.net"),
                MeshPeerState(peer_node_id="disabled", peer_url="https://disabled.example.ts.net"),
            ])
        restored = []
        hub.follow = restored.append

        async def no_loop(key, fn):
            return None

        hub.loop = no_loop
        asyncio.run(hub.start())
        assert restored == ["https://beta.example.ts.net"]
        with hub.factory.begin() as session:
            session.add(MeshPeerState(peer_node_id="gamma", peer_url="https://gamma.example.ts.net"))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mesh=hub)), headers={})
        payload = json.loads(events(request, x_pga_mesh_token=hub.cfg.mesh_token).body)
        assert payload["members"] == ["https://alpha.example.ts.net", "https://beta.example.ts.net",
                                      "https://gamma.example.ts.net"]
        asyncio.run(hub.close())


def test_new_primary_keeps_background_scheduler_enabled(tmp_path, monkeypatch):
    with node(tmp_path, "alpha") as hub:
        path = tmp_path / "mesh.yaml"
        monkeypatch.setenv("PGA_MESH_FILE", str(path))
        monkeypatch.setattr(setup, "get_sessionmaker", lambda: hub.factory)
        cfg = setup.initialize("https://alpha.example.ts.net")
        assert cfg.background_worker is True
        assert setup.load_mesh_config().background_worker is True


def test_existing_node_cannot_be_rebound_to_another_tailnet(tmp_path, monkeypatch):
    with node(tmp_path, "alpha") as hub:
        path = tmp_path / "mesh.yaml"
        monkeypatch.setenv("PGA_MESH_FILE", str(path))
        monkeypatch.setattr(setup, "get_sessionmaker", lambda: hub.factory)
        original = MeshConfig(enabled=True, public_url="https://alpha.example.ts.net", background_worker=False)
        setup.save(path, original, new=True)
        try:
            setup.initialize("https://alpha.other.ts.net")
        except ValueError as exc:
            assert "另一个 Tailscale 网络" in str(exc)
        else:
            raise AssertionError("allowed rebinding an enrolled node to another tailnet")
        assert setup.load_mesh_config().public_url == original.public_url
        assert setup.load_mesh_config().background_worker is False
