"""Configuration: settings, data locations and allowlists.

Configuration is data, kept apart from the code that acts on it. Values come
from (highest priority first) explicit arguments, environment variables, an
optional ``.env`` file in the project root, then the defaults below.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Allowlisted desktop applications: canonical name -> executable path relative
# to %SystemRoot%. Executables are launched by absolute path (never via PATH or
# a shell), so a planted "notepad.exe" elsewhere cannot be picked up.
# Interpreters and shells (cmd, powershell, wscript, ...) must never be added.
DEFAULT_APPS: Mapping[str, str] = MappingProxyType(
    {
        "notepad": r"System32\notepad.exe",
        "calculator": r"System32\calc.exe",
        "file explorer": r"explorer.exe",
    }
)

DEFAULT_APP_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "notepad.exe": "notepad",
        "calc": "calculator",
        "calc.exe": "calculator",
        "explorer": "file explorer",
        "explorer.exe": "file explorer",
        "files": "file explorer",
    }
)

# Named websites. Anything else must be given as an http(s) URL or domain.
DEFAULT_SITES: Mapping[str, str] = MappingProxyType(
    {
        "youtube": "https://www.youtube.com/",
        "whatsapp": "https://web.whatsapp.com/",
        "gmail": "https://mail.google.com/",
        "google": "https://www.google.com/",
    }
)

_ENV_PREFIX = "AVITE_"


def load_dotenv(path: Path) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines from a .env file, keeping only AVITE_* keys.

    Deliberately minimal (no interpolation, no multi-line values) to avoid a
    dependency for two settings.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key.startswith(_ENV_PREFIX):
            values[key] = value
    return values


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    log_level: str = "INFO"
    system_root: Path = field(default_factory=lambda: Path(os.environ.get("SystemRoot", r"C:\Windows")))
    apps: Mapping[str, str] = DEFAULT_APPS
    app_aliases: Mapping[str, str] = DEFAULT_APP_ALIASES
    sites: Mapping[str, str] = DEFAULT_SITES
    model: str | None = None  # local AI model key (see intelligence/model_registry.py); None = AI off
    model_idle_seconds: float = 300.0
    model_memory_check: str = "enforce"  # enforce: refuse to load when RAM is short; warn: load anyway
    semantic_memory: str = "auto"  # auto: use the embedding model with --ai if its file is present; off
    embedding_model: str = "minilm-l6"
    research_contact: str | None = None  # opt-in contact for API User-Agents (Wikimedia asks for one)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "avite.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @classmethod
    def load(cls, data_dir: Path | str | None = None, *, env_file: Path | None = None) -> "Settings":
        env = load_dotenv(env_file if env_file is not None else PROJECT_ROOT / ".env")
        env.update({k: v for k, v in os.environ.items() if k.startswith(_ENV_PREFIX)})

        if data_dir is None:
            data_dir = env.get("AVITE_DATA_DIR") or PROJECT_ROOT / "data"
        log_level = env.get("AVITE_LOG_LEVEL", "INFO").upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            log_level = "INFO"
        try:
            idle = float(env.get("AVITE_MODEL_IDLE_SECONDS", "300"))
        except ValueError:
            idle = 300.0
        memory_check = env.get("AVITE_MODEL_MEMORY_CHECK", "enforce").lower()
        if memory_check not in {"enforce", "warn"}:
            memory_check = "enforce"
        semantic = env.get("AVITE_SEMANTIC_MEMORY", "auto").lower()
        return cls(data_dir=Path(data_dir).expanduser().resolve(), log_level=log_level,
                   model=env.get("AVITE_MODEL") or None, model_idle_seconds=idle,
                   model_memory_check=memory_check, semantic_memory="off" if semantic == "off" else "auto",
                   research_contact=(env.get("AVITE_RESEARCH_CONTACT") or "").strip()[:120] or None)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
