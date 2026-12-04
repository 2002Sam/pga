"""One-click enrollment preserves existing routes, nodes and running agents."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext

import pytest

from scripts import network
from scripts import mesh_preflight
from scripts import prepare_wsl_tools


HOST = "mac.testnet.ts.net"
URL = f"https://{HOST}"
LOCAL = "http://127.0.0.1:8010"


def existing(port=443, target=LOCAL):
    return {"TCP": {str(port): {"HTTPS": True}},
            "Web": {f"{HOST}:{port}": {"Handlers": {"/": {"Proxy": target}}}}}


def test_port_choice_preserves_existing_services():
    public = {**existing(target="http://127.0.0.1:4321"), "AllowFunnel": {f"{HOST}:443": True}}
    for cfg in (public, existing(target=LOCAL + "/other"), {"Foreground": {"f": existing()}}):
        assert network.serve_plan(cfg, HOST, LOCAL) == (URL + ":8443", 8443, False)
    with pytest.raises(ValueError, match="Funnel"):
        network.serve_plan({**existing(), "AllowFunnel": {f"{HOST}:443": True}}, HOST, LOCAL)
    assert network.serve_plan(existing(8443), HOST, LOCAL) == (URL + ":8443", 8443, True)
    busy = {"TCP": {str(n): {"TCPForward": "localhost:8888"} for n in (443, 8443, 10000)}}
    with pytest.raises(ValueError, match="端口"):
        network.serve_plan(busy, HOST, LOCAL)


def test_multiple_handlers_are_not_reused():
    cfg = existing()
    cfg["Web"][f"{HOST}:443"]["Handlers"]["/v1/"] = {"Proxy": LOCAL + "/other"}
    assert network.serve_plan(cfg, HOST, LOCAL) == (URL + ":8443", 8443, False)


@pytest.mark.parametrize("mode,cli", [("1", "/app/tailscale"), ("2", "/mnt/c/Program Files/Tailscale/tailscale.exe")])
def test_wizard_initial_restart_and_rerun(tmp_path, monkeypatch, capsys, mode, cli):
    path = tmp_path / "mesh.yaml"
    calls, checked = [], []
    started = False
    serve = {}
    state = {"public_url": URL, "pairing_version": 1, "id": "nodeid"}
    monkeypatch.setattr(network, "MAC", False)
    monkeypatch.setattr(network, "config_path", lambda: path)
    monkeypatch.setattr(network, "pga_service", lambda: (LOCAL, ["restart-test"]))
    monkeypatch.setattr(network, "connect", lambda c: HOST)
    monkeypatch.setattr(network, "tailscale_cli", lambda override: cli)
    monkeypatch.setattr(network, "ts_mutation", lambda c: [c])
    monkeypatch.setattr(network, "serve_config", lambda c: serve)
    monkeypatch.setattr("builtins.input", lambda _: mode)
    monkeypatch.setattr(network.getpass, "getpass", lambda _: "pair-code")
    monkeypatch.setattr(network, "get_json",
                        lambda u: [] if u.endswith("/live") else state if started else {"enabled": False})
    monkeypatch.setattr(network, "wait_mesh", lambda u, node, origin, **kwargs: checked.append((u, node, origin)))
    def configure(*args):
        calls.append(args)
        path.touch()
        return SimpleNamespace(node_id="nodeid")
    monkeypatch.setattr(network.setup, "initialize", configure)
    monkeypatch.setattr(network.setup, "join", configure)
    monkeypatch.setattr(network.setup, "invite", lambda *args: "invitation-example")
    def command(args, **kwargs):
        nonlocal started, serve
        calls.append(args)
        if args == ["restart-test"]:
            started = True
        if "serve" in args:
            serve = existing()
        return SimpleNamespace(stdout=json.dumps(state))
    monkeypatch.setattr(network, "command", command)
    network.run(None)
    assert ((URL,) if mode == "1" else ("pair-code", URL)) in calls
    assert [cli, "serve", "--bg", "--https=443", LOCAL] in calls
    assert any(args[0] == "curl.exe" for args in calls) == cli.endswith(".exe")
    assert checked == [(LOCAL, "nodeid", URL), (URL, "nodeid", URL)]
    assert URL + "/mobile/" in capsys.readouterr().out
    calls.clear()
    network.run(None)
    assert ["restart-test"] not in calls
    assert all("serve" not in args for args in calls)


def test_running_agent_defers_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(network, "config_path", lambda: tmp_path)
    monkeypatch.setattr(network, "pga_service", lambda: (LOCAL, ["restart-test"]))
    monkeypatch.setattr(network, "tailscale_cli", lambda override: "tailscale")
    monkeypatch.setattr(network, "connect", lambda c: HOST)
    monkeypatch.setattr(network, "serve_config", lambda c: {})
    monkeypatch.setattr(network.setup, "initialize", lambda u: SimpleNamespace(node_id="nodeid"))
    monkeypatch.setattr(network, "get_json", lambda u: [{"running": True}] if u.endswith("/live") else {})
    commands = []
    monkeypatch.setattr(network, "command", commands.append)
    with pytest.raises(ValueError, match="本地 Agent"):
        network.run(None)
    assert ["restart-test"] not in commands
    assert all("serve" not in args for args in commands)


def test_pairing_preflight_is_read_only_and_counts_only(tmp_path, monkeypatch):
    folders = [tmp_path / "notes" / "memos", tmp_path / "workspaces"]
    for folder in folders:
        folder.mkdir(parents=True)
    (folders[1] / "existing.txt").write_text("private content")

    class Session:
        def scalar(self, _query):
            return 0

        def get(self, _model, _key):
            return None

    class Sessions:
        def __call__(self):
            return nullcontext(Session())

    class Files:
        def __init__(self):
            self.folders = {str(i): path for i, path in enumerate(folders)}

    monkeypatch.setattr(mesh_preflight, "__file__", str(tmp_path / "scripts" / "mesh_preflight.py"))
    monkeypatch.setattr("pga.db.session.get_sessionmaker", Sessions)
    monkeypatch.setattr("pga.mesh.files.Files", Files)
    monkeypatch.setattr("pga.mesh.config.config_path", lambda: tmp_path / "mesh.yaml")

    result = mesh_preflight.preflight(tmp_path)
    assert result == {
        "available": True,
        "already_paired": False,
        "mesh_config_present": False,
        "mesh_self_present": False,
        "user_id_present": False,
        "user_count": 0,
        "synced_folder_entry_count": 1,
        "synced_folders_empty": False,
        "pair_ready": False,
    }
    assert (folders[1] / "existing.txt").read_text() == "private content"


def test_wsl_check_action_is_read_only_and_reports_safe_status(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "home" / "PGA" / "pga"
    mocks = tmp_path / "bin"
    for path in (source / "deploy" / "linux", target / ".venv" / "bin",
                 target / "scripts", mocks):
        path.mkdir(parents=True)
    (source / "pyproject.toml").write_text("[project]\nname='fixture'\n")
    (source / "deploy" / "linux" / "install-linux.sh").write_text("#!/bin/sh\n")
    (target / "pyproject.toml").write_text("[project]\nname='fixture'\n")
    (target / ".venv" / "bin" / "python").symlink_to(sys.executable)
    (target / "scripts" / "agent_setup.py").write_text("raise SystemExit(0)\n")
    (target / "scripts" / "network.py").write_text(
        "import json\nprint(json.dumps({'available': True, 'pair_ready': True, 'user_count': 0, 'synced_folder_entry_count': 0}))\n"
    )
    (target / "scripts" / "mesh_preflight.py").write_text(
        "import json\nprint(json.dumps({'available': True, 'pair_ready': True, 'user_count': 0, 'synced_folder_entry_count': 0}))\n"
    )
    systemctl = mocks / "systemctl"
    systemctl.write_text("#!/bin/sh\nexit 0\n")
    systemctl.chmod(0o755)
    curl = mocks / "curl"
    curl.write_text("#!/bin/sh\nprintf '{\"peers\":[],\"errors\":[]}'\n")
    curl.chmod(0o755)
    before = sorted(str(p.relative_to(target)) for p in target.rglob("*"))

    result = subprocess.run(
        ["bash", str(Path(__file__).parents[1] / "deploy/windows/setup-wsl-node.sh"),
         str(source), "8000", "-", "check"],
        env={**os.environ, "HOME": str(tmp_path / "home"), "PATH": f"{mocks}:/usr/bin:/bin"},
        text=True, capture_output=True, check=True,
    )
    assert "PGA_SERVICE_ACTIVE=true" in result.stdout
    assert "PGA_HEALTH=true" in result.stdout
    assert '"pair_ready": true' in result.stdout
    assert '"peer_count":0' in result.stdout
    assert sorted(str(p.relative_to(target)) for p in target.rglob("*")) == before


def test_windows_powershell_entrypoints_keep_utf8_bom_and_mode_surface():
    root = Path(__file__).parents[1]
    for filename in ("network.ps1", "install-wsl.ps1"):
        assert (root / "deploy" / "windows" / filename).read_bytes().startswith(b"\xef\xbb\xbf")
    wizard = (root / "deploy" / "windows" / "network.ps1").read_text(encoding="utf-8-sig")
    assert "[string]$Mode = 'Setup'" in wizard
    assert "'Prepare'" in wizard and "'Check'" in wizard and "'Repair'" in wizard and "'Versions'" in wizard
    assert "TAILSCALE_CONNECTED" in wizard and "WINDOWS_MOBILE_ENDPOINTS" in wizard
    installer = (root / "deploy" / "windows" / "install-wsl.ps1").read_text(encoding="utf-8-sig")
    assert "$Distro = 'Ubuntu'" in installer and "$Port = 8000" in installer
    assert "-Mode Prepare -Distro $Distro -Port $Port -Checkout $Checkout" in installer


def test_prepare_wsl_tools_only_adds_missing_files(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    for relative in prepare_wsl_tools.TOOLS:
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"source:{relative}\n")
    same = target / prepare_wsl_tools.TOOLS[0]
    same.parent.mkdir(parents=True)
    same.write_bytes((source / prepare_wsl_tools.TOOLS[0]).read_bytes())
    conflict = target / prepare_wsl_tools.TOOLS[1]
    conflict.parent.mkdir(parents=True, exist_ok=True)
    conflict.write_text("local customization\n")

    assert prepare_wsl_tools.add_missing(source, target) == (0, 1, 1)
    assert same.read_text() == (source / prepare_wsl_tools.TOOLS[0]).read_text()
    assert conflict.read_text() == "local customization\n"
    assert not (target / prepare_wsl_tools.TOOLS[2]).exists()


def test_interactive_primary_waits_for_local_job_before_restart(tmp_path, monkeypatch):
    path = tmp_path / "mesh.yaml"
    calls = []
    runs = iter([[{"running": True}], [{"running": True, "mesh_origin": "other"}]])
    routes = iter([{}, {}, existing()])
    monkeypatch.setattr(network, "MAC", True)
    monkeypatch.setattr(network, "pga_service", lambda: (LOCAL, ["restart"]))
    monkeypatch.setattr(network, "config_path", lambda: path)
    monkeypatch.setattr(network, "connect", lambda _: HOST)
    monkeypatch.setattr(network, "tailscale_cli", lambda _: "tailscale")
    monkeypatch.setattr(network, "serve_config", lambda _: next(routes))
    monkeypatch.setattr(network.setup, "initialize", lambda _: SimpleNamespace(node_id="primary"))
    monkeypatch.setattr(network.setup, "invite", lambda *_: "example")
    monkeypatch.setattr(network, "wait_mesh", lambda *_, **kw: None)
    monkeypatch.setattr(network, "get_json", lambda url: next(runs) if url.endswith("/live") else {})
    monkeypatch.setattr(network.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(network, "command", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(network.time, "sleep", lambda _: calls.append("waited"))
    network.run(None, role="create")
    assert calls.index("waited") < calls.index(["restart"])


def test_staged_wizard_rejects_other_runtime_before_reading_config(tmp_path, monkeypatch):
    monkeypatch.setattr(network.sys, "argv", ["network", "--installed-checkout", str(tmp_path)])
    monkeypatch.setattr(network, "run", lambda *a: pytest.fail("must not pair using a different runtime"))
    with pytest.raises(ValueError, match="不一致"):
        network.main()


def test_legacy_running_service_can_activate_before_mesh_routes_exist(monkeypatch):
    import httpx

    def missing(url):
        request = httpx.Request("GET", url)
        httpx.Response(404, request=request).raise_for_status()
    monkeypatch.setattr(network, "get_json", missing)
    assert network.mesh_status(LOCAL) == {}


def test_remote_jobs_do_not_delay_local_service_handover(monkeypatch):
    monkeypatch.setattr(network, "get_json", lambda url: [
        {"running": True, "mesh_origin": "iroh://peer"}, {"running": False},
    ])
    assert not network.local_jobs_running(LOCAL)
