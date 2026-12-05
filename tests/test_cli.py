import json
from pathlib import Path

import pytest

import ansysem_agent_bridge.cli as cli_module
from ansysem_agent_bridge.cli import _exit_code, build_parser, main


def test_pruned_cli_exposes_only_kept_subcommands() -> None:
    parser = build_parser()
    subparsers_action = next(
        action
        for action in parser._actions
        if isinstance(action, cli_module.argparse._SubParsersAction)
    )
    assert set(subparsers_action.choices) == {
        "doctor",
        "setup",
        "instances",
        "profiles",
        "docs",
        "skill",
        "runtime",
        "context-addin",
    }
    for removed in ("project", "capabilities", "runtime-snapshot", "layout", "model"):
        with pytest.raises(SystemExit):
            parser.parse_args([removed])


def test_non_success_json_status_never_has_zero_exit_code() -> None:
    for status in ("attention_required", "blocked", "failed", "partial", "error"):
        assert _exit_code({"status": status}) == 1
    for status in ("ready", "passed", "completed", "accepted", "preserved", "removed"):
        assert _exit_code({"status": status}) == 0


def test_vendor_stdout_is_routed_away_from_json_contract(monkeypatch, capsys) -> None:
    def noisy_dispatch(args):
        del args
        print("vendor progress")
        return {"status": "ready", "result": {"ok": True}}

    monkeypatch.setattr(cli_module, "dispatch", noisy_dispatch)
    code = main(["instances", "list"])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out) == {"status": "ready", "result": {"ok": True}}
    assert "vendor progress" in captured.err


def test_setup_installs_context_addin_by_default_and_can_skip(tmp_path: Path, monkeypatch) -> None:
    from ansysem_agent_bridge import context_addin

    calls = []
    monkeypatch.setattr(
        context_addin,
        "install",
        lambda *args, **kwargs: calls.append(kwargs) or {"status": "ready"},
    )
    parser = build_parser()
    args = parser.parse_args(
        ["setup", "--aedt-root", str(tmp_path), "--version", "2026.1", "--skip-skill"]
    )
    result = cli_module._setup(args)
    assert result["context_addin"]["status"] == "ready"
    assert len(calls) == 1
    args.skip_context_addin = True
    assert cli_module._setup(args)["context_addin"]["status"] == "skipped"
    assert len(calls) == 1


def test_cli_runtime_execute_runs_protocol_v2_request(tmp_path: Path, capsys) -> None:
    req_file = tmp_path / "req.json"
    req_file.write_text(
        json.dumps(
            {
                "protocol": "eda-runtime.request/v2",
                "request_id": "req_cli_1",
                "operation": "context.list",
                "target": {},
                "payload": {"limit": 5},
                "timeout_seconds": 15,
                "idempotency_key": None,
                "created_at": "2026-12-05T08:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    code = main(["runtime", "execute", "--request", str(req_file)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["protocol"] == "eda-runtime.response/v2"
    assert payload["ok"] is True
    assert payload["status"] == "completed"
    assert payload["data"] == {"contexts": [], "latest_id": None}
