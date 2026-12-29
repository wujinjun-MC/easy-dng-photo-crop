from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_CROP_SUBDIR = "crop"
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")


def _natural_sort_key(path: Path) -> list[object]:
    parts = _NATURAL_SPLIT_RE.split(path.name.lower())
    return [int(part) if part.isdigit() else part for part in parts]


def scan_dng_files(work_dir: Path, exclude_dir: Path | None = None) -> list[Path]:
    """Return naturally sorted .dng files directly inside work_dir."""
    directory = Path(work_dir)
    if not directory.is_dir():
        return []

    excluded_resolved = exclude_dir.resolve() if exclude_dir is not None else None
    results: list[Path] = []
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        if excluded_resolved is not None and entry.parent.resolve() == excluded_resolved:
            continue
        if entry.suffix.lower() == ".dng":
            results.append(entry)

    results.sort(key=_natural_sort_key)
    return results


def _existing_lower_names(output_dir: Path) -> set[str]:
    if not output_dir.exists():
        return set()
    try:
        return {entry.name.lower() for entry in output_dir.iterdir()}
    except OSError:
        return set()


def get_next_output_path(source_path: Path, output_dir: Path) -> Path:
    """Compute the next non-conflicting '<stem>-01.dng', '<stem>-02.dng'... path."""
    src = Path(source_path)
    out_dir = Path(output_dir)
    stem = src.stem
    suffix = src.suffix if src.suffix.lower() == ".dng" else ".dng"
    existing_lower = _existing_lower_names(out_dir)

    index = 1
    while True:
        candidate_name = f"{stem}-{index:02d}{suffix}"
        candidate_path = out_dir / candidate_name
        if candidate_name.lower() not in existing_lower and not candidate_path.exists():
            return candidate_path
        index += 1


def reserve_output_path(source_path: Path, output_dir: Path) -> Path:
    """Atomically reserve the next '<stem>-01.dng' path to prevent concurrent collisions."""
    src = Path(source_path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem
    suffix = src.suffix if src.suffix.lower() == ".dng" else ".dng"

    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY

    index = 1
    while True:
        candidate = out_dir / f"{stem}-{index:02d}{suffix}"
        try:
            fd = os.open(
                str(candidate),
                flags,
                0o666,
            )
        except FileExistsError:
            index += 1
            continue
        else:
            os.close(fd)
            return candidate
