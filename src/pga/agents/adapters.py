"""Adapters: how each kind of agent is reached.

Local CLIs run non-interactively inside the task's workspace, with permissions mapped onto each tool's own
safety switches. 自动 (the default) lets it act on its own and holds back only what is risky: Claude Code's auto mode,
Codex's workspace-write sandbox. Only 完全 (full access, which you choose per conversation or project) opens them all the way, as the tool
does in your own terminal; read-only and write keep their sandboxes:

    claude_local   Claude Code   `claude -p --output-format json`      read_only: Read/Glob/Grep/Web*  · write: +Edit/Write, no Bash
    codex_local    Codex CLI     `codex exec --json -s <sandbox>`      read_only: -s read-only        · write: -s workspace-write · full: -s danger-full-access
    hermes_local   Hermes Agent  `hermes chat --query-file - -Q`       dangerous commands stay behind Hermes' approval (never --yolo)
    gemini_local   Gemini CLI    `gemini -p`
    dsh_acp        DeepSeek Harness  `dsh --profile acp` (ACP v1, stdio JSON-RPC): one persistent harness session per
                                     conversation — its permissions come from PGA's level, its sandbox from the workspace
    opencode_local OpenCode      `opencode run`
    process        any command: the prompt arrives on stdin, the answer is stdout
    http           any webhook: POST {"task": …} → {"text": …, "data": …}
    llm            PGA's own configured model (Settings → 模型与 API), at a tier

Where an agent offers something more direct, `links.py` uses it first and these commands are the fallback: Codex runs
in its app server, a conversation with Claude Code / CodeBuddy stays in one running session, Hermes is reached
through its local API server, and Claude through the Anthropic API when a working key is set.
"""

from __future__ import annotations

import dataclasses
import collections
import json
import logging
import os
import queue
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from pga.llm import antigravity
from pga.agents import acp_options
from pga.agents.base import AUTO, FULL, READ_ONLY, WORKSPACE_WRITE, Adapter, AgentError, AgentResult, AgentTask


@lru_cache(maxsize=32)
def _version(binary: str) -> str:
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=8, env=cli_env(binary))
        text = (out.stdout or "").strip() or (out.stderr or "").strip()
        return text.splitlines()[0][:80] if text else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _prompt(task: AgentTask) -> str:
    parts = [task.system.strip()] if task.system.strip() else []
    parts.append(task.prompt.strip())
    if task.meta.get("images"):                       # a one-off CLI reads the pictures from disk itself
        parts.append("The user attached image(s); look at them before answering:\n" + "\n".join(f"- {p}" for p in task.meta["images"]))
    if task.want_json:
        parts.append("Reply with JSON only.")
    return "\n\n".join(parts)


COMMON_CLI_DIRS = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "~/.local/bin",
    "~/.npm-global/bin",
    "~/.local/share/pga-tools/node/bin",
    "~/.local/share/pga-tools/npm/bin",
)


def cli_env(exe: str | None = None, base: dict[str, str] | None = None) -> dict[str, str]:
    """Ensure PATH includes the CLI's own directory and common user bin dirs (needed under launchd/systemd)."""
    env = dict(os.environ if base is None else base)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    extras = [os.path.dirname(exe)] if exe and os.path.isabs(exe) else []
    extras.extend(os.path.expanduser(d) for d in COMMON_CLI_DIRS)
    for d in extras:
        if d and d not in parts and os.path.isdir(d):
            parts.append(d)
    env["PATH"] = os.pathsep.join(parts)
    return env


def find_cli_binary(configured: str | None, fallback_binary: str = "") -> str | None:
    """Resolve a CLI binary across desktop-bundled paths, PATH, and common user bin dirs.

    If `configured` points to a macOS `/Applications/...` bundle that is absent on a clean machine,
    fall back to `fallback_binary` so standalone CLIs (`codex`, `codebuddy`, `gemini`, `claude`)
    work without installing desktop apps. Explicit custom/test paths outside `/Applications/` are
    respected as-is.
    """
    candidates: list[str] = []
    raw = os.path.expanduser(str(configured or "").strip())
    if raw:
        candidates.append(raw)
    fb = os.path.expanduser(str(fallback_binary or "").strip())
    if fb and (not raw or raw == fb or raw.startswith("/Applications/")):
        if fb not in candidates:
            candidates.append(fb)
    for cand in candidates:
        hit = shutil.which(cand)
        if hit:
            return hit
        if os.path.isabs(cand):
            if os.path.exists(cand):
                return cand
            continue
        for d in COMMON_CLI_DIRS:
            p = os.path.join(os.path.expanduser(d), cand)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


class CLIAdapter(Adapter):
    """A local command-line agent."""
    binary = ""
    strip_env: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()           # read from pga/.env (Settings), passed to the CLI, never shown or logged

    def secret_map(self) -> dict[str, str]:
        """Env var the CLI reads → the key it is stored under in pga/.env. A second copy of an agent (claude-2) keeps its
        own token under its own key (`secret_keys`), and the CLI still gets it under the name it expects."""
        names = list(self.secrets) + [str(x) for x in (self.config.get("secret_env") or [])]
        alias = self.config.get("secret_keys") or {}
        return {n: str(alias.get(n) or n) for n in names}

    def secret_names(self) -> list[str]:
        """The keys you can set for this agent (Settings / its card): its CLI tokens, and its API key if it has one."""
        api = (self.config.get("api") or {}).get("key_env")
        return list(dict.fromkeys([*self.secret_map().values(), *([str(api)] if api else [])]))

    def secrets_set(self) -> dict[str, bool]:
        from pga.llm.catalog import get_key
        return {n: bool(get_key(n)) for n in self.secret_names()}

    def exe(self) -> str | None:
        return find_cli_binary(self.config.get("command"), self.binary)

    def routable(self) -> tuple[bool, str]:
        exe = self.exe()
        return bool(exe), exe or "command not found"

    def available(self) -> tuple[bool, str]:
        exe = self.exe()
        if not exe:
            return False, f"{self.config.get('command') or self.binary} not found on PATH"
        return True, _version(exe) or exe

    def command(self, task: AgentTask, exe: str) -> list[str]:
        raise NotImplementedError

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        return AgentResult(ok=True, text=stdout.strip())

    def progress(self, line: str, task: AgentTask) -> str | None:
        """What a line of output means to someone watching (shown live beside the planet). Plain text by default."""
        return line

    def env(self) -> dict[str, str]:
        env = cli_env(self.exe(), {k: v for k, v in os.environ.items() if k not in self.strip_env})
        env.update({k: str(v) for k, v in (self.config.get("env") or {}).items()})
        from pga.llm.catalog import get_key
        for name, stored in self.secret_map().items():          # never the API key: the CLI would bill it instead
            if get_key(stored):
                env[name] = get_key(stored)
        return env

    def linked(self) -> bool:
        """Use the richer link (app server, session, API) unless the agent is set to `connect: cli`."""
        return str(self.config.get("connect", "auto")) != "cli"

    def _run(self, task: AgentTask) -> AgentResult:
        exe = self.exe()
        if not exe:
            raise AgentError(f"{self.binary} is not installed")
        env = self.env()
        cwd = task.workspace or tempfile.mkdtemp(prefix="pga-agent-")
        from pga.agents import live
        from pga.agents.links import pump_lines
        lid = task.meta.get("live_id")
        from pga.agents import links
        key = task.meta.get("native_chat_key")
        sid = None
        if key and self.type == "codex_local":
            sid = links.thread_for(self.name, key)
        elif key and self.type != "process":
            sid = links.session_for(self.name, key)
        if sid and not task.meta.get("resume_text"):
            text = links._resume_text(task, sid)
            task = dataclasses.replace(task, prompt=text)
        cmd = self.command(task, exe)
        if key and self.type in ("claude_local", "codebuddy_local", "codex_local"):
            cmd = [arg for arg in cmd if arg not in ("--ephemeral", "--no-session-persistence")]
        if sid:
            if self.type == "codex_local":
                cmd[-1:] = ["resume", sid, "-"]
            elif self.type == "antigravity_local":
                cmd += ["--conversation", sid]
            elif self.type == "opencode_local":
                cmd[2:2] = ["--session", sid]
            elif self.type != "process" and "--resume" not in cmd:
                cmd += ["--resume", sid]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, cwd=cwd, bufsize=1)
        lines: queue.Queue = queue.Queue()
        err: collections.deque[str] = collections.deque(maxlen=40)

        def feed() -> None:
            try:
                p.stdin.write(self.stdin(task))
                p.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        threading.Thread(target=feed, daemon=True).start()
        def read_stderr() -> None:
            # stderr is diagnostic context; retaining only its tail prevents a noisy
            # subprocess from growing PGA's memory use without bound.
            pump_lines(p.stderr, err.append)

        def read_stdout() -> None:
            try:
                pump_lines(p.stdout, lines.put)
            finally:
                lines.put(None)

        threading.Thread(target=read_stderr, daemon=True).start()
        threading.Thread(target=read_stdout, daemon=True).start()
        out: list[str] = []
        deadline = task.response_deadline()
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                p.kill()
                live.append(lid, f"\n（{task.timeout_s:.0f} 秒内没有完成）")
                return AgentResult(ok=False, status="TIMEOUT", error=f"no answer within {task.timeout_s:.0f}s")
            if live.stopped(lid):                              # you pressed stop: keep what it said so far
                p.kill()
                return AgentResult(ok=bool(live.text(lid).strip()), text=live.text(lid).strip(), status="STOPPED", error=None if live.text(lid).strip() else "你停止了生成", data={"stopped": True})
            try:
                line = lines.get(timeout=min(left, 0.5))
            except queue.Empty:
                continue
            if line is None:
                break
            out.append(line)
            try:
                shown = self.progress(line, task)
            except Exception:  # noqa: BLE001 - a display hiccup must not fail the run
                shown = None
            if shown:
                live.append(lid, shown[1:] if shown.startswith(RAW) else shown if shown.endswith("\n") else shown + "\n")
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
        time.sleep(0.05)
        stdout, stderr = "".join(out), "".join(err)
        res = self.parse(stdout, stderr, task)
        if p.returncode != 0 and res.ok and not res.text:
            res.ok, res.status = False, "FAILED"
        if p.returncode != 0 and not res.ok and not res.error:
            res.error = (stderr + stdout)[-800:].strip() or f"exit code {p.returncode}"
        if key and sid and not res.ok and re.search(
            r"(?:session|conversation|thread)[^\n]{0,120}(?:not found|does not exist)|no conversation found",
            (res.error or "") + "\n" + stderr, re.IGNORECASE,
        ):
            if self.type == "codex_local":
                links._put("threads", f"{self.name}|{key}", None)
            else:
                links.forget_session(self.name, key)
        if key and res.ok and res.status == "SUCCEEDED" and self.type != "process":
            if sid and sid != res.session_id:
                if self.type == "codex_local":
                    links._put("threads", f"{self.name}|{key}", None)
                else:
                    links.forget_session(self.name, key)
                return AgentResult(ok=False, status="FAILED", error="原生会话未能恢复，请重新发送以载入聊天记录。")
            if res.session_id:
                if self.type == "codex_local":
                    links._put("threads", f"{self.name}|{key}", res.session_id)
                else:
                    links.remember_session(self.name, key, res.session_id, cwd)
        return res

    def stdin(self, task: AgentTask) -> str:
        return _prompt(task)


