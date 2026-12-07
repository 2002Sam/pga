"""Unit tests for Gemini CLI provider and standardized Harness onboarding pipeline."""

from __future__ import annotations

import subprocess

import pytest
import yaml

from pga.agents import options as agent_options
from pga.agents import pool as ap
from pga.agents.adapters import GeminiLocal
from pga.agents.base import AUTO, FULL, AgentTask
from pga.llm import catalog
from pga.llm.router import GeminiCLIProvider


def test_gemini_cli_provider_and_standardized_harness_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    catalog.clear_cache()

    # 1. Preset and discover expose official Gemini CLI + harness metadata
    assert "gemini_cli" in catalog.TYPES and "gemini_cli" in catalog.HARNESS_TYPES
    assert "gemini_cli" in catalog.PRESETS
    discovered = catalog.discover({"type": "gemini_cli"})
    assert "gemini-2.5-pro" in discovered and "gemini-2.5-flash" in discovered

    # 2. GeminiCLIProvider parses JSON output (with token stats) and passes GEMINI_API_KEY
    def fake_run_json(cmd, **kw):
        assert "-m" in cmd and "gemini-2.5-pro" in cmd
        assert kw["env"].get("GEMINI_API_KEY") == "gk-test-123"
        assert kw["env"].get("GEMINI_CLI_TRUST_WORKSPACE") == "true"
        payload = '{"response": "OK", "stats": {"models": {"gemini-2.5-pro": {"tokens": {"prompt": 12, "candidates": 4}}}}}'
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    prov = GeminiCLIProvider(binary="gemini", api_key="gk-test-123", run=fake_run_json)
    res = prov.complete(model="gemini-2.5-pro", system="Be concise.", messages=[{"role": "user", "content": "ping"}],
                        max_tokens=16, temperature=None)
    assert res.text == "OK" and res.input_tokens == 12 and res.output_tokens == 4 and res.model == "gemini-2.5-pro"

    # 3. Plain-text stdout fallback also works
    def fake_run_plain(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="plain reply\n", stderr="")

    res_plain = GeminiCLIProvider(binary="gemini", run=fake_run_plain).complete(
        model="gemini-2.5-flash", system="", messages=[{"role": "user", "content": "hi"}], max_tokens=16, temperature=None
    )
    assert res_plain.text == "plain reply" and res_plain.model == "gemini-2.5-flash"

    # 4. Standardized pipeline probe + sync writes models.yaml, .env, and agents.yaml together
    fake_cli = tmp_path / "gemini"
    fake_cli.write_text("#!/bin/sh\necho '0.1.0-test'\n", encoding="utf-8")
    fake_cli.chmod(0o755)
    preset = dict(catalog.PRESETS["gemini_cli"])
    preset["command"] = str(fake_cli)
    preset["harness"] = {**preset["harness"], "command": str(fake_cli), "sandbox": True, "approval_mode": "auto_edit",
                         "categories": ["serious", "code"]}
    catalog.set_key("GEMINI_API_KEY", "gk-live-9876")
    probe = catalog.probe_harness("gemini_cli", preset)
    assert probe["supported"] is True and probe["cli_found"] is True and probe["auth_ready"] is True

    catalog.save({"model": {"provider": "gemini_cli", "default": "gemini-2.5-pro", "tiers": preset["tiers"]},
                  "providers": {"gemini_cli": preset}})
    sync = catalog.sync_harness_to_pool("gemini_cli", catalog.load()["providers"]["gemini_cli"])
    assert sync["agent_id"] == "gemini" and sync["adapter"] == "gemini_local"
    assert catalog.probe_harness("gemini_cli", catalog.load()["providers"]["gemini_cli"])["agent_synced"] is True

    saved_pool = yaml.safe_load((tmp_path / "agents.yaml").read_text(encoding="utf-8"))
    assert saved_pool["agents"]["gemini"]["command"] == str(fake_cli)
    assert saved_pool["agents"]["gemini"]["sandbox"] is True
    assert saved_pool["agents"]["gemini"]["model"] == "gemini-2.5-pro"
    assert "gemini" in saved_pool["routing"]["categories"]["serious"]["prefer"]
    assert "gemini" in saved_pool["routing"]["categories"]["code"]["prefer"]

    # 5. GeminiLocal builds CLI flags and options() exposes Gemini models
    ad = GeminiLocal("gemini", saved_pool["agents"]["gemini"])
    cmd_auto = ad.command(AgentTask(prompt="hi", permissions=AUTO, meta={"model": "gemini-2.5-flash"}), str(fake_cli))
    assert "--approval-mode" in cmd_auto and "auto_edit" in cmd_auto and "-s" in cmd_auto and "gemini-2.5-flash" in cmd_auto
    cmd_full = ad.command(AgentTask(prompt="hi", permissions=FULL), str(fake_cli))
    assert "yolo" in cmd_full
    opts = agent_options.options("gemini", ad, saved_pool["agents"]["gemini"])
    assert any(m["id"] == "gemini-2.5-pro" for m in opts["models"]) and opts["via"] == "gemini cli"


