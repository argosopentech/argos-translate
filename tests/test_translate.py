import pytest
from argostranslate import translate


class TestHypothesis:
    def test_less_than(self):
        test_cases = [
            [("this", 1.0), ("that", 2.0)],
            [("this and that", 5.0), ("another", 56.0)],
            [("im less", 0.2), ("I'm greater", 4.0)],
        ]
        for test_case in test_cases:
            first = translate.Hypothesis(*test_case[0])
            second = translate.Hypothesis(*test_case[1])
            assert first < second

    def test_string(self):
        test_cases = [
            {"input": ("this", 1.0), "output": "('this', 1.0)"},
            {"input": ("a word", 34.0), "output": "('a word', 34.0)"},
        ]
        for test_case in test_cases:
            string = str(translate.Hypothesis(*test_case["input"]))
            assert string == test_case["output"]

    def test_repr(self):
        test_cases = [
            {"input": ("this", 0.2), "output": "('this', 0.2)"},
            {"input": ("another thing", 3.0), "output": "('another thing', 3.0)"},
        ]
        for test_case in test_cases:
            current_repr = translate.Hypothesis(*test_case["input"]).__repr__()
            assert current_repr == test_case["output"]


class TestITranslation:
    def test_translate(self):
        with pytest.raises(NotImplementedError):
            translate.ITranslation().translate("some input")

    def test_hypotheses(self):
        with pytest.raises(NotImplementedError):
            translate.ITranslation().hypotheses("this is some text")

    def test_split_into_paragraphs(self):
        test_cases = [
            {"input": "first\nand second line", "output": ["first", "and second line"]},
            {"input": "this is\n on two lines", "output": ["this is", " on two lines"]},
        ]
        for test_case in test_cases:
            assert (
                translate.ITranslation.split_into_paragraphs(test_case["input"])
                == test_case["output"]
            )

    def test_combine_paragraphs(self):
        test_cases = [
            {
                "input": ["this and that", "along with this"],
                "output": "this and that\nalong with this",
            },
            {
                "input": ["one.", "and two."],
                "output": "one.\nand two.",
            },
        ]
        for test_case in test_cases:
            assert (
                translate.ITranslation.combine_paragraphs(test_case["input"])
                == test_case["output"]
            )

    def test_string(self):
        with pytest.raises(AttributeError):
            str(translate.ITranslation())

        # Add attributes manually
        translation = translate.ITranslation()
        translation.from_lang = "English"
        translation.to_lang = "Spanish"

        assert repr(translation) == "English -> Spanish"


class TestLanguage:
    def test_string(self):
        assert str(translate.Language("es", "Spanish")) == "Spanish"

    def test_get_translation(self):
        # No language test
        to = translate.Language("en", "English")
        assert translate.Language("es", "Spanish").get_translation(to) is None

        es = translate.Language("es", "Spanish")
        en = translate.Language("en", "English")
        en.to_lang = en
        # Add the language as supported (add it to translations_from)
        es.translations_from.append(en)
        assert es.get_translation(en) == en


