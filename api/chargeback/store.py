"""Storage access behind one small interface: local files for tests and local runs, Azure Blob Storage in Azure.

BlobStore signs in with the Function App's managed identity (DefaultAzureCredential): no keys or connection
strings. The identity needs Storage Blob Data Reader on the exports container and Storage Blob Data Contributor
on the results container (granted in infra/main.tf).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class BlobInfo:
    name: str
    last_modified: datetime
    size: int


class LocalStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def list(self, prefix: str = "") -> list[BlobInfo]:
        base = self.root
        out = []
        if not base.exists():
            return out
        for p in base.rglob("*"):
            if p.is_file():
                name = p.relative_to(base).as_posix()
                if name.startswith(prefix):
                    st = p.stat()
                    out.append(
                        BlobInfo(
                            name,
                            datetime.fromtimestamp(st.st_mtime, tz=UTC),
                            st.st_size,
                        )
                    )
        return sorted(out, key=lambda b: b.name)

    def read_bytes(self, name: str) -> bytes:
        return (self.root / name).read_bytes()

    def write_text(
        self, name: str, text: str, content_type: str = "application/json"
    ) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def exists(self, name: str) -> bool:
        return (self.root / name).is_file()


class BlobStore:  # pragma: no cover - needs Azure
    def __init__(self, account_url: str, container: str):
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import ContainerClient

        self._client = ContainerClient(
            account_url=account_url,
            container_name=container,
            credential=DefaultAzureCredential(),
        )

    def list(self, prefix: str = "") -> list[BlobInfo]:
        return [
            BlobInfo(b.name, b.last_modified, b.size or 0)
            for b in self._client.list_blobs(name_starts_with=prefix or None)
        ]

    def read_bytes(self, name: str) -> bytes:
        return self._client.download_blob(name).readall()

    def write_text(
        self, name: str, text: str, content_type: str = "application/json"
    ) -> None:
        from azure.storage.blob import ContentSettings

        self._client.upload_blob(
            name,
            text.encode("utf-8"),
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
        )

    def exists(self, name: str) -> bool:
        return self._client.get_blob_client(name).exists()
