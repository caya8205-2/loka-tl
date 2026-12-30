"""JSON settings store with one-time Windows QSettings migration."""

from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any

PROVIDER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Custom (OpenAI Compatible)", "openai_compat"),
    ("Ollama (Local)", "ollama"),
    ("LM Studio (Local)", "lmstudio"),
    ("OpenAI", "openai"),
    ("Google Gemini", "gemini"),
    ("Anthropic Claude", "anthropic"),
    ("OpenRouter", "openrouter"),
)

_PROVIDER_LABELS: dict[str, str] = {key: label for label, key in PROVIDER_OPTIONS}
_LOCK = threading.Lock()


def provider_label(key: str) -> str:
    return _PROVIDER_LABELS.get(key, key)


def _settings_path() -> tuple[Path, bool]:
    """Return `(path, is_custom_override)`."""
    override = os.environ.get("LOKA_SETTINGS_PATH", "").strip()
    if override:
        return Path(override).resolve(), True
    return Path.home() / ".loka-tl" / "settings.json", False


def _normalize_profile(raw: dict[str, Any]) -> dict[str, str]:
    pid = str(raw.get("id") or f"p-{uuid.uuid4().hex[:8]}").strip()
    prov = str(raw.get("provider") or "openai_compat").strip()
    if prov not in _PROVIDER_LABELS:
        prov = "openai_compat"
    name = str(raw.get("name") or provider_label(prov)).strip() or provider_label(prov)
    return {
        "id": pid,
        "name": name,
        "provider": prov,
        "model": str(raw.get("model") or "").strip(),
        "base_url": str(raw.get("base_url") or "").strip(),
        "api_key": str(raw.get("api_key") or "").strip(),
    }


def _default_profiles() -> tuple[list[dict[str, str]], str]:
    profiles = [
        {
            "id": "p-custom-default",
            "name": "Custom OpenAI Compatible",
            "provider": "openai_compat",
            "model": "",
            "base_url": "",
            "api_key": "",
        },
        {
            "id": "p-ollama-default",
            "name": "Ollama (Local)",
            "provider": "ollama",
            "model": "qwen2.5:14b",
            "base_url": "http://localhost:11434/v1",
            "api_key": "",
        },
    ]
    return profiles, profiles[0]["id"]


def _default_settings() -> dict[str, Any]:
    profiles, active_id = _default_profiles()
    return {
        "theme": "light",
        "recent_projects": [],
        "llm_profiles": profiles,
        "active_profile_id": active_id,
        "run_prefs": {
            "batch_size": 25,
            "include_flagged": True,
            "ai_workers": 1,
            "ai_delay_sec": 0.0,
            "mtl_workers": 4,
            "mtl_limit": 0,
        },
    }


def _prune_recent(items: Any) -> list[str]:
    if isinstance(items, str):
        raw_list = [items] if items else []
    elif isinstance(items, list):
        raw_list = [str(x) for x in items if x]
    else:
        raw_list = []
    out: list[str] = []
    seen: set[str] = set()
    for p in raw_list:
        try:
            resolved = str(Path(p).resolve())
        except OSError:
            continue
        if resolved in seen:
            continue
        if (Path(resolved) / "project.db").is_file():
            seen.add(resolved)
            out.append(resolved)
        if len(out) >= 10:
            break
    return out


def _read_winreg_value(root_key: Any, subkey: str, name: str) -> Any:
    import winreg

    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, name)
            return val
    except OSError:
        return None


