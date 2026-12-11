"""Tests for tool adapters."""

import pytest

from awb.adapters.base import ToolAdapter, ToolResult
from awb.adapters.registry import get_adapter, list_adapters


class TestToolResult:
    def test_default_values(self):
        r = ToolResult(success=True)
        assert r.success is True
        assert r.raw_output == ""
        assert r.stream_events == []
        assert r.exit_code == 0

    def test_custom_values(self):
        r = ToolResult(success=False, exit_code=1, raw_output="error")
        assert r.success is False
        assert r.exit_code == 1


class TestRegistry:
    def test_list_adapters_returns_all(self):
        adapters = list_adapters()
        assert len(adapters) >= 2
        names = [a[0] for a in adapters]
        assert "claude-code-vanilla" in names
        assert "claude-code-custom" in names

    def test_get_known_adapter(self):
        adapter = get_adapter("claude-code-vanilla")
        assert isinstance(adapter, ToolAdapter)
        assert adapter.name == "claude-code-vanilla"

    def test_get_unknown_adapter_raises(self):
        with pytest.raises(ValueError, match="Unknown adapter"):
            get_adapter("nonexistent-tool")


class TestClaudeCodeVanilla:
    def test_adapter_properties(self):
        adapter = get_adapter("claude-code-vanilla")
        assert adapter.name == "claude-code-vanilla"
        assert "Vanilla" in adapter.display_name

    def test_config_hash_is_stable(self):
        adapter = get_adapter("claude-code-vanilla")
        h1 = adapter.get_config_hash()
        h2 = adapter.get_config_hash()
        assert h1 == h2


class TestClaudeCodeCustom:
    def test_adapter_properties(self):
        adapter = get_adapter("claude-code-custom")
        assert adapter.name == "claude-code-custom"
        assert "Custom" in adapter.display_name


def test_gemini_adapter_registered():
    from awb.adapters.registry import _FALLBACK

    assert "gemini-cli" in _FALLBACK


def test_codex_adapter_registered():
    from awb.adapters.registry import _FALLBACK

    assert "codex-cli" in _FALLBACK


def test_windsurf_adapter_registered():
    from awb.adapters.registry import _FALLBACK

    assert "windsurf" in _FALLBACK


def test_copilot_adapter_registered():
    from awb.adapters.registry import _FALLBACK

    assert "copilot" in _FALLBACK


def test_gemini_config_hash_deterministic():
    from awb.adapters.gemini_cli import GeminiCliAdapter

    adapter = GeminiCliAdapter()
    assert adapter.get_config_hash() == adapter.get_config_hash()


def test_codex_config_hash_deterministic():
    from awb.adapters.codex_cli import CodexCliAdapter

    adapter = CodexCliAdapter()
    first = adapter.get_config_hash()
    assert len(first) == 16
    assert first == adapter.get_config_hash()


