"""Durable-job adapter between EDA Runtime and Ansys Electronics Desktop."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eda_bridge_runtime.service import DurableService

from . import __version__
from .aedt_context_tool import store_context
from .capabilities import capability_map
from .config import agent_home
from .discovery import discover_installations, select_installation
from .docs_backend import docs_status, get_doc, query_docs
from .experience_shortcuts import (
    compiled_shortcut_binding,
    get_asset,
    list_assets,
    shortcut_receipt,
    shortcut_state,
    validate_shortcut,
)
from .layout_build import execute_layout_build_plan
from .layout_solve import execute_layout_solve_plan
from .live_patch import apply_live_patch, finalize_live_design
from .live_probe import live_hfss3dlayout_probe
from .native_program import execute_native_program
from .operations import export_layout_image
from .project_bundle import bundle_state_revision, inspect_project_bundle
from .project_create import create_hfss3dlayout_project
from .runtime import runtime_snapshot
from .session_lifecycle import (
    authorize_owned_aedt_session,
    release_owned_aedt_session,
)
from .transaction import execute_operation_plan
from .workspace import (
    abort_workspace,
    begin_workspace,
    promote_workspace,
    reconcile_workspace,
    rollback_workspace,
    workspace_status,
)


def _runtime_imports():
    try:
        from eda_bridge_runtime import (
            Adapter,
            AdapterResult,
            ExecutionLedger,
            JobStore,
            ResponseEnvelope,
            Runtime,
            run_job_worker,
            spawn_detached_worker,
        )
        from eda_bridge_runtime.transport import serve_json_lines
    except ImportError as exc:
        raise RuntimeError(
            "EDA Runtime support is not installed. Install ansysem-agent-bridge[runtime]."
        ) from exc
    return {
        "Adapter": Adapter,
        "AdapterResult": AdapterResult,
        "ExecutionLedger": ExecutionLedger,
        "JobStore": JobStore,
        "ResponseEnvelope": ResponseEnvelope,
        "Runtime": Runtime,
        "run_job_worker": run_job_worker,
        "serve_json_lines": serve_json_lines,
        "spawn_detached_worker": spawn_detached_worker,
    }


def runtime_state_dir() -> Path:
    path = agent_home() / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_jobs_path() -> Path:
    return runtime_state_dir() / "jobs.sqlite3"


def default_ledger_path() -> Path:
    return runtime_state_dir() / "execution-ledger.sqlite3"


_OPERATIONS = {
    "capabilities": {"handler": "_execute_capabilities", "mutates": False},
    "design.live_finalize": {"handler": "_execute_design_live_finalize", "mutates": True},
    "design.live_patch": {"handler": "_execute_design_live_patch", "mutates": True},
    "docs.get": {"handler": "_execute_docs_get", "mutates": False},
    "docs.symbol": {"handler": "_execute_docs_get", "mutates": False},
    "docs.query": {"handler": "_execute_docs_get", "mutates": False},
    "docs.status": {"handler": "_execute_docs_get", "mutates": False},
    "experience.get": {"handler": "_execute_experience_get", "mutates": False},
    "experience.list": {"handler": "_execute_experience_list", "mutates": False},
    "layout.build": {"handler": "_execute_layout_build", "mutates": True},
    "layout.export_image": {"handler": "_execute_layout_export_image", "mutates": False},
    "layout.solve": {"handler": "_execute_layout_solve", "mutates": True},
    "model.apply": {"handler": "_execute_model_apply", "mutates": True},
    "native.execute": {"handler": "_execute_native_execute", "mutates": True},
    "project.create": {"handler": "_execute_project_create", "mutates": True},
    "project.inspect": {"handler": "_execute_project_inspect", "mutates": False},
    "runtime.snapshot": {"handler": "_execute_runtime_snapshot", "mutates": False},
    "session.launch": {"handler": "_execute_session_launch", "mutates": True},
    "session.release": {"handler": "_execute_session_release", "mutates": True},
    "workspace.abort": {"handler": "_execute_workspace_abort", "mutates": True},
    "workspace.begin": {"handler": "_execute_workspace_begin", "mutates": True},
    "workspace.promote": {"handler": "_execute_workspace_promote", "mutates": True},
    "workspace.reconcile": {"handler": "_execute_workspace_reconcile", "mutates": True},
    "workspace.rollback": {"handler": "_execute_workspace_rollback", "mutates": True},
    "workspace.status": {"handler": "_execute_workspace_status", "mutates": False},
    "vnext.context": {"handler": "_execute_vnext_context", "mutates": False},
    "vnext.inspect": {"handler": "_execute_vnext_run", "mutates": False},
    "vnext.run": {"handler": "_execute_vnext_run", "mutates": True},
    "vnext.rollback": {"handler": "_execute_vnext_rollback", "mutates": True},
    "vnext.job_status": {"handler": "_execute_vnext_job_status", "mutates": False},
}

_CERTIFIED_WORKFLOWS = {"layout.build", "layout.solve", "model.apply"}
_NATIVE_RUNTIME = "ansys.pyaedt.hfss3dlayout"
_CONTEXT_IDENTITY_FIELDS = (
    "project",
    "project_name",
    "design",
    "version",
    "profile",
    "display",
    "target_kind",
    "selection",
)


def _operation_class(operation: str) -> str:
    if operation == "native.execute":
        return "generic-native-execution"
    if operation in _CERTIFIED_WORKFLOWS:
        return "certified-workflow"
    return "bridge-infrastructure"


def _native_program_available() -> bool:
    return True


def _verified_content_binding(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    target = record.get("target")
    binding = record.get("binding")
    if not isinstance(target, dict) or not isinstance(binding, dict):
        raise ValueError(
            "AnsysEM context has no content-state binding; save the complete bundle and recapture"
        )
    if binding.get("schema_version") != 1 or binding.get("resource_kind") != "aedt-project":
        raise ValueError("AnsysEM context content-state binding is unsupported")
    project = Path(str(target.get("project") or "")).expanduser().resolve()
    expected_identity = {
        "project_name": target.get("project_name"),
        "design": target.get("design"),
        "version": target.get("version"),
        "profile": target.get("profile"),
        "display": target.get("display"),
    }
    for field, expected in expected_identity.items():
        if binding.get(field) != expected:
            raise ValueError(f"AnsysEM context {field} binding is inconsistent")
    try:
        actual_revision = bundle_state_revision(project)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "AnsysEM context content state is unavailable; capture a fresh continuation"
        ) from exc
    if actual_revision != binding.get("state_revision"):
        raise ValueError("AnsysEM context content state changed; capture a fresh continuation")
    digest = binding.get("bundle_sha256")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise ValueError("AnsysEM context bundle fingerprint is invalid")
    return target, binding


def _materialize_context_native_plan(
    value: Any, *, target: dict[str, Any], binding: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("native.execute requires a governed native program plan")
    plan = deepcopy(value)
    runtime = plan.get("runtime")
    if runtime is not None and runtime != "" and runtime != _NATIVE_RUNTIME:
        raise ValueError("native.execute runtime conflicts with the continuation context")
    plan["runtime"] = _NATIVE_RUNTIME

    scope = plan.get("scope")
    if not isinstance(scope, dict):
        raise ValueError("context-driven native.execute still requires an explicit scope object")
    resource_kind = scope.get("resource_kind")
    if resource_kind is not None and resource_kind != "" and resource_kind != "aedt-project":
        raise ValueError("native.execute resource kind conflicts with the continuation context")
    scope["resource_kind"] = "aedt-project"
    selectors = scope.get("selectors")
    if not isinstance(selectors, dict):
        raise ValueError("context-driven native.execute still requires scope.selectors")
    for field in ("version", "design"):
        expected = target.get(field)
        supplied = selectors.get(field)
        if supplied is not None and supplied != "" and supplied != expected:
            raise ValueError(
                f"native.execute selector {field} conflicts with the continuation context"
            )
        if not expected:
            raise ValueError(f"AnsysEM continuation context has no bound {field}")
        selectors[field] = expected

    project = Path(str(target["project"])).expanduser().resolve()
    read_paths = scope.get("read_paths")
    if read_paths is not None and read_paths != []:
        if not isinstance(read_paths, list) or len(read_paths) != 1:
            raise ValueError("native.execute read scope conflicts with the continuation context")
        if Path(str(read_paths[0])).expanduser().resolve() != project:
            raise ValueError("native.execute read path conflicts with the continuation context")
    scope["read_paths"] = [str(project)]

    if plan.get("effect") == "mutate":
        transaction = plan.get("transaction")
        if not isinstance(transaction, dict):
            raise ValueError("context-driven mutation still requires an explicit transaction")
        expected_fingerprints = {str(project): binding["bundle_sha256"]}
        supplied_fingerprints = transaction.get("source_fingerprints")
        if supplied_fingerprints is not None and supplied_fingerprints != {}:
            if not isinstance(supplied_fingerprints, dict) or len(supplied_fingerprints) != 1:
                raise ValueError(
                    "native.execute source fingerprint conflicts with the continuation context"
                )
            supplied_path, supplied_digest = next(iter(supplied_fingerprints.items()))
            if (
                Path(str(supplied_path)).expanduser().resolve() != project
                or str(supplied_digest).casefold() != binding["bundle_sha256"]
            ):
                raise ValueError(
                    "native.execute source fingerprint conflicts with the continuation context"
                )
        transaction["source_fingerprints"] = expected_fingerprints
    return plan


_DESIGN_BLOCK_RE = re.compile(
    r"\$begin\s+'(?:PlanarEMCircuit|HFSSModel|HFSS3DLayout|Maxwell3DModel|Q3DModel|CircuitDesign)'"
    r"[\s\S]{0,400}?Name='([^']+)'"
)
_DESIGN_EDITOR_RE = re.compile(r"DesignEditor='([^']+)'")


def _infer_aedt_design_name(project_path: Path) -> str | None:
    """Return the first real design name declared inside an .aedt ASCII project file."""
    try:
        with project_path.open("r", encoding="utf-8", errors="ignore") as stream:
            head = stream.read(4 * 1024 * 1024)
    except OSError:
        return None
    match = _DESIGN_BLOCK_RE.search(head) or _DESIGN_EDITOR_RE.search(head)
    if match:
        name = match.group(1).strip()
        if name:
            return name
    return None


class _AnsysAdapterBase:
    @staticmethod
    def resource_keys(request):
        from eda_bridge_runtime import RequestEnvelope
        from eda_bridge_runtime.resources import resource_keys

        resolved = DurableAnsysService._resolve_context(request)
        target = dict(resolved.target)
        if (
            resolved.operation == "vnext.run"
            and str((resolved.payload or {}).get("mode") or "") == "copy_solve"
        ):
            source = (
                resolved.payload.get("workspace")
                or target.get("workspace")
                or target.get("project")
                or "unresolved"
            )
            canonical = (
                os.path.normcase(str(Path(str(source)).expanduser().resolve()))
                if source != "unresolved"
                else "unresolved"
            )
            patch_id = str(resolved.payload.get("patch_id") or resolved.request_id)
            return (f"ansys-electronics-desktop:copy_solve:{canonical}:{patch_id}",)
        resource = resolved.payload.get("resource_id") or target.get("resource_id")
        handle = resolved.payload.get("release_handle") or target.get("release_handle")
        if resource and handle:
            from .session_lifecycle import OwnedSessionStore

            target["project"] = OwnedSessionStore().authorize(str(resource), str(handle))["project"]
        workspace = resolved.payload.get("workspace") or target.get("workspace")
        if workspace and (Path(str(workspace)) / "workspace.json").is_file():
            from .workspace import load_workspace

            _, manifest = load_workspace(workspace)
            target["source_project"] = manifest["source_project"]
            target["project"] = str(Path(str(workspace)) / manifest["current_project"])
        data = resolved.to_dict()
        data["target"] = target
        return resource_keys(RequestEnvelope.from_dict(data))

    name = "ansysem-agent-bridge"
    version = __version__

    def capabilities(self, target: dict[str, Any] | None = None) -> dict[str, Any]:
        target = target or {}
        descriptors = [
            {
                "id": operation,
                "operation_class": _operation_class(operation),
                "mutates": _OPERATIONS[operation]["mutates"],
                "requires_context": False,
            }
            for operation in sorted(_OPERATIONS)
            if operation != "capabilities"
        ]
        for descriptor in descriptors:
            if descriptor["id"] in _CERTIFIED_WORKFLOWS:
                descriptor["compiled_shortcut"] = compiled_shortcut_binding(descriptor["id"])
                descriptor["state"] = shortcut_state(
                    descriptor["id"], version=str(target.get("version") or "2026.1")
                )
            if descriptor["id"] == "project.create":
                descriptor.update(
                    {
                        "target_kind": "hfss-3d-layout-project",
                        "returns_context": True,
                        "input_schema": {
                            "required": ["project", "design", "version"],
                            "optional": ["profile", "display", "redact_paths"],
                        },
                    }
                )
            if descriptor["id"] == "session.launch":
                descriptor["resource_lifecycle"] = {
                    "creates_when": "a new interactive AEDT desktop is launched",
                    "kind": "aedt-desktop",
                    "release_operation": "session.release",
                }
                descriptor["input_schema"] = {
                    "required": ["project", "version"],
                    "optional": ["design", "port", "validate", "redact_paths"],
                }
            if descriptor["id"] == "session.release":
                descriptor["input_schema"] = {
                    "required": ["resource_id", "release_handle"],
                    "optional": ["timeout_seconds"],
                }
            if descriptor["id"] == "runtime.snapshot":
                descriptor["input_schema"] = {
                    "required": [],
                    "optional": [
                        "project",
                        "version",
                        "design",
                        "live",
                        "validate",
                        "redact_paths",
                        "reuse_existing",
                        "resource_id",
                        "release_handle",
                    ],
                    "owned_session_reuse": {
                        "requires_together": ["resource_id", "release_handle"],
                        "identity_bound": ["project", "version", "design"],
                    },
                }
            if descriptor["id"] == "project.inspect":
                descriptor["input_schema"] = {
                    "required": ["project"],
                    "optional": ["redact_paths"],
                }
            if descriptor["id"] == "layout.export_image":
                descriptor["input_schema"] = {
                    "required": ["project", "version", "output"],
                    "optional": ["design", "port", "width", "height", "redact_paths"],
                }
            if descriptor["id"] == "design.live_patch":
                descriptor.update(
                    {
                        "operation_class": "typed-live-edit",
                        "run_model": "synchronous",
                        "input_schema": {
                            "required": [
                                "project",
                                "version",
                                "design",
                            ],
                            "optional": [
                                "operation",
                                "operations",
                                "resource_id",
                                "release_handle",
                                "schema_version",
                                "patch_id",
                                "expected_revision",
                                "conflict_policy",
                                "validation",
                            ],
                            "authorization": {
                                "requires_one_of": [
                                    ["resource_id", "release_handle"],
                                    ["EDA_CONTEXT:live-session"],
                                ]
                            },
                            "requires_one_of": ["operation", "operations"],
                            "operation_schema": (
                                "eda.live-edit/v1 + ansysem.live-design-operation/v2"
                            ),
                        },
                    }
                )
            if descriptor["id"] == "design.live_finalize":
                descriptor.update(
                    {
                        "operation_class": "typed-live-edit",
                        "run_model": "synchronous",
                        "input_schema": {
                            "required": ["project", "version", "design", "action"],
                            "optional": ["resource_id", "release_handle", "decision"],
                            "action_enum": [
                                "keep_unsaved",
                                "save",
                                "discard_unsaved",
                                "rollback_patch",
                            ],
                            "authorization": {
                                "requires_one_of": [
                                    ["resource_id", "release_handle"],
                                    ["EDA_CONTEXT:live-session"],
                                ]
                            },
                        },
                    }
                )
            if descriptor["id"] == "layout.build":
                descriptor["input_schema"] = {
                    "required": ["plan"],
                    "plan_schema": "ansysem.hfss3dlayout-build/v1",
                }
            if descriptor["id"] == "layout.solve":
                descriptor["input_schema"] = {
                    "required": ["plan"],
                    "plan_schema": "ansysem.hfss3dlayout-solve/v1",
                }
            if descriptor["id"] == "model.apply":
                descriptor["input_schema"] = {
                    "required": ["plan"],
                    "plan_schema": "ansysem.operation-plan/v1",
                }
            if descriptor["id"] == "native.execute":
                from .native_backends import BACKENDS

                native_available = _native_program_available()
                descriptor.update(
                    {
                        "accepts_context": True,
                        "returns_context": True,
                        "backends": [
                            {
                                "runtime": item.runtime,
                                "modes": list(item.modes),
                                "resource_kind": item.resource_kind,
                                "sdk_module": item.sdk_module,
                            }
                            for item in BACKENDS.values()
                        ],
                        "python_environment": "normal Python with installed SDK dependencies",
                        "authorization": "checked against the selected target at execution",
                        "state": {
                            "available": native_available,
                            "healthy": native_available,
                        },
                        "input_schema": {
                            "required": ["plan"],
                            "plan_schema": "eda.native-program/v1",
                            "agent_required": [
                                "purpose",
                                "plan.effect",
                                "plan.mode",
                                "plan.program",
                                "plan.scope.write_paths",
                                "plan.scope.artifacts",
                                "plan.transaction.strategy",
                                "plan.transaction.fresh_reopen",
                                "plan.transaction.promotion",
                                "plan.validation",
                                "plan.limits",
                            ],
                            "derived_fields": [
                                "plan.program_id",
                                "plan.program.sha256",
                                "plan.validation.program.sha256",
                                "plan.runtime",
                                "plan.scope.resource_kind",
                                "plan.scope.selectors.version",
                                "plan.scope.selectors.design",
                                "plan.scope.read_paths",
                                "plan.transaction.source_fingerprints",
                            ],
                        },
                    }
                )
            if descriptor["id"] == "docs.status":
                descriptor["input_schema"] = {
                    "required": [],
                    "optional": ["instance", "docs_root"],
                }
            if descriptor["id"] == "docs.symbol":
                descriptor["input_schema"] = {
                    "required": ["query"],
                    "optional": ["sdk", "limit"],
                    "sdk": ["pyaedt", "pyedb"],
                }
            if descriptor["id"] == "docs.query":
                descriptor["input_schema"] = {
                    "required": ["query"],
                    "optional": ["instance", "docs_root", "module", "limit"],
                }
            if descriptor["id"] == "docs.get":
                descriptor["input_schema"] = {
                    "required": ["source_ref"],
                    "optional": ["instance", "docs_root", "focus", "max_chars"],
                }
            if descriptor["id"] == "experience.list":
                descriptor["input_schema"] = {
                    "required": [],
                    "optional": [
                        "intents",
                        "tags",
                        "version",
                        "profile",
                        "capability",
                    ],
                    "filter_semantics": "exact metadata match",
                }
            if descriptor["id"] == "experience.get":
                descriptor["input_schema"] = {
                    "one_of": [
                        {"required": ["asset_id"]},
                        {"required": ["version", "profile", "capability"]},
                    ],
                    "optional": ["max_chars"],
                    "normal_use": (
                        "resolve and read one unique exact metadata match without "
                        "listing the library first"
                    ),
                }
            if descriptor["id"] == "workspace.begin":
                descriptor["input_schema"] = {
                    "required": ["source", "workspace", "adapter", "version", "design"],
                    "optional": [
                        "profile",
                        "workspace_id",
                        "source_fingerprint",
                        "redact_paths",
                    ],
                }
            if descriptor["id"] == "workspace.status":
                descriptor["input_schema"] = {
                    "required": ["workspace"],
                    "optional": ["redact_paths"],
                }
            if descriptor["id"] == "workspace.reconcile":
                descriptor["input_schema"] = {
                    "required": ["workspace", "patch"],
                    "patch_schema": "ansysem.workspace-patch/v1",
                    "optional": ["redact_paths"],
                }
            if descriptor["id"] in {"workspace.rollback", "workspace.abort"}:
                descriptor["input_schema"] = {
                    "required": ["workspace", "expected_workspace_revision"],
                    "optional": ["redact_paths"],
                }
            if descriptor["id"] == "workspace.promote":
                descriptor["input_schema"] = {
                    "required": ["workspace", "expected_workspace_revision", "output"],
                    "optional": ["promotion_id", "retain_candidate", "redact_paths"],
                }
            schema = descriptor.get("input_schema")
            if isinstance(schema, dict):
                fields = set(schema.get("required") or []) | set(schema.get("optional") or [])
                descriptions = dict(schema.get("field_descriptions") or {})
                if "instance" in fields:
                    descriptions["instance"] = (
                        "Ansys Electronics Desktop installation selector "
                        "(installation_id); never a project, design, editor, or model object"
                    )
                if "project" in fields:
                    descriptions["project"] = "Exact .aedt project filesystem path"
                if "design" in fields:
                    descriptions["design"] = "Exact AEDT design name within the selected project"
                if "workspace" in fields:
                    descriptions["workspace"] = "Exact candidate-workspace directory path"
                if descriptions:
                    schema["field_descriptions"] = descriptions
                    descriptor["input_schema"] = schema
        from eda_bridge_runtime import stable_origin_id

        return {
            "eda": "ansys-electronics-desktop",
            "origin_id": stable_origin_id("ansys-electronics-desktop"),
            "execution_host_role": "eda-worker",
            "run_model": "durable",
            "session_model": "durable-job",
            "operations": descriptors,
            "execution_routes": ["native.execute", "compiled_workflow"],
            "target": {key: target[key] for key in ("profile", "display") if key in target},
        }

    def execute(self, request, context):
        AdapterResult = _runtime_imports()["AdapterResult"]
        if request.operation not in _OPERATIONS:
            raise ValueError(f"unsupported AnsysEM Runtime operation: {request.operation}")
        started = time.monotonic()
        context.emit(
            "ansysem.operation.started",
            {
                "operation": request.operation,
                "profile": request.target.get("profile"),
                "display": os.environ.get("DISPLAY"),
            },
        )
        result = self._dispatch(request, context)
        elapsed_ms = round((time.monotonic() - started) * 1000, 3)
        context.emit(
            "ansysem.operation.completed",
            {
                "operation": request.operation,
                "status": result.get("status"),
                "adapter_total_ms": elapsed_ms,
            },
        )
        status = (
            "passed"
            if request.operation.startswith("docs.")
            or result.get("status") in {"ready", "passed", "preserved", "removed"}
            else "failed"
        )
        return AdapterResult(
            status=status,
            result={"bridge": result, "timing": {"adapter_total_ms": elapsed_ms}},
            error={
                "code": "validation_failed",
                "phase": "validation",
                "message": str(result.get("error") or result.get("status")),
                "evidence": result,
            }
            if status == "failed"
            else None,
        )

    @staticmethod
    def _value(request, name: str, *, required: bool = False, default: Any = None) -> Any:
        value = request.payload.get(name, request.target.get(name, default))
        if required and (value is None or value == ""):
            raise ValueError(f"AnsysEM Runtime field is required: {name}")
        return value

    @staticmethod
    def requires_admission(request):
        return _OPERATIONS.get(request.operation, {"mutates": True})["mutates"]

    def _dispatch(self, request, context=None):
        definition = _OPERATIONS.get(request.operation)
        if definition is None:
            raise ValueError(f"Unsupported operation: {request.operation}")
        return getattr(self, definition["handler"])(request, context)

    def _execute_capabilities(self, request, context=None):
        return {
            "status": "ready",
            "capabilities": capability_map(
                project=self._value(request, "project"),
                docs_root=self._value(request, "docs_root"),
                display=self._value(request, "display"),
            ),
        }

    def _execute_docs_get(self, request, context=None):
        operation = request.operation
        if request.is_mutating:
            raise ValueError("AnsysEM documentation operations require payload.mutating=false")
        if operation == "docs.symbol":
            from .sdk_docs import describe

            return describe(
                str(request.payload.get("query") or ""),
                sdk=str(request.payload.get("sdk") or "all"),
                limit=int(request.payload.get("limit", 6)),
            )
        explicit_root = self._value(request, "docs_root")
        version = self._value(request, "version")
        if explicit_root:
            root = Path(str(explicit_root)).expanduser().resolve()
        else:
            configured = os.environ.get("ANSYSEM_DOC_ROOT")
            if configured:
                root = Path(configured).expanduser().resolve()
            else:
                installation = select_installation(self._value(request, "instance"))
                version = version or installation.version
                from .docs_ingest import discover_docs_root

                discovered = installation.docs_root or discover_docs_root(installation.root)
                if not discovered:
                    return {"status": "source_missing", "results": [], "execution_available": True}
                root = Path(discovered).expanduser().resolve()
        if operation == "docs.status":
            return {"status": "ready", "docs": docs_status(root)}
        if operation == "docs.query":
            return {
                "status": "ready",
                **query_docs(
                    root,
                    str(request.payload.get("query") or ""),
                    module=request.payload.get("module"),
                    limit=int(request.payload.get("limit", 6)),
                    version=version,
                ),
            }
        return {
            "status": "ready",
            **get_doc(
                root,
                str(request.payload.get("source_ref") or ""),
                focus=request.payload.get("focus"),
                max_chars=int(request.payload.get("max_chars", 4000)),
                version=version,
            ),
        }

    def _execute_experience_list(self, request, context=None):
        return list_assets(
            intents=list(request.payload.get("intents") or []),
            tags=list(request.payload.get("tags") or []),
            version=(str(request.payload["version"]) if request.payload.get("version") else None),
            profile=(str(request.payload["profile"]) if request.payload.get("profile") else None),
            capability=(
                str(request.payload["capability"]) if request.payload.get("capability") else None
            ),
        )

    def _execute_experience_get(self, request, context=None):
        return get_asset(
            (str(request.payload["asset_id"]) if request.payload.get("asset_id") else None),
            version=(str(request.payload["version"]) if request.payload.get("version") else None),
            profile=(str(request.payload["profile"]) if request.payload.get("profile") else None),
            capability=(
                str(request.payload["capability"]) if request.payload.get("capability") else None
            ),
            max_chars=int(request.payload.get("max_chars", 8000)),
        )

    def _execute_project_inspect(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        result = inspect_project_bundle(
            self._value(request, "project", required=True), redact_paths=redact
        )
        return {"status": "ready" if result["bundle_complete"] else "blocked", "result": result}

    def _execute_project_create(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        return create_hfss3dlayout_project(
            project=self._value(request, "project", required=True),
            design=str(self._value(request, "design", required=True)),
            version=str(self._value(request, "version", required=True)),
            connection_id=self._value(request, "connection_id"),
            profile=self._value(request, "profile"),
            expected_display=self._value(request, "display"),
            redact_paths=redact,
        )

    def _execute_runtime_snapshot(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        if request.payload.get("leave_open"):
            raise ValueError(
                "runtime.snapshot cannot leave a new AEDT process open; use session.launch"
            )
        if request.payload.get("live"):
            resource_id = self._value(request, "resource_id")
            release_handle = self._value(request, "release_handle")
            if bool(resource_id) != bool(release_handle):
                raise ValueError(
                    "runtime.snapshot owned-session reuse requires resource_id and release_handle"
                )
            owned = None
            if resource_id:
                owned = authorize_owned_aedt_session(
                    resource_id=str(resource_id),
                    release_handle=str(release_handle),
                    project=self._value(request, "project", required=True),
                    version=str(self._value(request, "version", required=True)),
                    design=self._value(request, "design"),
                )
            return live_hfss3dlayout_probe(
                project=self._value(request, "project", required=True),
                version=self._value(request, "version", required=True),
                design=self._value(request, "design"),
                port=int(owned["port"] if owned else request.payload.get("port", 0)),
                new_desktop=False if owned else not bool(request.payload.get("reuse_existing")),
                close_desktop=False if owned else not bool(request.payload.get("leave_open")),
                validate=bool(request.payload.get("validate")),
                redact_paths=redact,
                since_revision=request.payload.get("since_revision"),
                expected_pid=int(owned["pid"]) if owned else None,
            )
        return runtime_snapshot(
            installation_id=self._value(request, "instance"),
            version=self._value(request, "version"),
            project=self._value(request, "project"),
            design=self._value(request, "design"),
            editor=self._value(request, "editor"),
            lane=str(request.payload.get("lane", "host")),
            display=self._value(request, "display"),
            docs_root=self._value(request, "docs_root"),
            since_revision=request.payload.get("since_revision"),
            redact_paths=redact,
        )

    def _execute_session_launch(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        result = live_hfss3dlayout_probe(
            project=self._value(request, "project", required=True),
            version=self._value(request, "version", required=True),
            design=self._value(request, "design"),
            port=int(request.payload.get("port", 0)),
            new_desktop=True,
            close_desktop=False,
            validate=bool(request.payload.get("validate")),
            redact_paths=redact,
        )
        resource = result.get("resource")
        if result.get("status") not in {"ready", "passed"} and isinstance(resource, dict):
            release_owned_aedt_session(
                resource_id=str(resource.get("resource_id") or ""),
                release_handle=str(resource.get("release_handle") or ""),
            )
        return result

    def _execute_session_release(self, request, context=None):
        return release_owned_aedt_session(
            resource_id=str(self._value(request, "resource_id", required=True)),
            release_handle=str(self._value(request, "release_handle", required=True)),
            timeout_seconds=float(request.payload.get("timeout_seconds", 15.0)),
        )

    def _execute_design_live_patch(self, request, context=None):
        import hashlib

        from eda_bridge_runtime import LIVE_EDIT_SCHEMA, validate_live_edit

        requested_operations = request.payload.get("operations")
        legacy_operation = request.payload.get("operation")
        if requested_operations is None and legacy_operation is not None:
            requested_operations = [legacy_operation]
        patch_id = str(request.payload.get("patch_id") or "")
        if not patch_id:
            material = str(
                getattr(request, "idempotency_key", None)
                or getattr(request, "request_id", "live-patch")
            )
            patch_id = "patch-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
        common = validate_live_edit(
            {
                "schema_version": request.payload.get("schema_version") or LIVE_EDIT_SCHEMA,
                "patch_id": patch_id,
                "expected_revision": request.payload.get("expected_revision"),
                "operations": requested_operations,
                "conflict_policy": request.payload.get("conflict_policy") or "fail_on_change",
                "validation": request.payload.get("validation") or "readback",
            }
        )
        if common["expected_revision"] is not None:
            raise ValueError(
                "AnsysEM live edits currently require object preconditions, not a global revision"
            )
        return apply_live_patch(
            resource_id=self._value(request, "resource_id"),
            release_handle=self._value(request, "release_handle"),
            context=request.target.get("_continuation_context"),
            project=self._value(request, "project", required=True),
            version=str(self._value(request, "version", required=True)),
            design=str(self._value(request, "design", required=True)),
            operations=common["operations"],
            patch_id=common["patch_id"],
        )

    def _execute_design_live_finalize(self, request, context=None):
        return finalize_live_design(
            resource_id=self._value(request, "resource_id"),
            release_handle=self._value(request, "release_handle"),
            context=request.target.get("_continuation_context"),
            project=self._value(request, "project", required=True),
            version=str(self._value(request, "version", required=True)),
            design=str(self._value(request, "design", required=True)),
            action=str(self._value(request, "action", required=True)),
            decision=request.payload.get("decision"),
        )

    def _execute_layout_export_image(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        return export_layout_image(
            project=self._value(request, "project", required=True),
            version=self._value(request, "version", required=True),
            design=self._value(request, "design"),
            port=int(request.payload.get("port", 0)),
            output=request.payload["output"],
            width=int(request.payload.get("width", 1600)),
            height=int(request.payload.get("height", 1000)),
            redact_paths=redact,
        )

    def _execute_layout_build(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        plan = request.payload.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("layout.build requires a structured plan object")
        validate_shortcut(operation, version=str(plan.get("version") or ""))
        result = execute_layout_build_plan(plan, redact_paths=redact)
        result["compiled_shortcut"] = shortcut_receipt(
            operation,
            version=str(plan["version"]),
            plan=plan,
            validation_result=result.get("assertions") or {"status": result.get("status")},
        )
        return result

    def _execute_layout_solve(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        plan = request.payload.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("layout.solve requires a structured plan object")
        validate_shortcut(operation, version=str(plan.get("version") or ""))
        result = execute_layout_solve_plan(plan, redact_paths=redact)
        result["compiled_shortcut"] = shortcut_receipt(
            operation,
            version=str(plan["version"]),
            plan=plan,
            validation_result=result.get("validation") or {"status": result.get("status")},
        )
        return result

    def _execute_model_apply(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        plan = request.payload.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("model.apply requires a structured plan object")
        plan = dict(plan)
        plan["redact_paths"] = redact
        validate_shortcut(operation, version=str(plan.get("version") or ""))
        result = execute_operation_plan(plan)
        result["compiled_shortcut"] = shortcut_receipt(
            operation,
            version=str(plan["version"]),
            plan=plan,
            validation_result=result.get("assertions") or {"status": result.get("status")},
        )
        return result

    def _execute_native_execute(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        plan = request.payload.get("plan")
        if not isinstance(plan, dict):
            raise ValueError("native.execute requires a governed native program plan")
        binding = None
        if plan.get("mode") == "live":
            from .live_patch import _authorized_session

            binding = _authorized_session(
                resource_id=request.payload.get("resource_id"),
                release_handle=request.payload.get("release_handle"),
                context=request.target.get("_continuation_context")
                or request.target.get("context"),
                project=plan["scope"]["read_paths"][0],
                version=plan["scope"]["selectors"]["version"],
                design=plan["scope"]["selectors"]["design"],
            )
        result = execute_native_program(
            plan,
            redact_paths=redact,
            binding=binding,
            admission=getattr(context, "admission", None),
        )
        if (
            request.target.get("context_id")
            and result.get("status") == "passed"
            and plan.get("mode") != "live"
            and plan["runtime"] == _NATIVE_RUNTIME
        ):
            project = (
                plan["scope"]["read_paths"][0]
                if plan["effect"] == "observe"
                else plan["scope"]["write_paths"][0]
            )
            continuation = request.target.get("_continuation_context")
            if plan["effect"] != "observe" or not continuation:
                continuation = store_context(
                    {
                        "connection_id": request.target.get("connection_id"),
                        "profile": request.target.get("profile"),
                        "project": str(Path(project).expanduser().resolve()),
                        "project_name": Path(project).stem,
                        "design": plan["scope"]["selectors"]["design"],
                        "version": plan["scope"]["selectors"]["version"],
                        "display": request.target.get("display") or os.environ.get("DISPLAY"),
                    },
                    connection_id=request.target.get("connection_id"),
                )
            result["eda_context"] = continuation
            result["continuation_context"] = continuation
            result["continuation_state"] = {
                "content_bound": True,
                "target_kind": "design",
            }
        return result

    def _execute_workspace_begin(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        return begin_workspace(
            source_project=self._value(request, "source", required=True),
            workspace=self._value(request, "workspace", required=True),
            adapter=self._value(request, "adapter", required=True),
            version=self._value(request, "version", required=True),
            design=self._value(request, "design", required=True),
            profile=self._value(request, "profile"),
            workspace_id=request.payload.get("workspace_id"),
            source_fingerprint=request.payload.get("source_fingerprint"),
            redact_paths=redact,
        )

    def _execute_workspace_status(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        workspace = self._value(request, "workspace", required=True)
        return workspace_status(workspace, redact_paths=redact)

    def _execute_workspace_reconcile(self, request, context=None):
        redact = bool(request.payload.get("redact_paths", True))
        workspace = self._value(request, "workspace", required=True)
        patch = request.payload.get("patch")
        if not isinstance(patch, dict):
            raise ValueError("workspace.reconcile requires a structured patch object")
        patch = dict(patch)
        patch["redact_paths"] = redact
        return reconcile_workspace(workspace, patch, redact_paths=redact)

    def _execute_workspace_rollback(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        workspace = self._value(request, "workspace", required=True)
        revision = request.payload.get("expected_workspace_revision")
        if not revision:
            raise ValueError(f"{operation} requires expected_workspace_revision")
        return rollback_workspace(
            workspace,
            expected_workspace_revision=revision,
            redact_paths=redact,
        )

    def _execute_workspace_abort(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        workspace = self._value(request, "workspace", required=True)
        revision = request.payload.get("expected_workspace_revision")
        if not revision:
            raise ValueError(f"{operation} requires expected_workspace_revision")
        return abort_workspace(
            workspace,
            expected_workspace_revision=revision,
            redact_paths=redact,
        )

    def _execute_workspace_promote(self, request, context=None):
        operation = request.operation
        redact = bool(request.payload.get("redact_paths", True))
        workspace = self._value(request, "workspace", required=True)
        revision = request.payload.get("expected_workspace_revision")
        if not revision:
            raise ValueError(f"{operation} requires expected_workspace_revision")
        return promote_workspace(
            workspace,
            output_project=request.payload["output"],
            expected_workspace_revision=revision,
            promotion_id=request.payload.get("promotion_id"),
            redact_paths=redact,
            retain_candidate=bool(request.payload.get("retain_candidate")),
        )

    @staticmethod
    def _vnext_manifest_cache_path() -> Path:
        return Path.home() / ".ansysem-agent" / "runtime" / "vnext-manifest-cache.json"

    def _read_vnext_manifest_cache(
        self, cache_key: str, *, ttl_seconds: float = 15.0
    ) -> dict[str, Any] | None:
        p = self._vnext_manifest_cache_path()
        if not p.is_file():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        entry = data.get(cache_key)
        if not isinstance(entry, dict):
            return None
        ts = entry.get("cached_at")
        manifest = entry.get("manifest")
        if not isinstance(ts, int | float) or not isinstance(manifest, dict):
            return None
        if (time.time() - float(ts)) > ttl_seconds:
            return None
        return manifest

    def _write_vnext_manifest_cache(self, cache_key: str, manifest: dict[str, Any]) -> None:
        p = self._vnext_manifest_cache_path()
        data: dict[str, Any] = {}
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data[cache_key] = {"cached_at": time.time(), "manifest": manifest}
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p)
        except Exception:
            pass

    def _invalidate_vnext_manifest_cache(self) -> None:
        p = self._vnext_manifest_cache_path()
        try:
            if p.is_file():
                p.unlink()
        except Exception:
            pass

    def _execute_vnext_context(self, request, context=None):
        del context

        version = ""
        try:
            inst = select_installation(request.target.get("version"))
            version = str(inst.version or "")
        except Exception:
            try:
                from .discovery import discover_installations

                found = discover_installations()
                preferred = next((x for x in found if getattr(x, "executable", None)), None)
                chosen = preferred or (found[0] if found else None)
                version = str(getattr(chosen, "version", "") or "")
            except Exception:
                version = ""

        from .popover_daemon import (
            _load_batch_unlocked,
            _write_private_json,
            queue_flock,
            staging_file_path,
        )

        display = request.target.get("display") or os.environ.get("DISPLAY")
        staging_path = staging_file_path(display=display)
        staged_batch = None
        dismissed_ids = {
            str(gid) for gid in ((request.payload or {}).get("dismissed_origin_ids") or []) if gid
        }
        with queue_flock(staging_path):
            if staging_path.is_file():
                staged_batch = _load_batch_unlocked(staging_path)
            if (
                dismissed_ids
                and isinstance(staged_batch, dict)
                and isinstance(staged_batch.get("groups"), list)
            ):
                orig_groups = staged_batch["groups"]
                kept = [g for g in orig_groups if str(g.get("group_id") or "") not in dismissed_ids]
                if len(kept) != len(orig_groups):
                    for idx, grp in enumerate(kept, start=1):
                        grp["label"] = f"#{idx}"
                    staged_batch["groups"] = kept
                    staged_batch["revision"] = int(staged_batch.get("revision") or 0) + 1
                    staged_batch["updated_at"] = datetime.now(timezone.utc).isoformat()
                    _write_private_json(staging_path, staged_batch)

        fingerprints: dict[str, str] = {}
        if isinstance(staged_batch, dict):
            for group in staged_batch.get("groups") or []:
                ws = str(group.get("workspace") or "").strip()
                cv = str(group.get("cellview") or "").strip()
                if ws and Path(ws).exists():
                    try:
                        from .project_bundle import bundle_content_sha256

                        fingerprints[f"{ws}|{cv}"] = "sha256:" + bundle_content_sha256(Path(ws))
                    except Exception:
                        pass

        active_session: dict[str, Any] = {
            "profile": request.target.get("profile"),
            "display": display,
            "version": version,
        }
        if bool((request.payload or {}).get("include_manifest")):
            ws_key = request.target.get("workspace") or ""
            cv_key = request.target.get("cellview") or ""
            cache_key = f"{display or ''}|{version}|{ws_key}|{cv_key}"
            manifest = self._read_vnext_manifest_cache(cache_key)
            if manifest is None:
                try:
                    raw_manifest = self._aedt_live_subprocess(
                        request=request,
                        req_payload={
                            "action": "manifest",
                            "workspace": (request.payload or {}).get("workspace")
                            or request.target.get("workspace"),
                            "cellview": (request.payload or {}).get("cellview")
                            or request.target.get("cellview"),
                        },
                        wait_sec=15,
                    )
                    if isinstance(raw_manifest, dict) and raw_manifest.get("ok"):
                        manifest = raw_manifest.get("design_manifest")
                        if isinstance(manifest, dict):
                            self._write_vnext_manifest_cache(cache_key, manifest)
                except Exception:
                    manifest = None
            if isinstance(manifest, dict):
                if manifest.get("project"):
                    active_session["project"] = manifest["project"]
                if manifest.get("project_path"):
                    active_session["workspace"] = manifest["project_path"]
                if manifest.get("design"):
                    active_session["design"] = manifest["design"]
                if manifest.get("cellview"):
                    active_session["cellview"] = manifest["cellview"]
                active_session["design_manifest"] = manifest

        return {
            "status": "passed",
            "version": version,
            "active_session": active_session,
            "fingerprints": fingerprints,
            "staged_batch": staged_batch,
        }

    @staticmethod
    def _vnext_patch_store_path() -> Path:
        return Path.home() / ".ansysem-agent" / "runtime" / "vnext-patches.json"

    def _load_vnext_patches(self) -> dict[str, Any]:
        p = self._vnext_patch_store_path()
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_vnext_patches(self, patches: dict[str, Any]) -> None:
        p = self._vnext_patch_store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(patches, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    def _aedt_live_subprocess(
        self,
        *,
        request,
        req_payload: dict[str, Any],
        wait_sec: int = 60,
    ) -> dict[str, Any]:
        """Run a fast synchronous inspect, live_patch, or rollback action on live AEDT gRPC."""
        inst = None
        try:
            inst = select_installation(request.target.get("version"))
        except Exception:
            found = discover_installations()
            inst = next((x for x in found if getattr(x, "executable", None)), None) or (
                found[0] if found else None
            )
        if inst is None:
            raise RuntimeError("No Ansys AEDT installation found for live gRPC action")

        version = str(getattr(inst, "version", "") or request.target.get("version") or "2026.1")
        inst_root = str(getattr(inst, "root", "") or "")
        env = dict(os.environ)
        if inst_root:
            parts = version.split(".")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                tag = parts[0][-2:] + parts[1]
                env.setdefault(f"ANSYSEM_ROOT{tag}", inst_root)
            if os.name == "posix":
                prev_ld = env.get("LD_LIBRARY_PATH", "")
                env["LD_LIBRARY_PATH"] = inst_root + (os.pathsep + prev_ld if prev_ld else "")
        if request.target.get("display"):
            env.setdefault("DISPLAY", str(request.target["display"]))

        runner = """
