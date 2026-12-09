"""Official SDK backends. Session ownership is separate from product methods."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eda_bridge_runtime.errors import ExecutionError

from .config import avoid_home_cwd_for_pyaedt


@dataclass(frozen=True)
class Backend:
    runtime: str
    modes: tuple[str, ...]
    resource_kind: str
    sdk_module: str

    def open(self, path: Path, selectors: dict, *, mode: str, binding: dict | None = None):
        if self.runtime == "ansys.pyedb":
            from pyedb import Edb

            return Edb(str(path), version=str(selectors["version"]), grpc=True)

        path = Path(path).expanduser().resolve()
        avoid_home_cwd_for_pyaedt()
        import ansys.aedt.core

        live = mode == "live"
        if live and not binding:
            raise ExecutionError(
                "session_unavailable", "Live execution requires an exact existing session"
            )
        kwargs: dict[str, Any] = {}
        if live and binding:
            if binding.get("port") is not None and int(binding["port"]) > 0:
                kwargs["port"] = int(binding["port"])
            if binding.get("pid") is not None:
                kwargs["aedt_process_id"] = int(binding["pid"])

        if self.runtime == "ansys.pyaedt.desktop":
            desktop = ansys.aedt.core.Desktop(
                version=str(selectors["version"]),
                non_graphical=(not live),
                new_desktop=not live,
                close_on_exit=not live,
                **kwargs,
            )
            try:
                if not live:
                    desktop.load_project(str(path))
                project_name = path.stem
                design_name = str(selectors.get("design") or "")
                if not design_name:
                    raw_designs = (
                        desktop.design_list(project_name)
                        if callable(getattr(desktop, "design_list", None))
                        else getattr(desktop, "design_list", None)
                    )
                    designs = list(raw_designs or [])
                    design_name = str(designs[0]) if designs else ""
                app = (
                    ansys.aedt.core.get_pyaedt_app(project_name, design_name)
                    if design_name
                    else ansys.aedt.core.get_pyaedt_app(project_name)
                )
            except Exception:
                with suppress(Exception):
                    desktop.release_desktop(close_projects=not live, close_on_exit=not live)
                raise
        elif self.runtime == "ansys.pyaedt.hfss":
            app = ansys.aedt.core.Hfss(
                project=str(path),
                design=str(selectors["design"]),
                version=str(selectors["version"]),
                non_graphical=(not live),
                new_desktop=not live,
                close_on_exit=not live,
                **kwargs,
            )
        else:
            app = ansys.aedt.core.Hfss3dLayout(
                project=str(path),
                design=str(selectors["design"]),
                version=str(selectors["version"]),
                non_graphical=(not live),
                new_desktop=not live,
                close_on_exit=not live,
                **kwargs,
            )

        if live and binding:
            raw_proj_path = str(getattr(app, "project_path", "") or "").strip()
            actual_path = (
                Path(raw_proj_path) / (str(app.project_name) + ".aedt") if raw_proj_path else None
            )
            want_design = selectors.get("design")
            if (
                (
                    binding.get("pid") is not None
                    and int(app.odesktop.GetProcessID()) != int(binding["pid"])
                )
                or (want_design and str(app.design_name) != str(want_design))
                or actual_path is None
                or actual_path.resolve() != path.resolve()
            ):
                self.close(app, mode=mode)
                raise ExecutionError(
                    "target_changed", "Attached AEDT session does not match the requested target"
                )
        return app

    def save(self, app: Any) -> None:
        result = app.save() if self.runtime == "ansys.pyedb" else app.save_project()
        if result is False:
            raise ExecutionError("save_failed", "Official SDK reported a save failure")

    def close(self, app: Any, *, mode: str) -> None:
        if self.runtime == "ansys.pyedb":
            app.close()
        else:
            close_flag = mode != "live"
            try:
                app.release_desktop(close_projects=close_flag, close_desktop=close_flag)
            except TypeError:
                app.release_desktop(close_projects=close_flag, close_on_exit=close_flag)


BACKENDS = {
    item.runtime: item
    for item in (
        Backend("ansys.pyaedt.hfss", ("live", "background"), "aedt-project", "ansys.aedt.core"),
        Backend(
            "ansys.pyaedt.hfss3dlayout", ("live", "background"), "aedt-project", "ansys.aedt.core"
        ),
        Backend("ansys.pyaedt.desktop", ("live", "background"), "aedt-project", "ansys.aedt.core"),
        Backend("ansys.pyedb", ("offline",), "edb-database", "pyedb"),
    )
}


def backend_for(runtime: str, mode: str) -> Backend:
    backend = BACKENDS.get(runtime)
    if backend is None or mode not in backend.modes:
        raise ExecutionError(
            "runtime_unsupported",
            f"Runtime {runtime!r} does not support mode {mode!r}",
            phase="environment",
        )
    return backend
