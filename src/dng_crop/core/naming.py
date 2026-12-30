from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CROP_SUBDIR = "crop"
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")


@dataclass(frozen=True)
class ScannedDngFile:
    """Fast os.scandir() directory entry for a .dng file (zero extra stat/resolve calls)."""

    path: Path
    name: str
    size: int
    mtime_ns: int


def _natural_sort_key_name(name: str) -> list[object]:
    parts = _NATURAL_SPLIT_RE.split(name.lower())
    return [int(part) if part.isdigit() else part for part in parts]


def _natural_sort_key(path: Path) -> list[object]:
    return _natural_sort_key_name(path.name)


def scan_dng_entries(
    work_dir: Path,
    exclude_dir: Path | None = None,
) -> list[ScannedDngFile]:
    """Return naturally sorted ScannedDngFile entries using fast os.scandir().

    On Windows and mechanical HDDs, os.scandir() retrieves filename, file type,
    file size, and mtime in a single directory enumeration without issuing
    per-file stat() or Path.resolve() syscalls.
    """
    directory = Path(work_dir)
    if not directory.is_dir():
        return []

    try:
        dir_resolved = directory.resolve()
    except OSError:
        dir_resolved = directory

    if exclude_dir is not None:
        try:
            if dir_resolved == exclude_dir.resolve():
                return []
        except OSError:
            pass

    entries: list[ScannedDngFile] = []
    try:
        with os.scandir(dir_resolved) as it:
            for entry in it:
                name = entry.name
                if not name.lower().endswith(".dng"):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                    entries.append(
                        ScannedDngFile(
                            path=dir_resolved / name,
                            name=name,
                            size=st.st_size,
                            mtime_ns=st.st_mtime_ns,
                        )
                    )
                except OSError:
                    continue
    except OSError:
        return []

    entries.sort(key=lambda item: _natural_sort_key_name(item.name))
    return entries


def scan_dng_files(work_dir: Path, exclude_dir: Path | None = None) -> list[Path]:
    """Return naturally sorted .dng files directly inside work_dir."""
    return [entry.path for entry in scan_dng_entries(work_dir, exclude_dir=exclude_dir)]


def _existing_lower_names(output_dir: Path) -> set[str]:
    if not output_dir.exists():
        return set()
    try:
        with os.scandir(output_dir) as it:
            return {entry.name.lower() for entry in it}
    except OSError:
        return set()


def get_next_output_path(
    source_path: Path,
    output_dir: Path,
    existing_lower: set[str] | None = None,
) -> Path:
    """Compute the next non-conflicting '<stem>-01.dng', '<stem>-02.dng'... path."""
    src = Path(source_path)
    out_dir = Path(output_dir)
    stem = src.stem
    suffix = src.suffix if src.suffix.lower() == ".dng" else ".dng"
    known_names = existing_lower if existing_lower is not None else _existing_lower_names(out_dir)

    index = 1
    while True:
        candidate_name = f"{stem}-{index:02d}{suffix}"
        if candidate_name.lower() not in known_names:
            return out_dir / candidate_name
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