def test_gemini_link_probe_and_placeholder_sync_status(tmp_path, monkeypatch):
    from pga.agents import links

    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    catalog.clear_cache()

    # Factory default placeholder in agents.yaml is NOT counted as synced
    preset = dict(catalog.PRESETS["gemini_cli"])
    preset["command"] = str(tmp_path / "no-gemini")
    preset["harness"] = {**preset["harness"], "command": str(tmp_path / "no-gemini")}
    probe_before = catalog.probe_harness("gemini_cli", preset)
    assert probe_before["agent_synced"] is False

    # Link probe reports absent -> login -> online (OAuth or API key)
    missing = GeminiLocal("gemini", {"adapter": "gemini_local", "command": str(tmp_path / "no-gemini")})
    assert links.probe("gemini", missing, missing.config, None).state == "absent"

    fake_cli = tmp_path / "gemini"
    fake_cli.write_text("#!/bin/sh\necho '0.2.0-test'\n", encoding="utf-8")
    fake_cli.chmod(0o755)
    installed = GeminiLocal("gemini", {"adapter": "gemini_local", "command": str(fake_cli)})
    assert links.probe("gemini", installed, installed.config, None).state == "login"

    (tmp_path / ".gemini").mkdir(exist_ok=True)
    (tmp_path / ".gemini" / "oauth_creds.json").write_text("{}", encoding="utf-8")
    assert links.probe("gemini", installed, installed.config, None).state == "online"

    (tmp_path / ".gemini" / "oauth_creds.json").unlink()
    catalog.set_key("GEMINI_API_KEY", "gk-link-probe")
    assert links.probe("gemini", installed, installed.config, None).state == "online"


def test_gemini_pipeline_http_endpoints(session_factory, policy, backend, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from pga.api.app import create_app
    from pga.runtime import Runtime

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    fake_cli = tmp_path / "gemini"
    fake_cli.write_text("#!/bin/sh\necho '0.2.0-api'\n", encoding="utf-8")
    fake_cli.chmod(0o755)

    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, translation_backend=backend))
    with TestClient(app) as client:
        preset = dict(catalog.PRESETS["gemini_cli"])
        preset["command"] = str(fake_cli)
        preset["harness"] = {**preset["harness"], "command": str(fake_cli), "categories": ["serious", "code"]}

        pr = client.post("/v1/models/pipeline/probe", json={"id": "gemini_cli", "provider": preset, "key": "gk-temp-1"}).json()
        assert pr["cli_found"] is True and pr["auth_ready"] is True and pr["auth_detail"] == "已填写临时密钥"

        synced = client.post("/v1/models/pipeline/sync", json={
            "id": "gemini_cli",
            "model": {"provider": "fake", "default": "fake-2"},
            "providers": {"fake": {"name": "offline", "type": "fake"}, "gemini_cli": preset},
            "keys": {"GEMINI_API_KEY": "gk-saved-9999"},
        }).json()
        assert synced["sync"]["agent_id"] == "gemini"
        assert synced["providers"]["gemini_cli"]["pipeline"]["agent_synced"] is True
        assert synced["providers"]["gemini_cli"]["key_hint"] == "···9999"

        with monkeypatch.context() as no_cli:
            no_cli.setattr(catalog, "_cli_version", lambda *_: pytest.fail("config read launched a CLI"))
            quick = client.get("/v1/models?quick=true").json()["providers"]["gemini_cli"]
            assert quick["pipeline"]["cli_found"] and quick["pipeline"]["version"] == ""

        opts = client.get("/v1/agents/gemini/options").json()
        assert opts["via"] == "gemini cli" and any(m["id"] == "gemini-2.5-pro" for m in opts["models"])


