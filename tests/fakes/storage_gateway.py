"""An in-memory storage-gateway with the real one's rules that matter to the API: members only,
relative paths without '..', never overwriting, offsets on append, size and sha256 on commit, and
no read."""

import hashlib
import time
from typing import Any

from app.integrations.storage_gateway.port import GatewayRefused


class FakeStorageGateway:
    def __init__(self) -> None:
        # project -> {username: uid}; project -> {path: entry}
        self.members: dict[str, dict[str, int]] = {}
        self.files: dict[str, dict[str, dict[str, Any]]] = {}
        self.uploads: dict[str, bytearray] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.keys_seen: list[str | None] = []
        # project -> {"key", "limit"}: folders made by create.
        self.created: dict[str, dict[str, Any]] = {}
        self.fail_next: str | None = None
        self.destroyed: list[str] = []

    def add_project(self, slug: str, members: dict[str, int]) -> None:
        self.members[slug] = members
        self.files[slug] = {}

    def _uid(self, project: str, person: str) -> int:
        if person not in self.members.get(project, {}):
            raise GatewayRefused("not_member")
        return self.members[project][person]

    @staticmethod
    def _parts(path: str, allow_root: bool = False) -> list[str]:
        if path in ("", "/") and allow_root:
            return []
        if not isinstance(path, str) or path.startswith("/"):
            raise GatewayRefused("invalid_path")
        parts = path.rstrip("/").split("/")
        if any(p in ("", ".", "..", ".uploads") for p in parts):
            raise GatewayRefused("invalid_path")
        return parts

    def _need_dir(self, tree, parts) -> None:
        if parts and tree.get("/".join(parts), {}).get("type") != "dir":
            raise GatewayRefused("not_found")

    async def call(
        self, op: str, project: str, person: str, key: str | None = None, **fields: Any
    ) -> dict[str, Any]:
        self.calls.append((op, project, person))
        self.keys_seen.append(key)
        uid = self._uid(project, person)
        tree = self.files[project]
        now = int(time.time())
        if op == "list":
            parts = self._parts(fields.get("path", ""), allow_root=True)
            self._need_dir(tree, parts)
            prefix = "/".join(parts)
            entries = []
            for path, entry in sorted(tree.items()):
                parent, _, name = path.rpartition("/")
                if parent == prefix:
                    entries.append(
                        {
                            "name": name,
                            "type": entry["type"],
                            "size": entry.get("size"),
                            "mtime": entry["mtime"],
                            "uid": entry["uid"],
                        }
                    )
            return {"ok": True, "entries": entries}
        if op == "mkdir":
            parts = self._parts(fields["path"])
            self._need_dir(tree, parts[:-1])
            path = "/".join(parts)
            if path in tree:
                raise GatewayRefused("exists")
            tree[path] = {"type": "dir", "mtime": now, "uid": uid}
            return {"ok": True}
        if op in ("rename", "move"):
            moves = []
            if op == "rename":
                parts = self._parts(fields["path"])
                if "/" in fields["new_name"] or fields["new_name"] in ("", ".", ".."):
                    raise GatewayRefused("invalid_path")
                moves.append(("/".join(parts), "/".join([*parts[:-1], fields["new_name"]])))
            else:
                target = self._parts(fields["to"], allow_root=True)
                self._need_dir(tree, target)
                for path in fields["paths"]:
                    parts = self._parts(path)
                    moves.append(("/".join(parts), "/".join([*target, parts[-1]])))
            for src, dst in moves:
                if src not in tree:
                    raise GatewayRefused("not_found")
                if dst in tree:
                    raise GatewayRefused("exists")
                for path in [p for p in tree if p == src or p.startswith(src + "/")]:
                    tree[dst + path[len(src) :]] = tree.pop(path)
            return {"ok": True, "moved": len(moves)} if op == "move" else {"ok": True}
        if op == "delete":
            for path in fields["paths"]:
                key = "/".join(self._parts(path))
                if key not in tree:
                    raise GatewayRefused("not_found")
                for p in [p for p in tree if p == key or p.startswith(key + "/")]:
                    del tree[p]
            return {"ok": True, "deleted": len(fields["paths"])}
        if op == "upload_open":
            if fields["upload_id"] in self.uploads:
                raise GatewayRefused("exists")
            if "dest" in fields:
                dest = "/".join(self._parts(fields["dest"]))
                self._need_dir(tree, dest.split("/")[:-1])
                if dest in tree:
                    raise GatewayRefused("exists")
                self.meta[fields["upload_id"]] = {"dest": fields["dest"], "length": fields["length"]}
            self.uploads[fields["upload_id"]] = bytearray()
            return {"ok": True, "offset": 0}
        if op == "upload_status":
            if fields["upload_id"] not in self.uploads:
                raise GatewayRefused("not_found")
            meta = self.meta.get(fields["upload_id"], {})
            return {
                "ok": True,
                "offset": len(self.uploads[fields["upload_id"]]),
                "length": meta.get("length"),
            }
        if op == "upload_commit":
            fields = {**self.meta.get(fields["upload_id"], {}), **fields}
            data = self.uploads.get(fields["upload_id"])
            if data is None:
                raise GatewayRefused("not_found")
            if len(data) != fields["length"]:
                raise GatewayRefused("length_mismatch")
            if fields.get("sha256") is not None and hashlib.sha256(data).hexdigest() != fields["sha256"]:
                raise GatewayRefused("checksum_mismatch")
            parts = self._parts(fields["dest"])
            self._need_dir(tree, parts[:-1])
            dest = "/".join(parts)
            if dest in tree:
                raise GatewayRefused("exists")
            tree[dest] = {"type": "file", "size": len(data), "mtime": now, "uid": uid}
            del self.uploads[fields["upload_id"]]
            self.meta.pop(fields["upload_id"], None)
            return {"ok": True, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if op == "upload_abort":
            self.uploads.pop(fields["upload_id"], None)
            return {"ok": True}
        if op == "usage":
            return {"ok": True, "bytes": sum(e.get("size") or 0 for e in tree.values())}
        raise GatewayRefused("not_found")

    async def platform(self, op: str, project: str, key: str | None = None, **fields: Any) -> dict[str, Any]:
        """create and quota as the real gateway answers them; `fail_next` makes the next call fail."""
        self.calls.append((op, project, ""))
        self.keys_seen.append(key)
        if self.fail_next:
            code, self.fail_next = self.fail_next, None
            raise GatewayRefused(code)
        if op == "create":
            limit = fields.get("quota_bytes")
            if not key or not isinstance(limit, int) or limit <= 0:
                raise GatewayRefused("invalid_request")
            if project in self.created:
                raise GatewayRefused("exists")
            self.created[project] = {"key": key, "limit": limit}
            self.members.setdefault(project, {})
            self.files.setdefault(project, {})
            return {"ok": True}
        if op == "quota":
            if project not in self.created:
                raise GatewayRefused("not_found")
            if fields.get("quota_bytes") is not None:
                self.created[project]["limit"] = fields["quota_bytes"]
            used = sum(e.get("size") or 0 for e in self.files.get(project, {}).values())
            return {"ok": True, "used": used, "limit": self.created[project]["limit"]}
        if op == "destroy":
            if fields.get("confirm") != project:
                raise GatewayRefused("invalid_request")
            if project not in self.created:
                raise GatewayRefused("not_found")
            self.created.pop(project)
            self.files.pop(project, None)
            self.destroyed.append(project)
            return {"ok": True}
        raise GatewayRefused("not_found")

    async def append(
        self, project: str, person: str, upload_id: str, offset: int, data: bytes, key: str | None = None
    ) -> int:
        self.keys_seen.append(key)
        self._uid(project, person)
        buffer = self.uploads.get(upload_id)
        if buffer is None:
            raise GatewayRefused("not_found")
        if len(buffer) != offset:
            raise GatewayRefused("offset_mismatch")
        buffer.extend(data)
        return len(buffer)
