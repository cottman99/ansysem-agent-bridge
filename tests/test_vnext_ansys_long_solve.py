from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from eda_bridge_runtime import RequestEnvelope

from ansysem_agent_bridge.native_program import _parse_ansys_progress
from ansysem_agent_bridge.runtime_adapter import DurableAnsysService, _AnsysAdapterBase


def test_ansys_copy_solve_resource_keys_do_not_lock_original_project(tmp_path: Path) -> None:
    aedt = tmp_path / "SampleProject.aedt"
    aedt.write_text("", encoding="utf-8")

    req_solve = RequestEnvelope(
        purpose="Long EM copy_solve",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "patch_id": "patch_abc123",
            "max_runtime_seconds": 3600,
        },
        idempotency_key="ans-cs-1",
    )
    keys = _AnsysAdapterBase.resource_keys(req_solve)
    assert len(keys) == 1
    assert ":copy_solve:" in keys[0]
    assert keys[0].endswith(":patch_abc123")
    canonical_orig = f"ansys-electronics-desktop:path:{os.path.normcase(str(aedt.resolve()))}"
    assert canonical_orig not in keys

    # Meanwhile, a normal live_patch still targets the canonical project path
    req_live = RequestEnvelope(
        purpose="Live edit",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "live_patch", "workspace": str(aedt), "patch_id": "patch_live"},
        idempotency_key="ans-lp-1",
    )
    assert canonical_orig in _AnsysAdapterBase.resource_keys(req_live)


def test_ansys_copy_solve_uses_max_runtime_not_wait_seconds(tmp_path: Path, monkeypatch) -> None:
    aedt = tmp_path / "SampleProject.aedt"
    aedt.write_text("project", encoding="utf-8")
    captured_plans: list[dict] = []

    monkeypatch.setenv("EDA_RUNTIME_HOME", str(tmp_path / "rt_home"))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026 R1"),
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.project_bundle.bundle_content_sha256",
        lambda _p: "a" * 64,
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.execute_native_program",
        lambda plan, **_kw: (
            captured_plans.append(plan)
            or {"program_result": {"ok": True}, "validation_result": {"status": "passed"}}
        ),
    )

    from ansysem_agent_bridge.runtime_adapter import build_runtime

    rt = build_runtime(tmp_path / "ledger.sqlite3")
    req = RequestEnvelope(
        purpose="Isolated sweep",
        target={"eda": "ansys-electronics-desktop", "version": "2026 R1"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "cellview": "SampleProject:Design1",
            "patch_id": "patch_budget",
            "code": "def run(api, context):\n    return {'ok': True}\n",
            "summary": "Budget test",
            "wait_seconds": 15,
            "max_runtime_seconds": 7200,
            "stall_timeout_seconds": 1200,
        },
        idempotency_key="ans-budget-1",
    )
    res = rt.execute(req)
    assert res.status == "passed"
    assert len(captured_plans) == 1
    assert captured_plans[0]["limits"]["timeout_seconds"] == 7200
    assert captured_plans[0]["limits"]["stall_timeout_seconds"] == 1200


def test_parse_ansys_progress_extracts_adaptive_pass_and_deltas() -> None:
    p1 = _parse_ansys_progress(
        "PyAEDT INFO: Solving design setup HFSS Setup 1\nAdaptive Pass 4, DeltaS = 0.0241\n",
        "",
    )
    assert p1["phase"] == "solving"
    assert "Adaptive Pass 4" in p1["detail"]
    assert "0.0241" in p1["detail"]

    p2 = _parse_ansys_progress(
        "PyAEDT INFO: Design setup HFSS Setup 1 solved correctly in 42s\n", ""
    )
    assert p2["phase"] == "postprocess"


def test_durable_ansys_service_exposes_default_budgets_and_detach(tmp_path: Path) -> None:
    svc = DurableAnsysService(tmp_path / "jobs.sqlite3", tmp_path / "ledger.sqlite3")
    req_cs = RequestEnvelope(
        purpose="check copy_solve detach",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "copy_solve"},
        idempotency_key="d-1",
    )
    req_lp = RequestEnvelope(
        purpose="check live_patch sync",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.run",
        payload={"mode": "live_patch"},
        idempotency_key="d-2",
    )
    assert svc.should_detach(req_cs) is True
    assert svc.should_detach(req_lp) is False


