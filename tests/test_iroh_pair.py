"""Key-bound iroh invitations, persistent peer roles and crash-safe enrollment."""
import asyncio
import base64
from pathlib import Path

import pytest

from pga.mesh import iroh_pair
from pga.mesh.config import MeshConfig, config_path as legacy_path
from pga.mesh.__main__ import save as save_legacy

ISSUER = "a" * 64
CLAIMANT = "b" * 64
SECRET = bytes(range(32))
TOKEN = "t" * 43
TICKET = "endpoint-ticket-for-issuer"


def configured(endpoint_id=ISSUER, *, node_id="node-primary", name="Primary"):
    return iroh_pair.create_config(node_id=node_id, node_name=name, endpoint_id=endpoint_id,
                                   endpoint_secret_key=SECRET)


def test_invite_encoding_expiry_and_single_role(tmp_path):
    cfg = configured()
    code = iroh_pair.issue(cfg, TICKET, now=100)
    iroh_pair.save(cfg, tmp_path / "mesh.iroh.yaml", create=True)
    parsed = iroh_pair.parse_invitation(code, now=101)
    assert parsed.role == "sync"
    assert parsed.expires_at == 100 + 900
    with pytest.raises(ValueError, match="expired"):
        iroh_pair.parse_invitation(code, now=1000)
    with pytest.raises(ValueError, match="invalid"):
        iroh_pair.parse_invitation(code[:-1] + "!", now=101)
    with pytest.raises(ValueError, match="HTTPS"):
        cfg.relay_urls = ["http://relay.invalid"]
        cfg.model_validate(cfg.model_dump())


def test_authenticated_key_claim_is_one_device_and_idempotent_retry():
    cfg = configured()
    code = iroh_pair.issue(cfg, TICKET, now=100)
    request = {"invite": code, "claimant_endpoint_id": CLAIMANT,
               "claimant_node_id": "node-b", "claimant_node_name": "July"}
    peer, reply = iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                                   claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                                   claimant_node_name="July", claimant_ticket="ticket-b",
                                   mesh_token=TOKEN, now=101)
    assert peer.role == "sync"
    assert reply["mesh_token"] == TOKEN
    peer2, reply2 = iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                                     claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                                     claimant_node_name="July", claimant_ticket="ticket-b",
                                     mesh_token=TOKEN, now=102)
    assert peer2 == peer and reply2 == reply
    with pytest.raises(ValueError, match="authenticated"):
        iroh_pair.redeem(cfg, code, authenticated_remote_id="c" * 64,
                         claimant_endpoint_id=CLAIMANT, claimant_node_id="node-c",
                         claimant_node_name="intruder", mesh_token=TOKEN, now=102)
    with pytest.raises(ValueError, match="another device"):
        iroh_pair.redeem(cfg, code, authenticated_remote_id="c" * 64,
                         claimant_endpoint_id="c" * 64, claimant_node_id="node-c",
                         claimant_node_name="intruder", mesh_token=TOKEN, now=102)


def test_mobile_pairing_never_receives_mesh_token():
    cfg = configured()
    code = iroh_pair.issue(cfg, TICKET, "mobile", now=200)
    peer, reply = iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                                   claimant_endpoint_id=CLAIMANT, claimant_node_id="phone",
                                   claimant_node_name="iPhone", mesh_token=None, now=201)
    assert peer.role == "mobile"
    assert "mesh_token" not in reply
    with pytest.raises(ValueError, match="needs a valid"):
        code2 = iroh_pair.issue(cfg, TICKET, "sync", now=200)
        iroh_pair.redeem(cfg, code2, authenticated_remote_id="c" * 64,
                         claimant_endpoint_id="c" * 64, claimant_node_id="other",
                         claimant_node_name="other", now=201)


def test_save_is_private_reloadable_atomic_and_lock_edit(tmp_path):
    path = tmp_path / "secure" / "mesh.iroh.yaml"
    cfg = configured()
    code = iroh_pair.issue(cfg, TICKET, now=300)
    iroh_pair.save(cfg, path, create=True)
    assert path.stat().st_mode & 0o777 == 0o600
    loaded = iroh_pair.load(path)
    assert loaded.endpoint_secret_key_b64 == base64.urlsafe_b64encode(SECRET).decode().rstrip("=")
    with iroh_pair.edit(path) as editable:
        iroh_pair.redeem(editable, code, authenticated_remote_id=CLAIMANT,
                         claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                         claimant_node_name="July", mesh_token=TOKEN, now=301)
    assert iroh_pair.authorized_peer(iroh_pair.load(path), CLAIMANT, role="sync").node_id == "node-b"
    saved = iroh_pair.load(path)
    assert iroh_pair.revoke(saved, CLAIMANT)
    iroh_pair.save(saved, path)
    assert not iroh_pair.revoke(iroh_pair.load(path), CLAIMANT)


