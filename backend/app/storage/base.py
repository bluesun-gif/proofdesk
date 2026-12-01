"""Abstract storage interface so LocalStorageBackend can be swapped for S3/MinIO."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class StorageBackend(ABC):
    @abstractmethod
    def save_bytes(self, data: bytes, suffix: str = "") -> str:
        """Persist bytes under an opaque random key and return the storage key."""

    @abstractmethod
    def read_bytes(self, key: str) -> bytes:
        """Read bytes for a given storage key."""

    @abstractmethod
    def resolve_path(self, key: str) -> Path:
        """Resolve local filesystem path (for local backend or temp cache)."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if key exists."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove key if present."""