def _migrate_from_windows_qsettings() -> dict[str, Any] | None:
    """Read legacy HKCU\\Software\\loka-tl\\desktop QSettings values read-only."""
    try:
        import winreg
    except ImportError:
        return None

    base = r"Software\loka-tl\desktop"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ):
            pass
    except OSError:
        return None

    data = _default_settings()
    theme = _read_winreg_value(winreg.HKEY_CURRENT_USER, base, "theme_mode")
    if isinstance(theme, str) and theme in ("light", "dark"):
        data["theme"] = theme

    recent = _read_winreg_value(winreg.HKEY_CURRENT_USER, base, "recent_projects")
    data["recent_projects"] = _prune_recent(recent)

    llm_sub = rf"{base}\llm"
    raw_profiles = _read_winreg_value(winreg.HKEY_CURRENT_USER, llm_sub, "profiles_json")
    if raw_profiles is None:
        raw_profiles = _read_winreg_value(winreg.HKEY_CURRENT_USER, base, "llm/profiles_json")
    loaded_profiles: list[dict[str, str]] = []
    if isinstance(raw_profiles, str) and raw_profiles.strip():
        try:
            parsed = json.loads(raw_profiles)
            if isinstance(parsed, list):
                loaded_profiles = [_normalize_profile(p) for p in parsed if isinstance(p, dict)]
        except json.JSONDecodeError:
            pass

    active_id = (
        _read_winreg_value(winreg.HKEY_CURRENT_USER, llm_sub, "active_profile_id")
        or _read_winreg_value(winreg.HKEY_CURRENT_USER, base, "llm/active_profile_id")
        or ""
    )

    if not loaded_profiles:
        legacy_last = str(
            _read_winreg_value(winreg.HKEY_CURRENT_USER, llm_sub, "last_provider")
            or _read_winreg_value(winreg.HKEY_CURRENT_USER, base, "llm/last_provider")
            or "openai_compat"
        )
        for label, key in PROVIDER_OPTIONS:
            prov_sub = rf"{llm_sub}\providers\{key}"
            model = str(
                _read_winreg_value(winreg.HKEY_CURRENT_USER, prov_sub, "model")
                or _read_winreg_value(winreg.HKEY_CURRENT_USER, base, f"llm/providers/{key}/model")
                or ""
            ).strip()
            base_url = str(
                _read_winreg_value(winreg.HKEY_CURRENT_USER, prov_sub, "base_url")
                or _read_winreg_value(winreg.HKEY_CURRENT_USER, base, f"llm/providers/{key}/base_url")
                or ""
            ).strip()
            api_key = str(
                _read_winreg_value(winreg.HKEY_CURRENT_USER, prov_sub, "api_key")
                or _read_winreg_value(winreg.HKEY_CURRENT_USER, base, f"llm/providers/{key}/api_key")
                or ""
            ).strip()
            if model or base_url or api_key:
                pid = f"p-legacy-{key}"
                loaded_profiles.append(
                    {
                        "id": pid,
                        "name": f"{label} ({model})" if model else label,
                        "provider": key,
                        "model": model,
                        "base_url": base_url,
                        "api_key": api_key,
                    }
                )
                if key == legacy_last:
                    active_id = pid

    if loaded_profiles:
        data["llm_profiles"] = loaded_profiles
        data["active_profile_id"] = (
            str(active_id) if any(p["id"] == str(active_id) for p in loaded_profiles) else loaded_profiles[0]["id"]
        )

    batch_size = _read_winreg_value(winreg.HKEY_CURRENT_USER, llm_sub, "batch_size")
    include_flagged = _read_winreg_value(winreg.HKEY_CURRENT_USER, llm_sub, "include_flagged")
    mtl_workers = _read_winreg_value(winreg.HKEY_CURRENT_USER, rf"{base}\mtl", "workers")
    mtl_limit = _read_winreg_value(winreg.HKEY_CURRENT_USER, rf"{base}\mtl", "limit")
    if batch_size is not None:
        try:
            data["run_prefs"]["batch_size"] = max(1, min(100, int(batch_size)))
        except (TypeError, ValueError):
            pass
    if include_flagged is not None:
        data["run_prefs"]["include_flagged"] = str(include_flagged).lower() == "true"
    if mtl_workers is not None:
        try:
            data["run_prefs"]["mtl_workers"] = max(1, min(8, int(mtl_workers)))
        except (TypeError, ValueError):
            pass
    if mtl_limit is not None:
        try:
            data["run_prefs"]["mtl_limit"] = max(0, int(mtl_limit))
        except (TypeError, ValueError):
            pass

    return data


