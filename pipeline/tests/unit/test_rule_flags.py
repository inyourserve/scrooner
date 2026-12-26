"""The ONE flag module (common/rule_flags.py) and the workflow dispatch plumbing."""

import re
from pathlib import Path

import pytest

from scrooner_pipeline.common import rule_flags as rf

ROOT = Path(__file__).resolve().parents[3]


# ------------------------------------------------------------------ the module
@pytest.mark.unit
def test_default_is_off_for_every_registered_rule():
    for rule_id in rf.RULES:
        assert rf.rule_mode(rule_id, {}) == rf.OFF
        assert not rf.rule_enabled(rule_id, {}) and not rf.rule_dry_run(rule_id, {})


@pytest.mark.unit
def test_lane2_and_lane3_ids_do_not_crash_lane1_stages():
    env = {
        rf.ENV_ENABLED: "ttm.age_guard@1, ttm.age_guard@2 mcap.share_basis_guard@1",
        rf.ENV_DRYRUN: "ttm.consecutive_window@1",
    }
    # the incident: a dispatch naming another lane's rule used to raise in lane-1 code
    assert rf.rule_enabled(rf.RULE_PERIODIC_FORM_ONLY, env) is False
    assert rf.rule_mode("ttm.age_guard@1", env) == rf.ON
    assert rf.rule_mode("ttm.consecutive_window@1", env) == rf.DRY_RUN


@pytest.mark.unit
def test_every_rule_of_the_three_lanes_named_by_the_chief_is_registered():
    needed = {
        "ttm.consecutive_window@1",
        "ttm.age_guard@1",
        "ttm.age_guard@2",
        "pershare.balance_sheet_date_anchor@1",  # lane 2
        "employee_count.no_yfinance_tier@1",
        "debt.total_debt_consistency@1",
        "revenue.total_disagreement@1",  # lane 3
        "oi.derived_not_face@1",
        "mcap.share_basis_guard@1",
        "scale.unit_plausibility@1",
        "currency.non_usd_price_ratio@1",
        "source.periodic_form_only@1",
        "dedupe.matching_copies@1",
        "entity.shared_accession_primary_filer@1",  # lane 1
        "identity.cik_name_ticker@1",
    }
    assert needed <= set(rf.RULES)
    assert all(re.match(rf.RULE_ID_PATTERN, r) for r in rf.RULES)


@pytest.mark.unit
def test_typos_and_ambiguity_stop_the_run():
    with pytest.raises(ValueError, match="unregistered"):
        rf.enabled_rules({rf.ENV_ENABLED: "ttm.age_gaurd@1"})
    with pytest.raises(ValueError, match="malformed"):
        rf.enabled_rules({rf.ENV_DRYRUN: "no version"})
    with pytest.raises(ValueError, match="both"):
        rf.rule_mode(
            "ttm.age_guard@1",
            {rf.ENV_ENABLED: "ttm.age_guard@1", rf.ENV_DRYRUN: "ttm.age_guard@1"},
        )
    with pytest.raises(ValueError):
        rf.rule_mode("made.up@1", {})


@pytest.mark.unit
def test_dry_run_is_off_for_a_rule_without_a_dry_run_path():
    env = {
        rf.ENV_DRYRUN: "entity.shared_accession_primary_filer@1,source.periodic_form_only@1"
    }
    assert rf.rule_mode("entity.shared_accession_primary_filer@1", env) == rf.OFF
    assert rf.rule_mode("source.periodic_form_only@1", env) == rf.DRY_RUN


@pytest.mark.unit
def test_dispatch_text_round_trip():
    assert rf.env_lines("") == [] and rf.env_lines(None) == []
    lines = rf.env_lines(
        "on:ttm.age_guard@1,source.periodic_form_only@1 dry_run:dedupe.matching_copies@1"
    )
    assert lines == [
        "SCROONER_RULES_ENABLED=source.periodic_form_only@1,ttm.age_guard@1",
        "SCROONER_RULES_DRYRUN=dedupe.matching_copies@1",
    ]
    for bad in (
        "ttm.age_guard@1",
        "yes:ttm.age_guard@1",
        "on:ttm.age_guard@1 dry_run:ttm.age_guard@1",
        "on:nope@1",
    ):
        with pytest.raises(ValueError):
            rf.env_lines(bad)
    assert rf.main(["--dispatch", "on:nope@1"]) == 2


# ---------------------------------------------------------------- the workflow
WF = ROOT / ".github" / "workflows" / "pipeline-recompute.yml"
READING_DRY_RUN = "SCROONER_RULES_DRYRUN: ${{ vars.PROOF_INDEPENDENT_READING == 'dry_run' && 'proof.independent_reading@1' || '' }}"


