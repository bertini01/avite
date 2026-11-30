"""Launch allowlisted Windows applications.

Only names in the allowlist resolve to an executable. The executable is
started by absolute path with an argument list (no shell, no PATH lookup, no
user-supplied arguments), so text like "notepad & del x" cannot inject
anything: it simply is not an allowlisted name.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Sequence

from avite.errors import LaunchError, NotAllowedError

Spawner = Callable[[Sequence[str]], None]


def default_spawner(argv: Sequence[str]) -> None:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(  # noqa: S603 - argv is an allowlisted absolute path, shell=False
        list(argv),
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


class AppLauncher:
    def __init__(
        self,
        apps: Mapping[str, str],
        aliases: Mapping[str, str],
        system_root: Path,
        *,
        spawner: Spawner = default_spawner,
        platform: str = sys.platform,
    ) -> None:
        self.apps = dict(apps)
        self._names = {name: name for name in apps}
        self._names.update({alias: target for alias, target in aliases.items() if target in apps})
        self.system_root = system_root
        self._spawn = spawner
        self._platform = platform

    def names_for(self, canonical: str) -> set[str]:
        return {alias for alias, target in self._names.items() if target == canonical}

    def resolve(self, name: str) -> str | None:
        return self._names.get(" ".join(name.lower().split()))

    def executable_for(self, canonical: str) -> Path:
        configured = Path(self.apps[canonical])
        return configured if configured.is_absolute() else self.system_root / configured

    def launch(self, name: str) -> str:
        canonical = self.resolve(name)
        if canonical is None:
            allowed = ", ".join(sorted(self.apps))
            raise NotAllowedError(f"'{name}' is not an allowlisted application. Allowed: {allowed}.")
        if self._platform != "win32":
            raise LaunchError("Launching desktop applications is only supported on Windows.")
        exe = self.executable_for(canonical)
        if not exe.is_file():
            raise LaunchError(f"{canonical} is allowlisted but was not found at {exe}.")
        try:
            self._spawn([str(exe)])
        except OSError as exc:
            raise LaunchError(f"Could not start {canonical}: {exc}") from exc
        return canonical
