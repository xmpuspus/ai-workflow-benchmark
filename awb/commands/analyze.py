"""analyze commands, compare, gap, stability."""

from __future__ import annotations

import dataclasses
import math
import sys
from pathlib import Path

import click
from rich.panel import Panel
from rich.table import Table

from awb.commands._shared import (
    BAD,
    INFO,
    MUTED,
    OK,
    bar,
    confidence_label,
    console,
    emit_json,
    load_results_from_dirs,
    resolve_run_dir_or_exit,
    score_style,
)


def _measurement(value: object) -> float | None:
    return value if type(value) in (int, float) and 0 <= value < math.inf else None


def _provenance_status(left: object, right: object) -> str:
    for value in (left, right):
        if not isinstance(value, str) or value.strip().lower() in ("", "unknown"):
            return "unknown"
    return "match" if left == right else "mismatch"


def _score_percent(points: object, maximum: object) -> float | None:
    score = _measurement(points)
    limit = _measurement(maximum)
    if score is None or limit is None or limit == 0 or score > limit:
        return None
    return score / limit * 100


def _comparison_status(present: bool, passed: bool) -> str:
    if not present:
        return f"[{MUTED}]MISSING[/{MUTED}]"
    return f"[{OK}]PASS[/{OK}]" if passed else f"[{BAD}]FAIL[/{BAD}]"


