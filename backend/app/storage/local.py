"""Local volume storage backend storing random UUID keys strictly outside web root."""

from __future__ import annotations

import uuid
from pathlib import Path

from app.storage.base import StorageBackend


class LocalStorageBackend(StorageBackend):
    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_target(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if self.root not in target.parents and target != self.root:
            raise ValueError("Invalid storage key path traversal attempt")
        return target

    def save_bytes(self, data: bytes, suffix: str = "") -> str:
        clean_suffix = ""
        if suffix:
            clean_suffix = "." + "".join(ch for ch in suffix.lstrip(".") if ch.isalnum())[:12]
        token = uuid.uuid4().hex
        key = f"{token[:2]}/{token[2:4]}/{token}{clean_suffix}"
        target = self._safe_target(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return key

    def read_bytes(self, key: str) -> bytes:
        return self._safe_target(key).read_bytes()

    def resolve_path(self, key: str) -> Path:
        return self._safe_target(key)

    def exists(self, key: str) -> bool:
        return self._safe_target(key).is_file()

    def delete(self, key: str) -> None:
        target = self._safe_target(key)
        if target.exists():
            target.unlink()
