"""A study as one HTML page for readers who have never seen the measurement."""

from __future__ import annotations

import math
from collections.abc import Callable
from html import escape
from pathlib import Path

from optimizer_platform.modules.evaluation.study import (
    MIN_PROBLEMS,
    Comparison,
    Label,
    Study,
    compare,
)

STYLE = (Path(__file__).parent / "study_report.css").read_text(encoding="utf-8")
# Shows the text of `data-tip` next to the pointer, or at the mark that has the keyboard focus.
SCRIPT = """
const tip=document.getElementById('tip');
function show(e){const m=e.target.closest&&e.target.closest('[data-tip]');if(!m){tip.hidden=true;return}
tip.textContent=m.dataset.tip;tip.hidden=false;const r=m.getBoundingClientRect();
const x=e.clientX||r.left,y=e.clientY||r.bottom;
tip.style.left=Math.max(8,Math.min(x+12,innerWidth-tip.offsetWidth-8))+'px';
tip.style.top=(y+16+tip.offsetHeight>innerHeight?y-tip.offsetHeight-10:y+16)+'px'}
document.addEventListener('pointermove',show);document.addEventListener('focusin',show);
document.addEventListener('focusout',()=>{tip.hidden=true});
"""
STEPS = [
    Label("同じ問題を用意する", "答えが1つに決まる問題だけを使います。"),
    Label("方式を変えて解かせる", "同じAIに、やり方だけを変えて同じ問題を解かせます。"),
    Label("自動で採点する", "正解と時間を、プログラムが決まった規則で記録します。"),
    Label("基準と比べる", "偶然の差かどうかも計算し、言えることだけを書きます。"),
]
SHADES = (0.5, 0.65, 0.8, 0.9, 0.97)  # lower ends of the darker heat map colours


def _time(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}秒"
    whole = round(seconds)
    return f"{whole // 60}分{whole % 60:02d}秒"


def _percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def _title(study: Study, variant: str) -> str:
    return escape(study.variants[variant].title)


def _chips(row: Comparison) -> str:
    if not row.enough:
        return '<span class="chip">… 問題が少なく、まだ判断できない</span>'
    right = {1: ("good", "▲ 正答率が上がった"), -1: ("bad", "▼ 正答率が下がった")}
    fast = {1: ("good", "▲ 速い"), -1: ("bad", "▼ 遅い")}
    pairs = [
        right.get(row.accuracy, ("", "＝ 正答率の差は不明")),
        fast.get(row.speed, ("", "＝ 時間の差は不明")),
    ]
    return "".join(f'<span class="chip {tone}">{text}</span>' for tone, text in pairs)


def headline(study: Study, rows: dict[str, Comparison]) -> str:
    """The strongest sentence the ranges allow. A headline written by a person wins."""
    if study.headline:
        return study.headline

    def names(test: Callable[[Comparison], bool]) -> str:
        found = [study.variants[v].title for v, r in rows.items() if v != study.baseline and test(r)]
        return "、".join(f"「{n}」" for n in found[:2]) + ("など" if len(found) > 2 else "")

    if better := names(lambda r: r.accuracy > 0 and r.speed >= 0):
        return f"{better}は、基準より正しく解けました。"
    if faster := names(lambda r: r.speed > 0 and r.accuracy == 0):
        return f"{faster}は、基準より速く、正答率の差ははっきりしませんでした。"
    if rows[study.baseline].problems < MIN_PROBLEMS:
        return "問題が少ないので、まだ判断できません。"
    return "基準よりはっきり良い方式は、見つかりませんでした。"


