"""Unit tests for Protocol v2 AnsysEM adapter operations, rollback, and session targeting."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from ansysem_agent_bridge.runtime_adapter import (
    CANONICAL_OPS,
    AnsysBridgeAdapter,
    DurableAnsysService,
    RequestV2,
)


def test_canonical_ops_and_detach_policy() -> None:
    assert len(CANONICAL_OPS) == 13
    for op in (
        "bridge.info",
        "context.list",
        "context.get",
        "docs.status",
        "docs.query",
        "docs.get",
        "docs.symbol",
        "eda.inspect",
        "eda.live_patch",
        "eda.copy_solve",
        "eda.rollback",
        "job.status",
        "job.cancel",
    ):
        assert op in CANONICAL_OPS

    assert DurableAnsysService.should_detach(RequestV2(operation="eda.copy_solve")) is True
    assert DurableAnsysService.should_detach(RequestV2(operation="eda.live_patch")) is False
    assert DurableAnsysService.should_detach(RequestV2(operation="eda.inspect")) is False
    assert DurableAnsysService.should_detach(RequestV2(operation="bridge.info")) is False


def test_rollback_is_retired() -> None:
    import pytest
    from eda_bridge_runtime.errors import ExecutionError

    with pytest.raises(
        ExecutionError, match="In-place programmatic rollback has been retired"
    ) as err:
        AnsysBridgeAdapter().op_eda_rollback(RequestV2(operation="eda.rollback"))
    assert err.value.to_dict()["code"] == "unsupported_operation"


def test_live_subprocess_honors_captured_pid_and_port_instead_of_first_active(
    tmp_path: Path, monkeypatch
) -> None:
    fake_site = tmp_path / "fake_site"
    pkg_dir = fake_site / "ansys" / "aedt" / "core" / "generic"
    pkg_dir.mkdir(parents=True)
    for d in (
        fake_site / "ansys",
        fake_site / "ansys" / "aedt",
        fake_site / "ansys" / "aedt" / "core",
        pkg_dir,
    ):
        (d / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "ansys" / "aedt" / "core" / "__init__.py").write_text(
        "class _OD:\n"
        "    def __init__(self, pid):\n"
        "        self._pid = pid\n"
        "    def GetProcessID(self):\n"
        "        return self._pid\n"
        "class Desktop:\n"
        "    def __init__(self, **kw):\n"
        "        self.kw = kw\n"
        "        self.odesktop = _OD(kw.get('aedt_process_id') or 1111)\n"
        "    def project_list(self):\n"
        "        return ['TargetProj']\n"
        "    def design_list(self, p):\n"
        "        return ['HFSSDesign1']\n"
        "    def release_desktop(self, **kw):\n"
        "        pass\n"
        "def get_pyaedt_app(p, d):\n"
        "    return type('App', (), {'project_name': p, 'design_name': d})()\n",
        encoding="utf-8",
    )
    (pkg_dir / "general_methods.py").write_text(
        "def active_sessions(version=None):\n    return {1111: 50001, 2222: 50002}\n",
        encoding="utf-8",
    )
    prev_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(fake_site) + (os.pathsep + prev_pp if prev_pp else ""))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    adapter = AnsysBridgeAdapter()
    res = adapter.op_eda_inspect(
        RequestV2(
            operation="eda.inspect",
            target={
                "workspace_or_project": str(tmp_path / "TargetProj.aedt"),
                "design_or_cellview": "HFSSDesign1",
                "session": {"pid": 2222, "port": 50002},
            },
            payload={
                "code": (
                    "print('hello')\n"
                    "result = {'pid': api.odesktop.GetProcessID(), 'port': api.desktop.kw['port']}"
                ),
            },
        )
    )
    assert res["stdout"] == "hello\n"
    assert res["result"] == {"pid": 2222, "port": 50002}


def test_ansysem_discovery_filters_bare_awp_root_and_honors_agent_root(
    tmp_path: Path, monkeypatch
) -> None:
    from ansysem_agent_bridge.discovery import discover_installations, select_installation

    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "fresh_ansys_home"))
    v261 = tmp_path / "v261"
    aedt261 = v261 / "AnsysEM"
    aedt261.mkdir(parents=True)
    (aedt261 / "ansysedt.exe").write_text("", encoding="utf-8")

    v252 = tmp_path / "v252" / "AnsysEM"
    v252.mkdir(parents=True)
    (v252 / "ansysedt.exe").write_text("", encoding="utf-8")

    found = discover_installations({"AWP_ROOT261": str(v261), "ANSYSEM_ROOT261": str(aedt261)})
    assert len(found) == 1
    assert found[0].version == "2026.1"

    monkeypatch.setenv("ANSYSEM_ROOT261", str(aedt261))
    monkeypatch.setenv("ANSYSEM_ROOT252", str(v252))
    monkeypatch.setenv("ANSYSEM_AGENT_ROOT", str(v252))
    selected = select_installation()
    assert selected.version == "2025.2"
    assert selected.root == str(v252.resolve())
