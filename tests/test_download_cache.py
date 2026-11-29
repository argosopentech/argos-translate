import builtins
import errno
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from argostranslate import package, settings


@pytest.fixture
def download_case(tmp_path, monkeypatch):
    metadata = {
        "package_version": "1.0",
        "argos_version": "1.9",
        "from_code": "en",
        "from_name": "English",
        "to_code": "es",
        "to_name": "Spanish",
        "links": ["https://example.invalid/en-es.argosmodel"],
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("en_es/metadata.json", json.dumps(metadata))
        archive.writestr("en_es/model/weights.bin", b"complete model data" * 100)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    installed = tmp_path / "packages"
    installed.mkdir()
    monkeypatch.setattr(settings, "downloads_dir", downloads)
    monkeypatch.setattr(settings, "package_data_dir", installed)
    monkeypatch.setattr(settings, "package_dirs", [installed])
    fetch = Mock(return_value=data.getvalue())
    monkeypatch.setattr(package.networking, "get_from", fetch)
    return package.AvailablePackage(metadata), downloads, installed, fetch


def wrap_download_writers(monkeypatch, directory, wrapper):
    """Inject a write/close failure around real files, including tempfile's opener."""
    for module in (builtins, io):
        original_open = module.open

        def open_file(file, mode="r", *args, _open=original_open, **kwargs):
            stream = _open(file, mode, *args, **kwargs)
            if "w" in mode and isinstance(file, (str, Path)):
                path = Path(file)
                if path == directory or path.parent == directory:
                    return wrapper(stream)
            return stream

        monkeypatch.setattr(module, "open", open_file)


class InterruptedWriter:
    def __init__(self, stream, failure):
        self.stream = stream
        self.failure = failure

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def write(self, data):
        if self.failure == "write":
            self.stream.write(data[: len(data) // 2])
            self.stream.flush()
            raise OSError(errno.ENOSPC, "injected partial write")
        return self.stream.write(data)

    def close(self):
        was_open = not self.stream.closed
        self.stream.close()
        if self.failure == "close" and was_open:
            raise OSError(errno.EIO, "injected close failure")


@pytest.mark.parametrize("failure", ["write", "close"])
def test_failed_download_write_does_not_poison_retry(
    download_case, monkeypatch, failure
):
    available, downloads, installed, fetch = download_case
    with monkeypatch.context() as patch:
        wrap_download_writers(
            patch, downloads, lambda stream: InterruptedWriter(stream, failure)
        )
        with pytest.raises(OSError, match="injected"):
            available.download()

    assert list(downloads.iterdir()) == []
    path = available.download()
    assert path.read_bytes() == fetch.return_value
    assert fetch.call_count == 2
    package.install_from_path(path)
    assert package.get_installed_packages()[0].to_code == "es"
    assert (
        installed / "en_es/model/weights.bin"
    ).read_bytes() == b"complete model data" * 100


def test_download_cache_is_not_visible_during_write(download_case, monkeypatch):
    available, downloads, _, fetch = download_case
    visible_during_write = []

    class ObservedWriter(InterruptedWriter):
        def write(self, data):
            halfway = len(data) // 2
            self.stream.write(data[:halfway])
            self.stream.flush()
            visible_during_write.extend(downloads.glob("*.argosmodel"))
            self.stream.write(data[halfway:])
            return len(data)

    wrap_download_writers(
        monkeypatch, downloads, lambda stream: ObservedWriter(stream, None)
    )
    path = available.download()
    assert visible_during_write == []
    assert path.read_bytes() == fetch.return_value
    assert list(downloads.iterdir()) == [path]


def test_failed_cache_publication_can_be_retried(download_case, monkeypatch):
    available, downloads, _, fetch = download_case
    original_replace = Path.replace

    def fail_publication(source, target):
        if source.parent == downloads:
            raise OSError(errno.EACCES, "injected publication failure")
        return original_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_publication)
        with pytest.raises(OSError, match="publication failure"):
            available.download()
    assert list(downloads.iterdir()) == []
    assert available.download().read_bytes() == fetch.return_value
    assert fetch.call_count == 2


def test_completed_download_is_reused(download_case):
    available, downloads, _, fetch = download_case
    first = available.download()
    assert available.download() == first
    assert first.read_bytes() == fetch.return_value
    assert list(downloads.iterdir()) == [first]
    fetch.assert_called_once_with(available.links)


def test_network_failure_leaves_no_download(download_case):
    available, downloads, _, fetch = download_case
    fetch.return_value = None
    with pytest.raises(Exception, match="Download failed"):
        available.download()
    assert list(downloads.iterdir()) == []