def _tiles(study: Study, rows: dict[str, Comparison]) -> str:
    base = rows[study.baseline]
    best = max(rows.values(), key=lambda r: (r.score, -r.seconds))
    fast = min(rows.values(), key=lambda r: r.seconds)
    tiles = [
        ("測った量", f"{base.problems}問 × {len(rows)}方式", f"全部で{len(study.trials):,}回"),
        ("基準", _percent(base.score), f"{_title(study, base.variant)}、1問 {_time(base.seconds)}"),
        ("正答率が最も高い", _percent(best.score), _title(study, best.variant)),
        ("平均時間が最も短い", _time(fast.seconds), _title(study, fast.variant)),
    ]
    return "".join(
        f"<div><small>{name}</small><b>{value}</b><p>{note}</p></div>" for name, value, note in tiles
    )


def _nice(top: float) -> float:
    """A step that gives three to six ticks up to `top`."""
    size = 10.0 ** math.floor(math.log10(top))
    return next(s * size / 10 for s in (2, 5, 10, 20, 50) if top / (s * size / 10) <= 6)


def _map(study: Study, rows: dict[str, Comparison], number: dict[str, int]) -> str:
    width, height, left, right, top, bottom = 860, 430, 62, 24, 18, 52
    slowest = max(r.seconds for r in rows.values()) * 1.1 or 1.0
    low = max(0.0, int(min(r.score for r in rows.values()) * 20 - 0.5) / 20)

    def x(value: float) -> float:
        return left + (width - left - right) * value / slowest

    def y(value: float) -> float:
        return top + (height - top - bottom) * (1.02 - value) / (1.02 - low)

    base = rows[study.baseline]
    out = [
        (f'<rect class="zone" x="{left}" y="{top}" width="{x(base.seconds) - left:.1f}" '
        f'height="{max(0.0, y(base.score) - top):.1f}"/>')
    ]
    step = _nice(slowest)
    ticks = [i * step for i in range(int(slowest / step) + 1)]
    for t in ticks:
        out.append(
            f'<text x="{x(t):.1f}" y="{height - bottom + 20}" text-anchor="middle">{t:g}</text>'
        )
    level_step = 0.05 if 1 - low <= 0.3 else 0.1 if 1 - low <= 0.6 else 0.2
    for i in range(int((1 - low) / level_step + 1e-9) + 1):
        level = 1 - i * level_step
        out.append(
            f'<line x1="{left}" x2="{width - right}" y1="{y(level):.1f}" y2="{y(level):.1f}"/>'
            f'<text x="{left - 8}" y="{y(level) + 4:.1f}" text-anchor="end">{level:.0%}</text>'
        )
    out.append(
        f'<text x="{(left + width - right) / 2}" y="{height - 8}" text-anchor="middle">'
        "1問にかかった平均時間（秒）　← 速い</text>"
    )
    # A number goes to the side of its dot that hides the fewest other dots and numbers.
    taken = [(x(r.seconds), y(r.score), 8.0) for r in rows.values()]
    for variant, r in rows.items():
        cx, cy = x(r.seconds), y(r.score)
        spots = [(cx + 16, cy), (cx - 16, cy), (cx, cy - 16), (cx, cy + 16)]
        spots += [(cx + dx, cy + dy) for dx in (14, -14) for dy in (14, -14)]

        def crowd(spot: tuple[float, float]) -> float:
            near = (((spot[0] - a) ** 2 + (spot[1] - b) ** 2) ** 0.5 for a, b, _ in taken)
            return sum(max(0.0, 17 - d) for d in near)

        tx, ty = min(spots, key=crowd)
        taken.append((tx, ty, 8.0))
        text = (
            f"{number[variant]} {study.variants[variant].title}｜正答率 {_percent(r.score)}"
            f"｜1問 {_time(r.seconds)}"
        )
        kind = "base" if variant == study.baseline else "other"
        out.append(
            f'<g class="{kind}" tabindex="0" data-tip="{escape(text)}">'
            f'<circle class="hit" cx="{cx:.1f}" cy="{cy:.1f}" r="14"/>'
            f'<circle class="dot" cx="{cx:.1f}" cy="{cy:.1f}" r="6"/>'
            f'<text class="tag" x="{tx:.1f}" y="{ty + 4.5:.1f}" text-anchor="middle">'
            f"{number[variant]}</text></g>"
        )
    return (
        f'<div class="wide"><svg class="map" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="横が時間、縦が正答率の図。同じ数字は下の表にあります。">{"".join(out)}</svg></div>'
    )