@pytest.mark.parametrize("text", ["Hello. Another sentence!", "", "First. Second!\nThird?", "\n\n"])
def test_none_chunk_type_translates_whole_paragraphs(text, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from argostranslate import settings

    monkeypatch.setattr(settings, "chunk_type", settings.ChunkType.NONE)
    # Any attempt to initialize an SBD model should fail this test.
    for name in ("MiniSBDSentencizer", "StanzaSentencizer", "SpacySentencizerSmall"):
        monkeypatch.setattr(translate, name, Mock(side_effect=AssertionError("SBD loaded")))
    tokenizer = SimpleNamespace(encode=lambda value: [value], decode=lambda tokens: "".join(tokens))
    pkg = SimpleNamespace(tokenizer=tokenizer, target_prefix="")
    model = Mock()
    model.translate_batch.side_effect = lambda batches, **kwargs: [
        SimpleNamespace(hypotheses=[tokens], scores=[-1.0]) for tokens in batches
    ]
    lang = translate.Language("en", "English")
    translation = translate.PackageTranslation(lang, lang, pkg)
    translation.translator = model

    result = translation.hypotheses(text, 1)

    assert result[0].value == text
    assert result[0].score == -len(text.split("\n"))
    assert [call.args[0] for call in model.translate_batch.call_args_list] == [
        [[paragraph]] for paragraph in text.split("\n")
    ]


@pytest.mark.parametrize("num_hypotheses", [1, 3])
@pytest.mark.parametrize("prefix", ["__es__", ""])
def test_each_sentence_target_prefix_is_removed_before_decoding(prefix, num_hypotheses):
    import copy
    from types import SimpleNamespace
    from unittest.mock import Mock

    model = Mock()
    outputs = [
        SimpleNamespace(
            hypotheses=[
                ([prefix] if prefix else []) + [word, str(i)]
                for i in range(num_hypotheses)
            ],
            scores=[-1.0 - i for i in range(num_hypotheses)],
        )
        for word in ["uno", "dos", "tres"]
    ]
    original = copy.deepcopy(outputs)
    model.translate_batch.return_value = outputs
    pkg = SimpleNamespace(
        tokenizer=SimpleNamespace(
            encode=lambda text: [text], decode=lambda tokens: " ".join(tokens)
        ),
        target_prefix=prefix,
    )
    sentencizer = SimpleNamespace(split_sentences=lambda text: text.split("|"))

    result = translate.apply_packaged_translation(
        pkg, "one|two|three", model, sentencizer, num_hypotheses
    )

    assert [item.value for item in result] == [
        f"uno {i} dos {i} tres {i}" for i in range(num_hypotheses)
    ]
    assert [item.score for item in result] == [
        -3.0 - 3 * i for i in range(num_hypotheses)
    ]
    assert outputs == original
    expected_prefix = [[prefix]] * 3 if prefix else None
    assert model.translate_batch.call_args.kwargs["target_prefix"] == expected_prefix


def test_target_prefix_removal_keeps_subsequent_literal_tokens():
    from types import SimpleNamespace
    from unittest.mock import Mock

    pkg = SimpleNamespace(
        tokenizer=SimpleNamespace(
            encode=lambda text: [text], decode=lambda tokens: " ".join(tokens)
        ),
        target_prefix="__es__",
    )
    model = Mock()
    model.translate_batch.return_value = [
        SimpleNamespace(hypotheses=[["__es__", "__es__", "literal"]], scores=[0])
    ]
    sentencizer = SimpleNamespace(split_sentences=lambda text: [text])

    result = translate.apply_packaged_translation(pkg, "text", model, sentencizer, 1)

    assert result[0].value == "__es__ literal"


@pytest.mark.parametrize(
    "tokens",
    [
        ["espanol", "fin", "es"],
        ["inicio", "es", "fin"],
        [],
    ],
)
def test_target_prefix_removal_requires_a_complete_leading_token(tokens):
    from types import SimpleNamespace
    from unittest.mock import Mock

    pkg = SimpleNamespace(
        tokenizer=SimpleNamespace(
            encode=lambda text: [text], decode=lambda tokens: " ".join(tokens)
        ),
        target_prefix="es",
    )
    model = Mock()
    model.translate_batch.return_value = [
        SimpleNamespace(hypotheses=[tokens], scores=[0])
    ]
    sentencizer = SimpleNamespace(split_sentences=lambda text: [text])

    result = translate.apply_packaged_translation(pkg, "text", model, sentencizer, 1)

    assert result[0].value == " ".join(tokens)


class TestIdentityTranslation:
    def test_hypotheses(self):
        lang = translate.Language("es", "Spanish")
        identity_translation = translate.IdentityTranslation(lang)
        returned = identity_translation.hypotheses("this is some text", 1)
        for single_return in returned:
            assert isinstance(single_return, translate.Hypothesis)
            assert single_return.score == 0
            assert single_return.value == "this is some text"


class TestCompositeTranslation:
    def test_hypotheses(self):
        lang_one = translate.Language("en", "English")
        lang_two = translate.Language("es", "Spanish")

        t1 = translate.IdentityTranslation(lang_one)
        t2 = translate.IdentityTranslation(lang_two)

        composite = translate.CompositeTranslation(t1, t2)
        output = composite.hypotheses("This is some text", 1)
        assert len(output) == 1
        assert isinstance(output[0], translate.Hypothesis)
        assert output[0].score == 0
        assert output[0].value == "This is some text"


class TestCachedTranslation:
    @pytest.mark.parametrize("num_hypotheses", [1, 3])
    def test_reuses_repeated_paragraphs_in_one_request(self, num_hypotheses):
        class CountingTranslation(translate.IdentityTranslation):
            def __init__(self):
                super().__init__(translate.Language("en", "English"))
                self.calls = []

            def hypotheses(self, text, count):
                self.calls.append((text, count))
                return [
                    translate.Hypothesis(text.upper(), -len(text) - i)
                    for i in range(count)
                ]

        underlying = CountingTranslation()
        cached = translate.CachedTranslation(underlying)
        text = "red\nblue\nred\n\nblue\n"
        results = cached.hypotheses(text, num_hypotheses)

        assert underlying.calls == [
            ("red", num_hypotheses),
            ("blue", num_hypotheses),
            ("", num_hypotheses),
        ]
        assert [item.value for item in results] == [text.upper()] * num_hypotheses
        assert [item.score for item in results] == [
            -14 - 6 * i for i in range(num_hypotheses)
        ]

        # Retain the previous-request cache while also caching new paragraphs.
        cached.hypotheses("red\ngreen\ngreen", num_hypotheses)
        assert underlying.calls[-1] == ("green", num_hypotheses)
        assert len(underlying.calls) == 4
        assert set(cached.cache) == {"red", "green"}

        # A changed hypothesis count requires one fresh inference per text.
        cached.hypotheses("green\ngreen", num_hypotheses + 1)
        assert underlying.calls[-1] == ("green", num_hypotheses + 1)
        assert len(underlying.calls) == 5


def test_package_changes_rebuild_models_and_pivot_routes(tmp_path, monkeypatch):
    import json
    import zipfile
    from argostranslate import package, settings

    monkeypatch.setattr(settings, "package_data_dir", tmp_path / "packages")
    settings.package_data_dir.mkdir()
    monkeypatch.setattr(settings, "package_dirs", [settings.package_data_dir])
    monkeypatch.setattr(settings, "model_provider", settings.ModelProvider.OPENNMT)

    class VersionTranslation(translate.ITranslation):
        def __init__(self, source, target, pkg):
            self.from_lang, self.to_lang, self.pkg = source, target, pkg

        def hypotheses(self, text, num_hypotheses=4):
            return [translate.Hypothesis(self.pkg.package_version, 0)
                    for _ in range(num_hypotheses)]

    monkeypatch.setattr(translate, "PackageTranslation", VersionTranslation)

    def install(source, target, version):
        archive = tmp_path / "model.argosmodel"
        with zipfile.ZipFile(archive, "w") as model:
            model.writestr(f"{source}_{target}/metadata.json", json.dumps({
                "from_code": source, "from_name": source,
                "to_code": target, "to_name": target,
                "package_version": version,
            }))
        package.install_from_path(archive)

    translate.get_installed_languages.cache_clear()
    try:
        install("en", "es", "1")
        assert translate.translate("hello", "en", "es") == "1"
        install("en", "es", "2")
        assert translate.translate("hello", "en", "es") == "2"
        install("es", "fr", "1")
        assert translate.get_translation_from_codes("en", "fr") is not None
        languages = translate.get_installed_languages()
        for language in languages:
            for translation in language.translations_from:
                assert translation.from_lang is language
                assert translation.to_lang in languages
        package.uninstall(package.Package(settings.package_data_dir / "es_fr"))
        assert translate.get_language_from_code("fr") is None
        assert [t.to_lang.code for t in translate.get_language_from_code("en").translations_from] == ["es", "en"]
    finally:
        translate.get_installed_languages.cache_clear()


@pytest.mark.parametrize("text", ["", "\n", "\n\nHello", "Hello\n", "Hello\n\nworld", "\nHello\n"])
@pytest.mark.parametrize("cached", [False, True])
def test_paragraph_assembly_preserves_newlines_and_scores(text, cached, monkeypatch):
    from types import SimpleNamespace

    lang = translate.Language("en", "English")
    translator = translate.PackageTranslation.__new__(translate.PackageTranslation)
    translator.from_lang = translator.to_lang = lang
    translator.pkg = SimpleNamespace()
    translator.translator = object()
    translator.sentencizer = object()

    def apply(pkg, paragraph, model, sentencizer, count):
        return [translate.Hypothesis(paragraph, -i) for i in range(count)]

    monkeypatch.setattr(translate, "apply_packaged_translation", apply)
    if cached:
        translator = translate.CachedTranslation(translator)
    for _ in range(2):
        hypotheses = translator.hypotheses(text, 2)
        assert [h.value for h in hypotheses] == [text, text]
        assert [h.score for h in hypotheses] == [0, -len(text.split("\n"))]


@pytest.mark.parametrize("boundary_response", [None, "no boundary marker"])
def test_fewshot_missing_boundary_uses_fallback(boundary_response):
    from unittest.mock import Mock

    model = Mock()
    model.infer.side_effect = [boundary_response, "Hola"]
    translation = translate.FewShotTranslation(
        translate.Language("en", "English"), translate.Language("es", "Spanish"), model
    )

    assert translation.translate("Hello") == "Hola"
    assert model.infer.call_count == 2


def test_fewshot_missing_translation_raises():
    from unittest.mock import Mock

    model = Mock()
    model.infer.side_effect = [None, None]
    translation = translate.FewShotTranslation(
        translate.Language("en", "English"), translate.Language("es", "Spanish"), model
    )

    with pytest.raises(RuntimeError, match="returned no translation"):
        translation.translate("Hello")


def test_translation_lookup_handles_missing_languages_and_routes(monkeypatch):
    en = translate.Language("en", "English")
    es = translate.Language("es", "Spanish")
    identity = translate.IdentityTranslation(en)
    en.translations_from.append(identity)
    monkeypatch.setattr(translate, "get_installed_languages", lambda: [en, es])

    assert translate.get_language_from_code("en") is en
    assert translate.get_language_from_code("fr") is None
    assert translate.get_translation_from_codes("en", "en") is identity
    for target in ("es", "fr"):
        assert translate.get_translation_from_codes("en", target) is None
        with pytest.raises(AttributeError, match="No translation route"):
            translate.translate("Hello", "en", target)
    with pytest.raises(AttributeError, match="Source language is not installed"):
        translate.get_translation_from_codes("fr", "en")


@pytest.fixture
def empty_input_package(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from argostranslate import package, settings

    monkeypatch.setattr(settings, "chunk_type", settings.ChunkType.NONE)
    monkeypatch.setattr(settings, "model_provider", settings.ModelProvider.OPENNMT)
    pkg = SimpleNamespace(
        from_code="en",
        to_code="fr",
        from_name="English",
        to_name="French",
        type="translate",
        package_path=tmp_path,
        target_prefix="",
        tokenizer=SimpleNamespace(
            encode=Mock(side_effect=lambda text: [text] if text else []),
            decode=Mock(side_effect=lambda tokens: " ".join(tokens)),
        ),
    )
    model = Mock()
    model.translate_batch.side_effect = lambda batches, **kwargs: [
        SimpleNamespace(
            hypotheses=[
                [token.upper() for token in tokens]
                for _ in range(kwargs["num_hypotheses"])
            ],
            scores=[-1.0 if tokens else 0.0] * kwargs["num_hypotheses"],
        )
        for tokens in batches
    ]
    constructor = Mock(return_value=model)
    monkeypatch.setattr(translate.ctranslate2, "Translator", constructor)
    monkeypatch.setattr(package, "get_installed_packages", lambda: [pkg])
    translate.get_installed_languages.cache_clear()
    try:
        yield pkg, model, constructor
    finally:
        translate.get_installed_languages.cache_clear()


@pytest.mark.parametrize("text", ["", "\n\n\n"])
@pytest.mark.parametrize("count", [1, 4])
def test_empty_public_translation_does_not_load_native_model(
    empty_input_package, text, count
):
    pkg, model, constructor = empty_input_package
    assert translate.translate(text, "en", "fr") == text
    translation = translate.get_translation_from_codes("en", "fr")
    result = translation.hypotheses(text, count)
    assert [(h.value, h.score) for h in result] == [(text, 0)] * count
    assert len({id(h) for h in result}) == count
    constructor.assert_not_called()
    model.translate_batch.assert_not_called()
    assert translation.underlying.translator is None


def test_empty_then_mixed_input_loads_once_and_preserves_paragraphs(
    empty_input_package,
):
    pkg, model, constructor = empty_input_package
    assert translate.translate("\n\n", "en", "fr") == "\n\n"
    constructor.assert_not_called()
    text = "\nhello\n\nworld\n"
    translation = translate.get_translation_from_codes("en", "fr")
    result = translation.hypotheses(text, 4)
    assert [(h.value, h.score) for h in result] == [(text.upper(), -2.0)] * 4
    assert translate.translate("more", "en", "fr") == "MORE"
    constructor.assert_called_once()


def test_empty_custom_tokens_are_processed_once(empty_input_package):
    from unittest.mock import Mock

    pkg, model, constructor = empty_input_package
    translation = translate.get_translation_from_codes("en", "fr").underlying
    translation.sentencizer.split_sentences = Mock(
        side_effect=[[""], AssertionError("SBD repeated")]
    )
    pkg.tokenizer.encode.side_effect = [
        ["custom"],
        AssertionError("tokenizer repeated"),
    ]
    result = translation.hypotheses("", 1)
    assert [(h.value, h.score) for h in result] == [("CUSTOM", -1.0)]
    translation.sentencizer.split_sentences.assert_called_once_with("")
    pkg.tokenizer.encode.assert_called_once_with("")
    constructor.assert_called_once()
    assert model.translate_batch.call_args.args[0] == [["custom"]]


@pytest.mark.parametrize("sentences", [[], [""], ["", ""]])
def test_empty_input_keeps_decoder_and_zero_score(empty_input_package, sentences):
    from unittest.mock import Mock

    pkg, model, constructor = empty_input_package
    translation = translate.get_translation_from_codes("en", "fr").underlying
    translation.sentencizer.split_sentences = Mock(return_value=sentences)
    pkg.tokenizer.decode.side_effect = lambda tokens: "  decoded"
    result = translation.hypotheses("", 3)
    assert [(h.value, h.score) for h in result] == [(" decoded", 0)] * 3
    assert all(type(h.score) is (float if sentences else int) for h in result)
    assert pkg.tokenizer.decode.call_count == 3
    assert all(call.args == ([],) for call in pkg.tokenizer.decode.call_args_list)
    constructor.assert_not_called()


@pytest.mark.parametrize("count", [0, -1])
def test_nonpositive_empty_hypothesis_count_keeps_native_validation(
    empty_input_package, count
):
    pkg, model, constructor = empty_input_package
    constructor.side_effect = RuntimeError("native configuration error")
    translation = translate.get_translation_from_codes("en", "fr")
    with pytest.raises(RuntimeError, match="native configuration error"):
        translation.hypotheses("", count)
    constructor.assert_called_once()


def test_empty_input_defers_native_error_until_content(empty_input_package):
    pkg, model, constructor = empty_input_package
    constructor.side_effect = RuntimeError("native configuration error")
    assert translate.translate("", "en", "fr") == ""
    constructor.assert_not_called()
    with pytest.raises(RuntimeError, match="native configuration error"):
        translate.translate("content", "en", "fr")
    constructor.assert_called_once()


@pytest.mark.parametrize("text, prefix", [("", "__fr__"), ("  \t  ", "")])
def test_prefix_and_whitespace_keep_native_path(empty_input_package, text, prefix):
    pkg, model, constructor = empty_input_package
    pkg.target_prefix = prefix
    constructor.side_effect = RuntimeError("native configuration error")
    with pytest.raises(RuntimeError, match="native configuration error"):
        translate.translate(text, "en", "fr")
    constructor.assert_called_once()


def test_empty_input_keeps_tokenizer_errors(empty_input_package):
    pkg, model, constructor = empty_input_package
    pkg.tokenizer.encode.side_effect = ValueError("invalid tokenizer")
    with pytest.raises(ValueError, match="invalid tokenizer"):
        translate.translate("", "en", "fr")


@pytest.mark.parametrize(
    "source,target,match",
    [
        ("missing", "fr", "Source language is not installed"),
        ("en", "missing", "No translation route"),
    ],
)
def test_empty_input_keeps_missing_language_errors(
    empty_input_package, source, target, match
):
    with pytest.raises(AttributeError, match=match):
        translate.translate("", source, target)