import contextlib, json, re, sys, time
from pathlib import Path
req_path, res_path = sys.argv[1], sys.argv[2]
req = json.loads(open(req_path, encoding="utf-8").read())
import ansys.aedt.core
from ansys.aedt.core.generic.general_methods import active_sessions
from eda_bridge_runtime.python_execution import execute_python

want_ver = req.get("version") or "2026.1"
found = None
for ver in (want_ver, "2026.1", "2025.2", "2025.1", "2027.1"):
    try:
        sess = active_sessions(version=ver)
    except Exception:
        sess = {}
    if sess:
        pid, port = next(iter(sess.items()))
        found = (ver, int(port), int(pid))
        break
if found is None:
    raise RuntimeError("No live AEDT gRPC session is available")

ver, port, pid = found
desktop = ansys.aedt.core.Desktop(
    new_desktop=False,
    version=ver,
    port=port,
    aedt_process_id=pid,
    close_on_exit=False,
)
class _InspectApi:
    def __init__(self, app, desktop, pyaedt, reason=None):
        self.app = app
        self.desktop = desktop
        self.pyaedt = pyaedt
        self.odesktop = desktop.odesktop
        self._reason = reason
    def __getattr__(self, name):
        if self.app is not None and hasattr(self.app, name):
            return getattr(self.app, name)
        extra = f" ({self._reason})" if self._reason else ""
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'{extra}")
    def __dir__(self):
        names = {"app", "desktop", "pyaedt", "odesktop"}
        if self.app is not None:
            names.update(dir(self.app))
        return sorted(names)

