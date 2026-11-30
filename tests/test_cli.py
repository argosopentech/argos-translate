import io
import sys
from types import SimpleNamespace

import pytest

from argostranslate import cli


@pytest.fixture
def translation_calls(monkeypatch):
    calls = []

    def translate(text):
        calls.append(text)
        return text.upper()

    translation = SimpleNamespace(translate=translate)
    languages = [
        SimpleNamespace(code="en", get_translation=lambda _: translation),
        SimpleNamespace(code="es"),
    ]
    monkeypatch.setattr(cli.translate, "load_installed_languages", lambda: languages)
    monkeypatch.setattr(sys, "argv", ["argos-translate", "-f", "en", "-t", "es"])
    return calls


def test_stream_flushes_each_translation_before_reading_the_next_line(
    monkeypatch, translation_calls
):
    class Output(io.StringIO):
        flushes = 0

        def flush(self):
            self.flushes += 1

    output = Output()

    class Input:
        def __iter__(self):
            yield "first\n"
            assert output.getvalue() == "FIRST\n"
            assert output.flushes == 1
            yield "second\n"
            assert output.getvalue() == "FIRST\nSECOND\n"
            assert output.flushes == 2

    monkeypatch.setattr(sys, "stdin", Input())
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--stream"])

    cli.main()

    assert translation_calls == ["first", "second"]


@pytest.mark.parametrize(
    ("text", "expected", "calls"),
    [
        ("", "", []),
        ("\n", "\n", [""]),
        ("hello", "HELLO\n", ["hello"]),
        ("hello\n", "HELLO\n", ["hello"]),
        ("hello\n\n", "HELLO\n\n", ["hello", ""]),
        ("你好\ncafé", "你好\nCAFÉ\n", ["你好", "café"]),
    ],
)
def test_stream_preserves_input_lines(
    text, expected, calls, monkeypatch, capsys, translation_calls
):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--stream"])

    cli.main()

    assert capsys.readouterr().out == expected
    assert translation_calls == calls


@pytest.mark.parametrize(
    "arguments",
    [
        ["--stream"],
        ["--stream", "-f", "en"],
        ["--stream", "-t", "es"],
        ["--stream", "-f", "en", "-t", "es", "text"],
        ["--stream", "-f", "en", "-t", "es", ""],
    ],
)
def test_stream_rejects_missing_languages_and_positional_text(
    arguments, monkeypatch, capsys, translation_calls
):
    monkeypatch.setattr(sys, "argv", ["argos-translate", *arguments])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "--stream" in capsys.readouterr().err
    assert translation_calls == []


def test_default_stdin_translation_remains_one_request(
    monkeypatch, capsys, translation_calls
):
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\nworld\n"))

    cli.main()

    assert translation_calls == ["hello\nworld\n"]
    assert capsys.readouterr().out == "HELLO\nWORLD\n\n"
