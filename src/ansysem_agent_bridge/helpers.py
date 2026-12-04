"""Thin official-SDK helpers injected into isolated AnsysEM copy_solve programs."""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any


def _format_freq_item(item: float | int | str) -> tuple[str, float | None]:
    if isinstance(item, int | float):
        val = float(item)
        return (f"{val:g}GHz", val)
    text = str(item).strip()
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([kMGTP]?Hz)?", text, re.I)
    if not m:
        return (text, None)
    num = float(m.group(1))
    unit = (m.group(2) or "GHz").lower()
    scale = {"hz": 1e-9, "khz": 1e-6, "mhz": 1e-3, "ghz": 1.0, "thz": 1e3}.get(unit, 1.0)
    if not m.group(2):
        return (f"{num:g}GHz", num)
    return (text, num * scale)


def _sweep_is_enabled(props: dict[str, Any] | None) -> bool:
    if not isinstance(props, dict):
        return True
    p_sub = props.get("Properties")
    if isinstance(p_sub, dict) and "Enable" in p_sub:
        val = p_sub["Enable"]
        if isinstance(val, str):
            return val.strip().lower() != "false"
        return bool(val)
    if "Enabled" in props:
        val = props["Enabled"]
        if isinstance(val, str):
            return val.strip().lower() != "false"
        return bool(val)
    if "IsEnabled" in props:
        val = props["IsEnabled"]
        if isinstance(val, str):
            return val.strip().lower() != "false"
        return bool(val)
    return True


def _count_sweep_data_expr(data: str) -> int | None:
    text = str(data or "").strip()
    if not text:
        return None
    tokens = text.split()
    if not tokens:
        return None
    head = tokens[0].upper()
    if head == "LINC" and len(tokens) >= 4:
        with suppress(Exception):
            return int(float(tokens[3]))
    if head == "LIN" and len(tokens) >= 4:
        _, f0 = _format_freq_item(tokens[1])
        _, f1 = _format_freq_item(tokens[2])
        _, df = _format_freq_item(tokens[3])
        if f0 is not None and f1 is not None and df and df > 0:
            return int(round((f1 - f0) / df)) + 1
    if head == "DEC" and len(tokens) >= 4:
        _, f0 = _format_freq_item(tokens[1])
        _, f1 = _format_freq_item(tokens[2])
        with suppress(Exception):
            pts_dec = float(tokens[3])
            if f0 and f1 and f0 > 0 and f1 >= f0 and pts_dec > 0:
                return max(1, int(round(math.log10(f1 / f0) * pts_dec)) + 1)
    freq_tokens = [tok for tok in tokens if re.search(r"\d", tok)]
    return len(freq_tokens) if freq_tokens else None


def _sweep_point_count(props: dict[str, Any] | None) -> int | None:
    if not isinstance(props, dict):
        return None
    sweeps_sub = props.get("Sweeps")
    if isinstance(sweeps_sub, dict) and sweeps_sub.get("Data"):
        cnt = _count_sweep_data_expr(str(sweeps_sub["Data"]))
        if cnt is not None:
            return cnt
    freqs = props.get("Frequencies")
    if isinstance(freqs, list | tuple) and len(freqs) > 0:
        return len(freqs)
    if props.get("RangeCount") is not None:
        with suppress(Exception):
            return int(props["RangeCount"])
    start_s, end_s, step_s = props.get("RangeStart"), props.get("RangeEnd"), props.get("RangeStep")
    if start_s is not None and end_s is not None and step_s is not None:
        _, f0 = _format_freq_item(str(start_s))
        _, f1 = _format_freq_item(str(end_s))
        _, df = _format_freq_item(str(step_s))
        if f0 is not None and f1 is not None and df and df > 0:
            return int(round((f1 - f0) / df)) + 1
    return None


def _col_as_float_list(value: Any) -> list[float]:
    if hasattr(value, "ndim") and getattr(value, "ndim", 1) >= 2:
        col = value[:, -1]
        return [float(x) for x in col]
    if hasattr(value, "tolist"):
        raw = value.tolist()
        if raw and isinstance(raw[0], list | tuple):
            return [float(row[-1]) for row in raw]
        return [float(x) for x in raw]
    if isinstance(value, list | tuple):
        if value and isinstance(value[0], list | tuple):
            return [float(row[-1]) for row in value]
        return [float(x) for x in value]
    return [float(x) for x in list(value)]