@click.command()
@click.argument("run_dir_1", type=click.Path(exists=True))
@click.argument("run_dir_2", type=click.Path(exists=True))
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format. 'json' emits the comparison as a JSON document on stdout.",
)
def compare(run_dir_1: str, run_dir_2: str, fmt: str):
    """Compare two runs, each with one tool and at most one result per task."""
    from awb.core.results import ResultRecorder

    recorder = ResultRecorder()

    def load_side(directory: str):
        results = []
        measurements = {}
        for result, raw in recorder.iter_run_records(Path(directory)):
            if not isinstance(result.outcome.success, bool):
                raise click.BadParameter(
                    f"Task {result.task_id!r}: outcome.success must be Boolean"
                )
            results.append(result)
            # Read before legacy defaults turn omitted measurements into zero.
            seconds = _measurement(raw.get("metrics", {}).get("wall_clock_seconds"))
            cost = _measurement(raw.get("cost", {}).get("estimated_cost_usd"))
            measurements[result.task_id] = seconds, cost
        return results, measurements

    results_1, measurements_1 = load_side(run_dir_1)
    results_2, measurements_2 = load_side(run_dir_2)

    if not results_1 or not results_2:
        console.print(f"[{BAD}]One or both run directories are empty[/{BAD}]")
        sys.exit(1)

    for argument, results in (("RUN_DIR_1", results_1), ("RUN_DIR_2", results_2)):
        if any(r.tool != results[0].tool for r in results):
            raise click.BadParameter(
                "multiple tools found. Use a separate run directory for each tool.",
                param_hint=argument,
            )
        if len({r.task_id for r in results}) != len(results):
            raise click.BadParameter(
                "duplicate task ID. Use one result per task or awb stability for repeats.",
                param_hint=argument,
            )

    tool_1 = results_1[0].tool
    tool_2 = results_2[0].tool

    map_1 = {r.task_id: r for r in results_1}
    map_2 = {r.task_id: r for r in results_2}
    all_tasks = sorted(set(map_1.keys()) | set(map_2.keys()))

    rows: list[dict] = []
    score_diffs: list[float] = []
    missing_time = missing_cost = incomplete_usage = 0
    exclusions = []
    unavailable = 0
    unverified = []
    for tid in all_tasks:
        r1 = map_1.get(tid)
        r2 = map_2.get(tid)
        sc1 = (
            _score_percent(r1.outcome.partial_credit_score, r1.outcome.partial_credit_max)
            if r1
            else None
        )
        sc2 = (
            _score_percent(r2.outcome.partial_credit_score, r2.outcome.partial_credit_max)
            if r2
            else None
        )
        time_a, cost_a = measurements_1.get(tid, (None, None))
        time_b, cost_b = measurements_2.get(tid, (None, None))
        complete_a = r1 is not None and r1.usage_status == "complete"
        complete_b = r2 is not None and r2.usage_status == "complete"
        unscored = []
        if r1 and sc1 is None:
            unscored.append("a")
        if r2 and sc2 is None:
            unscored.append("b")
        provenance = None
        delta = None
        if r1 and r2:
            provenance = {
                field: _provenance_status(getattr(r1, field), getattr(r2, field))
                for field in ("task_definition_hash", "evaluator_version")
            }
            conflicts = [field for field, status in provenance.items() if status == "mismatch"]
            if conflicts:
                scores = "" if unscored else f" (scores {sc1} vs {sc2})"
                exclusions.append(f"Excluded {tid!r}: {', '.join(conflicts)} mismatch{scores}")
            elif sc1 is None or sc2 is None:
                unavailable += 1
            else:
                if "unknown" in provenance.values():
                    unverified.append(tid)
                # Ignore rounding from equivalent ratios without flattening tiny gains from zero.
                tied = math.isclose(sc1, sc2, rel_tol=1e-15, abs_tol=0.0)
                delta = 0.0 if tied else sc2 - sc1
                score_diffs.append(delta)
                missing_time += time_a is None or time_b is None
                if cost_a is None or cost_b is None:
                    missing_cost += 1
                elif not (complete_a and complete_b):
                    incomplete_usage += 1

        # Keep positive partial estimates in JSON, but never compare incomplete totals.
        if not complete_a and (cost_a == 0 or fmt == "text"):
            cost_a = None
        if not complete_b and (cost_b == 0 or fmt == "text"):
            cost_b = None
        rows.append(
            {
                "task_id": tid,
                "tool_a": tool_1,
                "tool_b": tool_2,
                "pass_a": bool(r1 and r1.outcome.success),
                "pass_b": bool(r2 and r2.outcome.success),
                "score_a": sc1,
                "score_b": sc2,
                "score_delta": delta,
                "provenance": provenance,
                "time_a": time_a,
                "time_b": time_b,
                "cost_a": cost_a,
                "cost_b": cost_b,
            }
        )
        if unscored:
            rows[-1]["unavailable_score_sides"] = unscored

    shared = len(map_1.keys() & map_2.keys())
    coverage = {
        "shared": shared,
        "provenance_conflicts": len(exclusions),
        "unavailable_score": unavailable,
        "score": len(score_diffs),
        "time": len(score_diffs) - missing_time,
        "cost": len(score_diffs) - missing_cost - incomplete_usage,
        "missing_or_invalid_time": missing_time,
        "missing_or_invalid_cost": missing_cost,
        "incomplete_usage": incomplete_usage,
    }
    if fmt == "json":
        emit_json({"tool_a": tool_1, "tool_b": tool_2, "rows": rows, "delta_coverage": coverage})
        return

    table = Table(title=f"{tool_1} vs {tool_2}", header_style="bold")
    table.add_column("Task")
    table.add_column(tool_1)
    table.add_column(tool_2)
    table.add_column("Score Δ", justify="right")
    table.add_column("Time Δ", justify="right")
    table.add_column("Cost Δ", justify="right")
    for row in rows:
        s1 = _comparison_status(row["task_id"] in map_1, row["pass_a"])
        s2 = _comparison_status(row["task_id"] in map_2, row["pass_b"])
        delta = row["score_delta"]
        if delta is None:
            table.add_row(row["task_id"], s1, s2, "-", "-", "-")
            continue
        delta_str = (
            f"[{OK}]+{delta:.0f}[/{OK}]"
            if delta > 0
            else f"[{BAD}]{delta:.0f}[/{BAD}]"
            if delta < 0
            else f"[{MUTED}]0[/{MUTED}]"
        )
        time_a, time_b = row["time_a"], row["time_b"]
        time_delta = "-" if time_a is None or time_b is None else f"{time_b - time_a:+.0f}s"
        cost_a, cost_b = row["cost_a"], row["cost_b"]
        cost_delta = "-" if cost_a is None or cost_b is None else f"${cost_b - cost_a:+.2f}"
        table.add_row(row["task_id"], s1, s2, delta_str, time_delta, cost_delta)
    console.print(table)
    if shared < len(all_tasks):
        console.print(f"Task IDs in both runs: {shared}/{len(all_tasks)}.")
    for reason in exclusions:
        click.echo(reason)
    for row in rows:
        if sides := row.get("unavailable_score_sides"):
            label = "first run" if sides == ["a"] else "second run"
            if len(sides) == 2:
                label = "both runs"
            click.echo(f"{row['task_id']!r}: score unavailable in {label}.")
    if any("unavailable_score_sides" in row for row in rows):
        click.echo("Scores require finite points from zero through a positive finite maximum.")
    if 0 < len(unverified) < len(score_diffs):
        click.echo("Unverified task IDs: " + ", ".join(map(repr, unverified)))
    if shared:
        heading = "Score pairing" if unavailable else "Task hash and evaluator version"
        click.echo(
            f"{heading} across {shared} shared IDs: "
            f"matched {len(score_diffs) - len(unverified)}, "
            f"unverified {len(unverified)} (included), "
            f"excluded {len(exclusions) + unavailable}."
        )
        click.echo(
            f"Delta coverage across {shared} shared IDs: score {coverage['score']}, "
            f"time {coverage['time']}, cost {coverage['cost']}."
        )
        if missing_time or missing_cost or incomplete_usage:
            click.echo(
                f"Unavailable for score pairs: missing or invalid time {missing_time}, "
                f"missing or invalid cost {missing_cost}, incomplete usage {incomplete_usage}."
            )
    if score_diffs:
        mean_delta = sum(score_diffs) / len(score_diffs)
        wins = sum(1 for d in score_diffs if d > 0)
        losses = sum(1 for d in score_diffs if d < 0)
        ties = sum(1 for d in score_diffs if d == 0)
        mean_str = (
            f"[{OK}]+{mean_delta:.1f}[/{OK}]"
            if mean_delta > 0
            else f"[{BAD}]{mean_delta:.1f}[/{BAD}]"
            if mean_delta < 0
            else f"[{MUTED}]0.0[/{MUTED}]"
        )
        console.print(
            f"\nMean score Δ: {mean_str}  "
            f"wins {wins} / losses {losses} / ties {ties}  (n={len(score_diffs)})"
        )


