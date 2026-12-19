"""Check multilingual onset positions, including the original Unicode offsets."""

import pytest

from strange_uta_game.backend.infrastructure.parsers.foreign_syllables import (
    checkpoint_word_counts,
)


def split_words(text, **flags):
    return [
        "".join(
            ("|" if i and count else "") + text[a + i] for i, count in enumerate(counts)
        )
        for a, _, counts in checkpoint_word_counts(text, flags)
    ]


@pytest.mark.parametrize(
    "expected",
    [
        "Je t'aime mon a|mour",
        "bon|jour ma|gni|fique lu|mière",
        "Я лю|блю те|бя",
        "При|вет Ка|тю|ша",
        "co|ra|zón a|mo|re Lie|be co|ra|ção α|γά|πη",
        "de\u0301|jà l’é|té fran|çais",
        "мо|я Рос|си|я",
        "Je chan|te|rai",
    ],
)
def test_auto(expected):
    assert split_words(expected.replace("|", "")) == expected.split()


def test_override_and_switches():
    assert split_words("parole Привет", syllable_language="fr") == [
        "pa|role",
        "При|вет",
    ]
    assert split_words("parole", syllable_language="it") == ["pa|ro|le"]
    assert split_words("open Привет", english_syllable_check=False) == [
        "open",
        "При|вет",
    ]
    assert split_words("open Привет", foreign_syllable_check=False) == [
        "o|pen",
        "Привет",
    ]
    assert split_words("Łódź", syllable_language="auto") == ["Łódź"]


def test_phrase_boundary():
    assert split_words("je open, open", english_syllable_check=False) == [
        "je",
        "o|pen",
        "open",
    ]
    assert split_words("je rose, open") == ["je", "rose", "o|pen"]