def _bars(study: Study, rows: dict[str, Comparison], number: dict[str, int]) -> str:
    slowest = max(r.seconds for r in rows.values()) or 1.0
    out = []
    for variant, r in rows.items():
        base = variant == study.baseline
        kind = "base" if base else "other"
        chips = '<span class="chip">基準</span>' if base else _chips(r)
        label = study.variants[variant]
        note = f"<small>{escape(label.description)}</small>" if label.description else ""
        out.append(
            f'<li class="{kind}"><i class="no">{number[variant]}</i>'
            f"<div class=who><b>{escape(label.title)}</b>{note}<p>{chips}</p></div>"
            "<div class=bars>"
            f'<p><span>正答率</span><i class=bar><u style="width:{r.score * 100:.1f}%"></u></i>'
            f"<b>{_percent(r.score)}</b></p>"
            f'<p><span>時間</span><i class="bar time"><u style="width:{r.seconds / slowest * 100:.1f}%">'
            f"</u></i><b>{_time(r.seconds)}</b></p></div></li>"
        )
    return f'<ol class="variants">{"".join(out)}</ol>'


def _range(value: float, ends: tuple[float, float], low: float, high: float, mid: float) -> str:
    """A dot with its range as percent positions, cut at the edges of the scale."""

    def at(v: float) -> float:
        return 100 * (min(max(v, low), high) - low) / (high - low)

    return (
        f'<i class="range"><s style="left:{at(mid):.1f}%"></s>'
        f'<u style="left:{at(ends[0]):.1f}%;width:{at(ends[1]) - at(ends[0]):.1f}%"></u>'
        f'<em style="left:{at(value):.1f}%"></em></i>'
    )


def _differences(study: Study, rows: dict[str, Comparison], number: dict[str, int]) -> str:
    others = {v: r for v, r in rows.items() if v != study.baseline}
    if not others:
        return ""
    reach = max(0.1, *(abs(e) for r in others.values() for e in r.gain_95))
    # One very slow variant must not flatten the others; its range is cut at the edge.
    slow = min(3.0, max(1.5, *(r.ratio_95[1] for r in others.values())))
    body = []
    for variant, r in others.items():
        gain = (
            f"{r.gain * 100:+.1f}ポイント（{r.gain_95[0] * 100:+.1f}〜{r.gain_95[1] * 100:+.1f}）"
        )
        ratio = f"{r.ratio:.2f}倍（{r.ratio_95[0]:.2f}〜{r.ratio_95[1]:.2f}）"
        name = _title(study, variant)
        body.append(
            f"<tr><td><i class=no>{number[variant]}</i>{name}</td>"
            f'<td class=plot tabindex=0 data-tip="{name}｜正答率の差 {gain}">'
            f"{_range(r.gain, r.gain_95, -reach, reach, 0)}</td>"
            f"<td class=n>{gain.replace('（', '<small>（').replace('）', '）</small>')}</td>"
            f'<td class=plot tabindex=0 data-tip="{name}｜時間 {ratio}">'
            f"{_range(r.ratio, r.ratio_95, 0, slow, 1)}</td>"
            f"<td class=n>{ratio.replace('（', '<small>（').replace('）', '）</small>')}</td></tr>"
        )
    return (
        "<section><h2>その差は、偶然ではないか</h2>"
        "<p>点は測った差、横線は「問題を選び直したら、このくらいは動く」という幅（95%範囲）です。"
        "<b>横線が真ん中の縦線にかかっていたら、差があるとは言い切れません。</b></p>"
        '<div class="wide"><table class="diff"><thead><tr><th>方式</th>'
        "<th>← 下がった｜上がった →</th><th class=n>正答率の差</th>"
        "<th>← 速い｜遅い →</th><th class=n>基準の何倍の時間か</th></tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table></div></section>"
    )