def test_clean_env_desktop_bundle_falls_back_to_standalone_cli(tmp_path, monkeypatch):
    from pga.agents.adapters import CodexLocal, find_cli_binary

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    standalone = bin_dir / "codex"
    standalone.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    standalone.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    # Missing macOS desktop bundle falls back to standalone CLI on PATH
    ad = CodexLocal("codex", {"adapter": "codex_local", "command": "/Applications/NoSuchChatGPT.app/Contents/Resources/codex"})
    assert ad.exe() == str(standalone)

    # Explicit non-desktop custom path does not silently fall back
    assert find_cli_binary(str(tmp_path / "missing-custom-cli"), "codex") is None


def test_gemini_browser_login_captures_url_persists_settings_and_probes_account(tmp_path, monkeypatch):
    import json
    import time

    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PGA_NO_OPEN_BROWSER", "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    catalog.clear_cache()

    done_flag = tmp_path / "finish_oauth"
    fake_cli = tmp_path / "gemini"
    fake_cli.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "0.71.1-test"; exit 0; fi\n'
        'if [ "$GOOGLE_GENAI_USE_GCA" != "true" ]; then echo "missing GOOGLE_GENAI_USE_GCA"; exit 2; fi\n'
        'if [ -n "$GEMINI_API_KEY" ]; then echo "unexpected GEMINI_API_KEY"; exit 3; fi\n'
        'read ans\n'
        'if [ "$ans" != "y" ]; then echo "missing consent"; exit 4; fi\n'
        'open "https://accounts.google.com/o/oauth2/v2/auth?state=unit-test-1"\n'
        f'while [ ! -f "{done_flag}" ]; do sleep 0.05; done\n'
        'mkdir -p "$HOME/.gemini"\n'
        'printf \'{"access_token":"tok"}\' > "$HOME/.gemini/oauth_creds.json"\n'
        'printf \'{"active":"alice@example.com","old":[]}\' > "$HOME/.gemini/google_accounts.json"\n'
        'echo "Authentication succeeded"\n'
        'exit 0\n',
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)

    preset = dict(catalog.PRESETS["gemini_cli"])
    preset["command"] = str(fake_cli)
    preset["harness"] = {**preset["harness"], "command": str(fake_cli)}

    before = catalog.probe_harness("gemini_cli", preset)
    assert before["cli_found"] is True and before["auth_ready"] is False and before["browser_login_supported"] is True

    lg = catalog.start_harness_login("gemini_cli", preset, open_browser=False)
    try:
        v = lg.view()
        assert v["status"] == "waiting"
        assert v["url"] == "https://accounts.google.com/o/oauth2/v2/auth?state=unit-test-1"

        done_flag.write_text("ok", encoding="utf-8")
        for _ in range(60):
            if lg.view()["status"] == "done":
                break
            time.sleep(0.05)

        final = lg.view(include_probe=True)
        assert final["status"] == "done"
        assert "alice@example.com" in final["detail"]
        assert final["probe"]["auth_ready"] is True
        assert final["probe"]["oauth_found"] is True
        assert final["probe"]["auth_account"] == "alice@example.com"

        settings_data = json.loads((tmp_path / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        assert settings_data["security"]["auth"]["selectedType"] == "oauth-personal"

        ad = GeminiLocal("gemini", {"adapter": "gemini_local", "command": str(fake_cli)})
        ad_env = ad.env()
        assert ad_env.get("GOOGLE_GENAI_USE_GCA") == "true"
        assert ad_env.get("GEMINI_CLI_TRUST_WORKSPACE") == "true"
    finally:
        catalog.cancel_harness_login(lg.id)


def test_gemini_browser_login_cancel_restores_backup_and_settings(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PGA_NO_OPEN_BROWSER", "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    gdir = tmp_path / ".gemini"
    gdir.mkdir()
    (gdir / "oauth_creds.json").write_text('{"access_token":"old"}', encoding="utf-8")
    (gdir / "settings.json").write_text(json.dumps({"security": {"auth": {"selectedType": "gemini-api-key"}}}), encoding="utf-8")

    fake_cli = tmp_path / "gemini"
    fake_cli.write_text(
        "#!/bin/sh\n"
        'read ans\n'
        'open "https://accounts.google.com/o/oauth2/v2/auth?state=cancel-test"\n'
        'sleep 30\n',
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    preset = dict(catalog.PRESETS["gemini_cli"])
    preset["command"] = str(fake_cli)
    preset["harness"] = {**preset["harness"], "command": str(fake_cli)}

    lg = catalog.start_harness_login("gemini_cli", preset, open_browser=False, force=True)
    assert lg.view()["status"] == "waiting"
    canceled = catalog.cancel_harness_login(lg.id)
    assert canceled is not None and canceled.view()["status"] == "cancelled"

    assert (gdir / "oauth_creds.json").read_text(encoding="utf-8") == '{"access_token":"old"}'
    restored = json.loads((gdir / "settings.json").read_text(encoding="utf-8"))
    assert restored["security"]["auth"]["selectedType"] == "gemini-api-key"


def test_gemini_cli_dynamic_model_discovery(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    agent_options._CACHE.clear()

    fake_cli = tmp_path / "gemini"
    fake_cli.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--list-models" ]; then\n'
        '  echo "Loaded cached credentials."\n'
        '  cat <<EOF\n'
        '[\n'
        '  {"modelId": "auto", "displayName": "Auto", "description": "Let Gemini CLI decide: gemini-3.1-pro-preview, gemini-3.8-flash"},\n'
        '  {"modelId": "gemini-3.1-pro-preview", "displayName": "gemini-3.1-pro-preview"},\n'
        '  {"modelId": "gemini-3.8-flash", "displayName": "gemini-3.8-flash"}\n'
        ']\n'
        'EOF\n'
        '  exit 0\n'
        'fi\n'
        'echo "0.71.1"\n',
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)

    ad = GeminiLocal("gemini", {"adapter": "gemini_local", "command": str(fake_cli)})
    opts = agent_options.options("gemini", ad, ad.config)
    ids = [m["id"] for m in opts["models"]]
    assert ids == ["auto", "gemini-3.1-pro-preview", "gemini-3.8-flash"]
    assert "gemini-3.1-pro-preview" in opts["models"][0]["label"]
    assert opts["models"][1]["label"] == "Gemini 3.1 Pro Preview"

    discovered = catalog.discover({"type": "gemini_cli", "command": str(fake_cli)})
    assert "gemini-3.1-pro-preview" in discovered and "gemini-3.8-flash" in discovered


def test_antigravity_cli_provider_adapter_pipeline_and_login(tmp_path, monkeypatch):
    import json

    from pga.agents.adapters import AntigravityLocal
    from pga.llm.router import AntigravityCLIProvider

    monkeypatch.setattr(catalog, "CONFIG", tmp_path / "models.yaml")
    monkeypatch.setattr(catalog, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PGA_NO_OPEN_BROWSER", "1")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    catalog.clear_cache()
    agent_options._CACHE.clear()

    assert "antigravity_cli" in catalog.TYPES and "antigravity_cli" in catalog.HARNESS_TYPES
    assert "antigravity_cli" in catalog.PRESETS

    def fake_agy_run(cmd, **kw):
        assert "--model" in cmd and "gemini-4-carbon-high" in cmd
        assert "--output-format" in cmd and "json" in cmd
        payload = '{"status": "SUCCESS", "response": "OK", "model": "gemini-4-carbon", "usage": {"input_tokens": 10, "output_tokens": 5}}'
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    prov = AntigravityCLIProvider(binary="agy", run=fake_agy_run)
    res = prov.complete(model="gemini-4-carbon", system="Be concise.", messages=[{"role": "user", "content": "ping"}],
                        max_tokens=16, temperature=None)
    assert res.text == "OK" and res.input_tokens == 10 and res.output_tokens == 5 and res.model == "gemini-4-carbon"

    fake_agy = tmp_path / "agy"
    fake_agy.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "1.5.17-test"; exit 0; fi\n'
        'if [ "$1" = "models" ]; then\n'
        '  if [ ! -f "$HOME/.gemini/antigravity-cli/settings.json" ]; then\n'
        '    echo "Error: Please sign in to view available models." >&2; exit 1\n'
        '  fi\n'
        '  printf "gemini-4-carbon-high\\tGemini 4 Carbon (High)\\ngemini-4-neon-low\\tGemini 4 Neon (Low)\\n"; exit 0\n'
        'fi\n'
        'if [ "$1" = "acp" ] && [ "$2" = "--login" ]; then\n'
        '  echo "Open this link in a browser to log in with Google:"\n'
        '  echo "  https://accounts.google.com/o/oauth2/auth?state=agy-login-test"\n'
        '  echo "Then paste the authorization code:"\n'
        '  read code\n'
        '  if [ "$code" = "auth-code-123" ]; then\n'
        '    mkdir -p "$HOME/.gemini/antigravity-cli"\n'
        '    echo "{}" > "$HOME/.gemini/antigravity-cli/settings.json"\n'
        '    exit 0\n'
        '  fi\n'
        '  exit 1\n'
        'fi\n',
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)

    preset = dict(catalog.PRESETS["antigravity_cli"])
    preset["command"] = str(fake_agy)
    preset["harness"] = {**preset["harness"], "command": str(fake_agy)}

    probe_before = catalog.probe_harness("antigravity_cli", preset)
    assert probe_before["cli_found"] is True and probe_before["auth_ready"] is False

    lg = catalog.start_harness_login("antigravity_cli", preset, open_browser=False)
    try:
        v = lg.view()
        assert v["status"] == "waiting" and v["needs_code"] is True
        assert v["url"] == "https://accounts.google.com/o/oauth2/auth?state=agy-login-test"
        done_lg = catalog.submit_harness_login_code(lg.id, "auth-code-123")
        assert done_lg is not None and done_lg.view(include_probe=True)["status"] == "done"
        assert done_lg.view(include_probe=True)["probe"]["auth_ready"] is True
    finally:
        catalog.cancel_harness_login(lg.id)

    catalog.save({"model": {"provider": "antigravity_cli", "default": "gemini-4-neon", "tiers": preset["tiers"]},
                  "providers": {"antigravity_cli": preset}})
    sync = catalog.sync_harness_to_pool("antigravity_cli", catalog.load()["providers"]["antigravity_cli"])
    assert sync["agent_id"] == "antigravity" and sync["adapter"] == "antigravity_local"

    saved_pool = yaml.safe_load((tmp_path / "agents.yaml").read_text(encoding="utf-8"))
    ad = AntigravityLocal("antigravity", saved_pool["agents"]["antigravity"])
    cmd = ad.command(AgentTask(prompt="hi", permissions=AUTO, meta={"model": "gemini-4-carbon", "effort": "high"}), str(fake_agy))
    assert "--model" in cmd and "gemini-4-carbon-high" in cmd and cmd[cmd.index("--effort") + 1] == "high"
    assert json.loads(cmd[cmd.index("--settings") + 1])["permissions"]["allow"] == [
        "read_file(.)", "command(pwd)", "command(ls)", "command(agy --version)"
    ]
    cmd = ad.command(AgentTask(prompt="hi", meta={"model": "gemini-4-neon-low", "effort": "max"}), str(fake_agy))
    assert cmd[cmd.index("--model") + 1] == "gemini-4-neon-low" and cmd[cmd.index("--effort") + 1] == "low"
    assert cmd[cmd.index("--settings") + 1] == '{"permissions":{"allow":["read_file(.)"]}}'
    cmd = ad.command(AgentTask(prompt="hi", meta={"model": "gemini-4-neon-xhigh", "effort": "medium"}), str(fake_agy))
    assert cmd[cmd.index("--effort") + 1] == "xhigh"
    cmd_full = ad.command(AgentTask(prompt="hi", permissions=FULL), str(fake_agy))
    assert "--dangerously-skip-permissions" in cmd_full and "--settings" not in cmd_full

    opts = agent_options.options("antigravity", ad, saved_pool["agents"]["antigravity"])
    ids = [m["id"] for m in opts["models"]]
    assert "gemini-4-carbon-high" in ids and "gemini-4-neon-low" in ids and "gemini-4-neon" not in ids and opts["via"] == "antigravity cli"
    assert all(not m["efforts"] for m in opts["models"])
    assert opts["models"][ids.index("gemini-4-neon-low")]["label"] == "Gemini 4 Neon (Low)"


def test_harness_auto_install_job(tmp_path, monkeypatch):
    import time
    installed_bin = tmp_path / "agy-installed"
    monkeypatch.setitem(
        catalog.HARNESS_TYPES,
        "antigravity_cli",
        {**catalog.HARNESS_TYPES["antigravity_cli"], "install_hint": f"printf '#!/bin/sh\\necho 1.5.17\\n' > {installed_bin} && chmod +x {installed_bin}"},
    )
    preset = dict(catalog.PRESETS["antigravity_cli"])
    preset["command"] = str(installed_bin)
    preset["harness"] = {**preset["harness"], "command": str(installed_bin)}
    inst = catalog.start_harness_install("antigravity_cli", preset)
    for _ in range(40):
        if inst.view()["status"] != "running":
            break
        time.sleep(0.05)
    v = inst.view(include_probe=True)
    assert v["status"] == "done" and v["probe"]["cli_found"] is True and v["probe"]["version"] == "1.5.17"
