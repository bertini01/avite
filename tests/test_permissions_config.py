from __future__ import annotations

import dataclasses
import json

import pytest

from avite.config import DEFAULT_APPS, DEFAULT_SITES, PERMISSIONS_FILENAME, Settings
from avite.core.commands import Origin
from avite.core.lifecycle import build_app
from avite.errors import AviteError, ValidationError


def _write_permissions(data_dir, document):
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / PERMISSIONS_FILENAME
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _load(data_dir, tmp_path):
    return Settings.load(data_dir, env_file=tmp_path / "missing.env")


def test_permissions_overlay_adds_entries_and_can_disable_defaults(tmp_path):
    app_path = tmp_path / "Editor.exe"
    app_path.write_bytes(b"MZ")
    data_dir = tmp_path / "data"
    _write_permissions(data_dir, {
        "apps": {"Visual Studio Code": str(app_path)},
        "sites": {"Python docs": "https://docs.python.org/3/"},
        "disabled_apps": ["calculator"],
        "disabled_sites": ["youtube"],
    })

    settings = _load(data_dir, tmp_path)

    assert settings.apps["visual studio code"] == str(app_path.resolve())
    assert "calculator" not in settings.apps and "notepad" in settings.apps
    assert settings.sites["python docs"] == "https://docs.python.org/3/"
    assert "youtube" not in settings.sites and "gmail" in settings.sites


def test_user_added_apps_and_sites_work_but_are_not_granted_to_the_model(
    tmp_path, fake_system_root, desktop,
):
    app_path = tmp_path / "Editor.exe"
    app_path.write_bytes(b"MZ")
    data_dir = tmp_path / "data"
    _write_permissions(data_dir, {
        "apps": {"editor": str(app_path)},
        "sites": {"python docs": "https://docs.python.org/"},
    })
    settings = dataclasses.replace(_load(data_dir, tmp_path), system_root=fake_system_root)
    app = build_app(
        settings, spawner=desktop.spawn, url_opener=desktop.open_url,
        confirm=desktop.confirm, platform="win32", protocol_apps=desktop.protocol_apps(),
    )
    try:
        assert app.assistant.handle("open editor").ok
        assert desktop.spawned == [[str(app_path.resolve())]]
        assert app.assistant.handle("open python docs").ok
        assert desktop.opened == ["https://docs.python.org/"]

        model_policy = app.dispatcher.policy
        assert not model_policy.evaluate(app.dispatcher.router.parse("open editor"), Origin.MODEL).allowed
        assert not model_policy.evaluate(app.dispatcher.router.parse("open python docs"), Origin.MODEL).allowed
        assert model_policy.evaluate(app.dispatcher.router.parse("open notepad"), Origin.MODEL).allowed
        assert model_policy.evaluate(app.dispatcher.router.parse("open youtube"), Origin.MODEL).allowed
    finally:
        app.close()


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"apps": {"editor": "relative.exe"}}, "absolute .exe path"),
        ({"apps": {"editor": "\\\\server\\share\\Editor.exe"}}, "local path"),
        ({"apps": {"notepad": "C:\\not-used.exe"}}, "already a built-in"),
        ({"disabled_apps": ["unknown"]}, "unknown application"),
        ({"disabled_sites": ["unknown"]}, "unknown website"),
        ({"extra": True}, "Unknown key"),
    ],
)
def test_invalid_permission_entries_fail_closed(tmp_path, document, message):
    data_dir = tmp_path / "data"
    _write_permissions(data_dir, document)

    with pytest.raises(ValidationError, match=message):
        _load(data_dir, tmp_path)


def test_shell_paths_and_unsafe_website_schemes_are_rejected(tmp_path):
    shell = tmp_path / "powershell.exe"
    shell.write_bytes(b"MZ")
    data_dir = tmp_path / "data"
    _write_permissions(data_dir, {"apps": {"shell": str(shell)}})
    with pytest.raises(ValidationError, match="cannot be allowlisted"):
        _load(data_dir, tmp_path)

    _write_permissions(data_dir, {"sites": {"unsafe": "javascript:alert(1)"}})
    with pytest.raises(AviteError, match="Only http"):
        _load(data_dir, tmp_path)


def test_invalid_executable_path_fails_as_a_user_error(tmp_path):
    data_dir = tmp_path / "data"
    _write_permissions(data_dir, {"apps": {"bad path": "C:\\bad\u0000.exe"}})
    with pytest.raises(ValidationError, match="executable is unavailable"):
        _load(data_dir, tmp_path)


def test_permission_file_rejects_duplicate_json_keys_and_normalized_names(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    path = data_dir / PERMISSIONS_FILENAME
    path.write_text('{"apps": {}, "apps": {}}', encoding="utf-8")
    with pytest.raises(ValidationError, match="duplicate JSON key"):
        _load(data_dir, tmp_path)

    executable = tmp_path / "Editor.exe"
    executable.write_bytes(b"MZ")
    _write_permissions(data_dir, {"apps": {"Editor": str(executable), " editor ": str(executable)}})
    with pytest.raises(ValidationError, match="Duplicate application"):
        _load(data_dir, tmp_path)


def test_missing_permissions_file_preserves_builtin_allowlists(tmp_path):
    settings = _load(tmp_path / "data", tmp_path)
    assert dict(settings.apps) == dict(DEFAULT_APPS)
    assert dict(settings.sites) == dict(DEFAULT_SITES)