def test_mobile_enrollment_skips_pga_database_and_never_creates_legacy_mesh(tmp_path, monkeypatch):
    from pga.mesh import iroh_transport
    monkeypatch.setattr(iroh_transport, "ticket_id", lambda ticket: ISSUER if ticket == TICKET else CLAIMANT)
    issuer = configured()
    code = iroh_pair.issue(issuer, TICKET, "mobile", now=500)
    monkeypatch.setenv("PGA_MESH_FILE", str(tmp_path / "no-mesh.yaml"))
    assert iroh_pair.fresh_node_guard(mobile_only=True) is None
    async def request(ticket, payload):
        assert ticket == TICKET
        assert payload["claimant_endpoint_id"] == CLAIMANT
        assert payload["claimant_mesh_proof"] is None
        return ({"version": 1, "role": "mobile", "node_id": "node-primary",
                 "endpoint_id": ISSUER, "issuer_ticket": TICKET,
                 "ticket": TICKET, "node_name": "Primary"}, ISSUER)
    path = tmp_path / "phone.yaml"
    cfg = asyncio.run(iroh_pair.join_node(code, endpoint_id=CLAIMANT, endpoint_secret_key=SECRET,
                                          request_pair=request, path=path, mobile_only=True, now=501))
    assert cfg.peers[0].role == "mobile"
    assert not (tmp_path / "no-mesh.yaml").exists()
    assert iroh_pair.load(path).pending_join is None


def test_sync_enrollment_reuses_same_mesh_token_and_retries_after_lost_reply(tmp_path, monkeypatch):
    from pga.mesh import iroh_transport
    monkeypatch.setattr(iroh_transport, "ticket_id", lambda ticket: ISSUER if ticket == TICKET else CLAIMANT)
    issuer = configured()
    issuer_mesh = MeshConfig(enabled=True, node_id="node-primary", mesh_token=TOKEN, iroh_enabled=True)
    code = iroh_pair.issue(issuer, TICKET, now=600)
    own_path = tmp_path / "own-iroh.yaml"
    iroh_pair.save(issuer, own_path, create=True)
    iroh_pair.save(issuer, own_path)
    local_path = tmp_path / "local-mesh.yaml"
    monkeypatch.setenv("PGA_MESH_FILE", str(local_path))
    monkeypatch.setattr(iroh_pair, "fresh_node_guard", lambda *, mobile_only: None)

    def server_request(ticket, request):
        assert ticket == TICKET
        response = iroh_pair.handle_pair(CLAIMANT, request, own_ticket=TICKET, iro_path=own_path,
                                         mesh_cfg=issuer_mesh, now=601)
        return response, ISSUER

    async def invoke(ticket, request):
        return server_request(ticket, request)

    local_iroh = tmp_path / "joined-iroh.yaml"
    joined = asyncio.run(iroh_pair.join_node(code, endpoint_id=CLAIMANT,
                        endpoint_secret_key=SECRET, request_pair=invoke,
                        ticket="claimant-ticket", path=local_iroh, now=601))
    assert joined.pending_join is None
    assert iroh_pair.authorized_peer(joined, ISSUER, role="sync")
    saved_mesh = MeshConfig.model_validate(__import__("yaml").safe_load(local_path.read_text()))
    assert saved_mesh.enabled and saved_mesh.mesh_token == TOKEN
    assert saved_mesh.node_id == joined.node_id and saved_mesh.iroh_enabled

    parsed = iroh_pair.parse_invitation(code, now=602)
    request = {"invite": code, "claimant_endpoint_id": CLAIMANT,
               "claimant_node_id": joined.node_id, "claimant_node_name": joined.node_name,
               "claimant_mesh_proof": iroh_pair.sync_proof(TOKEN, parsed, CLAIMANT)}
    replay = iroh_pair.handle_pair(CLAIMANT, request, own_ticket=TICKET, iro_path=own_path,
                                   mesh_cfg=issuer_mesh, now=602)
    assert replay["mesh_token"] == TOKEN
    mobile_issuer = iroh_pair.load(own_path)
    mobile_code = iroh_pair.issue(mobile_issuer, TICKET, "mobile", now=602)
    iroh_pair.save(mobile_issuer, own_path)
    mobile_id = "e" * 64
    mobile_request = {"invite": mobile_code, "claimant_endpoint_id": mobile_id,
                      "claimant_node_id": "phone", "claimant_node_name": "iPhone"}
    assert "mesh_token" not in iroh_pair.handle_pair(
        mobile_id, mobile_request, own_ticket=TICKET, iro_path=own_path,
        mesh_cfg=issuer_mesh, now=603
    )