def _heat(study: Study, rows: dict[str, Comparison], number: dict[str, int]) -> str:
    used = [g for g in study.groups if any(t.group == g for t in study.trials)]
    if len(used) < 2:
        return ""
    parts = {g: compare(study, g) for g in used}
    head = "".join(
        f"<th>{escape(study.groups[g].title)}<small>{max(r.problems for r in part.values())}問"
        "</small></th>"
        for g, part in parts.items()
        if part
    )
    body = []
    for variant in rows:
        cells = []
        for g, part in parts.items():
            if not part:
                continue
            if variant not in part:
                cells.append("<td>-</td>")
                continue
            r = part[variant]
            shade = sum(r.score >= s for s in SHADES)
            text = (
                f"{study.variants[variant].title}｜{study.groups[g].title}"
                f"｜正答率 {_percent(r.score)}｜1問 {_time(r.seconds)}"
            )
            cells.append(
                f'<td class="h{shade}" tabindex=0 data-tip="{escape(text)}">{r.score:.0%}</td>'
            )
        name = f"<i class=no>{number[variant]}</i>{_title(study, variant)}"
        body.append(f"<tr><th>{name}</th>{''.join(cells)}</tr>")
    about = "".join(
        f"<dt>{escape(study.groups[g].title)}</dt><dd>{escape(study.groups[g].description)}</dd>"
        for g in used
        if study.groups[g].description
    )
    return (
        "<section><h2>得意な問題、苦手な問題</h2>"
        "<p>数字は問題の種類ごとの正答率です。色が目立つほど高い値です。"
        "問題数が少ない種類では、1問の差で大きく変わります。</p>"
        f'<div class="wide"><table class="heat"><thead><tr><th></th>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
        + (f"<details><summary>問題の種類の説明</summary><dl>{about}</dl></details>" if about else "")
        + "</section>"
    )


def _numbers(study: Study, rows: dict[str, Comparison], number: dict[str, int]) -> str:
    def tokens(value: float | None) -> str:
        return "-" if value is None else f"{value:,.0f}"

    body = "".join(
        f"<tr><td>{number[v]}</td><td>{escape(v)}</td><td>{_title(study, v)}</td>"
        + "".join(
            f"<td class=n>{cell}</td>"
            for cell in (
                r.problems,
                r.attempts,
                _percent(r.score),
                _time(r.seconds),
                tokens(r.think_tokens),
                tokens(r.output_tokens),
            )
        )
        + "</tr>"
        for v, r in rows.items()
    )
    names = ("問題", "回数", "正答率", "1問の時間", "考えた量", "書いた量の合計")
    head = "".join(f"<th class=n>{n}</th>" for n in names)
    facts = "".join(
        f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in study.environment.items()
    )
    return (
        "<section><h2>細かい数字と条件</h2><details><summary>すべての数字を表で見る</summary>"
        f'<div class="wide"><table><thead><tr><th>番号</th><th>記号</th><th>方式</th>{head}</tr>'
        f"</thead><tbody>{body}</tbody></table></div>"
        "<p class=note>考えた量と書いた量の単位はトークンです。</p></details>"
        f"<details><summary>測った条件</summary><dl>{facts}</dl></details></section>"
    )


