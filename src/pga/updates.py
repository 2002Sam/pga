"""Compare a source installation with the official main branch and fast-forward on request."""
import os
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from pga.mesh.hub import require_local_page

router = APIRouter(prefix="/v1/updates")
ROOT = Path(__file__).resolve().parents[2]
REMOTE = "https://github.com/2002Sam/pga.git"
lock = threading.Lock()
cached = None


def git(*args):
    try:
        return subprocess.run(["git", "-C", str(ROOT), "-c", "core.hooksPath=/dev/null", *args],
                              capture_output=True, text=True, timeout=60, check=True,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, "Git 操作未完成，请检查网络、仓库权限和本地文件状态。") from exc


def snapshot():
    checkout = (ROOT / ".git").exists()
    stamp = ROOT / "PGA-REVISION"
    current = git("rev-parse", "HEAD") if checkout else stamp.read_text().strip() if stamp.is_file() else ""
    remote = git("ls-remote", "--exit-code", REMOTE, "refs/heads/main").split()[0]
    return {"current": current, "remote": remote, "checkout": checkout,
            "available": bool(current and current != remote)}


@router.get("")
def check():
    global cached
    with lock:
        if cached is None or time.monotonic() - cached[0] >= 300:
            cached = (time.monotonic(), snapshot())
        return cached[1]


@router.post("/apply")
def apply(request: Request, revision: str | None = None):
    global cached
    require_local_page(request)
    with lock:
        cached = None
        state = snapshot()
        if not state["checkout"]:
            raise HTTPException(409, "当前安装使用发布包，请点击「下载发布包」获取新版。")
        if revision is not None and state["remote"] != revision:
            raise HTTPException(409, "远程版本已变化，请重新检查。")
        if not state["available"]:
            cached = (time.monotonic(), state)
            return {**state, "updated": False}
        revision = state["remote"]
        if git("rev-parse", "--abbrev-ref", "HEAD") not in ("main", "HEAD"):
            raise HTTPException(409, "当前处于开发分支，已保留本地版本。")
        if git("status", "--porcelain", "--untracked-files=no"):
            raise HTTPException(409, "有未提交的代码修改，请先保存后再更新。")
        git("fetch", "--no-tags", REMOTE, "refs/heads/main")
        if git("rev-parse", "FETCH_HEAD") != revision:
            raise HTTPException(409, "远程版本已变化，请重新检查。")
        git("merge-base", "--is-ancestor", state["current"], revision)
        git("update-ref", "refs/pga/before-update", state["current"])
        git("merge", "--ff-only", "--no-overwrite-ignore", revision)
        cached = (time.monotonic(), {**state, "current": revision, "available": False})
        return {**cached[1], "updated": True}
