from __future__ import annotations

import functools
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .models import CropMode, DngSaveOptions, HdrOutputMode, JpegPreviewSize
from .naming import DEFAULT_CROP_SUBDIR

DEFAULT_CONFIG_FILENAME = "config.yaml"
EXAMPLE_CONFIG_FILENAME = "config.example.yaml"

_ADOBE_DNG_CONVERTER_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files\Adobe\Adobe DNG Converter\Adobe DNG Converter.exe",
    r"C:\Program Files (x86)\Adobe\Adobe DNG Converter\Adobe DNG Converter.exe",
    "/Applications/Adobe DNG Converter.app/Contents/MacOS/Adobe DNG Converter",
)


@functools.lru_cache(maxsize=16)
def detect_adobe_dng_converter(custom_path: str | None = None) -> Path | None:
    """Locate Adobe DNG Converter executable if installed on this machine."""
    if custom_path:
        candidate = Path(custom_path).expanduser()
        if candidate.is_file():
            return candidate.resolve()

    which_hit = shutil.which("Adobe DNG Converter") or shutil.which("Adobe DNG Converter.exe")
    if which_hit:
        return Path(which_hit).resolve()

    for raw_candidate in _ADOBE_DNG_CONVERTER_CANDIDATES:
        candidate = Path(raw_candidate)
        if candidate.is_file():
            return candidate.resolve()
    return None


@dataclass
class AppConfig:
    """Top-level YAML-backed application configuration."""

    work_dir: str | None = None
    output_dir: str = DEFAULT_CROP_SUBDIR
    sync_output_dir: bool = True
    crop_mode: CropMode = CropMode.PHYSICAL
    aspect_ratio: str = "free"
    dng_save: DngSaveOptions = field(default_factory=DngSaveOptions)
    preview_max_dim: int = 2048
    web_host: str = "127.0.0.1"
    web_port: int = 5000
    config_path: Path | None = None

    def resolve_work_dir(self, fallback_cwd: Path | None = None) -> Path:
        if self.work_dir:
            candidate = Path(self.work_dir).expanduser()
            if candidate.is_dir():
                return candidate.resolve()
        return (fallback_cwd or Path.cwd()).resolve()

    def resolve_output_dir(self, resolved_work_dir: Path) -> Path:
        if self.sync_output_dir:
            return (resolved_work_dir / DEFAULT_CROP_SUBDIR).resolve()
        raw_out = (self.output_dir or DEFAULT_CROP_SUBDIR).strip()
        candidate = Path(raw_out).expanduser()
        if candidate.is_absolute():
            return candidate.resolve()
        return (resolved_work_dir / candidate).resolve()

    def to_yaml_dict(self) -> dict[str, Any]:
        return {
            "paths": {
                "work_dir": self.work_dir,
                "output_dir": DEFAULT_CROP_SUBDIR if self.sync_output_dir else self.output_dir,
                "sync_output_dir": bool(self.sync_output_dir),
            },
            "crop": {
                "mode": self.crop_mode.value,
                "aspect_ratio": self.aspect_ratio,
            },
            "dng_save": self.dng_save.to_yaml_dict(),
            "ui": {
                "preview_max_dim": int(self.preview_max_dim),
                "web_host": self.web_host,
                "web_port": int(self.web_port),
            },
        }

    @classmethod
    def from_yaml_dict(
        cls,
        data: dict[str, Any] | None,
        config_path: Path | None = None,
    ) -> AppConfig:
        raw = data if isinstance(data, dict) else {}
        paths_cfg = raw.get("paths") if isinstance(raw.get("paths"), dict) else {}
        crop_cfg = raw.get("crop") if isinstance(raw.get("crop"), dict) else {}
        save_cfg = raw.get("dng_save") if isinstance(raw.get("dng_save"), dict) else {}
        ui_cfg = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}

        raw_work = paths_cfg.get("work_dir")
        work_dir = str(raw_work).strip() if raw_work else None
        raw_out = paths_cfg.get("output_dir")
        output_dir = str(raw_out).strip() if raw_out else DEFAULT_CROP_SUBDIR
        if "sync_output_dir" in paths_cfg:
            sync_output_dir = bool(paths_cfg["sync_output_dir"])
        else:
            sync_output_dir = not Path(output_dir).expanduser().is_absolute()

        mode_str = str(crop_cfg.get("mode", CropMode.PHYSICAL.value)).strip().lower()
        try:
            crop_mode = CropMode(mode_str)
        except ValueError:
            crop_mode = CropMode.PHYSICAL

        aspect_ratio = str(crop_cfg.get("aspect_ratio", "free")).strip().lower() or "free"
        dng_save = DngSaveOptions.from_dict(save_cfg)

        try:
            preview_max_dim = max(256, min(4096, int(ui_cfg.get("preview_max_dim", 2048))))
        except (TypeError, ValueError):
            preview_max_dim = 2048

        web_host = str(ui_cfg.get("web_host", "127.0.0.1")).strip() or "127.0.0.1"
        try:
            web_port = max(1, min(65535, int(ui_cfg.get("web_port", 5000))))
        except (TypeError, ValueError):
            web_port = 5000

        return cls(
            work_dir=work_dir,
            output_dir=output_dir,
            sync_output_dir=sync_output_dir,
            crop_mode=crop_mode,
            aspect_ratio=aspect_ratio,
            dng_save=dng_save,
            preview_max_dim=preview_max_dim,
            web_host=web_host,
            web_port=web_port,
            config_path=config_path,
        )


