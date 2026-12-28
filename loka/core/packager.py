"""Distributable ZIP packager for staged patches."""

from __future__ import annotations

import zipfile
from pathlib import Path


def package_zip(
    staging_dir: Path | str,
    output_zip: Path | str,
    readme_text: str | None = None,
) -> Path:
    """Create a ZIP archive from *staging_dir* using forward-slash member paths."""
    stage_root = Path(staging_dir).resolve()
    out_path = Path(output_zip).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if readme_text is not None:
            zf.writestr("README.md", readme_text.encode("utf-8"))
        for file_path in sorted(p for p in stage_root.rglob("*") if p.is_file()):
            arcname = file_path.relative_to(stage_root).as_posix()
            zf.write(file_path, arcname)
    return out_path
