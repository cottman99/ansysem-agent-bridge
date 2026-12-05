import json
from pathlib import Path

import jsonschema
import pytest

from ansysem_agent_bridge.aedt_context_tool import build_context_ref

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_public_schemas_are_valid_json_and_versioned() -> None:
    paths = sorted((REPO_ROOT / "docs" / "schemas").glob("*.schema.json"))
    assert len(paths) >= 1
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["$schema"].endswith("2020-12/schema")
        assert data["$id"].startswith("https://github.com/cottman99/ansysem-agent-bridge/")


def test_context_ref_v1_schema_validates_selection_and_branch_and_rejects_invalid(
    tmp_path: Path,
) -> None:
    schema = json.loads(
        (REPO_ROOT / "docs" / "schemas" / "eda-context-ref-v1.schema.json").read_text(
            encoding="utf-8"
        )
    )
    aedt = tmp_path / "PatchAnt.aedt"
    aedt.write_text("$begin 'AnsoftProject'\n", encoding="utf-8")

    branch_ref = build_context_ref(
        {
            "project": str(aedt),
            "project_name": "PatchAnt",
            "design": "HFSSDesign1",
            "design_type": "HFSS",
            "version": "2026.1",
            "hostname": "lab-gpu",
            "scope": "branch",
            "branch": "Excitations",
            "editor": "3D Modeler",
            "session": {
                "pid": 2002,
                "port": 50051,
                "display": ":10",
                "session_id": "aedt-2002-50051",
            },
            "branch_items": ["Port1", "Port2"],
        },
        ref_id="9b4e10",
        host_tag="lab-gpu",
    )
    jsonschema.validate(branch_ref, schema)
    assert branch_ref["markdown"] == "[HFSS@lab-gpu · HFSSDesign1 · Excitations](eda://c/9b4e10)"

    sel_ref = build_context_ref(
        {
            "project": str(aedt),
            "project_name": "PatchAnt",
            "design": "Layout1",
            "design_type": "HFSS 3D Layout Design",
            "version": "2026.1",
            "hostname": "local-win",
            "scope": "selection",
            "editor": "Layout",
            "session": {
                "pid": 1001,
                "port": 50052,
                "display": None,
                "session_id": "aedt-1001-50052",
            },
            "selection": {"source": "canvas", "objects": ["Via_1", "Via_2"]},
        },
        ref_id="7f3a9c",
        host_tag="",
    )
    jsonschema.validate(sel_ref, schema)
    assert sel_ref["markdown"] == "[HFSS 3D · Layout1 · Via_1,Via_2](eda://c/7f3a9c)"

    bad = dict(sel_ref, id="INVALID-ID!!")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)

    bad_scope = dict(sel_ref, scope="tree-item")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_scope, schema)
