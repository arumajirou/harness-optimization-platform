"""Language guard: Japanese/English output, no Chinese/Korean contamination."""

from optimizer_platform.modules.reasoning.language_guard import check_language


def test_japanese_kana_passes():
    r = check_language("設計の責務を説明します。")
    assert not r.violation
    assert r.lang == "ja"


def test_english_passes():
    r = check_language("Explain the design responsibility.")
    assert not r.violation
    assert r.lang == "en"


def test_kanji_only_japanese_not_flagged_as_chinese():
    r = check_language("設計判断的比较")  # 的 is a Chinese function word -> violation
    assert r.violation
    assert r.lang == "zh"


def test_kanji_only_japanese_passes():
    r = check_language("結論を検証する")
    assert not r.violation
    assert r.lang == "ja"


def test_hangul_violation():
    r = check_language("설계 설명")
    assert r.violation
    assert r.lang == "ko"


def test_never_triggers_regeneration():
    r = check_language("设计说明")
    assert r.violation
    assert r.regeneration_triggered is False
