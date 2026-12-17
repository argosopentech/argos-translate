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


@pytest.mark.parametrize(
    "from_name,from_code,to_name,to_code,expected",
    [
        (
            "English",
            "en",
            "Spanish",
            "es",
            "Translate to Spanish (es)\nFrom English (en)",
        ),
        ("English", "", "Spanish", "es", "Translate to Spanish (es)\nFrom English"),
        ("English", "en", "Spanish", "", "Translate to Spanish\nFrom English (en)"),
        ("", "en", "", "es", "Translate to  (es)\nFrom  (en)"),
    ],
)
def test_fewshot_prompt_uses_requested_translation_direction(
    from_name, from_code, to_name, to_code, expected
):
    from argostranslate import fewshot

    prompt = fewshot.generate_prompt("Hello!", from_name, from_code, to_name, to_code)
    assert (
        prompt[len(fewshot.prompt) :] == expected + "\n==========\nHello!\n----------\n"
    )


@pytest.mark.parametrize(
    "output,expected",
    [
        ("Hola!", "Hola!"),
        ("Hola!\n==========\nnext example", "Hola!\n"),
        ("Hola!\n----------\nnext response", "Hola!\n"),
        ("Hola!----------next==========last", "Hola!"),
        ("==========next", ""),
        ("", ""),
    ],
)
def test_fewshot_response_keeps_translation_before_first_separator(output, expected):
    from argostranslate import fewshot

    assert fewshot.parse_inference(output) == expected


@pytest.mark.parametrize("text", ["!", "Hello.", "你好。", "Hello.!"])
def test_fewshot_boundary_can_include_the_last_character(text):
    from argostranslate import sbd

    assert sbd.process_seq2seq_sbd(text, text + sbd.SENTENCE_BOUNDARY_TOKEN) == len(
        text
    )


@pytest.mark.parametrize("text", ["!", "Hello.", "x" * 251, "x" * 501])
@pytest.mark.parametrize(
    "boundary_reply", ["no boundary", "\n<sentence-boundary>----------", None]
)
def test_fewshot_fallback_consumes_every_character_and_makes_progress(
    text, boundary_reply
):
    from argostranslate import fewshot, sbd

    class Model:
        def __init__(self):
            self.sentences = []
            self.boundary_calls = 0

        def infer(self, prompt):
            if prompt.startswith(sbd.fewshot_prompt):
                self.boundary_calls += 1
                assert self.boundary_calls <= (len(text) + 249) // 250
                return boundary_reply
            header = "Translate to Spanish (es)\nFrom English (en)\n==========\n"
            request = prompt[len(fewshot.prompt) :]
            assert request.startswith(header)
            sentence = request[len(header) : -len("\n----------\n")]
            self.sentences.append(sentence)
            return sentence + "==========unused continuation"

    model = Model()
    translation = translate.FewShotTranslation(
        translate.Language("en", "English"), translate.Language("es", "Spanish"), model
    )
    result = translation.hypotheses(text, 2)
    assert [hypothesis.value for hypothesis in result] == [text, text]
    assert "".join(model.sentences) == text
    assert all(0 < len(sentence) <= 250 for sentence in model.sentences)


def test_fewshot_complete_sentence_is_translated_once():
    from argostranslate import sbd

    prompts = []

    class Model:
        def infer(self, prompt):
            prompts.append(prompt)
            if prompt.startswith(sbd.fewshot_prompt):
                return "\nHello!" + sbd.SENTENCE_BOUNDARY_TOKEN + "----------"
            return "Hola!==========unused continuation"

    translation = translate.FewShotTranslation(
        translate.Language("en", "English"),
        translate.Language("es", "Spanish"),
        Model(),
    )
    assert translation.translate("Hello!") == "Hola!"
    assert len(prompts) == 2


def test_fewshot_empty_input_does_not_call_the_model():
    class Model:
        def infer(self, prompt):
            raise AssertionError("empty input must not call the model")

    language = translate.Language("en", "English")
    assert translate.FewShotTranslation(language, language, Model()).translate("") == ""
