"""Small, read-only snapshot of the workspace granted to a conversation."""
import os
import subprocess
from pathlib import Path

from pga.agent.common import fence


def _document(root, names):
    for name in names:
        path = root / name
        try:
            if not path.resolve().is_relative_to(root) or not path.is_file():
                continue
            with path.open(encoding="utf-8") as file:
                sample = file.read(1600).strip()
            if sample:
                return f"{name}\n{sample}"
        except (OSError, UnicodeError, RuntimeError):
            continue
    return ""


def _git(root, *args):
    try:
        proc = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                               "-C", str(root), *args], capture_output=True, timeout=1.5,
                              env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        return proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def snapshot(folder):
    if not folder:
        return ""
    try:
        root = Path(folder).resolve()
    except (OSError, RuntimeError):
        return ""
    if not root.is_dir():
        return ""
    architecture = _document(root, ("ARCHITECTURE.md", "docs/architecture.md", "docs/ARCHITECTURE.md",
                                    "架构.md", "docs/架构.md"))
    if not architecture:
        try:
            entries = sorted(e.name + ("/" if e.is_dir(follow_symlinks=False) else "")
                             for e in os.scandir(root) if not e.name.startswith(".")
                             and e.name not in {"node_modules", "__pycache__", "build", "dist", "target"})
        except OSError:
            entries = []
        architecture = "顶层目录与文件（最多 40 项）\n" + "\n".join(entries[:40]) if entries else ""
    blocks = [fence("repository_architecture", architecture, 1700)] if architecture else []
    history = _document(root, ("GIT_HISTORY.md", "docs/git-history.md", "CHANGELOG.md", "Git历史.md"))
    if (root / ".git").exists():
        branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
        commits = _git(root, "log", "-4", "--format=%h %s", "--no-decorate")
        status = _git(root, "status", "--short", "--untracked-files=normal")
        changes = "\n".join(status.splitlines()[:12])
        history = "\n".join(filter(None, (branch and "分支 " + branch, commits,
                                           changes and "工作区变更（最多 12 项）\n" + changes, history)))
    if history:
        blocks.append(fence("repository_history", history, 2500))
    return "\n\n".join(blocks)
