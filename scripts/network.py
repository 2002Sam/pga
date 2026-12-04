"""Interactive PGA network setup, shared by the macOS and Windows/WSL launchers."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

from pga.mesh import pairing, setup
from pga.mesh.config import config_path

ROOT = Path(__file__).resolve().parents[1]
MAC = sys.platform == "darwin"
LABEL = f"gui/{os.getuid()}/local.pga.agent"


def command(args, *, capture=False, timeout=None, check=True):
    return subprocess.run(args, check=check, text=True, capture_output=capture, timeout=timeout,
                          env={**os.environ, "TAILSCALE_BE_CLI": "1"})


def get_json(url, timeout=3):
    response = httpx.get(url, timeout=timeout, trust_env=False)
    response.raise_for_status()
    return response.json()


def mesh_status(local):
    try:
        return get_json(local + "/v1/mesh/status")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return {}  # An older running process may predate the mesh routes.
        raise


def pga_service():
    """Discover the active service for this checkout, including installations with a custom port."""
    if MAC:
        job = command(["launchctl", "print", LABEL], capture=True).stdout
        match = re.search(r"^\s*pid = (\d+)$", job, re.M)
        if not match:
            raise ValueError("PGA 后台服务尚未启动")
        pid = match[1]
        cwd = command(["/usr/sbin/lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"], capture=True).stdout
        owned = "n" + str(ROOT) in cwd.splitlines()
        listening = command(["/usr/sbin/lsof", "-nP", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN", "-Fn"],
                            capture=True).stdout
        addresses = [line[1:] for line in listening.splitlines() if line.startswith("n")]
        restart = ["launchctl", "kickstart", "-k", LABEL]
    else:
        manager = ["systemctl", "--user"] if os.getuid() else ["systemctl"]
        pid = command([*manager, "show", "pga.service", "-p", "MainPID", "--value"], capture=True).stdout.strip()
        if not pid.isdigit() or pid == "0":
            raise ValueError("请先启动此目录的 PGA systemd 服务")
        owned = Path(f"/proc/{pid}/cwd").resolve() == ROOT
        lines = command(["ss", "-Hltnp"], capture=True).stdout.splitlines()
        addresses = [line.split()[3] for line in lines if f"pid={pid}," in line]
        restart = [*manager, "restart", "pga.service"]
    if not owned:
        raise ValueError("正在运行的 PGA 来自另一个目录，请在原来的安装目录运行组网向导")
    # The same process may also own loopback sockets proxying other PGA nodes.
    # Prefer the service's configured port; verify its identity when already paired.
    expected_port = os.environ.get("PGA_PORT", "8000")
    addresses.sort(key=lambda a: a.rpartition(":")[2] != expected_port)
    expected_id = None
    if config_path().is_file():
        from pga.mesh.config import load_mesh_config
        expected_id = load_mesh_config().node_id
    for address in addresses:
        host, _, port = address.rpartition(":")
        if host not in ("127.0.0.1", "[::1]") or not port.isdigit():
            continue
        local = f"http://127.0.0.1:{int(port)}"
        try:
            info = get_json(local + "/healthz")
            if info.get("ok") and "llm_provider" in info:
                if expected_id:
                    state = mesh_status(local)
                    if state.get("enabled") and state.get("id") != expected_id:
                        continue
                return local, restart
        except (httpx.HTTPError, ValueError):
            continue
    raise ValueError("未找到此 PGA 实例的 IPv4 回环监听，请检查本地服务")


def tailscale_cli(override):
    if override:
        if not os.access(override, os.X_OK):
            raise ValueError("没有找到指定的 Tailscale 客户端")
        return override
    app = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    if MAC and app.is_file():
        return str(app)
    if found := shutil.which("tailscale"):
        return found
    print("正在从 Tailscale 官方下载客户端。请在系统弹窗中完成安装。", flush=True)
    with tempfile.TemporaryDirectory() as d:
        if MAC:
            package = Path(d) / "Tailscale.pkg"
            command(["curl", "--proto", "=https", "--proto-redir", "=https", "-fSL", "--retry", "2",
                     "https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg", "-o", str(package)])
            command(["/usr/sbin/spctl", "--assess", "--type", "install", str(package)])
            command(["open", "-W", str(package)])
            if app.is_file():
                return str(app)
        else:
            script = Path(d) / "install.sh"
            command(["curl", "--proto", "=https", "--proto-redir", "=https", "-fsSL",
                     "https://tailscale.com/install.sh", "-o", str(script)])
            command(["sh", str(script)])
            if found := shutil.which("tailscale"):
                return found
    raise ValueError("Tailscale 尚未安装完成，可以完成安装后重新打开向导")


def ts_status(cli):
    try:
        r = command([cli, "status", "--json"], capture=True, timeout=8, check=False)
        return json.loads(r.stdout or "{}") or {}
    except (ValueError, subprocess.TimeoutExpired):
        return {}


def ts_mutation(cli):
    return (["sudo", cli] if not MAC and not cli.lower().endswith(".exe") and os.getuid() else [cli])


def desktop_login(cli):
    """Keep the device login alive while the user authorizes it in the host browser."""
    if MAC and Path("/Applications/Tailscale.app").is_dir():
        command(["open", "-a", "Tailscale"], check=False)
    process = subprocess.Popen([cli, "up", "--timeout=5m"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env={**os.environ, "TAILSCALE_BE_CLI": "1"})
    opened = None
    try:
        for _ in range(150):
            state = ts_status(cli)
            if state.get("BackendState") == "Running":
                return state
            url = state.get("AuthURL") or ""
            # The device URL is a login credential. Pass the official URL directly
            # to the host browser, without shell parsing or logging it.
            if url != opened and re.fullmatch(r"https://login\.tailscale\.com/[A-Za-z0-9/_-]+", url):
                opener = ["/usr/bin/open"] if MAC else ["rundll32.exe", "url.dll,FileProtocolHandler"]
                try:
                    launched = command([*opener, url], capture=True, check=False, timeout=10).returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    launched = False
                opened = url
                if launched:
                    print("已打开 Tailscale 官方设备登录页，请在浏览器确认连接。", flush=True)
                elif sys.stdout.isatty():
                    print("请在这台设备的浏览器打开 " + url, flush=True)
            if process.poll() is not None and not url and state.get("BackendState") != "NeedsMachineAuth":
                break
            time.sleep(2)
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    raise ValueError("设备还未连接。请在 Tailscale 客户端完成登录或设备审批后重新打开向导")


def connect(cli):
    state = ts_status(cli)
    if state.get("BackendState") != "Running":
        print("请在 Tailscale 中登录自己的账号，允许系统创建 VPN。其他设备也使用同一账号。", flush=True)
        if MAC or cli.lower().endswith(".exe"):
            state = desktop_login(cli)
        else:
            command([*ts_mutation(cli), "up", "--timeout=5m"])
            state = ts_status(cli)
            if state.get("BackendState") != "Running":
                raise ValueError("仍在等待 Tailscale 登录。完成登录后可以再打开向导")
    name = state.get("Self", {}).get("DNSName", "").rstrip(".").lower()
    pairing.tailnet("https://" + name)
    return name


def serve_plan(config, name, local):
    """Choose a private HTTPS listener without replacing an existing handler or reusing Funnel."""
    foreground = (config.get("Foreground") or {}).values()
    for current in (config, *foreground):
        for host_port, allowed in (current.get("AllowFunnel") or {}).items():
            if not allowed:
                continue
            public_handlers = ((current.get("Web") or {}).get(host_port) or {}).get("Handlers") or {}
            if any(h.get("Proxy", "").rstrip("/") == local for h in public_handlers.values()):
                raise ValueError("当前有公网 Funnel 已指向这台 PGA。请先关闭该公开路由，再运行私网向导")
    first_free = None
    for port in (443, 8443, 10000):
        key = f"{name}:{port}"
        suffix = f":{port}"

        def occupied(c):
            return (str(port) in (c.get("TCP") or {})
                    or any(k.endswith(suffix) for k in c.get("Web") or {})
                    or any(v and k.endswith(suffix) for k, v in (c.get("AllowFunnel") or {}).items()))

        if any(occupied(c) for c in foreground):
            continue
        if any(v and k.endswith(suffix) for k, v in (config.get("AllowFunnel") or {}).items()):
            continue
        web = config.get("Web") or {}
        handlers = (web.get(key) or {}).get("Handlers") or {}
        https = (config.get("TCP") or {}).get(str(port), {}).get("HTTPS")
        url = f"https://{name}" + ("" if port == 443 else suffix)
        if (https and set(handlers) == {"/"} and handlers["/"].get("Proxy", "").rstrip("/") == local
                and all(k == key or not k.endswith(suffix) for k in web)):
            return url, port, True
        if first_free is None and not occupied(config):
            first_free = (url, port, False)
    if first_free:
        return first_free
    raise ValueError("Tailscale 的候选 HTTPS 端口已有其他用途，请在 Serve 配置中为 PGA 留一个独立端口")


def serve_config(cli):
    output = command([cli, "serve", "status", "--json"], capture=True, timeout=15).stdout
    cfg = json.loads(output)
    if cfg is not None and not isinstance(cfg, dict):
        raise ValueError("无法识别当前 Tailscale Serve 配置")
    return cfg or {}


def wait_mesh(local, node, origin, timeout=150):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = mesh_status(local)
            if state.get("id") == node and state.get("public_url") == origin and state.get("pairing_version") == 1:
                return state
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(1)
    raise ValueError(f"尚未在 {local} 验证新版 PGA 节点。检查 PGA 日志后可重新运行")


def pairing_preflight():
    """Read-only summary of whether this install can join as a fresh peer."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from mesh_preflight import preflight

    return preflight(ROOT)