def test_sync_invitation_rejects_existing_different_mesh_before_consumption(tmp_path, monkeypatch):
    issuer_path = tmp_path / "issuer.yaml"
    iroh_pair.save(configured(), issuer_path, create=True)
    legacy = MeshConfig(enabled=True, node_id="node-primary", mesh_token=TOKEN)
    save_legacy(legacy_path(), legacy, new=True) if legacy_path().parent == tmp_path else None
    issuer_cfg = iroh_pair.load(issuer_path)
    code = iroh_pair.issue(issuer_cfg, TICKET, now=700)
    iroh_pair.save(issuer_cfg, issuer_path)
    request = {"invite": code, "claimant_endpoint_id": CLAIMANT,
               "claimant_node_id": "node-b", "claimant_node_name": "July",
               "claimant_mesh_proof": "0" * 64}
    monkeypatch.setenv("PGA_MESH_FILE", str(tmp_path / "issuer-mesh.yaml"))
    save_legacy(legacy_path(), legacy, new=True)
    with pytest.raises(ValueError, match="different PGA mesh"):
        iroh_pair.handle_pair(CLAIMANT, request, own_ticket=TICKET, iro_path=issuer_path,
                              mesh_cfg=legacy, now=701)
    assert not iroh_pair.load(issuer_path).peers


def test_expired_ack_retry_is_bound_to_claimant_and_revocation_requires_new_invite():
    cfg = configured()
    code = iroh_pair.issue(cfg, TICKET, now=100)
    _, reply = iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                                claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                                claimant_node_name="July", mesh_token=TOKEN, now=101)
    assert iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                            claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                            claimant_node_name="July", mesh_token=TOKEN, now=2000)[1] == reply
    assert iroh_pair.revoke(cfg, CLAIMANT)
    assert CLAIMANT in cfg.revoked
    with pytest.raises(ValueError, match="invalid|revoked"):
        iroh_pair.redeem(cfg, code, authenticated_remote_id=CLAIMANT,
                         claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                         claimant_node_name="July", mesh_token=TOKEN, now=2000)
    introduced = configured("c" * 64, node_id="node-c", name="Third")
    mobile = configured("d" * 64, node_id="phone", name="Phone")
    mobile.peers[0:0] = []
    mobile_peer = iroh_pair.IrohPeer(endpoint_id="d" * 64, node_id="phone", node_name="Phone",
                                     role="mobile", paired_at=2000)
    introduced.peers.append(mobile_peer)
    contacts = [introduced.peers[0],
                iroh_pair.IrohPeer(endpoint_id="c" * 64, node_id="node-c", node_name="Third",
                                   role="sync", paired_at=2000)]
    assert iroh_pair.learn_sync_contacts(cfg, contacts) == 1
    assert iroh_pair.authorized_peer(cfg, "c" * 64, role="sync")
    fresh = iroh_pair.issue(cfg, TICKET, now=2001)
    iroh_pair.redeem(cfg, fresh, authenticated_remote_id=CLAIMANT,
                     claimant_endpoint_id=CLAIMANT, claimant_node_id="node-b",
                     claimant_node_name="July", mesh_token=TOKEN, now=2002)
    assert CLAIMANT not in cfg.revoked
    assert iroh_pair.authorized_peer(cfg, CLAIMANT, role="sync")


def test_interrupted_mobile_join_accepts_new_code_and_saves_refreshed_ticket(tmp_path, monkeypatch):
    from pga.mesh import iroh_transport
    issuer = configured()
    first = iroh_pair.issue(issuer, TICKET, role="mobile", now=100)
    second = iroh_pair.issue(issuer, TICKET, role="mobile", now=1100)
    path = tmp_path / "mobile.yaml"
    monkeypatch.setattr(iroh_transport, "ticket_id", lambda _: ISSUER)
    async def unreachable(ticket, payload):
        raise OSError("offline")
    async def fresh_route(ticket, payload):
        return {"version": 1, "role": "mobile", "endpoint_id": ISSUER, "node_id": issuer.node_id,
                "issuer_ticket": "refreshed"}, ISSUER
    def join(code, when, callback):
        return asyncio.run(iroh_pair.join_node(code, endpoint_id=CLAIMANT, endpoint_secret_key=SECRET,
                           path=path, mobile_only=True, now=when, request_pair=callback))
    with pytest.raises(OSError):
        join(first, 105, unreachable)
    local_id = iroh_pair.load(path).node_id
    result = join(second, 1102, fresh_route)
    assert result.node_id == local_id and result.pending_join is None
    assert result.peers[0].ticket == "refreshed"