class TestCodexCliAdapter:
    def test_uses_current_noninteractive_json_interface(self):
        from awb.adapters.codex_cli import CodexCliAdapter

        cmd = CodexCliAdapter()._get_cmd("fix the bug", 20)

        assert cmd[:2] == ["codex", "exec"]
        assert "--json" in cmd
        assert "--ephemeral" in cmd
        assert cmd[cmd.index("--sandbox") : cmd.index("--sandbox") + 2] == [
            "--sandbox",
            "workspace-write",
        ]
        assert cmd[-1] == "fix the bug"
        assert "--output-format" not in cmd

    def test_alternate_config_dir_sets_codex_home(self, tmp_path):
        from awb.adapters.codex_cli import CodexCliAdapter

        assert CodexCliAdapter(config_dir=tmp_path)._get_env()["CODEX_HOME"] == str(tmp_path)

    def test_default_config_dir_does_not_override_codex_home(self):
        from pathlib import Path

        from awb.adapters.codex_cli import CodexCliAdapter

        env = CodexCliAdapter(config_dir=Path.home() / ".codex")._get_env()
        assert "CODEX_HOME" not in env

    def test_config_hash_covers_codex_harness_files(self, tmp_path):
        from awb.adapters.codex_cli import CodexCliAdapter

        (tmp_path / "config.toml").write_text('model = "gpt-test"\n')
        (tmp_path / "AGENTS.md").write_text("Run tests before done.\n")
        adapter = CodexCliAdapter(config_dir=tmp_path)
        before = adapter.get_config_hash()

        (tmp_path / "hooks.json").write_text('{"hooks": {}}\n')

        assert adapter.get_config_hash() != before

    def test_chatgpt_credit_pricing_matches_configured_model(self, tmp_path):
        from awb.adapters.codex_cli import CodexCliAdapter

        (tmp_path / "config.toml").write_text('model = "gpt-5.6-sol"\nservice_tier = "default"\n')

        pricing = CodexCliAdapter(config_dir=tmp_path).get_model_pricing()

        assert pricing == {
            "billing_unit": "credits",
            "input_per_m": 125.0,
            "cached_input_per_m": 12.5,
            "output_per_m": 750.0,
            "usd_per_credit": 0.04,
        }

    def test_fast_mode_applies_documented_credit_multiplier(self, tmp_path):
        from awb.adapters.codex_cli import CodexCliAdapter

        (tmp_path / "config.toml").write_text('model = "gpt-5.6-sol"\nservice_tier = "fast"\n')

        pricing = CodexCliAdapter(config_dir=tmp_path).get_model_pricing()

        assert pricing["input_per_m"] == pytest.approx(312.5)
        assert pricing["cached_input_per_m"] == pytest.approx(31.25)
        assert pricing["output_per_m"] == pytest.approx(1875.0)

    @pytest.mark.parametrize(
        ("event_types", "exit_code", "success"),
        [
            (["turn.started"], 0, False),
            (["turn.failed"], 0, False),
            (["turn.started", "turn.completed"], 0, True),
            (["error", "turn.completed"], 0, True),
            (["turn.completed"], 7, False),
            (["turn.failed", "turn.completed"], 0, False),
            (["turn.completed", "turn.failed"], 0, False),
            (["turn.completed", "turn.completed"], 0, False),
            (["turn.completed", "turn.started"], 0, False),
        ],
    )
    async def test_execute_requires_completed_turn(
        self, tmp_path, monkeypatch, event_types, exit_code, success
    ):
        import asyncio
        import json
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from awb.adapters.codex_cli import CodexCliAdapter

        events = [{"type": kind} for kind in event_types]
        stdout = asyncio.StreamReader()
        for event in events:
            stdout.feed_data((json.dumps(event) + "\n").encode())
        stdout.feed_eof()
        stderr = asyncio.StreamReader()
        stderr.feed_eof()
        proc = SimpleNamespace(stdout=stdout, stderr=stderr, returncode=exit_code, wait=AsyncMock())
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
        adapter = CodexCliAdapter(config_dir=tmp_path)
        monkeypatch.setattr(adapter, "get_version", lambda: "synthetic")
        seen = []
        result = await adapter.execute("example", tmp_path, timeout_seconds=2, on_event=seen.append)
        assert result.stream_events == seen == events
        assert result.exit_code == exit_code
        assert result.success is success

    def test_execute_streams_json_events_to_callback(self, tmp_path):
        import asyncio
        import json as _json
        import sys

        from awb.adapters.codex_cli import CodexCliAdapter

        events = [
            {"type": "thread.started", "thread_id": "t"},
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 40,
                    "output_tokens": 20,
                    "reasoning_output_tokens": 5,
                },
            },
        ]
        script = tmp_path / "fake_codex.py"
        script.write_text(
            "import json\n"
            f"events = {_json.dumps(events)!r}\n"
            "for event in json.loads(events):\n"
            "    print(json.dumps(event), flush=True)\n"
        )
        adapter = CodexCliAdapter(config_dir=tmp_path)
        adapter._get_cmd = lambda prompt, max_turns: [sys.executable, str(script)]
        seen = []

        result = asyncio.run(
            adapter.execute("do a thing", tmp_path, timeout_seconds=30, on_event=seen.append)
        )

        assert result.success is True
        assert result.stream_events == events
        assert seen == events
        assert adapter._streams_events_inline is True

    def test_execute_survives_oversized_jsonl_line(self, tmp_path):
        import asyncio
        import json as _json
        import sys

        from awb.adapters.codex_cli import CodexCliAdapter

        oversized = _json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "x" * 100_000},
            }
        )
        script = tmp_path / "oversized_codex.py"
        script.write_text(
            "import sys\n"
            f"sys.stdout.write({oversized!r} + chr(10))\n"
            'sys.stdout.write(\'{"type":"turn.completed","usage":{"input_tokens":1}}\' '
            "+ chr(10))\n"
        )
        adapter = CodexCliAdapter(config_dir=tmp_path)
        adapter._get_cmd = lambda prompt, max_turns: [sys.executable, str(script)]

        result = asyncio.run(adapter.execute("do a thing", tmp_path, timeout_seconds=30))

        assert result.success is True
        assert result.stream_events[-1]["type"] == "turn.completed"

    def test_cancellation_terminates_process_group(self, tmp_path, monkeypatch):
        import asyncio
        import sys

        from awb.adapters.codex_cli import CodexCliAdapter

        script = tmp_path / "slow_codex.py"
        script.write_text("import time\ntime.sleep(30)\n")
        adapter = CodexCliAdapter(config_dir=tmp_path)
        adapter._get_cmd = lambda prompt, max_turns: [sys.executable, str(script)]
        kill_calls = []
        real_killpg = __import__("os").killpg

        def record_killpg(pid, sig):
            kill_calls.append((pid, sig))
            real_killpg(pid, sig)

        monkeypatch.setattr("awb.adapters.codex_cli.os.killpg", record_killpg)

        async def cancel_run():
            task = asyncio.create_task(adapter.execute("wait", tmp_path, timeout_seconds=30))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(cancel_run())

        assert kill_calls


