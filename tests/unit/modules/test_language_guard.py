"""Language guard: Japanese/English only; detect zh/ko contamination; never misjudge kanji."""

from optimizer_platform.modules.reasoning.language_guard import check_language


def test_japanese_with_kana_is_ok():
    assert not check_language("計算結果は391です。手法を説明します。").violation


def test_japanese_kanji_only_is_not_flagged_as_chinese():
    # 漢字のみの日本語表現を中国語と誤判定しない
    assert not check_language("計算結果と標準偏差の検証").violation


def test_english_is_ok():
    assert not check_language("The answer is 391. Verified by two independent methods.").violation


def test_chinese_simplified_is_detected():
    assert check_language("计算结果是391，方法已经验证。").violation


def test_chinese_function_word_is_detected():
    assert check_language("答案是的391了").violation


def test_korean_hangul_is_detected():
    assert check_language("답은 391입니다. 검증 완료.").violation


def test_mixed_japanese_chinese_is_detected():
    assert check_language("答えは391です。计算已经完成。").violation


def test_guard_reports_without_regenerating():
    # 無限再生成禁止: guardは判定のみで再生成を起動しない
    r = check_language("计算结果")
    assert r.violation
    assert r.regeneration_triggered is False
