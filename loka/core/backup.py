"""Baseline-preserving backup and rollback manager for patched game folders."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BackupManager:
    """Copies staged files into a game directory while maintaining a clean baseline."""

    MANIFEST_NAME = "manifest.json"
    FILES_DIRNAME = "files"

    @classmethod
    def install_from_staging(
        cls,
        game_dir: Path | str,
        staging_dir: Path | str,
        backup_dir: Path | str,
    ) -> dict[str, Any]:
        game_root = Path(game_dir).resolve()
        stage_root = Path(staging_dir).resolve()
        bak_root = Path(backup_dir).resolve()
        bak_files = bak_root / cls.FILES_DIRNAME
        manifest_path = bak_root / cls.MANIFEST_NAME

        bak_root.mkdir(parents=True, exist_ok=True)
        bak_files.mkdir(parents=True, exist_ok=True)

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            manifest = {
                "version": 1,
                "game_dir": str(game_root),
                "created_at": now,
                "updated_at": now,
                "entries": {},
            }

        entries: dict[str, dict[str, Any]] = manifest.setdefault("entries", {})
        installed_count = 0
        backed_up_now = 0
        added_now = 0

        for src in sorted(p for p in stage_root.rglob("*") if p.is_file()):
            rel = src.relative_to(stage_root)
            rel_key = rel.as_posix()
            dst = game_root / rel

            if rel_key not in entries:
                if dst.exists():
                    bak_dst = bak_files / rel
                    bak_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, bak_dst)
                    entries[rel_key] = {
                        "added": False,
                        "sha256": _sha256_file(dst),
                        "size": dst.stat().st_size,
                    }
                    backed_up_now += 1
                else:
                    entries[rel_key] = {
                        "added": True,
                        "sha256": None,
                        "size": None,
                    }
                    added_now += 1

            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            installed_count += 1

        manifest["updated_at"] = now
        manifest["installed"] = True
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        total_added = sum(1 for v in entries.values() if v.get("added"))
        total_backed_up = len(entries) - total_added
        return {
            "manifest_path": str(manifest_path),
            "backup_dir": str(bak_root),
            "installed_count": installed_count,
            "backed_up_now": backed_up_now,
            "added_now": added_now,
            "total_backed_up": total_backed_up,
            "total_added": total_added,
        }

    @classmethod
    def restore_backup(
        cls,
        game_dir: Path | str,
        backup_dir: Path | str,
    ) -> dict[str, int]:
        game_root = Path(game_dir).resolve()
        bak_root = Path(backup_dir).resolve()
        bak_files = bak_root / cls.FILES_DIRNAME
        manifest_path = bak_root / cls.MANIFEST_NAME

        if not manifest_path.exists():
            raise FileNotFoundError(f"Backup manifest not found: {manifest_path}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries: dict[str, dict[str, Any]] = manifest.get("entries", {})

        restored = 0
        removed = 0
        pruned_dirs: list[Path] = []

        for rel_key, meta in sorted(entries.items()):
            rel = Path(*rel_key.split("/"))
            target = game_root / rel
            if meta.get("added"):
                if target.exists():
                    target.unlink()
                    removed += 1
                parent = target.parent
                while parent != game_root and parent.is_relative_to(game_root):
                    pruned_dirs.append(parent)
                    parent = parent.parent
            else:
                original = bak_files / rel
                if not original.exists():
                    raise FileNotFoundError(f"Missing original backup copy: {original}")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, target)
                restored += 1

        # Remove empty directories created for added files, deepest first.
        for d in sorted(set(pruned_dirs), key=lambda p: len(p.parts), reverse=True):
            try:
                if d.exists() and d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
            except OSError:
                pass

        manifest["installed"] = False
        manifest["restored_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return {"restored": restored, "removed": removed}

    @classmethod
    def get_status(cls, backup_dir: Path | str) -> dict[str, Any]:
        """Return backup presence and whether the translation patch is currently installed."""
        manifest_path = Path(backup_dir).resolve() / cls.MANIFEST_NAME
        if not manifest_path.is_file():
            return {
                "has_backup": False,
                "patch_installed": False,
                "backed_up_files": 0,
                "added_files": 0,
            }
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries: dict[str, dict[str, Any]] = manifest.get("entries", {})
        added_files = sum(1 for v in entries.values() if v.get("added"))
        backed_up_files = len(entries) - added_files
        return {
            "has_backup": True,
            "patch_installed": bool(manifest.get("installed", bool(entries))),
            "backed_up_files": backed_up_files,
            "added_files": added_files,
        }