@click.command()
@click.argument("run_dir", required=False, type=click.Path())
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format. 'json' emits the GapReport as a JSON document on stdout.",
)
@click.option(
    "--prescribe",
    is_flag=True,
    default=False,
    help="Add concrete CLAUDE.md config fixes for sustained rubric/capability gaps.",
)
def gap(run_dir: str | None, fmt: str, prescribe: bool):
    """Analyze capability gaps and suggest workflow improvements.

    RUN_DIR defaults to the most recently saved run (see --last-run
    plumbing in _shared.py) when omitted, or when passed the literal "last".
    """
    from awb.analysis.gap_analysis import generate_gap_report
    from awb.core.results import ResultRecorder
    from awb.core.task_loader import load_all_tasks

    resolved = resolve_run_dir_or_exit(run_dir, fmt)
    if (run_dir is None or run_dir == "last") and fmt == "text":
        console.print(f"[{MUTED}]using last run: {resolved}[/{MUTED}]")

    recorder = ResultRecorder()
    results = recorder.load_run(resolved)
    if not results:
        console.print(f"[{BAD}]No results found in directory[/{BAD}]")
        sys.exit(1)

    all_tasks = load_all_tasks()
    task_defs = {t.id: t for t in all_tasks}
    report = generate_gap_report(results, task_defs)

    presc_report = None
    if prescribe:
        from awb.analysis.prescriptions import build_prescriptions

        presc_report = build_prescriptions(results, task_defs, resolved)

    if fmt == "json":
        if presc_report is not None:
            payload = dataclasses.asdict(report)
            payload["prescriptions"] = presc_report
            emit_json(payload)
        else:
            emit_json(report)
        return

    overall_style = score_style(report.overall_score)
    console.print(
        f"\n[bold]{report.tool}[/bold]  Overall: "
        f"[bold {overall_style}]{report.overall_score:.1f}[/bold {overall_style}]\n"
    )

    tested = {
        name: cap_score
        for name, cap_score in report.capability_profile.scores.items()
        if cap_score.score is not None
    }
    if tested:
        worst_name = min(tested, key=lambda n: tested[n].score)
        worst = tested[worst_name]
        verdict = (
            f"Biggest gap: {worst_name} {worst.score:.0f}/100 across {worst.tasks_tested} tasks."
        )
        if presc_report is not None and presc_report.prescriptions:
            top_fix = presc_report.prescriptions[0]
            fix_title = top_fix.snippet.strip().splitlines()[0].lstrip("#").strip()
            verdict += f" Top fix: {fix_title}."
        console.print(f"{verdict}\n")

    console.print("[bold]Capability Profile[/bold]")
    for cap_name, cap_score in report.capability_profile.scores.items():
        label = cap_name.replace("_", " ")
        n = cap_score.tasks_tested
        if cap_score.score is not None:
            style = score_style(cap_score.score)
            conf = confidence_label(n)
            console.print(
                f"  {label:<24} [{style}]{bar(cap_score.score)}[/{style}]  "
                f"{cap_score.score:5.1f}  ({n:>2}, conf={conf})"
            )
        else:
            console.print(f"  {label:<24} [{MUTED}]{bar(None)}[/{MUTED}]   n/a   (0 tasks)")

    if report.failure_analyses:
        console.print(f"\n[bold]Failures ({len(report.failure_analyses)})[/bold]")
        for fa in report.failure_analyses:
            console.print(f"\n  [{BAD}]{fa.task_id}[/{BAD}]  {fa.task_title}")
            console.print(
                f"    Category: {fa.failure_category}  Score: {fa.partial_credit_pct:.0f}%"
            )
            console.print(f"    Capabilities: {', '.join(fa.capabilities_tested)}")
            if fa.criteria_failed:
                console.print(f"    [{BAD}]Failed:[/{BAD}] {', '.join(fa.criteria_failed)}")
            for s in fa.suggestions[:2]:
                console.print(f"    [{INFO}]->[/{INFO}] {s}")

    if report.systematic_patterns:
        console.print("\n[bold]Systematic Patterns[/bold]")
        for p in report.systematic_patterns:
            console.print(f"  - {p}")

    if report.top_improvement_actions:
        console.print("\n[bold]Top Suggestions[/bold]")
        for i, action in enumerate(report.top_improvement_actions, 1):
            console.print(f"  {i}. {action}")

    if presc_report is not None:
        console.print(f"\n[bold]Prescriptions ({len(presc_report.prescriptions)})[/bold]")
        console.print(
            f"[{MUTED}]traces graded: {presc_report.n_traces_graded}, "
            f"missing: {presc_report.n_traces_missing}[/{MUTED}]"
        )
        if not presc_report.prescriptions:
            console.print(f"[{MUTED}]No sustained gaps found (need >= 2 low tasks).[/{MUTED}]")
        for p in presc_report.prescriptions:
            deficit = p.observed_deficit
            deficit_str = f"  observed deficit {deficit:.0f} pts" if deficit is not None else ""
            console.print(
                f"\n  [{BAD}]{p.trigger}[/{BAD}]  severity={p.severity}{deficit_str}  "
                f"tasks={', '.join(p.affected_tasks)}"
            )
            console.print(f"    {p.rationale}")
            console.print(
                f"    [{MUTED}]Competing explanations: "
                f"{'; '.join(p.competing_explanations)}[/{MUTED}]"
            )
            console.print(f"    [{MUTED}]Proposed comparison: {p.proposed_comparison}[/{MUTED}]")
            console.print(Panel(p.snippet.rstrip("\n"), title=p.id, border_style=INFO))
        if presc_report.prescriptions:
            console.print(f"[{MUTED}]{presc_report.caveat}[/{MUTED}]")


