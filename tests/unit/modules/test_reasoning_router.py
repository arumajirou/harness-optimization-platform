"""Deterministic router: no model self-selection, no production auto-enable."""

from optimizer_platform.modules.reasoning.router import ReasoningMode, route


def test_trivial_arithmetic_is_simple_native():
    r = route("17 × 23 を計算してください")
    assert r.mode is ReasoningMode.SIMPLE_NATIVE
    assert not r.fallback_used


def test_pure_computation_is_python_first():
    r = route("1から100000までの素数の個数と合計を計算し、標準偏差も求めよ")
    assert r.mode is ReasoningMode.PYTHON_FIRST


def test_combinatorics_and_search_are_python_first():
    r = route("1から30から異なる5個を選んで合計75になる組合せの総数を Dynamic programming で照合せよ")
    assert r.mode is ReasoningMode.PYTHON_FIRST


def test_verification_wording_makes_python_assisted():
    r = route("個数を計算し、assertと独立したアルゴリズムで検証せよ")
    assert r.mode is ReasoningMode.PYTHON_ASSISTED


def test_semantic_explanation_is_complex_native():
    r = route("Protocolと抽象基底クラスの違いを説明せよ")
    assert r.mode is ReasoningMode.COMPLEX_NATIVE


def test_design_judgment_is_complex_native():
    r = route("責務分離について設計判断を示し、比較せよ")
    assert r.mode is ReasoningMode.COMPLEX_NATIVE


def test_hybrid_when_computation_and_semantics_mix():
    r = route("合計を計算し、その結果の意味を説明せよ")
    assert r.mode is ReasoningMode.HYBRID


def test_english_computation_is_python_first():
    r = route("compute the count and sum of primes below 1000000 and the standard deviation")
    assert r.mode is ReasoningMode.PYTHON_FIRST


def test_english_explanation_is_complex_native():
    r = route("explain the difference between Protocol and ABC in harness engineering")
    assert r.mode is ReasoningMode.COMPLEX_NATIVE


def test_low_confidence_uses_safe_fallback():
    r = route("これについて")
    assert r.mode is ReasoningMode.COMPLEX_NATIVE
    assert r.fallback_used
    assert r.confidence < 0.34


def test_router_never_enables_execution_by_itself():
    r = route("1から100までの素数を数えよ")
    assert r.mode is ReasoningMode.PYTHON_FIRST
    assert r.auto_enabled is False  # caller must opt in; 未検証機能の本番自動有効化禁止