def run(override, role=None):
    local, restart = pga_service()
    print(f"已找到本机 PGA：{local}。网页将对获准访问此设备的 Tailscale 成员开放。")
    if config_path().exists():
        if role == "join":
            raise ValueError("本机已有组网配置，请直接打开向导查看现有网络")
        joining = False
    elif role:
        joining = role == "join"
    else:
        mode = input("在已有数据的电脑上按回车建立组网；在新电脑上输入 2 加入已有组网：[1/2] ").strip()
        if mode not in ("", "1", "2"):
            raise ValueError("请选择 1 或 2")
        joining = mode == "2"
    cli = tailscale_cli(override)
    name = connect(cli)
    url, port, _ = serve_plan(serve_config(cli), name, local)
    command([sys.executable, "-m", "alembic", "upgrade", "head"])
    if joining:
        cfg = setup.join(getpass.getpass("请粘贴已有节点显示的完整配对码，再按回车（输入隐藏）："), url)
    else:
        cfg = setup.initialize(url)
    try:
        state = mesh_status(local)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        state = {}
    if state.get("id") != cfg.node_id or state.get("public_url") != url or state.get("pairing_version") != 1:
        until = time.monotonic() + 900
        waiting = False
        while any(r.get("running") and not r.get("mesh_origin") for r in get_json(local + "/v1/agents/live")):
            if not sys.stdin.isatty() or time.monotonic() >= until:
                raise ValueError("有本地 Agent 正在运行。配置已保存；回复结束后再双击，即可继续并重启 PGA")
            if not waiting:
                print("本机 Agent 正在运行。向导会等待最多 15 分钟，在任务结束后重启 PGA。按 Ctrl+C 可退出。", flush=True)
                waiting = True
            time.sleep(2)
        print("正在重启 PGA 以加载组网配置…", flush=True)
        command(restart)
    wait_mesh(local, cfg.node_id, url)
    if cli.lower().endswith(".exe") and not MAC:
        # Windows Serve forwards to Windows localhost. Verify WSL localhost forwarding
        # reaches this exact node before installing a Serve handler on the host.
        probe = command(["curl.exe", "--noproxy", "*", "-fsS", "--max-time", "8",
                         local + "/v1/mesh/status"], capture=True)
        if json.loads(probe.stdout).get("id") != cfg.node_id:
            raise ValueError("Windows localhost 未到达当前 WSL 节点。请检查 localhostForwarding 或端口冲突")
    # Enrollment or reboot may have taken several minutes. Recheck existing routes before mutation.
    current_url, current_port, reused = serve_plan(serve_config(cli), name, local)
    if (current_url, current_port) != (url, port):
        raise ValueError("Tailscale 路由已变化，请再次运行组网向导")
    if not reused:
        print("正在开启 Tailscale 私网 HTTPS。如提示启用 HTTPS，请打开提示中的官方链接。", flush=True)
        command([*ts_mutation(cli), "serve", "--bg", f"--https={port}", local])
    if serve_plan(serve_config(cli), name, local) != (url, port, True):
        raise ValueError("未能确认 PGA 的私有 Serve 路由")
    wait_mesh(url, cfg.node_id, url, timeout=45)
    print(f"已验证本机私网入口：{url}\niPhone 登录相同 Tailscale 账号后，用 Safari 打开 {url}/mobile/")
    if joining:
        print("本机已加入，后台开始同步。首次接手前请等待另一端的对话在本机出现。")
    else:
        print("其他电脑选择“加入”并粘贴以下配对码（15 分钟有效，每码限一台设备）：")
        print(setup.invite(cfg, url))


