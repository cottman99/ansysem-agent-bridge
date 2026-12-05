"""Anti-regression tests for standalone 3D HFSS .aedt copy_solve parity."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from eda_bridge_runtime.lease import LeaseStore

from ansysem_agent_bridge import native_program
from ansysem_agent_bridge.native_backends import backend_for
from ansysem_agent_bridge.project_bundle import (
    bundle_content_sha256,
    commit_staged_project_bundle,
    copy_project_bundle,
    inspect_project_bundle,
)
from ansysem_agent_bridge.runtime_adapter import detect_copy_solve_runtime


def _write_hfss_3d_project(path: Path, design_name: str = "HFSSDesign1") -> Path:
    path.write_text(
        "$begin 'AnsoftProject'\n"
        "\t$begin 'HFSSModel'\n"
        f"\t\tName='{design_name}'\n"
        "\t$end 'HFSSModel'\n"
        "$end 'AnsoftProject'\n",
        encoding="utf-8",
    )
    return path


def test_pure_3d_hfss_aedt_stages_and_commits_without_aedb(tmp_path: Path) -> None:
    source = _write_hfss_3d_project(tmp_path / "PatchAnt.aedt")
    assert not source.with_suffix(".aedb").exists()

    inspected = inspect_project_bundle(source)
    assert inspected["bundle_complete"] is True
    assert inspected["project_kind"] == "aedt-standalone"

    staged_dir = tmp_path / "stage"
    staged_dir.mkdir()
    staged_aedt = staged_dir / "PatchAnt_out.aedt"
    copied = copy_project_bundle(source, staged_aedt)
    assert copied["file_count"] == 1
    assert copied["has_aedb"] is False
    assert staged_aedt.is_file()

    staged_results = Path(str(staged_aedt) + "results")
    staged_results.mkdir()
    (staged_results / "profile.txt").write_text("Adaptive Pass 2\n", encoding="utf-8")
    staged_artifacts = staged_dir / "artifacts"
    staged_artifacts.mkdir()
    (staged_artifacts / "summary.json").write_text('{"ok": true}\n', encoding="utf-8")

    output_aedt = tmp_path / "PatchAnt_out.aedt"
    output_results = Path(str(output_aedt) + "results")
    output_artifacts = tmp_path / "PatchAnt_out_artifacts"

    commit_staged_project_bundle(
        staged_aedt,
        output_aedt,
        extra_moves=[(staged_results, output_results), (staged_artifacts, output_artifacts)],
    )
    assert output_aedt.is_file()
    assert not output_aedt.with_suffix(".aedb").exists()
    assert (output_results / "profile.txt").is_file()
    assert (output_artifacts / "summary.json").is_file()


def test_pure_3d_hfss_native_program_executes_and_promotes_cleanly(
    tmp_path: Path, monkeypatch
) -> None:
    source = _write_hfss_3d_project(tmp_path / "Waveguide.aedt", "WG_3D")
    output = tmp_path / "Waveguide_patch1.aedt"
    artifacts_out = tmp_path / "Waveguide_patch1_artifacts"

    store = LeaseStore(tmp_path / "resources.sqlite3")
    lease = store.acquire(f"ansysem:copy_solve:{source}:patch1", "worker")
    admission = {"store": str(tmp_path / "resources.sqlite3"), "leases": [lease.__dict__]}

    opened: list[Path] = []

    class _FakeHfssBackend:
        resource_kind = "aedt-project"

        def open(self, path, selectors, **kwargs):
            del selectors, kwargs
            opened.append(Path(path))
            return SimpleNamespace(project_file=str(path))

        def save(self, app):
            p = Path(app.project_file)
            p.write_text(p.read_text(encoding="utf-8") + "\n# solved\n", encoding="utf-8")
            res_dir = Path(str(p) + "results")
            res_dir.mkdir(exist_ok=True)
            (res_dir / "sol.txt").write_text("s11=-20dB\n", encoding="utf-8")

        def close(self, app, **kwargs):
            del app, kwargs

    monkeypatch.setattr(native_program, "backend_for", lambda *_: _FakeHfssBackend())
    plan = {
        "schema_version": "eda.native-program/v1",
        "runtime": "ansys.pyaedt.hfss",
        "mode": "background",
        "effect": "mutate",
        "program": {
            "language": "python",
            "source": "def run(api, ctx):\n    return {'metrics': {'s11_db': -20.0}}\n",
        },
        "scope": {
            "resource_kind": "aedt-project",
            "selectors": {"version": "2026.1", "design": "WG_3D"},
            "read_paths": [str(source)],
            "write_paths": [str(output), str(artifacts_out)],
            "artifacts": ["summary.json"],
        },
        "transaction": {
            "strategy": "adapter_staging",
            "source_fingerprints": {str(source): bundle_content_sha256(source)},
            "fresh_reopen": True,
            "promotion": "on_validation",
        },
        "validation": {
            "program": {
                "language": "python",
                "source": "def validate(api, ctx):\n    return {'status': 'passed'}\n",
            },
            "required_artifacts": ["summary.json"],
        },
        "limits": {"timeout_seconds": 60, "max_output_bytes": 65536},
    }

    res = native_program.execute_bound_program(
        plan, redact_paths=False, binding=None, admission=admission
    )
    assert res["status"] == "passed"
    assert res["runtime"] == "ansys.pyaedt.hfss"
    assert output.is_file()
    assert not output.with_suffix(".aedb").exists()
    assert (Path(str(output) + "results") / "sol.txt").is_file()
    assert (artifacts_out / "summary.json").is_file()
    summary = json.loads((artifacts_out / "summary.json").read_text(encoding="utf-8"))
    assert summary["runtime"] == "ansys.pyaedt.hfss"
    assert len(opened) == 2
    assert "# solved" not in source.read_text(encoding="utf-8")


def test_native_backends_dispatch_hfss_and_generic_desktop(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    class _FakeHfss:
        def __init__(self, **kw):
            calls.append(("Hfss", kw))
            self.project_path = str(tmp_path)
            self.project_name = "Ant"
            self.design_name = kw["design"]
            self.odesktop = SimpleNamespace(GetProcessID=lambda: 777)

        def save_project(self):
            return True

        def release_desktop(self, **kw):
            calls.append(("release", kw))

    class _FakeDesktop:
        def __init__(self, **kw):
            calls.append(("Desktop", kw))
            self.odesktop = SimpleNamespace(GetProcessID=lambda: 777)

        def load_project(self, path):
            calls.append(("load_project", {"path": path}))

        def design_list(self, proj):
            del proj
            return ["Maxwell3DDesign1"]

        def release_desktop(self, **kw):
            calls.append(("desktop_release", kw))

    def _get_pyaedt_app(proj, design=None):
        calls.append(("get_pyaedt_app", {"proj": proj, "design": design}))
        return SimpleNamespace(
            project_path=str(tmp_path),
            project_name=proj,
            design_name=design,
            odesktop=SimpleNamespace(GetProcessID=lambda: 777),
            save_project=lambda: True,
            release_desktop=lambda **kw: calls.append(("app_release", kw)),
        )

    fake_core = types.ModuleType("ansys.aedt.core")
    fake_core.Hfss = _FakeHfss  # type: ignore[attr-defined]
    fake_core.Desktop = _FakeDesktop  # type: ignore[attr-defined]
    fake_core.get_pyaedt_app = _get_pyaedt_app  # type: ignore[attr-defined]
    fake_aedt = types.ModuleType("ansys.aedt")
    fake_aedt.core = fake_core  # type: ignore[attr-defined]
    fake_ansys = types.ModuleType("ansys")
    fake_ansys.aedt = fake_aedt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ansys", fake_ansys)
    monkeypatch.setitem(sys.modules, "ansys.aedt", fake_aedt)
    monkeypatch.setitem(sys.modules, "ansys.aedt.core", fake_core)

    hfss_backend = backend_for("ansys.pyaedt.hfss", "background")
    app = hfss_backend.open(
        tmp_path / "Ant.aedt", {"design": "HFSSDesign1", "version": "2026.1"}, mode="background"
    )
    hfss_backend.save(app)
    hfss_backend.close(app, mode="background")
    assert calls[0][0] == "Hfss"
    assert calls[0][1]["non_graphical"] is True

    calls.clear()
    desktop_backend = backend_for("ansys.pyaedt.desktop", "background")
    dapp = desktop_backend.open(tmp_path / "Coil.aedt", {"version": "2026.1"}, mode="background")
    desktop_backend.close(dapp, mode="background")
    assert [c[0] for c in calls] == ["Desktop", "load_project", "get_pyaedt_app", "app_release"]
    assert calls[2][1] == {"proj": "Coil", "design": "Maxwell3DDesign1"}


def test_detect_copy_solve_runtime_auto_selects_3d_hfss_vs_layout_vs_desktop_vs_edb(
    tmp_path: Path,
) -> None:
    hfss = _write_hfss_3d_project(tmp_path / "Antenna.aedt", "Patch1")
    assert detect_copy_solve_runtime(hfss) == (
        "ansys.pyaedt.hfss",
        "background",
        "aedt-project",
        "Patch1",
    )

    mixed = tmp_path / "Mixed.aedt"
    mixed.write_text(
        "$begin 'AnsoftProject'\n"
        "$begin 'HFSSModel'\nName='Ant3D'\n$end 'HFSSModel'\n"
        "$begin 'PlanarEMCircuit'\nName='Board3DL'\n$end 'PlanarEMCircuit'\n"
        "$begin 'Maxwell3DModel'\nName='Inductor3D'\n$end 'Maxwell3DModel'\n"
        "$end 'AnsoftProject'\n",
        encoding="utf-8",
    )
    assert detect_copy_solve_runtime(mixed, requested_design="Ant3D")[0] == "ansys.pyaedt.hfss"
    assert (
        detect_copy_solve_runtime(mixed, requested_design="Board3DL")[0]
        == "ansys.pyaedt.hfss3dlayout"
    )
    assert (
        detect_copy_solve_runtime(mixed, requested_design="Inductor3D")[0] == "ansys.pyaedt.desktop"
    )

    edb = tmp_path / "Pkg.aedb"
    edb.mkdir()
    assert detect_copy_solve_runtime(edb) == ("ansys.pyedb", "offline", "edb-database", None)
