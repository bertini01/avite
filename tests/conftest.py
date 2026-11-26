from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from avite.config import Settings
from avite.core.lifecycle import Avite, build_app


@dataclass
class FakeDesktop:
    """Records launches and URL opens instead of performing them."""

    spawned: list[list[str]] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)
    browser_available: bool = True
    confirm_answers: list[bool] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    installed_protocol_apps: set[str] = field(default_factory=set)  # e.g. {"whatsapp:"}
    protocol_launches: list[str] = field(default_factory=list)

    def protocol_apps(self):
        from avite.hands.desktop.protocol_apps import ProtocolApps

        return ProtocolApps(detector=lambda uri: uri in self.installed_protocol_apps,
                            opener=self.protocol_launches.append)

    def spawn(self, argv):
        self.spawned.append(list(argv))

    def open_url(self, url: str) -> bool:
        if self.browser_available:
            self.opened.append(url)
        return self.browser_available

    def confirm(self, prompt: str) -> bool:
        self.prompts.append(prompt)
        return self.confirm_answers.pop(0) if self.confirm_answers else False


@pytest.fixture
def fake_system_root(tmp_path: Path) -> Path:
    """A fake %SystemRoot% containing the allowlisted executables."""
    root = tmp_path / "Windows"
    (root / "System32").mkdir(parents=True)
    for rel in ("System32/notepad.exe", "System32/calc.exe", "explorer.exe"):
        (root / rel).write_bytes(b"MZ")
    return root


@pytest.fixture
def settings(tmp_path: Path, fake_system_root: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", system_root=fake_system_root)


@pytest.fixture
def desktop() -> FakeDesktop:
    return FakeDesktop()


@pytest.fixture
def make_app(settings: Settings, desktop: FakeDesktop):
    apps: list[Avite] = []

    def factory(s: Settings | None = None) -> Avite:
        app = build_app(
            s or settings, spawner=desktop.spawn, url_opener=desktop.open_url,
            confirm=desktop.confirm, platform="win32", protocol_apps=desktop.protocol_apps(),
        )
        apps.append(app)
        return app

    yield factory
    for app in apps:
        app.close()


@pytest.fixture
def app(make_app) -> Avite:
    return make_app()