def ensure_iroh():
    if __package__:
        from . import iroh_wheels
    else:
        import iroh_wheels
    try:
        if importlib.metadata.version("iroh") == iroh_wheels.VERSION:
            return
    except importlib.metadata.PackageNotFoundError:
        pass
    folder = Path(__file__).resolve().parents[1] / "deploy" / "iroh-wheels"
    wheel = iroh_wheels.local_wheel(folder)
    args = ["--no-index", "--no-deps", str(wheel)] if wheel else ["--only-binary=:all:", "iroh==" + iroh_wheels.VERSION]
    command([sys.executable, "-m", "pip", "install", *args])


def local_jobs_running(local):
    return any(row.get("running") and not row.get("mesh_origin")
               for row in get_json(local + "/v1/agents/live"))


def show_invitation(code):
    print("以下配对码仅供一台设备使用，15 分钟有效。", flush=True)
    print(code, flush=True)


async def activate_during_job(local, args, role):
    from pga.mesh.iroh_activation import during_live_job
    from pga.mesh.iroh_runtime import operator_command
    async with during_live_job(local):
        print("iroh 已开始同步。本次正在运行的 Agent 将继续执行，请保留此窗口到任务结束。", flush=True)
        if role == "create" and not args.activate_only:
            show_invitation(await operator_command({"action": "invite", "role": args.invite_role}))
        last_verified = time.monotonic()
        while True:
            try:
                if not await asyncio.to_thread(local_jobs_running, local):
                    break
                last_verified = time.monotonic()
            except (httpx.HTTPError, ValueError):
                if time.monotonic() - last_verified > 60:
                    raise RuntimeError("PGA 暂时无法报告任务状态。已保存组网配置，请在服务恢复后重新运行向导")
            await asyncio.sleep(2)


