from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from eda_bridge_runtime.errors import ExecutionError

from ansysem_agent_bridge.runtime_adapter import (
    AnsysBridgeAdapter,
    DurableAnsysService,
    RequestV2,
    V2JobStore,
    _error_object,
)


@pytest.fixture
def live(tmp_path, monkeypatch):
    project = tmp_path / "Demo.aedt"
    project.write_text("original")
    site = tmp_path / "site"
    core = site / "ansys" / "aedt" / "core"
    generic = core / "generic"
    generic.mkdir(parents=True)
    for folder in (site / "ansys", site / "ansys" / "aedt", core, generic):
        (folder / "__init__.py").write_text("")
    (generic / "general_methods.py").write_text(
        "def active_sessions(version=None): return {2222: 50002}"
    )
    source = """
from pathlib import Path
project = Path(PROJECT)
designs = ['D1']
class OD:
    def GetProcessID(self): return 2222
class Desktop:
    def __init__(self, **kw): self.odesktop = OD()
    def project_list(self): return ['Demo']
    def design_list(self, p): return designs
    def release_desktop(self, **kw): pass
class App:
    project_file = str(project)
    def duplicate_design(self, name, **kw):
        designs.append(name)
        project.with_suffix('.branch').write_text(name)
        return True
    def save_project(self):
        project.write_text('saved')
        return True
    def delete_design(self, *a, **kw): raise AssertionError('Unexpected delete')
    def Undo(self): raise AssertionError('Unexpected Undo')
    @property
    def odesign(self): return self

def get_pyaedt_app(p, d): return App()
""".replace("PROJECT", repr(str(project)))
    module = core / "__init__.py"
    module.write_text(source)
    monkeypatch.setenv("PYTHONPATH", str(site) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    adapter = AnsysBridgeAdapter()

    def run(**payload):
        return adapter.op_eda_live_patch(
            RequestV2(
                operation="eda.live_patch",
                target={
                    "workspace_or_project": str(project),
                    "design_or_cellview": "D1",
                    "session": {"pid": 2222, "port": 50002},
                },
                payload={"code": "result = {'ok': True}", **payload},
            )
        )

    try:
        yield run, project, module
    finally:
        adapter.close()


@pytest.mark.parametrize("policy", ["user_approval", "agent_decided", "auto_save"])
def test_save_observations(live, policy):
    run, project, _ = live
    result = run(save_policy=policy)
    assert result["save_policy"] == policy
    assert result["target_dirty"] is None
    assert result["source_disk_state"] == ("changed" if policy == "auto_save" else "unchanged")
    assert result["save_result"] == ("saved" if policy == "auto_save" else "not_saved")
    assert project.read_text() == ("saved" if policy == "auto_save" else "original")


@pytest.mark.parametrize("risk", ["branch", "multiple", "unknown", "created_by_code"])
def test_auto_save_project_scope_guard(live, risk):
    run, project, module = live
    payload = {"save_policy": "auto_save"}
    if risk == "branch":
        payload["branch_name"] = "Branch"
    elif risk == "created_by_code":
        payload["code"] = "api.app.duplicate_design('Other'); result = {}"
    else:
        names = "['D1', 'Other']" if risk == "multiple" else "[]"
        module.write_text(module.read_text().replace("designs = ['D1']", "designs = " + names))
    result = run(**payload)
    assert result["save_result"] == "not_saved"
    assert "entire project" in result["save_warning"]
    assert result["source_disk_state"] == "unchanged"
    assert project.read_text() == "original"


def test_branch_conflict_preserves_existing_design(live):
    run, project, _ = live
    with pytest.raises(ExecutionError) as error:
        run(branch_name="D1")
    assert error.value.to_dict()["code"] == "design_conflict"
    assert _error_object(error.value)["details"]["partial_mutation_possible"] is False
    assert not project.with_suffix(".branch").exists()


@pytest.mark.parametrize("branch", [None, "Branch"])
@pytest.mark.parametrize("validation", ["return False", "raise RuntimeError('bad validation')"])
def test_failed_validation_preserves_scene(live, branch, validation):
    run, project, _ = live
    with pytest.raises(ExecutionError) as error:
        run(branch_name=branch, validate_code="def validate(api, ctx): " + validation)
    details = _error_object(error.value)["details"]
    assert details["partial_mutation_possible"] is True
    assert details["source_disk_state"] == "unchanged"
    assert details["target_dirty"] is None
    assert details["save_result"] == "not_saved"
    assert project.with_suffix(".branch").exists() == bool(branch)


def test_native_disk_change_independent_of_wrapper_save(live):
    run, _, _ = live
    result = run(code="api.app.save_project(); result = {}")
    assert result["save_policy"] == "user_approval"
    assert result["source_disk_state"] == "changed"
    assert result["save_result"] == "not_saved"
    assert result["target_dirty"] is None


def test_missing_disk_and_failed_save(live):
    run, project, _ = live
    project.unlink()
    assert run()["source_disk_state"] == "unknown"
    # Inject failure into the live app: modules now remain imported in the worker.
    result = run(
        save_policy="auto_save",
        code="def fail_save():\n    raise RuntimeError('save failed')\n"
        "api.app.save_project = fail_save\nresult = {}",
    )
    assert result["save_result"] == "failed"
    assert "save failed" in result["save_warning"]


@pytest.mark.parametrize("initial", ["queued", "running", "completed", "failed", "cancelled"])
def test_cancel_two_stages_and_terminal_protection(tmp_path, initial):
    store = V2JobStore(tmp_path / "jobs.db")
    try:
        job = store.submit(
            RequestV2(operation="eda.copy_solve"), patch_id="p", stage_dir=str(tmp_path)
        )
        jid = job["job_id"]
        if initial in {"running", "completed", "failed"}:
            store.transition(jid, "running")
        if initial in {"completed", "failed", "cancelled"}:
            store.transition(jid, initial)
        service = object.__new__(DurableAnsysService)
        service.store = store
        result = service._op_job_cancel(RequestV2(operation="job.cancel", payload={"job_id": jid}))
        expected = (
            "cancelled"
            if initial == "queued"
            else "cancellation_requested"
            if initial == "running"
            else initial
        )
        assert result["status"] == expected
        assert result["cancelled"] == (expected == "cancelled")
        if initial == "running":
            assert result["cancellation_requested"] is True
            assert store.get(jid)["status"] == "running"
            assert store.cancel(jid)["status"] == "cancellation_requested"
            store.transition(jid, "cancelled")
        terminal = store.get(jid)
        with pytest.raises(ValueError):
            store.transition(jid, "completed", result={"late": True})
        assert store.get(jid) == terminal
    finally:
        store.close()
