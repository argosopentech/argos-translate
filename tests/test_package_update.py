import json
import zipfile
from pathlib import Path

import pytest

from argostranslate import package, settings, translate


def write_model_archive(path, directory, version, **metadata):
    metadata = {
        "from_code": "en",
        "from_name": "English",
        "to_code": "es",
        "to_name": "Spanish",
        "package_version": version,
        "argos_version": "1.0",
        **metadata,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{directory}/metadata.json", json.dumps(metadata))
        archive.writestr(f"{directory}/model/weights.bin", f"weights {version}")
    return metadata


@pytest.fixture
def installed_model(tmp_path, monkeypatch):
    packages = tmp_path / "packages"
    packages.mkdir()
    monkeypatch.setattr(settings, "package_data_dir", packages)
    monkeypatch.setattr(settings, "package_dirs", [packages])
    monkeypatch.setattr(settings, "chunk_type", settings.ChunkType.NONE)
    old_archive = tmp_path / "old.argosmodel"
    metadata = write_model_archive(old_archive, "en_es", "1.0")
    package.install_from_path(old_archive)
    old = package.get_installed_packages()[0]
    languages = translate.get_installed_languages()
    available = package.AvailablePackage({**metadata, "package_version": "2.0"})
    replacement = tmp_path / "new.argosmodel"
    monkeypatch.setattr(package, "get_available_packages", lambda: [available])
    monkeypatch.setattr(available, "download", lambda: replacement)
    yield old, replacement, languages
    translate.get_installed_languages.cache_clear()


def assert_old_model_retained(old, languages):
    installed = package.get_installed_packages()
    assert len(installed) == 1
    assert installed[0].package_version == "1.0"
    assert installed[0].package_path == old.package_path
    assert (old.package_path / "model/weights.bin").read_bytes() == b"weights 1.0"
    assert translate.get_installed_languages() is languages
    assert not list(settings.package_data_dir.glob("argos-update-*"))


@pytest.mark.parametrize("failure", ["not_zip", "crc", "metadata", "wrong_model"])
def test_failed_update_keeps_installed_model(installed_model, failure):
    old, replacement, languages = installed_model
    if failure == "not_zip":
        replacement.write_bytes(b"<html>Model download unavailable</html>")
    elif failure == "crc":
        write_model_archive(replacement, "en_es", "2.0")
        replacement.write_bytes(
            replacement.read_bytes().replace(b"weights 2.0", b"damaged 2.0")
        )
    elif failure == "metadata":
        with zipfile.ZipFile(replacement, "w") as archive:
            archive.writestr("en_es/metadata.json", "{unfinished")
    else:
        write_model_archive(replacement, "en_es", "2.0", to_code="fr")

    with pytest.raises(Exception):
        old.update()
    assert_old_model_retained(old, languages)


@pytest.mark.parametrize("replacement_directory", ["en_es", "en_es-2.0"])
def test_update_extract_failure_keeps_installed_model(
    installed_model, monkeypatch, replacement_directory
):
    old, replacement, languages = installed_model
    write_model_archive(replacement, replacement_directory, "2.0")
    extractall = zipfile.ZipFile.extractall

    def fail_after_extraction(archive, *args, **kwargs):
        extractall(archive, *args, **kwargs)
        raise OSError("simulated full disk")

    monkeypatch.setattr(zipfile.ZipFile, "extractall", fail_after_extraction)
    with pytest.raises(OSError, match="full disk"):
        old.update()
    assert_old_model_retained(old, languages)


@pytest.mark.parametrize("replacement_directory", ["en_es", "en_es-2.0"])
def test_update_publish_failure_restores_installed_model(
    installed_model, monkeypatch, replacement_directory
):
    old, replacement, languages = installed_model
    write_model_archive(replacement, replacement_directory, "2.0")
    destination = settings.package_data_dir / replacement_directory
    rename = Path.rename

    def fail_new_model_publish(source, target):
        metadata = source / "metadata.json"
        if Path(target) == destination and metadata.exists():
            if json.loads(metadata.read_text())["package_version"] == "2.0":
                raise OSError("simulated publish failure")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail_new_model_publish)
    with pytest.raises(OSError, match="publish failure"):
        old.update()
    assert_old_model_retained(old, languages)