def test_infer_aedt_design_name_used_when_cellview_omitted(tmp_path: Path, monkeypatch) -> None:
    from ansysem_agent_bridge.runtime_adapter import _infer_aedt_design_name, build_runtime

    aedt = tmp_path / "SampleBoard.aedt"
    aedt.write_text(
        "$begin 'AnsoftProject'\n"
        "\t$begin 'PlanarEMCircuit'\n"
        "\t\tRepRewriteV2=true\n"
        "\t\tName='CustomViaDesign'\n"
        "\t\tDesignID=0\n"
        "\t$end 'PlanarEMCircuit'\n"
        "$end 'AnsoftProject'\n",
        encoding="utf-8",
    )
    assert _infer_aedt_design_name(aedt) == "CustomViaDesign"

    captured_plans: list[dict] = []
    monkeypatch.setenv("EDA_RUNTIME_HOME", str(tmp_path / "rt_home"))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026 R1"),
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.project_bundle.bundle_content_sha256",
        lambda _p: "a" * 64,
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.execute_native_program",
        lambda plan, **_kw: (
            captured_plans.append(plan)
            or {"program_result": {"ok": True}, "validation_result": {"status": "passed"}}
        ),
    )

    rt = build_runtime(tmp_path / "ledger.sqlite3")
    req = RequestEnvelope(
        purpose="Infer design when cellview omitted",
        target={"eda": "ansys-electronics-desktop", "version": "2026 R1"},
        operation="vnext.run",
        payload={
            "mode": "copy_solve",
            "workspace": str(aedt),
            "patch_id": "patch_infer",
            "code": "def run(api, context):\n    return {'ok': True}\n",
            "summary": "Infer design name",
        },
        idempotency_key="ans-infer-1",
    )
    res = rt.execute(req)
    assert res.status == "passed"
    assert captured_plans[0]["scope"]["selectors"]["design"] == "CustomViaDesign"
    assert captured_plans[0]["scope"]["artifacts"] == ["summary.json"]
    assert len(captured_plans[0]["scope"]["write_paths"]) == 2
    assert captured_plans[0]["scope"]["write_paths"][1].endswith("_patch_infer_artifacts")