def find_example_config_path(search_dir: Path | None = None) -> Path | None:
    """Locate the bundled config.example.yaml template file if present."""
    candidates: list[Path] = []
    if search_dir is not None:
        candidates.append(Path(search_dir) / EXAMPLE_CONFIG_FILENAME)
    candidates.append(Path.cwd() / EXAMPLE_CONFIG_FILENAME)
    candidates.append(Path(__file__).resolve().parents[3] / EXAMPLE_CONFIG_FILENAME)

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def find_default_config_path(explicit_path: Path | None = None) -> Path:
    """Resolve the active YAML configuration file path."""
    if explicit_path is not None:
        return Path(explicit_path).expanduser().resolve()

    cwd = Path.cwd()
    cwd_cfg = cwd / DEFAULT_CONFIG_FILENAME
    if cwd_cfg.is_file() or (cwd / EXAMPLE_CONFIG_FILENAME).is_file():
        return cwd_cfg.resolve()

    repo_root = Path(__file__).resolve().parents[3]
    repo_cfg = repo_root / DEFAULT_CONFIG_FILENAME
    if repo_cfg.is_file() or (repo_root / EXAMPLE_CONFIG_FILENAME).is_file():
        return repo_cfg.resolve()

    home_cfg = Path.home() / ".dng-crop" / DEFAULT_CONFIG_FILENAME
    if home_cfg.is_file():
        return home_cfg.resolve()

    return cwd_cfg.resolve()


def ensure_config_file(
    target_path: Path,
    template_path: Path | None = None,
) -> bool:
    """Copy config.example.yaml to target_path if target_path does not exist.

    Returns True if a new config file was created from the template, else False.
    """
    target = Path(target_path).expanduser().resolve()
    if target.is_file():
        return False

    source = (
        Path(template_path).expanduser().resolve()
        if template_path is not None
        else find_example_config_path(target.parent)
    )
    if source is None or not source.is_file() or source == target:
        return False

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        return True
    except OSError:
        return False


def load_config(
    config_path: Path | None = None,
    create_if_missing: bool | None = None,
) -> AppConfig:
    """Load AppConfig from a YAML file.

    On default startup (config_path=None), if config.yaml does not exist yet,
    automatically copies it from config.example.yaml before loading.
    """
    target = find_default_config_path(config_path)
    should_create = (
        config_path is None
        if create_if_missing is None
        else bool(create_if_missing)
    )
    if not target.is_file() and should_create:
        ensure_config_file(target)

    if not target.is_file():
        return AppConfig(config_path=target)

    raw_text = target.read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw_text)
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError(f"YAML configuration root must be a mapping: {target}")
    return AppConfig.from_yaml_dict(loaded, config_path=target)


def save_config(config: AppConfig, config_path: Path | None = None) -> Path:
    """Persist AppConfig to YAML cleanly."""
    target = (
        Path(config_path).expanduser().resolve()
        if config_path is not None
        else (config.config_path or find_default_config_path())
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    yaml_text = yaml.safe_dump(
        config.to_yaml_dict(),
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    header = "# Easy DNG Photo Crop — YAML Configuration\n"
    target.write_text(header + yaml_text, encoding="utf-8")
    config.config_path = target
    return target
