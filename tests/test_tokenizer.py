import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from argostranslate.apply_bpe import BPE, isolate_glossary
from argostranslate.tokenizer import SentencePieceTokenizer


@pytest.mark.parametrize(
    "text", ["user_name@example.com", "some_file.py", "snake_case", "plain text"]
)
def test_sentencepiece_preserves_literal_underscores(text):
    tokenizer = SentencePieceTokenizer(Path("unused.model"))
    tokenizer.processor = SimpleNamespace(decode_pieces=lambda tokens: text)
    assert tokenizer.decode([]) == text


@pytest.mark.parametrize(
    "word, glossary, expected",
    [
        ("preUSAsuffix", "(US)A", ["pre", "USA", "suffix"]),
        ("preUSAsuffix", "((US)A)", ["pre", "USA", "suffix"]),
        ("USAsuffix", "USA|NASA", ["USA", "suffix"]),
        ("prefixNASA", "USA|NASA", ["prefix", "NASA"]),
        ("USAandNASA", "(USA)|(NASA)", ["USA", "and", "NASA"]),
        ("preÉUsuffix", "(É)U", ["pre", "ÉU", "suffix"]),
        ("preUSUSsuffix", r"(US)\1", ["pre", "USUS", "suffix"]),
        ("USA", "(?=U)", ["USA"]),
        ("USA", "USA|NASA", ["USA"]),
        ("unchanged", "USA|NASA", ["unchanged"]),
    ],
)
def test_glossary_regex_matches_preserve_original_text(word, glossary, expected):
    segments = isolate_glossary(word, glossary)

    assert segments == expected
    assert "".join(segments) == word


@pytest.mark.parametrize(
    "glossary, protected",
    [("(US)A", "USA"), ("USA|NASA", "USA"), ("(?i)usa", "USA"), (r"(US)\1", "USUS")],
)
def test_bpe_preserves_regex_glossaries_inside_words(glossary, protected):
    bpe = BPE(io.StringIO("#version: 0.2\n"), glossaries=[glossary])

    tokens = bpe.segment_tokens([protected + "xy"])

    assert tokens == [protected + "@@", "x@@", "y"]
    assert "".join(tokens).replace("@@", "") == protected + "xy"
