"""Integration tests for CLI commands."""

import json
import tempfile
from pathlib import Path

import yaml


def test_partial_credit_sum_validation():
    """validate_task_yaml rejects tasks where partial_credit doesn't sum to 100."""
    from awb.core.task_loader import validate_task_yaml

    with tempfile.TemporaryDirectory() as tmpdir:
        bad_task = {
            "id": "BF-099",
            "category": "bug-fix",
            "title": "Test task with bad partial credit that is long enough",
            "difficulty": "easy",
            "estimated_minutes": 10,
            "languages": ["python"],
            "repo": {"url": "https://github.com/test/test", "commit": "abc1234"},
            "issue": {"description": "Fix a bug in the application code"},
            "verification": {
                "test_commands": ["pytest"],
                "partial_credit": [
                    {"criterion": "A", "points": 60, "check": "true"},
                    {"criterion": "B", "points": 30, "check": "true"},
                ],
            },
            "constraints": {"max_iterations": 20, "timeout_seconds": 300},
        }
        task_file = Path(tmpdir) / "BF-099.yaml"
        with task_file.open("w") as f:
            yaml.dump(bad_task, f)

        errors = validate_task_yaml(task_file)
        assert any("100" in str(e) for e in errors), f"Expected sum-to-100 error, got: {errors}"


def test_migrate_results_adds_version():
    """migrate-results adds version field to v0.5.x results."""
    from click.testing import CliRunner

    from awb.cli import cli

    with tempfile.TemporaryDirectory() as tmpdir:
        old_dir = Path(tmpdir) / "old"
        new_dir = Path(tmpdir) / "new"
        old_dir.mkdir()

        result_data = {
            "task_id": "BF-001",
            "tool": "test",
            "outcome": {"success": True, "partial_credit_score": 100, "partial_credit_max": 100},
        }
        with (old_dir / "BF-001.json").open("w") as f:
            json.dump(result_data, f)

        runner = CliRunner()
        result = runner.invoke(cli, ["migrate-results", str(old_dir), "--output", str(new_dir)])
        assert result.exit_code == 0

        migrated = list(new_dir.rglob("*.json"))
        assert len(migrated) == 1
        with migrated[0].open() as f:
            data = json.load(f)
        assert data["version"] == "1.0"
        assert "_v05x_original" in data


