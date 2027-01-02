"""Tests for scripts/check_docs.py (reproducible docs link/YAML checks)."""

from __future__ import annotations

import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[3]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts import check_docs


def test_broken_relative_link_is_reported(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text(
        "参照 [x](./nope.md) と [y](../missing.md)。\n", encoding="utf-8"
    )
    checked, missing = check_docs.scan_markdown_links(tmp_path)
    assert checked == 2
    assert len(missing) == 2
    assert any("nope.md" in entry for entry in missing)
    assert any("missing.md" in entry for entry in missing)


def test_valid_links_pass(tmp_path):
    docs = tmp_path / "docs"
    sub = tmp_path / "sub"
    docs.mkdir()
    sub.mkdir()
    (docs / "b.md").write_text("b\n", encoding="utf-8")
    (sub / "c.md").write_text("c\n", encoding="utf-8")
    (docs / "a.md").write_text(
        "[ok](./b.md) と [up](../sub/c.md) と [ext](https://example.com/x) 後。\n",
        encoding="utf-8",
    )
    checked, missing = check_docs.scan_markdown_links(tmp_path)
    assert checked == 2
    assert missing == []


def test_yaml_parse_reports_bad_file(tmp_path):
    (tmp_path / "good.yaml").write_text("a: 1\nb:\n  - x\n", encoding="utf-8")
    (tmp_path / "bad.yaml").write_text("a: [unclosed\n", encoding="utf-8")
    parsed, failures = check_docs.parse_yaml_files(tmp_path)
    assert parsed == 1
    assert len(failures) == 1
    assert "bad.yaml" in failures[0]


def test_links_inside_code_are_not_counted(tmp_path):
    (tmp_path / "real.md").write_text("r\n", encoding="utf-8")
    (tmp_path / "a.md").write_text(
        "# 例\n\n```md\n[x](./nope.md)\n```\n\nインライン `code [y](./nope.md)`。\n[z](./real.md)\n",
        encoding="utf-8",
    )
    checked, missing = check_docs.scan_markdown_links(tmp_path)
    assert checked == 1
    assert missing == []


def test_directory_without_links_reports_zero_checked(tmp_path):
    (tmp_path / "plain.md").write_text("リンクなしの文書。\n", encoding="utf-8")
    checked, missing = check_docs.scan_markdown_links(tmp_path)
    assert checked == 0
    assert missing == []


def test_empty_directory_yields_zero(tmp_path):
    assert check_docs.scan_markdown_links(tmp_path) == (0, [])
    assert check_docs.parse_yaml_files(tmp_path) == (0, [])


def test_unclosed_fence_warning(tmp_path):
    """Unclosed fence should be detected and reported as warning."""
    docs = tmp_path / "docs"
    docs.mkdir()
    # File with unclosed fence
    (docs / "bad_fence.md").write_text(
        "# Example\n\n```python\nprint('hello')\n\nNo closing fence.\n",
        encoding="utf-8",
    )
    # File with properly closed fence
    (docs / "good_fence.md").write_text(
        "# Example\n\n```python\nprint('hello')\n```\n\nDone.\n",
        encoding="utf-8",
    )
    unclosed = check_docs.check_unclosed_fences(tmp_path)
    assert len(unclosed) == 1
    assert "bad_fence.md" in unclosed[0]
    assert "good_fence.md" not in unclosed[0]
