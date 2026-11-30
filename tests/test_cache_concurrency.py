"""Model-free regression tests for cache publication and lazy initialization."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier, Event, current_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from argostranslate import apply_bpe, package, sbd, settings, tokenizer, translate


class ObservedLock:
    """Let tests wait for lock attempts without relying on sleeps."""

    def __init__(self, lock):
        self.lock = lock
        self.attempts = Queue()

    def __enter__(self):
        self.attempts.put(True)
        return self.lock.__enter__()

    def __exit__(self, *args):
        return self.lock.__exit__(*args)


@pytest.mark.parametrize(
    "kind", ["translator", "sentencepiece", "minisbd", "stanza", "bpe"]
)
def test_concurrent_first_use_loads_once(kind, tmp_path, monkeypatch):
    started, release = Event(), Event()
    model = object()

    def construct(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return model

    constructor = Mock(side_effect=construct)
    pkg = SimpleNamespace(package_path=tmp_path, from_code="en")
    if kind == "translator":
        monkeypatch.setattr(settings, "chunk_type", settings.ChunkType.NONE)
        obj = translate.PackageTranslation(None, None, pkg)
        monkeypatch.setattr(translate.ctranslate2, "Translator", constructor)
        monkeypatch.setattr(
            translate,
            "apply_packaged_translation",
            lambda *args: [translate.Hypothesis("ok", 0)],
        )
        invoke = lambda: obj.hypotheses("text", 1)
        loaded = lambda: obj.translator
    elif kind == "sentencepiece":
        obj = tokenizer.SentencePieceTokenizer(tmp_path / "model")
        monkeypatch.setattr(tokenizer.spm, "SentencePieceProcessor", constructor)
        invoke, loaded = obj.lazy_processor, lambda: obj.processor
    elif kind == "minisbd":
        monkeypatch.setattr(sbd.minisbd_models, "list_models", lambda: ["en"])
        obj = sbd.MiniSBDSentencizer(pkg)
        monkeypatch.setattr(sbd, "SBDetect", constructor)
        invoke, loaded = obj.lazy_detector, lambda: obj.detector
    elif kind == "stanza":
        obj = sbd.StanzaSentencizer(pkg)
        monkeypatch.setattr(sbd, "stanza", SimpleNamespace(Pipeline=constructor))
        invoke, loaded = obj.lazy_pipeline, lambda: obj.stanza_pipeline
    else:
        model_path = tmp_path / "bpe.model"
        model_path.write_text("#version: 0.2\na b\n")
        obj = tokenizer.BPETokenizer(model_path, "en", "es")
        monkeypatch.setattr(apply_bpe, "BPE", constructor)
        invoke, loaded = obj.lazy_load, lambda: obj.bpe_source

    lock = ObservedLock(obj._init_lock)
    obj._init_lock = lock
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(invoke)
        try:
            assert started.wait(5)
            lock.attempts.get(timeout=5)
            second = pool.submit(invoke)
            lock.attempts.get(timeout=5)
            assert not second.done()
            if kind == "bpe":
                assert obj.tokenizer is None
                assert obj.normalizer is None
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert constructor.call_count == 1
    assert loaded() is model
    invoke()
    assert constructor.call_count == 1
    assert lock.attempts.empty(), "Warm use should not acquire the initialization lock"


def test_bpe_failed_initialization_can_retry(tmp_path, monkeypatch):
    path = tmp_path / "bpe.model"
    path.write_text("#version: 0.2\na b\n")
    obj = tokenizer.BPETokenizer(path, "en", "es")
    real_bpe = apply_bpe.BPE
    with path.open() as model_file:
        model = real_bpe(model_file)
    constructor = Mock(side_effect=[RuntimeError("load failed"), model])
    monkeypatch.setattr(apply_bpe, "BPE", constructor)
    with pytest.raises(RuntimeError, match="load failed"):
        obj.encode("hello")
    assert obj.tokenizer is None
    assert obj.detokenizer is None
    assert obj.normalizer is None
    assert obj.bpe_source is None
    assert obj.decode(obj.encode("hello")) == "hello"
    assert constructor.call_count == 2


def test_translation_inference_remains_concurrent(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "chunk_type", settings.ChunkType.NONE)
    obj = translate.PackageTranslation(
        None, None, SimpleNamespace(package_path=tmp_path)
    )
    monkeypatch.setattr(
        translate.ctranslate2, "Translator", Mock(return_value=object())
    )
    barrier = Barrier(2)

    def infer(*args):
        barrier.wait(timeout=5)
        return [translate.Hypothesis("ok", 0)]

    monkeypatch.setattr(translate, "apply_packaged_translation", infer)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: obj.translate("text"), range(2)))
    assert results == ["ok", "ok"]
    assert translate.ctranslate2.Translator.call_count == 1


@pytest.mark.parametrize("change", ["uninstall", "clear"])
def test_graph_publication_cannot_race_invalidation(change, tmp_path, monkeypatch):
    started, release = Event(), Event()
    pkg = SimpleNamespace(
        from_code="en",
        to_code="es",
        from_name="English",
        to_name="Spanish",
        type="translate",
        package_path=tmp_path / "model",
    )
    pkg.package_path.mkdir()
    monkeypatch.setattr(settings, "model_provider", settings.ModelProvider.OPENNMT)
    monkeypatch.setattr(
        package,
        "get_installed_packages",
        lambda: [pkg] if pkg.package_path.exists() else [],
    )

    def construct(source, target, pkg):
        started.set()
        assert release.wait(5)
        return SimpleNamespace(from_lang=source, to_lang=target)

    monkeypatch.setattr(translate, "PackageTranslation", construct)
    translate.get_installed_languages.cache_clear()
    lock = ObservedLock(package.package_lock)
    monkeypatch.setattr(package, "package_lock", lock)
    try:
        with ThreadPoolExecutor(2) as pool:
            building = pool.submit(translate.get_installed_languages)
            try:
                assert started.wait(5)
                lock.attempts.get(timeout=5)
                action = (
                    (lambda: package.uninstall(pkg))
                    if change == "uninstall"
                    else translate.get_installed_languages.cache_clear
                )
                changing = pool.submit(action)
                lock.attempts.get(timeout=5)
                assert not changing.done()
            finally:
                release.set()
            assert len(building.result(timeout=5)) == 2
            changing.result(timeout=5)
        assert translate.get_installed_languages.cache_info().currsize == 0
        if change == "uninstall":
            assert translate.get_installed_languages() == []
    finally:
        translate.get_installed_languages.cache_clear()


def test_concurrent_graph_lookups_share_one_build(monkeypatch):
    started, release = Event(), Event()

    def read_packages():
        started.set()
        assert release.wait(5)
        return []

    reader = Mock(side_effect=read_packages)
    monkeypatch.setattr(package, "get_installed_packages", reader)
    monkeypatch.setattr(settings, "model_provider", settings.ModelProvider.OPENNMT)
    translate.get_installed_languages.cache_clear()
    lock = ObservedLock(package.package_lock)
    monkeypatch.setattr(package, "package_lock", lock)
    try:
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(translate.get_installed_languages)
            try:
                assert started.wait(5)
                lock.attempts.get(timeout=5)
                second = pool.submit(translate.get_installed_languages)
                lock.attempts.get(timeout=5)
                assert not second.done()
            finally:
                release.set()
            assert first.result(timeout=5) is second.result(timeout=5)
        assert reader.call_count == 1
    finally:
        translate.get_installed_languages.cache_clear()


@pytest.fixture
def install_case(tmp_path, monkeypatch):
    import io
    import json
    import zipfile

    downloads = tmp_path / "downloads"
    installed = tmp_path / "installed"
    downloads.mkdir()
    installed.mkdir()
    monkeypatch.setattr(settings, "downloads_dir", downloads)
    monkeypatch.setattr(settings, "package_data_dir", installed)
    monkeypatch.setattr(settings, "package_dirs", [installed])
    metadata = {
        "package_version": "1.0",
        "argos_version": "1.9",
        "from_code": "en",
        "to_code": "es",
        "links": ["https://example.invalid/model"],
    }

    def model_data(model_metadata):
        data = io.BytesIO()
        root = f"{model_metadata['from_code']}_{model_metadata['to_code']}"
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(f"{root}/metadata.json", json.dumps(model_metadata))
            archive.writestr(f"{root}/model/weights.bin", b"model contents")
        return data.getvalue()

    fetch = Mock(return_value=model_data(metadata))
    monkeypatch.setattr(package.networking, "get_from", fetch)
    return metadata, downloads, installed, fetch, model_data


def test_concurrent_installers_keep_download_until_consumed(install_case, monkeypatch):
    metadata, downloads, installed, _, _ = install_case
    package.AvailablePackage(metadata).download()
    first_started, second_started, first_finished = Event(), Event(), Event()
    second_downloaded = Event()
    original_download = package.AvailablePackage.download
    original_install = package.install_from_path
    first_thread = None

    def observe_download(self):
        path = original_download(self)
        if current_thread() is not first_thread:
            second_downloaded.set()
        return path

    def schedule_install(path):
        if current_thread() is first_thread:
            first_started.set()
            assert second_started.wait(5)
            # Reproduce a second caller waiting to open the shared archive.
            # A serialized installer instead waits before downloading it.
            second_downloaded.wait(0.2)
        else:
            assert first_finished.wait(5)
        original_install(path)

    def install_first():
        nonlocal first_thread
        first_thread = current_thread()
        try:
            package.AvailablePackage(metadata).install()
        finally:
            first_finished.set()

    def install_second():
        second_started.set()
        package.AvailablePackage(dict(metadata)).install()

    monkeypatch.setattr(package.AvailablePackage, "download", observe_download)
    monkeypatch.setattr(package, "install_from_path", schedule_install)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(install_first)
        assert first_started.wait(5)
        second = pool.submit(install_second)
        first.result(timeout=5)
        second.result(timeout=5)
    assert (installed / "en_es/model/weights.bin").read_bytes() == b"model contents"
    assert len(package.get_installed_packages()) == 1
    assert list(downloads.iterdir()) == []


@pytest.mark.parametrize("change", [{"to_code": "fr"}, {"package_version": "2.0"}])
def test_other_model_downloads_remain_concurrent(install_case, monkeypatch, change):
    metadata, _, _, fetch, model_data = install_case
    first_started, release = Event(), Event()
    data = fetch.return_value
    first_thread = None

    def fetch_model(urls):
        if current_thread() is first_thread:
            first_started.set()
            assert release.wait(5)
            return data
        return model_data({**metadata, **change})

    def install_first():
        nonlocal first_thread
        first_thread = current_thread()
        package.AvailablePackage(metadata).install()

    monkeypatch.setattr(package.networking, "get_from", fetch_model)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(install_first)
        try:
            assert first_started.wait(5)
            second = pool.submit(
                package.AvailablePackage({**metadata, **change}).install
            )
            second.result(timeout=5)
            # Slow downloads must also leave the language-graph lock available.
            assert pool.submit(package.get_installed_packages).result(timeout=5)
        finally:
            release.set()
        first.result(timeout=5)


@pytest.mark.parametrize("failure", ["download", "install"])
def test_install_failure_releases_model_for_retry(install_case, monkeypatch, failure):
    metadata, downloads, installed, fetch, _ = install_case
    with monkeypatch.context() as patch:
        if failure == "download":
            fetch.side_effect = RuntimeError("download interrupted")
        else:
            patch.setattr(
                package,
                "install_from_path",
                Mock(side_effect=RuntimeError("installation interrupted")),
            )
        with pytest.raises(RuntimeError, match="interrupted"):
            package.AvailablePackage(metadata).install()
    assert len(list(downloads.iterdir())) == (1 if failure == "install" else 0)
    fetch.side_effect = None
    # Use another thread and another package object to catch a leaked lock.
    with ThreadPoolExecutor(1) as pool:
        pool.submit(package.AvailablePackage(metadata).install).result(timeout=5)
    assert (installed / "en_es/model/weights.bin").read_bytes() == b"model contents"
    assert list(downloads.iterdir()) == []
    assert fetch.call_count == (1 if failure == "install" else 2)