@click.command()
@click.argument("run_dirs", nargs=-1, type=click.Path(exists=True))
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format. 'json' emits the stability report as a JSON array on stdout.",
)
def stability(run_dirs: tuple[str, ...], fmt: str):
    """Analyze per-task score stability across runs."""
    from awb.scoring.statistics import compute_stability_report

    results = load_results_from_dirs(run_dirs)
    if not results:
        console.print(f"[{BAD}]No results found[/{BAD}]")
        sys.exit(1)

    report = compute_stability_report(results)

    if fmt == "json":
        emit_json(report)
        return

    table = Table(title="Task Stability", header_style="bold")
    table.add_column("Task")
    table.add_column("Mean", justify="right")
    table.add_column("Std Dev", justify="right")
    table.add_column("Range", justify="right")
    table.add_column("Runs", justify="right")
    table.add_column("Status")
    for s in report:
        status = f"[{BAD}]UNSTABLE[/{BAD}]" if s.is_unstable else f"[{OK}]stable[/{OK}]"
        table.add_row(
            s.task_id,
            f"{s.mean_score:.0f}",
            f"{s.std_dev:.1f}",
            f"{s.score_range:.0f}",
            str(s.n_runs),
            status,
        )
    console.print(table)
    unstable = [s for s in report if s.is_unstable]
    console.print(f"\n{len(unstable)}/{len(report)} tasks unstable (>30pt range)")
