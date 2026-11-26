"""App launcher and website opener, with all side effects faked."""

import pytest

from avite.errors import LaunchError, NotAllowedError, ValidationError
from avite.hands.browser.web import WebsiteOpener
from avite.hands.desktop.launcher import AppLauncher
from avite.config import DEFAULT_APP_ALIASES, DEFAULT_APPS, DEFAULT_SITES


@pytest.fixture
def launcher(fake_system_root, desktop):
    return AppLauncher(DEFAULT_APPS, DEFAULT_APP_ALIASES, fake_system_root, spawner=desktop.spawn, platform="win32")


@pytest.mark.parametrize(
    "name, exe",
    [
        ("notepad", "System32/notepad.exe"),
        ("Notepad", "System32/notepad.exe"),
        ("calculator", "System32/calc.exe"),
        ("calc", "System32/calc.exe"),
        ("file  explorer", "explorer.exe"),
    ],
)
def test_allowlisted_apps_launch_by_absolute_path(launcher, desktop, fake_system_root, name, exe):
    launcher.launch(name)
    assert desktop.spawned == [[str(fake_system_root / exe)]]


@pytest.mark.parametrize(
    "name",
    [
        "cmd", "powershell", "cmd.exe", "regedit", "notepad & calc", "notepad; calc", "notepad.exe /c del",
        r"C:\Windows\System32\cmd.exe", "../../Windows/System32/cmd.exe", "", "explorer.exe C:\\",
    ],
)
def test_non_allowlisted_apps_never_spawn(launcher, desktop, name):
    with pytest.raises(NotAllowedError):
        launcher.launch(name)
    assert desktop.spawned == []


def test_missing_executable_reports_error(launcher, desktop, fake_system_root):
    (fake_system_root / "System32" / "calc.exe").unlink()
    with pytest.raises(LaunchError, match="not found"):
        launcher.launch("calculator")
    assert desktop.spawned == []


def test_spawn_os_error_is_reported(fake_system_root):
    def failing(argv):
        raise PermissionError("access denied")

    launcher = AppLauncher(DEFAULT_APPS, DEFAULT_APP_ALIASES, fake_system_root, spawner=failing, platform="win32")
    with pytest.raises(LaunchError, match="access denied"):
        launcher.launch("notepad")


def test_launch_refused_off_windows(fake_system_root, desktop):
    launcher = AppLauncher(DEFAULT_APPS, DEFAULT_APP_ALIASES, fake_system_root, spawner=desktop.spawn, platform="linux")
    with pytest.raises(LaunchError, match="only supported on Windows"):
        launcher.launch("notepad")
    assert desktop.spawned == []


def test_alias_to_unknown_app_is_ignored(fake_system_root, desktop):
    launcher = AppLauncher(DEFAULT_APPS, {"shell": "cmd"}, fake_system_root, spawner=desktop.spawn, platform="win32")
    with pytest.raises(NotAllowedError):
        launcher.launch("shell")


def test_named_sites_and_urls_open(desktop):
    web = WebsiteOpener(DEFAULT_SITES, opener=desktop.open_url)
    assert web.open_site("YouTube") == "https://www.youtube.com/"
    assert web.open_url("example.com") == "https://example.com/"
    assert desktop.opened == ["https://www.youtube.com/", "https://example.com/"]


@pytest.mark.parametrize("raw", ["javascript:alert(1)", "file:///C:/x", "https://u:p@example.com", "ms-settings:"])
def test_unsafe_urls_never_reach_browser(desktop, raw):
    web = WebsiteOpener(DEFAULT_SITES, opener=desktop.open_url)
    with pytest.raises((NotAllowedError, ValidationError)):
        web.open_url(raw)
    assert desktop.opened == []


def test_unknown_site_name(desktop):
    with pytest.raises(NotAllowedError):
        WebsiteOpener(DEFAULT_SITES, opener=desktop.open_url).open_site("myspace")


def test_no_browser_reports_error(desktop):
    desktop.browser_available = False
    with pytest.raises(LaunchError, match="No web browser"):
        WebsiteOpener(DEFAULT_SITES, opener=desktop.open_url).open_site("youtube")


def test_unsafe_catalog_entry_rejected_at_startup(desktop):
    with pytest.raises(NotAllowedError):
        WebsiteOpener({"evil": "file:///C:/Windows/System32/cmd.exe"}, opener=desktop.open_url)
