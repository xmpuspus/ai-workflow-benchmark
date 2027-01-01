"""Cost-per-solved-task report grouped by tool and billing unit."""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from dataclasses import dataclass


@dataclass
class CostReport:
    tool: str
    n_tasks: int
    n_solved: int
    total_cost_usd: float
    cost_per_task: float
    cost_per_solved: float | None
    wasted_cost_usd: float
    total_tokens: int | None
    tokens_per_solved: float | None
    total_credits: float | None
    credits_per_task: float | None
    credits_per_solved: float | None
    wasted_credits: float | None
    priced_attempts: int
    ranking_eligible: bool
    credit_attempts: int
    credit_status: str


def build_cost_report(results) -> list[CostReport]:
    """Group RunResults by tool and compute cost-per-solved-task figures.

    Incomplete USD figures are recorded subtotals only. Rank solved groups
    with complete estimates first, retaining the legacy order within each tier.
    """
    by_tool: dict[str, list] = defaultdict(list)
    for r in results:
        if not isinstance(r.outcome.success, bool):
            raise ValueError(f"Task {r.task_id!r}: outcome.success must be Boolean")
        by_tool[r.tool].append(r)

    reports = []
    unrounded = {}
    for tool, rs in by_tool.items():
        n_tasks = len(rs)
        solved = [r for r in rs if r.outcome.success]
        n_solved = len(solved)
        recorded = [
            (r, amount)
            for r in rs
            if type(amount := r.cost.estimated_cost_usd) in (int, float)
            and 0 <= amount < math.inf
        ]
        priced = sum(r.cost.usage_status == "complete" for r, _ in recorded)
        total_cost = sum(amount for _, amount in recorded)
        if total_cost > sys.float_info.max:
            raise ValueError(f"USD total for {tool!r} exceeds the supported range")
        wasted_cost = sum(amount for r, amount in recorded if not r.outcome.success)
        counts = [v for r in rs for v in (r.cost.input_tokens, r.cost.output_tokens)]
        total_tokens = sum(counts) if all(type(v) is int and v >= 0 for v in counts) else None
        recorded_credits = [
            (r, value)
            for r in rs
            if type(value := r.cost.estimated_credits) in (int, float) and 0 <= value < math.inf
        ]
        credit_attempts = sum(r.cost.usage_status == "complete" for r, _ in recorded_credits)
        credit_status = "complete" if credit_attempts == n_tasks else "incomplete"
        if all(r.cost.estimated_credits is None for r in rs):
            credit_status = "absent"
        try:
            total_credits = sum(v for _, v in recorded_credits) if recorded_credits else None
            wasted_credits = (
                sum(v for r, v in recorded_credits if not r.outcome.success)
                if recorded_credits
                else None
            )
            if total_credits is not None and total_credits > sys.float_info.max:
                raise OverflowError
        except OverflowError:
            # Native credits are optional and do not determine USD eligibility.
            credit_status = "overflow"
            total_credits = wasted_credits = None
        cost_per_task = total_cost / n_tasks if n_tasks else 0.0
        cost_per_solved = (total_cost / n_solved) if n_solved and recorded else None
        unrounded[tool] = cost_per_solved
        tokens_per_solved = (
            total_tokens / n_solved if n_solved and total_tokens is not None else None
        )
        reports.append(
            CostReport(
                tool=tool,
                n_tasks=n_tasks,
                n_solved=n_solved,
                priced_attempts=priced,
                credit_attempts=credit_attempts,
                credit_status=credit_status,
                ranking_eligible=bool(n_solved and priced == n_tasks),
                total_cost_usd=round(total_cost, 4),
                cost_per_task=round(cost_per_task, 4),
                cost_per_solved=round(cost_per_solved, 4) if cost_per_solved is not None else None,
                wasted_cost_usd=round(wasted_cost, 4),
                total_tokens=total_tokens,
                tokens_per_solved=(
                    round(tokens_per_solved, 1) if tokens_per_solved is not None else None
                ),
                total_credits=round(total_credits, 4) if total_credits is not None else None,
                credits_per_task=(
                    round(total_credits / n_tasks, 4)
                    if total_credits is not None and n_tasks
                    else None
                ),
                credits_per_solved=(
                    round(total_credits / n_solved, 4)
                    if total_credits is not None and n_solved
                    else None
                ),
                wasted_credits=(round(wasted_credits, 4) if wasted_credits is not None else None),
            )
        )

    reports.sort(
        key=lambda c: (not c.ranking_eligible, c.cost_per_solved is None, unrounded[c.tool] or 0)
    )
    return reports