def run_iroh(args):
    ensure_iroh()
    from pga.mesh import iroh_pair
    from pga.mesh.iroh_runtime import identity, join_offline_node, operator_command
    path = iroh_pair.config_path()
    if args.container:
        local = "http://127.0.0.1:" + str(int(os.environ.get("PGA_PORT", "8000")))
        restart = None
    if args.status:
        if not args.container:
            local, _ = pga_service()
        status = mesh_status(local)
        if not status.get("iroh_endpoint_id") and path.exists():
            try:
                live = asyncio.run(operator_command({"action": "status"}))
            except (FileNotFoundError, ConnectionRefusedError):
                live = {}
            if port := live.get("sync_port"):
                status = mesh_status(f"http://127.0.0.1:{port}")
        print(json.dumps(status or {"enabled": False}, ensure_ascii=False, indent=2))
        return
    if args.list_peers:
        for p in iroh_pair.load(path).peers:
            print(p.endpoint_id, p.role, p.node_name)
        return
    if args.revoke:
        with iroh_pair.edit(path) as saved:
            if not iroh_pair.revoke(saved, args.revoke):
                raise ValueError("没有找到指定的已配对设备")
        print("已撤销设备配对")
        return
    if not args.container:
        local, restart = pga_service()
    command([sys.executable, "-m", "alembic", "upgrade", "head"])
    status = mesh_status(local)
    ready = bool(status.get("iroh_endpoint_id"))
    if not ready and path.exists():
        try:
            active = asyncio.run(operator_command({"action": "status"}))
            ready = active.get("id") == iroh_pair.load(path).endpoint_id
        except (FileNotFoundError, ConnectionRefusedError):
            pass
    role = args.role
    if not role:
        if ready:
            role = "create"  # Display another invitation for this same network.
        elif path.exists() and iroh_pair.load(path).pending_join is not None:
            role = "join"
        elif config_path().exists():
            role = "create"
        else:
            mode = input("已有数据的首台电脑选 1；加入已有网络选 2：[1/2] ").strip()
            if mode not in ("", "1", "2"):
                raise ValueError("请选择 1 或 2")
            role = "join" if mode == "2" else "create"
    if role == "join":
        code = getpass.getpass("粘贴另一台 PGA 给出的 iroh 节点配对码：").strip()
        if ready:
            asyncio.run(operator_command({"action": "join", "code": code}))
        else:
            asyncio.run(join_offline_node(code, relay_urls=args.relay_urls))
    elif not ready:
        key = identity(path)
        iroh_pair.initialize_node(endpoint_id=key.public().to_bytes().hex(), endpoint_secret_key=key.to_bytes(),
                                  relay_urls=args.relay_urls)
    issued_during_job = False
    if not ready:
        if local_jobs_running(local):
            asyncio.run(activate_during_job(local, args, role))
            issued_during_job = role == "create"
        if restart is None:
            # The host-side Compose wrapper restarts the service after this
            # container command exits. 75 requests an invitation afterwards.
            raise SystemExit(75 if role == "create" and not args.activate_only and not issued_during_job else 76)
        command(restart)
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            try:
                if get_json(local + "/v1/mesh/status").get("iroh_endpoint_id") == iroh_pair.load().endpoint_id:
                    break
            except (ValueError, OSError, httpx.HTTPError):
                pass
            time.sleep(1)
        else:
            raise ValueError("PGA 尚未启用 iroh。请核对服务目录、UDP 监听端口及 PGA 日志")
    print(f"本机 PGA 入口 {local}；同步状态 {local}/v1/mesh/status")
    if role == "join":
        print("设备已配对。请等同步游标追平后，再在此节点继续原来的对话。")
    elif not args.activate_only and not issued_during_job:
        show_invitation(asyncio.run(operator_command({"action": "invite", "role": args.invite_role})))


