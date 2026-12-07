"""Load config.toml (stdlib tomllib). Search order: $POKERLAB_CONFIG, ./config.toml, ~/.pokerlab/config.toml."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TARGETS = {
    "vpip_9max": [16, 22], "pfr_9max": [13, 18],
    "vpip_6max": [21, 27], "pfr_6max": [17, 22],
    "threebet": [6, 10], "cbet": [55, 70], "wsd": [48, 100],
}


@dataclass
class Config:
    hero: str = "YourScreenName"
    hh_dir: Path = Path("~/Downloads/AmericasCardroom/handHistory/YourScreenName").expanduser()
    db_path: Path = Path("~/.pokerlab/pokerlab.db").expanduser()
    out_dir: Path = Path("~/PokerLab").expanduser()
    acr_process_names: list[str] = field(default_factory=lambda: ["ACR", "AmericasCardroom", "ACR Poker"])
    currency: str = "USD"
    targets: dict = field(default_factory=lambda: dict(DEFAULT_TARGETS))
    leaks: dict = field(default_factory=dict)   # optional [leaks] overrides, e.g. bb_defend_range


def find_config_file() -> Path | None:
    env = os.environ.get("POKERLAB_CONFIG")
    candidates = [Path(env)] if env else []
    candidates += [Path.cwd() / "config.toml", Path("~/.pokerlab/config.toml").expanduser()]
    for p in candidates:
        if p.is_file():
            return p
    return None


def load(path: str | Path | None = None) -> Config:
    p = Path(path) if path else find_config_file()
    cfg = Config()
    if p is None:
        return cfg
    with open(p, "rb") as f:
        data = tomllib.load(f)
    for key in ("hero", "currency", "acr_process_names"):
        if key in data:
            setattr(cfg, key, data[key])
    for key in ("hh_dir", "db_path", "out_dir"):
        if key in data:
            setattr(cfg, key, Path(data[key]).expanduser())
    cfg.targets.update(data.get("targets", {}))
    cfg.leaks.update(data.get("leaks", {}))
    return cfg
