import json
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from argostranslate import apis, settings, translate


@pytest.mark.parametrize("api_key", [None, "test-api-key", "test+key&with=spaces "])
def test_remote_provider_sends_configured_key(api_key, monkeypatch):
    monkeypatch.setattr(
        settings, "model_provider", settings.ModelProvider.LIBRETRANSLATE
    )
    monkeypatch.setattr(settings, "libretranslate_api_key", api_key)
    requests = []

    def urlopen(request):
        params = parse_qs(request.data.decode("utf-8"))
        expected_key = [api_key] if api_key is not None else None
        if params.get("api_key") != expected_key:
            raise HTTPError(request.full_url, 401, "API key required", {}, None)
        endpoint = urlsplit(request.full_url).path
        requests.append((endpoint, params))
        if endpoint == "/languages":
            result = [
                {"code": "en", "name": "English"},
                {"code": "es", "name": "Spanish"},
            ]
        else:
            assert endpoint == "/translate"
            assert params["q"] == ["Hello & goodbye"]
            assert params["source"] == ["en"]
            assert params["target"] == ["es"]
            result = {"translatedText": "Hola y adiós"}
        return BytesIO(json.dumps(result).encode("utf-8"))

    monkeypatch.setattr(apis.request, "urlopen", urlopen)
    translate.get_installed_languages.cache_clear()
    try:
        assert translate.translate("Hello & goodbye", "en", "es") == "Hola y adiós"
        assert [endpoint for endpoint, _ in requests] == ["/languages", "/translate"]
    finally:
        translate.get_installed_languages.cache_clear()
