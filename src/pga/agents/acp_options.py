"""Model and reasoning select options advertised by an ACP session."""
import json
import tempfile

from pga.agents import links
from pga.agents.base import AgentError


def leaves(opt: dict) -> list[dict]:
    """ACP config options are select leaves, optionally nested one level under provider groups."""
    out: list[dict] = []
    for item in opt.get("options") or []:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("options"), list):
            out += [x for x in item["options"] if isinstance(x, dict) and "value" in x]
        elif "value" in item:
            out.append(item)
    return out


def model_name(opt: dict | None) -> str | None:
    """The model the bridge says a fresh session starts with, for the working card."""
    raw = str((opt or {}).get("currentValue") or "")
    try:
        decoded = json.loads(raw)
    except ValueError:
        decoded = None
    return str(decoded[-1]) if isinstance(decoded, list) and decoded else (raw or None)


def option(st, key):
    return next((o for o in st["options"] if o.get("id") == key), {})

def set_option(proc, st, key, value) -> None:
    opt = option(st, key)
    if value is None or value not in [leaf.get("value") for leaf in leaves(opt)]:
        raise AgentError(f"ACP 当前不支持所选 {key}: {value}")
    if opt.get("currentValue") == value:
        return
    result = proc.request("session/set_config_option", {"sessionId": st["sid"], "configId": key, "value": value}, 12)
    if "configOptions" in result:
        st["options"] = result["configOptions"]
        if option(st, key).get("currentValue") != value:
            raise AgentError(f"ACP 未应用所选 {key}: {value}")
    else:
        opt["currentValue"] = value


def discover_models(argv: list[str], env: dict, effort_key: str) -> tuple[list[dict], str | None]:
    with tempfile.TemporaryDirectory(prefix="pga-acp-options-") as cwd:
        try:
            proc = links.RpcProcess(argv, env, cwd, lambda m: None, lambda m: {}, jsonrpc=True)
        except links.LinkDown:
            return [], None
        sid = None
        try:
            proc.request("initialize", {"protocolVersion": 1, "clientInfo": {"name": "PGA", "version": "1"}, "clientCapabilities": {}}, 8)
            session = proc.request("session/new", {"cwd": cwd, "mcpServers": []}, 8)
            sid = session["sessionId"]
            st = {"sid": sid, "options": session.get("configOptions") or []}
            opt = option(st, "model")
            default = model_name(opt)
            models = []
            for leaf in leaves(opt):
                value = leaf["value"]
                mid = model_name({"currentValue": value})
                try:
                    set_option(proc, st, "model", value)
                except (AgentError, links.RpcError):
                    continue
                effort_opt = option(st, effort_key)
                models.append({"id": mid, "label": leaf.get("name") or mid, "images": False,
                               "default_effort": effort_opt.get("currentValue"),
                               "efforts": [e["value"] for e in leaves(effort_opt)]})
            return models, default
        except (KeyError, OSError, links.LinkDown):
            return [], None
        finally:
            if sid:
                try:
                    proc.request("session/close", {"sessionId": sid}, 3)
                except links.LinkDown:
                    pass
            proc.close()

