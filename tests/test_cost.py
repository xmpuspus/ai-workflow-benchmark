"""Tests for awb/analysis/cost.py and the cost CLI command."""

from __future__ import annotations

import json

from click.testing import CliRunner

from awb.analysis.cost import build_cost_report
from awb.cli import cli
from awb.commands.cost_cmd import cost
from awb.core.config import (
    RunCost,
    RunEnvironment,
    RunMetrics,
    RunOutcome,
    RunQuality,
    RunResult,
)


def _make_result(
    task_id,
    tool,
    success=True,
    cost_usd=1.0,
    input_tokens=1000,
    output_tokens=500,
    score=100,
    max_score=100,
    estimated_credits=None,
):
    return RunResult(
        task_id=task_id,
        tool=tool,
        run_id="test-run",
        timestamp="2026-01-01T00:00:00Z",
        outcome=RunOutcome(
            success=success, partial_credit_score=score, partial_credit_max=max_score
        ),
        metrics=RunMetrics(),
        cost=RunCost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=cost_usd,
            estimated_credits=estimated_credits,
        ),
        quality=RunQuality(),
        environment=RunEnvironment(os="darwin", hardware="test"),
    )


def _write_result_file(dir_path, result: RunResult):
    fname = f"{result.task_id}_{result.tool}.json"
    data = {
        "task_id": result.task_id,
        "tool": result.tool,
        "run_id": result.run_id,
        "timestamp": result.timestamp,
        "outcome": {
            "success": result.outcome.success,
            "partial_credit_score": result.outcome.partial_credit_score,
            "partial_credit_max": result.outcome.partial_credit_max,
        },
        "cost": {
            "input_tokens": result.cost.input_tokens,
            "output_tokens": result.cost.output_tokens,
            "estimated_cost_usd": result.cost.estimated_cost_usd,
            **(
                {"estimated_credits": result.cost.estimated_credits}
                if result.cost.estimated_credits is not None
                else {}
            ),
        },
    }
    (dir_path / fname).write_text(json.dumps(data))


class TestBuildCostReport:
    def test_cost_aggregation_math(self):
        results = [
            _make_result(
                "BF-001", "tool-a", success=True, cost_usd=1.0, input_tokens=1000, output_tokens=500
            ),
            _make_result(
                "CR-001",
                "tool-a",
                success=True,
                cost_usd=2.0,
                input_tokens=2000,
                output_tokens=1000,
            ),
            _make_result(
                "DB-001", "tool-a", success=False, cost_usd=0.5, input_tokens=500, output_tokens=100
            ),
        ]

        reports = build_cost_report(results)

        assert len(reports) == 1
        r = reports[0]
        assert r.tool == "tool-a"
        assert r.n_tasks == 3
        assert r.n_solved == 2
        assert r.total_cost_usd == 3.5
        assert r.cost_per_task == round(3.5 / 3, 4)
        # cost_per_solved is total spend (waste included) / n_solved: 3.5 / 2
        assert r.cost_per_solved == 1.75
        assert r.wasted_cost_usd == 0.5
        assert r.total_tokens == 5100
        # tokens_per_solved likewise uses total tokens across all tasks: 5100 / 2
        assert r.tokens_per_solved == 2550.0

    def test_cost_per_solved_none_when_zero_solved(self):
        results = [
            _make_result("BF-001", "tool-b", success=False, cost_usd=0.3),
            _make_result("CR-001", "tool-b", success=False, cost_usd=0.4),
        ]

        reports = build_cost_report(results)

        r = reports[0]
        assert r.n_solved == 0
        assert r.cost_per_solved is None
        assert r.tokens_per_solved is None
        assert r.wasted_cost_usd == round(0.7, 4)

    def test_grouped_by_tool(self):
        results = [
            _make_result("BF-001", "tool-a", success=True, cost_usd=1.0),
            _make_result("BF-001", "tool-b", success=True, cost_usd=5.0),
        ]

        reports = build_cost_report(results)

        tools = {r.tool for r in reports}
        assert tools == {"tool-a", "tool-b"}

    def test_sorted_cheapest_per_solved_first(self):
        results = [
            _make_result("BF-001", "expensive", success=True, cost_usd=10.0),
            _make_result("BF-001", "cheap", success=True, cost_usd=1.0),
        ]

        reports = build_cost_report(results)

        assert [r.tool for r in reports] == ["cheap", "expensive"]

    def test_none_cost_per_solved_sorts_last(self):
        results = [
            _make_result("BF-001", "all-failed", success=False, cost_usd=1.0),
            _make_result("BF-001", "solved", success=True, cost_usd=10.0),
        ]

        reports = build_cost_report(results)

        assert [r.tool for r in reports] == ["solved", "all-failed"]
        assert reports[-1].cost_per_solved is None

    def test_empty_results_returns_empty_list(self):
        assert build_cost_report([]) == []

    def test_native_credit_totals_are_reported(self):
        results = [
            _make_result(
                "BF-001",
                "codex-cli",
                success=True,
                cost_usd=0.4,
                estimated_credits=10.0,
            ),
            _make_result(
                "BF-002",
                "codex-cli",
                success=False,
                cost_usd=0.2,
                estimated_credits=5.0,
            ),
        ]

        report = build_cost_report(results)[0]

        assert report.total_credits == 15.0
        assert report.credits_per_solved == 15.0
        assert report.wasted_credits == 5.0