def _extract_solution_real_imag(
    sd: Any, expressions: Sequence[str]
) -> tuple[list[float], dict[str, tuple[list[float], list[float]]]]:
    """Extract (freqs_ghz, {expr: (reals, imags)}) safely across PyAEDT SolutionData versions."""
    freqs: list[float] = []
    raw_freqs = getattr(sd, "primary_sweep_values", None)
    if raw_freqs is not None:
        with suppress(Exception):
            freqs = [float(x) for x in list(raw_freqs)]

    out: dict[str, tuple[list[float], list[float]]] = {}
    matrix_pair = getattr(sd, "full_matrix_real_imag", None)
    if isinstance(matrix_pair, tuple) and len(matrix_pair) == 2:
        real_map, imag_map = matrix_pair
        if isinstance(real_map, dict) and isinstance(imag_map, dict):
            for expr in expressions:
                if expr in real_map and expr in imag_map:
                    out[expr] = (
                        _col_as_float_list(real_map[expr]),
                        _col_as_float_list(imag_map[expr]),
                    )
            if out:
                return freqs, out

    data_real = getattr(sd, "data_real", None)
    data_imag = getattr(sd, "data_imag", None)
    if callable(data_real) and callable(data_imag):
        for expr in expressions:
            re_raw = data_real(expr)
            im_raw = data_imag(expr)
            if re_raw is not None and im_raw is not None:
                out[expr] = (_col_as_float_list(re_raw), _col_as_float_list(im_raw))
        if out:
            return freqs, out

    raise RuntimeError(
        f"PyAEDT SolutionData returned no values for expressions={list(expressions)}"
    )


