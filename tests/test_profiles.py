from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ansysem_agent_bridge.config import remove_profile, upsert_profile
from ansysem_agent_bridge.profiles import (
    apply_profile,
    ensure_profile_process,
    get_profile,
    parse_assignment,
)


def test_profile_applies_environment_and_python_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent-home"))
    module_path = tmp_path / "modules"
    module_path.mkdir()
    upsert_profile(
        {
            "profile_id": "test",
            "python_executable": sys.executable,
            "display": ":4.0",
            "environment": {"ANSYSEM_TEST_EXACT": "exact"},
            "prepend_environment": {"ANSYSEM_TEST_PATH": "first"},
            "python_paths": [str(module_path)],
        }
    )
    monkeypatch.setenv("ANSYSEM_TEST_PATH", "second")
    result = apply_profile("test")
    assert result["status"] == "ready"
    assert os.environ["DISPLAY"] == ":4.0"
    assert os.environ["ANSYSEM_TEST_EXACT"] == "exact"
    assert os.environ["ANSYSEM_TEST_PATH"] == os.pathsep.join(("first", "second"))
    assert sys.path[0] == str(module_path.resolve())


def test_profile_rejects_wrong_python(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent-home"))
    wrong_python = tmp_path / "python"
    wrong_python.write_text("not an interpreter", encoding="utf-8")
    wrong_python.chmod(0o755)
    upsert_profile(
        {
            "profile_id": "wrong",
            "python_executable": str(wrong_python),
            "display": ":4.0",
            "environment": {},
            "prepend_environment": {},
            "python_paths": [],
        }
    )
    with pytest.raises(RuntimeError, match="controlled profile launcher"):
        apply_profile("wrong")


def test_posix_profile_launcher_reexecs_exact_cli_with_prelaunch_environment(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent-home"))
    monkeypatch.delenv("ANSYSEM_ACTIVE_PROFILE", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    module_path = tmp_path / "modules"
    module_path.mkdir()
    upsert_profile(
        {
            "profile_id": "launch",
            "python_executable": sys.executable,
            "display": ":4.0",
            "environment": {"ANSYSEM_ROOT_TEST": "/aedt"},
            "prepend_environment": {"LD_LIBRARY_PATH": "/compat"},
            "python_paths": [str(module_path)],
        }
    )
    captured = {}

    def fake_execve(executable, arguments, environment):
        captured.update(executable=executable, arguments=arguments, environment=environment)
        raise RuntimeError("exec captured")

    monkeypatch.setattr(os, "execve", fake_execve)
    with pytest.raises(RuntimeError, match="exec captured"):
        ensure_profile_process("launch", ["--profile", "launch", "doctor"])
    assert captured["executable"] == os.path.abspath(sys.executable)
    assert captured["arguments"][1:3] == ["-m", "ansysem_agent_bridge.cli"]
    assert captured["environment"]["DISPLAY"] == ":4.0"
    assert captured["environment"]["LD_LIBRARY_PATH"].split(os.pathsep)[0] == "/compat"
    assert captured["environment"]["ANSYSEM_ACTIVE_PROFILE"]


def test_profile_config_is_backward_compatible(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "agent-home"
    home.mkdir()
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"schema_version": 1, "instances": [], "default_instance": None}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="No runtime profile"):
        get_profile()


def test_profile_launch_preserves_runtime_stdio_v2(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent-home"))
    monkeypatch.setenv("EDA_RUNTIME_HOME", str(tmp_path / "runtime-home"))
    monkeypatch.delenv("ANSYSEM_ACTIVE_PROFILE", raising=False)
    upsert_profile(
        {
            "profile_id": "stdio-test",
            "python_executable": sys.executable,
            "display": ":99",
            "environment": {},
            "prepend_environment": {},
            "python_paths": [],
        }
    )
    frames = (
        json.dumps({"protocol": "eda-runtime.handshake/v2", "version": 2})
        + "\n"
        + json.dumps(
            {
                "protocol": "eda-runtime.request/v2",
                "request_id": "req_prof_1",
                "operation": "bridge.info",
                "target": {},
                "payload": {},
                "timeout_seconds": 15,
                "idempotency_key": None,
                "created_at": "2026-12-05T08:00:00Z",
            }
        )
        + "\n"
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ansysem_agent_bridge.cli",
            "--profile",
            "stdio-test",
            "runtime",
            "serve",
        ],
        input=frames,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert lines[0]["protocol"] == "eda-runtime.handshake/v2"
    assert lines[0]["bridge"] == "ansysem"
    assert lines[0]["bridge_version"] == "0.6.0a6"
    assert lines[1]["protocol"] == "eda-runtime.response/v2"
    assert lines[1]["ok"] is True
    assert lines[1]["data"]["bridge"] == "ansysem"


def test_remove_profile_and_assignment_validation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "agent-home"))
    upsert_profile(
        {
            "profile_id": "temporary",
            "python_executable": sys.executable,
            "display": ":4.0",
            "environment": {},
            "prepend_environment": {},
            "python_paths": [],
        }
    )
    remove_profile("temporary")
    with pytest.raises(ValueError, match="Unknown runtime profile"):
        get_profile("temporary")
    assert parse_assignment("KEY=value") == ("KEY", "value")
    with pytest.raises(ValueError, match="KEY=VALUE"):
        parse_assignment("KEY")
