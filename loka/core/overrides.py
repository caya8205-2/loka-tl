"""Workspace asset overrides and RPG Maker image encryption helpers."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

_RPGM_ENC_HEADER = bytes.fromhex("5250474d560000000003010000000000")
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".rpgmvp", ".png_"})
_ENCRYPTED_EXTS = frozenset({".rpgmvp", ".png_"})
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_DEFAULT_SCAN_DIRS: dict[str, tuple[str, ...]] = {
    "rpgm_mv": ("www/img/pictures", "www/img/system", "www/img/titles1", "www/img/titles2"),
    "rpgm_mz": ("img/pictures", "img/system", "img/titles1", "img/titles2"),
    "renpy": ("game/gui", "game/images"),
}


def _clean_rel_path(raw: str) -> PurePosixPath:
    norm = str(raw or "").replace("\\", "/").lstrip("/")
    if not norm:
        raise ValueError("Relative path cannot be empty.")
    if ":" in norm.split("/")[0]:
        raise ValueError(f"Absolute drive paths are not allowed: {raw}")
    posix = PurePosixPath(norm)
    if posix.is_absolute() or any(part in ("..", "") for part in posix.parts):
        raise ValueError(f"Unsafe relative path: {raw}")
    return posix


def _resolve_under(base: Path, rel: PurePosixPath) -> Path:
    root = base.resolve()
    target = (root / Path(*rel.parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path escapes base directory: {rel}") from exc
    return target


def read_rpgm_encryption_key(game_dir: Path | str, engine_type: str) -> bytes | None:
    """Return the 16-byte RPG Maker image encryption key from System.json, if present."""
    root = Path(game_dir).resolve()
    if engine_type == "rpgm_mv":
        sys_path = root / "www" / "data" / "System.json"
    elif engine_type == "rpgm_mz":
        sys_path = root / "data" / "System.json"
    else:
        return None
    if not sys_path.is_file():
        return None
    try:
        data = json.loads(sys_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    hex_key = str(data.get("encryptionKey") or "").strip()
    if len(hex_key) != 32:
        return None
    try:
        return bytes.fromhex(hex_key)
    except ValueError:
        return None


def decrypt_rpgm_image(data: bytes, key: bytes) -> bytes:
    """Decrypt an RPG Maker MV/MZ `.rpgmvp` or `.png_` buffer into plain PNG bytes."""
    if len(key) != 16:
        raise ValueError("RPG Maker encryption key must be 16 bytes.")
    if len(data) < 32 or data[:16] != _RPGM_ENC_HEADER:
        raise ValueError("Input file does not start with a valid RPG Maker encrypted header.")
    header = bytes(b ^ k for b, k in zip(data[16:32], key))
    return header + data[32:]


def encrypt_rpgm_image(png_bytes: bytes, key: bytes) -> bytes:
    """Encrypt plain PNG bytes into RPG Maker MV/MZ `.rpgmvp` / `.png_` format."""
    if len(key) != 16:
        raise ValueError("RPG Maker encryption key must be 16 bytes.")
    if len(png_bytes) < 16:
        raise ValueError("Image data is too short to encrypt.")
    enc_head = bytes(b ^ k for b, k in zip(png_bytes[:16], key))
    return _RPGM_ENC_HEADER + enc_head + png_bytes[16:]


def _scan_roots(game_root: Path, engine_type: str, subdir: str) -> list[Path]:
    if subdir.strip():
        rel = _clean_rel_path(subdir)
        candidate = _resolve_under(game_root, rel)
        return [candidate] if candidate.is_dir() else []

    configured = _DEFAULT_SCAN_DIRS.get(engine_type)
    if configured:
        return [
            game_root / Path(*d.split("/"))
            for d in configured
            if (game_root / Path(*d.split("/"))).is_dir()
        ]

    roots: list[Path] = []
    for child in sorted(game_root.iterdir()) if game_root.is_dir() else ():
        if child.is_dir() and child.name.endswith("_Data"):
            sa = child / "StreamingAssets"
            if sa.is_dir():
                roots.append(sa)
    return roots


def _resolve_original_file(proj_root: Path, game_root: Path, rel: PurePosixPath) -> Path:
    """Prefer clean baseline files from `backup/files/` when a patch is already installed."""
    backup_root = proj_root / "backup" / "files"
    if backup_root.is_dir():
        candidate = _resolve_under(backup_root, rel)
        if candidate.is_file():
            return candidate
    return _resolve_under(game_root, rel)


def list_ui_images(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    *,
    subdir: str = "",
    search: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List candidate UI image assets in the game folder and whether overrides exist."""
    proj_root = Path(project_dir).resolve()
    game_root = Path(game_dir).resolve()
    overrides_dir = proj_root / "overrides"
    q = search.strip().lower()
    items: list[dict[str, Any]] = []

    for scan_dir in _scan_roots(game_root, engine_type, subdir):
        for p in sorted(scan_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in _IMAGE_EXTS:
                continue
            rel_posix = p.relative_to(game_root).as_posix()
            if q and q not in rel_posix.lower():
                continue
            ov_path = overrides_dir / Path(*rel_posix.split("/"))
            has_ov = ov_path.is_file()
            orig_file = _resolve_original_file(proj_root, game_root, PurePosixPath(rel_posix))
            items.append(
                {
                    "relative_path": rel_posix,
                    "size_bytes": orig_file.stat().st_size,
                    "encrypted": p.suffix.lower() in _ENCRYPTED_EXTS,
                    "has_override": has_ov,
                    "override_path": str(ov_path) if has_ov else "",
                }
            )

    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(10000, int(limit)))
    return {
        "total": len(items),
        "offset": safe_offset,
        "limit": safe_limit,
        "overrides_dir": str(overrides_dir),
        "items": items[safe_offset : safe_offset + safe_limit],
    }