def main():
    global ROOT
    parser = argparse.ArgumentParser()
    parser.add_argument("--tailscale", help="path to the host Tailscale executable (WSL)")
    parser.add_argument("--installed-checkout", type=Path, help="run this wizard against an existing local WSL installation")
    parser.add_argument("--role", choices=("create", "join"), help="skip the role prompt for a known installation")
    parser.add_argument("--transport", choices=("iroh", "tailscale"), help="default: iroh; existing Tailscale is optional")
    parser.add_argument("--invite-role", choices=("sync", "mobile"), default="sync",
                        help="issue a replication or browser-gateway invitation")
    parser.add_argument("--container", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--activate-only", action="store_true", help="activate the node without printing an invitation")
    inspect = parser.add_mutually_exclusive_group()
    inspect.add_argument("--status", action="store_true", help="show sync health, including during a live service upgrade")
    inspect.add_argument("--list-peers", action="store_true", help="list trusted iroh device public keys")
    inspect.add_argument("--revoke", metavar="ENDPOINT_ID", help="remove trust in an iroh device")
    relays = parser.add_mutually_exclusive_group()
    relays.add_argument("--relay", dest="relay_urls", action="append", metavar="HTTPS_URL",
                        help="use a self-hosted iroh relay for this new identity (repeatable)")
    relays.add_argument("--no-relay", dest="relay_urls", action="store_const", const=[],
                        help="use direct routes only")
    parser.add_argument("--preflight", action="store_true",
                        help="read-only summary of this install's pairing readiness")
    args = parser.parse_args()
    if args.installed_checkout:
        from pga.agents.pool import ROOT as installed
        if args.installed_checkout.resolve() != installed.resolve():
            raise ValueError("组网向导加载的 PGA 与指定的已安装节点不一致")
        ROOT = installed.resolve()
    os.chdir(ROOT)
    load_dotenv(ROOT / ".env", override=True)
    if db_url := os.environ.get("PGA_DATABASE_URL"):
        # Match the service launcher when a pre-existing .env uses postgresql://.
        if __package__:
            from .install import normalized_url
        else:
            from install import normalized_url
        os.environ["PGA_DATABASE_URL"] = normalized_url(db_url)
    if args.preflight:
        try:
            print(json.dumps(pairing_preflight(), separators=(",", ":")))
        except Exception:
            # Do not leak database URLs or connection details in a diagnostic screen.
            print(json.dumps({"available": False, "pair_ready": False}, separators=(",", ":")))
            raise SystemExit(1)
        return
    if args.transport == "tailscale" or (args.transport is None and args.tailscale):
        run(args.tailscale, args.role)
    else:
        run_iroh(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, httpx.HTTPError, KeyboardInterrupt) as exc:
        sys.exit(f"组网未完成：{exc}")
