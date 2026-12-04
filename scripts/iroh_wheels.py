"""Official iroh release wheels supported by the PGA deployment launchers."""
from __future__ import annotations

import hashlib
from pathlib import Path
import platform
import sys

VERSION = "1.2.0"
# PyPI release digests: https://pypi.org/pypi/iroh/1.2.0/json
DIGESTS = {
    "iroh-1.2.0-py3-none-macosx_11_0_arm64.whl": "d7c407d9483c8e0c7680e569f906e892a19d4c13af537ba9127f7de130c0d399",
    "iroh-1.2.0-py3-none-manylinux_2_28_aarch64.whl": "049eef820a5710093cb0cc9d645da00f69dfbf5b0ac7647741da2168b79d0c10",
    "iroh-1.2.0-py3-none-manylinux_2_28_x86_64.whl": "61222adc81745009f34ca1fed42633f6cac865c9ed35a4701eb8c0174cb8399a",
}


def verify(path: Path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != DIGESTS.get(path.name):
        raise ValueError("iroh wheel does not match its official release SHA-256: " + path.name)


def local_wheel(folder: Path) -> Path | None:
    tags = {("linux", "x86_64"): "manylinux_2_28_x86_64", ("linux", "aarch64"): "manylinux_2_28_aarch64",
            ("darwin", "arm64"): "macosx_11_0_arm64"}
    tag = tags.get((sys.platform, platform.machine().lower()))
    if tag:
        path = folder / f"iroh-{VERSION}-py3-none-{tag}.whl"
        if path.is_file():
            verify(path)
            return path
    return None
