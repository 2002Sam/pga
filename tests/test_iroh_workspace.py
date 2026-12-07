"""Exercise the installed Codex binaries over two independently keyed iroh endpoints."""
import asyncio
import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

pytest.importorskip("iroh")

from pga.agents.base import AUTO, AgentTask
from pga.agents.links import CodexServer
from pga.mesh.iroh_transport import IrohTransport
from pga.mesh.workspace import open_gateway, serve_worker, workspace_binary


@pytest.fixture
def command_provider():
    """An offline Responses endpoint requests one real tool call, then finishes."""
    outputs = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            outputs.extend(row["output"] for row in body["input"] if row.get("type") == "function_call_output")
            if outputs:
                item = {"id": "msg1", "type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": "done", "annotations": []}]}
            else:
                item = {"type": "function_call", "name": "exec_command", "call_id": "c1",
                        "arguments": json.dumps({"cmd": "pwd && printenv PGA_EXECUTION_DEVICE && cat proof.txt && touch written.txt"})}
            response = {"id": "resp2" if outputs else "resp1", "object": "response", "created_at": 1,
                        "model": "gpt-5.4", "status": "completed", "output": [item]}
            events = [{"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                      {"type": "response.output_item.added", "output_index": 0, "item": item},
                      {"type": "response.output_item.done", "output_index": 0, "item": item},
                      {"type": "response.completed", "response": response}]
            wire = "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield http.server_port, outputs
        finally:
            http.shutdown()
            thread.join()


@pytest.mark.skipif(not shutil.which("codex"), reason="Codex CLI required for native environment protocol")
@pytest.mark.parametrize("return_path", [False, True], ids=["direct", "reverse"])
def test_native_remote_environment(tmp_path, monkeypatch, command_provider, return_path):
    from pga.mesh import iroh_runtime

    async def run():
        scopes = {"sync"}
        src = IrohTransport(secret_key=os.urandom(32), local_port=None, relay_urls=[],
                            bind_addr="127.0.0.1:0", authorize=lambda key, scope: key == dst.endpoint_id and scope == "sync")
        dst = IrohTransport(secret_key=os.urandom(32), local_port=None, relay_urls=[],
                            bind_addr="127.0.0.1:0", authorize=lambda key, scope: key == src.endpoint_id and scope in scopes)
        workspace = tmp_path / "receiving node"
        dst.workspace_handler = lambda stream, key: serve_worker(stream, dst, key, workspace)
        src.workspace_handler = lambda *_: pytest.fail("peer has no execution grant here")
        await src.start()
        await dst.start()
        contacts = {"iroh://" + dst.endpoint_id: SimpleNamespace(ticket=dst.ticket())}
        runtime = SimpleNamespace(transport=src, sync_contacts=lambda: contacts)
        if return_path:
            # Simulate a NAT-only target. It can dial the source, but no
            # source-initiated dial is possible. Only its preopened session works.
            addr, key = dst._ticket_endpoint(src.ticket())
            await dst._session_for(addr, key, "exec-session")
            for _ in range(100):
                if src._usable_sessions((dst.endpoint_id, "exec-session")):
                    break
                await asyncio.sleep(.01)
            assert src._usable_sessions((dst.endpoint_id, "exec-session"))
            async def no_dial(*args):
                raise OSError("NAT prevents source-initiated connections")
            monkeypatch.setattr(src, "_dial_session", no_dial)
        server, url = await open_gateway(runtime, dst.endpoint_id)

        async def operator(request):
            assert request == {"action": "workspace", "peer": dst.endpoint_id[:32]}
            return url

        monkeypatch.setattr(iroh_runtime, "operator_command", operator)
        home = tmp_path / "source"
        home.mkdir()
        port, results = command_provider
        argv = [workspace_binary(), "app-server", "-c", 'model_provider="mock"', "-c", 'model_providers.mock.name="offline"',
                "-c", 'model_providers.mock.wire_api="responses"', "-c", 'model_providers.mock.requires_openai_auth=false',
                "-c", f'model_providers.mock.base_url="http://127.0.0.1:{port}/v1"']
        adapter = SimpleNamespace(name="test", server_command=lambda: argv,
                                  env=lambda: {**os.environ, "HOME": str(home), "CODEX_HOME": str(home)},
                                  config={"model": "gpt-5.4", "reasoning": "low"})
        app = None
        try:
            from websockets.asyncio.client import connect
            from websockets.exceptions import ConnectionClosed
            async with connect(url, proxy=None) as ws:
                await ws.send('{"id":1,"method":"initialize","params":{}}')
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), 5)
            assert not workspace.exists()
            scopes.add("workspace")
            app = await asyncio.to_thread(CodexServer.get, adapter, workspace_peer=dst.endpoint_id[:32])
            assert app.argv[app.argv.index("code_mode_host") - 1] == "--enable"
            env = await asyncio.to_thread(app.remote_environment)
            assert env["cwd"] == str(workspace.resolve())
            (home / "proof.txt").write_text("wrong-host")
            selected = workspace / "selected folder" if return_path else workspace
            selected.mkdir(exist_ok=True)
            (selected / "proof.txt").write_text("target-file")
            task = AgentTask(prompt="Check the workspace", workspace=str(home), permissions=AUTO,
                             meta={"effort": "low", **({"workspace_path": str(selected)} if return_path else {})}, timeout_s=30)
            result = await asyncio.to_thread(app.turn, adapter, task)
            assert result.ok, result.error
            assert dst.endpoint_id in results[0] and "target-file" in results[0] and "wrong-host" not in results[0]
            assert (selected / "written.txt").exists() and not (home / "written.txt").exists()
            async with connect(url, proxy=None) as ws:
                await ws.send('{"id":1,"method":"initialize","params":{}}')
                assert '"id":1' in await asyncio.wait_for(ws.recv(), 5)
                scopes.remove("workspace")
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), 5)
        finally:
            if app:
                await asyncio.to_thread(app.close)
            server.close()
            await server.wait_closed()
            await src.close()
            await dst.close()

    asyncio.run(run())


@pytest.mark.parametrize("timed_out", [True, False], ids=["slow-initialize", "closed-worker"])
def test_remote_environment_retry(monkeypatch, timed_out):
    from unittest.mock import AsyncMock, Mock
    from pga.agents.links import RpcRejected
    from pga.mesh import iroh_runtime

    monkeypatch.setattr(iroh_runtime, "operator_command", AsyncMock(return_value="ws://127.0.0.1:8181/probe"))
    server = CodexServer("test", [], {})
    reason = "timed out waiting for exec-server initialize handshake" if timed_out else "exec-server transport closed"
    server.rpc = Mock()
    server.rpc.request.side_effect = [{}, RpcRejected(reason), {"cwd": "file:///worker"}]
    if timed_out:
        assert server.remote_environment()["cwd"] == "/worker"
    else:
        with pytest.raises(RpcRejected, match=reason):
            server.remote_environment()
    methods = [call.args[0] for call in server.rpc.request.call_args_list]
    assert methods == ["environment/add", "environment/info"] + (["environment/info"] if timed_out else [])