started = time.monotonic()
try:
    action = req.get("action") or "inspect"
    raw_projs = desktop.project_list() if callable(desktop.project_list) else desktop.project_list
    open_projs = [str(p) for p in list(raw_projs or [])]
    cv = str(req.get("cellview") or "")
    proj_name, design_name = (cv.split(":", 1) + [""])[:2] if ":" in cv else ("", "")
    want_ws = str(req.get("workspace") or "").strip()
    if not proj_name and want_ws.lower().endswith(".aedt"):
        proj_name = Path(want_ws).stem
    if proj_name and proj_name not in open_projs and action in {"inspect", "live_patch"}:
        raise RuntimeError(
            f"Project {proj_name!r} is not open in live AEDT (open projects: {open_projs}). "
            "To inspect completed copy_solve outputs, read the promoted artifact_root files "
            "(summary.json / sparams.json / .sNp) instead of eda_inspect, or open the project."
        )
    if not proj_name:
        proj_name = open_projs[0] if open_projs else ""
    if proj_name and not design_name:
        raw_designs = (
            desktop.design_list(proj_name)
            if callable(desktop.design_list)
            else desktop.design_list
        )
        designs = list(raw_designs or [])
        design_name = designs[0] if designs else ""
    app = None
    attach_reason = None
    if proj_name and design_name:
        try:
            app = ansys.aedt.core.get_pyaedt_app(proj_name, design_name)
        except Exception as exc:
            attach_reason = f"Failed to attach PyAEDT to {proj_name}:{design_name}: {exc}"
            if action in {"inspect", "live_patch"}:
                raise RuntimeError(attach_reason) from exc
    elif action in {"inspect", "live_patch"}:
        raise RuntimeError(
            f"Could not resolve open AEDT project/design "
            f"(open projects: {open_projs}, cellview: {cv!r})."
        )
    if action == "rollback":
        rb_mode = req.get("rollback_mode")
        if rb_mode == "aedt_undo":
            undone = False
            if app is not None and getattr(app, "odesign", None) is not None:
                try:
                    app.odesign.Undo()
                    undone = True
                except Exception:
                    undone = False
            if not undone:
                oproj = desktop.odesktop.SetActiveProject(proj_name)
                oproj.Undo()
            out = {
                "ok": True,
                "rolled_back": True,
                "rollback_mode": "aedt_undo",
                "project": proj_name,
                "design": design_name,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
            }
        elif rb_mode == "delete_branch":
            branch_design = req.get("branch_name") or design_name
            fallback = req.get("source_design")
            if app is not None:
                ok_del = app.delete_design(branch_design, fallback_design=fallback)
            else:
                oproj = desktop.odesktop.SetActiveProject(proj_name)
                oproj.DeleteDesign(branch_design)
                ok_del = True
            if not ok_del:
                raise RuntimeError(f"Failed to delete AEDT branch design {branch_design!r}")
            out = {
                "ok": True,
                "rolled_back": True,
                "rollback_mode": "delete_branch",
                "project": proj_name,
                "design": fallback or "",
                "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
            }
        else:
            raise RuntimeError(f"Unsupported AEDT live rollback_mode: {rb_mode!r}")
    elif action == "manifest":
        def _sweep_meta(sw):
            props = getattr(sw, "props", None)
            if not isinstance(props, dict):
                return {"name": str(getattr(sw, "name", "")), "enabled": None, "points": None}
            enabled = None
            spec_text = ""
            points = None
            inner = props.get("Properties") if isinstance(props.get("Properties"), dict) else None
            if inner is not None and "Enable" in inner:
                en = inner.get("Enable")
                en_str = str(en).strip().lower()
                enabled = en if isinstance(en, bool) else en_str in {"true", "1", "yes"}
            elif "Enabled" in props:
                en = props.get("Enabled")
                en_str = str(en).strip().lower()
                enabled = en if isinstance(en, bool) else en_str in {"true", "1", "yes"}
            sweeps_blk = props.get("Sweeps") if isinstance(props.get("Sweeps"), dict) else None
            if sweeps_blk is not None and sweeps_blk.get("Data") is not None:
                spec_text = str(sweeps_blk.get("Data") or "").strip()
            elif isinstance(props.get("Frequencies"), (list, tuple)):
                freqs = list(props.get("Frequencies") or [])
                points = len(freqs)
                if freqs:
                    spec_text = f"{freqs[0]} .. {freqs[-1]} ({points} pts)"
            elif props.get("RangeCount") is not None:
                with contextlib.suppress(Exception):
                    points = int(props.get("RangeCount"))
                spec_parts = (
                    props.get("RangeType"),
                    props.get("RangeStart"),
                    props.get("RangeEnd"),
                    props.get("RangeCount"),
                )
                spec_text = " ".join(str(x) for x in spec_parts if x is not None)
            if points is None and spec_text:
                toks = [t for t in spec_text.replace(";", " ").replace(",", " ").split() if t]
                if toks and toks[0].upper() in {"LINC", "DEC", "LOG"} and len(toks) >= 4:
                    with contextlib.suppress(Exception):
                        points = int(toks[3])
                elif toks and toks[0].upper() == "LIN" and len(toks) >= 4:
                    with contextlib.suppress(Exception):
                        def _to_hz(s):
                            pat = r"([+-]?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\s*([A-Za-z]*)"
                            m = re.fullmatch(pat, str(s).strip())
                            if not m:
                                raise ValueError(s)
                            val = float(m.group(1))
                            unit = m.group(2).lower()
                            scales = {
                                "hz": 1.0,
                                "": 1.0,
                                "khz": 1e3,
                                "mhz": 1e6,
                                "ghz": 1e9,
                                "thz": 1e12,
                            }
                            return val * scales[unit]
                        f0, f1, step = _to_hz(toks[1]), _to_hz(toks[2]), _to_hz(toks[3])
                        if step > 0 and f1 >= f0:
                            points = int(round((f1 - f0) / step)) + 1
                elif toks and toks[0].upper() not in {"LINC", "LIN", "DEC", "LOG"}:
                    points = len(toks)
            item = {"name": str(getattr(sw, "name", "")), "enabled": enabled, "points": points}
            if spec_text:
                item["spec"] = spec_text[:120]
            return item

        proj_file = ""
        if app is not None:
            proj_file = str(getattr(app, "project_file", "") or "")
            if not proj_file and getattr(app, "project_path", None) and proj_name:
                proj_file = str(Path(app.project_path) / f"{proj_name}.aedt")
        setups_out = []
        if app is not None:
            with contextlib.suppress(Exception):
                for s in (getattr(app, "setups", None) or []):
                    sws = []
                    for sw in (getattr(s, "sweeps", None) or []):
                        with contextlib.suppress(Exception):
                            sws.append(_sweep_meta(sw))
                    setups_out.append({"name": str(getattr(s, "name", "")), "sweeps": sws})
        exc_out = []
        if app is not None:
            with contextlib.suppress(Exception):
                exc_out = [str(x) for x in list(getattr(app, "excitation_names", None) or [])[:40]]
        vars_out = {}
        if app is not None:
            with contextlib.suppress(Exception):
                vm = getattr(app, "variable_manager", None)
                if vm is not None:
                    vnames = list(
                        getattr(vm, "independent_variable_names", None)
                        or getattr(vm, "variable_names", None)
                        or []
                    )
                    for vname in vnames[:40]:
                        with contextlib.suppress(Exception):
                            vars_out[str(vname)] = str(vm[vname].expression)
        out = {
            "ok": True,
            "design_manifest": {
                "open_projects": open_projs,
                "project": proj_name,
                "project_path": proj_file,
                "design": design_name,
                "cellview": f"{proj_name}:{design_name}" if proj_name and design_name else cv,
                "setups": setups_out,
                "excitation_names": exc_out,
                "variables": vars_out,
            },
            "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
        }
    else:
        source_design = design_name
        branch_name = str(req.get("branch_name") or "").strip() or None
        if action == "live_patch" and branch_name and app is not None:
            ok_dup = app.duplicate_design(branch_name, save_after_duplicate=False)
            if not ok_dup:
                raise RuntimeError(f"Failed to duplicate AEDT design as {branch_name!r}")
            design_name = branch_name
            app = ansys.aedt.core.get_pyaedt_app(proj_name, branch_name)
        api = _InspectApi(app=app, desktop=desktop, pyaedt=ansys.aedt.core, reason=attach_reason)
        src_cv = f"{proj_name}:{source_design}" if proj_name and source_design else cv
        ctx = {
            "workspace": req.get("workspace"),
            "cellview": f"{proj_name}:{design_name}" if proj_name and design_name else cv,
            "source_cellview": src_cv,
            "staged_batch": req.get("staged_batch"),
            "groups": req.get("groups") or [],
            "mode": action,
        }
        prog_res = execute_python(
            {"language": "python", "source": req["code"]},
            api,
            ctx,
            max_output_bytes=1048576,
        )
        val_res = None
        val_code = req.get("validate_code")
        if isinstance(val_code, str) and val_code.strip():
            val_res = execute_python(
                {"language": "python", "source": val_code},
                api,
                ctx,
                entrypoint="validate",
                max_output_bytes=1048576,
            )
            if val_res.get("status") != "passed":
                if action == "live_patch":
                    with contextlib.suppress(Exception):
                        if branch_name and app is not None:
                            app.delete_design(branch_name, fallback_design=source_design)
                        elif app is not None and getattr(app, "odesign", None) is not None:
                            app.odesign.Undo()
                raise RuntimeError(f"AEDT live validation failed: {val_res}")
        out = {
            "ok": True,
            "project": proj_name,
            "design": design_name,
            "source_design": source_design,
            "branch_name": branch_name,
            "cellview": ctx["cellview"],
            "program_result": prog_res,
            "validation_result": val_res,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
        }
    open(res_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
finally:
    with contextlib.suppress(Exception):
        desktop.release_desktop(close_projects=False, close_desktop=False)
"""
        payload = {"version": version, **req_payload}
        with tempfile.TemporaryDirectory(prefix="aedt-live-") as tmpdir:
            tdir = Path(tmpdir)
            req_file = tdir / "req.json"
            res_file = tdir / "res.json"
            req_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-c", runner, str(req_file), str(res_file)],
                cwd=tempfile.gettempdir(),
                env=env,
                timeout=max(5, wait_sec),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 or not res_file.is_file():
                err_tail = (proc.stderr or proc.stdout or "").strip()[-1500:]
                action_name = req_payload.get("action", "inspect")
                raise RuntimeError(f"AEDT {action_name} failed (rc={proc.returncode}): {err_tail}")
            return json.loads(res_file.read_text(encoding="utf-8"))

    def _execute_vnext_inspect(
        self,
        *,
        request,
        code: str,
        summary: str,
        patch_id: str,
        workspace: Any,
        cellview: str,
    ) -> dict[str, Any]:
        staged_batch = request.payload.get("staged_batch")
        groups = (
            list((staged_batch or {}).get("groups") or []) if isinstance(staged_batch, dict) else []
        )
        wait_sec = int(request.payload.get("wait_seconds") or 60)
        out = self._aedt_live_subprocess(
            request=request,
            req_payload={
                "action": "inspect",
                "workspace": workspace,
                "cellview": cellview,
                "staged_batch": staged_batch,
                "groups": groups,
                "code": code,
            },
            wait_sec=wait_sec,
        )
        return {
            "status": "passed",
            "state": "passed",
            "mode": "inspect",
            "patch_id": patch_id,
            "workspace": workspace,
            "cellview": out.get("cellview") or cellview,
            "diff_summary": summary,
            "rollback_mode": "none",
            "rollback_ready": False,
            "program_result": out.get("program_result"),
        }

    def _execute_vnext_live_patch(
        self,
        *,
        request,
        code: str,
        validate_code: Any,
        summary: str,
        patch_id: str,
        workspace: Any,
        cellview: str,
        branch_name: str | None,
    ) -> dict[str, Any]:
        staged_batch = request.payload.get("staged_batch")
        groups = (
            list((staged_batch or {}).get("groups") or []) if isinstance(staged_batch, dict) else []
        )
        wait_sec = int(request.payload.get("wait_seconds") or 60)
        out = self._aedt_live_subprocess(
            request=request,
            req_payload={
                "action": "live_patch",
                "workspace": workspace,
                "cellview": cellview,
                "branch_name": branch_name,
                "staged_batch": staged_batch,
                "groups": groups,
                "code": code,
                "validate_code": validate_code,
            },
            wait_sec=wait_sec,
        )
        rb_mode = "delete_branch" if branch_name else "aedt_undo"
        rb_scope = "atomic_branch" if branch_name else "single_undo_step"
        rb_warning = (
            None
            if branch_name
            else (
                "AEDT Revert invokes odesign.Undo() once (exact for single-step variable edits; "
                "for multi-step geometry edits use branch_design for atomic rollback)."
            )
        )
        patches = self._load_vnext_patches()
        patches[patch_id] = {
            "project": out.get("project") or "",
            "design": out.get("design") or "",
            "source_design": out.get("source_design") or "",
            "branch_name": out.get("branch_name"),
            "cellview": out.get("cellview") or cellview,
            "rollback_mode": rb_mode,
            "rollback_scope": rb_scope,
        }
        self._save_vnext_patches(patches)
        self._invalidate_vnext_manifest_cache()
        return {
            "status": "passed",
            "state": "passed",
            "mode": "live_patch",
            "patch_id": patch_id,
            "workspace": workspace,
            "cellview": out.get("cellview") or cellview,
            "diff_summary": summary,
            "rollback_mode": rb_mode,
            "rollback_scope": rb_scope,
            **({"rollback_warning": rb_warning} if rb_warning else {}),
            "rollback_ready": True,
            "program_result": out.get("program_result"),
            "validation_result": out.get("validation_result"),
            "elapsed_ms": out.get("elapsed_ms"),
        }

    def _execute_vnext_run(self, request, context=None):
        mode = str(request.payload.get("mode") or "")
        code = str(request.payload.get("code") or "")
        validate_code = request.payload.get("validate_code")
        summary = str(request.payload.get("summary") or request.purpose)
        patch_id = str(request.payload.get("patch_id") or f"vnext-{request.run_id[-12:]}")
        workspace = request.payload.get("workspace")
        cellview = str(request.payload.get("cellview") or "").strip()
        branch_name = str(request.payload.get("branch_name") or "").strip() or None

        if mode == "inspect":
            return self._execute_vnext_inspect(
                request=request,
                code=code,
                summary=summary,
                patch_id=patch_id,
                workspace=workspace,
                cellview=cellview,
            )

        if mode == "live_patch":
            return self._execute_vnext_live_patch(
                request=request,
                code=code,
                validate_code=validate_code,
                summary=summary,
                patch_id=patch_id,
                workspace=workspace,
                cellview=cellview,
                branch_name=branch_name,
            )

        if mode == "copy_solve":
            if not workspace:
                raise ValueError(
                    "AnsysEM copy_solve requires a workspace/project path (.aedt or .aedb)"
                )
            source = Path(str(workspace)).expanduser().resolve()
            inst = select_installation(request.target.get("version"))
            version = str(inst.version)
            is_edb = source.suffix.lower() == ".aedb"
            if is_edb:
                runtime_name = "ansys.pyedb"
                exec_mode = "offline"
                resource_kind = "edb-database"
                output_path = source.parent / f"{source.stem}_{patch_id}.aedb"
                from .native_program import _fingerprint

                src_fp = _fingerprint(source, resource_kind)
                selectors = {"version": version}
            else:
                runtime_name = "ansys.pyaedt.hfss3dlayout"
                exec_mode = "background"
                resource_kind = "aedt-project"
                output_path = source.parent / f"{source.stem}_{patch_id}.aedt"
                from .project_bundle import bundle_content_sha256

                src_fp = bundle_content_sha256(source)
                design_name = (
                    cellview.split(":", 1)[-1]
                    if ":" in cellview
                    else (cellview or _infer_aedt_design_name(source) or "HFSS3DLayout1")
                )
                selectors = {"version": version, "design": design_name}

            artifact_output = source.parent / f"{source.stem}_{patch_id}_artifacts"
            val_source = (
                str(validate_code)
                if isinstance(validate_code, str) and validate_code.strip()
                else "def validate(api, context):\n    return {'status': 'passed'}\n"
            )
            plan = {
                "schema_version": "eda.native-program/v1",
                "runtime": runtime_name,
                "mode": exec_mode,
                "effect": "mutate",
                "program": {"language": "python", "source": code},
                "scope": {
                    "resource_kind": resource_kind,
                    "selectors": selectors,
                    "read_paths": [str(source)],
                    "write_paths": [str(output_path), str(artifact_output)],
                    "artifacts": ["summary.json"],
                },
                "transaction": {
                    "strategy": "adapter_staging",
                    "source_fingerprints": {str(source): src_fp},
                    "fresh_reopen": True,
                    "promotion": "on_validation",
                },
                "validation": {
                    "program": {"language": "python", "source": val_source},
                    "required_artifacts": ["summary.json"],
                },
                "limits": {
                    "timeout_seconds": max(
                        30,
                        min(
                            86400,
                            int(request.payload.get("max_runtime_seconds") or 3600),
                        ),
                    ),
                    "stall_timeout_seconds": (
                        900
                        if request.payload.get("stall_timeout_seconds") is None
                        else max(0, min(86400, int(request.payload["stall_timeout_seconds"])))
                    ),
                    "max_output_bytes": 1048576,
                },
            }
            result = execute_native_program(
                plan,
                redact_paths=False,
                admission=context.admission if context is not None else None,
            )
            promoted_art = str(result.get("artifact_root") or artifact_output)
            return {
                "status": "passed",
                "state": "passed",
                "patch_id": patch_id,
                "workspace": str(output_path),
                "output_workspace": str(output_path),
                "artifact_root": promoted_art,
                "diff_summary": summary,
                "rollback_mode": "none",
                "rollback_ready": False,
                "program_result": result.get("program_result"),
                "validation_result": result.get("validation_result"),
                "metrics": (result.get("validation_result") or {}).get("metrics")
                or (result.get("program_result") or {}).get("metrics"),
                "evidence_paths": [str(output_path), promoted_art],
            }

        raise ValueError(f"Unsupported AnsysEM vnext.run mode: {mode!r}")

    def _execute_vnext_rollback(self, request, context=None):
        del context
        patch_id = str(request.payload.get("patch_id") or "").strip()
        patches = self._load_vnext_patches()
        record = patches.get(patch_id)
        if not record:
            pid_label = patch_id or request.payload.get("job_id")
            raise ValueError(f"AnsysEM patch {pid_label!r} has no recorded live rollback state.")
        out = self._aedt_live_subprocess(
            request=request,
            req_payload={
                "action": "rollback",
                "rollback_mode": record["rollback_mode"],
                "cellview": record.get("cellview") or "",
                "branch_name": record.get("branch_name"),
                "source_design": record.get("source_design") or "",
            },
            wait_sec=60,
        )
        patches.pop(patch_id, None)
        self._save_vnext_patches(patches)
        self._invalidate_vnext_manifest_cache()
        return {
            "status": "passed",
            "rolled_back": bool(out.get("rolled_back", True)),
            "patch_id": patch_id,
            "rollback_mode": out.get("rollback_mode") or record["rollback_mode"],
            "elapsed_ms": out.get("elapsed_ms", 0.0),
        }

    def _execute_vnext_job_status(self, request, context=None):
        del context
        imports = _runtime_imports()
        store = imports["JobStore"](default_jobs_path())
        store.recover_orphans()
        job_id = str(request.payload["job_id"])
        job = store.get(job_id)
        latest_progress = None
        for ev in reversed(store.events(job_id)):
            detail = ev.get("detail") or {}
            if detail.get("event") == "job.progress" and isinstance(detail.get("progress"), dict):
                latest_progress = detail["progress"]
                break
        elapsed_seconds = None
        try:
            started_dt = datetime.fromisoformat(str(job["created_at"]))
            end_dt = (
                datetime.fromisoformat(str(job["updated_at"]))
                if job["state"] in {"passed", "failed", "cancelled", "uncertain", "orphaned"}
                else datetime.now(timezone.utc)
            )
            elapsed_seconds = round(max(0.0, (end_dt - started_dt).total_seconds()), 1)
        except Exception:
            elapsed_seconds = None
        result_envelope = job.get("result") or {}
        inner_data = ((result_envelope.get("result") or {}).get("data")) or {}
        if isinstance(inner_data.get("bridge"), dict):
            inner_data = inner_data["bridge"]
        return {
            "status": "passed",
            "job_id": job["job_id"],
            "state": job["state"],
            "diff_summary": inner_data.get("diff_summary"),
            "progress": latest_progress,
            "elapsed_seconds": elapsed_seconds,
            "metrics": inner_data.get("metrics"),
            "artifacts": (result_envelope.get("result") or {}).get("artifacts", []),
            "evidence_paths": inner_data.get("evidence_paths") or [],
            **(
                {"output_workspace": inner_data["output_workspace"]}
                if inner_data.get("output_workspace")
                else {}
            ),
            **(
                {"artifact_root": inner_data["artifact_root"]}
                if inner_data.get("artifact_root")
                else {}
            ),
            "program_result": inner_data.get("program_result"),
            "validation_result": inner_data.get("validation_result"),
            "rollback_mode": inner_data.get("rollback_mode", "none"),
            "rollback_ready": bool(inner_data.get("rollback_ready", False)),
            "error": result_envelope.get("error"),
        }


def build_runtime(ledger_path: str | Path):
    imports = _runtime_imports()
    Adapter = imports["Adapter"]

    class AnsysAdapter(_AnsysAdapterBase, Adapter):
        pass

    runtime = imports["Runtime"](imports["ExecutionLedger"](ledger_path))
    runtime.register("ansys-electronics-desktop", AnsysAdapter())
    return runtime


class DurableAnsysService(DurableService):
    def __init__(self, jobs_path, ledger_path, *, profile_id=None):
        self.profile_id = profile_id
        super().__init__(
            jobs_path,
            ledger_path,
            runtime_factory=build_runtime,
            worker_command=self._worker_command,
        )

    def _worker_command(self, request, job_id):
        command = [sys.executable, "-m", "ansysem_agent_bridge.cli"]
        if request.target.get("profile"):
            command.extend(["--profile", str(request.target["profile"])])
        return command + [
            "runtime",
            "worker",
            "--jobs",
            str(self.jobs_path),
            "--ledger",
            str(self.ledger_path),
            "--job-id",
            job_id,
        ]

    def prepare_request(self, request):
        if request.target.get("eda") != "ansys-electronics-desktop":
            raise ValueError("request target is not Ansys Electronics Desktop")
        return self._with_default_profile(self._resolve_context(request))

    def should_detach(self, request):
        if request.operation == "vnext.run" and str((request.payload or {}).get("mode") or "") in {
            "inspect",
            "live_patch",
        }:
            return False
        return not (
            request.operation
            in {
                "runtime.capabilities",
                "runtime.run_receipt",
                "design.live_patch",
                "design.live_finalize",
                "vnext.context",
                "vnext.inspect",
                "vnext.rollback",
                "vnext.job_status",
            }
            or request.operation.startswith(("docs.", "experience."))
        )

    def _with_default_profile(self, request):
        if not self.profile_id or request.target.get("profile"):
            return request
        from eda_bridge_runtime import RequestEnvelope

        data = request.to_dict()
        data["target"] = {**request.target, "profile": self.profile_id}
        return RequestEnvelope.from_dict(data)

    @staticmethod
    def _resolve_context(request):
        token = request.target.get("context")
        if not token:
            return request
        from eda_bridge_runtime import EDAContext, RequestEnvelope

        context = EDAContext.decode(str(token))
        if context.eda != "ansys-electronics-desktop":
            raise ValueError("EDA context does not belong to Ansys Electronics Desktop")
        context_id = str(context.locator.get("context_id") or "")
        if not context_id or any(
            char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
            for char in context_id
        ):
            raise ValueError("invalid AnsysEM context id")
        path = agent_home() / "runtime" / "contexts" / f"{context_id}.json"
        if not path.is_file():
            raise ValueError("AnsysEM context is unavailable on this host")
        import json

        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("generation") != context.generation:
            raise ValueError("AnsysEM context is stale; copy it again from AEDT")
        record_target = record.get("target")
        if not isinstance(record_target, dict):
            raise ValueError("AnsysEM context target record is invalid")
        for field in _CONTEXT_IDENTITY_FIELDS:
            supplied = request.target.get(field)
            recorded = record_target.get(field)
            if supplied is not None and recorded is not None and supplied != recorded:
                raise ValueError(f"Explicit {field} conflicts with the AnsysEM context")
        data = request.to_dict()
        data["target"] = {
            **record_target,
            **{key: value for key, value in request.target.items() if key != "context"},
            "eda": "ansys-electronics-desktop",
            "context_id": context_id,
            "_continuation_context": str(token),
        }
        if (
            request.operation == "native.execute"
            and request.payload.get("plan", {}).get("mode") != "live"
        ):
            bound_target, binding = _verified_content_binding(record)
            payload = dict(data["payload"])
            payload["plan"] = _materialize_context_native_plan(
                payload.get("plan"), target=bound_target, binding=binding
            )
            data["payload"] = payload
        return RequestEnvelope.from_dict(data)


def serve(
    jobs_path: str | Path,
    ledger_path: str | Path,
    input_stream,
    output_stream,
    *,
    profile_id: str | None = None,
) -> None:
    # Upgrade the remembered, owned UI entries before serving new requests. Never
    # launch AEDT or guess a different PersonalLib from a transport connection.
    from .context_addin import reconcile_configured

    try:
        reconcile_configured(profile_id)
    except (OSError, RuntimeError, ValueError, ImportError) as exc:
        import sys

        print(f"Context Add-in needs repair: {exc}", file=sys.stderr)
    imports = _runtime_imports()
    service = DurableAnsysService(jobs_path, ledger_path, profile_id=profile_id)
    imports["serve_json_lines"](input_stream, output_stream, service.handle)


def run_worker(jobs_path: str | Path, ledger_path: str | Path, job_id: str):
    imports = _runtime_imports()
    store = imports["JobStore"](jobs_path)
    runtime = build_runtime(ledger_path)
    return imports["run_job_worker"](store, job_id, runtime.execute)