def test_ansys_helpers_sweep_sparams_preflight_and_prof_progress(tmp_path: Path) -> None:
    import json

    from ansysem_agent_bridge.helpers import AnsysCopySolveHelpers
    from ansysem_agent_bridge.native_program import _rewrite_stage_paths, _tail_aedt_solver_progress

    class _FakeSweep:
        def __init__(self, name: str, props: dict) -> None:
            self.name = name
            self.props = props
            self.updated = 0

        def update(self) -> None:
            self.updated += 1

    class _FakeSetup:
        def __init__(self) -> None:
            self.name = "HFSS Setup 1"
            self.sweeps = [
                _FakeSweep(
                    "OldWideSweep", {"Enabled": True, "Frequencies": ["1GHz", "2GHz", "3GHz"]}
                ),
            ]
            self.props = {
                "Data": {
                    "OldWideSweep": {"Enabled": True, "Frequencies": ["1GHz", "2GHz", "3GHz"]},
                }
            }
            self.updated = 0

        def add_sweep(self, name: str, sweep_type: str = "Discrete"):
            sw = _FakeSweep(name, {"Type": sweep_type, "Frequencies": ["1GHz"] * 501})
            self.sweeps.append(sw)
            self.props["Data"][name] = {"Type": sweep_type, "Frequencies": ["1GHz"] * 501}
            return sw

        def update(self) -> None:
            self.updated += 1

    fake_setup = _FakeSetup()

    class _FakeMatrix:
        def __init__(self, rows: list[list[float]]) -> None:
            self._rows = rows

        def tolist(self):
            return self._rows

    # Trailing column is the value; column 0 is bogus variation index (must NOT be picked!)
    fake_sd = SimpleNamespace(
        primary_sweep_values=[5.0],
        full_matrix_real_imag=(
            {
                "S(p1,p1)": _FakeMatrix([[284.0, 5.0, 0.25]]),
                "S(p2,p1)": _FakeMatrix([[284.0, 5.0, 0.89]]),
            },
            {
                "S(p1,p1)": _FakeMatrix([[284.0, 5.0, -0.15]]),
                "S(p2,p1)": _FakeMatrix([[284.0, 5.0, 0.05]]),
            },
        ),
    )

    analyzed_calls: list[tuple[str, int]] = []
    art_root = tmp_path / "stage_artifacts"
    prog_file = tmp_path / "progress.json"
    fake_api = SimpleNamespace(
        setups=[fake_setup],
        excitation_names=["p1", "p2"],
        get_setup=lambda n: fake_setup if n == "HFSS Setup 1" else None,
        analyze_setup=lambda name, cores=1: analyzed_calls.append((name, cores)) or True,
        post=SimpleNamespace(get_solution_data=lambda **kw: fake_sd),
        export_touchstone=lambda setup, sweep, output_file: (
            Path(output_file).write_text("! ts\n", encoding="utf-8") and output_file
        ),
    )
    helpers = AnsysCopySolveHelpers(
        fake_api,
        {"artifact_root": str(art_root)},
        progress_file=prog_file,
    )
    cfg = helpers.configure_discrete_sweep(
        freqs_ghz=[5.0], sweep_name="OnePt5G", disable_others=True
    )
    assert cfg["point_count"] == 1
    assert cfg["frequencies"] == ["5GHz"]
    assert cfg["disabled_sweeps"] == ["OldWideSweep"]
    assert fake_setup.sweeps[0].props["Enabled"] is False
    assert fake_setup.props["Data"]["OnePt5G"]["Frequencies"] == ["5GHz"]

    sol = helpers.solve_and_extract_sparams(
        expressions=["S(p1,p1)", "S(p2,p1)"], cores=8, export_touchstone=True
    )
    assert analyzed_calls == [("HFSS Setup 1", 8)]
    assert sol["passive_ok"] is True
    assert abs(sol["sparams"]["S(p1,p1)"][0]["real"] - 0.25) < 1e-6
    assert abs(sol["sparams"]["S(p2,p1)"][0]["real"] - 0.89) < 1e-6
    assert (art_root / "sparams.json").is_file()
    assert Path(sol["touchstone_path"]).is_file()

    # Check progress.json + .prof + AEDT profile.txt solver tail
    prof_dir = tmp_path / "stage" / "Proj.aedtresults" / "Design.results" / "DV1"
    prof_dir.mkdir(parents=True)
    (prof_dir / "hfss.prof").write_text(
        "Mesh Generation complete\nAdaptive Pass 5, DeltaS = 0.014\n", encoding="utf-8"
    )
    merged_prog = _tail_aedt_solver_progress(tmp_path / "stage", prog_file)
    assert merged_prog is not None
    assert "Adaptive Pass 5" in merged_prog["detail"]

    prof_txt = tmp_path / "stage" / "Proj.aedtresults" / "Design" / "temp" / "DV1" / "profile.txt"
    prof_txt.parent.mkdir(parents=True)
    prof_txt.write_text("Name='Adaptive Pass 3'\nName='Frequency - 5GHz'\n", encoding="utf-8")
    merged_prof_txt = _tail_aedt_solver_progress(tmp_path / "stage", prog_file)
    assert merged_prof_txt is not None
    assert "5GHz" in merged_prof_txt["detail"]
    assert merged_prof_txt["phase"] == "sweep"

    # Check Sweep3DLayout schema (Properties.Enable + Sweeps.Data + FreqSweepType)
    class _Fake3DLayoutSetup:
        def __init__(self) -> None:
            self.name = "HFSS Setup 1"
            self.props = {"Properties": {"Enable": "true"}}
            self.sweeps = [
                _FakeSweep(
                    "Sweep 1",
                    {
                        "Properties": {"Enable": "true"},
                        "Sweeps": {"Variable": "Sweep 1", "Data": "LIN 0GHz 10GHz 0.05GHz"},
                        "FreqSweepType": "kInterpolating",
                    },
                )
            ]

        def add_sweep(self, name: str, sweep_type: str = "Discrete"):
            sw = _FakeSweep(
                name,
                {
                    "Properties": {"Enable": "true"},
                    "Sweeps": {"Variable": "Freq", "Data": "LINC 1GHz 5GHz 501"},
                    "FreqSweepType": "kDiscrete" if sweep_type == "Discrete" else "kInterpolating",
                },
            )
            self.sweeps.append(sw)
            return sw

        def update(self) -> None:
            pass

    s3d = _Fake3DLayoutSetup()
    h3d = AnsysCopySolveHelpers(
        SimpleNamespace(setups=[s3d], get_setup=lambda _n: s3d),
        {"artifact_root": str(art_root)},
        progress_file=prog_file,
    )
    cfg3d = h3d.configure_discrete_sweep(freqs_ghz=[5.0], sweep_name="Vnext3D", disable_others=True)
    assert cfg3d["point_count"] == 1
    assert s3d.sweeps[0].props["Properties"]["Enable"] == "false"
    assert s3d.sweeps[1].props["Properties"]["Enable"] == "true"
    assert s3d.sweeps[1].props["FreqSweepType"] == "kDiscrete"
    assert s3d.sweeps[1].props["Sweeps"]["Data"] == "5GHz"
    pre3d = h3d.preflight_summary(cores=4)
    assert pre3d["total_points"] == 1
    assert pre3d["enabled_sweeps"] == [{"name": "Vnext3D", "points": 1}]

    # Check path rewrite replaces stage paths with promoted paths
    promoted_dir = tmp_path / "Proj_patch_1_artifacts"
    rewritten = _rewrite_stage_paths(
        {"p": str(art_root / "sparams.json"), "nested": [str(art_root)]},
        [(str(art_root), str(promoted_dir))],
    )
    assert rewritten["p"] == str(promoted_dir / "sparams.json")
    assert rewritten["nested"] == [str(promoted_dir)]
    assert json.loads(prog_file.read_text(encoding="utf-8"))["phase"] == "solving"


