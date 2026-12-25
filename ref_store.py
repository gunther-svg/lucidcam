from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_HASH_CHUNK_SIZE = 65536


def compute_file_hash(file_path: str | Path) -> str:
    """Compute the SHA-256 hex digest of a file's raw bytes in 64 KB chunks."""
    digest = hashlib.sha256()
    with Path(file_path).open("rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class SavedReference:
    """Metadata and cached appearance anchors for a saved reference image."""

    sha256: str
    name: str
    image_path: str
    source_path: str
    face: str = ""
    build: str = ""
    outfit: str = ""
    provider: str = ""
    model: str = ""
    updated_at: float = 0.0

    @property
    def has_anchors(self) -> bool:
        return bool(self.face.strip() or self.build.strip() or self.outfit.strip())


def default_store_dir() -> Path:
    """Return the platform-appropriate default directory for saved references."""
    if sys.platform == "win32" or os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / ".local" / "share"))
        return base / "LucidCam" / "references"
    return Path.home() / ".local" / "share" / "lucidcam" / "references"


class ReferenceStore:
    """Persistent local store of reference images and cached appearance anchors."""

    def __init__(self, base_dir: Optional[str | Path] = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else default_store_dir()
        self.images_dir = self.base_dir / "images"
        self.index_path = self.base_dir / "index.json"
        self._entries: dict[str, SavedReference] = {}
        self._load_index()

    def _load_index(self) -> None:
        if not self.index_path.exists():
            self._entries = {}
            return
        try:
            raw_text = self.index_path.read_text(encoding="utf-8")
            data = json.loads(raw_text)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Failed to load reference store index %s: %s; resetting.", self.index_path, exc)
            self._entries = {}
            return

        if not isinstance(data, dict):
            logger.warning("Reference store index %s has unexpected format; resetting.", self.index_path)
            self._entries = {}
            return

        loaded: dict[str, SavedReference] = {}
        for key, item in data.items():
            if not isinstance(item, dict):
                logger.warning("Skipping invalid reference entry for key %r.", key)
                continue
            try:
                sha256 = str(item.get("sha256") or key)
                entry = SavedReference(
                    sha256=sha256,
                    name=str(item.get("name", "")),
                    image_path=str(item["image_path"]),
                    source_path=str(item.get("source_path", "")),
                    face=str(item.get("face", "")),
                    build=str(item.get("build", "")),
                    outfit=str(item.get("outfit", "")),
                    provider=str(item.get("provider", "")),
                    model=str(item.get("model", "")),
                    updated_at=float(item.get("updated_at", 0.0)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed reference entry %r: %s", key, exc)
                continue
            loaded[entry.sha256] = entry

        self._entries = loaded

    def _save_index(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        payload = {sha: asdict(entry) for sha, entry in self._entries.items()}
        serialized = json.dumps(payload, indent=2, sort_keys=True)
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.base_dir,
                prefix=".index_",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(serialized)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.index_path)
        except Exception:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def get(self, sha256: str) -> Optional[SavedReference]:
        """Return the entry for ``sha256`` if present and its image still exists."""
        entry = self._entries.get(sha256)
        if entry is None:
            return None
        if not Path(entry.image_path).exists():
            return None
        return entry

    def save_reference(
        self,
        file_path: str | Path,
        face: str = "",
        build: str = "",
        outfit: str = "",
        provider: str = "",
        model: str = "",
        copy_image: bool = True,
        sha256: Optional[str] = None,
        preserve_existing_anchors: bool = True,
    ) -> SavedReference:
        """Save a reference image (optionally copying it into the store) and persist metadata."""
        src = Path(file_path)
        digest = sha256 if sha256 else compute_file_hash(src)
        existing = self._entries.get(digest)

        if copy_image:
            self.images_dir.mkdir(parents=True, exist_ok=True)
            dest = self.images_dir / f"{digest}{src.suffix.lower()}"
            if not dest.exists() and src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            image_path = str(dest)
        else:
            image_path = str(src)

        new_has_anchors = bool(face.strip() or build.strip() or outfit.strip())
        if preserve_existing_anchors and existing is not None and existing.has_anchors and not new_has_anchors:
            final_face = existing.face
            final_build = existing.build
            final_outfit = existing.outfit
            final_provider = existing.provider
            final_model = existing.model
        else:
            final_face = face
            final_build = build
            final_outfit = outfit
            final_provider = provider
            final_model = model

        entry = SavedReference(
            sha256=digest,
            name=src.name,
            image_path=image_path,
            source_path=str(src),
            face=final_face,
            build=final_build,
            outfit=final_outfit,
            provider=final_provider,
            model=final_model,
            updated_at=time.time(),
        )
        self._entries[digest] = entry
        self._save_index()
        return entry

    def update_anchors(
        self,
        sha256: str,
        face: str,
        build: str,
        outfit: str,
        provider: str = "",
        model: str = "",
    ) -> Optional[SavedReference]:
        """Explicitly replace cached anchors for an existing entry and persist atomically."""
        entry = self._entries.get(sha256)
        if entry is None:
            return None
        entry.face = face
        entry.build = build
        entry.outfit = outfit
        entry.provider = provider
        entry.model = model
        entry.updated_at = time.time()
        self._save_index()
        return entry

    def list_recent(self, limit: int = 10) -> list[SavedReference]:
        """Return existing entries sorted by newest ``updated_at`` first, capped at ``limit``."""
        if limit <= 0:
            return []
        entries = [entry for entry in self._entries.values() if Path(entry.image_path).exists()]
        entries.sort(key=lambda e: e.updated_at, reverse=True)
        return entries[:limit]

    def delete(self, sha256: str) -> bool:
        """Delete an entry from the index and remove its copied image inside ``images_dir``."""
        entry = self._entries.pop(sha256, None)
        if entry is None:
            return False

        img_path = Path(entry.image_path).resolve()
        images_root = self.images_dir.resolve()
        try:
            img_path.relative_to(images_root)
            inside_store = True
        except ValueError:
            inside_store = False

        if inside_store and img_path.exists():
            try:
                img_path.unlink()
            except OSError as exc:
                logger.warning("Failed to delete cached image %s: %s", img_path, exc)

        self._save_index()
        return True