def test_on_event_signature_is_callable_typed():
    """ToolAdapter.execute(on_event=...) must be a Callable, not bare object."""
    import inspect

    from awb.adapters.base import StreamEventCallback, ToolAdapter

    sig = inspect.signature(ToolAdapter.execute)
    on_event_param = sig.parameters["on_event"]
    annotation_str = str(on_event_param.annotation)
    assert "Callable" in annotation_str or "StreamEventCallback" in annotation_str, (
        f"on_event still typed as {annotation_str!r} — expected Callable or StreamEventCallback"
    )
    # Sanity: the alias itself exists and points at a Callable
    assert "Callable" in str(StreamEventCallback)


class TestConfigDirDefaultSkipsOverride:
    """CLAUDE_CONFIG_DIR pointing at the real default breaks macOS Keychain auth:
    Claude Code switches to file-based credential lookup and reports logged-out.
    Found live: `awb checkup` defaults --config-dir to ~/.claude and could never
    pass the auth preflight on a Keychain-authed machine."""

    def test_default_config_dir_does_not_set_env_override(self):
        import pathlib

        from awb.adapters.claude_code import ClaudeCodeCustomAdapter

        adapter = ClaudeCodeCustomAdapter(config_dir=pathlib.Path.home() / ".claude")
        assert "CLAUDE_CONFIG_DIR" not in adapter._get_env()

    def test_non_default_config_dir_still_sets_env_override(self, tmp_path):
        from awb.adapters.claude_code import ClaudeCodeCustomAdapter

        adapter = ClaudeCodeCustomAdapter(config_dir=tmp_path)
        assert adapter._get_env()["CLAUDE_CONFIG_DIR"] == str(tmp_path)


class TestStreamReaderLongLines:
    """A stream-json line over asyncio's 64KB default readline limit killed the
    reader task with LimitOverrunError mid-run (seen live during MF-001)."""

    def test_execute_survives_a_100kb_stream_line(self, tmp_path):
        import asyncio
        import json as _json
        import sys

        from awb.adapters.claude_code import ClaudeCodeVanillaAdapter

        big = _json.dumps(
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 100_000}]}}
        )
        script = tmp_path / "fake_claude.py"
        script.write_text(
            "import sys\n"
            f"sys.stdout.write({big!r} + chr(10))\n"
            'sys.stdout.write(\'{"type": "result", "result": "done", '
            '"total_cost_usd": 0.01}\' + chr(10))\n'
        )
        adapter = ClaudeCodeVanillaAdapter()
        adapter._get_cmd = lambda prompt, max_turns: [sys.executable, str(script)]
        result = asyncio.run(adapter.execute("do a thing", tmp_path, timeout_seconds=30))
        assert "x" * 1000 in str(result)


class TestCheckAuthDiagnostics:
    """The old message guessed "run claude interactively" for every failure; the
    two live failures were a CLAUDE_CONFIG_DIR override and a sandboxed shell."""

    def test_not_logged_in_message_names_known_causes_and_quotes_output(self, monkeypatch):
        import subprocess as sp

        from awb.adapters.claude_code import ClaudeCodeVanillaAdapter

        def fake_run(*args, **kwargs):
            return sp.CompletedProcess(args=args, returncode=1, stdout="Not logged in", stderr="")

        monkeypatch.setattr("awb.adapters.claude_code.subprocess.run", fake_run)
        ok, msg = ClaudeCodeVanillaAdapter().check_auth()
        assert not ok
        assert "CLAUDE_CONFIG_DIR" in msg
        assert "Keychain" in msg
        assert "Not logged in" in msg
