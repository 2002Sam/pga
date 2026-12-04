"""Durable replication of PGA-owned data directories. Each event retains its exact bytes."""
from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from pathlib import Path, PurePosixPath

from sqlalchemy import select

from pga.agents.pool import ROOT
from pga.db.models import MeshEvent, MeshFile
from . import sync

MAX_BYTES = 32 * 1024 * 1024
PREFIXES = ("state/pages", "state/uploads", "notes/memos", "notes/pad", "notes/timetables",
            "notes/inputs", "notes/knowledge", "workspaces")
IGNORE = {"node_modules", "__pycache__", "venv", "Thumbs.db", "desktop.ini"}
TEMP = (".tmp", ".pga-save", ".swp", ".part", ".pyc")


class Files:
    def __init__(self, root=None):
        self.root = Path(root or ROOT.parent).resolve()
        from pga.knowledge.uploads import ROOT as uploads
        self.folders = {p: self.root / p for p in PREFIXES}
        if root is None:
            from pga.knowledge.distill import ROOT as knowledge
            self.folders["state/uploads"] = uploads
            self.folders["notes/knowledge"] = knowledge

    def resolve(self, rel):
        path = PurePosixPath(rel)
        if path.as_posix() != rel or path.is_absolute() or "\\" in rel or any(
            p.startswith(".") or p in IGNORE or ":" in p for p in path.parts
        ) or rel.endswith(TEMP):
            raise ValueError("invalid mesh path")
        for prefix, folder in self.folders.items():
            if rel.startswith(prefix + "/"):
                target = folder / rel[len(prefix) + 1:]
                if target.resolve() != target.absolute():
                    raise ValueError("symlink in mesh path")
                return target
        raise ValueError("outside mesh directories")

    def queue(self, session, event):
        payload = event.payload
        rel = payload["rel"]
        self.resolve(rel)
        record = session.get(MeshFile, rel)
        if record is None:
            record = MeshFile(path=rel, mtime_ns=0, size=0, digest="")
            session.add(record)
        record.pending = event.seq

    def materialize(self, session):
        for record in session.scalars(select(MeshFile).where(MeshFile.pending.is_not(None))):
            event = session.get(MeshEvent, record.pending)
            target = self.resolve(record.path)
            if event.kind == "file_delete":
                target.unlink(missing_ok=True)
                session.delete(record)
                continue
            data = base64.b64decode(event.payload["content"], validate=True)
            digest = hashlib.sha256(data).hexdigest()
            if len(data) > MAX_BYTES or digest != event.payload["sha256"]:
                raise ValueError("mesh file checksum or size mismatch")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".mesh-", delete=False) as temp:
                tmp = Path(temp.name)
                try:
                    temp.write(data)
                    temp.flush()
                    os.fsync(temp.fileno())
                    temp.close()
                    os.replace(tmp, target)
                finally:
                    tmp.unlink(missing_ok=True)
            record.digest, record.size = digest, len(data)
            record.mtime_ns, record.pending = target.stat().st_mtime_ns, None

    def scan(self, factory, node):
        # An inbound event and this file's observation must not race. Hold the journal
        # lock only around individual changes and compare against the current manifest again.
        with factory.begin() as s:
            sync.lock(s)
            self.materialize(s)
            s.flush()
            previous = {r.path: (r.mtime_ns, r.size) for r in s.scalars(select(MeshFile))}
        seen = set()
        def scan_error(exc):
            raise exc
        for prefix, folder in self.folders.items():
            if not folder.exists() or folder.resolve() != folder.absolute():
                continue
            for directory, dirs, names in os.walk(folder, onerror=scan_error):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in IGNORE
                           and ":" not in d and "\\" not in d]
                for name in names:
                    path = Path(directory) / name
                    rel = prefix + "/" + path.relative_to(folder).as_posix()
                    if (name.startswith(".") or name in IGNORE or name.endswith(TEMP)
                            or ":" in name or "\\" in name):
                        continue
                    seen.add(rel)
                    if path.is_symlink() or not path.is_file():
                        continue
                    st = path.stat()
                    if st.st_size <= MAX_BYTES and previous.get(rel) != (st.st_mtime_ns, st.st_size):
                        self.observe(factory, node, rel)
        for rel in previous.keys() - seen:
            self.observe(factory, node, rel)

    def observe(self, factory, node, rel):
        with factory.begin() as s:
            sync.lock(s)
            row = s.get(MeshFile, rel)
            if row and row.pending is not None:
                return
            path = self.resolve(rel)
            if not path.exists():
                if row:
                    sync.append(s, node, "file_delete", {"rel": rel})
                    s.delete(row)
                return
            before = path.stat()
            if not path.is_file() or before.st_size > MAX_BYTES:
                return
            with path.open("rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) != before.st_size or path.stat().st_mtime_ns != before.st_mtime_ns:
                return
            digest = hashlib.sha256(data).hexdigest()
            if row is None or row.digest != digest:
                sync.append(s, node, "file_put", {"rel": rel, "sha256": digest,
                                                  "content": base64.b64encode(data).decode("ascii")})
            if row is None:
                row = MeshFile(path=rel)
                s.add(row)
            row.digest, row.size, row.mtime_ns = digest, len(data), before.st_mtime_ns