@pytest.mark.unit
def test_recompute_workflow_has_the_rules_input_and_validates_it_in_every_job():
    text = WF.read_text()
    assert re.search(
        r"^      rules:\n        description: .*\n        default: \"\"", text, re.M
    )
    # every job that syncs the environment (all five) resolves the flags right after
    assert (
        text.count("- run: uv sync --project pipeline --locked")
        == text.count("- name: Resolve rule flags")
        == 5
    )
    assert text.count("python -m scrooner_pipeline.common.rule_flags --dispatch") == 5
    assert text.count('>> "$GITHUB_ENV"') == 5
    # the nightly and the other scheduled workflows never set the flags. The one exception moves no value: the committed
    # storage switch of the hand-off writers (common/handoff.py), which may name handoff.storage@1 and nothing else
    switch = re.compile(r'^\s*SCROONER_RULES_ENABLED: "(handoff\.storage@1)?"$', re.M)
    writers = {
        "resolver-data-refresh.yml",
        "resolver-rediff.yml",
        "top100-flow.yml",
        "pipeline-orchestrator.yml",
        "tag-library-learn.yml",
    }
    # the second exception also moves no value: the proof jobs' dry run of the independent reading
    proof_jobs = {
        "pipeline-orchestrator.yml": 2,
        "pipeline-orchestrator-reprove.yml": 1,
    }
    for other in (ROOT / ".github" / "workflows").glob("*.yml"):
        if other.name != "pipeline-recompute.yml":
            text = other.read_text()
            assert text.count(READING_DRY_RUN) == proof_jobs.get(other.name, 0), (
                other.name
            )
            text = text.replace(READING_DRY_RUN, "")
            if other.name == "pipeline-recalc.yml":
                # founder 2026-12-26: the drain PLAN runs the selector as top100_flow.sh does; its step has no --apply,
                # so every company is rolled back. Exactly one such line, inside that step, plus the hand-off switch.
                drain = text.split("- name: Drain plan", 1)[1].split("- name: Resolver", 1)[0]
                flag = '          SCROONER_RULES_ENABLED: "company_tag_map.select@1"\n'
                assert text.count(flag) == 1 and flag in drain
                assert not re.search(r"(?m)^[^#]*\s--apply", drain)
                text = switch.sub("", text.replace(flag, ""))
            if other.name in writers:
                text = switch.sub("", text)
            assert "SCROONER_RULES" not in text, other.name


@pytest.mark.unit
def test_chief_ruling_lane2_ids_and_the_unevidenced_zero_mapping():
    for rid in (
        "ttm.consecutive_window@1",
        "ttm.age_guard@2",
        "pershare.balance_sheet_date_anchor@1",
        "tsy.stale_component@1",
    ):
        assert rid in rf.RULES and rf.RULES[rid].dry_run
    # tsy.unevidenced_zero@1 is NOT a separate id: it is RF-08 composite.unknown_not_zero@1
    assert "tsy.unevidenced_zero@1" not in rf.RULES
    assert rf.RULES["composite.unknown_not_zero@1"].rf == "RF-08"
    assert (
        rf.rule_mode(
            "composite.unknown_not_zero@1",
            {rf.ENV_DRYRUN: "composite.unknown_not_zero@1"},
        )
        == rf.DRY_RUN
    )
    with pytest.raises(ValueError, match="unregistered"):
        rf.enabled_rules({rf.ENV_ENABLED: "tsy.unevidenced_zero@1"})
    assert not hasattr(rf.Rule("a.b@1", "-", "x", False, "w"), "dry_run_only")


@pytest.mark.unit
def test_cash_flow_slot_rules_are_registered_and_off_by_default():
    for rule_id in ("slot.cf_cfo@1", "slot.cf_buybacks@1"):
        assert rule_id in rf.RULES
        assert rf.rule_mode(rule_id, {}) == rf.OFF
        assert rf.rule_enabled(rule_id, {rf.ENV_ENABLED: rule_id})
    # enabling one never enables the other
    assert not rf.rule_enabled("slot.cf_buybacks@1", {rf.ENV_ENABLED: "slot.cf_cfo@1"})


@pytest.mark.unit
def test_release_package_slot_rules_are_registered_and_off_by_default():
    ids = (
        "slot.capex@1",
        "slot.d_and_a@1",
        "slot.cash_and_equivalents@1",
        "slot.total_debt@1",
    )
    for rule_id in ids:
        assert rule_id in rf.RULES
        assert rf.rule_mode(rule_id, {}) == rf.OFF
        assert rf.rule_enabled(rule_id, {rf.ENV_ENABLED: rule_id})
        others = ",".join(i for i in ids if i != rule_id)
        assert not rf.rule_enabled(rule_id, {rf.ENV_ENABLED: others})


@pytest.mark.unit
def test_income_statement_and_balance_sheet_slot_rules_are_registered_and_off_by_default():
    ids = (
        "slot.bs_total_liabilities@1",
        "slot.is_net_income@1",
        "slot.is_operating_income@1",
        "slot.is_revenue@1",
        "slot.is_revenue_tagged_total_sum@1",
    )
    for rule_id in ids:
        assert rule_id in rf.RULES
        assert rf.rule_mode(rule_id, {}) == rf.OFF
        assert rf.rule_enabled(rule_id, {rf.ENV_ENABLED: rule_id})
        others = ",".join(i for i in ids if i != rule_id)
        assert not rf.rule_enabled(rule_id, {rf.ENV_ENABLED: others})
    # dry_run is only honoured for rules with a real dry-run path: none of these have one
    assert (
        rf.rule_mode("slot.is_revenue@1", {rf.ENV_DRYRUN: "slot.is_revenue@1"})
        == rf.OFF
    )


@pytest.mark.unit
def test_the_proof_dry_run_line_names_a_rule_with_a_dry_run_path():
    rule_id = READING_DRY_RUN.split("'")[3]
    assert rf.rule_mode(rule_id, {rf.ENV_DRYRUN: rule_id}) == rf.DRY_RUN
    assert rf.rule_mode(rule_id, {rf.ENV_DRYRUN: ""}) == rf.OFF
    # top100_flow.sh overrides the enabled list; the dry-run list passes through to its proof steps
    assert (
        "SCROONER_RULES_DRYRUN" not in (ROOT / "scripts" / "top100_flow.sh").read_text()
    )