def render(study: Study) -> str:
    rows = dict(
        sorted(compare(study).items(), key=lambda item: (-item[1].score, item[1].seconds))
    )
    number = {variant: n for n, variant in enumerate(rows, 1)}
    steps = "".join(
        f"<li><b>{escape(s.title)}</b>{escape(s.description)}</li>" for s in study.steps or STEPS
    )
    limits = [*study.limits]
    if study.left_out:
        limits.append(f"サーバーのエラーで終わった{study.left_out}回は、数えていません。")
    if len(rows) > 3:
        limits.append(
            f"{len(rows)}方式を一度に比べたので、偶然よく見える方式が混ざることがあります。"
            "良かった方式は、新しい問題でもう一度確かめる必要があります。"
        )
    if missing := [v for v, r in rows.items() if r.problems < rows[study.baseline].problems]:
        names = "、".join(study.variants[v].title for v in missing)
        limits.append(f"一部の問題だけを解いた方式があります: {names}。")
    lead = f"<p class=lead>{escape(study.summary)}</p>" if study.summary else ""
    return (
        '<!DOCTYPE html>\n<html lang="ja"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(study.title)}</title><style>{STYLE}</style></head><body><main>"
        f"<header><p class=note>{escape(study.title)}　{escape(study.date)}</p>"
        f"<h1>{escape(headline(study, rows))}</h1>{lead}</header>"
        f"<section class=tiles>{_tiles(study, rows)}</section>"
        f"<section><h2>何を調べたのか</h2><p>{escape(study.question)}</p>"
        f"<ol class=flow>{steps}</ol></section>"
        "<section><h2>速さと正しさの地図</h2>"
        "<p>1つの点が1つの方式です。<b>左にあるほど速く、上にあるほど正しい</b>ので、"
        "左上が理想です。色のついた範囲は、基準より速くて正しい場所です。"
        "数字は、次の一覧の番号と同じです。</p>"
        '<p class=legend><span class=base><i class=key></i>基準</span>'
        "<span class=other><i class=key></i>比べた方式</span></p>"
        f"{_map(study, rows, number)}</section>"
        "<section><h2>方式ごとの結果</h2><p>正答率が高い順です。"
        "正答率の棒は長いほど良く、時間の棒は短いほど良い結果です。</p>"
        f"{_bars(study, rows, number)}</section>"
        f"{_differences(study, rows, number)}{_heat(study, rows, number)}"
        "<section><h2>この結果から言えないこと</h2>"
        f"<ul>{''.join(f'<li>{escape(x)}</li>' for x in limits)}</ul></section>"
        "<section><h2>言葉の意味</h2><dl><dt>基準</dt><dd>比べるもとになる方式。"
        "ほかの方式は、これより良いか悪いかで見ます。</dd>"
        "<dt>正答率</dt><dd>解いた問題のうち、正解した割合。</dd>"
        "<dt>95%範囲</dt><dd>同じ種類の別の問題で測り直したとき、差がどのくらい動きそうかの幅。"
        "狭いほど、確かな結果です。</dd>"
        "<dt>差は不明</dt><dd>「同じ」という意味ではありません。"
        "この問題数では、差があるともないとも言えないという意味です。</dd>"
        "<dt>トークン</dt><dd>AIが文章を読み書きするときの単位。英語なら1語くらいです。"
        "多いほど時間がかかります。</dd></dl></section>"
        f"{_numbers(study, rows, number)}</main><div id=tip role=status hidden></div>"
        f"<script>{SCRIPT}</script></body></html>\n"
    )


def render_index(studies: list[Study]) -> str:
    """The list of all studies, newest first."""
    items = []
    for study in sorted(studies, key=lambda s: (s.date, s.id), reverse=True):
        rows = compare(study)
        items.append(
            f'<section><p class=note>{escape(study.date)}　{rows[study.baseline].problems}問、'
            f'{len(rows)}方式</p><h2><a href="{escape(study.id)}/report.html">'
            f"{escape(study.title)}</a></h2><p>{escape(headline(study, rows))}</p></section>"
        )
    return (
        '<!DOCTYPE html>\n<html lang="ja"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>測定結果の一覧</title><style>{STYLE}</style></head><body><main>"
        f"<header><h1>測定結果の一覧</h1></header>{''.join(items)}</main></body></html>\n"
    )
