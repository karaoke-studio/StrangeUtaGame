"""离线歌词音节估算。所有偏移均指向原歌词码点，词内不确定时保留首拍。"""

import re
import unicodedata
from functools import lru_cache

from .english_ruby import find_checkpoint_words, get_syllable_start_offsets
from .ipa import is_ipa_word

# 只用辨识度较高的词作提示，避免单靠 la、de、am 等短词推断整行。
_HINTS = {
    "en": "the you your my love hello forever this that and with are don't i'm never always baby",
    "fr": "je suis tu est les des une nous vous dans pour pas mon mes toi moi elle avec "
    "amour bonjour toujours jamais encore aime t'aime merci magnifique soleil nuit "
    "lumière été déjà café français chanson vie yeux coeur cœur bonheur musique",
    "es": "hola gracias quiero eres una los las que mi mis por como corazón contigo "
    "siempre noche vida cielo español música canción sueño mundo adiós",
    "it": "amore ciao sono bella bello grazie notte cuore mio mia ti voglio ancora "
    "italiano quando insieme sempre vita sole cielo",
    "de": "ich dich liebe mein meine nicht und der das ein eine wir du ist mit "
    "für schön danke guten morgen deutschland leben träume wieder",
    "pt": "você eu não meu minha uma para com saudade obrigado obrigada coração "
    "canção noite mundo amor português sempre vida música",
}
_HINT_WORDS = {lang: set(words.split()) for lang, words in _HINTS.items()}
_LATIN_LANGS = set(_HINTS)
_VOWELS = {
    "ru": "аеёиоуыэюя",
    "el": "αεηιουωάέήίόύώϊϋΐΰ",
    "fr": "aeiouyàâäæéèêëîïôöœùûüÿ",
    "es": "aeiouáéíóúü",
    "it": "aeiouàèéìòóù",
    "pt": "aeiouáâãàéêíóôõúü",
    "de": "aeiouyäöü",
}
_GROUPS = {
    "fr": [
        "eau",
        "oeu",
        "œu",
        "ou",
        "ai",
        "ei",
        "au",
        "eu",
        "oi",
        "ui",
        "ie",
        "iè",
        "ié",
        "io",
        "ia",
    ],
    "de": ["äu", "au", "ei", "ai", "eu", "ie"],
    "pt": ["ão", "ãe", "õe", "ai", "ei", "oi", "ou", "au", "eu", "iu", "ui"],
    "el": [
        "αι",
        "αί",
        "ει",
        "εί",
        "οι",
        "οί",
        "ου",
        "ού",
        "αυ",
        "αύ",
        "ευ",
        "εύ",
        "υι",
        "ηυ",
    ],
}
_ONSETS = {
    "ru": "бл бр вл вр гл гр др кл кр пл пр тр фл фр хр ск ст сп сл сн см св зв",
    "fr": "ch ph th gn qu gu ill",
    "es": "ch ll rr qu gu",
    "it": "ch gh gl gn sc qu",
    "pt": "ch lh nh qu gu",
    "de": "sch ch ph th qu st sp",
    "el": "μπ ντ γκ τσ τζ θρ πρ τρ στ",
}
_CLUSTERS = ["bl", "br", "cl", "cr", "dr", "fl", "fr", "gl", "gr", "pl", "pr", "tr"]
_ONSET_SETS = {lang: set(parts.split() + _CLUSTERS) for lang, parts in _ONSETS.items()}


@lru_cache(maxsize=4096)
def _hint(word):
    if is_ipa_word(word):
        return "ipa"
    if "Ѐ" <= word[0] <= "ԯ":
        return "ru"
    if "Ά" <= word[0] <= "ώ":
        return "el"
    if re.search("[ßäö]", word):
        return "de"
    if re.search("[ãõ]", word):
        return "pt"
    if re.search("[ñ]|ción$", word):
        return "es"
    if re.search("[œëîïû]|^[ldjtmcsn]'", word):
        return "fr"
    matches = [lang for lang, words in _HINT_WORDS.items() if word in words]
    if len(matches) == 1:
        return matches[0]
    if re.search("[èê]|ément$|eaux?$", word):
        return "fr"
    return None


