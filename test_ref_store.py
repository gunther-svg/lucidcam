from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ref_store import ReferenceStore, SavedReference, compute_file_hash


class TestComputeFileHash(unittest.TestCase):
    def test_deterministic_and_matches_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bin"
            payload = b"lucidcam-ref-bytes" * 10000  # larger than 64 KB chunk
            path.write_bytes(payload)

            expected = hashlib.sha256(payload).hexdigest()
            self.assertEqual(compute_file_hash(path), expected)
            self.assertEqual(compute_file_hash(str(path)), expected)

    def test_differs_for_different_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "a.png"
            p2 = Path(tmp) / "b.png"
            p1.write_bytes(b"image-bytes-1")
            p2.write_bytes(b"image-bytes-2")

            self.assertNotEqual(compute_file_hash(p1), compute_file_hash(p2))


class TestSavedReference(unittest.TestCase):
    def test_has_anchors_property(self) -> None:
        empty = SavedReference(sha256="abc", name="a.png", image_path="a.png", source_path="a.png")
        self.assertFalse(empty.has_anchors)

        whitespace = SavedReference(
            sha256="abc", name="a.png", image_path="a.png", source_path="a.png", face="  ", build="\t", outfit="\n"
        )
        self.assertFalse(whitespace.has_anchors)

        with_face = SavedReference(
            sha256="abc", name="a.png", image_path="a.png", source_path="a.png", face="oval face"
        )
        self.assertTrue(with_face.has_anchors)


