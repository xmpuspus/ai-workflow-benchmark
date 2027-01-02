"""Build portable summaries from saved run-result files without executing tools."""

from __future__ import annotations

import html
import math
import shlex
from collections import Counter
from pathlib import Path

from awb.core.results import ResultRecorder
from awb.scoring.cohorts import assess_cohort_coverage

EMPTY_NEXT_STEP = "Run an explicit benchmark, then render this saved evidence with awb report last."


def _valid_amount(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def _recorded_usd(amounts: list) -> int | float | None:
    if not amounts or not all(map(_valid_amount, amounts)):
        return None
    try:
        total = sum(amounts)
        return total if math.isfinite(total) else None
    except OverflowError:
        return None


def build_report(run_dir: Path, *, for_display: bool = False) -> dict:
    """Summarize a saved run directory; never inspect adapters or task sources."""
    results = []
    amounts = []
    elapsed = []
    for result, data in ResultRecorder(run_dir.parent).iter_run_records(run_dir):
        if not isinstance(result.outcome.success, bool):
            raise ValueError(f"Task {result.task_id!r}: outcome.success must be true or false")
        results.append(result)
        # The legacy loader defaults omitted estimates and durations to zero.
        if "estimated_cost_usd" in data.get("cost", {}):
            amounts.append(result.cost.estimated_cost_usd)
        metrics = data.get("metrics", {})
        seconds = metrics.get("wall_clock_seconds")
        if "wall_clock_seconds" not in metrics:
            # Keep the legacy JSON default without counting it as a measurement.
            elapsed.append(("missing", None if for_display else 0))
        elif _valid_amount(seconds):
            elapsed.append(("recorded", seconds))
        else:
            elapsed.append(("invalid", None))
    task_ids = {result.task_id for result in results}
    passed = sum(result.outcome.success for result in results)
    counts = {
        "results": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "tasks": len(task_ids),
    }
    if not results:
        return {
            "status": "no_evidence",
            "run_dir": str(run_dir),
            "counts": counts,
            "next_step": EMPTY_NEXT_STEP,
        }

    tools = Counter(result.tool for result in results)
    failed = sorted({result.task_id for result in results if not result.outcome.success})
    measured = {"measured_clean", "measured_findings"}
    coverage = {}
    for name, field in (
        ("security", "security_status"),
        ("regression", "test_regressions_status"),
        ("lint", "lint_status"),
    ):
        statuses = Counter(getattr(r.quality, field, "missing") for r in results)
        coverage[name] = {
            "measured": sum(statuses[s] for s in measured),
            "total": len(results),
            "statuses": dict(statuses),
        }
    cohort = assess_cohort_coverage(results)
    attempts = []
    positive = 0
    in_range = Counter()
    for index, r in enumerate(results):
        elapsed_status, elapsed_seconds = elapsed[index]
        error = r.outcome.error
        maximum = r.outcome.partial_credit_max
        has_max = type(maximum) in (int, float) and 0 < maximum < math.inf
        positive += has_max
        correctness = "passed" if r.outcome.success else "failed"
        score = r.outcome.partial_credit_score
        if has_max and _valid_amount(score) and score <= maximum:
            in_range[correctness] += 1
        attempts.append(
            {
                "task_id": r.task_id,
                "tool": r.tool,
                "correctness": correctness,
                "execution_status": getattr(r, "execution_status", "unknown"),
                "stage": getattr(r, "execution_stage", "unknown"),
                "termination_reason": getattr(r, "termination_reason", ""),
                "error": str(error) if error else None,
                "grading_evidence": (
                    "positive grading denominator recorded"
                    if has_max
                    else "no positive grading denominator recorded"
                ),
                "partial_credit": score,
                "partial_credit_max": r.outcome.partial_credit_max,
                "elapsed_status": elapsed_status,
                "elapsed_seconds": elapsed_seconds,
                "loaded_instruction_files": getattr(r, "loaded_instruction_files", []),
                "allowed_edit_paths": getattr(r, "allowed_edit_paths", []),
                "trace_path": r.trace_path or None,
                "recovery_command": shlex.join(
                    ["awb", "run", r.tool, "--task", r.task_id, "--runs", "1", "--dry-run"]
                ),
                "recovery_note": (
                    "Preview a new attempt. It does not resume the original experiment."
                ),
            }
        )
    credit_coverage = {
        "in_range": sum(in_range.values()),
        "passed_in_range": in_range["passed"],
        "failed_in_range": in_range["failed"],
        "total": len(results),
    }

    recorded = _recorded_usd(amounts)
    cost_complete = (
        recorded is not None
        and len(amounts) == len(results)
        and all(r.usage_status == "complete" for r in results)
    )
    return {
        "status": "evidence_available",
        "run_dir": str(run_dir),
        "counts": counts,
        "tools": dict(sorted(tools.items())),
        "failed_tasks": failed,
        "coverage": coverage,
        "partial_credit_coverage": credit_coverage,
        "grading_coverage": {
            "with_positive_denominator": positive,
            "without_positive_denominator": len(results) - positive,
        },
        "comparison": {
            "eligible": cohort.eligible,
            "reasons": cohort.reasons,
            "selected_task_ids": cohort.selected_task_ids,
            "requested_repeats": cohort.requested_repeats,
            "reason": (
                "One complete recorded cohort. Check measurement coverage before comparing scores."
                if cohort.eligible
                else "Comparison unavailable. This run lacks complete identity or repeat coverage."
            ),
        },
        "cost": {
            "recorded_usd": recorded,
            "complete": cost_complete,
            "interpretation": "Recorded estimate"
            if cost_complete
            else "Unknown total; recorded usage may be incomplete",
        },
        "attempts": attempts,
        "next_step": "Inspect failed tasks and traces before changing the workflow.",
    }


def _cost_summary(report: dict) -> str:
    cost = report.get("cost")
    if not isinstance(cost, dict):
        return "Unknown total. No cost data recorded."
    amount = cost.get("recorded_usd")
    complete = cost.get("complete") is True
    if not _valid_amount(amount) or (not complete and amount == 0):
        return "Unknown total. No reliable estimate recorded."
    if 0 < amount < 0.000001:
        value = "<0.000001"
    elif isinstance(amount, int):
        value = f"{amount}.00"
    else:
        whole, fraction = f"{amount or 0:.6f}".split(".")
        value = whole + "." + fraction.rstrip("0").ljust(2, "0")
    if complete:
        return f"Recorded estimate: USD {value}"
    return f"Unknown total. Recorded estimates only: USD {value} (incomplete records)."


def _duration(seconds: object) -> str:
    if not _valid_amount(seconds):
        return "missing or invalid"
    return "1 second" if seconds == 1 else f"{seconds or 0} seconds"


def _recorded_seconds(attempt: dict) -> int | float | None:
    # Older report payloads have no status, so validate their value directly.
    if attempt.get("elapsed_status", "recorded") != "recorded":
        return None
    seconds = attempt.get("elapsed_seconds")
    return seconds if _valid_amount(seconds) else None


def _elapsed_summary(attempts: list[dict]) -> str:
    values = [seconds for a in attempts if (seconds := _recorded_seconds(a)) is not None]
    summary = f"Elapsed time recorded for {len(values)}/{len(attempts)} attempts"
    if values:
        summary += f". Longest recorded attempt: {_duration(max(values))}"
    return summary


def _quality_statuses(coverage: dict) -> str:
    statuses = coverage.get("statuses")
    if not statuses:
        return "Status breakdown unavailable"
    clean = statuses.get("measured_clean", 0)
    findings = statuses.get("measured_findings", 0)
    missing = statuses.get("missing", 0)
    failed = statuses.get("failed", 0)
    other = coverage["total"] - clean - findings - missing - failed
    return (
        f"Recorded statuses: clean {clean}, with findings {findings}, "
        f"missing {missing}, check failed {failed}, other {other}"
    )


def _execution_summary(attempts: list[dict]) -> str:
    """Count saved execution states independently of the task outcome and stage."""
    statuses = ("completed", "timed_out", "failed", "running", "unknown")
    total = Counter()
    passed = Counter()
    for attempt in attempts:
        status = attempt["execution_status"]
        key = status if status in statuses else "other"
        total[key] += 1
        if attempt["correctness"] == "passed":
            passed[key] += 1

    def describe(counts: Counter) -> str:
        return ", ".join(f"{s} {counts[s]}" for s in (*statuses, "other") if counts[s])

    summary = f"Recorded execution: {describe(total)}."
    if passed:
        summary += f" Among passed outcomes: {describe(passed)}."
    return summary


def _single_line(value: object) -> str:
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in str(value))


