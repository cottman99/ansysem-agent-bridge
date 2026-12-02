"""Source-only descriptions from the active, explicitly selected SDK environment."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

from eda_bridge_runtime.source_symbols import describe_symbols


def describe(query: str, *, sdk: str = "all", limit: int = 6) -> dict[str, Any]:
    locations = {"pyaedt": "ansys/aedt/core", "pyedb": "pyedb"}
    if sdk not in {"all", "pyaedt", "pyedb"}:
        raise ValueError("sdk must be all, pyaedt, or pyedb")
    selected = ("pyaedt", "pyedb") if sdk == "all" else (sdk,)
    roots: list[Path] = []
    versions: list[str] = []
    for name in selected:
        try:
            package = distribution(name)
        except PackageNotFoundError:
            continue
        located = Path(str(package.locate_file(locations[name])))
        if located.is_dir():
            roots.append(located)
            versions.append(f"{name}={package.version}")
    if sdk in {"all", "pyaedt"}:
        helpers_file = Path(__file__).resolve().parent / "helpers.py"
        if helpers_file.is_file():
            roots.append(helpers_file)
            versions.append("ansysem-helpers=vnext")
    if not roots:
        return {"status": "source_missing", "results": [], "execution_available": True}
    return describe_symbols(
        roots,
        query,
        version=", ".join(versions),
        limit=limit,
    )