class TestCostCommand:
    def test_text_format_shows_cheapest_tool(self, tmp_path):
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        _write_result_file(run_dir, _make_result("BF-001", "tool-a", success=True, cost_usd=1.0))
        _write_result_file(run_dir, _make_result("BF-001", "tool-b", success=True, cost_usd=5.0))

        runner = CliRunner()
        result = runner.invoke(cost, [str(run_dir)])
        assert result.exit_code == 0
        assert "tool-a" in result.output

    def test_json_format_emits_cost_reports(self, tmp_path):
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        _write_result_file(run_dir, _make_result("BF-001", "tool-a", success=True, cost_usd=1.0))

        runner = CliRunner()
        result = runner.invoke(cost, [str(run_dir), "--format", "json"])
        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload[0]["tool"] == "tool-a"
        assert payload[0]["cost_per_solved"] == 1.0

    def test_all_failed_edge_shows_warning_not_crash(self, tmp_path):
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        _write_result_file(run_dir, _make_result("BF-001", "tool-a", success=False, cost_usd=1.0))

        runner = CliRunner()
        result = runner.invoke(cost, [str(run_dir)])
        assert result.exit_code == 0
        assert "no cost-per-solved" in result.output.lower()

    def test_empty_run_dir_exits_nonzero(self, tmp_path):
        run_dir = tmp_path / "run"
        run_dir.mkdir()

        runner = CliRunner()
        result = runner.invoke(cost, [str(run_dir)])
        assert result.exit_code == 1

    def test_multiple_run_dirs_combined(self, tmp_path):
        dir_1 = tmp_path / "run1"
        dir_1.mkdir()
        _write_result_file(dir_1, _make_result("BF-001", "tool-a", success=True, cost_usd=1.0))
        dir_2 = tmp_path / "run2"
        dir_2.mkdir()
        _write_result_file(dir_2, _make_result("CR-001", "tool-a", success=True, cost_usd=2.0))

        runner = CliRunner()
        result = runner.invoke(cost, [str(dir_1), str(dir_2), "--format", "json"])
        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload[0]["n_tasks"] == 2


def test_build_cost_report_tolerates_none_cost_fields():
    # Deserialized JSON can carry present-but-null cost fields; the report
    # must treat them as zero, not crash on None arithmetic.
    results = [
        _make_result(
            "BF-001", "toolx", success=True, cost_usd=None, input_tokens=None, output_tokens=None
        ),
        _make_result("BF-002", "toolx", success=False, cost_usd=2.0),
    ]
    reports = build_cost_report(results)
    assert len(reports) == 1
    r = reports[0]
    assert r.total_cost_usd == 2.0
    assert r.wasted_cost_usd == 2.0
    assert r.cost_per_solved == 2.0


def _write_cost(directory, tool, fields, success=True):
    _write_result_file(directory, _make_result("sum", tool, success=success))
    path = directory / f"sum_{tool}.json"
    data = json.loads(path.read_text())
    data["cost"] = fields
    path.write_text(json.dumps(data))


def test_cost_ranks_only_fully_priced_tools_across_directories(tmp_path):
    other = tmp_path / "second"
    other.mkdir()
    complete = {"usage_status": "complete", "estimated_cost_usd": 1}
    _write_cost(tmp_path, "paid", complete)
    _write_cost(other, "paid", {**complete, "estimated_cost_usd": 2}, success=False)
    _write_cost(tmp_path, "mixed", complete)
    _write_cost(other, "mixed", {"usage_status": "complete"}, success=False)
    _write_cost(tmp_path, "partial", {**complete, "usage_status": "partial"})
    _write_cost(tmp_path, "legacy", {"estimated_cost_usd": 0})

    runner = CliRunner()
    dirs = [str(tmp_path), str(other)]
    result = runner.invoke(cost, [*dirs, "--format", "json"])
    assert result.exit_code == 0
    reports = json.loads(result.output)
    assert [r["tool"] for r in reports if r["ranking_eligible"]] == ["paid"]
    assert reports[0]["cost_per_solved"] == 3
    assert reports[0]["wasted_cost_usd"] == 2
    mixed = next(r for r in reports if r["tool"] == "mixed")
    assert mixed["priced_attempts"] == 1
    assert mixed["total_cost_usd"] == 1
    text = runner.invoke(cost, dirs)
    assert "paid  $3.00" in text.output
    assert "mixed unranked: 1/2" in text.output

    _write_cost(other, "free", {**complete, "estimated_cost_usd": 0})
    assert "free  $0.00" in runner.invoke(cost, dirs).output


