"""Pair a browser gateway and serve one approved PGA UI on loopback for HTTPS."""
from __future__ import annotations

import argparse
import asyncio
import getpass
from pathlib import Path

from . import iroh_pair
from .iroh_runtime import identity, join_offline_node
from .iroh_transport import IrohTransport, ticket_id


async def serve(path, port, peer_id=None):
    def approved(key, scope):
        return scope == "http" and any(p.endpoint_id == key and p.role == "mobile"
                                       for p in iroh_pair.load(path).peers)
    cfg = iroh_pair.load(path)
    peers = [p for p in cfg.peers if p.role == "mobile" and (not peer_id or p.endpoint_id == peer_id)]
    if len(peers) != 1:
        raise ValueError("pair a mobile invitation first, or select one paired owner with --peer")
    peer = peers[0]
    if not peer.ticket or ticket_id(peer.ticket) != peer.endpoint_id:
        raise ValueError("gateway ticket does not belong to the paired PGA node")
    transport = IrohTransport(secret_key=identity(path).to_bytes(), local_port=None, authorize=approved,
                              relay_urls=cfg.relay_urls)
    try:
        await transport.start()
        url = await transport.gateway(peer.ticket, port=port, scope="http")
        print(f"PGA browser gateway listening at {url} for the authenticated HTTPS frontend.", flush=True)
        await asyncio.Event().wait()
    finally:
        await transport.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pair", "serve"))
    parser.add_argument("--state", type=Path, default=iroh_pair.config_path())
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--peer", help="paired endpoint public key to expose")
    parser.add_argument("--relay", action="append", help="self-hosted HTTPS relay for a new gateway")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid gateway port")
    try:
        if args.action == "pair":
            code = getpass.getpass("PGA mobile invitation: ").strip()
            asyncio.run(join_offline_node(code, path=args.state, mobile_only=True, relay_urls=args.relay))
            print("Gateway paired. Start the HTTPS frontend and open /mobile/ on iPhone.")
        else:
            asyncio.run(serve(args.state, args.port, args.peer))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"Gateway setup: {exc}\n")


if __name__ == "__main__":
    main()