def test_background_backend_uses_non_graphical_and_live_inspect_rejects_unopened(
    tmp_path: Path, monkeypatch
) -> None:
    import sys
    import types

    from ansysem_agent_bridge.native_backends import backend_for
    from ansysem_agent_bridge.runtime_adapter import _AnsysAdapterBase

    captured_kwargs: list[dict] = []

    class _FakeHfss3dLayout:
        def __init__(self, **kw) -> None:
            captured_kwargs.append(kw)
            self.project_path = str(tmp_path)
            self.project_name = "Sample"
            self.design_name = "D1"
            self.odesktop = SimpleNamespace(GetProcessID=lambda: 9999)

    fake_core = types.ModuleType("ansys.aedt.core")
    fake_core.Hfss3dLayout = _FakeHfss3dLayout  # type: ignore[attr-defined]
    fake_aedt = types.ModuleType("ansys.aedt")
    fake_aedt.core = fake_core  # type: ignore[attr-defined]
    fake_ansys = types.ModuleType("ansys")
    fake_ansys.aedt = fake_aedt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ansys", fake_ansys)
    monkeypatch.setitem(sys.modules, "ansys.aedt", fake_aedt)
    monkeypatch.setitem(sys.modules, "ansys.aedt.core", fake_core)

    b = backend_for("ansys.pyaedt.hfss3dlayout", "background")
    b.open(tmp_path / "Sample.aedt", {"design": "D1", "version": "2026.1"}, mode="background")
    assert captured_kwargs[-1]["non_graphical"] is True

    # Honest error check for unopened project in _aedt_live_subprocess runner script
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
        "class Desktop:\n"
        "    def __init__(self, **kw):\n"
        "        self.odesktop = object()\n"
        "    def project_list(self):\n"
        "        return ['LiveOpenProject']\n"
        "    def design_list(self, p):\n"
        "        return ['DesignA']\n"
        "    def release_desktop(self, **kw):\n"
        "        pass\n",
        encoding="utf-8",
    )
    (pkg_dir / "general_methods.py").write_text(
        "def active_sessions(version=None):\n    return {9999: 50055}\n",
        encoding="utf-8",
    )
    prev_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(fake_site) + (os.pathsep + prev_pp if prev_pp else ""))
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    adapter = _AnsysAdapterBase()
    req = RequestEnvelope(
        purpose="Inspect unopened promoted output",
        target={"eda": "ansys-electronics-desktop"},
        operation="vnext.inspect",
        payload={"mode": "inspect"},
    )
    try:
        adapter._aedt_live_subprocess(
            request=req,
            req_payload={
                "action": "inspect",
                "workspace": str(tmp_path / "Sample_patch_123.aedt"),
                "cellview": "",
                "code": "def run(api, context):\n    return {}\n",
            },
        )
    except RuntimeError as exc:
        assert "is not open in live AEDT" in str(exc)
        assert "artifact_root" in str(exc)
    else:
        raise AssertionError("Expected RuntimeError when inspecting unopened project")