def test_cost_unpriced_solves_are_not_free_or_unsolved(tmp_path):
    for i, amount in enumerate([None, False, -1, "0", float("nan"), float("inf")]):
        fields = {"usage_status": "complete", "estimated_cost_usd": amount}
        _write_cost(tmp_path, f"bad{i}", fields)
    _write_cost(tmp_path, "missing", {"usage_status": "complete"})
    runner = CliRunner()
    result = runner.invoke(cost, [str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    reports = json.loads(result.output)
    assert len(reports) == 7
    for report in reports:
        assert report["priced_attempts"] == 0
        assert report["ranking_eligible"] is False
        assert report["cost_per_solved"] is None
    text = runner.invoke(cost, [str(tmp_path)])
    assert text.exit_code == 0
    assert "No cheapest tool available" in text.output
    assert "No tool solved" not in text.output
    assert "$0.00" not in text.output


def test_cost_rejects_non_boolean_success_before_ranking(tmp_path):
    fields = {"usage_status": "complete", "estimated_cost_usd": 3}
    _write_cost(tmp_path, "paid", fields)
    for invalid in ("false", 1, None):
        _write_cost(tmp_path, "invalid", {**fields, "estimated_cost_usd": 0}, success=invalid)
        _assert_cost_error(tmp_path, "outcome.success")


def _assert_cost_error(directory, message):
    runner = CliRunner()
    text = runner.invoke(cost, [str(directory)])
    assert text.exit_code == 2
    assert message in text.output
    assert "Cheapest" not in text.output
    result = runner.invoke(cost, [str(directory), "--format", "json"])
    assert result.exit_code == 2
    assert message in json.loads(result.output)["error"]


def test_cost_rejects_unrepresentable_usd_total(tmp_path):
    for amount in (1e308, 10**308, 10**400):
        fields = {"usage_status": "complete", "estimated_cost_usd": amount}
        _write_cost(tmp_path, "large", fields)
        (tmp_path / "sum_large.json").replace(tmp_path / "second.json")
        _write_cost(tmp_path, "large", fields, success=False)
        _assert_cost_error(tmp_path, "USD total")


def test_cost_ranks_before_rounding_in_either_order(tmp_path):
    other = tmp_path / "second"
    other.mkdir()
    fields = {"usage_status": "complete", "estimated_cost_usd": 0.00004}
    _write_cost(tmp_path, "tiny", fields)
    _write_cost(other, "free", {**fields, "estimated_cost_usd": 0})
    runner = CliRunner()
    for dirs in ([str(tmp_path), str(other)], [str(other), str(tmp_path)]):
        result = runner.invoke(cost, [*dirs, "--format", "json"])
        assert result.exit_code == 0
        reports = json.loads(result.output)
        assert [r["tool"] for r in reports] == ["free", "tiny"]
        assert [r["cost_per_solved"] for r in reports] == [0, 0]
        assert "free  $0.00" in runner.invoke(cost, dirs).output


def test_credit_coverage_is_independent_of_usd_ranking(tmp_path):
    other = tmp_path / "second"
    other.mkdir()
    fields = {"usage_status": "complete", "estimated_cost_usd": 0.4, "estimated_credits": 10}
    _write_cost(tmp_path, "mixed", fields)
    _write_cost(other, "mixed", {"usage_status": "complete", "estimated_cost_usd": 0.6}, False)
    _write_cost(tmp_path, "native", {"usage_status": "complete", "estimated_credits": 0})
    _write_cost(tmp_path, "usd", {"usage_status": "complete", "estimated_cost_usd": 2})
    dirs = [str(tmp_path), str(other)]
    runner = CliRunner()
    result = runner.invoke(cost, [*dirs, "--format", "json"])
    assert result.exit_code == 0
    mixed, usd, native = json.loads(result.output)
    assert mixed["ranking_eligible"] and mixed["cost_per_solved"] == 1
    assert mixed["credit_status"] == "incomplete" and mixed["credit_attempts"] == 1
    assert mixed["total_credits"] == mixed["credits_per_solved"] == 10
    assert usd["credit_status"] == "absent" and usd["total_credits"] is None
    assert native["credit_status"] == "complete" and native["total_credits"] == 0
    assert not native["ranking_eligible"]
    text = runner.invoke(cost, dirs)
    assert text.exit_code == 0
    assert "mixed  $1.00" in text.output
    assert "Incomplete credits (1/2 complete)" in text.output
    assert "10.00" not in text.output and "equivalent" not in text.output


def test_credit_evidence_boundaries(tmp_path):
    fields = {"usage_status": "complete", "estimated_cost_usd": 1}
    for i, value in enumerate([None, False, -1, "0", float("nan"), float("inf")]):
        _write_cost(tmp_path, f"bad{i}", {**fields, "estimated_credits": value})
    for status in ("partial", "unknown"):
        _write_cost(tmp_path, status, {**fields, "usage_status": status, "estimated_credits": 2})
    _write_cost(tmp_path, "failed", {**fields, "estimated_credits": 5}, False)
    _write_cost(tmp_path, "zero", {**fields, "estimated_credits": 0, "estimated_cost_usd": 0})
    large = {**fields, "estimated_credits": 1e308}
    _write_cost(tmp_path, "large", large)
    (tmp_path / "sum_large.json").replace(tmp_path / "second.json")
    _write_cost(tmp_path, "large", large, False)
    runner = CliRunner()
    result = runner.invoke(cost, [str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    reports = {r["tool"]: r for r in json.loads(result.output)}
    for i in range(6):
        bad = reports[f"bad{i}"]
        assert bad["credit_attempts"] == 0 and bad["total_credits"] is None
        assert bad["ranking_eligible"]
    for status in ("partial", "unknown"):
        assert reports[status]["credit_status"] == "incomplete"
        assert reports[status]["total_credits"] == 2
    assert reports["failed"]["wasted_credits"] == 5
    assert reports["failed"]["credits_per_solved"] is None
    assert reports["large"]["credit_status"] == "overflow"
    assert reports["large"]["total_credits"] is None
    assert reports["large"]["ranking_eligible"]
    text = runner.invoke(cost, [str(tmp_path)])
    assert "Credit total out of range" in text.output
    assert "zero  0.00 credits" in text.output


def test_token_counts_include_failed_attempts_and_require_both_fields(tmp_path):
    second = tmp_path / "second"
    second.mkdir()
    fields = {"usage_status": "complete", "estimated_cost_usd": 1, "estimated_credits": 4}
    _write_cost(tmp_path, "sample", {**fields, "input_tokens": 3, "output_tokens": 4})
    runner = CliRunner()
    args = ["cost", str(tmp_path), str(second)]
    for counts in ({"input_tokens": 5}, {"output_tokens": 6}, {}):
        _write_cost(second, "sample", {**fields, **counts}, success=False)
        result = runner.invoke(cli, [*args, "--format", "json"])
        assert result.exit_code == 0
        report = json.loads(result.output)[0]
        assert report["total_tokens"] is None
        assert report["tokens_per_solved"] is None
        assert report["cost_per_solved"] == 2 and report["ranking_eligible"]
        assert report["credits_per_solved"] == 8
        text = runner.invoke(cli, args)
        assert "Incomplete token counts" in text.output and "n/a" in text.output

    _write_cost(second, "sample", {**fields, "input_tokens": 5, "output_tokens": 6}, False)
    report = json.loads(runner.invoke(cli, [*args, "--format", "json"]).output)[0]
    assert report["total_tokens"] == report["tokens_per_solved"] == 18
    assert "Incomplete token counts" not in runner.invoke(cli, args).output


def test_token_counts_distinguish_zero_invalid_and_no_solves(tmp_path):
    counts = {"input_tokens": 0, "output_tokens": 0}
    _write_cost(tmp_path, "legacy", counts)
    _write_cost(tmp_path, "zero", {**counts, "usage_status": "complete"})
    _write_cost(tmp_path, "failed", {**counts, "output_tokens": 3}, False)
    for status in ("partial", "unknown"):
        _write_cost(tmp_path, status, {**counts, "usage_status": status})
    for i, value in enumerate([None, False, -1, "0", 1.5, float("nan"), float("inf")]):
        _write_cost(tmp_path, f"invalid{i}", {**counts, "input_tokens": value})
    result = CliRunner().invoke(cli, ["cost", str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    reports = {r["tool"]: r for r in json.loads(result.output)}
    for tool in ("legacy", "zero"):
        assert reports[tool]["total_tokens"] == reports[tool]["tokens_per_solved"] == 0
    assert reports["failed"]["total_tokens"] == 3
    assert reports["failed"]["tokens_per_solved"] is None
    for tool in reports.keys() - {"legacy", "zero", "failed"}:
        assert reports[tool]["total_tokens"] is None
        assert reports[tool]["tokens_per_solved"] is None