def _process_context(attempt: dict) -> tuple[int, int, str]:
    """Read metadata only. Older receipts can omit any of these fields."""

    def count_paths(key: str) -> int:
        paths = attempt.get(key)
        if not isinstance(paths, list):
            return 0
        return sum(isinstance(path, str) and bool(path.strip()) for path in paths)

    trace = attempt.get("trace_path")
    trace_path = _single_line(trace) if isinstance(trace, str) and trace.strip() else ""
    return count_paths("loaded_instruction_files"), count_paths("allowed_edit_paths"), trace_path


def _context_summary(attempts: list[dict]) -> str:
    total = len(attempts)
    files = scopes = traces = 0
    for attempt in attempts:
        instructions, paths, trace = _process_context(attempt)
        files += bool(instructions)
        scopes += bool(paths)
        traces += bool(trace)
    return (
        f"Attempts with recorded context: instruction files {files}/{total}, "
        f"edit scope {scopes}/{total}, trace path {traces}/{total}. "
        "These records do not establish instruction adherence, edit authorization "
        "or trace validity."
    )


def _partial_credit_summary(report: dict) -> str:
    coverage = report["partial_credit_coverage"]
    total = coverage["total"]
    unit = "attempt" if total == 1 else "attempts"
    summary = f"In-range partial credit: {coverage['in_range']} of {total} {unit}."
    if coverage.get("breakdown_unavailable_reason"):
        return summary + " Pass/fail breakdown unavailable because a success flag is not Boolean."
    for outcome, label in (("passed", "passes"), ("failed", "failures")):
        count = report["counts"][outcome]
        if count:
            summary += f" Among {label}: {coverage[outcome + '_in_range']} of {count}."
    return summary + " Scores must be between zero and a positive maximum, inclusive."


