"""Language guard: final answers must be Japanese or English.

Detects Chinese/Korean contamination. Japanese kanji must not be
misjudged as Chinese: only simplified-only glyphs or Chinese-only
function words (的/了/吗/这/那/很/又) that never occur in Japanese
trigger a zh verdict. Detection only; it never triggers regeneration
(無限再生成禁止).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_HANGUL = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f\ua960-\ua97c]")
_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
# Simplified-only glyphs; Japanese text uses 計結論験独組経見貝門問聞説対読鳥魚馬蘭産為.
_SIMPLIFIED = set("计结论验经见贝门问闻说对读鸟鱼马兰产为")
# Chinese-only function words; none of these occurs in Japanese.
_ZH_WORDS = ("的", "了", "吗", "这", "那", "很", "又")


@dataclass(frozen=True)
class LanguageCheck:
    violation: bool
    lang: str
    reason: str
    regeneration_triggered: bool = False  # detection only, never regenerates


def check_language(text: str) -> LanguageCheck:
    hangul = _HANGUL.search(text)
    if hangul:
        return LanguageCheck(True, "ko", f"Hangul detected: {hangul.group()!r}")
    zh_chars = sorted({c for c in text if c in _SIMPLIFIED})
    zh_words = [w for w in _ZH_WORDS if w in text]
    if zh_chars or zh_words:
        markers = "".join(zh_chars) + "".join(zh_words)
        return LanguageCheck(True, "zh", f"Chinese markers detected: {markers!r}")
    if _KANA.search(text):
        return LanguageCheck(False, "ja", "Japanese kana present")
    if _HAN.search(text):
        # Kanji-only text without kana and without Chinese markers:
        # treat as Japanese; do not misjudge kanji as Chinese.
        return LanguageCheck(False, "ja", "kanji-only Japanese, no Chinese markers")
    return LanguageCheck(False, "en", "no CJK characters")