def _languages(text, words, language):
    hints = [_hint(unicodedata.normalize("NFC", w.lower())) for _, _, w in words]
    for i, (_, _, word) in enumerate(words):
        if hints[i] in ("ru", "el", "ipa"):
            yield hints[i]
        elif language in _LATIN_LANGS:
            yield language
        elif hints[i]:
            yield hints[i]
        else:
            # 只借用同一短语内最近两词的提示，标点、换行及其他文字系统隔断上下文。
            nearby = set()
            for step in (-1, 1):
                for distance in (1, 2):
                    j = i + step * distance
                    if not 0 <= j < len(words):
                        break
                    left = min(j, j - step)
                    gap = text[words[left][1] : words[left + 1][0]]
                    if gap.strip(" \t　"):
                        break
                    if hints[j]:
                        if hints[j] in _LATIN_LANGS:
                            nearby.add(hints[j])
                        break
            if len(nearby) == 1:
                yield nearby.pop()
            elif word.lower() in ("música", "vida", "mundo", "cielo"):
                yield "es"  # 这些共用词的打点位置相同，不用它们推断邻词。
            else:
                yield "en" if word.isascii() else None


def _nuclei(word, lang):
    """按语言合并元音组合，跳过常见不发音的 u 和法语词尾 e。"""
    vowels = _VOWELS[lang]
    end = len(word)
    if lang == "fr" and word.endswith(("e", "es")):
        end -= 1 if word.endswith("e") else 2
    i = 0
    while i < end:
        if word[i] not in vowels:
            i += 1
            continue
        if (
            i
            and word[i] == "u"
            and word[i - 1] in "qg"
            and word[i + 1 : i + 2] in ("e", "i", "é", "è", "í")
            and lang in ("es", "fr", "pt")
        ):
            i += 1
            continue
        start = i
        if lang in ("es", "it") and i + 1 < end and word[i + 1] in vowels:
            if word[i] in "iuü" or word[i + 1] in "iuü":
                i += 1
        else:
            for group in _GROUPS.get(lang, ()):
                if word.startswith(group, i):
                    i += len(group) - 1
                    break
        i += 1
        yield start, i


@lru_cache(maxsize=4096)
def _offsets(raw, lang):
    # 逐个基字归一化，分解形式的 é、й 等不会改变其后节奏点的下标。
    letters, positions = [], []
    for match in re.finditer(r"[^\u0300-\u036f][\u0300-\u036f]*", raw.lower()):
        letters.append(unicodedata.normalize("NFC", match[0])[0])
        positions.append(match.start())
    word = "".join(letters)
    if not word or "." in word or (lang == "ru" and re.search("[^а-яё']", word)):
        return (0,)
    starts = [0]
    previous_end = None
    for start, end in _nuclei(word, lang):
        if previous_end is not None:
            onset = start
            if start > previous_end and word[start - 1] != "'":
                onset -= 1
                for size in (3, 2):
                    if (
                        start - size >= previous_end
                        and word[start - size : start] in _ONSET_SETS[lang]
                    ):
                        onset = start - size
                        break
            starts.append(positions[onset])
        previous_end = end
    return tuple(starts)


def checkpoint_word_counts(text, flags):
    """生成词范围与逐码点节奏点，英文及 IPA 沿用已有发音管线。"""
    words = find_checkpoint_words(text)
    languages = _languages(text, words, flags.get("syllable_language", "auto"))
    for (start, end, word), lang in zip(words, languages):
        offsets = (0,)
        if lang in ("en", "ipa"):
            if flags.get("english_syllable_check", True):
                offsets = get_syllable_start_offsets(word)
        elif lang and flags.get("foreign_syllable_check", True):
            offsets = _offsets(word, lang)
        starts = set(offsets)
        yield start, end, [int(i in starts) for i in range(end - start)]