def _grading_summary(report: dict) -> str:
    return (
        "Attempts with a positive grading denominator: {with_positive_denominator}. "
        "Without one: {without_positive_denominator}. "
        "Coverage alone cannot establish that the tests match the task or that a fix "
        "survives a restart."
    ).format(**report["grading_coverage"])


def render_text(report: dict) -> str:
    """Render the stable report payload for a terminal without Rich markup."""
    counts = report["counts"]
    lines = [
        f"Evidence report: {report['status'].replace('_', ' ')}",
        f"Run directory: {report['run_dir']}",
    ]
    lines.append(
        "Results: {results} | Passed: {passed} | Failed: {failed} | Tasks: {tasks}".format(**counts)
    )
    if report.get("attempts"):
        if "partial_credit_coverage" in report:
            lines.append(_partial_credit_summary(report))
        lines.append(_execution_summary(report["attempts"]))
        lines.append(_elapsed_summary(report["attempts"]))
        lines.append(_context_summary(report["attempts"]))
    if report.get("tools"):
        tools = ", ".join(f"{name} ({n})" for name, n in report["tools"].items())
        lines.append("Tools: " + tools)
    if report.get("failed_tasks"):
        lines.append("Failed tasks: " + ", ".join(report["failed_tasks"]))
    if report.get("coverage"):
        if "grading_coverage" in report:
            lines.append(_grading_summary(report))
        for name, coverage in report["coverage"].items():
            lines.append(
                f"{name.title()} measured: {coverage['measured']}/{coverage['total']}; "
                f"{_quality_statuses(coverage)}"
            )
        comparison = report["comparison"]
        lines.append("Comparison: " + comparison["reason"])
        if not comparison["eligible"]:
            for reason in comparison["reasons"]:
                # Reasons can include task IDs from saved records. Keep each on one terminal line.
                lines.append("  - " + _single_line(reason))
        lines.append("Cost: " + _cost_summary(report))
        for attempt in report["attempts"]:
            lines.append(
                f"{attempt['task_id']}: {attempt['correctness']}; "
                f"execution {_single_line(attempt['execution_status'])}; "
                f"stage {_single_line(attempt['stage'])}"
            )
            if "grading_evidence" in attempt:
                lines[-1] += "; " + attempt["grading_evidence"]
            files, paths, trace = _process_context(attempt)
            lines.append(f"  Elapsed time: {_duration(_recorded_seconds(attempt))}")
            lines.append(
                f"  Instruction files: {files or 'none recorded'} | "
                f"Edit paths: {paths or 'none recorded'} | Trace path: {trace or 'not recorded'}"
            )
            if attempt["correctness"] != "passed":
                lines.append("Preview recovery: " + attempt["recovery_command"])
    lines.append("Next step: " + report["next_step"])
    return "\n".join(lines)