class TestReferenceStore(unittest.TestCase):
    def _write_image(self, directory: Path, name: str, content: bytes) -> Path:
        path = directory / name
        path.write_bytes(content)
        return path

    def test_save_copies_image_and_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._write_image(root, "portrait.PNG", b"fake-png-data")
            store_dir = root / "store"

            store = ReferenceStore(store_dir)
            saved = store.save_reference(
                src,
                face="sharp jawline",
                build="athletic",
                outfit="black jacket",
                provider="openai",
                model="gpt-4o",
            )

            expected_sha = compute_file_hash(src)
            expected_copy = store_dir / "images" / f"{expected_sha}.png"
            self.assertEqual(saved.sha256, expected_sha)
            self.assertEqual(saved.name, "portrait.PNG")
            self.assertEqual(Path(saved.image_path), expected_copy)
            self.assertEqual(saved.source_path, str(src))
            self.assertTrue(expected_copy.exists())
            self.assertEqual(expected_copy.read_bytes(), b"fake-png-data")
            self.assertTrue(saved.has_anchors)

            # Reload from disk in a fresh instance
            reloaded = ReferenceStore(store_dir)
            got = reloaded.get(expected_sha)
            self.assertIsNotNone(got)
            assert got is not None
            self.assertEqual(got.face, "sharp jawline")
            self.assertEqual(got.build, "athletic")
            self.assertEqual(got.outfit, "black jacket")
            self.assertEqual(got.provider, "openai")
            self.assertEqual(got.model, "gpt-4o")
            self.assertEqual(Path(got.image_path), expected_copy)

    def test_save_reference_preserves_existing_anchors_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._write_image(root, "ref.jpg", b"jpeg-bytes")
            store = ReferenceStore(root / "store")

            first = store.save_reference(
                src,
                face="green eyes",
                build="slim",
                outfit="denim shirt",
                provider="gemini",
                model="gemini-2.5-flash",
            )
            second = store.save_reference(src)

            self.assertEqual(second.sha256, first.sha256)
            self.assertEqual(second.face, "green eyes")
            self.assertEqual(second.build, "slim")
            self.assertEqual(second.outfit, "denim shirt")
            self.assertEqual(second.provider, "gemini")
            self.assertEqual(second.model, "gemini-2.5-flash")

            # Explicit preserve_existing_anchors=False allows clearing via save_reference
            cleared = store.save_reference(src, preserve_existing_anchors=False)
            self.assertEqual(cleared.face, "")
            self.assertEqual(cleared.build, "")
            self.assertEqual(cleared.outfit, "")
            self.assertFalse(cleared.has_anchors)

    def test_update_anchors_replaces_and_clears_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self._write_image(root, "hero.png", b"hero-bytes")
            store_dir = root / "store"
            store = ReferenceStore(store_dir)

            self.assertIsNone(store.update_anchors("nonexistent", "f", "b", "o"))

            saved = store.save_reference(src, face="old face", build="old build", outfit="old outfit")
            updated = store.update_anchors(
                saved.sha256,
                face="new face",
                build="new build",
                outfit="new outfit",
                provider="anthropic",
                model="claude-sonnet",
            )
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.face, "new face")
            self.assertEqual(updated.provider, "anthropic")

            reloaded = ReferenceStore(store_dir)
            got = reloaded.get(saved.sha256)
            assert got is not None
            self.assertEqual(got.face, "new face")
            self.assertEqual(got.build, "new build")
            self.assertEqual(got.outfit, "new outfit")
            self.assertEqual(got.model, "claude-sonnet")

            # Explicit clear
            cleared = reloaded.update_anchors(saved.sha256, "", "", "", "", "")
            assert cleared is not None
            self.assertFalse(cleared.has_anchors)
            reloaded2 = ReferenceStore(store_dir)
            got2 = reloaded2.get(saved.sha256)
            assert got2 is not None
            self.assertFalse(got2.has_anchors)

    def test_list_recent_sorts_limits_and_skips_deleted_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ReferenceStore(root / "store")

            with mock.patch("ref_store.time.time", side_effect=[100.0, 200.0, 300.0, 400.0]):
                e1 = store.save_reference(self._write_image(root, "1.png", b"1"))
                e2 = store.save_reference(self._write_image(root, "2.png", b"2"))
                e3 = store.save_reference(self._write_image(root, "3.png", b"3"))
                e4 = store.save_reference(self._write_image(root, "4.png", b"4"))

            # Delete copied image for e3 externally
            Path(e3.image_path).unlink()

            recent = store.list_recent(limit=10)
            self.assertEqual([e.sha256 for e in recent], [e4.sha256, e2.sha256, e1.sha256])

            limited = store.list_recent(limit=2)
            self.assertEqual([e.sha256 for e in limited], [e4.sha256, e2.sha256])

            self.assertIsNone(store.get(e3.sha256))
            self.assertEqual(store.list_recent(limit=0), [])

    def test_delete_removes_entry_and_copied_file_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_copied = self._write_image(root, "copied.png", b"copied-bytes")
            src_ext = self._write_image(root, "external.png", b"external-bytes")
            store_dir = root / "store"
            store = ReferenceStore(store_dir)

            self.assertFalse(store.delete("missing"))

            copied_entry = store.save_reference(src_copied, copy_image=True)
            ext_entry = store.save_reference(src_ext, copy_image=False)

            copied_file = Path(copied_entry.image_path)
            self.assertTrue(copied_file.exists())

            self.assertTrue(store.delete(copied_entry.sha256))
            self.assertFalse(copied_file.exists())
            self.assertTrue(src_copied.exists())
            self.assertIsNone(store.get(copied_entry.sha256))

            # External reference deletion must NOT delete external source file
            self.assertTrue(store.delete(ext_entry.sha256))
            self.assertTrue(src_ext.exists())
            self.assertIsNone(store.get(ext_entry.sha256))

            # Persisted after reload
            reloaded = ReferenceStore(store_dir)
            self.assertEqual(reloaded.list_recent(), [])

    def test_corrupt_index_recovers_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = Path(tmp) / "store"
            store_dir.mkdir(parents=True)
            (store_dir / "index.json").write_text("{not valid json!!!", encoding="utf-8")

            with self.assertLogs("ref_store", level="WARNING"):
                store = ReferenceStore(store_dir)

            self.assertEqual(store.list_recent(), [])

            src = self._write_image(Path(tmp), "ok.png", b"ok-bytes")
            saved = store.save_reference(src, face="smile")
            reloaded = ReferenceStore(store_dir)
            got = reloaded.get(saved.sha256)
            self.assertIsNotNone(got)
            assert got is not None
            self.assertEqual(got.face, "smile")


if __name__ == "__main__":
    unittest.main()