def _normalize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    defaults = _default_settings()
    theme = str(raw.get("theme") or "light")
    if theme not in ("light", "dark"):
        theme = "light"

    raw_profiles = raw.get("llm_profiles")
    profiles: list[dict[str, str]] = []
    if isinstance(raw_profiles, list):
        profiles = [_normalize_profile(p) for p in raw_profiles if isinstance(p, dict)]
    if not profiles:
        profiles, active_id = _default_profiles()
    else:
        active_id = str(raw.get("active_profile_id") or "")
        if not any(p["id"] == active_id for p in profiles):
            active_id = profiles[0]["id"]

    rp_raw = raw.get("run_prefs") if isinstance(raw.get("run_prefs"), dict) else {}
    run_prefs = {
        "batch_size": max(1, min(100, int(rp_raw.get("batch_size", 25) or 25))),
        "include_flagged": bool(rp_raw.get("include_flagged", True)),
        "ai_workers": max(1, min(8, int(rp_raw.get("ai_workers", 1) or 1))),
        "ai_delay_sec": round(max(0.0, min(60.0, float(rp_raw.get("ai_delay_sec", 0.0) or 0.0))), 2),
        "mtl_workers": max(1, min(8, int(rp_raw.get("mtl_workers", 4) or 4))),
        "mtl_limit": max(0, int(rp_raw.get("mtl_limit", 0) or 0)),
    }

    return {
        "theme": theme,
        "recent_projects": _prune_recent(raw.get("recent_projects", defaults["recent_projects"])),
        "llm_profiles": profiles,
        "active_profile_id": active_id,
        "run_prefs": run_prefs,
    }


def _write_unlocked(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_settings() -> dict[str, Any]:
    with _LOCK:
        path, is_override = _settings_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return _normalize_settings(raw)
            except (OSError, json.JSONDecodeError):
                pass
        if not is_override:
            migrated = _migrate_from_windows_qsettings()
            if migrated is not None:
                norm = _normalize_settings(migrated)
                try:
                    _write_unlocked(path, norm)
                except OSError:
                    pass
                return norm
        return _default_settings()


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        path, _ = _settings_path()
        norm = _normalize_settings(data)
        _write_unlocked(path, norm)
        return norm


def set_theme(theme: str) -> dict[str, Any]:
    data = load_settings()
    data["theme"] = theme if theme in ("light", "dark") else "light"
    return save_settings(data)


def add_recent_project(project_dir: str | Path) -> dict[str, Any]:
    norm = str(Path(project_dir).resolve())
    norm_cmp = os.path.normcase(norm)
    data = load_settings()
    items = [norm] + [
        p for p in data["recent_projects"] if os.path.normcase(str(Path(p).resolve())) != norm_cmp
    ]
    data["recent_projects"] = items[:10]
    return save_settings(data)


def remove_recent_project(project_dir: str | Path) -> dict[str, Any]:
    norm_cmp = os.path.normcase(str(Path(project_dir).resolve()))
    data = load_settings()
    data["recent_projects"] = [
        p for p in data["recent_projects"] if os.path.normcase(str(Path(p).resolve())) != norm_cmp
    ]
    return save_settings(data)


def save_llm_profiles(profiles: list[dict[str, Any]], active_id: str) -> dict[str, Any]:
    data = load_settings()
    clean = [_normalize_profile(p) for p in profiles if isinstance(p, dict)]
    if not clean:
        clean, active_id = _default_profiles()
    data["llm_profiles"] = clean
    data["active_profile_id"] = (
        active_id if any(p["id"] == active_id for p in clean) else clean[0]["id"]
    )
    return save_settings(data)


def set_active_profile(profile_id: str) -> dict[str, Any]:
    data = load_settings()
    if any(p["id"] == profile_id for p in data["llm_profiles"]):
        data["active_profile_id"] = profile_id
    return save_settings(data)


def get_active_profile(profile_id: str | None = None) -> dict[str, str]:
    data = load_settings()
    target = profile_id or data["active_profile_id"]
    for p in data["llm_profiles"]:
        if p["id"] == target:
            return dict(p)
    return dict(data["llm_profiles"][0])


def save_run_prefs(
    *,
    batch_size: int | None = None,
    include_flagged: bool | None = None,
    ai_workers: int | None = None,
    ai_delay_sec: float | None = None,
    mtl_workers: int | None = None,
    mtl_limit: int | None = None,
) -> dict[str, Any]:
    data = load_settings()
    rp = dict(data["run_prefs"])
    if batch_size is not None:
        rp["batch_size"] = max(1, min(100, int(batch_size)))
    if include_flagged is not None:
        rp["include_flagged"] = bool(include_flagged)
    if ai_workers is not None:
        rp["ai_workers"] = max(1, min(8, int(ai_workers)))
    if ai_delay_sec is not None:
        rp["ai_delay_sec"] = round(max(0.0, min(60.0, float(ai_delay_sec))), 2)
    if mtl_workers is not None:
        rp["mtl_workers"] = max(1, min(8, int(mtl_workers)))
    if mtl_limit is not None:
        rp["mtl_limit"] = max(0, int(mtl_limit))
    data["run_prefs"] = rp
    return save_settings(data)
