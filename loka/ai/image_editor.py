"""UI image enrichment, AI Vision text scanning, Vision+Pillow overlay, and native AI image editing."""

from __future__ import annotations

import io
import json
import re
import statistics
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path, PurePosixPath
from typing import Any

from loka.ai.providers import LlmClient
from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError
from loka.core.overrides import (
    has_draft_image,
    list_ui_images,
    load_decrypted_image_bytes,
    make_thumbnail_bytes,
    save_draft_image,
)

_CACHE_NAME = "ui_scan_cache.json"
_REGIONS_NAME = "ui_regions.json"
_LAYERS_NAME = "ui_layer_state.json"
_CACHE_LOCK = threading.RLock()
_REGIONS_LOCK = threading.Lock()
_LAYERS_LOCK = threading.RLock()
_HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")
_VALID_REVIEW_STATUSES = frozenset({"", "queued", "done", "skip"})
_VALID_BG_MODES = frozenset({"auto", "blend", "solid", "transparent", "none"})

_SCAN_SYSTEM_PROMPT = (
    "You inspect game UI and illustration images to detect clearly legible foreground text that a translator must localize. "
    "Respond with strict JSON only: "
    '{"has_text": true|false, "category": "ui_menu|title|button|cg_ui|sprite|background|other", "texts": ["..."]}. '
    "Set has_text=true ONLY for clear, readable foreground text such as buttons, menus, stats headers, titles, or labels "
    "written in the requested source language and large enough for a player to read. "
    "Set has_text=false for backgrounds, rooms, scenery, character art, silhouettes, shadows, blurry/tiny decorative wall posters, "
    "clothing/bag prints, effects, or incidental English decoration when the source language is not English. "
    "Never guess or invent words that are not unmistakably readable. "
    "Keep texts to at most 12 short strings."
)

_OVERLAY_SYSTEM_PROMPT = (
    "You are a game UI localization assistant. Detect every piece of readable text inside the image, translate it "
    "concisely so it fits the exact same area, and return normalized bounding boxes on a 0..1000 coordinate grid "
    "where [0,0] is top-left and [1000,1000] is bottom-right. "
    "Respond with strict JSON only matching this schema:\n"
    '{"regions": [{"source_text": "...", "translated_text": "...", '
    '"box": [ymin, xmin, ymax, xmax], "align": "left|center|right", '
    '"text_color": "#rrggbb", "bg_color": "#rrggbb", "outline_color": "#rrggbb"}]}. '
    "If no translatable text exists, return {\"regions\": []}."
)

