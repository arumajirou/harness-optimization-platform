"""Structural checks for systemd units: routers must never own workers (Task 6)."""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.gen_systemd_units import expand_template, validate_units  # noqa: E402

DEPLOY_SYSTEMD = REPO_ROOT / "deploy" / "systemd"
_DANGEROUS = re.compile(r"^(BindsTo|PartOf|Requires|Wants|Requisite)=.*model-worker", re.MULTILINE)


def test_router_units_have_no_worker_dependency():
    router_units = sorted(DEPLOY_SYSTEMD.glob("*router*.service"))
    assert router_units, "router unit templates must exist"
    for unit in router_units:
        text = unit.read_text(encoding="utf-8")
        assert not _DANGEROUS.search(text), f"{unit.name} must not depend on model workers"


def test_worker_unit_killmode_mixed():
    text = (DEPLOY_SYSTEMD / "model-worker@.service").read_text(encoding="utf-8")
    assert "KillMode=mixed" in text
    assert "[Service]" in text
    assert "%i" in text  # instance template for model name


def test_validate_units_clean_tree():
    assert validate_units(DEPLOY_SYSTEMD) == []


def test_validate_units_catches_violation(tmp_path):
    (tmp_path / "opencode-router.service").write_text(
        "[Unit]\nBindsTo=model-worker@qwen4.service\n\n[Service]\nExecStart=/bin/true\n",
        encoding="utf-8",
    )
    (tmp_path / "model-worker@.service").write_text(
        "[Service]\nExecStart=/bin/true\n", encoding="utf-8"  # missing KillMode
    )
    violations = validate_units(tmp_path)
    assert len(violations) == 2
    assert any("opencode-router" in v for v in violations)
    assert any("KillMode" in v for v in violations)


def test_template_expansion():
    text = "[Service]\nExecStart=/usr/bin/basalt --model %i\n"
    assert expand_template(text, "qwen4") == "[Service]\nExecStart=/usr/bin/basalt --model qwen4\n"