def render_html(report: dict) -> str:
    """Render a standalone, escaped local HTML summary."""
    counts = report["counts"]
    rows = "".join(
        f"<tr><th>{html.escape(key.title())}</th><td>{value}</td></tr>"
        for key, value in counts.items()
    )
    execution = ""
    if report.get("attempts"):
        if "partial_credit_coverage" in report:
            execution += f"<p>{html.escape(_partial_credit_summary(report))}</p>"
        execution += f"<p>{html.escape(_execution_summary(report['attempts']))}</p>"
        execution += f"<p>{html.escape(_elapsed_summary(report['attempts']))}</p>"
        execution += f"<p>{html.escape(_context_summary(report['attempts']))}</p>"
    failed = ", ".join(report.get("failed_tasks", [])) or "None"
    status = html.escape(report["status"].replace("_", " ").title())
    run_dir = html.escape(report["run_dir"])
    next_step = html.escape(report["next_step"])
    evidence = ""
    if report.get("coverage"):
        evidence = "<h2>Evidence coverage</h2>"
        if "grading_coverage" in report:
            evidence += f"<p>{html.escape(_grading_summary(report))}</p>"
        evidence += (
            "<ul>"
            + "".join(
                f"<li>{html.escape(name.title())}: "
                f"{values['measured']}/{values['total']} measured. "
                f"{html.escape(_quality_statuses(values))}</li>"
                for name, values in report["coverage"].items()
            )
            + "</ul>"
        )
        evidence += f"<p>{html.escape(report['comparison']['reason'])}</p>"
        reasons = report["comparison"].get("reasons", [])
        if reasons:
            evidence += (
                "<details><summary>Why this run cannot be compared</summary><ul class='reasons'>"
                + "".join(f"<li>{html.escape(reason.replace('_', ' '))}</li>" for reason in reasons)
                + "</ul></details>"
            )
        evidence += f"<p>Cost: {html.escape(_cost_summary(report))}</p>"
        for attempt in report["attempts"]:
            files, paths, trace = _process_context(attempt)
            fields = (
                ("Tool", attempt["tool"]),
                ("Execution", _single_line(attempt["execution_status"])),
                ("Last stage", _single_line(attempt["stage"])),
                ("Partial credit", f"{attempt['partial_credit']}/{attempt['partial_credit_max']}"),
                ("Elapsed time", _duration(_recorded_seconds(attempt))),
                ("Termination", attempt["termination_reason"] or "Not recorded"),
                ("Error", attempt["error"] or "None recorded"),
                ("Instruction files", files or "none recorded"),
                ("Edit paths", paths or "none recorded"),
                ("Trace path", trace or "not recorded"),
            )
            label = attempt["correctness"]
            if "grading_evidence" in attempt:
                label += f" ({attempt['grading_evidence']})"
            evidence += (
                f"<details><summary>{html.escape(attempt['task_id'])}: "
                f"{html.escape(label)}</summary><div class='attempt'><dl>"
                + "".join(
                    f"<dt>{label}</dt><dd>{html.escape(str(value))}</dd>" for label, value in fields
                )
                + "</dl><p>Preview a new attempt:</p><pre>"
                + html.escape(attempt["recovery_command"])
                + "</pre><p>"
                + html.escape(attempt["recovery_note"])
                + "</p></div></details>"
            )
    style = (
        "body{font:16px system-ui;max-width:720px;margin:3rem auto;padding:0 1rem;color:#17202a}"
        "table{border-collapse:collapse}th,td{padding:.45rem .8rem;border-bottom:1px solid #d8dee4;"
        "text-align:left}.status{font-weight:700}pre{white-space:pre-wrap;overflow-wrap:anywhere}"
        "details{margin:1rem 0;border:1px solid #d8dee4}"
        "summary{min-height:44px;box-sizing:border-box;padding:.75rem;cursor:pointer}"
        "details pre{padding:0 .75rem}code{overflow-wrap:anywhere}"
        ".attempt{padding:0 .75rem}dt{font-weight:600;margin-top:.6rem}"
        "dd{margin:0;overflow-wrap:anywhere}"
        ".reasons{padding:0 2rem 1rem}"
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>AWB evidence report</title>"
        f"<style>{style}</style><main><h1>AWB evidence report</h1>"
        f'<p class="status">{status}</p><p>Run directory: <code>{run_dir}</code></p>'
        f"<table>{rows}</table>{execution}<p>Failed tasks: {html.escape(failed)}</p>"
        f"{evidence}<p>Next step: {next_step}</p></main></html>"
    )
