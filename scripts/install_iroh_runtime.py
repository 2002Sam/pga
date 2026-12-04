"""Update only the iroh runtime in an existing WSL deployment from a PGA release."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile


LEGACY = {
    "pages.py": "e459d4a2941cd9577d4a28f077e8d0b4644af72a07f73be129cfaacadbc3e2de",
    "app-pages.js": "22f2ac69377b42a687a02603b66a1bc85ee15f5a4d201659ab974ec6bbcd090d",
    "network.py": "7753ef4b6aacc75f9f0aa3125584c59e371ebab14066635483f8f82a8acf2051",
    "sync.py": "accca29fe9ae06851e5969a970c3cf3254c8daa4ebfe062c957982b7bfc83372",
    "files.py": "6a49ae0150ade106d1eb321be09a45b5c2da378a471080410f142c7a06b0c61e",
    "config.py": "a89d864009207caffbc7dfab51cee1b6f9c2fb77ada58a3ca0c190c06d286348",
    "hub.py": "d8e6e113784ce179ae6e4138d913855635109d73b4c6c3953c31aea3ae03b516",
}
DEVICE_PAGE_RELEASE = {
    "app-pages.js": "0e2a86db2b8b7bd4203548e70bc5c495891931e1174379ae97e7c1b08b9b4f73",
    "hub.py": "3849b3da16e9ea66652ec25698e67e68e45f8e0cf879671ad3f4bd53cbc8b699",
}
WORKSPACE_BASE_RELEASE = {
    "links.py": "1d8a92617979525394e4f7d28e1fb41150174bcca3cae373b4de833b92278ccf",
    "routing.py": "643d632214fd2b74c9561a354984609a87f1a9e611fd4f93c68bd5ee423ea87d",
    "adapters.py": "7b56b926ad20a18b8c5f9b4cbb310c7f4b98a1c6c54e4090a9c7eaa6610c6a12",
    "hub.py": "d9926d551d5f8d6e6a8dbd3517a392681f5af027721c561cdb1f31c0cd760a5c",
    "iroh_pair.py": "1bf1773ff46641960266015b71c2d3340b8045927f96967adde919b0440db2bc",
    "iroh_transport.py": "f74d58d40b66d0c62764fcb468648e97287dcb7f52d438358b788ef517d572c7",
    "iroh_runtime.py": "79a348d02c72e69d8705587d2f4e2cab6cfaef112df487222904ca15f1cb6f31",
    "app-pages.js": "6effed8153cc2e7f3392d939ec573ab941d468b71ee66f7b8a0e9c47a3cdfe9d",
}
DEVICE_SETTINGS_RELEASE = {
    "model-settings.css": "5a86c546b07a57294f2fb2b234026a102ee85bb2463b98e232b1171f4928485f",
    "model-settings.js": "a32ab7cd6783b9dd15c84bd6998fda9927808a1510d641e36b5e75b2e4cdaa9d",
    "hub.py": "ce83c91f891fc97f73b613d72f3b3ee46b86bb112b0b2283cb39f3823a5384ac",
    "iroh_runtime.py": "24d2eb7c1e59cf725ce3103fd742855bd579f4496cfbe8903660c40bdb416789",
}
AGENT_MODULES = ("links.py", "routing.py", "adapters.py")
EARLIER_WSL_WIZARD = "4a40122c6df2bf678068ef00eac1b5d5305e71bb69c58e099ffa207cd212e54f"
MODULES = ("workspace_settings.py", "workspace.py", "iroh_activation.py", "iroh_pair.py", "iroh_transport.py", "iroh_runtime.py", "sync.py", "files.py", "config.py", "hub.py")


def publish(target, data, mode):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)


def install(source: Path, target: Path):
    source, target = source.resolve(), target.resolve()
    if source == target:
        return
    folder = target / "src/pga/mesh"
    if folder.resolve() != folder or not (folder / "pairing.py").is_file():
        raise ValueError("expected an installed PGA mesh checkout")
    state = target / ".pga-install"
    state.mkdir(mode=0o700, exist_ok=True)
    manifest = state / "iroh-source.json"
    with (state / "iroh-source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = {**LEGACY, **(json.loads(manifest.read_bytes()) if manifest.exists() else {})}
        changed, hashes = [], {}
        for name in (*MODULES, *AGENT_MODULES, "network.py", "iroh_wheels.py", "app-pages.js", "model-settings.js", "model-settings.css", "pages.py"):
            location = Path("scripts" if name in {"network.py", "iroh_wheels.py"} else "src/pga/mesh") / name
            if name in ("app-pages.js", "model-settings.js", "model-settings.css"):
                location = Path("src/pga/web") / name
            elif name in AGENT_MODULES:
                location = Path("src/pga/agents") / name
            elif name == "pages.py":
                location = Path("src/pga") / name
            data = (source / location).read_bytes()
            dest = target / location
            if dest.parent.resolve() != dest.parent:
                raise ValueError(f"symlink in installed module path: {name}")
            if dest.is_symlink():
                raise ValueError(f"symlink in installed mesh module: {name}")
            digest = hashlib.sha256(data).hexdigest()
            hashes[name] = digest
            if dest.exists():
                old = hashlib.sha256(dest.read_bytes()).hexdigest()
                if old == digest:
                    continue
                compatible = old in (previous.get(name), DEVICE_PAGE_RELEASE.get(name), WORKSPACE_BASE_RELEASE.get(name), DEVICE_SETTINGS_RELEASE.get(name)) or (name == "network.py" and old == EARLIER_WSL_WIZARD)
                if not compatible:
                    if name == "network.py":
                        hashes.pop(name)
                        print("Preserved customized scripts/network.py. Use the Windows launcher for this release.")
                        continue
                    raise ValueError(f"existing {name} has local changes; merge this release into your Linux checkout first")
            changed.append((dest, data))
        for dest, data in changed:
            publish(dest, data, 0o644)
        publish(manifest, json.dumps(hashes).encode(), 0o600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    try:
        install(args.source, args.target)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"PGA source update: {exc}\n")
