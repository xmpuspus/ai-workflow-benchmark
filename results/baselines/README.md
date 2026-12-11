# AWB Baselines

This directory holds the immutable per-release results AWB publishes
alongside each tagged version. Each file is the output of `awb export`
from a full-suite or fast-check run.

## File format

`<tool>-<awb_version>-<scope>.json` (where `scope` is `full` or
`fast-check`) emitted by `awb export`:

```jsonc
{
  "spec_version": "awb/v2",
  "submission": {
    "submitter": "anonymous",
    "submitted_at": "2026-05-24T01:54:23Z",
    "tool":    { "name": "claude-code-custom", "version": "..." },
    "model":   { "name": "..." },
    "environment": {
      "os": "Darwin 25.5.0",
      "hardware_class": "other",
      "hardware_detail": "Apple M5, 24GB"
    },
    "awb_version": "1.4.0",
    "readiness": { "composite": 86.0, "correctness": 75.0, ... },
    "trace_summary": { "read_tests_before_edit": 25.0, "no_out_of_scope_edits": 74.1, ... }
  },
  "results": [
    { "task_id": "BF-001", "runs": [ { ..., "trace_grade": { ... } | null } ] },
    ...
  ]
}
```

The `submission.awb_version` field records the AWB release. When present,
`task_set_hash` identifies the task set.

`submission.readiness` is the Production Readiness composite (and its 7
sub-scores) over the run. Each run carries a `trace_grade` block with the
four deterministic behavior rubrics, and `submission.trace_summary` averages
them. **`trace_grade` / `trace_summary` are `null` when the trace has no
gradeable spans** — for a tool that runs without streaming tool events (e.g.
Aider's `--no-stream`) or a run predating the v1.4 span-translation fix. A
`null` is reported instead of a misleading perfect 100. The shipped
`claude-code-custom-1.4.0-fast-check.json` carries real, discriminating grades
(e.g. `no_out_of_scope_edits` ranges 17-100 across the 8 tasks).

## Generating a baseline

```bash
# Fast-check baseline (8 representative tasks, 1 run, ~15 min, ~$4)
awb run --fast-check claude-code-custom
awb export results/runs/<run_id>/ \
  -o results/baselines/claude-code-custom-1.4.0-fast-check.json

# Full-suite baseline (100 tasks, 3 runs each, ~3 hrs, ~$150)
awb run --runs 3 claude-code-custom
awb run --runs 3 claude-code-vanilla
awb export results/runs/<run_id>/ \
  -o results/baselines/claude-code-custom-1.4.0-full.json
```

## Cross-version comparison

For a controlled comparison, match the tasks, model, runtime, run settings,
and grader. The v1.4.0 fast-check export records an unknown model, so use it
as an exploratory reference and run a matched replay for comparison.
`awb compare-submissions` accepts two baseline files and produces a
significance-tested side-by-side report.

## Live leaderboard

Pushing a new baseline file to `main` triggers
`.github/workflows/leaderboard.yml`, which rebuilds the static
HTML leaderboard and deploys to GitHub Pages.