class AnsysCopySolveHelpers:
    """Ergonomic thin wrappers around official PyAEDT Hfss3dLayout APIs."""

    def __init__(
        self,
        api: Any,
        context: dict[str, Any],
        *,
        progress_file: str | Path | None = None,
    ) -> None:
        self._api = api
        self._context = context
        self._progress_path = Path(progress_file) if progress_file else None

    def emit_progress(self, phase: str, detail: str, **extra: Any) -> None:
        """Publish structured real-time solver stage telemetry to the parent worker supervisor."""
        if self._progress_path is None:
            return
        payload = {"phase": str(phase), "detail": str(detail), "ts": round(time.time(), 3), **extra}
        with suppress(Exception):
            self._progress_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._progress_path.with_name(f".{self._progress_path.name}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._progress_path)

    def _resolve_setup(self, setup_name: str | None) -> Any:
        if setup_name:
            setup = self._api.get_setup(setup_name)
            if setup is None:
                raise ValueError(f"HFSS setup {setup_name!r} was not found")
            return setup
        setups = list(getattr(self._api, "setups", None) or [])
        if not setups:
            raise ValueError("No HFSS setup found in active design")
        return setups[0]

    def configure_discrete_sweep(
        self,
        setup_name: str | None = None,
        freqs_ghz: Sequence[float | int | str] = (5.0,),
        *,
        sweep_name: str = "VnextDiscreteSweep",
        disable_others: bool = True,
    ) -> dict[str, Any]:
        """Create or update an exact Discrete frequency sweep without leaving stray points."""
        setup = self._resolve_setup(setup_name)
        formatted = [_format_freq_item(f) for f in freqs_ghz]
        freq_strs = [item[0] for item in formatted]
        if not freq_strs:
            raise ValueError("freqs_ghz must contain at least one frequency point")

        disabled: list[str] = []
        sweeps = list(getattr(setup, "sweeps", None) or [])
        setup_data = (
            setup.props.get("Data") if isinstance(getattr(setup, "props", None), dict) else None
        )

        if disable_others:
            for sw in sweeps:
                if sw.name == sweep_name:
                    continue
                sw_props = getattr(sw, "props", None)
                if isinstance(sw_props, dict):
                    if (
                        isinstance(sw_props.get("Properties"), dict)
                        or "FreqSweepType" in sw_props
                        or "Sweeps" in sw_props
                    ):
                        sw_props.setdefault("Properties", {})["Enable"] = "false"
                    if "Enabled" in sw_props or not (
                        isinstance(sw_props.get("Properties"), dict) or "FreqSweepType" in sw_props
                    ):
                        sw_props["Enabled"] = False
                if hasattr(sw, "update"):
                    sw.update()
                if isinstance(setup_data, dict) and isinstance(setup_data.get(sw.name), dict):
                    setup_data[sw.name]["Enabled"] = False
                disabled.append(sw.name)

        target_sw = next((sw for sw in sweeps if sw.name == sweep_name), None)
        if target_sw is None:
            target_sw = setup.add_sweep(name=sweep_name, sweep_type="Discrete")

        target_props = getattr(target_sw, "props", None)
        is_3d_layout = isinstance(target_props, dict) and (
            isinstance(target_props.get("Sweeps"), dict)
            or isinstance(target_props.get("Properties"), dict)
            or "FreqSweepType" in target_props
        )
        if isinstance(target_props, dict):
            if is_3d_layout:
                target_props.setdefault("Properties", {})["Enable"] = "true"
                target_props["FreqSweepType"] = "kDiscrete"
                target_props.setdefault(
                    "Sweeps",
                    {"Variable": target_sw.name, "OffsetF1": False, "Synchronize": 0},
                )["Data"] = " ".join(freq_strs)
            else:
                for legacy_key in (
                    "RangeStart",
                    "RangeEnd",
                    "RangeStep",
                    "RangeCount",
                    "RangeSamples",
                ):
                    target_props.pop(legacy_key, None)
                target_props["Type"] = "Discrete"
                target_props["Enabled"] = True
                target_props["Frequencies"] = list(freq_strs)

        data_entry = setup_data.get(sweep_name) if isinstance(setup_data, dict) else None
        if isinstance(data_entry, dict):
            for legacy_key in ("RangeStart", "RangeEnd", "RangeStep", "RangeCount", "RangeSamples"):
                data_entry.pop(legacy_key, None)
            data_entry["Type"] = "Discrete"
            data_entry["Enabled"] = True
            data_entry["Frequencies"] = list(freq_strs)

        if hasattr(target_sw, "update"):
            target_sw.update()
        if hasattr(setup, "update"):
            setup.update()

        return {
            "setup": str(setup.name),
            "sweep": str(sweep_name),
            "frequencies": freq_strs,
            "frequencies_ghz": [item[1] for item in formatted if item[1] is not None],
            "point_count": len(freq_strs),
            "disabled_sweeps": disabled,
        }

    def preflight_summary(
        self, setup_name: str | None = None, *, cores: int | None = None
    ) -> dict[str, Any]:
        """Inspect enabled sweeps and point count, broadcasting an immediate pre-solve status."""
        setup = self._resolve_setup(setup_name)
        setup_data = (
            setup.props.get("Data") if isinstance(getattr(setup, "props", None), dict) else None
        )
        enabled_info: list[dict[str, Any]] = []
        total_points = 0
        for sw in list(getattr(setup, "sweeps", None) or []):
            sw_props = getattr(sw, "props", None) or {}
            data_props = setup_data.get(sw.name) if isinstance(setup_data, dict) else None
            eff_props = (
                data_props
                if (isinstance(data_props, dict) and data_props.get("Frequencies"))
                else sw_props
            )
            if not (_sweep_is_enabled(sw_props) and _sweep_is_enabled(eff_props)):
                continue
            pts = _sweep_point_count(eff_props)
            if pts is None and eff_props is not sw_props:
                pts = _sweep_point_count(sw_props)
            if pts is not None:
                total_points += pts
            enabled_info.append({"name": str(sw.name), "points": pts})

        if enabled_info:
            parts = [
                f"{item['name']} ({item['points']} pt{'s' if item['points'] != 1 else ''})"
                if item["points"] is not None
                else str(item["name"])
                for item in enabled_info
            ]
            sweep_text = ", ".join(parts)
        else:
            sweep_text = "adaptive only"
        core_text = f"{cores} cores" if cores else "default cores"
        self.emit_progress(
            "solving",
            f"Solving {setup.name} · {sweep_text} · {core_text}",
            setup=str(setup.name),
            enabled_sweeps=enabled_info,
            total_points=total_points,
            cores=cores,
        )
        return {
            "setup": str(setup.name),
            "enabled_sweeps": enabled_info,
            "total_points": total_points,
            "cores": cores,
        }

    def solve_and_extract_sparams(
        self,
        setup_name: str | None = None,
        sweep_name: str | None = None,
        expressions: Sequence[str] | None = None,
        *,
        cores: int = 4,
        export_touchstone: bool = True,
    ) -> dict[str, Any]:
        """Solve HFSS setup with telemetry, extract S-params safely, and save JSON/.sNp files."""
        setup = self._resolve_setup(setup_name)
        preflight = self.preflight_summary(setup.name, cores=cores)
        ok = self._api.analyze_setup(setup.name, cores=cores)
        if ok is False:
            raise RuntimeError(f"HFSS analyze_setup({setup.name!r}) returned False")

        chosen_sweep = sweep_name
        if not chosen_sweep:
            enabled = preflight.get("enabled_sweeps") or []
            chosen_sweep = str(enabled[0]["name"]) if enabled else "LastAdaptive"

        chosen_exprs = list(expressions) if expressions else []
        if not chosen_exprs:
            excitations = list(getattr(self._api, "excitation_names", None) or [])
            if len(excitations) >= 2:
                ref = excitations[0]
                chosen_exprs = [f"S({exc},{ref})" for exc in excitations[:4]]
            elif len(excitations) == 1:
                p1 = excitations[0]
                chosen_exprs = [f"S({p1},{p1})"]
            else:
                raise ValueError("No excitation ports found and no expressions provided")

        self.emit_progress(
            "postprocess", f"Extracting S-parameters from {setup.name} : {chosen_sweep}"
        )
        sd = self._api.post.get_solution_data(
            expressions=chosen_exprs,
            setup_sweep_name=f"{setup.name} : {chosen_sweep}",
            domain="Sweep",
        )
        if sd is None:
            raise RuntimeError(f"get_solution_data returned None for {setup.name} : {chosen_sweep}")

        freqs, parsed = _extract_solution_real_imag(sd, chosen_exprs)
        sparams: dict[str, list[dict[str, float]]] = {}
        max_mag = 0.0
        for expr, (reals, imags) in parsed.items():
            pts: list[dict[str, float]] = []
            for idx, (re_v, im_v) in enumerate(zip(reals, imags, strict=False)):
                mag = math.hypot(re_v, im_v)
                max_mag = max(max_mag, mag)
                mag_db = round(20.0 * math.log10(max(mag, 1e-15)), 4)
                phase_deg = round(math.degrees(math.atan2(im_v, re_v)), 4)
                entry: dict[str, float] = {
                    "real": round(re_v, 6),
                    "imag": round(im_v, 6),
                    "mag": round(mag, 6),
                    "mag_db": mag_db,
                    "phase_deg": phase_deg,
                }
                if idx < len(freqs):
                    entry["freq"] = freqs[idx]
                pts.append(entry)
            sparams[expr] = pts

        passive_ok = max_mag <= 1.0 + 1e-3
        art_root = Path(self._context["artifact_root"])
        art_root.mkdir(parents=True, exist_ok=True)
        sparams_json_path = art_root / "sparams.json"

        touchstone_path: str | None = None
        touchstone_warning: str | None = None
        if export_touchstone and hasattr(self._api, "export_touchstone"):
            with suppress(Exception):
                ports_n = max(1, len(list(getattr(self._api, "excitation_names", None) or [])) or 2)
                ts_candidate = art_root / f"{setup.name}_{chosen_sweep}.s{ports_n}p"
                res_ts = self._api.export_touchstone(
                    setup=setup.name, sweep=chosen_sweep, output_file=str(ts_candidate)
                )
                if isinstance(res_ts, str) and Path(res_ts).is_file():
                    touchstone_path = res_ts
                elif ts_candidate.is_file():
                    touchstone_path = str(ts_candidate)
            if touchstone_path is None:
                touchstone_warning = (
                    "export_touchstone did not produce a file; sparams.json remains authoritative"
                )

        summary_metrics: dict[str, float] = {}
        for expr, pts in sparams.items():
            if len(pts) == 1:
                summary_metrics[f"{expr}_db"] = pts[0]["mag_db"]

        out = {
            "setup": str(setup.name),
            "sweep": chosen_sweep,
            "frequencies": freqs,
            "sparams": sparams,
            "passive_ok": passive_ok,
            "max_mag": round(max_mag, 6),
            "metrics": summary_metrics,
            "sparams_json_path": str(sparams_json_path),
            **({"touchstone_path": touchstone_path} if touchstone_path else {}),
            **({"touchstone_warning": touchstone_warning} if touchstone_warning else {}),
        }
        sparams_json_path.write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return out
