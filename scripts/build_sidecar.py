"""Build the standalone PyInstaller backend sidecar for Tauri externalBin bundling."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "desktop" / "src-tauri" / "binaries"
BUILD_WORK = REPO_ROOT / "build" / "sidecar"
DIST_WORK = REPO_ROOT / "dist" / "sidecar"


def detect_target_triple() -> str:
    res = subprocess.run(
        ["rustc", "-vV"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in res.stdout.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("Could not determine Rust target triple from `rustc -vV`.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build loka-backend PyInstaller sidecar.")
    parser.add_argument("--target", default="", help="Override Rust target triple.")
    args = parser.parse_args()

    triple = args.target.strip() or detect_target_triple()
    ext = ".exe" if "windows" in triple else ""
    dest = OUT_DIR / f"loka-backend-{triple}{ext}"

    runtime_assets = REPO_ROOT / "loka" / "runtime_assets"
    add_data = f"{runtime_assets}{os.pathsep}loka/runtime_assets"
    skill_dir = REPO_ROOT / "skills" / "loka-tl"
    skill_add_data = f"{skill_dir}{os.pathsep}skills/loka-tl"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--name",
        "loka-backend",
        "--paths",
        str(REPO_ROOT),
        "--workpath",
        str(BUILD_WORK),
        "--distpath",
        str(DIST_WORK),
        "--specpath",
        str(BUILD_WORK),
        "--add-data",
        add_data,
        "--add-data",
        skill_add_data,
        "--hidden-import",
        "loka.server.api",
        "--hidden-import",
        "loka.ai.image_editor",
        "--hidden-import",
        "loka.adapters.rpgm_mv",
        "--hidden-import",
        "loka.adapters.rpgm_mz",
        "--hidden-import",
        "loka.adapters.unity_mono",
        "--hidden-import",
        "loka.adapters.unity_il2cpp",
        "--hidden-import",
        "loka.adapters.unity_extractor",
        "--hidden-import",
        "loka.adapters.renpy",
        "--hidden-import",
        "PIL.Image",
        "--hidden-import",
        "PIL.ImageDraw",
        "--hidden-import",
        "PIL.ImageFont",
        "--hidden-import",
        "PIL.ImageChops",
    ]

    try:
        import UnityPy as _unitypy  # noqa: F401
    except ImportError:
        _unitypy = None

    if _unitypy is not None:
        cmd.extend(
            [
                "--collect-all",
                "UnityPy",
                "--collect-all",
                "fmod_toolkit",
                "--collect-binaries",
                "astc_encoder",
                "--collect-binaries",
                "etcpak",
                "--collect-binaries",
                "texture2ddecoder",
            ]
        )

    cmd.append(str(REPO_ROOT / "loka" / "__main__.py"))

    print(f"Building sidecar for {triple}...", flush=True)
    subprocess.run(cmd, check=True, cwd=REPO_ROOT)

    built = DIST_WORK / f"loka-backend{ext}"
    if not built.is_file():
        raise FileNotFoundError(f"Expected built sidecar at {built}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, dest)
    if not ext:
        dest.chmod(dest.stat().st_mode | 0o755)

    # Smoke-test the copied binary.
    probe = subprocess.run([str(dest), "--version"], check=True, capture_output=True, text=True)
    print(f"Built {dest} ({dest.stat().st_size / 1024 / 1024:.1f} MB): {probe.stdout.strip()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