def test_sdk_docs_indexes_helpers_and_context_gates_manifest(tmp_path: Path, monkeypatch) -> None:
    from eda_bridge_runtime.protocol import RequestEnvelope

    from ansysem_agent_bridge import sdk_docs
    from ansysem_agent_bridge.runtime_adapter import _AnsysAdapterBase

    # 1. sdk_docs finds AnsysCopySolveHelpers methods directly from helpers.py
    docs = sdk_docs.describe("solve_and_extract_sparams", sdk="pyaedt", limit=5)
    assert docs["status"] in {"ready", "partial"}
    names = [r["name"] for r in docs["results"]]
    assert "solve_and_extract_sparams" in names

    # 2. _execute_vnext_context only invokes live manifest probe when include_manifest=True
    monkeypatch.setattr(
        _AnsysAdapterBase,
        "_vnext_manifest_cache_path",
        staticmethod(lambda: tmp_path / "vnext-manifest-cache.json"),
    )
    monkeypatch.setattr(
        "ansysem_agent_bridge.runtime_adapter.select_installation",
        lambda _v=None: SimpleNamespace(version="2026.1", root=str(tmp_path)),
    )
    calls: list[dict] = []

    def _fake_subprocess(self, *, request, req_payload, wait_sec=60):
        calls.append(dict(req_payload))
        return {
            "ok": True,
            "design_manifest": {
                "open_projects": ["Sample"],
                "project": "Sample",
                "project_path": str(tmp_path / "Sample.aedt"),
                "design": "D1",
                "cellview": "Sample:D1",
                "setups": [
                    {
                        "name": "HFSS Setup 1",
                        "sweeps": [{"name": "Sweep 1", "enabled": True, "points": 21}],
                    }
                ],
                "excitation_names": ["p1", "p2"],
                "variables": {"len": "1.2mm"},
            },
        }

    adapter = _AnsysAdapterBase()
    monkeypatch.setattr(
        adapter, "_aedt_live_subprocess", _fake_subprocess.__get__(adapter, _AnsysAdapterBase)
    )

    req_fast = RequestEnvelope(
        purpose="Fast sync tick",
        target={"eda": "ansys-electronics-desktop", "display": ":4"},
        operation="vnext.context",
        payload={"mutating": False},
    )
    res_fast = adapter._execute_vnext_context(req_fast)
    assert calls == []
    assert "design_manifest" not in res_fast["active_session"]

    req_manifest = RequestEnvelope(
        purpose="Explicit eda.context",
        target={"eda": "ansys-electronics-desktop", "display": ":4"},
        operation="vnext.context",
        payload={"mutating": False, "include_manifest": True},
    )
    res1 = adapter._execute_vnext_context(req_manifest)
    assert len(calls) == 1
    assert res1["active_session"]["project"] == "Sample"
    assert res1["active_session"]["design_manifest"]["excitation_names"] == ["p1", "p2"]

    # Cached within TTL -> second call does not spawn subprocess again
    res2 = adapter._execute_vnext_context(req_manifest)
    assert len(calls) == 1
    assert res2["active_session"]["design_manifest"]["variables"] == {"len": "1.2mm"}

    # Cache invalidation forces fresh probe
    adapter._invalidate_vnext_manifest_cache()
    adapter._execute_vnext_context(req_manifest)
    assert len(calls) == 2
