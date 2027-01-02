"""The HTML report: complete, self-contained, and never claiming more than the ranges."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar

from optimizer_platform.interfaces.html.study_report import headline, render
from optimizer_platform.modules.evaluation.study import Label, Study, Trial, compare


def study(score: Any = lambda n: 1.0, seconds: float = 1.0, count: int = 40, **more: Any) -> Study:
    trials = [Trial(f"p{n}", "gh"[n % 2], "a", 0, float(n % 4 > 0), 2.0) for n in range(count)]
    trials += [Trial(f"p{n}", "gh"[n % 2], "b", 0, score(n), seconds) for n in range(count)]
    settings: dict[str, Any] = {
        "variants": {"a": Label("今のまま"), "b": Label("案<b>", "説明 & 例")},
        "groups": {"g": Label("計算"), "h": Label("論理")},
        "limits": ["例だけの結果です。"],
    }
    return Study("s", "題", "2026-12-29", "問い", "a", trials=trials, **{**settings, **more})


class Balanced(HTMLParser):
    VOID: ClassVar[frozenset[str]] = frozenset({"meta", "br", "line", "circle", "rect"})

    def __init__(self) -> None:
        super().__init__()
        self.open: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        assert self.open.pop() == tag


def test_page_is_complete_and_needs_no_other_file() -> None:
    page = render(study())
    parser = Balanced()
    parser.feed(re.sub(r"/>", ">", page))
    assert not parser.open
    assert "案<b>" not in page and "案&lt;b&gt;" in page and "説明 &amp; 例" in page
    assert not re.search(r"https?://|src=|@import|url\(", page)
    for part in ("速さと正しさの地図", "偶然ではないか", "得意な問題", "言えないこと", "例だけの結果"):
        assert part in page


def test_headline_follows_the_ranges() -> None:
    def said(s: Study) -> str:
        return headline(s, compare(s))

    assert "より正しく解けました" in said(study())
    assert "差ははっきりしません" in said(study(lambda n: float(n % 4 > 0)))
    assert "見つかりませんでした" in said(study(lambda n: 0.0))
    assert "まだ判断できません" in said(study(count=8))
    assert said(study(headline="人が書いた結論")) == "人が書いた結論"


def test_one_variant_with_long_and_zero_times(tmp_path: Path) -> None:
    alone = Study(
        "s", "題", "2026-12-29", "問い", "a", {"a": Label("今")}, {"g": Label("計算")}, [],
        trials=[Trial("p", "g", "a", 0, 0.0, 3700.0)],
    )  # fmt: skip
    assert "61分40秒" in render(alone)
    zero = [Trial("p", "g", "a", 0, 1.0, 0.0)]
    assert "0.0秒" in render(Study(**{**alone.__dict__, "trials": zero}))