def test_compare_missing_tasks(tmp_path):
    """Only a recorded unsuccessful attempt should display FAIL."""
    from click.testing import CliRunner

    from awb.cli import cli

    for tool, tasks in [("left", {"A": 100, "B": 0}), ("right", {"B": 100, "C": 0})]:
        directory = tmp_path / tool
        directory.mkdir()
        for task, score in tasks.items():
            receipt = {
                "task_id": task,
                "tool": tool,
                "run_id": tool,
                "timestamp": "2026-01-01T00:00:00Z",
                "outcome": {
                    "success": score == 100,
                    "partial_credit_score": score,
                    "partial_credit_max": 100,
                },
            }
            (directory / f"{task}.json").write_text(json.dumps(receipt))

    args = ["compare", str(tmp_path / "left"), str(tmp_path / "right")]
    runner = CliRunner()
    text = runner.invoke(cli, args)
    assert text.exit_code == 0, text.output
    assert "Task IDs in both runs: 1/3" in text.output
    assert text.output.count("MISSING") == text.output.count("FAIL") == 2
    assert "Mean score Δ: +100.0" in text.output
    assert "(n=1)" in text.output

    result = runner.invoke(cli, [*args, "--format", "json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)["rows"]
    assert [(r["score_a"], r["score_b"]) for r in rows] == [(100, None), (0, 100), (None, 0)]
    assert [r["score_delta"] for r in rows] == [None, 100, None]

    (tmp_path / "left" / "B.json").unlink()
    disjoint = runner.invoke(cli, args)
    assert disjoint.exit_code == 0
    assert "Task IDs in both runs: 0/3" in disjoint.output
    assert disjoint.output.count("MISSING") == 3
    assert "Mean score" not in disjoint.output


def test_compare_rejects_ambiguous_runs(tmp_path):
    from click.testing import CliRunner

    from awb.cli import cli

    receipt = {
        "task_id": "A",
        "tool": "first",
        "run_id": "run",
        "timestamp": "2026-01-01T00:00:00Z",
        "outcome": {"success": True, "partial_credit_score": 100, "partial_credit_max": 100},
    }
    valid = tmp_path / "valid"
    ambiguous = tmp_path / "ambiguous"
    for directory in (valid, ambiguous):
        directory.mkdir()
        (directory / "one.json").write_text(json.dumps(receipt))

    runner = CliRunner()
    for extra, reason in [
        (receipt, "duplicate task ID"),
        ({**receipt, "tool": "second", "task_id": "B"}, "multiple tools"),
    ]:
        (ambiguous / "two.json").write_text(json.dumps(extra))
        for side, pair in enumerate(((ambiguous, valid), (valid, ambiguous)), start=1):
            for fmt in ("text", "json"):
                args = ["compare", str(pair[0]), str(pair[1]), "--format", fmt]
                result = runner.invoke(cli, args)
                assert result.exit_code == 2, result.output
                assert result.stdout == ""
                assert f"RUN_DIR_{side}" in result.stderr
                assert reason in result.stderr


def test_compare_recorded_measurements(tmp_path):
    from click.testing import CliRunner

    from awb.cli import cli

    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    receipt = {
        "task_id": "A",
        "tool": "test",
        "run_id": "run",
        "timestamp": "2026-01-01T00:00:00Z",
        "outcome": {"success": True, "partial_credit_score": 100, "partial_credit_max": 100},
    }
    known = {
        **receipt,
        "metrics": {"wall_clock_seconds": 10},
        "cost": {"estimated_cost_usd": 3, "usage_status": "complete"},
    }
    (right / "a.json").write_text(json.dumps(known))
    runner = CliRunner()
    for extra, seconds, cost in [
        ({}, None, None),
        ({"metrics": {"wall_clock_seconds": 0}}, 0, None),
        ({"cost": {"estimated_cost_usd": 0, "usage_status": "complete"}}, None, 0),
        ({"cost": {"estimated_cost_usd": 0}}, None, None),
        ({"cost": {"estimated_cost_usd": 1, "usage_status": "partial"}}, None, 1),
        ({"metrics": {"wall_clock_seconds": True}, "cost": {"estimated_cost_usd": -1}}, None, None),
    ]:
        (left / "a.json").write_text(json.dumps({**receipt, **extra}))
        for side, first, second in [("a", left, right), ("b", right, left)]:
            args = ["compare", str(first), str(second)]
            result = runner.invoke(cli, [*args, "--format", "json"])
            assert result.exit_code == 0, result.output
            payload = json.loads(result.output)
            row = payload["rows"][0]
            coverage = payload["delta_coverage"]
            assert coverage["shared"] == coverage["score"] == 1
            assert coverage["time"] == int(seconds is not None)
            assert coverage["cost"] == int(cost == 0)
            assert coverage["missing_or_invalid_time"] == int(seconds is None)
            if cost == 1:
                assert coverage["incomplete_usage"] == 1
                assert coverage["missing_or_invalid_cost"] == 0
            assert row[f"time_{side}"] == seconds
            assert row[f"cost_{side}"] == cost
            assert row["score_delta"] == 0
            text = runner.invoke(cli, args)
            assert text.exit_code == 0, text.output
            assert ("10s" in text.output) == (seconds == 0)
            assert ("$" in text.output) == (cost == 0)


def test_compare_pair_provenance(tmp_path):
    from click.testing import CliRunner

    from awb.cli import cli

    left, right = tmp_path / "left", tmp_path / "right"
    for directory, score in [(left, 30), (right, 90)]:
        directory.mkdir()
        for task, value in [("BF-002", 60), ("BF-001", score)]:
            receipt = {
                "task_id": task,
                "tool": directory.name,
                "model": directory.name,
                "run_id": directory.name,
                "timestamp": "2026-01-01T00:00:00Z",
                "task_definition_hash": "a" * 64,
                "evaluator_version": "v1",
                "outcome": {
                    "success": value == 90,
                    "partial_credit_score": value,
                    "partial_credit_max": 100,
                },
                "metrics": {"wall_clock_seconds": value},
                "cost": {"estimated_cost_usd": value, "usage_status": "complete"},
            }
            (directory / f"{task}.json").write_text(json.dumps(receipt))

    runner = CliRunner()
    args = ["compare", str(left), str(right)]
    receipt = json.loads((right / "BF-001.json").read_text())
    for fingerprint, version, task_status, evaluator_status in [
        ("b" * 64, "v1", "mismatch", "match"),
        ("a" * 64, "v2", "match", "mismatch"),
        ("b" * 64, "v2", "mismatch", "mismatch"),
        (" ", "v2", "unknown", "mismatch"),
        (" ", "unknown", "unknown", "unknown"),
    ]:
        receipt.update(task_definition_hash=fingerprint, evaluator_version=version)
        (right / "BF-001.json").write_text(json.dumps(receipt))
        result = runner.invoke(cli, [*args, "--format", "json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        first, second = payload["rows"]
        coverage = payload["delta_coverage"]
        assert coverage["shared"] == 2
        assert first["provenance"] == {
            "task_definition_hash": task_status,
            "evaluator_version": evaluator_status,
        }
        assert first["score_a"] == first["time_a"] == first["cost_a"] == 30
        assert first["score_b"] == first["time_b"] == first["cost_b"] == 90
        assert second["score_delta"] == 0
        text = runner.invoke(cli, args)
        assert text.exit_code == 0, text.output
        if "mismatch" in (task_status, evaluator_status):
            assert coverage["provenance_conflicts"] == 1
            assert coverage["score"] == coverage["time"] == coverage["cost"] == 1
            assert "Delta coverage across 2 shared IDs: score 1, time 1, cost 1." in text.output
            assert first["score_delta"] is None
            assert "Mean score Δ: 0.0" in text.output and "ties 1  (n=1)" in text.output
            assert "+60s" not in text.output and "$+60.00" not in text.output
        else:
            assert coverage["provenance_conflicts"] == 0
            assert coverage["score"] == coverage["time"] == coverage["cost"] == 2
            assert first["score_delta"] == 60
            assert "unverified 1" in text.output and "Mean score Δ: +30.0" in text.output


def test_compare_unavailable_scores(tmp_path):
    from click.testing import CliRunner

    from awb.cli import cli

    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()

    def save(directory, task, points, maximum, fingerprint="", success=False):
        receipt = {
            "task_id": task,
            "tool": directory.name,
            "run_id": directory.name,
            "timestamp": "2026-01-01T00:00:00Z",
            "task_definition_hash": fingerprint,
            "outcome": {
                "success": success,
                "partial_credit_score": points,
                "partial_credit_max": maximum,
            },
            "metrics": {"wall_clock_seconds": 1},
            "cost": {"estimated_cost_usd": 1, "usage_status": "complete"},
        }
        (directory / f"{task}.json").write_text(json.dumps(receipt))

    runner = CliRunner()
    args = ["compare", str(left), str(right)]
    save(right, "A", 100, 100, success=True)
    for points, maximum in [
        (0, 0), (1, -1), (-1, 1), (2, 1), (True, 1), (0, True),
        (None, 1), ("1", 1), (float("nan"), 1), (0, float("inf")),
    ]:
        save(left, "A", points, maximum)
        result = runner.invoke(cli, [*args, "--format", "json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        row = payload["rows"][0]
        assert row["score_a"] is row["score_delta"] is None
        assert row["score_b"] == 100 and row["unavailable_score_sides"] == ["a"]
        assert row["pass_a"] is False and row["pass_b"] is True
        coverage = payload["delta_coverage"]
        assert coverage["unavailable_score"] == 1
        assert coverage["score"] == coverage["time"] == coverage["cost"] == 0
        text = runner.invoke(cli, args)
        assert text.exit_code == 0, text.output
        assert "FAIL" in text.output and "PASS" in text.output and "MISSING" not in text.output
        assert "score unavailable" in text.output and "Mean score" not in text.output

    for a, b, tied in [
        ((0.1, 0.3), (1, 3), True),
        ((0, 1), (1e-20, 1), False),
        ((0.5, 1), (0.50000000000001, 1), False),
    ]:
        save(left, "A", *a)
        save(right, "A", *b)
        for first, second, sign in [(left, right, 1), (right, left, -1)]:
            pair = ["compare", str(first), str(second)]
            result = runner.invoke(cli, [*pair, "--format", "json"])
            text = runner.invoke(cli, pair)
            assert result.exit_code == text.exit_code == 0
            delta = json.loads(result.output)["rows"][0]["score_delta"]
            if tied:
                assert delta == 0
                assert "Mean score Δ: 0.0  wins 0 / losses 0 / ties 1" in text.output
            else:
                assert delta * sign > 0
                assert ("wins 1" if sign > 0 else "losses 1") in text.output

    save(left, "A", 0, 0)
    save(right, "A", 100, 100, success=True)
    save(left, "B", 0.25, 0.5)
    save(right, "B", 50, 100)
    save(left, "C", 0, 0, "first")
    save(right, "C", 0, 100, "second")
    payload = json.loads(runner.invoke(cli, [*args, "--format", "json"]).output)
    coverage = payload["delta_coverage"]
    assert coverage["shared"] == 3
    assert coverage["provenance_conflicts"] == coverage["unavailable_score"] == 1
    assert coverage["score"] == coverage["time"] == coverage["cost"] == 1
    assert payload["rows"][1]["score_a"] == 50
    assert payload["rows"][2]["score_b"] == 0
    assert "wins 0 / losses 0 / ties 1  (n=1)" in runner.invoke(cli, args).output

    save(left, "A", 0, 100, success=2)
    error = runner.invoke(cli, [*args, "--format", "json"])
    assert error.exit_code == 2 and not error.stdout and "outcome.success" in error.stderr