_FONT_CANDIDATES_BOLD = (
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\meiryob.ttc",
    r"C:\Windows\Fonts\YuGothB.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

_FONT_CANDIDATES_REGULAR = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\meiryo.ttc",
    r"C:\Windows\Fonts\YuGothR.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def _cache_path(project_dir: Path | str) -> Path:
    return Path(project_dir).resolve() / _CACHE_NAME


def load_scan_cache(project_dir: Path | str) -> dict[str, dict[str, Any]]:
    path = _cache_path(project_dir)
    with _CACHE_LOCK:
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        items = raw.get("items") if isinstance(raw.get("items"), dict) else raw
        return {str(k): dict(v) for k, v in items.items() if isinstance(v, dict)}


def save_scan_cache(project_dir: Path | str, items: dict[str, dict[str, Any]]) -> None:
    path = _cache_path(project_dir)
    with _CACHE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        payload = {"version": 1, "items": items}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


def _regions_path(project_dir: Path | str) -> Path:
    return Path(project_dir).resolve() / _REGIONS_NAME


def _load_all_regions_unlocked(project_dir: Path | str) -> dict[str, list[dict[str, Any]]]:
    path = _regions_path(project_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    items = raw.get("items") if isinstance(raw.get("items"), dict) else raw
    out: dict[str, list[dict[str, Any]]] = {}
    for k, v in items.items():
        if isinstance(v, list):
            out[str(k)] = [r for r in v if isinstance(r, dict)]
    return out


def _save_all_regions_unlocked(project_dir: Path | str, items: dict[str, list[dict[str, Any]]]) -> None:
    path = _regions_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_overlay_regions(project_dir: Path | str, relative_path: str) -> list[dict[str, Any]]:
    """Load saved manual/AI overlay text regions for one image."""
    with _REGIONS_LOCK:
        return list(_load_all_regions_unlocked(project_dir).get(relative_path, []))


def save_overlay_regions(
    project_dir: Path | str,
    relative_path: str,
    regions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize and persist overlay regions for one image (removes key when empty)."""
    cleaned: list[dict[str, Any]] = []
    for i, raw in enumerate(regions):
        if isinstance(raw, dict):
            norm = _normalize_region(raw, i)
            if norm is not None:
                cleaned.append(norm)
    with _REGIONS_LOCK:
        all_items = _load_all_regions_unlocked(project_dir)
        if cleaned:
            all_items[relative_path] = cleaned
        else:
            all_items.pop(relative_path, None)
        _save_all_regions_unlocked(project_dir, all_items)
    return cleaned


def clear_overlay_regions(project_dir: Path | str, relative_path: str) -> None:
    with _REGIONS_LOCK:
        all_items = _load_all_regions_unlocked(project_dir)
        if relative_path in all_items:
            all_items.pop(relative_path, None)
            _save_all_regions_unlocked(project_dir, all_items)


def _layers_path(project_dir: Path | str) -> Path:
    return Path(project_dir).resolve() / _LAYERS_NAME


def _load_all_layers_unlocked(project_dir: Path | str) -> dict[str, dict[str, Any]]:
    path = _layers_path(project_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    items = raw.get("items") if isinstance(raw.get("items"), dict) else raw
    return {str(k): dict(v) for k, v in items.items() if isinstance(v, dict)}


def _save_all_layers_unlocked(project_dir: Path | str, items: dict[str, dict[str, Any]]) -> None:
    path = _layers_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _normalize_erase_stroke(raw: dict[str, Any]) -> dict[str, Any] | None:
    mode = str(raw.get("mode") or "erase").strip().lower()
    if mode not in ("erase", "restore"):
        mode = "erase"
    try:
        size = max(2, min(200, int(round(float(raw.get("size") or 24)))))
    except (TypeError, ValueError):
        size = 24
    raw_pts = raw.get("points")
    if not isinstance(raw_pts, list) or not raw_pts:
        return None
    points: list[list[int]] = []
    for pt in raw_pts[:2000]:
        if isinstance(pt, (list, tuple)) and len(pt) == 2:
            try:
                px = max(0, min(1000, int(round(float(pt[0])))))
                py = max(0, min(1000, int(round(float(pt[1])))))
                points.append([px, py])
            except (TypeError, ValueError):
                continue
    if not points:
        return None
    return {"mode": mode, "size": size, "points": points}


def _normalize_layer_state(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "hide_base": False,
            "erase_strokes": [],
            "canvas_scale": 1.0,
            "pad_x": 0,
            "pad_y": 0,
        }
    hide_base = bool(raw.get("hide_base", False))
    raw_strokes = raw.get("erase_strokes")
    strokes: list[dict[str, Any]] = []
    if isinstance(raw_strokes, list):
        for item in raw_strokes[:300]:
            if isinstance(item, dict):
                norm = _normalize_erase_stroke(item)
                if norm is not None:
                    strokes.append(norm)
    try:
        canvas_scale = max(1.0, min(4.0, round(float(raw.get("canvas_scale") or 1.0), 2)))
    except (TypeError, ValueError):
        canvas_scale = 1.0
    try:
        pad_x = max(0, min(150, int(round(float(raw.get("pad_x") or 0)))))
    except (TypeError, ValueError):
        pad_x = 0
    try:
        pad_y = max(0, min(150, int(round(float(raw.get("pad_y") or 0)))))
    except (TypeError, ValueError):
        pad_y = 0
    return {
        "hide_base": hide_base,
        "erase_strokes": strokes,
        "canvas_scale": canvas_scale,
        "pad_x": pad_x,
        "pad_y": pad_y,
    }


def load_layer_state(project_dir: Path | str, relative_path: str) -> dict[str, Any]:
    """Load saved base-layer visibility, canvas expansion, and brush erase strokes for one image."""
    with _LAYERS_LOCK:
        return _normalize_layer_state(_load_all_layers_unlocked(project_dir).get(relative_path))


def save_layer_state(
    project_dir: Path | str,
    relative_path: str,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Normalize and persist base-layer state (removes entry when back to defaults)."""
    clean = _normalize_layer_state(state)
    with _LAYERS_LOCK:
        all_items = _load_all_layers_unlocked(project_dir)
        is_default = (
            not clean["hide_base"]
            and not clean["erase_strokes"]
            and clean["canvas_scale"] == 1.0
            and clean["pad_x"] == 0
            and clean["pad_y"] == 0
        )
        if is_default:
            all_items.pop(relative_path, None)
        else:
            all_items[relative_path] = clean
        _save_all_layers_unlocked(project_dir, all_items)
    return clean


def clear_layer_state(project_dir: Path | str, relative_path: str) -> None:
    with _LAYERS_LOCK:
        all_items = _load_all_layers_unlocked(project_dir)
        if relative_path in all_items:
            all_items.pop(relative_path, None)
            _save_all_layers_unlocked(project_dir, all_items)


def set_ui_images_review(
    project_dir: Path | str,
    relative_paths: list[str],
    review_status: str,
) -> dict[str, Any]:
    """Mark one or more images as 'queued', 'done', 'skip', or '' while keeping scan data."""
    status = str(review_status or "").strip().lower()
    if status == "has_text":
        status = "queued"
    if status not in _VALID_REVIEW_STATUSES:
        raise ValueError(
            f"Invalid review_status '{review_status}'. Expected '', 'has_text', 'queued', 'done', or 'skip'."
        )
    cache = load_scan_cache(project_dir)
    updated = 0
    for raw_rel in relative_paths:
        rel = str(raw_rel or "").strip()
        if not rel:
            continue
        entry = dict(cache.get(rel, {}))
        if status:
            entry["review_status"] = status
        else:
            entry.pop("review_status", None)
        if entry:
            cache[rel] = entry
        else:
            cache.pop(rel, None)
        updated += 1
    save_scan_cache(project_dir, cache)
    return {"updated": updated, "review_status": status}


def clear_queued_on_draft(project_dir: Path | str, relative_path: str) -> None:
    """Clear 'queued' after a draft is created so edited images leave the Has text queue."""
    with _CACHE_LOCK:
        cache = load_scan_cache(project_dir)
        entry = cache.get(relative_path)
        if entry and str(entry.get("review_status") or "").strip().lower() == "queued":
            updated = dict(entry)
            updated.pop("review_status", None)
            if updated:
                cache[relative_path] = updated
            else:
                cache.pop(relative_path, None)
            save_scan_cache(project_dir, cache)


def list_ui_images_enriched(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    *,
    subdir: str = "",
    search: str = "",
    filter_mode: str = "all",
    limit: int = 60,
    offset: int = 0,
) -> dict[str, Any]:
    """List game UI images enriched with folder metadata, draft state, and cached scan status."""
    proj_root = Path(project_dir).resolve()
    all_raw = list_ui_images(
        proj_root,
        game_dir,
        engine_type,
        subdir="",
        search="",
        limit=10000,
        offset=0,
    )
    cache = load_scan_cache(proj_root)
    with _REGIONS_LOCK:
        all_regions = _load_all_regions_unlocked(proj_root)
    with _LAYERS_LOCK:
        all_layers = _load_all_layers_unlocked(proj_root)
    folders_set: set[str] = set()
    q = search.strip().lower()
    sub_norm = subdir.strip().replace("\\", "/").strip("/")
    fmode = (filter_mode or "all").strip().lower()

    enriched_after_folder_search: list[dict[str, Any]] = []
    for item in all_raw["items"]:
        rel = str(item["relative_path"])
        pp = PurePosixPath(rel)
        folder = pp.parent.as_posix()
        folders_set.add(folder)
        if sub_norm and folder != sub_norm and not folder.startswith(sub_norm + "/"):
            continue
        if q and q not in rel.lower():
            continue

        cached = cache.get(rel)
        raw_review = str(cached.get("review_status") or "").strip().lower() if cached else ""
        review_status = raw_review if raw_review in ("queued", "done", "skip") else ""
        if (
            cached
            and "has_text" in cached
            and int(cached.get("size_bytes", -1)) == int(item["size_bytes"])
        ):
            scan_status = "has_text" if cached.get("has_text") else "no_text"
            scan_category = str(cached.get("category") or "")
            raw_texts = cached.get("texts")
            detected_text = [str(t) for t in raw_texts[:12]] if isinstance(raw_texts, list) else []
        else:
            scan_status = "unscanned"
            scan_category = ""
            detected_text = []

        has_draft = has_draft_image(proj_root, rel)
        enriched_after_folder_search.append(
            {
                **item,
                "folder": folder,
                "filename": pp.name,
                "has_draft": has_draft,
                "has_regions": bool(all_regions.get(rel)) or bool(all_layers.get(rel)),
                "review_status": review_status,
                "scan_status": scan_status,
                "scan_category": scan_category,
                "detected_text": detected_text,
            }
        )

    def _is_has_text(x: dict[str, Any]) -> bool:
        return (
            (x["scan_status"] == "has_text" or x["review_status"] == "queued")
            and x["review_status"] not in ("skip", "done")
            and not x["has_draft"]
            and not x["has_override"]
        )

    def _is_draft(x: dict[str, Any]) -> bool:
        return x["has_draft"] and x["review_status"] not in ("done", "skip")

    def _is_unscanned(x: dict[str, Any]) -> bool:
        return (
            x["scan_status"] in ("unscanned", "no_text")
            and x["review_status"] not in ("queued", "done", "skip")
            and not x["has_draft"]
            and not x["has_override"]
        )

    has_text_count = sum(1 for x in enriched_after_folder_search if _is_has_text(x))
    counts = {
        "all": len(enriched_after_folder_search),
        "has_text": has_text_count,
        "no_text": sum(1 for x in enriched_after_folder_search if x["scan_status"] == "no_text"),
        # Legacy alias kept in sync with merged Has text queue.
        "queued": has_text_count,
        "draft": sum(1 for x in enriched_after_folder_search if _is_draft(x)),
        "done": sum(1 for x in enriched_after_folder_search if x["review_status"] == "done"),
        "skipped": sum(1 for x in enriched_after_folder_search if x["review_status"] == "skip"),
        "overridden": sum(1 for x in enriched_after_folder_search if x["has_override"]),
        "unscanned": sum(1 for x in enriched_after_folder_search if _is_unscanned(x)),
    }

    if fmode in ("has_text", "queued"):
        filtered = [x for x in enriched_after_folder_search if _is_has_text(x)]
    elif fmode == "no_text":
        filtered = [x for x in enriched_after_folder_search if x["scan_status"] == "no_text"]
    elif fmode == "draft":
        filtered = [x for x in enriched_after_folder_search if _is_draft(x)]
    elif fmode == "done":
        filtered = [x for x in enriched_after_folder_search if x["review_status"] == "done"]
    elif fmode == "skipped":
        filtered = [x for x in enriched_after_folder_search if x["review_status"] == "skip"]
    elif fmode in ("overridden", "applied"):
        filtered = [x for x in enriched_after_folder_search if x["has_override"]]
    elif fmode == "unscanned":
        filtered = [x for x in enriched_after_folder_search if _is_unscanned(x)]
    else:
        filtered = enriched_after_folder_search

    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(500, int(limit)))
    return {
        "total": len(filtered),
        "offset": safe_offset,
        "limit": safe_limit,
        "overrides_dir": all_raw["overrides_dir"],
        "inspect_dir": str(proj_root / "ui_inspect"),
        "folders": sorted(folders_set),
        "counts": counts,
        "items": filtered[safe_offset : safe_offset + safe_limit],
    }


def _wait_if_paused(pause_event: threading.Event | None, cancel_event: threading.Event | None) -> bool:
    while pause_event is not None and pause_event.is_set():
        if cancel_event is not None and cancel_event.is_set():
            return True
        threading.Event().wait(0.1)
    return bool(cancel_event is not None and cancel_event.is_set())


def scan_ui_images_with_vision(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    source_lang: str,
    client: LlmClient,
    *,
    subdir: str = "",
    relative_paths: list[str] | None = None,
    rescan: bool = False,
    workers: int = 2,
    request_delay: float = 0.0,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Scan game UI images with a Vision LLM to flag which images contain translatable text."""
    proj_root = Path(project_dir).resolve()
    raw = list_ui_images(proj_root, game_dir, engine_type, subdir=subdir, limit=10000, offset=0)
    cache = load_scan_cache(proj_root)
    allowed = {str(p).strip() for p in relative_paths if str(p).strip()} if relative_paths else None

    to_scan: list[dict[str, Any]] = []
    skipped_cached = 0
    for item in raw["items"]:
        rel = str(item["relative_path"])
        if allowed is not None and rel not in allowed:
            continue
        cached = cache.get(rel)
        if (
            not rescan
            and cached
            and "has_text" in cached
            and int(cached.get("size_bytes", -1)) == int(item["size_bytes"])
        ):
            skipped_cached += 1
        else:
            to_scan.append(item)

    stats = {
        "scanned": 0,
        "skipped_cached": skipped_cached,
        "has_text": 0,
        "no_text": 0,
        "failed": 0,
        "cancelled": False,
    }
    total = len(to_scan)
    if total == 0:
        if progress_cb:
            progress_cb(0, 0, f"All {skipped_cached} images already scanned (cached).")
        return stats

    max_workers = max(1, min(8, int(workers or 1)))
    delay_sec = max(0.0, min(60.0, float(request_delay or 0.0)))
    pacing_lock = threading.Lock()
    next_slot = [0.0]
    user_prompt = (
        f"Source game language: {source_lang}. "
        "Does this image contain readable text that should be translated? Return JSON only."
    )

    def _scan_one(item: dict[str, Any]) -> tuple[str, int, dict[str, Any]]:
        if _wait_if_paused(pause_event, cancel_event):
            raise RequestCancelledError("Scan cancelled")
        if delay_sec > 0:
            with pacing_lock:
                slot = max(time.monotonic(), next_slot[0])
                next_slot[0] = slot + delay_sec
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RequestCancelledError("Scan cancelled")
                if pause_event is not None and pause_event.is_set():
                    time.sleep(0.1)
                    continue
                remaining = slot - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.05, remaining))
        rel = str(item["relative_path"])
        img_bytes, mime = load_decrypted_image_bytes(
            proj_root, game_dir, engine_type, rel, source="original"
        )
        small_bytes, small_mime = make_thumbnail_bytes(img_bytes, mime, max_side=640)
        res = client.complete_json_with_image(
            _SCAN_SYSTEM_PROMPT,
            user_prompt,
            small_bytes,
            small_mime,
            cancel_event=cancel_event,
        )
        raw_texts = res.get("texts")
        texts = [str(t).strip() for t in raw_texts[:12] if str(t).strip()] if isinstance(raw_texts, list) else []
        return rel, int(item["size_bytes"]), {
            "has_text": bool(res.get("has_text")),
            "category": str(res.get("category") or "other")[:40],
            "texts": texts,
            "size_bytes": int(item["size_bytes"]),
        }

    done = 0
    idx = 0
    pending: dict[Future[tuple[str, int, dict[str, Any]]], dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while idx < total or pending:
            if _wait_if_paused(pause_event, cancel_event):
                stats["cancelled"] = True
                for fut in pending:
                    fut.cancel()
                break

            while idx < total and len(pending) < max_workers:
                item = to_scan[idx]
                idx += 1
                pending[pool.submit(_scan_one, item)] = item

            if not pending:
                break

            finished, _ = wait(list(pending.keys()), timeout=0.15, return_when=FIRST_COMPLETED)
            for fut in finished:
                item = pending.pop(fut)
                rel = str(item["relative_path"])
                done += 1
                try:
                    out_rel, _sz, entry = fut.result()
                    existing_review = str(cache.get(out_rel, {}).get("review_status") or "").strip().lower()
                    if existing_review in ("queued", "done", "skip"):
                        entry["review_status"] = existing_review
                    cache[out_rel] = entry
                    stats["scanned"] += 1
                    if entry["has_text"]:
                        stats["has_text"] += 1
                        tag = f"text ({len(entry['texts'])})"
                    else:
                        stats["no_text"] += 1
                        tag = "no text"
                    save_scan_cache(proj_root, cache)
                    if progress_cb:
                        progress_cb(done, total, f"Scanned {done}/{total}: {PurePosixPath(rel).name} -> {tag}")
                except RequestCancelledError:
                    stats["cancelled"] = True
                    break
                except Exception as exc:  # noqa: BLE001
                    stats["failed"] += 1
                    if progress_cb:
                        progress_cb(done, total, f"Scan failed ({PurePosixPath(rel).name}): {exc}")

            if stats["cancelled"]:
                for fut in pending:
                    fut.cancel()
                break

    return stats


def _parse_hex_rgb(value: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(value or "").strip()
    if not _HEX_COLOR_RE.match(s):
        return fallback
    s = s.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _load_font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REGULAR
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text_to_width(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    if not text:
        return []
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        words = para.split(" ")
        if not words:
            lines.append("")
            continue
        cur = words[0]
        for word in words[1:]:
            candidate = f"{cur} {word}" if cur else word
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if (bbox[2] - bbox[0]) <= max_width:
                cur = candidate
            else:
                if cur:
                    lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
    return lines


def _fit_font_and_lines(
    draw: Any,
    text: str,
    box_w: int,
    box_h: int,
    fixed_font_size: int = 0,
) -> tuple[Any, list[str], int, int]:
    avail_w = max(8, box_w - 6)
    avail_h = max(8, box_h - 4)
    if fixed_font_size >= 8:
        size = min(120, int(fixed_font_size))
        font = _load_font(size, bold=True)
        lines = _wrap_text_to_width(draw, text, font, avail_w)
        asc_desc = draw.textbbox((0, 0), "Ag", font=font)
        step = max(size, (asc_desc[3] - asc_desc[1]) + max(2, size // 8))
        return font, lines, size, step
    start_size = min(max(12, int(box_h * 0.82)), 72)
    chosen_font = _load_font(10, bold=True)
    chosen_lines = [text]
    line_h = 12
    chosen_size = 10
    for size in range(start_size, 9, -1):
        font = _load_font(size, bold=True)
        lines = _wrap_text_to_width(draw, text, font, avail_w)
        if not lines:
            return font, [], size, 0
        max_line_w = max((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) for ln in lines)
        asc_desc = draw.textbbox((0, 0), "Ag", font=font)
        step = max(size, (asc_desc[3] - asc_desc[1]) + max(2, size // 8))
        total_h = step * len(lines)
        if max_line_w <= avail_w and total_h <= avail_h:
            return font, lines, size, step
        chosen_font, chosen_lines, chosen_size, line_h = font, lines, size, step
    return chosen_font, chosen_lines, chosen_size, line_h


def _sample_border_bg(img: Any, x0: int, y0: int, x1: int, y1: int) -> tuple[bool, tuple[int, int, int]]:
    """Sample a 2px ring outside the box; returns `(is_transparent, median_rgb)`."""
    w, h = img.size
    pixels = img.load()
    alphas: list[int] = []
    rgbs: list[tuple[int, int, int]] = []
    ring = 2
    for y in range(max(0, y0 - ring), min(h, y1 + ring)):
        for x in range(max(0, x0 - ring), min(w, x1 + ring)):
            if x0 <= x < x1 and y0 <= y < y1:
                continue
            r, g, b, a = pixels[x, y]
            alphas.append(a)
            if a >= 128:
                rgbs.append((r, g, b))
    if not alphas:
        return False, (24, 24, 24)
    if statistics.median(alphas) < 64:
        return True, (0, 0, 0)
    if not rgbs:
        return False, (24, 24, 24)
    mr = int(statistics.median(c[0] for c in rgbs))
    mg = int(statistics.median(c[1] for c in rgbs))
    mb = int(statistics.median(c[2] for c in rgbs))
    return False, (mr, mg, mb)


def _normalize_region(raw: dict[str, Any], idx: int) -> dict[str, Any] | None:
    box = raw.get("box")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = [max(0, min(1000, int(round(float(v))))) for v in box]
    except (TypeError, ValueError):
        return None
    if ymax <= ymin:
        ymin, ymax = ymax, ymin
    if xmax <= xmin:
        xmin, xmax = xmax, xmin
    if (ymax - ymin) < 5 or (xmax - xmin) < 5:
        return None
    align = str(raw.get("align") or "center").strip().lower()
    if align not in ("left", "center", "right"):
        align = "center"
    bg_mode = str(raw.get("bg_mode") or "auto").strip().lower()
    if bg_mode not in _VALID_BG_MODES:
        bg_mode = "auto"
    kind = str(raw.get("kind") or "text").strip().lower()
    if kind not in ("text", "erase"):
        kind = "text"
    try:
        font_size = max(0, min(120, int(raw.get("font_size") or 0)))
    except (TypeError, ValueError):
        font_size = 0
    try:
        raw_outline = raw.get("outline_width")
        outline_width = -1 if raw_outline is None or raw_outline == "" else max(-1, min(6, int(raw_outline)))
    except (TypeError, ValueError):
        outline_width = -1
    return {
        "id": str(raw.get("id") or f"r-{idx + 1}-{uuid.uuid4().hex[:6]}"),
        "kind": kind,
        "source_text": str(raw.get("source_text") or "").strip(),
        "translated_text": str(raw.get("translated_text") or "").strip(),
        "box": [ymin, xmin, ymax, xmax],
        "align": align,
        "text_color": str(raw.get("text_color") or "").strip(),
        "bg_color": str(raw.get("bg_color") or "").strip(),
        "outline_color": str(raw.get("outline_color") or "").strip(),
        "bg_mode": bg_mode,
        "font_size": font_size,
        "outline_width": outline_width,
    }


def _median_rgba(samples: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    return (
        int(statistics.median(s[0] for s in samples)),
        int(statistics.median(s[1] for s in samples)),
        int(statistics.median(s[2] for s in samples)),
        int(statistics.median(s[3] for s in samples)),
    )


def _blend_row_fill(canvas: Any, x0: int, y0: int, x1: int, y1: int) -> tuple[bool, tuple[int, int, int]]:
    """Interpolate each row from left/right outer edges so horizontal ruled lines stay continuous."""
    from PIL import Image

    w, h = canvas.size
    box_w = x1 - x0
    box_h = y1 - y0
    pixels = canvas.load()
    left_xs = list(range(max(0, x0 - 3), x0))
    right_xs = list(range(x1, min(w, x1 + 3)))
    if not left_xs and not right_xs:
        is_tr, rgb = _sample_border_bg(canvas, x0, y0, x1, y1)
        if is_tr:
            canvas.paste((0, 0, 0, 0), (x0, y0, x1, y1))
            return True, (0, 0, 0)
        canvas.paste((*rgb, 255), (x0, y0, x1, y1))
        return False, rgb

    buf = bytearray(box_w * box_h * 4)
    denom = max(1, box_w - 1)
    rgb_samples: list[tuple[int, int, int]] = []
    alphas: list[int] = []
    pos = 0
    for y in range(y0, y1):
        ls = [pixels[x, y] for x in left_xs] if left_xs else []
        rs = [pixels[x, y] for x in right_xs] if right_xs else []
        lc = _median_rgba(ls) if ls else _median_rgba(rs)
        rc = _median_rgba(rs) if rs else lc
        alphas.append(lc[3])
        alphas.append(rc[3])
        if lc[3] >= 64:
            rgb_samples.append(lc[:3])
        if rc[3] >= 64:
            rgb_samples.append(rc[:3])
        for i in range(box_w):
            t = i / denom
            buf[pos] = int(round(lc[0] + (rc[0] - lc[0]) * t))
            buf[pos + 1] = int(round(lc[1] + (rc[1] - lc[1]) * t))
            buf[pos + 2] = int(round(lc[2] + (rc[2] - lc[2]) * t))
            buf[pos + 3] = int(round(lc[3] + (rc[3] - lc[3]) * t))
            pos += 4

    patch = Image.frombytes("RGBA", (box_w, box_h), bytes(buf))
    canvas.paste(patch, (x0, y0))
    if alphas and statistics.median(alphas) < 64:
        return True, (0, 0, 0)
    if not rgb_samples:
        return False, (24, 24, 24)
    return False, (
        int(statistics.median(c[0] for c in rgb_samples)),
        int(statistics.median(c[1] for c in rgb_samples)),
        int(statistics.median(c[2] for c in rgb_samples)),
    )


def _apply_base_layer_edits(
    canvas: Any,
    *,
    hide_base: bool = False,
    erase_strokes: list[dict[str, Any]] | None = None,
    canvas_scale: float = 1.0,
    pad_x: int = 0,
    pad_y: int = 0,
) -> Any:
    """Expand/scale the canvas, hide base if requested, and apply erase/restore brush strokes."""
    from PIL import Image, ImageChops, ImageDraw

    base_w, base_h = canvas.size
    px = max(0, int(round(base_w * max(0, min(150, int(pad_x or 0))) / 100.0)))
    py = max(0, int(round(base_h * max(0, min(150, int(pad_y or 0))) / 100.0)))
    scale = max(1.0, min(4.0, float(canvas_scale or 1.0)))
    exp_w = base_w + 2 * px
    exp_h = base_h + 2 * py
    out_w = max(1, int(round(exp_w * scale)))
    out_h = max(1, int(round(exp_h * scale)))
    max_side = max(out_w, out_h)
    if max_side > 4096:
        clamp = 4096.0 / float(max_side)
        out_w = max(1, int(round(out_w * clamp)))
        out_h = max(1, int(round(out_h * clamp)))

    if hide_base:
        return Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))

    if px > 0 or py > 0:
        expanded = Image.new("RGBA", (exp_w, exp_h), (0, 0, 0, 0))
        expanded.paste(canvas, (px, py))
        canvas = expanded
    if (out_w, out_h) != canvas.size:
        canvas = canvas.resize((out_w, out_h), Image.Resampling.LANCZOS)

    if not erase_strokes:
        return canvas

    w, h = canvas.size
    mask = Image.new("L", (w, h), 255)
    mdraw = ImageDraw.Draw(mask)
    for raw_stroke in erase_strokes:
        stroke = _normalize_erase_stroke(raw_stroke)
        if stroke is None:
            continue
        val = 0 if stroke["mode"] == "erase" else 255
        diam = max(2, stroke["size"])
        rad = diam / 2.0
        pts = [(pt[0] * w / 1000.0, pt[1] * h / 1000.0) for pt in stroke["points"]]
        if len(pts) > 1:
            mdraw.line(pts, fill=val, width=diam, joint="curve")
        for sx, sy in pts:
            mdraw.ellipse((sx - rad, sy - rad, sx + rad, sy + rad), fill=val)

    r, g, b, a = canvas.split()
    new_a = ImageChops.multiply(a, mask)
    return Image.merge("RGBA", (r, g, b, new_a))


def render_text_overlay(
    image_bytes: bytes,
    regions: list[dict[str, Any]],
    *,
    hide_base: bool = False,
    show_text: bool = True,
    erase_strokes: list[dict[str, Any]] | None = None,
    canvas_scale: float = 1.0,
    pad_x: int = 0,
    pad_y: int = 0,
) -> bytes:
    """Apply base-layer masking, canvas expansion, erase boxes, and draw auto-fitted text."""
    from PIL import Image, ImageDraw

    with Image.open(io.BytesIO(image_bytes)) as src_img:
        canvas = src_img.convert("RGBA")
    canvas = _apply_base_layer_edits(
        canvas,
        hide_base=hide_base,
        erase_strokes=erase_strokes,
        canvas_scale=canvas_scale,
        pad_x=pad_x,
        pad_y=pad_y,
    )
    w, h = canvas.size
    draw = ImageDraw.Draw(canvas)

    if not show_text:
        buf = io.BytesIO()
        canvas.save(buf, format="PNG")
        return buf.getvalue()

    for idx, raw_reg in enumerate(regions):
        reg = _normalize_region(raw_reg, idx)
        if reg is None:
            continue
        is_erase_box = reg["kind"] == "erase"
        text = reg["translated_text"]
        if not is_erase_box and not text:
            continue
        ymin, xmin, ymax, xmax = reg["box"]
        x0 = max(0, min(w - 1, int(round(xmin * w / 1000))))
        y0 = max(0, min(h - 1, int(round(ymin * h / 1000))))
        x1 = max(x0 + 1, min(w, int(round(xmax * w / 1000))))
        y1 = max(y0 + 1, min(h, int(round(ymax * h / 1000))))
        box_w = x1 - x0
        box_h = y1 - y0
        if box_w < 6 or box_h < 6:
            continue

        bg_mode = reg["bg_mode"]
        is_transparent_sampled, sampled_bg = _sample_border_bg(canvas, x0, y0, x1, y1)
        if is_erase_box and bg_mode == "auto":
            bg_mode = "transparent" if is_transparent_sampled else "blend"
        is_transparent_bg = False
        if bg_mode == "none":
            bg_rgb = None
        elif bg_mode == "blend":
            is_transparent_bg, sampled_blend = _blend_row_fill(canvas, x0, y0, x1, y1)
            bg_rgb = None if is_transparent_bg else sampled_blend
        elif bg_mode == "transparent" or (bg_mode == "auto" and is_transparent_sampled):
            draw.rectangle((x0, y0, x1, y1), fill=(0, 0, 0, 0))
            bg_rgb = None
            is_transparent_bg = True
        else:
            if bg_mode == "solid" and _HEX_COLOR_RE.match(reg["bg_color"]):
                bg_rgb = _parse_hex_rgb(reg["bg_color"], sampled_bg)
            else:
                bg_rgb = sampled_bg
                if reg["bg_color"] and _HEX_COLOR_RE.match(reg["bg_color"]) and (
                    abs(sampled_bg[0] - 24) < 2 and abs(sampled_bg[1] - 24) < 2 and abs(sampled_bg[2] - 24) < 2
                ):
                    bg_rgb = _parse_hex_rgb(reg["bg_color"], sampled_bg)
            radius = max(0, min(4, min(box_w, box_h) // 8))
            if radius > 0:
                draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=(*bg_rgb, 255))
            else:
                draw.rectangle((x0, y0, x1, y1), fill=(*bg_rgb, 255))

        if is_erase_box or not text:
            continue

        default_fg = (255, 255, 255) if (bg_rgb is None or _luminance(bg_rgb) < 145) else (24, 24, 24)
        fg_rgb = _parse_hex_rgb(reg["text_color"], default_fg)
        default_stroke = (16, 16, 16) if _luminance(fg_rgb) >= 140 else (248, 248, 248)
        stroke_rgb = _parse_hex_rgb(reg["outline_color"], default_stroke)

        font, lines, font_size, step = _fit_font_and_lines(draw, text, box_w, box_h, reg["font_size"])
        if not lines:
            continue
        if reg["outline_width"] >= 0:
            stroke_w = reg["outline_width"]
        elif is_transparent_bg or bg_mode == "none" or abs(_luminance(fg_rgb) - _luminance(bg_rgb or (0, 0, 0))) < 110:
            stroke_w = 2 if font_size >= 26 else 1
        else:
            stroke_w = 0

        total_h = step * len(lines)
        cur_y = y0 + max(0, (box_h - total_h) // 2)
        for ln in lines:
            lb = draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_w)
            lw = lb[2] - lb[0]
            if reg["align"] == "left":
                tx = x0 + 3
            elif reg["align"] == "right":
                tx = x1 - lw - 3
            else:
                tx = x0 + (box_w - lw) // 2
            draw.text(
                (tx - lb[0], cur_y - lb[1] + max(0, (step - (lb[3] - lb[1])) // 2)),
                ln,
                font=font,
                fill=(*fg_rgb, 255),
                stroke_width=stroke_w,
                stroke_fill=(*stroke_rgb, 255) if stroke_w > 0 else None,
            )
            cur_y += step

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def _load_glossary_hint(project_dir: Path | str, limit: int = 35) -> str:
    db_path = Path(project_dir).resolve() / "project.db"
    if not db_path.is_file():
        return ""
    try:
        with ProjectDB(db_path) as db:
            project = db.get_project()
            entries = db.list_glossary(project["id"])[:limit]
    except Exception:
        return ""
    if not entries:
        return ""
    lines = [f"- {e.source_term} => {e.target_term}" for e in entries if e.source_term and e.target_term]
    return ("\nGlossary terms to keep consistent:\n" + "\n".join(lines)) if lines else ""


def edit_image_vision_overlay(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
    source_lang: str,
    target_lang: str,
    client: LlmClient,
    *,
    instruction: str = "",
    use_override: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Use a Vision LLM to locate and translate text boxes, then render a draft PNG via Pillow."""
    from PIL import Image

    proj_root = Path(project_dir).resolve()
    src_mode = "override" if use_override else "original"
    orig_bytes, mime = load_decrypted_image_bytes(
        proj_root, game_dir, engine_type, relative_path, source=src_mode
    )
    with Image.open(io.BytesIO(orig_bytes)) as img:
        w, h = img.size

    glossary_hint = _load_glossary_hint(proj_root)
    extra = f"\nAdditional user instructions: {instruction.strip()}" if instruction.strip() else ""
    user_prompt = (
        f"Translate all visible game UI text from {source_lang} to {target_lang}. "
        "Keep translated labels concise so they fit cleanly inside the original button/header area."
        f"{glossary_hint}{extra}\nReturn JSON only."
    )
    resp = client.complete_json_with_image(
        _OVERLAY_SYSTEM_PROMPT,
        user_prompt,
        orig_bytes,
        mime,
        cancel_event=cancel_event,
    )
    raw_regions = resp.get("regions")
    regions: list[dict[str, Any]] = []
    if isinstance(raw_regions, list):
        for i, item in enumerate(raw_regions):
            if isinstance(item, dict):
                norm = _normalize_region(item, i)
                if norm is not None:
                    regions.append(norm)

    draft_png = render_text_overlay(orig_bytes, regions)
    draft_path = save_draft_image(proj_root, relative_path, draft_png)
    saved_regions = save_overlay_regions(proj_root, relative_path, regions)
    clear_queued_on_draft(proj_root, relative_path)
    return {
        "relative_path": relative_path,
        "mode": "overlay",
        "draft_path": str(draft_path),
        "width": w,
        "height": h,
        "regions": saved_regions,
        "model_used": client.config.resolved()[3],
    }


def edit_image_native_ai(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_path: str,
    source_lang: str,
    target_lang: str,
    client: LlmClient,
    *,
    instruction: str = "",
    use_override: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Translate text directly inside the image via a native AI image-editing model and resize to exact original dimensions."""
    from PIL import Image

    proj_root = Path(project_dir).resolve()
    src_mode = "override" if use_override else "original"
    orig_bytes, mime = load_decrypted_image_bytes(
        proj_root, game_dir, engine_type, relative_path, source=src_mode
    )
    with Image.open(io.BytesIO(orig_bytes)) as img:
        orig_w, orig_h = img.size
        has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)

    glossary_hint = _load_glossary_hint(proj_root, limit=25)
    extra = f"\nAdditional instructions: {instruction.strip()}" if instruction.strip() else ""
    prompt = (
        f"Translate all visible {source_lang} text in this game UI image into natural, concise {target_lang}. "
        "Keep the exact same layout, button shapes, art, colors, lighting, icons, background, and transparency. "
        "Do not crop, zoom, or add extra objects or text."
        f"{glossary_hint}{extra}"
    )

    edited_raw = client.edit_image_native(prompt, orig_bytes, mime, cancel_event=cancel_event)
    with Image.open(io.BytesIO(edited_raw)) as edited_img:
        work = edited_img.convert("RGBA" if has_alpha else "RGB")
        if work.size != (orig_w, orig_h):
            work = work.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        work.save(buf, format="PNG")
        out_png = buf.getvalue()

    draft_path = save_draft_image(proj_root, relative_path, out_png)
    clear_queued_on_draft(proj_root, relative_path)
    return {
        "relative_path": relative_path,
        "mode": "native",
        "draft_path": str(draft_path),
        "width": orig_w,
        "height": orig_h,
        "regions": [],
        "model_used": client.config.resolved()[3],
    }


def batch_ai_edit_ui_images(
    project_dir: Path | str,
    game_dir: Path | str,
    engine_type: str,
    relative_paths: list[str],
    source_lang: str,
    target_lang: str,
    client: LlmClient,
    *,
    mode: str = "native",
    instruction: str = "",
    workers: int = 1,
    request_delay: float = 0.0,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Edit only the explicitly selected images into drafts using native AI or Vision overlay."""
    targets = list(dict.fromkeys(str(p).strip() for p in relative_paths if str(p).strip()))
    stats: dict[str, Any] = {
        "edited": 0,
        "failed": 0,
        "cancelled": False,
        "errors": [],
    }
    total = len(targets)
    if total == 0:
        if progress_cb:
            progress_cb(0, 0, "No images selected for AI edit.")
        return stats

    max_workers = max(1, min(8, int(workers or 1)))
    delay_sec = max(0.0, min(60.0, float(request_delay or 0.0)))
    pacing_lock = threading.Lock()
    next_slot = [0.0]

    def _edit_one(rel: str) -> dict[str, Any]:
        if _wait_if_paused(pause_event, cancel_event):
            raise RequestCancelledError("AI edit cancelled")
        if delay_sec > 0:
            with pacing_lock:
                slot = max(time.monotonic(), next_slot[0])
                next_slot[0] = slot + delay_sec
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise RequestCancelledError("AI edit cancelled")
                if pause_event is not None and pause_event.is_set():
                    time.sleep(0.1)
                    continue
                remaining = slot - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.05, remaining))
        if mode == "overlay":
            return edit_image_vision_overlay(
                project_dir,
                game_dir,
                engine_type,
                rel,
                source_lang,
                target_lang,
                client,
                instruction=instruction,
                use_override=False,
                cancel_event=cancel_event,
            )
        return edit_image_native_ai(
            project_dir,
            game_dir,
            engine_type,
            rel,
            source_lang,
            target_lang,
            client,
            instruction=instruction,
            use_override=False,
            cancel_event=cancel_event,
        )

    done = 0
    idx = 0
    pending: dict[Future[dict[str, Any]], str] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while idx < total or pending:
            if _wait_if_paused(pause_event, cancel_event):
                stats["cancelled"] = True
                for fut in pending:
                    fut.cancel()
                break

            while idx < total and len(pending) < max_workers:
                rel = targets[idx]
                idx += 1
                pending[pool.submit(_edit_one, rel)] = rel

            if not pending:
                break

            finished, _ = wait(list(pending.keys()), timeout=0.15, return_when=FIRST_COMPLETED)
            for fut in finished:
                rel = pending.pop(fut)
                done += 1
                try:
                    fut.result()
                    stats["edited"] += 1
                    if progress_cb:
                        progress_cb(done, total, f"Edited {done}/{total}: {PurePosixPath(rel).name}")
                except RequestCancelledError:
                    stats["cancelled"] = True
                    break
                except Exception as exc:  # noqa: BLE001
                    stats["failed"] += 1
                    msg = f"{PurePosixPath(rel).name}: {exc}"
                    stats["errors"].append(msg)
                    if progress_cb:
                        progress_cb(done, total, f"Failed {done}/{total} ({msg})")

            if stats["cancelled"]:
                for fut in pending:
                    fut.cancel()
                break

    return stats
