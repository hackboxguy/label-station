"""Configuration loading (YAML)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PORT = 8013


@dataclass
class PrinterConfig:
    id: str
    name: str
    driver: str
    default_media: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class Config:
    host: str = "0.0.0.0"
    port: int = DEFAULT_PORT
    data_dir: Path = Path("data")
    default_printer: str | None = None
    printers: list[PrinterConfig] = field(default_factory=list)


DEFAULT_PRINTERS = [
    {"id": "ql700", "name": "Brother QL-700", "driver": "brother_ql", "model": "QL-700", "device": "file:///dev/usb/lp0", "default_media": "62"},
    {"id": "virtual", "name": "Virtual printer (PNG files)", "driver": "virtual", "emulate": "QL-700", "default_media": "29"},
]


def _printer(raw: dict[str, Any], data_dir: Path) -> PrinterConfig:
    raw = dict(raw)
    try:
        pid = str(raw.pop("id"))
        driver = str(raw.pop("driver"))
    except KeyError as exc:
        raise ValueError(f"printer entry is missing '{exc.args[0]}'") from None
    name = str(raw.pop("name", pid))
    media = raw.pop("default_media", None)
    if driver == "virtual":
        raw.setdefault("directory", str(data_dir / "prints"))
    return PrinterConfig(pid, name, driver, str(media) if media is not None else None, raw)


def load_config(path: str | os.PathLike | None = None) -> Config:
    """Load config from ``path``, $LABEL_STATION_CONFIG or ./config.yaml; fall back to defaults."""
    candidates = [path, os.environ.get("LABEL_STATION_CONFIG"), "config.yaml"]
    raw: dict[str, Any] = {}
    base = Path.cwd()
    for c in candidates:
        if c and Path(c).is_file():
            raw = yaml.safe_load(Path(c).read_text()) or {}
            base = Path(c).resolve().parent
            break
        if c and c == path:
            raise FileNotFoundError(f"config file not found: {c}")

    server = raw.get("server", {}) or {}
    data_dir = Path(raw.get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = base / data_dir
    printers = [_printer(p, data_dir) for p in (raw.get("printers") or DEFAULT_PRINTERS)]
    ids = [p.id for p in printers]
    if len(set(ids)) != len(ids):
        raise ValueError("printer ids must be unique")
    default = raw.get("default_printer") or (ids[0] if ids else None)
    if default not in ids:
        raise ValueError(f"default_printer '{default}' is not a configured printer")
    return Config(
        host=str(server.get("host", "0.0.0.0")),
        port=int(server.get("port", DEFAULT_PORT)),
        data_dir=data_dir,
        default_printer=default,
        printers=printers,
    )