def _mcp_rules() -> str:
    """Allow rules for the MCP servers in your Claude Code config (~/.claude.json, user scope): ",mcp__a,mcp__b"."""
    try:
        servers = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8")).get("mcpServers") or {}
    except (OSError, ValueError):
        return ""
    return "".join(f",mcp__{name}" for name in servers if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(name)))


class ClaudeLocal(CLIAdapter):
    type, binary = "claude_local", "claude"
    strip_env = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")      # use the Claude subscription, not API billing
    # a background service cannot read the CLI's keychain login: `claude setup-token` makes a token for it
    secrets = ("CLAUDE_CODE_OAUTH_TOKEN",)

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages", "--max-turns", str(task.max_turns)]
        if task.meta.get("resume"):                   # carrying on a run that ran out of turns: the very same session
            cmd += ["--resume", str(task.meta["resume"])]
        elif not _pga_workspace(task):                # PGA's own folders keep the session, so its steps can be shown later
            cmd.append("--no-session-persistence")
        want = task.meta.get("mcp", task.permissions == FULL)   # your own MCP servers: on in a full-access project, else when you turn them on
        mcp = _mcp_rules() if want else ""
        if not want:
            cmd.append("--strict-mcp-config")
        for d in task.meta.get("read_dirs") or []:
            if isinstance(d, str) and os.path.isdir(d):
                cmd += ["--add-dir", d]
        if task.permissions == FULL:                  # you opened it up: like Claude Code in your terminal, edits accepted
            return cmd + ["--permission-mode", "bypassPermissions", "--allowedTools",
                          "Bash,Read,Edit,Write,MultiEdit,Glob,Grep,LS,WebSearch,WebFetch,NotebookEdit,Task,TodoWrite" + mcp] + self.choice_flags(task)
        if task.permissions == AUTO:                  # reads are allowed; writes/commands ask the PGA host
            return cmd + ["--permission-mode", "default", "--permission-prompt-tool", "stdio", "--allowedTools",
                          "Read,Glob,Grep,LS,WebSearch,WebFetch,TodoWrite"] + self.choice_flags(task)
        if task.permissions == WORKSPACE_WRITE:
            cmd += ["--permission-mode", "acceptEdits", "--allowedTools", "Read,Edit,Write,Glob,Grep" + mcp,
                    "--disallowedTools", "Bash,WebFetch,WebSearch,NotebookEdit"]
        else:
            cmd += ["--permission-mode", "default", "--allowedTools", "Read,Glob,Grep,WebSearch,WebFetch" + mcp,
                    "--disallowedTools", "Bash,Edit,Write,NotebookEdit"]
        return cmd + self.choice_flags(task)

    def choice_flags(self, task: AgentTask) -> list[str]:
        """The model and effort chosen for this question (or the agent's own), as CLI flags."""
        model = task.meta.get("model") or self.config.get("model")
        effort = task.meta.get("effort")
        if not effort and (not task.meta.get("model") or model == self.config.get("model")):
            effort = self.config.get("effort")
        return (["--model", str(model)] if model else []) + (["--effort", str(effort)] if effort else [])

    def stdin(self, task: AgentTask) -> str:
        return task.meta.get("resume_text") or _prompt(task)

    def session_command(self, task: AgentTask, exe: str, resume: str | None) -> list[str]:
        """The same command kept running: one user message per stdin line, a `result` event after each."""
        cmd = [c for c in self.command(task, exe) if c != "--no-session-persistence"] + ["--input-format", "stream-json"]
        return cmd + (["--resume", resume] if resume else [])

    def _run(self, task: AgentTask) -> AgentResult:
        from pga.agents import links
        if (self.linked() and not task.meta.get("native_chat_key") and task.permissions == READ_ONLY and not task.meta.get("project") and self.config.get("api")
                and links.api_ok(self.name)):
            try:
                return links.api_chat(self, task)
            except links.LinkDown as exc:
                from pga.agents import live
                live.append(task.meta.get("live_id"), f"（API 不可用：{exc}，改用命令行）\n")
        if self.linked() and task.meta.get("conversation"):
            try:
                return links.StreamSession.ask(self, task)
            except links.LinkDown:
                pass
        if task.permissions == AUTO:
            return AgentResult(ok=False, status="FAILED", error="审批连接不可用，请恢复 agent 连接后重试；未执行操作")
        return self._go_on(task, super()._run(task))

    def _go_on(self, task: AgentTask, res: AgentResult, rounds: int = 8) -> AgentResult:
        """claude -p that ran into its turn limit is not done: resume that very session with "continue" (each round gets a
        fresh budget), joining what each round said. Only where the session was kept (PGA's own folders)."""
        said = [res.text] if res.text else []
        for _ in range(rounds):
            sid = (res.data or {}).get("session")
            if res.ok or not hit_turn_limit(res) or not sid or self.type != "claude_local":
                break
            log.info("%s hit its turn limit: resuming session %s", self.name, sid)
            res = super()._run(dataclasses.replace(task, meta={**task.meta, "resume": sid, "resume_text": CONTINUE_TEXT}))
            if res.text:
                said.append(res.text)
        if len(said) > 1:
            res.text = "\n\n".join(said)
        return res

    def progress(self, line: str, task: AgentTask) -> str | None:
        return _stream_json_progress(line, task)

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        d, said, model = None, [], None
        for line in stdout.splitlines():                       # stream-json: the last "result" event is the answer
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "system" and ev.get("model"):
                model = str(ev["model"])                       # the model that actually answers
            if isinstance(ev, dict) and ev.get("type") == "result":
                d = ev
            elif isinstance(ev, dict) and ev.get("type") == "assistant":
                said += [b.get("text", "") for b in (ev.get("message") or {}).get("content") or [] if isinstance(b, dict) and b.get("type") == "text"]
        if d is None:
            try:
                d = json.loads(stdout or "{}")                   # a single JSON object (older CLIs)
            except json.JSONDecodeError:
                d = None
        if not isinstance(d, dict) or not d:
            text = "\n".join(x for x in said if x).strip() or stdout.strip()[-20000:]
            return AgentResult(ok=bool(text), text=text, error=None if text else stderr[-500:])
        text = str(d.get("result") or "")
        ok = not d.get("is_error") and d.get("subtype", "success") == "success"
        why = (text or "; ".join(str(e) for e in d.get("errors") or [] if e)          # the reason, not just "error_during_execution"
               or "\n".join(x for x in said if x).strip() or d.get("subtype") or "error")
        if not model and isinstance(d.get("modelUsage"), dict) and d["modelUsage"]:
            model = max(d["modelUsage"].items(), key=lambda kv: (kv[1] or {}).get("outputTokens", 0) if isinstance(kv[1], dict) else 0)[0]
        # the CLI reports an API-equivalent cost even on a subscription login (PGA strips API keys from its env), so it is
        # kept as information only: it is not money spent and must not count toward the daily cost cap
        return AgentResult(ok=ok, text=text, status="SUCCEEDED" if ok else "FAILED", cost_usd=None,
                           session_id=d.get("session_id"), error=None if ok else why[:500], model=model,
                           data={"turns": d.get("num_turns"), "notional_cost_usd": d.get("total_cost_usd"),
                                 **({"model_usage": d["modelUsage"]} if isinstance(d.get("modelUsage"), dict) else {}),
                                 **({"max_turns": True} if d.get("subtype") == "error_max_turns" else {}),
                                 **({"session": d["session_id"]} if d.get("session_id") and _pga_workspace(task) else {}),
                                 **({"usage": {k: d["usage"].get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")}}
                                    if isinstance(d.get("usage"), dict) else {}),
                                 **({"effort": task.meta.get("effort")} if task.meta.get("effort") else {})})


class CodebuddyLocal(ClaudeLocal):
    """WorkBuddy's bundled CodeBuddy CLI: same print-mode contract as Claude Code. Office work writes its files
    (documents, tables, slides as Markdown/CSV/HTML) into the task's own workspace; no shell."""
    type, binary = "codebuddy_local", "codebuddy"
    strip_env = ()
    secrets = ("CODEBUDDY_API_KEY",)

    def env(self) -> dict[str, str]:
        env = super().env()
        # WorkBuddy app bundles may only contain the lite module. Use the
        # launcher's product-aware entry point for both discovery and real turns.
        exe = self.exe()
        if exe:
            dist = Path(exe).parent.parent / "dist"
            if (dist / "codebuddy-lite-wb.mjs").is_file() and not (dist / "codebuddy-headless.js").exists():
                env["CODEBUDDY_FORCE_LITE_WB_BUNDLE"] = "1"
        return env

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--max-turns", str(task.max_turns)]
        if not _pga_workspace(task):                  # PGA's own folders keep the session, so its steps can be shown later
            cmd.append("--no-session-persistence")
        if task.permissions == FULL:
            return cmd + ["--permission-mode", "bypassPermissions", "--tools", "Read,Write,Edit,Bash,Glob,Grep,WebSearch,WebFetch"] + self.choice_flags(task)
        cmd.append("--strict-mcp-config")
        if task.permissions in (AUTO, WORKSPACE_WRITE):      # CodeBuddy has no auto mode: edits accepted, no shell
            cmd += ["--permission-mode", "acceptEdits", "--tools", "Read,Write,Edit,Glob,Grep,WebSearch,WebFetch"]
        else:
            cmd += ["--permission-mode", "default", "--tools", "Read,Glob,Grep,WebSearch,WebFetch"]
        return cmd + self.choice_flags(task)

    LOGIN = "WorkBuddy CLI 未登录或登录已过期：在终端运行一次 codebuddy 并输入 /login，或在设置里填 CODEBUDDY_API_KEY"

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        if not stdout.strip() and "Authentication required" in stderr:
            return AgentResult(ok=False, status="FAILED", error=self.LOGIN)
        r = super().parse(stdout, stderr, task)
        if not r.ok and "Authentication required" in (r.error or ""):   # newer CLIs report it inside the stream
            r.error = self.LOGIN
        return r


class CodexLocal(CLIAdapter):
    type, binary = "codex_local", "codex"

    def server_command(self, full: bool = False) -> list[str]:
        cmd = [self.exe() or self.binary, "app-server"]
        for feature in self.config.get("disable") or []:
            if full and feature == "shell_tool":
                continue
            cmd += ["--disable", str(feature)]
        return cmd

    def _run(self, task: AgentTask) -> AgentResult:
        from pga.agents import links
        if peer := task.meta.get("workspace_peer"):
            try:
                srv = links.CodexServer.get(self, full=task.permissions in (AUTO, FULL), workspace_peer=peer)
                with srv.active_turn():
                    return srv.turn(self, task)
            except links.RpcRejected as exc:
                method, _, reason = str(exc).partition(": ")
                if method in ("environment/add", "environment/info") and "exec-server transport closed" in reason:
                    message = ("远端执行器在工作区握手时断开。请在目标机检查对发起设备的执行授权，"
                               "以及 PGA 服务用户能否启动 codex exec-server。")
                elif method in ("environment/add", "environment/info", "initialize", "config/read",
                                "thread/start", "thread/resume", "turn/start"):
                    message = f"Codex 拒绝了设备工作区请求（{method}）。请核对两端工作区 CLI 版本。"
                else:
                    message = "Codex 拒绝了设备工作区请求。请检查目标设备执行器。"
                return AgentResult(ok=False, status="FAILED", error=message)
            except (links.LinkDown, OSError, ValueError) as exc:
                # A device-bound turn must never enter the local CLI retry path.
                return AgentResult(ok=False, status="FAILED", error=f"设备工作区连接失败（{type(exc).__name__}）。请检查两端 PGA 和 Codex 版本、iroh 连通性及目标设备的执行授权。")
        if self.linked():
            try:
                srv = links.CodexServer.get(self, full=task.permissions in (AUTO, FULL))
            except links.LinkDown:
                srv = None                                     # cannot start the app server: one-off `codex exec`
            if srv is not None:
                try:
                    with srv.active_turn():
                        result = srv.turn(self, task)
                    # Discovery fails before execution. A fresh CLI can recover a
                    # stale app-server route; do not replay ordinary task failures.
                    if (not result.ok and not result.text and result.status == "FAILED"
                            and (result.error or "").strip() == "workspace routing discovery failed"
                            and task.permissions != AUTO):
                        from pga.agents import live
                        live.append(task.meta.get("live_id"), "（工作目录路由初始化失败，使用独立 Codex 连接重试）\n")
                    else:
                        return result
                except links.LinkDown as exc:                  # the thread or turn never started: same work, one-off
                    from pga.agents import live
                    live.append(task.meta.get("live_id"), f"（app-server：{exc}，改用 codex exec）\n")
        if task.permissions == AUTO:
            return AgentResult(ok=False, status="FAILED", error="审批连接不可用，请恢复 app-server 连接后重试；未执行操作")
        return super()._run(task)

    def command(self, task: AgentTask, exe: str) -> list[str]:
        task.meta["_codex_out"] = out = os.path.join(task.workspace or tempfile.gettempdir(), f".codex-last-{os.getpid()}-{id(task)}.txt")
        sandbox = "danger-full-access" if task.permissions == FULL else "workspace-write" if task.permissions in (AUTO, WORKSPACE_WRITE) else "read-only"   # 完全: as in your terminal
        cmd = [exe, "exec", "--json", "--skip-git-repo-check", *([] if _pga_workspace(task) else ["--ephemeral"]), "-s", sandbox, "-o", out]
        if task.workspace:
            cmd += ["-C", task.workspace]
        model = task.meta.get("model") or self.config.get("model")
        effort = task.meta.get("effort")
        if not task.meta.get("model") or model == self.config.get("model"):
            effort = effort or self.config.get("reasoning")
        if model:
            cmd += ["-m", str(model)]
        if effort:
            cmd += ["-c", "model_reasoning_effort=" + json.dumps(str(effort))]
        for feature in self.config.get("disable") or []:       # e.g. memories (no reading ~/.codex/memories), shell_tool
            if task.permissions == FULL and feature == "shell_tool":
                continue                                         # a project you opened up: it may run commands there
            cmd += ["--disable", str(feature)]
        return cmd + ["-"]

    def progress(self, line: str, task: AgentTask) -> str | None:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return None
        item = ev.get("item") if isinstance(ev, dict) else None
        lid = task.meta.get("live_id")
        if (ev.get("type") in ("item.started", "item.completed") and isinstance(item, dict)
                and item.get("type") == "mcp_tool_call"):
            from pga.agents import live
            live.codex_tool_step(lid, item, completed=ev["type"] == "item.completed")
            return None
        if ev.get("type") == "item.started" and isinstance(item, dict):
            from pga.agents import live
            kind = item.get("type") or item.get("item_type")
            if kind == "file_change":
                live.file_change(lid, item, completed=False)
                return None
            if kind in ("command_execution", "local_shell_call"):
                cmd = " ".join(str(item.get("command") or "").split())[:200]
                live.step(lid, {"t": "tool", "tool": "Bash", "id": item.get("id") or f"codex-cmd-{id(item)}",
                                "title": cmd, **({"sandbox": True} if task.permissions != FULL else {})})
                return None
        if ev.get("type") == "item.completed" and isinstance(item, dict):
            from pga.agents import live
            kind = item.get("type") or item.get("item_type")
            if kind in ("agent_message", "assistant_message"):
                return str(item.get("text") or "")
            if kind == "reasoning":
                rtext = str(item.get("text") or item.get("summary") or "").strip()
                if rtext and lid:
                    live.step_think_done(lid, call=str(item.get("id") or "") or None, text=rtext)
                return None if lid else ("（思考）" + rtext[:400])
            if kind == "file_change":
                return "→ Edit " + live.file_change(lid, item, completed=True)
            if kind in ("command_execution", "local_shell_call"):
                cmd = " ".join(str(item.get("command") or "").split())[:200]
                call_id = str(item.get("id") or "")
                ec = item.get("exit_code") if "exit_code" in item else item.get("exitCode")
                ec_int = int(ec) if isinstance(ec, int) and not isinstance(ec, bool) else None
                out_text = str(item.get("aggregated_output") or item.get("output") or "")
                if lid:
                    if not call_id:
                        call_id = f"codex-cmd-{id(item)}"
                        live.step(lid, {"t": "tool", "tool": "Bash", "id": call_id, "title": cmd,
                                        **({"sandbox": True} if task.permissions != FULL else {})})
                    elif not any(s.get("id") == call_id for s in (live._RUNS.get(lid) or {}).get("steps") or []):
                        live.step(lid, {"t": "tool", "tool": "Bash", "id": call_id, "title": cmd,
                                        **({"sandbox": True} if task.permissions != FULL else {})})
                    if out_text:
                        live.step_output(lid, call_id, out_text)
                    live.step_done(lid, call_id, error=bool(ec_int) or item.get("status") == "failed", exit_code=ec_int)
                return "$ " + cmd   # one line: a heredoc must not spill into the words
            if kind == "web_search":
                qtext = str(item.get("query") or "")[:200]
                if lid:
                    live.step(lid, {"t": "tool", "tool": "WebSearch", "id": item.get("id") or f"codex-web-{id(item)}",
                                    "secs": 0, "title": qtext})
                return "（搜索）" + qtext
        if ev.get("type") in ("error", "turn.failed"):
            return "错误：" + str(ev.get("message") or ev.get("error") or "")[:300]
        return None

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        text = ""
        try:
            out = Path(task.meta.get("_codex_out", ""))
            text = out.read_text(encoding="utf-8").strip()
            out.unlink(missing_ok=True)
        except OSError:
            pass
        usage, err, thread = None, None, None
        for line in stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                usage = ev.get("usage") or usage
                if ev.get("type") == "thread.started":
                    thread = ev.get("thread_id") or thread
                if ev.get("type") in ("error", "turn.failed"):
                    err = str(ev.get("message") or ev.get("error") or ev)[:500]
        return AgentResult(ok=bool(text) and not err, text=text, error=err, status="SUCCEEDED" if text and not err else "FAILED",
                           session_id=thread, data={**({"usage": usage} if usage else {}), **({"thread": thread} if thread and _pga_workspace(task) else {})})


log = logging.getLogger(__name__)
CONTINUE_TEXT = "Continue exactly where you stopped and finish the task. Do not repeat what is already done."


def hit_turn_limit(res: AgentResult) -> bool:
    """The run stopped at its turn limit (not a real failure): the work can go on in the same session."""
    return bool((res.data or {}).get("max_turns")) or "maximum number of turns" in (res.error or "").lower()


def _pga_workspace(task: AgentTask) -> bool:
    """The run works in one of PGA's own folders: its session is kept (it stays out of your imported history)."""
    from pga.hub.connectors import pga_started
    ws = str(task.workspace or "")
    return bool(ws) and pga_started(ws) and not ws.startswith(("/private/tmp", "/tmp", "/var/folders", "/private/var/folders"))


RAW = "\x00"                                  # a progress piece to append as it is (a token stream), not as a line


def _stream_json_progress(line: str, task: AgentTask | None = None) -> str | None:
    """Claude Code / CodeBuddy stream-json: the assistant's words (token by token with --include-partial-messages),
    and a short note for each tool it uses."""
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        return None
    lid = task.meta.get("live_id") if task is not None else None
    if isinstance(ev, dict) and ev.get("type") == "stream_event":
        e = ev.get("event") or {}
        d = e.get("delta") or {}
        if e.get("type") == "content_block_delta" and d.get("type") == "thinking_delta" and d.get("thinking"):
            if lid:
                from pga.agents import live
                live.step_think_delta(lid, str(d["thinking"]))
            return None
        if e.get("type") == "content_block_stop" and lid:
            from pga.agents import live
            live.step_think_done(lid)
            return None
        if e.get("type") == "content_block_delta" and d.get("type") == "text_delta" and d.get("text"):
            if task is not None:
                task.meta["_streamed"] = True
            return RAW + d["text"]
        if e.get("type") == "message_stop" and task is not None and task.meta.get("_streamed"):
            return RAW + "\n"
        return None
    if isinstance(ev, dict) and ev.get("type") == "system" and ev.get("subtype") == "init":    # where and how it runs
        from pga.agents import live
        live.set_extra(lid, "env", {"model": ev.get("model"), "cwd": ev.get("cwd"), "permission": ev.get("permissionMode"),
                                    "tools": len(ev.get("tools") or []), "session": ev.get("session_id"),
                                    "mcp": [m.get("name") for m in ev.get("mcp_servers") or [] if isinstance(m, dict)]})
        return None
    if isinstance(ev, dict) and ev.get("type") == "result" and isinstance(ev.get("usage"), dict):
        from pga.agents import live
        live.set_extra(lid, "usage", ev["usage"])
        return None
    if isinstance(ev, dict) and ev.get("type") == "user" and lid:            # a tool came back: its time, failure, screenshots
        _stream_json_results(lid, ev)
        return None
    if not isinstance(ev, dict) or ev.get("type") != "assistant":
        return None
    if isinstance((ev.get("message") or {}).get("usage"), dict):            # tokens so far, message by message
        from pga.agents import live
        live.set_extra(lid, "usage", ev["message"]["usage"])
    out = []
    streamed = bool(task is not None and task.meta.get("_streamed"))   # the words already came token by token
    for b in (ev.get("message") or {}).get("content") or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and b.get("text") and not streamed:
            out.append(b["text"])
        elif b.get("type") == "thinking" and str(b.get("thinking") or "").strip() and lid:
            from pga.agents import live
            live.step_think_done(lid, text=str(b["thinking"]).strip()[:4000])
        elif b.get("type") == "tool_use":
            arg = b.get("input") or {}
            if lid:
                from pga.agents import live
                from pga.hub.steps import diff_stat, explicit_summary_of, line_range_of, title_of, tool_parts
                from pga.agents.code_progress import tool_stats
                raw_name = str(b.get("name") or "")
                tool, server = tool_parts(raw_name)
                row = {"t": "tool", "tool": tool, **({"server": server} if server else {}), "id": str(b.get("id") or ""),
                       "title": title_of(raw_name, arg)}
                if lr := line_range_of(raw_name, arg):
                    row["lines"] = lr
                if sm := explicit_summary_of(raw_name, arg):
                    row["summary"] = sm
                if (df := diff_stat(tool, arg)) and any(df):
                    row["diff"] = df
                if tool in ("Bash", "BashOutput", "shell", "terminal", "exec_command") and task is not None and task.permissions != FULL:
                    row["sandbox"] = True
                live.step(lid, row, code=tool_stats(tool, arg))
            if b.get("name") == "TodoWrite" and isinstance(arg.get("todos"), list):
                from pga.agents import live
                live.set_extra(lid, "todos", [{"content": str(t.get("content") or ""), "status": t.get("status")} for t in arg["todos"] if isinstance(t, dict)])
            hint = (arg.get("file_path") or arg.get("pattern") or arg.get("query") or arg.get("url") or arg.get("command")
                    or arg.get("description") or "")
            out.append(f"→ {b.get('name')} {' '.join(str(hint).split())[:120]}".rstrip())   # one line, or its rest reads as the answer
    return "\n".join(out) or None


def _stream_json_results(lid: str, ev: dict) -> None:
    import base64

    from pga.agents import live
    from pga.hub.steps import _plain, exit_code_of
    for b in (ev.get("message") or {}).get("content") or []:
        if not isinstance(b, dict) or b.get("type") != "tool_result":
            continue
        pics = []
        for x in b.get("content") if isinstance(b.get("content"), list) else []:
            src = x.get("source") if isinstance(x, dict) and x.get("type") == "image" else None
            if isinstance(src, dict) and src.get("type") == "base64" and src.get("data"):
                try:
                    pics.append((base64.b64decode(src["data"]), str(src.get("media_type") or "image/png")))
                except (ValueError, TypeError):
                    pass
        call_id = str(b.get("tool_use_id") or "")
        out_text = _plain(b.get("content"))
        if out_text:
            live.step_output(lid, call_id, out_text[:4000])
        ec = exit_code_of(out_text)
        live.step_done(lid, call_id, error=bool(b.get("is_error")), exit_code=ec, images=pics)


class HermesLocal(CLIAdapter):
    type, binary = "hermes_local", "hermes"
    secrets = ("HERMES_API_SERVER_KEY",)        # the key of Hermes' local API server (its API_SERVER_KEY)

    def env(self) -> dict[str, str]:
        return {**super().env(), "NO_COLOR": "1", "TERM": "dumb", "PYTHONIOENCODING": "utf-8"}

    def _run(self, task: AgentTask) -> AgentResult:
        task.meta.pop("_hermes_progress", None)
        from pga.agents import links
        if self.linked() and task.permissions == READ_ONLY and not task.meta.get("project"):
            api = links.HermesApi.of(self.config)
            if api.usable():
                try:
                    return api.run(self, task)
                except links.LinkDown:
                    pass
        return super()._run(task)

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = [exe, "chat", "--query-file", "-", "-Q", "--format", "stream-json", "--max-turns", str(task.max_turns)]
        if task.workspace:
            cmd += ["--in", task.workspace]
        from pga.agents.hermes import selection
        chosen = selection(self.config, task.meta)
        for key, flag in (("model", "-m"), ("provider", "--provider"), ("effort", "--reasoning")):
            if chosen[key]:
                cmd += [flag, chosen[key]]
        return cmd

    def progress(self, line: str, task: AgentTask) -> str | None:
        from pga.agents.hermes import event_from_line, progress_event
        event = event_from_line(line)
        # Diagnostics and terminal refresh sequences are not assistant prose.
        return progress_event(event, task) if event else None

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        from pga.agents.hermes import parse_output
        return parse_output(stdout, stderr)


class GeminiLocal(CLIAdapter):
    type, binary = "gemini_local", "gemini"
    secrets = ("GEMINI_API_KEY",)                    # one key per account (Google AI Studio); a copy gets its own

    def env(self) -> dict[str, str]:
        env = super().env()
        env.setdefault("GEMINI_CLI_TRUST_WORKSPACE", "true")
        if not env.get("GEMINI_API_KEY") and not env.get("GOOGLE_GENAI_USE_VERTEXAI"):
            gemini_dir = Path.home() / ".gemini"
            if (gemini_dir / "oauth_creds.json").exists() or (gemini_dir / "google_accounts.json").exists():
                env.setdefault("GOOGLE_GENAI_USE_GCA", "true")
        return env

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = [exe, "-p", "Answer the request given on standard input.", "--output-format", "json"]
        cfg_mode = str(self.config.get("approval_mode") or "").strip()
        if task.permissions == FULL:
            cmd += ["--approval-mode", "yolo"]
        elif task.permissions in (AUTO, WORKSPACE_WRITE):
            cmd += ["--approval-mode", cfg_mode if cfg_mode in ("default", "auto_edit") else "auto_edit"]
        else:
            cmd += ["--approval-mode", "default"]
        if self.config.get("sandbox"):
            cmd.append("-s")
        model = task.meta.get("model") or self.config.get("model")
        if model:
            cmd += ["-m", str(model)]
        return cmd

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        import re as _re
        out = (stdout or "").strip()
        clean_err = _re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stderr or "").strip()
        combined = out + clean_err
        if "API key not valid" in combined or "API_KEY_INVALID" in combined:
            return AgentResult(ok=False, status="FAILED", error="Gemini API 密钥无效，请更新此通道的 GEMINI_API_KEY。")
        if "UNSUPPORTED_CLIENT" in combined or "no longer supported for Gemini Code Assist for individuals" in combined:
            return AgentResult(ok=False, status="FAILED", error="Google 已停止此账号通过 Gemini CLI OAuth 访问，请在 Gemini 通道设置中填写 GEMINI_API_KEY。")
        try:
            d = json.loads(out)
        except json.JSONDecodeError:
            d = None
        if isinstance(d, dict):
            if d.get("error"):
                err = d["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                return AgentResult(ok=False, status="FAILED", error=str(msg)[:500])
            text = str(d.get("response") or d.get("result") or d.get("text") or "").strip()
            model = None
            stats = (d.get("stats") or {}).get("models") if isinstance(d.get("stats"), dict) else None
            if isinstance(stats, dict) and stats:
                model = next(iter(stats.keys()))
            return AgentResult(ok=bool(text), text=text, model=model, session_id=d.get("session_id"),
                               status="SUCCEEDED" if text else "FAILED",
                               error=None if text else (clean_err[-500:] or "empty response"))
        return AgentResult(ok=bool(out), text=out, status="SUCCEEDED" if out else "FAILED",
                           error=None if out else (clean_err[-500:] or "no output"))


class AntigravityLocal(CLIAdapter):
    type, binary = "antigravity_local", "agy"
    secrets = ("GEMINI_API_KEY",)

    def command(self, task: AgentTask, exe: str) -> list[str]:
        prompt = _prompt(task)
        use_stdin = len(prompt) > 32_000
        task.meta["_agy_use_stdin"] = use_stdin
        cmd = [exe, "-p", "Answer the request given on standard input." if use_stdin else prompt, "--output-format", "stream-json"]
        cfg_mode = str(self.config.get("approval_mode") or "").strip()
        if task.permissions == FULL:
            cmd.append("--dangerously-skip-permissions")
        elif task.permissions == AUTO:
            if cfg_mode == "auto_edit":
                cmd.append("--mode=accept-edits")
            elif cfg_mode != "default":
                cmd.append("--mode=auto")
        elif task.permissions == WORKSPACE_WRITE:
            cmd.append("--mode=accept-edits")
        if task.permissions != FULL:
            allow = ["read_file(.)"]
            if task.permissions == AUTO and cfg_mode != "default":
                # Headless sessions cannot prompt for these routine diagnostic commands.
                allow.extend(["command(pwd)", "command(ls)", "command(agy --version)"])
            cmd += ["--settings", json.dumps({"permissions": {"allow": allow}}, separators=(",", ":"))]
        if self.config.get("sandbox"):
            cmd.append("--sandbox")
        model = task.meta.get("model") or self.config.get("model")
        effort = task.meta.get("effort") or self.config.get("effort")
        model = antigravity.model_id(str(model or ""), effort)
        if model:
            cmd += ["--model", model]
        if antigravity.has_embedded_effort(model) and not antigravity.is_orchestrator(model):
            effort = model.rpartition("-")[2]
        if effort and not antigravity.is_orchestrator(model):
            cmd += ["--effort", str(effort)]
        from pga.agents import live
        if antigravity.is_orchestrator(model):
            effective = "default"
        else:
            effective = model.rpartition("-")[2] if antigravity.has_embedded_effort(model) else effort
        live.set_extra(task.meta.get("live_id"), "effort", effective)
        task.meta["_agy_model"] = model
        return cmd

    def stdin(self, task: AgentTask) -> str:
        return _prompt(task) if task.meta.get("_agy_use_stdin") else ""

    def progress(self, line: str, task: AgentTask) -> str | None:
        from pga.agents import live

        event = json.loads(line)
        lid = task.meta.get("live_id")
        kind = event.get("event")
        if kind == "init":
            task.meta["_agy_sid"] = event.get("conversation_id")
            init = event.get("init") or {}
            model = init.get("model") or task.meta.get("_agy_model") or ""
            task.meta["_agy_model"] = model
            env = {"model": model, "cwd": init.get("cwd"), "permission": init.get("permission_mode"),
                   "session": event.get("conversation_id"), "tools": len(init.get("tools") or [])}
            if antigravity.has_embedded_effort(model):
                env["effort"] = model.rpartition("-")[2]
            live.set_extra(lid, "env", env)
        elif kind == "result":
            result = event.get("result") or {}
            if result.get("usage"):
                live.set_extra(lid, "usage", result["usage"])
        elif kind == "step_update":
            step = event.get("step_update") or {}
            if step.get("step_type") == "agent_response" and step.get("text_delta"):
                return RAW + step["text_delta"]
            if step.get("step_type") == "tool" and lid:
                call = str(step["step_index"])
                info = step.get("tool_info") or {}
                tool = step.get("tool_name") or info.get("name") or "tool"
                opened = task.meta.setdefault("_agy_open_tools", [])
                if call not in opened:
                    params = info.get("parameters") or {}
                    title = params.get("CommandLine") or params.get("AbsolutePath") or tool
                    live.step(lid, {"t": "tool", "id": call, "tool": tool, "title": title})
                    opened.append(call)
                if step.get("state") in ("DONE", "ERROR", "FAILED"):
                    if info.get("output"):
                        live.step_output(lid, call, str(info["output"])[:4000])
                    live.step_done(lid, call, error=step["state"] != "DONE" or bool(info.get("error")))
                    opened.remove(call)
        return None

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        import re as _re
        out = (stdout or "").strip()
        clean_err = _re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stderr or "").strip()
        d = None
        try:
            d = json.loads(out)
        except json.JSONDecodeError:
            for line in reversed(out.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        d = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
        if isinstance(d, dict):
            if d.get("event") == "result":
                d = d.get("result") or {}
                if d.get("status") != "SUCCESS":
                    return AgentResult(ok=False, status="FAILED", error=str(d.get("error") or d.get("status") or clean_err)[-500:])
            if d.get("error"):
                err = d["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                return AgentResult(ok=False, status="FAILED", error=str(msg)[:500])
            text = str(d.get("response") or d.get("result") or d.get("text") or "").strip()
            model = str(d.get("model") or task.meta.get("_agy_model") or "") or None
            sid = d.get("conversation_id") or task.meta.get("_agy_sid")
            return AgentResult(ok=bool(text), text=text, model=model, session_id=sid if task.meta.get("native_chat_key") else None,
                               status="SUCCEEDED" if text else "FAILED",
                               error=None if text else (clean_err[-500:] or "empty response"))
        return AgentResult(ok=bool(out), text=out, status="SUCCEEDED" if out else "FAILED",
                           error=None if out else (clean_err[-500:] or "no output"))


class DshAcp(CLIAdapter):
    """DeepSeek Harness as a local harness, over its Agent Client Protocol (ACP v1) stdio bridge.

    `dsh --profile acp` speaks newline-delimited JSON-RPC on stdin/stdout: one persistent harness session per
    conversation, ordered updates while it works (its words, its reasoning, each tool's lifecycle, context use),
    permission prompts the client answers, and a model / reasoning choice per session. Each run boots the bridge
    in the task's workspace — which is also the sandbox root — opens or resumes the conversation's session,
    streams its updates onto the live board, answers permission prompts from PGA's own permission level, then
    closes the session so its log is flushed for the next turn.
    """
    type, binary = "dsh_acp", "dsh"
    strip_env = ("DEEPSEEK_API_KEY",)                 # the harness signs in with its own account, not PGA's key
    profile = "acp"
    MODES = {READ_ONLY: "read-only", WORKSPACE_WRITE: "workspace-write", AUTO: "workspace-write",
             FULL: "danger-full-access"}

    def available(self) -> tuple[bool, str]:
        exe = self.exe()
        if not exe:
            return False, f"{self.config.get('command') or self.binary} not found on PATH"
        if not (Path.home() / ".dsh").is_dir():
            return False, "DeepSeek Harness 尚未在这台机器上初始化（没有 ~/.dsh）"
        return True, _version(exe) or exe

    def env(self) -> dict[str, str]:
        env = super().env()
        for name in self.strip_env:                   # a config-level key must not switch the harness's account either
            env.pop(name, None)
        return env

    # ---------------------------------------------------------------- one turn

    def _run(self, task: AgentTask) -> AgentResult:
        from pga.agents import links
        exe = self.exe()
        if not exe:
            raise AgentError("dsh is not installed")
        lid = task.meta.get("live_id")
        conv = str(task.meta.get("native_chat_key") or task.meta.get("conversation") or "")
        cwd = task.workspace or tempfile.mkdtemp(prefix="pga-dsh-")
        Path(cwd).mkdir(parents=True, exist_ok=True)
        env = self.env()
        env["DSH_PERMISSION_MODE"] = self.MODES.get(task.permissions, "workspace-write")
        st: dict[str, Any] = {"sid": "", "text": [], "tools": 0, "reason": None, "usage": None, "options": [],
                              "model": None, "resumed": False}
        proc = links.RpcProcess([exe, "--profile", str(self.config.get("profile") or self.profile)], env, cwd,
                                lambda m: self._heard(m, st, lid), lambda m: self._permission(m, task), jsonrpc=True)
        try:
            proc.request("initialize", {"protocolVersion": 1, "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, 120)
            sid = links.session_for(self.name, conv) if conv else None
            if sid:
                try:                                  # the conversation's own session: it already has the earlier turns
                    res = proc.request("session/resume", {"sessionId": sid, "cwd": cwd, "mcpServers": []}, 90)
                    st["sid"], st["resumed"] = str(res.get("sessionId") or sid), True
                    self._options(res, st)
                except links.RpcError:
                    links.forget_session(self.name, conv)
            if not st["sid"]:
                res = proc.request("session/new", {"cwd": cwd, "mcpServers": []}, 90)
                st["sid"] = str(res.get("sessionId") or "")
                if not st["sid"]:
                    return AgentResult(ok=False, status="FAILED", error="dsh 没有返回会话 id")
                self._options(res, st)
                links.remember_session(self.name, conv, st["sid"], cwd)
            self._choose(proc, st, task)
            from pga.agents import live
            effort = st["effort"]
            live.set_extra(lid, "env", {"model": st["model"] or str(self.config.get("model") or ""), "cwd": cwd,
                                        "permission": env["DSH_PERMISSION_MODE"], "session": st["sid"], "mcp": [],
                                        **({"effort": effort} if effort else {})})
            ask = self._turn_text(task, st) if st["resumed"] else _prompt(task)
            return self._ask(proc, task, st, ask, lid)
        finally:
            if st["sid"]:
                try:
                    proc.request("session/close", {"sessionId": st["sid"]}, 20)
                except (links.RpcError, OSError, ValueError):
                    pass
            proc.close()

    def _ask(self, proc, task: AgentTask, st: dict, ask: str, lid: str | None) -> AgentResult:
        from pga.agents import links, live
        sid = st["sid"]
        deadline = task.response_deadline()
        why: dict[str, bool] = {}

        def should_stop() -> bool:
            if lid and live.stopped(lid):
                why["stop"] = True
                return True
            if time.monotonic() > deadline:
                why["timeout"] = True
                return True
            return False

        result: dict[str, Any] = {}
        rid = proc.send_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": ask}]})
        while True:
            if proc.reply_ready(rid):
                try:
                    result = proc.wait_reply(rid, 1)
                except links.RpcRejected as exc:      # the turn failed: report its reason, keep what was said
                    result = {}
                    st["reason"] = "error"
                    st["error"] = str(exc)
                except links.RpcError:
                    result = {}
                break
            if should_stop():
                proc.notify("session/cancel", {"sessionId": sid})
                try:
                    result = proc.wait_reply(rid, 20)     # it settles the cancelled turn before closing the session
                except links.RpcError:
                    pass
                break
            time.sleep(0.2)
        text = "".join(st["text"]).strip()
        st["reason"] = result.get("stopReason") or st.get("reason")
        data = {"session": sid, "effort": st["effort"], "resumed": st["resumed"], "tools": st["tools"], "stop_reason": st["reason"],
                **({"usage": st["usage"]} if st["usage"] else {})}
        if why.get("stop"):
            return AgentResult(ok=bool(text), text=text, status="STOPPED", session_id=sid, data=data,
                               error=None if text else "你停止了生成", model=st["model"])
        if why.get("timeout"):
            return AgentResult(ok=False, text=text, status="TIMEOUT", session_id=sid, data=data, model=st["model"],
                               error=f"no answer within {task.timeout_s:.0f}s")
        if st.get("error"):
            return AgentResult(ok=False, status="FAILED", error=str(st["error"])[:500], session_id=sid, data=data)
        if not text:
            tail = "".join(list(proc.err)[-3:]).strip()[-800:]
            return AgentResult(ok=False, status="FAILED", session_id=sid, data=data,
                               error=tail or f"没有回答（{st['reason'] or 'no reason'}）")
        return AgentResult(ok=True, text=text, session_id=sid, data=data, model=st["model"])

    # ---------------------------------------------------------------- the conversation's session

    @staticmethod
    def _options(result: dict, st: dict) -> None:
        opts = result.get("configOptions")
        if isinstance(opts, list):
            st["options"] = [o for o in opts if isinstance(o, dict)]

    @staticmethod
    def _turn_text(task: AgentTask, st: dict) -> str:
        """A resumed session already holds the earlier turns: send this turn only (a checkpoint when one was built)."""
        context = task.meta.get("resume_context") or {}
        if context:
            return str(context.get("text") or task.prompt) if context.get("session") == st["sid"] else _prompt(task)
        return str(task.meta.get("new_text") or task.prompt)

    def model_options(self) -> tuple[list[dict], str | None]:
        exe = self.exe()
        if not exe:
            return [], None
        return acp_options.discover_models([exe, "--profile", str(self.config.get("profile") or self.profile)],
                                           self.env(), "reasoning_effort")

    def _choose(self, proc, st: dict, task: AgentTask) -> None:
        model_opt = acp_options.option(st, "model")
        wanted = str(task.meta.get("model") or self.config.get("model") or "").strip()
        if wanted:
            acp_options.set_option(proc, st, "model", self._model_value(model_opt, wanted))
        st["model"] = acp_options.model_name(acp_options.option(st, "model"))
        effort = task.meta.get("effort")
        if not effort and (not task.meta.get("model") or wanted == self.config.get("model")):
            effort = self.config.get("effort")
        if effort:
            acp_options.set_option(proc, st, "reasoning_effort", effort)
        st["effort"] = acp_options.option(st, "reasoning_effort").get("currentValue")

    def _model_value(self, opt: dict | None, wanted: str) -> str | None:
        """The opaque option value for a model id: `["<provider>","<model>"]` as JSON, or the id itself."""
        for leaf in acp_options.leaves(opt or {}):
            raw = str(leaf.get("value") or "")
            if (acp_options.model_name({"currentValue": raw}) or "").lower() == wanted.lower():
                return raw
        return None

    # ---------------------------------------------------------------- what the harness reports

    def _heard(self, m: dict, st: dict, lid: str | None) -> None:
        from pga.agents import live
        if m.get("method") != "session/update":
            return
        u = (m.get("params") or {}).get("update") or {}
        kind = str(u.get("sessionUpdate") or "")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            c = u.get("content") or {}
            if c.get("type") != "text" or not c.get("text"):
                return
            if kind == "agent_message_chunk":
                st["text"].append(str(c["text"]))
                live.append(lid, str(c["text"]))
            else:
                live.step_think_delta(lid, str(c["text"]))
        elif kind == "tool_call":
            call = str(u.get("toolCallId") or "")
            title = str(u.get("title") or "tool")
            st["tools"] += 1
            live.step(lid, {"t": "tool", "tool": title, "id": call, "title": title})
        elif kind == "tool_call_update":
            call = str(u.get("toolCallId") or "")
            out = self._tool_text(u)
            if out:
                live.step_output(lid, call, out)
            live.step_done(lid, call, error=str(u.get("status") or "") == "failed")
        elif kind == "usage_update":
            st["usage"] = {"context_used": u.get("used"), "context_size": u.get("size")}

    @staticmethod
    def _tool_text(u: dict) -> str:
        parts: list[str] = []
        for item in u.get("content") or []:
            if not isinstance(item, dict):
                continue
            inner = item.get("content") if isinstance(item.get("content"), dict) else item
            if isinstance(inner, dict) and inner.get("type") == "text":
                parts.append(str(inner.get("text") or ""))
        return "\n".join(p for p in parts if p)[-4000:]

    def _permission(self, m: dict, task: AgentTask) -> dict:
        """A tool asks to go beyond its sandbox: PGA answers with the conversation's own permission level."""
        from pga.agents import links
        if m.get("method") != "session/request_permission":
            raise links.RpcError(f"{m.get('method')} is not supported by PGA")
        from pga.agents import approvals
        params = m.get("params") or {}
        options = {opt["kind"]: str(opt["optionId"]) for opt in params.get("options") or []
                   if isinstance(opt, dict) and opt.get("kind") and opt.get("optionId")}
        allow = task.permissions == FULL or (task.permissions == AUTO and "allow_once" in options and
                approvals.request(task, {"tool": params.get("toolCall") or {}, "cwd": task.workspace}))
        wanted = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
        for kind in wanted:
            if kind in options:
                return {"outcome": {"outcome": "selected", "optionId": options[kind]}}
        return {"outcome": {"outcome": "cancelled"}}


class OpencodeLocal(CLIAdapter):
    type, binary = "opencode_local", "opencode"

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = [exe, "run"]
        model = task.meta.get("model") or self.config.get("model")
        if model:
            cmd += ["--model", str(model)]
        if task.meta.get("native_chat_key"):
            cmd += ["--format", "json"]
        return cmd + [_prompt(task)]

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        if not task.meta.get("native_chat_key"):
            return super().parse(stdout, stderr, task)
        parts, sid, error = [], None, None
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            sid = event.get("sessionID") or sid
            if event.get("type") == "text":
                parts.append(str((event.get("part") or {}).get("text") or ""))
            elif event.get("type") == "error":
                error = str(event.get("error") or "OpenCode error")
        text = "".join(parts).strip()
        ok = bool(text) and not error
        return AgentResult(ok=ok, text=text, session_id=sid, status="SUCCEEDED" if ok else "FAILED",
                           error=None if ok else (error or stderr or "empty response")[-500:])

    def stdin(self, task: AgentTask) -> str:
        return ""


class Process(CLIAdapter):
    """Any program: the prompt arrives on stdin; stdout is the answer (JSON {"text", "data"} is understood too)."""
    type = "process"

    def exe(self) -> str | None:
        cmd = self.config.get("command")
        if not cmd:
            return None
        first = cmd[0] if isinstance(cmd, list) else shlex.split(str(cmd))[0]
        return shutil.which(first) or (first if os.path.exists(first) else None)

    def available(self) -> tuple[bool, str]:
        return (True, "command found") if self.exe() else (False, "command not set or not found")

    def command(self, task: AgentTask, exe: str) -> list[str]:
        cmd = self.config["command"]
        return list(cmd) if isinstance(cmd, list) else shlex.split(str(cmd))

    def parse(self, stdout: str, stderr: str, task: AgentTask) -> AgentResult:
        out = stdout.strip()
        try:
            d = json.loads(out)
            if isinstance(d, dict) and ("text" in d or "data" in d):
                return AgentResult(ok=bool(d.get("ok", True)), text=str(d.get("text") or ""), data=d.get("data") or {},
                                   error=d.get("error"))
        except json.JSONDecodeError:
            pass
        return AgentResult(ok=bool(out), text=out, error=None if out else (stderr[-500:] or "no output"))


class Http(Adapter):
    """A webhook agent: POST {"task": {...}} → {"text": "...", "data": {...}} (Paperclip's http adapter, other way round)."""
    type = "http"

    def available(self) -> tuple[bool, str]:
        url = str(self.config.get("url") or "")
        return (url.startswith(("http://", "https://")), url or "url not set")

    def _run(self, task: AgentTask) -> AgentResult:
        import httpx
        headers = {}
        if self.config.get("secret_env") and os.environ.get(self.config["secret_env"]):
            headers[self.config.get("header") or "Authorization"] = ("Bearer " if not self.config.get("header") else "") + os.environ[self.config["secret_env"]]
        body = {"task": {"prompt": task.prompt, "system": task.system, "kind": task.kind, "want_json": task.want_json,
                         "permissions": task.permissions, "meta": task.meta}}
        try:
            r = httpx.post(self.config["url"], json=body, headers=headers, timeout=task.timeout_s)
        except httpx.TimeoutException:
            return AgentResult(ok=False, status="TIMEOUT", error=f"no answer within {task.timeout_s:.0f}s")
        if r.status_code >= 400:
            raise AgentError(f"HTTP {r.status_code}: {r.text[:300]}")
        try:
            d = r.json()
        except ValueError:
            return AgentResult(ok=bool(r.text.strip()), text=r.text.strip())
        return AgentResult(ok=bool(d.get("ok", True)), text=str(d.get("text") or d.get("output") or d.get("result") or ""),
                           data=d.get("data") or {}, error=d.get("error"), cost_usd=d.get("cost_usd"))


class _Stopped(Exception):
    pass


class LLM(Adapter):
    """PGA's own model through the router. Usage is handed back to the caller to record (threads must not touch
    the database session)."""
    type = "llm"

    def __init__(self, name: str, config: dict[str, Any], rt=None):
        super().__init__(name, config)
        self.rt = rt

    def available(self) -> tuple[bool, str]:
        if self.rt is None:
            return False, "no runtime"
        return True, f"{self.rt.provider.name} · tier {int(self.config.get('tier', 2))} · {self.rt.router.model_for(int(self.config.get('tier', 2)))}"

    def _run(self, task: AgentTask) -> AgentResult:
        from pga.agents import live
        tier = int(self.config.get("tier", 2))
        chosen = str(task.meta.get("model") or "")
        model, prov = chosen or self.rt.router.model_for(tier), getattr(self.rt.router.provider, "name", "")
        who = (f"You are the model {model}" + (f" served by {prov}" if prov else "") + f", PGA's own model (agent \"{self.name}\"). "
               "If asked which model you are, say exactly that; you are not Claude, GPT or any other model.")
        system = (task.system or "You are one agent in a team working for the user. Be concrete.") + "\n\n" + who
        hist = [{"role": "user" if h.get("role") == "user" else "assistant", "content": str(h.get("text") or "")}
                for h in (task.meta.get("history") or []) if str(h.get("text") or "").strip()] if task.meta.get("new_text") else []
        while hist and hist[0]["role"] != "user":
            hist.pop(0)
        ask = task.meta.get("new_text") if hist else task.prompt
        if hist and task.meta.get("earlier"):
            hist[0]["content"] = task.meta["earlier"] + "\n\n" + hist[0]["content"]
        messages = hist + [{"role": "user", "content": ask + ("\n\nReply with JSON only." if task.want_json else "")}]
        lid, provider = task.meta.get("live_id"), self.rt.router.provider
        effort = task.meta.get("effort")
        effort_args = {"effort": effort} if effort else {}
        if lid and hasattr(provider, "stream") and not task.want_json:   # the answer flows onto the live board as it is written
            import inspect
            think_state = {"in_tag": False, "buf": ""}

            def think_in(piece: str) -> None:
                live.step_think_delta(lid, piece)
                if live.stopped(lid):
                    raise _Stopped

            def piece_in(piece: str) -> None:
                # Support local/OpenAI-compatible models that embed <think>...</think> inline in content.
                buf = think_state["buf"] + piece
                think_state["buf"] = ""
                while buf:
                    if think_state["in_tag"]:
                        end = buf.find("</think>")
                        if end >= 0:
                            if end:
                                live.step_think_delta(lid, buf[:end])
                            live.step_think_done(lid)
                            think_state["in_tag"] = False
                            buf = buf[end + 8:]
                            continue
                        # Hold trailing partial "</think>" prefix across chunks.
                        keep = 0
                        for k in range(min(7, len(buf)), 0, -1):
                            if "</think>".startswith(buf[-k:]):
                                keep = k
                                break
                        if len(buf) > keep:
                            live.step_think_delta(lid, buf[:len(buf) - keep])
                        think_state["buf"] = buf[len(buf) - keep:] if keep else ""
                        break
                    start = buf.find("<think>")
                    if start >= 0:
                        if start:
                            live.append(lid, buf[:start])
                        think_state["in_tag"] = True
                        buf = buf[start + 7:]
                        continue
                    keep = 0
                    for k in range(min(6, len(buf)), 0, -1):
                        if "<think>".startswith(buf[-k:]):
                            keep = k
                            break
                    if len(buf) > keep:
                        live.append(lid, buf[:len(buf) - keep])
                    think_state["buf"] = buf[len(buf) - keep:] if keep else ""
                    break
                if live.stopped(lid):
                    raise _Stopped
            try:
                stream_kwargs: dict[str, Any] = {
                    **effort_args, "model": model, "system": system, "messages": messages,
                    "max_tokens": int(self.config.get("max_tokens", 2500)), "temperature": None, "on_delta": piece_in,
                }
                if "on_thinking" in inspect.signature(provider.stream).parameters:
                    stream_kwargs["on_thinking"] = think_in
                r = provider.stream(**stream_kwargs)
                if think_state["buf"]:
                    if think_state["in_tag"]:
                        live.step_think_delta(lid, think_state["buf"])
                    else:
                        live.append(lid, think_state["buf"])
                live.step_think_done(lid)
            except _Stopped:
                return AgentResult(ok=bool(live.text(lid).strip()), text=live.text(lid).strip(), status="STOPPED", error=None if live.text(lid).strip() else "你停止了生成", data={"stopped": True}, model=chosen or self.rt.router.model_for(tier))
            r.tier = tier
        elif chosen or effort:
            r = provider.complete(**effort_args, model=model, system=system, messages=messages, max_tokens=int(self.config.get("max_tokens", 2500)), temperature=None)
            r.tier = tier
            live.append(lid, r.text)
        else:
            r = self.rt.router.complete(tier, system=system, messages=messages, max_tokens=int(self.config.get("max_tokens", 2500)),
                                        usage=None, delegate=False)
            live.append(lid, r.text)
        final_text = r.text
        if "<think>" in final_text and "</think>" in final_text:
            cleaned = re.sub(r"<think>[\s\S]*?</think>\s*", "", final_text).strip()
            if cleaned:
                final_text = cleaned
        return AgentResult(ok=bool(final_text.strip()), text=final_text, model=r.model, usage=r)


ADAPTERS: dict[str, type[Adapter]] = {c.type: c for c in (ClaudeLocal, CodexLocal, HermesLocal, GeminiLocal, AntigravityLocal,
                                                           DshAcp, OpencodeLocal, CodebuddyLocal, Process, Http, LLM)}
