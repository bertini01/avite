"""Configuration: settings, data locations and allowlists.

Configuration is data, kept apart from the code that acts on it. Values come
from explicit arguments, environment variables, an optional ``.env`` file in
the project root, a local permissions file, then the defaults below.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from avite.errors import ValidationError
from avite.security.validation import normalize_web_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PERMISSIONS_FILENAME = "permissions.json"

# Built-in applications use paths relative to %SystemRoot%; user-added entries
# in permissions.json must use an existing absolute .exe path. Executables are
# launched by absolute path (never via PATH or a shell). Known shells and
# script interpreters are blocked from user configuration.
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
_PERMISSION_NAME = re.compile(r"[a-z0-9](?:[a-z0-9 ._-]{0,62}[a-z0-9])?\Z")
_BLOCKED_EXECUTABLES = frozenset({
    "bash.exe", "cmd.exe", "cscript.exe", "csi.exe", "dotnet.exe", "fish.exe", "git-bash.exe",
    "java.exe", "javaw.exe", "lua.exe", "mshta.exe", "node.exe", "perl.exe", "php.exe",
    "powershell.exe", "powershell_ise.exe", "pwsh.exe", "python.exe", "pythonw.exe", "py.exe",
    "ruby.exe", "sh.exe", "wscript.exe", "wsl.exe", "wt.exe", "zsh.exe",
})
_PERMISSION_KEYS = frozenset({"apps", "sites", "disabled_apps", "disabled_sites"})


def _permission_name(value: object, kind: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"Each {kind} name in {PERMISSIONS_FILENAME} must be text.")
    name = " ".join(value.strip().casefold().split())
    if not name or len(name) > 64 or not _PERMISSION_NAME.fullmatch(name):
        raise ValidationError(
            f"Invalid {kind} name {value!r} in {PERMISSIONS_FILENAME}; use 1 to 64 letters, numbers, "
            "spaces, dots, underscores or hyphens."
        )
    return name


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _permission_entries(document: dict[str, object], key: str) -> dict[str, object]:
    entries = document.get(key, {})
    if not isinstance(entries, dict):
        raise ValidationError(f"'{key}' in {PERMISSIONS_FILENAME} must be a JSON object.")
    return entries


def _disabled_names(document: dict[str, object], key: str, kind: str, known: set[str]) -> set[str]:
    values = document.get(key, [])
    if not isinstance(values, list):
        raise ValidationError(f"'{key}' in {PERMISSIONS_FILENAME} must be a JSON array.")
    names = [_permission_name(value, kind) for value in values]
    if len(names) != len(set(names)):
        raise ValidationError(f"'{key}' in {PERMISSIONS_FILENAME} contains duplicate names.")
    unknown = set(names) - known
    if unknown:
        raise ValidationError(f"'{key}' contains unknown {kind} name(s): {', '.join(sorted(unknown))}.")
    return set(names)


def _load_permissions(path: Path) -> tuple[Mapping[str, str], Mapping[str, str]]:
    try:
        file_stat = path.stat()
    except FileNotFoundError:
        if path.is_symlink():
            raise ValidationError(f"{path} is a broken permissions-file link.")
        return DEFAULT_APPS, DEFAULT_SITES
    except OSError as exc:
        raise ValidationError(f"Could not inspect {path}: {exc}") from exc
    if not stat.S_ISREG(file_stat.st_mode):
        raise ValidationError(f"{path} must be a regular JSON file.")
    if file_stat.st_size > 32_768:
        raise ValidationError(f"{path} is too large (maximum 32 KiB).")
    try:
        with path.open("rb") as permissions_file:
            contents = permissions_file.read(32_769)
        if len(contents) > 32_768:
            raise ValidationError(f"{path} is too large (maximum 32 KiB).")
        document = json.loads(contents.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValidationError(f"Could not read {path}: {exc}") from exc

    if not isinstance(document, dict):
        raise ValidationError(f"{path} must contain a JSON object.")
    unknown_keys = set(document) - _PERMISSION_KEYS
    if unknown_keys:
        raise ValidationError(f"Unknown key(s) in {path}: {', '.join(sorted(unknown_keys))}.")

    reserved_names = (
        set(DEFAULT_APPS) | set(DEFAULT_APP_ALIASES) | set(DEFAULT_SITES)
    )
    reserved_names = {_permission_name(name, "permission") for name in reserved_names}
    apps: dict[str, str] = {}
    for raw_name, raw_path in _permission_entries(document, "apps").items():
        name = _permission_name(raw_name, "application")
        if name in reserved_names:
            raise ValidationError(f"'{name}' is already a built-in app, app alias or website name.")
        if name in apps:
            raise ValidationError(f"Duplicate application name '{name}' in {PERMISSIONS_FILENAME}.")
        if not isinstance(raw_path, str):
            raise ValidationError(f"Application '{name}' must have an absolute executable path.")
        executable = Path(raw_path)
        if not executable.is_absolute() or executable.suffix.casefold() != ".exe":
            raise ValidationError(f"Application '{name}' must use an absolute .exe path.")
        if executable.drive.startswith("\\\\"):
            raise ValidationError(f"Application '{name}' must use a local path, not a network share.")
        try:
            executable = executable.resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValidationError(f"Application '{name}' executable is unavailable: {exc}") from exc
        if executable.drive.startswith("\\\\"):
            raise ValidationError(f"Application '{name}' must resolve to a local path, not a network share.")
        if not executable.is_file():
            raise ValidationError(f"Application '{name}' must point to an existing executable file.")
        if executable.name.casefold() in _BLOCKED_EXECUTABLES:
            raise ValidationError(f"Shells and script interpreters such as '{executable.name}' cannot be allowlisted.")
        apps[name] = str(executable)

    sites: dict[str, str] = {}
    for raw_name, raw_url in _permission_entries(document, "sites").items():
        name = _permission_name(raw_name, "website")
        if name in reserved_names or name in apps:
            raise ValidationError(f"'{name}' is already a built-in permission or another custom app.")
        if name in sites:
            raise ValidationError(f"Duplicate website name '{name}' in {PERMISSIONS_FILENAME}.")
        if not isinstance(raw_url, str):
            raise ValidationError(f"Website '{name}' must have an http(s) URL.")
        sites[name] = normalize_web_url(raw_url)

    disabled_apps = _disabled_names(document, "disabled_apps", "application", set(DEFAULT_APPS))
    disabled_sites = _disabled_names(document, "disabled_sites", "website", set(DEFAULT_SITES))
    active_apps = {name: path for name, path in DEFAULT_APPS.items() if name not in disabled_apps}
    active_apps.update(apps)
    active_sites = {name: url for name, url in DEFAULT_SITES.items() if name not in disabled_sites}
    active_sites.update(sites)
    return MappingProxyType(active_apps), MappingProxyType(active_sites)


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
    google_client_id: str | None = None
    google_client_secret: str | None = None
    toggl_api_token: str | None = None
    notion_integration_token: str | None = None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "avite.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def permissions_path(self) -> Path:
        return self.data_dir / PERMISSIONS_FILENAME

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def employment_dir(self) -> Path:
        return self.data_dir / "employment"

    @property
    def employment_documents_dir(self) -> Path:
        return self.employment_dir / "profile" / "documents"

    @classmethod
    def load(cls, data_dir: Path | str | None = None, *, env_file: Path | None = None) -> "Settings":
        env = load_dotenv(env_file if env_file is not None else PROJECT_ROOT / ".env")
        env.update({k: v for k, v in os.environ.items() if k.startswith(_ENV_PREFIX)})

        if data_dir is None:
            data_dir = env.get("AVITE_DATA_DIR") or PROJECT_ROOT / "data"
        data_path = Path(data_dir).expanduser().resolve()
        apps, sites = _load_permissions(data_path / PERMISSIONS_FILENAME)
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
        return cls(data_dir=data_path, log_level=log_level, apps=apps, sites=sites,
                   model=env.get("AVITE_MODEL") or None, model_idle_seconds=idle,
                   model_memory_check=memory_check, semantic_memory="off" if semantic == "off" else "auto",
                   research_contact=(env.get("AVITE_RESEARCH_CONTACT") or "").strip()[:120] or None,
                   google_client_id=(env.get("AVITE_GOOGLE_CLIENT_ID") or "").strip() or None,
                   google_client_secret=(env.get("AVITE_GOOGLE_CLIENT_SECRET") or "").strip() or None,
                   toggl_api_token=(env.get("AVITE_TOGGL_API_TOKEN") or "").strip() or None,
                   notion_integration_token=(env.get("AVITE_NOTION_INTEGRATION_TOKEN") or "").strip() or None)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        for directory in (
            self.employment_documents_dir,
            self.employment_dir / "opportunities",
            self.employment_dir / "saved",
            self.employment_dir / "applications",
        ):
            directory.mkdir(parents=True, exist_ok=True)
