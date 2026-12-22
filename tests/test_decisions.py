"""Recorded decisions, missing sources and the "keep earlier approvals?" question of platform init.

Layer: tests. Uses the fake package plus the synthetic vendor driver (``tests/fixtures/vendor``); scripted
answers stand in for the engineer (tests only).
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from tamga.constants import PLATFORM_MANIFEST_FILENAME
from tamga.core.device import AccessModel, DeviceKind
from tamga.core.exit_codes import ExitCode
from tamga.core.tool_names import ToolName
from tamga.platform.build import load_package, width_status
from tamga.platform.check import check_package
from tamga.platform.init import InitOptions, InitOutcome, run_init
from tamga.platform.prompter import ScriptedPrompter
from tests import fake_package
from tests.test_width_rules import VENDOR

WIDTHS_YES = {**fake_package.CONFIRMING_ANSWERS, "register data widths": "yes", "address_width_bits": "no"}


def _init(root: Path, answers: dict[str, str | None]) -> tuple[InitOutcome, ScriptedPrompter]:
    # the "keep these approvals?" question quotes earlier questions, so its key must be matched first
    keep = {k: v for k, v in answers.items() if k == "Keep these approvals"}
    prompter = ScriptedPrompter({**keep, **{k: v for k, v in answers.items() if k not in keep}})
    opts = InitOptions(root, False, fake_package.DEVICE, None, DeviceKind.PERIPHERAL_IC, AccessModel.SPI)
    return run_init(opts, prompter), prompter


@pytest.fixture
def confirmed(tmp_path: Path) -> Path:
    root = fake_package.write_fake_package(tmp_path / "pkg")
    shutil.copy(VENDOR / "fake_vendor.c", root / "fake_vendor.c")
    out, _ = _init(root, WIDTHS_YES)
    assert out.exit_code is ExitCode.OK, out.report
    return root


def _widths(root: Path) -> list[str]:
    ra = load_package(root).manifest.devices[0].register_addressing
    return [o.register_name for o in ra.data_width_overrides] if ra else []


def test_one_decision_record_referenced_by_every_width(confirmed: Path) -> None:
    text = (confirmed / PLATFORM_MANIFEST_FILENAME).read_text(encoding="utf-8")
    manifest = load_package(confirmed).manifest
    widths = [d for d in manifest.decisions if any(a.endswith("data_width_overrides") for a in d.applies_to)]
    assert len(widths) == 1 and len(_widths(confirmed)) >= 5
    # the vendor code lines are written once (in the decision), plus the source entry: not once per register
    assert text.count("file: fake_vendor.c") == 2 and text.count("path: fake_vendor.c") == 1
    assert text.count("origin: user_input") <= 3  # device facts only; width confirmations are the decision
    assert text.count(f"decision_id: {widths[0].id}") == len(_widths(confirmed))


def test_missing_vendor_code_on_reinit_drops_widths_and_their_decision(confirmed: Path) -> None:
    assert _widths(confirmed)
    (confirmed / "fake_vendor.c").unlink()
    out, prompter = _init(confirmed, {**WIDTHS_YES, "Keep these approvals": "yes"})
    assert out.exit_code is ExitCode.OK
    assert out.manifest is not None
    ra = out.manifest.devices[0].register_addressing
    # the old widths are gone; init proposed again from what is left (the data sheet layout alone: heuristic)
    for o in ra.data_width_overrides if ra else []:
        resolved = out.manifest.resolve(o.data_width_bits.provenance)
        assert o.data_width_bits.provenance.method.value == "heuristic"  # type: ignore[union-attr]
        assert "fake_vendor.c" not in str(resolved)
    assert any("register data widths" in q.question and "0 corroborated" in q.question for q in prompter.log)
    assert not any(
        any(b.file == "fake_vendor.c" for b in d.shared_bases)  # type: ignore[union-attr]
        for d in out.manifest.decisions
    )
    dropped = next(w for w in out.report.warnings if "not carried over because their source is missing" in w)
    assert "fake_vendor.c (not present)" in dropped and "data width(s)" in dropped


def test_hand_edited_platform_yaml_cannot_revive_widths_of_a_missing_source(confirmed: Path) -> None:
    from tamga.platform.build import build_register_database
    from tamga.platform.registries import default_registries

    (confirmed / "fake_vendor.c").write_text("/* changed */\n", encoding="utf-8")
    pkg = load_package(confirmed)
    reg = next(
        r
        for r in build_register_database(pkg, default_registries()).database.registers(
            package_id=pkg.id, device_id=fake_package.DEVICE
        )
        if r.name == "FKAFECON"
    )
    width, why = width_status(pkg, reg)
    assert width is None and why is not None
    assert "fake_vendor.c (sha256 differs from platform.yaml)" in why
    (confirmed / "fake_vendor.c").unlink()
    pkg = load_package(confirmed)
    assert "fake_vendor.c (not present)" in (width_status(pkg, reg)[1] or "")
    report = check_package(confirmed)
    assert any(i.code.value == "SOURCE_NOT_FOUND" and "fake_vendor.c (not present)" in i.message for i in report.issues)


def test_lookup_reports_why_a_recorded_width_is_not_used(confirmed: Path, tmp_path: Path) -> None:
    from tamga.tools.context import load_context
    from tests import tool_project as tp
    from tests.test_tool_registers import call

    (confirmed / "fake_vendor.c").unlink()
    ctx = load_context(tp.project(tmp_path / "proj", [{"path": str(confirmed), "device": fake_package.DEVICE}]))
    out = call(ctx, ToolName.REGISTER_LOOKUP, name="FKAFECON")
    assert out["items"][0]["data_width"] is None
    warning = next(w for w in out["warnings"] if w["code"] == "FACT_MISSING")
    assert "fake_vendor.c (not present)" in warning["message"]
    info = call(ctx, ToolName.PLATFORM_INFO)
    assert "source missing: fake_vendor.c (not present)" in info["items"][0]["missing_facts"]


def test_reinit_lists_earlier_approvals_with_dates_and_asks(confirmed: Path) -> None:
    _, prompter = _init(confirmed, {**WIDTHS_YES, "Keep these approvals": "yes"})
    question = next(q for q in prompter.log if "Keep these approvals?" in q.question).question
    decision = next(d for d in load_package(confirmed).manifest.decisions if d.id.startswith("data-widths-"))
    assert f"decision {decision.id}" in question and f"{decision.given_at:%Y-%m-%d %H:%M} UTC" in question
    assert "device FAKE-AFE1 kind = peripheral_ic" in question
    later = [q.question for q in prompter.log if "Keep these approvals?" not in q.question]
    assert not any("register data widths" in q for q in later)  # kept: not asked again
    assert _widths(confirmed)


def test_declining_earlier_approvals_starts_over(confirmed: Path) -> None:
    answers = {**WIDTHS_YES, "Keep these approvals": "no", "register data widths": "no"}
    out, prompter = _init(confirmed, answers)
    assert out.exit_code is ExitCode.OK
    asked = [q.question for q in prompter.log if "Keep these approvals?" not in q.question]
    assert any("register data widths" in q for q in asked) and any("naming prefixes" in q for q in asked)
    assert _widths(confirmed) == []
    assert any(w.startswith("earlier approvals discarded on request") for w in out.report.warnings)


def test_decision_references_are_checked(confirmed: Path) -> None:
    path = confirmed / PLATFORM_MANIFEST_FILENAME
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    decision = next(d for d in data["decisions"] if d["id"].startswith("data-widths-"))
    good = yaml.safe_dump(data, sort_keys=False)
    decision["id"] = "renamed"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(Exception, match="unknown decision"):
        load_package(confirmed)
    # a corroborated width whose decision no longer brings a second file is invalid
    data = yaml.safe_load(good)
    for d in data["decisions"]:
        if d["id"].startswith("data-widths-"):
            d["shared_bases"] = []
    for o in data["devices"][0]["register_addressing"]["data_width_overrides"]:
        prov = o["data_width_bits"]["provenance"]
        if prov["method"] == "corroborated":
            prov["based_on"] = [b for b in prov["based_on"] if b.get("source_kind") != "pdf_datasheet"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(Exception, match="two different files"):
        load_package(confirmed)


def test_decision_record_shape() -> None:
    from tamga.core.platform_package import DecisionRecord
    from tests.factories import pdf_prov, user_prov

    rec = DecisionRecord(
        id="bus-max-clock-hz-20260101t000000z",
        question="accept bus_protocol.max_clock_hz = 1 [FAKE-IC datasheet Rev. Z, s. 2]?",
        answer="yes",
        given_at=datetime(2026, 1, 1, tzinfo=UTC),
        shared_bases=[pdf_prov()],
    )
    assert rec.confirmation().origin == "user_input" and rec.id in rec.confirmation().context
    with pytest.raises(ValidationError, match="document provenances"):
        DecisionRecord(id="x", question="q", answer="yes", given_at=rec.given_at, shared_bases=[user_prov()])