def prepare_ui_image(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
    *,
    from_override: bool = False,
) -> dict[str, Any]:
    """Export an inspectable image copy into `ui_inspect/`, decrypting RPGM images to PNG."""
    proj_root = Path(project_dir).resolve()
    game_root = Path(game_dir).resolve()
    rel = _clean_rel_path(relative_path)
    if from_override:
        src = _resolve_under(proj_root / "overrides", rel)
    else:
        src = _resolve_original_file(proj_root, game_root, rel)
    if not src.is_file():
        raise FileNotFoundError(f"UI image not found: {src}")

    raw = src.read_bytes()
    is_enc = src.suffix.lower() in _ENCRYPTED_EXTS
    out_rel = rel.with_suffix(".png") if is_enc else rel
    if is_enc and raw[:16] == _RPGM_ENC_HEADER:
        key = read_rpgm_encryption_key(game_root, engine_type)
        if key is None:
            raise ValueError("Missing or invalid encryptionKey in System.json.")
        raw = decrypt_rpgm_image(raw, key)
        if not raw.startswith(_PNG_MAGIC):
            raise ValueError("Decrypted image did not produce a valid PNG header.")

    inspect_root = proj_root / "ui_inspect"
    dest = _resolve_under(inspect_root, out_rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return {
        "relative_path": rel.as_posix(),
        "inspect_path": str(dest),
        "encrypted": is_enc,
        "size_bytes": dest.stat().st_size,
    }


def save_image_override(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
    source_file: str | Path,
) -> dict[str, Any]:
    """Save an edited image into `overrides/`, encrypting automatically for RPGM `.rpgmvp`/`.png_`."""
    proj_root = Path(project_dir).resolve()
    game_root = Path(game_dir).resolve()
    rel = _clean_rel_path(relative_path)
    src = Path(source_file).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source image file not found: {src}")

    raw = src.read_bytes()
    was_encrypted = False
    if rel.suffix.lower() in _ENCRYPTED_EXTS and raw[:16] != _RPGM_ENC_HEADER:
        key = read_rpgm_encryption_key(game_root, engine_type)
        if key is None:
            raise ValueError("Missing or invalid encryptionKey in System.json for encrypted override target.")
        raw = encrypt_rpgm_image(raw, key)
        was_encrypted = True

    overrides_root = proj_root / "overrides"
    dest = _resolve_under(overrides_root, rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return {
        "relative_path": rel.as_posix(),
        "override_path": str(dest),
        "encrypted": was_encrypted,
        "size_bytes": dest.stat().st_size,
    }


def list_overrides(project_dir: Path | str) -> list[dict[str, Any]]:
    """List all custom asset override files in `workspace/<project>/overrides/`."""
    overrides_root = Path(project_dir).resolve() / "overrides"
    if not overrides_root.is_dir():
        return []
    result: list[dict[str, Any]] = []
    for p in sorted(overrides_root.rglob("*")):
        if not p.is_file():
            continue
        result.append(
            {
                "relative_path": p.relative_to(overrides_root).as_posix(),
                "size_bytes": p.stat().st_size,
                "override_path": str(p),
            }
        )
    return result


def remove_override(project_dir: Path | str, relative_path: str) -> bool:
    """Remove an asset override file and prune empty parent directories inside `overrides/`."""
    overrides_root = Path(project_dir).resolve() / "overrides"
    rel = _clean_rel_path(relative_path)
    target = _resolve_under(overrides_root, rel)
    if not target.is_file():
        return False
    target.unlink()
    parent = target.parent
    while parent != overrides_root and parent.is_relative_to(overrides_root):
        try:
            if any(parent.iterdir()):
                break
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return True


def stage_overrides(overrides_dir: Path | str, staging_dir: Path | str) -> dict[str, Any]:
    """Copy all files from *overrides_dir* into *staging_dir*, preserving relative paths."""
    ov_root = Path(overrides_dir).resolve()
    stage_root = Path(staging_dir).resolve()
    if not ov_root.is_dir():
        return {"overrides_applied": 0, "override_files": []}
    copied: list[str] = []
    for src in sorted(ov_root.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(ov_root)
        dst = stage_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel.as_posix())
    return {"overrides_applied": len(copied), "override_files": copied}


def _mime_for_suffix(suffix: str) -> str:
    low = suffix.lower()
    if low in (".jpg", ".jpeg"):
        return "image/jpeg"
    if low == ".webp":
        return "image/webp"
    return "image/png"


def draft_image_path(project_dir: Path | str, relative_path: str) -> Path:
    """Resolve the PNG draft path inside `ui_drafts/` for a game image."""
    proj_root = Path(project_dir).resolve()
    rel = _clean_rel_path(relative_path)
    out_rel = rel.with_suffix(".png")
    return _resolve_under(proj_root / "ui_drafts", out_rel)


def has_draft_image(project_dir: Path | str, relative_path: str) -> bool:
    return draft_image_path(project_dir, relative_path).is_file()


def save_draft_image(project_dir: Path | str, relative_path: str, png_bytes: bytes) -> Path:
    dest = draft_image_path(project_dir, relative_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(png_bytes)
    return dest


def discard_draft_image(project_dir: Path | str, relative_path: str) -> bool:
    drafts_root = Path(project_dir).resolve() / "ui_drafts"
    target = draft_image_path(project_dir, relative_path)
    if not target.is_file():
        return False
    target.unlink()
    parent = target.parent
    while parent != drafts_root and parent.is_relative_to(drafts_root):
        try:
            if any(parent.iterdir()):
                break
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return True


def accept_draft_image(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
) -> dict[str, Any]:
    """Promote a PNG draft from `ui_drafts/` into `overrides/` (encrypting if required) and delete the draft."""
    draft = draft_image_path(project_dir, relative_path)
    if not draft.is_file():
        raise FileNotFoundError(f"Draft image not found: {draft}")
    res = save_image_override(project_dir, game_dir, engine_type, relative_path, draft)
    discard_draft_image(project_dir, relative_path)
    return res


def load_decrypted_image_bytes(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
    *,
    source: str = "original",
) -> tuple[bytes, str]:
    """Read an image from original/override/draft, decrypting RPG Maker encrypted files in memory."""
    proj_root = Path(project_dir).resolve()
    game_root = Path(game_dir).resolve()
    rel = _clean_rel_path(relative_path)

    if source == "draft":
        src = draft_image_path(proj_root, rel.as_posix())
        if not src.is_file():
            raise FileNotFoundError(f"Draft image not found: {src}")
        return src.read_bytes(), "image/png"

    if source == "override":
        src = _resolve_under(proj_root / "overrides", rel)
    elif source == "original":
        src = _resolve_original_file(proj_root, game_root, rel)
    else:
        raise ValueError(f"Unknown image source: {source}")

    if not src.is_file():
        raise FileNotFoundError(f"UI image not found: {src}")

    raw = src.read_bytes()
    if src.suffix.lower() in _ENCRYPTED_EXTS and raw[:16] == _RPGM_ENC_HEADER:
        key = read_rpgm_encryption_key(game_root, engine_type)
        if key is None:
            raise ValueError("Missing or invalid encryptionKey in System.json.")
        raw = decrypt_rpgm_image(raw, key)
        if not raw.startswith(_PNG_MAGIC):
            raise ValueError("Decrypted image did not produce a valid PNG header.")
        return raw, "image/png"

    return raw, _mime_for_suffix(src.suffix)


def make_thumbnail_bytes(
    image_bytes: bytes,
    mime_type: str,
    max_side: int = 320,
) -> tuple[bytes, str]:
    """Resize image down to `max_side` preserving aspect ratio and alpha when Pillow is installed."""
    try:
        from PIL import Image
    except ImportError:
        return image_bytes, mime_type

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            if max(w, h) <= max_side:
                return image_bytes, mime_type
            work = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
            work.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            work.save(buf, format="PNG")
            return buf.getvalue(), "image/png"
    except Exception:
        return image_bytes, mime_type
