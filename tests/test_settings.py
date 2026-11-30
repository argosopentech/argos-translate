import json
import os
import stat

import pytest

from argostranslate import settings


@pytest.mark.parametrize("failure", ["serialization", "write", "replace"])
def test_failed_setting_update_preserves_existing_file(tmp_path, monkeypatch, failure):
    path = tmp_path / "settings.json"
    original = '{"ARGOS_DEVICE_TYPE": "cpu", "custom": "existing"}\n'
    path.write_text(original)
    monkeypatch.setattr(settings, "settings_file", path)
    value = object() if failure == "serialization" else "cuda"

    if failure == "write":

        def fail_dump(value, stream, **kwargs):
            stream.write('{"partial": ')
            raise OSError("simulated write failure")

        monkeypatch.setattr(settings.json, "dump", fail_dump)
    elif failure == "replace":

        def fail_replace(*args):
            raise OSError("simulated replacement failure")

        monkeypatch.setattr(settings.os, "replace", fail_replace)

    with pytest.raises(TypeError if failure == "serialization" else OSError):
        settings.set_setting("ARGOS_DEVICE_TYPE", value)

    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("existing", [False, True])
def test_setting_update_publishes_complete_json(tmp_path, monkeypatch, existing):
    path = tmp_path / "settings.json"
    before = {"custom": "keep me"} if existing else {}
    if existing:
        path.write_text(json.dumps(before))
    monkeypatch.setattr(settings, "settings_file", path)
    dump = json.dump
    observations = []

    def observe_dump(value, stream, **kwargs):
        stream.write(" ")
        stream.flush()
        observations.append(settings.load_settings_dict())
        return dump(value, stream, **kwargs)

    monkeypatch.setattr(settings.json, "dump", observe_dump)
    settings.set_setting("custom", "新的设置")

    assert observations == [before]
    assert settings.load_settings_dict() == {**before, "custom": "新的设置"}
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlinks")
def test_setting_update_preserves_file_permissions_and_symlink(tmp_path, monkeypatch):
    target = tmp_path / "actual.json"
    target.write_text('{"existing": true}')
    target.chmod(0o640)
    link = tmp_path / "settings.json"
    link.symlink_to(target)
    monkeypatch.setattr(settings, "settings_file", link)

    settings.set_setting("added", 42)

    assert link.is_symlink()
    assert json.loads(target.read_text()) == {"existing": True, "added": 42}
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert set(tmp_path.iterdir()) == {target, link}
