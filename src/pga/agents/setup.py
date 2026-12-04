"""Safe setup and diagnostics for local agent CLIs on Linux and WSL."""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode


ROOT = Path(__file__).resolve().parents[3]
AGENTS_FILE = ROOT / "agents.yaml"
LAUNCHER = ROOT / ".pga-install" / "run"
LOCAL_BINARIES = {
    "claude_local": "claude",
    "codex_local": "codex",
    "gemini_local": "gemini",
    "hermes_local": "hermes",
    "codebuddy_local": "codebuddy",
    "antigravity_local": "agy",
    "opencode_local": "opencode",
    "dsh_acp": "dsh",
}
MANAGED_VERSIONS = {
    "claude_local": "claude",
    "codex_local": "codex",
    "gemini_local": "gemini",
}
VERSION_RE = re.compile(r"(?<![A-Za-z0-9])v?\d+\.\d+(?:\.\d+){0,2}(?:[-+][A-Za-z0-9.-]+)?")


class AgentSetupError(Exception):
    pass


def _is_windows_path(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    raw = value.strip().strip('"\'')
    lower = raw.lower()
    return bool(
        re.match(r"^/mnt/[a-z]/", lower)
        or re.match(r"^[a-z]:[\\/]", lower)
        or raw.startswith("\\\\")
        or lower.endswith((".exe", ".cmd", ".bat", ".ps1"))
    )


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise AgentSetupError("agents.yaml could not be read as safe YAML") from exc
    if not isinstance(value, dict) or not isinstance(value.get("agents"), dict):
        raise AgentSetupError("agents.yaml has no valid agents mapping")
    return value


def _native_agent_path(path: str | None) -> bool:
    if not path:
        return False
    candidate = Path(path).expanduser()
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return False
    if platform.system() == "Linux":
        posix = resolved.as_posix().lower()
        if re.match(r"^/mnt/[a-z]/", posix) or resolved.suffix.lower() in {".exe", ".cmd", ".bat", ".ps1"}:
            return False
    return resolved.is_file() and os.access(resolved, os.X_OK)


def _agent_token(command: Any, fallback: str) -> str:
    if isinstance(command, list):
        return str(command[0]) if command else fallback
    if isinstance(command, str) and command.strip():
        if _is_windows_path(command):
            return command.strip().strip('"\'')
        try:
            values = shlex.split(command)
        except ValueError:
            return command.strip()
        return values[0] if values else fallback
    return fallback


def _agent_binary(agent: dict[str, Any]) -> str | None:
    adapter = str(agent.get("adapter") or "")
    fallback = LOCAL_BINARIES.get(adapter)
    if not fallback:
        return None
    command = agent.get("command")
    token = _agent_token(command, fallback)
    if _is_windows_path(token) or _is_windows_path(command):
        return None
    if token.startswith("/Applications/") and not Path(token).exists():
        return fallback
    return token


def _managed_path() -> str:
    try:
        content = LAUNCHER.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise AgentSetupError("managed PGA launcher is missing") from exc
    for line in content.splitlines():
        if line.startswith("export PATH="):
            try:
                words = shlex.split(line)
            except ValueError as exc:
                raise AgentSetupError("managed PGA launcher PATH is invalid") from exc
            for word in words[1:]:
                if word.startswith("PATH="):
                    value = word.partition("=")[2]
                    if value:
                        return value
    raise AgentSetupError("managed PGA launcher has no PATH setting")


def _resolve(binary: str, search_path: str) -> str | None:
    try:
        found = shutil.which(binary, path=search_path)
    except ValueError:
        return None
    if found and _native_agent_path(found):
        # Keep the lexical path so managed npm-bin symlinks can be identified
        # without executing arbitrary commands from agents.yaml.
        return found
    return None


def _diagnose() -> tuple[list[str], list[tuple[str, str, str | None]], str | None]:
    issues: list[str] = []
    try:
        search_path = _managed_path()
    except AgentSetupError as exc:
        return [str(exc)], [], None
    print("PGA service launcher PATH: available")

    node = _resolve("node", search_path)
    npm = _resolve("npm", search_path)
    if node:
        print("Node.js in service PATH: available")
    else:
        issues.append("Node.js is missing from the service PATH or resolves to Windows")
        print("Node.js in service PATH: missing")
    if npm:
        print("npm in service PATH: available")
    else:
        issues.append("npm is missing from the service PATH or resolves to Windows")
        print("npm in service PATH: missing")

    agents: list[tuple[str, str, str | None]] = []
    if not AGENTS_FILE.exists():
        issues.append("agents.yaml is missing")
        print("agents.yaml: missing")
        return issues, agents, search_path
    try:
        config = _read_yaml(AGENTS_FILE)
    except AgentSetupError as exc:
        issues.append(str(exc))
        print("agents.yaml: invalid")
        return issues, agents, search_path
    local_index = 0
    for _, agent in config["agents"].items():
        if not isinstance(agent, dict):
            continue
        adapter = str(agent.get("adapter") or "")
        fallback = LOCAL_BINARIES.get(adapter)
        if not fallback or agent.get("enabled") is False:
            continue
        local_index += 1
        token = _agent_binary(agent)
        resolved = _resolve(token, search_path) if token else None
        status = "available" if resolved else ("Windows path" if _is_windows_path(agent.get("command")) else "missing")
        print(f"Local agent {local_index}: {status}")
        if not resolved:
            issues.append("a local agent command is not available in the service PATH")
        agents.append((str(local_index), adapter, resolved))
    return issues, agents, search_path


def _mapping_value(node: Any, key: str) -> Any | None:
    if not isinstance(node, MappingNode):
        return None
    for key_node, value_node in node.value:
        if isinstance(key_node, ScalarNode) and key_node.value == key:
            return value_node
    return None


def repair_agents(path: Path = AGENTS_FILE) -> int:
    """Replace only Windows command scalars; leave every other YAML byte intact."""
    if path.is_symlink():
        raise AgentSetupError("agents.yaml is a symbolic link; repair left it untouched")
    try:
        original_bytes = path.read_bytes()
        original_text = original_bytes.decode("utf-8")
        config = yaml.safe_load(original_text)
        document = yaml.compose(original_text, Loader=yaml.SafeLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise AgentSetupError("agents.yaml could not be read as safe YAML") from exc
    if not isinstance(config, dict) or not isinstance(config.get("agents"), dict):
        raise AgentSetupError("agents.yaml has no valid agents mapping")
    agents_node = _mapping_value(document, "agents")
    edits: list[tuple[int, int, str]] = []
    expected = copy.deepcopy(config)
    for name, agent in config["agents"].items():
        if not isinstance(agent, dict):
            continue
        adapter = str(agent.get("adapter") or "")
        fallback = LOCAL_BINARIES.get(adapter)
        command = agent.get("command")
        if not fallback or not _is_windows_path(command):
            continue
        agent_node = _mapping_value(agents_node, str(name))
        command_node = _mapping_value(agent_node, "command")
        if not isinstance(command_node, ScalarNode):
            continue
        current_scalar = original_text[command_node.start_mark.index:command_node.end_mark.index].lstrip()
        if current_scalar.startswith(("&", "*")):
            continue  # Do not alter aliased YAML values or their other users.
        edits.append((command_node.start_mark.index, command_node.end_mark.index, json.dumps(fallback)))
        expected["agents"][name]["command"] = fallback
    if not edits:
        return 0

    updated_text = original_text
    for start, end, replacement in sorted(edits, reverse=True):
        updated_text = updated_text[:start] + replacement + updated_text[end:]
    try:
        updated = yaml.safe_load(updated_text)
    except yaml.YAMLError as exc:
        raise AgentSetupError("repair would not produce valid YAML; no changes were written") from exc
    if updated != expected:
        raise AgentSetupError("repair changed YAML values outside the selected command fields; no changes were written")

    lock_path = path.parent / ".agents-setup.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AgentSetupError("another agent configuration update is running") from exc
        if path.read_bytes() != original_bytes:
            raise AgentSetupError("agents.yaml changed during repair; no changes were written")
        fd, temp_name = tempfile.mkstemp(prefix=".agents.yaml.", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(updated_text.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_name, path.stat().st_mode & 0o777)
            os.replace(temp_name, path)
        finally:
            Path(temp_name).unlink(missing_ok=True)
    return len(edits)


def seed_agents(root: Path) -> bool:
    """Seed only a missing config; never overwrite a user's existing YAML."""
    path = root / "agents.yaml"
    if path.exists():
        return False
    from pga.agents.pool import DEFAULT, validate

    config = copy.deepcopy(DEFAULT)
    commands = {"codex": "codex", "chatgpt": "codex", "claude": "claude",
                "workbuddy": "codebuddy", "gemini": "gemini"}
    for name, command in commands.items():
        installed = shutil.which(command)
        if installed and not _is_windows_path(installed):
            selected = installed
        else:
            bundled = config["agents"][name].get("command", "")
            selected = bundled if not _is_windows_path(bundled) and Path(bundled).is_file() else command
        config["agents"][name]["command"] = selected
    data = yaml.safe_dump(validate(config), allow_unicode=True, sort_keys=False).encode("utf-8")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return True


def _version(command: list[str], path: str, timeout: float, home: str, npm: bool = False) -> tuple[bool, str]:
    env = {
        "PATH": path,
        "HOME": home,
        "XDG_CONFIG_HOME": str(Path(home) / ".config"),
        "XDG_CACHE_HOME": str(Path(home) / ".cache"),
        "TMPDIR": str(Path(home) / ".tmp"),
        "LANG": "C",
        "LC_ALL": "C",
    }
    if npm:
        env.update({"npm_config_userconfig": "/dev/null",
                    "npm_config_cache": str(Path(home) / ".cache" / "npm"),
                    "npm_config_prefix": str(Path(home) / ".local" / "npm" )})
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env, check=False)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, "unavailable"
    if result.returncode:
        return False, "failed"
    output = (result.stdout + "\n" + result.stderr).strip()
    match = VERSION_RE.search(output)
    return True, match.group(0) if match else "verified"


def verify_versions() -> int:
    issues, agents, search_path = _diagnose()
    if not search_path:
        return 1
    all_ok = not issues
    node, npm = _resolve("node", search_path), _resolve("npm", search_path)
    with tempfile.TemporaryDirectory(prefix="pga-agent-version-") as home:
        for name, binary in (("Node.js", node), ("npm", npm)):
            if not binary:
                continue
            ok, version = _version([binary, "--version"], search_path, 5, home, npm=(name == "npm"))
            print(f"{name} version: {version if ok else 'failed'}")
            if name == "Node.js" and ok:
                parts = re.match(r"v?(\d+)\.(\d+)", version)
                if not parts or int(parts.group(1)) < 22:
                    print("Node.js requirement: version 22 or newer needed")
                    ok = False
            all_ok = all_ok and ok
            if name == "Node.js" and ok:
                try:
                    probe = subprocess.run([binary, "-p", "process.platform"], capture_output=True,
                                           text=True, timeout=5,
                                           env={"PATH": search_path, "HOME": home, "LANG": "C"}, check=False)
                    platform_ok = probe.returncode == 0 and probe.stdout.strip() == "linux"
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    platform_ok = False
                print(f"Node.js platform: {'linux' if platform_ok else 'not Linux'}")
                all_ok = all_ok and platform_ok

        if AGENTS_FILE.exists():
            config = _read_yaml(AGENTS_FILE)
            for name, agent in config["agents"].items():
                if not isinstance(agent, dict):
                    continue
                adapter = str(agent.get("adapter") or "")
                managed_binary = MANAGED_VERSIONS.get(adapter)
                if not managed_binary:
                    continue
                token = _agent_token(agent.get("command"), LOCAL_BINARIES[adapter])
                if token != managed_binary and Path(token).name != managed_binary:
                    # Only known package binaries are ever executed by --version.
                    continue
                candidate = _resolve(managed_binary, search_path)
                prefix_bin = Path.home() / ".local" / "share" / "pga-tools" / "npm" / "bin"
                display_name = {"claude_local": "Claude", "codex_local": "Codex", "gemini_local": "Gemini"}[adapter]
                if not candidate or Path(candidate).parent != prefix_bin:
                    print(f"{display_name} CLI version: skipped (not a managed vendor CLI)")
                    continue
                ok, version = _version([candidate, "--version"], search_path, 5, home)
                print(f"{display_name} CLI version: {version if ok else 'failed'}")
                all_ok = all_ok and ok
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate or narrowly repair local PGA agent commands.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="read-only service PATH and agent command check")
    action.add_argument("--version", action="store_true", help="probe Node/npm and selected managed vendor CLI versions")
    action.add_argument("--repair", action="store_true", help="replace only Windows-mounted local CLI command paths")
    options = parser.parse_args(argv)
    try:
        if options.repair:
            count = repair_agents()
            print(f"Agent command repair: {'updated' if count else 'no changes needed'} ({count} command(s)); no service restart performed")
            return 0
        if options.version:
            return verify_versions()
        issues, _, _ = _diagnose()
        print("Agent setup check: " + ("pass" if not issues else "needs attention"))
        return 0 if not issues else 1
    except AgentSetupError as exc:
        print(f"Agent setup: {exc}", file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