@pytest.mark.parametrize("replacement_directory", ["en_es", "en_es-2.0"])
def test_update_publishes_complete_model_and_invalidates_graph(
    installed_model, replacement_directory
):
    old, replacement, languages = installed_model
    write_model_archive(replacement, replacement_directory, "2.0")

    old.update()

    installed = package.get_installed_packages()
    assert len(installed) == 1
    assert installed[0].package_version == "2.0"
    assert (
        installed[0].package_path == settings.package_data_dir / replacement_directory
    )
    assert (
        installed[0].package_path / "model/weights.bin"
    ).read_bytes() == b"weights 2.0"
    refreshed = translate.get_installed_languages()
    assert refreshed is not languages
    en = next(lang for lang in refreshed if lang.code == "en")
    es = next(lang for lang in refreshed if lang.code == "es")
    assert (
        en.get_translation(es).underlying.pkg.package_path == installed[0].package_path
    )
    assert not list(settings.package_data_dir.glob("argos-update-*"))


@pytest.mark.parametrize("replacement_directory", ["en_es", "en_es-2.0"])
def test_failed_rollback_retains_backup_for_recovery(
    installed_model, monkeypatch, replacement_directory
):
    old, replacement, _ = installed_model
    write_model_archive(replacement, replacement_directory, "2.0")
    rename = Path.rename

    def fail_after_old_model_is_moved(source, target):
        if source == old.package_path:
            return rename(source, target)
        raise OSError("simulated read-only filesystem")

    monkeypatch.setattr(Path, "rename", fail_after_old_model_is_moved)
    with pytest.raises(RuntimeError, match="retained at") as exc:
        old.update()

    backups = list(old.package_path.parent.glob("argos-update-previous-*"))
    assert len(backups) == 1
    assert str(backups[0]) in str(exc.value)
    assert package.Package(backups[0]).package_version == "1.0"
    assert (backups[0] / "model/weights.bin").read_bytes() == b"weights 1.0"
    assert translate.get_installed_languages.cache_info().currsize == 0
    assert package.get_installed_packages()[0].package_path == backups[0]


def test_update_does_not_overwrite_another_installed_directory(installed_model):
    old, replacement, languages = installed_model
    occupied = settings.package_data_dir / "another_model"
    occupied.mkdir()
    marker = occupied / "keep.txt"
    marker.write_text("unrelated model")
    write_model_archive(replacement, occupied.name, "2.0")
    with pytest.raises(FileExistsError, match="already exists"):
        old.update()
    assert marker.read_text() == "unrelated model"
    marker.unlink()
    occupied.rmdir()
    assert_old_model_retained(old, languages)


@pytest.mark.parametrize(
    "version,to_code", [("0.9", "es"), ("1.0", "es"), ("2.0", "fr")]
)
def test_update_without_newer_matching_model_keeps_graph(
    installed_model, monkeypatch, version, to_code
):
    old, _, languages = installed_model
    available = package.AvailablePackage(
        {"from_code": "en", "to_code": to_code, "package_version": version}
    )
    monkeypatch.setattr(package, "get_available_packages", lambda: [available])
    old.update()
    assert_old_model_retained(old, languages)


@pytest.mark.parametrize("additional_package_directory", [False, True])
def test_update_keeps_renames_on_each_package_filesystem(
    installed_model, monkeypatch, tmp_path, additional_package_directory
):
    import errno

    old, replacement, _ = installed_model
    install_root = settings.package_data_dir
    roots = [install_root]
    if additional_package_directory:
        legacy_root = tmp_path / "legacy-packages"
        legacy_root.mkdir()
        old.package_path.rename(legacy_root / old.package_path.name)
        old = package.Package(legacy_root / old.package_path.name)
        roots.append(legacy_root)
        monkeypatch.setattr(settings, "package_dirs", roots)
    translate.get_installed_languages.cache_clear()
    translate.get_installed_languages()
    write_model_archive(replacement, "en_es", "2.0")
    rename = Path.rename

    # Simulate each configured directory being a separate mount, including its
    # boundary with its parent. The actual archive and filesystem operations run.
    def filesystem(path):
        return next((root for root in roots if path.is_relative_to(root)), None)

    def rename_with_mount_boundaries(source, target):
        if filesystem(source) != filesystem(Path(target)):
            raise OSError(errno.EXDEV, "simulated cross-device rename")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", rename_with_mount_boundaries)
    old.update()
    installed = package.get_installed_packages()
    assert len(installed) == 1
    assert installed[0].package_path == install_root / "en_es"
    assert installed[0].package_version == "2.0"
    assert (
        installed[0].package_path / "model/weights.bin"
    ).read_bytes() == b"weights 2.0"
    assert all(not list(root.glob("argos-update-*")) for root in roots)
