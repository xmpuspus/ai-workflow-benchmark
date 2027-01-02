"""Saved-evidence report command contracts."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from awb.commands._shared import save_last_run
from awb.core.config import RunCost, RunEnvironment, RunMetrics, RunOutcome, RunQuality, RunResult
from awb.core.results import ResultRecorder


def _save_result(run_dir: Path, *, success: bool = True) -> None:
    ResultRecorder(run_dir.parent).save(
        RunResult(
            task_id="BF-001",
            tool="test-tool",
            run_id=run_dir.name,
            timestamp="2026-09-05T00:00:00+00:00",
            outcome=RunOutcome(
                success=success, partial_credit_score=100 if success else 20, partial_credit_max=100
            ),
            metrics=RunMetrics(wall_clock_seconds=12.5, iteration_count=2),
            cost=RunCost(estimated_cost_usd=0.42),
            quality=RunQuality(),
            environment=RunEnvironment(os="test", hardware="test"),
        )
    )


def test_report_json_reads_saved_result_without_adapter_calls(tmp_path, monkeypatch):
    from awb.cli import cli

    monkeypatch.chdir(tmp_path)
    run_dir = tmp_path / "run-a"
    _save_result(run_dir)

    def fail_adapter_access(*_args, **_kwargs):
        raise AssertionError("report must not access adapters")

    monkeypatch.setattr("awb.adapters.registry.get_adapter", fail_adapter_access)
    result = CliRunner().invoke(cli, ["report", str(run_dir), "--format", "json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "evidence_available"
    assert payload["counts"] == {"results": 1, "passed": 1, "failed": 0, "tasks": 1}
    assert payload["run_dir"] == str(run_dir)


def test_report_empty_directory_has_stable_json_contract(tmp_path):
    from awb.cli import cli

    run_dir = tmp_path / "empty"
    run_dir.mkdir()
    result = CliRunner().invoke(cli, ["report", str(run_dir), "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "status": "no_evidence",
        "run_dir": str(run_dir),
        "counts": {"results": 0, "passed": 0, "failed": 0, "tasks": 0},
        "next_step": (
            "Run an explicit benchmark, then render this saved evidence with awb report last."
        ),
    }


def test_report_last_resolves_saved_run(tmp_path, monkeypatch):
    from awb.cli import cli

    monkeypatch.chdir(tmp_path)
    run_dir = tmp_path / "run-last"
    _save_result(run_dir, success=False)
    save_last_run(run_dir)

    result = CliRunner().invoke(cli, ["report", "last", "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["counts"]["failed"] == 1


def test_quickstart_skips_auth_unless_requested(monkeypatch):
    from awb.commands.validate import quickstart

    calls = []
    monkeypatch.setattr("awb.adapters.registry.list_adapters", lambda: [("test", "Test", True)])

    class Adapter:
        def supports_auth_check(self):
            return True

        def check_auth(self):
            calls.append(True)
            return True, ""

    monkeypatch.setattr("awb.adapters.registry.get_adapter", lambda _name: Adapter())
    monkeypatch.setattr("awb.core.task_loader.load_all_tasks", lambda: [])

    result = CliRunner().invoke(quickstart, [])
    assert result.exit_code == 0, result.output
    assert calls == []
    assert "Authentication skipped" in result.output
    assert "awb checkup --static-only" in result.output
    assert "awb run --runs 1" not in result.output

    result = CliRunner().invoke(quickstart, ["--check-auth"])
    assert result.exit_code == 0, result.output
    assert calls == [True]


def test_report_legacy_results_mark_missing_measurements(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    run_dir = tmp_path / "legacy"
    _save_result(run_dir)
    payload = build_report(run_dir)
    assert payload["coverage"]["security"]["measured"] == 0
    assert payload["comparison"]["eligible"] is False
    assert payload["cost"]["complete"] is False
    assert "unknown" in render_text(payload).lower()
    assert "unknown" in render_html(payload).lower()


def test_text_report_lists_ineligible_reasons_safely_in_order(tmp_path):
    from awb.presentation.report import build_report, render_text

    run_dir = tmp_path / "sample"
    _save_result(run_dir)
    report = build_report(run_dir)
    report["comparison"]["reasons"] = [
        "missing planned task-repeat grid",
        "missing task definition hash for Task_A\nB\x1b",
    ]
    lines = render_text(report).splitlines()
    start = lines.index("Comparison: " + report["comparison"]["reason"]) + 1
    assert lines[start : start + 2] == [
        "  - missing planned task-repeat grid",
        r"  - missing task definition hash for Task_A\nB\x1b",
    ]


def test_report_malformed_json_is_structured_error(tmp_path):
    from awb.cli import cli

    (tmp_path / "BF-001_test.json").write_text("{bad json")
    result = CliRunner().invoke(cli, ["report", str(tmp_path), "--format", "json"])
    assert result.exit_code == 2
    assert json.loads(result.output)["status"] == "error"


def test_report_html_escapes_task_values_and_shows_recovery(tmp_path):
    from awb.presentation.report import build_report, render_html

    run_dir = tmp_path / "failed"
    _save_result(run_dir, success=False)
    payload = build_report(run_dir)
    assert "recovery_command" in payload["attempts"][0]
    payload["attempts"][0]["task_id"] = "<script>alert(1)</script>"
    rendered = render_html(payload)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_report_grading_coverage(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    cases = [
        ("completed", "complete", 0, 100),
        ("timed_out", "agent", 0, 0),
        ("completed", "complete", 100, 100),
        ("timed_out", "complete", 20, 100),
        ("unknown", "pending", 0, 0),
    ]
    for i, (status, stage, score, maximum) in enumerate(cases):
        outcome = {"success": score == 100, "partial_credit_score": score}
        outcome["partial_credit_max"] = maximum
        data = {
            "task_id": f"T{i}",
            "tool": "synthetic",
            "run_id": "saved",
            "timestamp": "2026-01-01T00:00:00Z",
            "outcome": outcome,
        }
        if status != "unknown":
            data["execution"] = {"status": status, "stage": stage}
        (tmp_path / f"{i}.json").write_text(json.dumps(data))

    report = build_report(tmp_path)
    assert report["counts"] == {"results": 5, "passed": 1, "failed": 4, "tasks": 5}
    assert report["grading_coverage"] == {
        "with_positive_denominator": 3,
        "without_positive_denominator": 2,
    }
    assert report["attempts"][0]["correctness"] == "failed"
    missing = "no positive grading denominator recorded"
    recorded = "positive grading denominator recorded"
    assert [a["grading_evidence"] for a in report["attempts"]] == [
        recorded, missing, recorded, recorded, missing
    ]
    for output in (render_text(report), render_html(report)):
        assert "Attempts with a positive grading denominator: 3. Without one: 2." in output
        assert "Coverage alone cannot establish that the tests match the task" in output
        assert output.count(missing) == 2
        assert "0%" not in output
    report["attempts"][0]["grading_evidence"] = "<unknown>"
    assert "&lt;unknown&gt;" in render_html(report)


def test_report_rejects_missing_denominator(tmp_path):
    from awb.cli import cli

    run_dir = tmp_path / "incomplete"
    _save_result(run_dir)
    path = next(run_dir.glob("*.json"))
    data = json.loads(path.read_text())
    del data["outcome"]["partial_credit_max"]
    path.write_text(json.dumps(data))
    result = CliRunner().invoke(cli, ["report", str(run_dir), "--format", "json"])
    assert result.exit_code == 2
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert "partial_credit_max" in payload["error"]


def test_report_excludes_boolean_and_nonfinite_denominators(tmp_path):
    from awb.presentation.report import build_report

    run_dir = tmp_path / "invalid"
    _save_result(run_dir)
    path = next(run_dir.glob("*.json"))
    data = json.loads(path.read_text())
    for maximum in (True, float("nan"), float("inf"), -1):
        data["outcome"]["partial_credit_max"] = maximum
        path.write_text(json.dumps(data))
        assert build_report(run_dir)["grading_coverage"]["with_positive_denominator"] == 0


def test_render_report_without_grading_fields(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    run_dir = tmp_path / "older"
    _save_result(run_dir)
    report = build_report(run_dir)
    del report["partial_credit_coverage"]
    del report["grading_coverage"]
    del report["attempts"][0]["grading_evidence"]
    text = render_text(report)
    html = render_html(report)
    assert "In-range partial credit" not in text + html
    assert "grading denominator" not in text + html
    assert "BF-001: passed; execution unknown; stage pending" in text.splitlines()
    assert "<summary>BF-001: passed</summary>" in html


def test_report_execution_summary_separates_passes_from_completion(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    cases = [("completed", 100), ("timed_out", 100), ("timed_out", 20), (None, 100)]
    for i, (status, score) in enumerate(cases):
        data = {
            "task_id": f"T{i}",
            "tool": "synthetic",
            "run_id": "saved",
            "timestamp": "2026-01-01T00:00:00Z",
            "outcome": {
                "success": score == 100,
                "partial_credit_score": score,
                "partial_credit_max": 100,
            },
        }
        if status is not None:
            data["execution"] = {"status": status, "stage": "complete"}
        (tmp_path / f"{i}.json").write_text(json.dumps(data))

    report = build_report(tmp_path)
    assert report["counts"] == {"results": 4, "passed": 3, "failed": 1, "tasks": 4}
    assert report["failed_tasks"] == ["T2"]
    for output in (render_text(report), render_html(report)):
        assert "Recorded execution: completed 1, timed_out 2, unknown 1." in output
        assert "Among passed outcomes: completed 1, timed_out 1, unknown 1." in output


def test_report_displays_unrecognized_execution_status_safely(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    run_dir = tmp_path / "saved"
    _save_result(run_dir)
    report = build_report(run_dir)
    raw = "<custom>\nstate\x1b"
    report["attempts"][0]["execution_status"] = raw
    text = render_text(report)
    html = render_html(report)
    assert "Recorded execution: other 1. Among passed outcomes: other 1." in text
    assert r"<custom>\nstate\x1b" in text
    assert r"&lt;custom&gt;\nstate\x1b" in html
    assert report["attempts"][0]["execution_status"] == raw


def test_report_counts_attempts_with_recorded_context(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    run_dir = tmp_path / "saved"
    _save_result(run_dir)
    path = next(run_dir.glob("*.json"))
    data = json.loads(path.read_text())
    data.update(
        loaded_instruction_files=["one.md", "two.md"],
        allowed_edit_paths=["src", "tests"],
        trace_path="<sample>&\nrun.jsonl",
    )
    path.write_text(json.dumps(data))
    data["task_id"] = "BF-002"
    del data["loaded_instruction_files"]
    data["allowed_edit_paths"] = []
    del data["trace_path"]
    (run_dir / "legacy.json").write_text(json.dumps(data))

    report = build_report(run_dir)
    original = json.dumps(report)
    text = render_text(report)
    html = render_html(report)
    assert json.dumps(report) == original
    for output in (text, html):
        assert "instruction files 1/2, edit scope 1/2, trace path 1/2" in output
        assert "none recorded" in output
        assert "do not establish instruction adherence" in output
    assert "Instruction files: 2 | Edit paths: 2" in text
    assert r"<sample>&\nrun.jsonl" in text
    assert r"&lt;sample&gt;&amp;\nrun.jsonl" in html
    assert "<sample>" not in html


def test_report_without_recorded_context(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    assert "Attempts with recorded context" not in render_text(build_report(tmp_path))
    assert "Attempts with recorded context" not in render_html(build_report(tmp_path))
    run_dir = tmp_path / "saved"
    _save_result(run_dir)
    report = build_report(run_dir)
    for key in ("loaded_instruction_files", "allowed_edit_paths", "trace_path"):
        del report["attempts"][0][key]
    for output in (render_text(report), render_html(report)):
        assert "instruction files 0/1, edit scope 0/1, trace path 0/1" in output
        assert "none recorded" in output


def test_report_cost_estimates_use_recorded_amounts(tmp_path):
    from awb.cli import cli

    run = tmp_path / "cost"
    _save_result(run)
    path = next(run.glob("*.json"))
    data = json.loads(path.read_text())
    runner = CliRunner()
    for cost, expected in [
        ({"estimated_cost_usd": 0, "usage_status": "complete"}, "Recorded estimate: USD 0.00"),
        ({"estimated_cost_usd": 0.000017}, "Unknown total. Recorded estimates only: USD 0.000017"),
        ({"usage_status": "complete"}, "Unknown total"),
        ({}, "Unknown total"),
    ]:
        path.write_text(json.dumps({**data, "cost": cost}))
        text = runner.invoke(cli, ["report", str(run)])
        page = runner.invoke(cli, ["report", str(run), "--format", "html"])
        assert text.exit_code == page.exit_code == 0
        for output in (text.output, (run / "awb-report.html").read_text()):
            assert expected in output
            if "estimated_cost_usd" not in cost:
                assert "USD" not in output


def test_report_cost_rejects_invalid_entries_before_summing(tmp_path):
    from awb.cli import cli

    _save_result(tmp_path)
    data = json.loads(next(tmp_path.glob("*.json")).read_text())
    for amount in (-0.1, True, float("nan"), float("inf")):
        data["cost"]["estimated_cost_usd"] = amount
        (tmp_path / "other.json").write_text(json.dumps(data))
        result = CliRunner().invoke(cli, ["report", str(tmp_path)])
        assert result.exit_code == 0
        assert "Unknown total" in result.output
        assert "USD" not in result.output


def test_report_cost_coverage_across_formats(tmp_path):
    from awb.cli import cli

    runner = CliRunner()
    complete = {"usage_status": "complete"}
    half = {**complete, "estimated_cost_usd": 0.5}
    unknown = "Unknown total. No reliable estimate recorded."
    cases = [
        ([complete], None, False, unknown),
        ([{**complete, "estimated_cost_usd": 0}], 0, True, "Recorded estimate: USD 0.00"),
        ([half, half], 1, True, "Recorded estimate: USD 1.00"),
        ([half, complete], 0.5, False, "Unknown total. Recorded estimates only: USD 0.50"),
        ([{**half, "usage_status": "partial"}], 0.5, False, "Unknown total"),
        ([{**complete, "estimated_cost_usd": 1e308}] * 2, None, False, unknown),
    ]
    for bad in (-0.5, True, None, "1", float("inf"), float("nan"), 10**400):
        cases.append(([half, {**complete, "estimated_cost_usd": bad}], None, False, unknown))

    for index, (costs, amount, is_complete, expected) in enumerate(cases):
        run = tmp_path / str(index)
        _save_result(run)
        path = next(run.glob("*.json"))
        data = json.loads(path.read_text())
        for i, cost in enumerate(costs):
            data["outcome"]["success"] = i == 0
            target = path if i == 0 else run / "failed.json"
            target.write_text(json.dumps({**data, "cost": cost}))

        args = ["report", str(run)]
        result = runner.invoke(cli, [*args, "--format", "json"])
        assert result.exit_code == 0
        payload = json.loads(result.output)
        json.dumps(payload, allow_nan=False)
        assert payload["cost"]["recorded_usd"] == amount
        assert payload["cost"]["complete"] is is_complete
        text = runner.invoke(cli, args)
        page = runner.invoke(cli, [*args, "--format", "html"])
        assert text.exit_code == page.exit_code == 0
        assert expected in text.output
        assert expected in (run / "awb-report.html").read_text()


def test_report_older_cost_payload_and_tiny_estimate(tmp_path):
    from awb.presentation.report import build_report, render_html, render_text

    _save_result(tmp_path)
    report = build_report(tmp_path)
    report["cost"] = {"interpretation": "Recorded estimate"}
    for render in (render_text, render_html):
        assert "Unknown total" in render(report)
        assert "USD" not in render(report)
    report["cost"] = {"complete": True, "recorded_usd": 1e-9}
    assert "USD <0.000001" in render_text(report)
    assert "USD &lt;0.000001" in render_html(report)


def test_report_elapsed_coverage_uses_saved_values(tmp_path):
    from awb.cli import cli

    _save_result(tmp_path)
    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text())
    del data["metrics"]
    path.write_text(json.dumps(data))
    data["outcome"]["success"] = False
    values = [0, 1e-10, 7.5, 3, None, "<text>", -1, True, float("nan"), float("inf")]
    for i, value in enumerate(values):
        data["task_id"] = f"attempt-{i}"
        data["metrics"] = {"wall_clock_seconds": value}
        (tmp_path / f"{i}.json").write_text(json.dumps(data))

    runner = CliRunner()
    text = runner.invoke(cli, ["report", str(tmp_path)])
    page = runner.invoke(cli, ["report", str(tmp_path), "--format", "html"])
    assert text.exit_code == page.exit_code == 0
    for output in (text.output, (tmp_path / "awb-report.html").read_text()):
        assert "Elapsed time recorded for 4/11 attempts" in output
        assert "Longest recorded attempt: 7.5 seconds" in output
        assert output.count("missing or invalid") == 7
        assert "1e-10 seconds" in output
        assert " 0 seconds" in output or ">0 seconds" in output
        assert "<text>" not in output


def test_report_elapsed_status_and_default_rendering(tmp_path):
    from awb.cli import cli
    from awb.presentation.report import build_report, render_html, render_text

    _save_result(tmp_path)
    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text())
    del data["metrics"]
    path.write_text(json.dumps(data))
    invalid = [None, True, -1, "2", [], {}, float("inf"), float("-inf"), float("nan")]
    for i, value in enumerate([0, 1.25, *invalid]):
        data["task_id"] = f"sample-{i}"
        data["metrics"] = {"wall_clock_seconds": value}
        (tmp_path / f"{i}.json").write_text(json.dumps(data))

    result = CliRunner().invoke(cli, ["report", str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    json.dumps(payload, allow_nan=False)
    timing = {
        a["task_id"]: (a["elapsed_status"], a["elapsed_seconds"]) for a in payload["attempts"]
    }
    assert timing.pop("BF-001") == ("missing", 0)
    assert timing.pop("sample-0") == ("recorded", 0)
    assert timing.pop("sample-1") == ("recorded", 1.25)
    assert list(timing.values()) == [("invalid", None)] * len(invalid)

    for report in (payload, build_report(tmp_path)):
        for output in (render_text(report), render_html(report)):
            assert "Elapsed time recorded for 2/12 attempts" in output
            assert "Longest recorded attempt: 1.25 seconds" in output
            assert output.count("missing or invalid") == 10


def test_report_absent_timing_keeps_json_default(tmp_path):
    from awb.cli import cli

    _save_result(tmp_path)
    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text())
    del data["metrics"]["wall_clock_seconds"]
    path.write_text(json.dumps(data))
    runner = CliRunner()
    result = runner.invoke(cli, ["report", str(tmp_path), "--format", "json"])
    assert json.loads(result.output)["attempts"][0]["elapsed_seconds"] == 0
    assert json.loads(result.output)["attempts"][0]["elapsed_status"] == "missing"
    text = runner.invoke(cli, ["report", str(tmp_path)])
    assert "Elapsed time recorded for 0/1 attempts" in text.output
    assert "Longest recorded attempt" not in text.output


def test_report_distinguishes_quality_statuses(tmp_path):
    from awb.cli import cli

    _save_result(tmp_path)
    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text())
    for i, status in enumerate(["measured_clean", "measured_findings", "failed", "<other>"]):
        data["task_id"] = f"task-{i}"
        data["quality"] = {"security_status": status, "lint_status": "measured_findings"}
        (path if i == 0 else tmp_path / f"{i}.json").write_text(json.dumps(data))

    runner = CliRunner()
    text = runner.invoke(cli, ["report", str(tmp_path)])
    page = runner.invoke(cli, ["report", str(tmp_path), "--format", "html"])
    assert text.exit_code == page.exit_code == 0
    for output in (text.output, (tmp_path / "awb-report.html").read_text()):
        assert "clean 1, with findings 1, missing 0, check failed 1, other 1" in output
        assert "clean 0, with findings 4, missing 0, check failed 0, other 0" in output
        assert "clean 0, with findings 0, missing 4, check failed 0, other 0" in output
        assert "<other>" not in output

    result = runner.invoke(cli, ["report", str(tmp_path), "--format", "json"])
    assert result.exit_code == 0
    assert json.loads(result.output)["coverage"]["security"] == {
        "measured": 2,
        "total": 4,
        "statuses": {"measured_clean": 1, "measured_findings": 1, "failed": 1, "<other>": 1},
    }


def test_report_partial_credit_coverage_by_outcome(tmp_path):
    from awb.cli import cli

    cases = [
        (True, 0.5, 0.5),
        (True, 0, 0),
        (False, 0, 100),
        (False, None, 100),
        (False, 101, 100),
        (False, -1, 100),
        (False, True, 100),
        (False, float("nan"), 100),
        (False, 0, float("inf")),
    ]
    for i, (success, score, maximum) in enumerate(cases):
        receipt = {
            "task_id": "sum",
            "run_id": "saved",
            "tool": "synthetic",
            "timestamp": "2026-01-01T00:00:00Z",
            "outcome": {
                "success": success,
                "partial_credit_score": score,
                "partial_credit_max": maximum,
            },
        }
        (tmp_path / f"{i}.json").write_text(json.dumps(receipt))

    runner = CliRunner()
    args = ["report", str(tmp_path)]
    result = runner.invoke(cli, [*args, "--format", "json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["counts"] == {"results": 9, "passed": 2, "failed": 7, "tasks": 1}
    assert report["grading_coverage"]["with_positive_denominator"] == 7
    assert report["partial_credit_coverage"] == {
        "in_range": 2,
        "passed_in_range": 1,
        "failed_in_range": 1,
        "total": 9,
    }
    text = runner.invoke(cli, args)
    page = runner.invoke(cli, [*args, "--format", "html"])
    assert text.exit_code == page.exit_code == 0
    for output in (text.output, (tmp_path / "awb-report.html").read_text()):
        assert "In-range partial credit: 2 of 9 attempts. Among passes: 1 of 2." in output
        assert "Among failures: 1 of 7." in output


def test_report_requires_boolean_success(tmp_path):
    from awb.cli import cli

    _save_result(tmp_path)
    first = next(tmp_path.glob("*.json"))
    receipt = json.loads(first.read_text())
    receipt["outcome"].update(success=False, partial_credit_score=1, partial_credit_max=1)
    (tmp_path / "second.json").write_text(json.dumps(receipt))
    runner = CliRunner()
    args = ["report", str(tmp_path)]
    output = tmp_path / "awb-report.html"
    output.write_text("previous report")
    for flag in (2, 1, 0, -1, 0.5, float("nan"), float("inf"), None, "false", [], {}):
        receipt["outcome"]["success"] = flag
        first.write_text(json.dumps(receipt))
        result = runner.invoke(cli, [*args, "--format", "json"])
        assert result.exit_code == 2
        assert json.loads(result.output) == {
            "status": "error",
            "error": "Task 'BF-001': outcome.success must be true or false",
        }
        for fmt in ("text", "html"):
            error = runner.invoke(cli, [*args, "--format", fmt])
            assert error.exit_code == 2
            assert error.stdout == ""
            assert "outcome.success must be true or false" in error.stderr
        assert output.read_text() == "previous report"

    receipt["outcome"]["success"] = True
    first.write_text(json.dumps(receipt))
    result = runner.invoke(cli, [*args, "--format", "json"])
    text = runner.invoke(cli, args)
    page = runner.invoke(cli, [*args, "--format", "html"])
    assert result.exit_code == text.exit_code == page.exit_code == 0
    payload = json.loads(result.output)
    assert payload["counts"]["passed"] == payload["counts"]["failed"] == 1
    credit = payload["partial_credit_coverage"]
    assert credit["in_range"] == credit["total"] == 2
    assert credit["passed_in_range"] == credit["failed_in_range"] == 1
    for rendered in (text.output, output.read_text()):
        assert "Among passes: 1 of 1. Among failures: 1 of 1." in rendered
