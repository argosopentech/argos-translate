from unittest.mock import Mock

import pytest

from argostranslate import settings, translate


@pytest.fixture
def remote_api(monkeypatch):
    api = Mock(spec=translate.apis.LibreTranslateAPI)
    api.languages.return_value = [
        {"code": "es", "name": "Spanish", "targets": ["es"]},
        {"code": "en", "name": "English", "targets": ["en", "es"]},
        {"code": "fr", "name": "French", "targets": []},
    ]
    api.translate.return_value = "Hola"
    monkeypatch.setattr(
        settings, "model_provider", settings.ModelProvider.LIBRETRANSLATE
    )
    monkeypatch.setattr(translate.apis, "LibreTranslateAPI", lambda: api)
    translate.get_installed_languages.cache_clear()
    yield api
    translate.get_installed_languages.cache_clear()


def test_remote_graph_uses_each_languages_advertised_targets(remote_api):
    languages = translate.get_installed_languages()
    assert [lang.code for lang in languages] == ["en", "fr", "es"]
    assert {
        lang.code: {edge.to_lang.code for edge in lang.translations_from}
        for lang in languages
    } == {"en": {"en", "es"}, "fr": set(), "es": {"es"}}
    assert {
        lang.code: {edge.from_lang.code for edge in lang.translations_to}
        for lang in languages
    } == {"en": {"en"}, "fr": set(), "es": {"en", "es"}}
    for source in languages:
        for edge in source.translations_from:
            assert edge in edge.to_lang.translations_to
    assert translate.get_installed_languages() is languages
    remote_api.languages.assert_called_once()


@pytest.mark.parametrize("source,target", [("es", "en"), ("fr", "es"), ("fr", "fr")])
def test_remote_unsupported_route_does_not_send_translation(remote_api, source, target):
    assert translate.get_translation_from_codes(source, target) is None
    with pytest.raises(AttributeError, match="No translation route"):
        translate.translate("Hello", source, target)
    remote_api.translate.assert_not_called()


def test_remote_advertised_route_still_translates(remote_api):
    assert translate.translate("Hello", "en", "es") == "Hola"
    remote_api.translate.assert_called_once_with("Hello", "en", "es")


def test_remote_legacy_server_without_targets_keeps_all_routes(remote_api):
    remote_api.languages.return_value = [
        {"code": "en", "name": "English"},
        {"code": "es", "name": "Spanish"},
    ]
    languages = translate.get_installed_languages()
    assert all(len(lang.translations_from) == 2 for lang in languages)
    assert all(len(lang.translations_to) == 2 for lang in languages)


def test_remote_targets_fallback_applies_per_language(remote_api):
    remote_api.languages.return_value = [
        {"code": "en", "name": "English", "targets": ["es", "unknown"]},
        {"code": "es", "name": "Spanish"},
    ]
    languages = translate.get_installed_languages()
    assert {lang.code for lang in languages} == {"en", "es"}
    assert translate.get_translation_from_codes("en", "en") is None
    assert translate.get_translation_from_codes("en", "es") is not None
    assert translate.get_translation_from_codes("es", "en") is not None
    assert translate.get_translation_from_codes("es", "es") is not None
