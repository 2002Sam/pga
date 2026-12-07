"""Agent setup diagnostics and repairs must preserve user state and stay read-only."""

from pathlib import Path
from types import SimpleNamespace

import yaml

from pga.agents import setup


def test_repair_only_replaces_windows_agent_command_scalar(tmp_path):
    path = tmp_path / "agents.yaml"
    original = (
        "# user comment stays byte-for-byte\n"
        "agents:\n"
        "  claude:\n"
        "    adapter: claude_local\n"
        "    command: /mnt/c/Users/Sam/AppData/Local/claude.exe # cli comment\n"
        "    timeout_s: 777\n"
        "  custom:\n"
        "    adapter: process\n"
        "    command: /mnt/c/Users/Sam/custom.exe\n"
        "custom_setting:\n"
        "  keep: true\n"
    )
    path.write_text(original, encoding="utf-8")

    assert setup.repair_agents(path) == 1
    updated = path.read_text(encoding="utf-8")
    assert updated == original.replace(
        "/mnt/c/Users/Sam/AppData/Local/claude.exe", '"claude"'
    )
    parsed = yaml.safe_load(updated)
    assert parsed["agents"]["claude"]["command"] == "claude"
    assert parsed["agents"]["claude"]["timeout_s"] == 777
    assert parsed["agents"]["custom"]["command"] == "/mnt/c/Users/Sam/custom.exe"
    assert parsed["custom_setting"] == {"keep": True}


def test_repair_is_idempotent(tmp_path):
    path = tmp_path / "agents.yaml"
    path.write_text(
        "agents:\n  gemini:\n    adapter: gemini_local\n    command: /mnt/c/Users/Sam/gemini.exe\n",
        encoding="utf-8",
    )
    assert setup.repair_agents(path) == 1
    first = path.read_bytes()
    assert setup.repair_agents(path) == 0
    assert path.read_bytes() == first


def test_seed_skips_wsl_windows_paths(tmp_path, monkeypatch):
    from pga.agents import setup as setup_module

    monkeypatch.setattr(setup_module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup_module.shutil, "which", lambda command: f"/mnt/c/Users/Sam/{command}.exe")
    assert setup_module.seed_agents(tmp_path)
    config = yaml.safe_load((tmp_path / "agents.yaml").read_text(encoding="utf-8"))
    for name in ("codex", "chatgpt", "claude", "workbuddy", "gemini"):
        assert not str(config["agents"][name].get("command", "")).startswith("/mnt/")


def test_managed_launcher_path_is_used_for_diagnostics(tmp_path, monkeypatch, capsys):
    root = tmp_path / "checkout"
    state = root / ".pga-install"
    state.mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", root)
    monkeypatch.setattr(setup, "LAUNCHER", state / "run")
    monkeypatch.setattr(setup, "AGENTS_FILE", root / "agents.yaml")
    (state / "run").write_text("#!/bin/sh\nexport PATH='/user/node/bin:/user/npm/bin:/usr/bin'\n")
    (root / "agents.yaml").write_text("agents: {}\n")
    monkeypatch.setattr(setup.shutil, "which", lambda name, path=None: f"/usr/bin/{name}" if path == "/user/node/bin:/user/npm/bin:/usr/bin" else None)
    monkeypatch.setattr(setup, "_native_agent_path", lambda path: True)

    issues, agents, service_path = setup._diagnose()

    assert issues == []
    assert agents == []
    assert service_path == "/user/node/bin:/user/npm/bin:/usr/bin"
    assert "PGA service launcher PATH: available" in capsys.readouterr().out


def test_version_probe_never_executes_custom_agent_command(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    state = root / ".pga-install"
    state.mkdir(parents=True)
    monkeypatch.setattr(setup, "ROOT", root)
    monkeypatch.setattr(setup, "LAUNCHER", state / "run")
    monkeypatch.setattr(setup, "AGENTS_FILE", root / "agents.yaml")
    (state / "run").write_text("#!/bin/sh\nexport PATH='/managed/node:/managed/npm:/usr/bin'\n")
    (root / "agents.yaml").write_text(
        "agents:\n  claude:\n    adapter: claude_local\n    command: /custom/account-aware-wrapper\n"
    )
    monkeypatch.setattr(setup, "_resolve", lambda binary, path: f"/managed/{binary}")
    monkeypatch.setattr(setup, "_native_agent_path", lambda path: True)
    probes = []

    def version(command, path, timeout, home, npm=False):
        probes.append(command)
        return True, "24.1.0"

    monkeypatch.setattr(setup, "_version", version)
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="linux"))

    assert setup.verify_versions() == 0
    assert probes == [["/managed/node", "--version"], ["/managed/npm", "--version"]]
