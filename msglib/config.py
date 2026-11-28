"""Settings from config.toml, with defaults for everything."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULTS = {
    "paths": {"root": "~/MessageLibrary"},
    "models": {
        "agent": "gemma4:12b", "translate": "gemma4:12b", "embed": "bge-m3",
        "num_ctx": 8192, "agent_temperature": 0.3, "translate_temperature": 0.1,
    },
    "ollama": {"url": "http://127.0.0.1:11434"},
    "gpu": {"url": "", "token": ""},
    "web": {"hosts": ["127.0.0.1"], "port": 8765},
    "import": {"default_region": "US", "group_chats": [], "my_numbers": []},
    "backup": {"host": "", "inbox": "msglib/inbox", "snapshots": "msglib/snapshots", "keep_snapshots": 14},
}


@dataclass
class Config:
    data: dict = field(default_factory=dict)

    def __getitem__(self, section):
        return self.data[section]

    @property
    def root(self) -> Path:
        return Path(self["paths"]["root"]).expanduser()

    @property
    def db_path(self) -> Path:
        return self.root / "library.db"

    @property
    def inbox(self) -> Path:
        return self.root / "inbox"

    @property
    def processed(self) -> Path:
        return self.root / "processed"

    @property
    def logs(self) -> Path:
        return self.root / "logs"


def config_path() -> Path:
    return Path(os.environ.get("MSGLIB_CONFIG", "~/MessageLibrary/config.toml")).expanduser()


def load(path: Path | None = None, overrides: dict | None = None) -> Config:
    data = {k: dict(v) for k, v in DEFAULTS.items()}
    path = path or config_path()
    if path.exists():
        with open(path, "rb") as f:
            for section, values in tomllib.load(f).items():
                data.setdefault(section, {}).update(values)
    for section, values in (overrides or {}).items():
        data.setdefault(section, {}).update(values)
    return Config(data)
