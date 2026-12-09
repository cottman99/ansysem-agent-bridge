from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from . import __version__
from .config import agent_home, load_config, remove_profile, upsert_instance, upsert_profile
from .config import avoid_home_cwd_for_pyaedt as _avoid_home_cwd_for_pyaedt
from .discovery import _instance_id, discover_installations, select_installation
from .docs_backend import docs_status, get_doc, query_docs
from .profiles import ensure_profile_process, parse_assignment, profile_status
from .skill_installer import install_skills, skill_status, uninstall_skills


def _emit(payload: Any, *, pretty: bool) -> None:
    print(
        json.dumps(
            payload, ensure_ascii=False, indent=2 if pretty else None, sort_keys=pretty, default=str
        )
    )


def _docs_root(explicit: str | None, instance: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    configured = os.environ.get("ANSYSEM_DOC_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    installation = select_installation(instance)
    if installation.docs_root:
        return Path(installation.docs_root).expanduser().resolve()
    from .docs_ingest import discover_docs_root

    discovered = discover_docs_root(installation.root)
    if discovered:
        return discovered
    raise ValueError(
        "No documentation root configured; pass --docs-root or run setup with --docs-root."
    )


def _setup(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.aedt_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"AEDT root does not exist: {root}")
    version = args.version
    instance_id = args.instance_id or _instance_id(root, version)
    executable_candidates = (
        root / "Win64" / "ansysedt.exe",
        root / "Linux64" / "ansysedt",
        root / "ansysedt.exe",
        root / "ansysedt",
    )
    executable = next((item for item in executable_candidates if item.is_file()), None)
    record = {
        "instance_id": instance_id,
        "root": str(root),
        "version": version,
        "executable": str(executable) if executable else None,
        "docs_root": str(Path(args.docs_root).expanduser().resolve()) if args.docs_root else None,
    }
    from .docs_ingest import discover_docs_root, ensure_docs

    docs_root = Path(record["docs_root"]) if record["docs_root"] else discover_docs_root(root)
    docs = ensure_docs(docs_root, version=version) if docs_root else {"status": "source_missing"}
    if docs_root:
        record["docs_root"] = str(docs_root)
    config = upsert_instance(record, make_default=not args.no_default)
    skills = {"status": "skipped"}
    if not args.skip_skill:
        skills = install_skills("bridge", target=args.skill_target, force=args.force_skill)
    addin = {"status": "skipped"}
    if not args.skip_context_addin:
        from .context_addin import install

        addin = install(
            args.personal_lib,
            version=version if args.port or args.process_id else None,
            port=args.port,
            process_id=args.process_id,
            profile_id=args.profile,
            aedt_root=root,
        )
    return {
        "status": "ready"
        if skills.get("status") in {"ready", "skipped"} and addin["status"] in {"ready", "skipped"}
        else "attention_required",
        "instance": record,
        "skills": skills,
        "config": config,
        "docs": docs,
        "context_addin": addin,
    }


def _doctor(profile: str | None = None) -> dict[str, Any]:
    from .context_addin import configured_status

    records = [item.to_dict() for item in discover_installations()]
    runtime_profile: dict[str, Any] | None = None
    selected_profile = profile or load_config().get("default_profile")
    if selected_profile:
        runtime_profile = profile_status(selected_profile)
    addin = configured_status(selected_profile)
    return {
        "status": "ready"
        if records
        and (runtime_profile is None or runtime_profile["status"] == "ready")
        and addin["status"] == "ready"
        else "attention_required",
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "display": os.environ.get("DISPLAY"),
        "agent_home": str(agent_home()),
        "config_present": bool(load_config().get("instances")),
        "pyaedt_available": importlib.util.find_spec("ansys.aedt.core") is not None,
        "pyedb_available": importlib.util.find_spec("pyedb") is not None,
        "instances": records,
        "runtime_profile": runtime_profile,
        "skills": skill_status("all"),
        "context_addin": addin,
    }


def _profile_record(args: argparse.Namespace) -> dict[str, Any]:
    environment = dict(parse_assignment(item) for item in args.env)
    prepend_environment = dict(parse_assignment(item) for item in args.prepend_env)
    return {
        "profile_id": args.profile_id,
        "python_executable": str(Path(os.path.abspath(Path(args.python).expanduser()))),
        "display": args.display,
        "environment": environment,
        "prepend_environment": prepend_environment,
        "python_paths": [str(Path(item).expanduser().resolve()) for item in args.python_path],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ansysem-agent", description="Local-first Ansys Electronics Desktop Agent Bridge."
    )
    parser.add_argument("--version", action="version", version=f"ansysem-agent {__version__}")
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--profile")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor")
    doctor.add_argument("--repair", action="store_true")
    doctor.add_argument("--personal-lib", type=Path)
    doctor.add_argument("--aedt-root", type=Path)
    doctor.add_argument("--version")
    doctor.add_argument("--port", type=int)
    doctor.add_argument("--process-id", type=int)

    setup = commands.add_parser("setup")
    setup.add_argument("--aedt-root", required=True)
    setup.add_argument("--version")
    setup.add_argument("--instance-id")
    setup.add_argument("--docs-root")
    setup.add_argument("--no-default", action="store_true")
    setup.add_argument("--skip-skill", action="store_true")
    setup.add_argument("--skill-target", choices=("codex", "agents"), default="codex")
    setup.add_argument("--force-skill", action="store_true")
    setup.add_argument("--skip-context-addin", action="store_true")
    setup.add_argument("--personal-lib", type=Path)
    setup.add_argument("--port", type=int)
    setup.add_argument("--process-id", type=int)

    instances = commands.add_parser("instances")
    instances.add_argument("action", choices=("list",))

    profiles = commands.add_parser("profiles")
    profile_sub = profiles.add_subparsers(dest="profile_command", required=True)
    profile_sub.add_parser("list")
    profile_show = profile_sub.add_parser("show")
    profile_show.add_argument("profile_id", nargs="?")
    profile_set = profile_sub.add_parser("set")
    profile_set.add_argument("--profile-id", required=True)
    profile_set.add_argument("--python", required=True)
    profile_set.add_argument("--display")
    profile_set.add_argument("--env", action="append", default=[])
    profile_set.add_argument("--prepend-env", action="append", default=[])
    profile_set.add_argument("--python-path", action="append", default=[])
    profile_set.add_argument("--no-default", action="store_true")
    profile_remove = profile_sub.add_parser("remove")
    profile_remove.add_argument("profile_id")

    docs = commands.add_parser("docs")
    docs_sub = docs.add_subparsers(dest="docs_command", required=True)
    symbol = docs_sub.add_parser("symbol")
    symbol.add_argument("query")
    symbol.add_argument("--sdk", choices=["pyaedt", "pyedb"], default="pyaedt")
    symbol.add_argument("--limit", type=int, default=6)
    docs_status_parser = docs_sub.add_parser("status")
    docs_status_parser.add_argument("--docs-root")
    docs_status_parser.add_argument("--instance")
    docs_ensure = docs_sub.add_parser("ensure")
    docs_ensure.add_argument("--docs-root")
    docs_ensure.add_argument("--instance")
    query = docs_sub.add_parser("query")
    query.add_argument("query")
    query.add_argument("--docs-root")
    query.add_argument("--instance")
    query.add_argument("--module")
    query.add_argument("--limit", type=int, default=6)
    get = docs_sub.add_parser("get")
    get.add_argument("source_ref")
    get.add_argument("--docs-root")
    get.add_argument("--instance")
    get.add_argument("--focus")
    get.add_argument("--max-chars", type=int, default=4000)

    skill = commands.add_parser("skill")
    skill_sub = skill.add_subparsers(dest="skill_command", required=True)
    for action in ("status", "install", "uninstall"):
        item = skill_sub.add_parser(action)
        item.add_argument("selection", nargs="?", choices=("all", "bridge", "docs"), default="all")
        item.add_argument("--target", choices=("codex", "agents"), default="codex")
        item.add_argument("--root", type=Path)
        if action == "install":
            item.add_argument("--force", action="store_true")

    runtime = commands.add_parser(
        "runtime", help="Serve Protocol v2 AnsysEM operations over local or SSH stdio."
    )
    runtime_sub = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_execute = runtime_sub.add_parser("execute")
    runtime_execute.add_argument("--request", type=Path, required=True)
    runtime_execute.add_argument("--jobs", type=Path)
    runtime_execute.add_argument("--ledger", type=Path)
    runtime_serve = runtime_sub.add_parser("serve")
    runtime_serve.add_argument("--jobs", type=Path)
    runtime_serve.add_argument("--ledger", type=Path)
    runtime_status_parser = runtime_sub.add_parser("job-status")
    runtime_status_parser.add_argument("--jobs", type=Path)
    runtime_status_parser.add_argument("--job-id", required=True)
    runtime_events = runtime_sub.add_parser("job-events")
    runtime_events.add_argument("--jobs", type=Path)
    runtime_events.add_argument("--job-id", required=True)
    runtime_events.add_argument("--after-cursor", type=int, default=0)
    runtime_worker = runtime_sub.add_parser("worker", help=argparse.SUPPRESS)
    runtime_worker.add_argument("--jobs", type=Path, required=True)
    runtime_worker.add_argument("--ledger", type=Path, required=False)
    runtime_worker.add_argument("--job-id", required=True)

    context_addin = commands.add_parser("context-addin")
    context_addin_sub = context_addin.add_subparsers(dest="context_addin_command", required=True)
    for action in ("install", "status", "uninstall"):
        item = context_addin_sub.add_parser(action)
        item.add_argument("--personal-lib", type=Path)
        if action == "install":
            item.add_argument("--aedt-root", type=Path)
            item.add_argument("--version")
            item.add_argument("--port", type=int)
            item.add_argument("--process-id", type=int)
        elif action == "uninstall":
            item.add_argument("--version")
            item.add_argument("--port", type=int)
            item.add_argument("--process-id", type=int)
    context_refresh = context_addin_sub.add_parser("refresh")
    context_refresh.add_argument("--version", required=True)
    context_refresh.add_argument("--port", required=True, type=int)
    context_refresh.add_argument("--process-id", required=True, type=int)
    return parser


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "context-addin":
        personal_lib = (
            args.personal_lib.expanduser().resolve()
            if getattr(args, "personal_lib", None)
            else None
        )
        aedt_root = (
            args.aedt_root.expanduser().resolve() if getattr(args, "aedt_root", None) else None
        )
        _avoid_home_cwd_for_pyaedt()
        from .context_addin import install, refresh, status, uninstall

        if args.context_addin_command == "install":
            return install(
                personal_lib,
                version=args.version,
                port=args.port,
                process_id=args.process_id,
                profile_id=args.profile,
                aedt_root=aedt_root,
            )
        if args.context_addin_command == "status":
            return status(personal_lib)
        if args.context_addin_command == "refresh":
            return refresh(version=args.version, port=args.port, process_id=args.process_id)
        return uninstall(
            personal_lib,
            version=args.version,
            port=args.port,
            process_id=args.process_id,
        )

    if args.command == "runtime":
        from .runtime_adapter import (
            DurableAnsysService,
            RequestV2,
            V2JobStore,
            default_jobs_path,
            default_ledger_path,
            run_worker,
            serve,
        )

        jobs_path = (args.jobs or default_jobs_path()).expanduser().resolve()
        raw_ledger = getattr(args, "ledger", None) or default_ledger_path()
        ledger_path = raw_ledger.expanduser().resolve()
        request_path = (
            args.request.expanduser().resolve() if getattr(args, "request", None) else None
        )
        if args.runtime_command in {"serve", "worker", "execute"}:
            _avoid_home_cwd_for_pyaedt()
        if args.runtime_command == "execute":
            assert request_path is not None
            envelope = RequestV2.from_dict(json.loads(request_path.read_text(encoding="utf-8")))
            service = DurableAnsysService(jobs_path, ledger_path, profile_id=args.profile)
            return service.handle(envelope).to_dict()
        if args.runtime_command == "serve":
            # main() redirects vendor chatter to stderr to protect the normal
            # one-document CLI contract. The framed Runtime protocol must keep
            # its dedicated real stdio channel instead of inheriting that redirect.
            serve(
                jobs_path,
                ledger_path,
                sys.__stdin__,
                sys.__stdout__,
                profile_id=args.profile,
            )
            return {"status": "ready", "state": "stopped"}
        if args.runtime_command == "worker":
            return run_worker(jobs_path, ledger_path, args.job_id).to_dict()
        store = V2JobStore(jobs_path)
        if args.runtime_command == "job-status":
            store.recover_orphans()
            return {"status": "ready", "job": store.get(args.job_id)}
        return {
            "status": "ready",
            "job_id": args.job_id,
            "events": store.events(args.job_id, args.after_cursor),
        }

    if args.command == "doctor":
        personal_lib = args.personal_lib.expanduser().resolve() if args.personal_lib else None
        aedt_root = args.aedt_root.expanduser().resolve() if args.aedt_root else None
        _avoid_home_cwd_for_pyaedt()
        if args.repair:
            from .context_addin import install, reconcile_configured

            if (
                personal_lib
                or aedt_root
                or args.port
                or args.process_id
                or not load_config().get("context_addins")
            ):
                install(
                    personal_lib,
                    version=args.version,
                    port=args.port,
                    process_id=args.process_id,
                    profile_id=args.profile,
                    aedt_root=aedt_root,
                )
            else:
                reconcile_configured(args.profile)
        return _doctor(args.profile)

    if args.command == "setup":
        return _setup(args)

    if args.command == "instances":
        return {
            "status": "ready",
            "instances": [item.to_dict() for item in discover_installations()],
        }

    if args.command == "profiles":
        if args.profile_command == "list":
            config = load_config()
            return {
                "status": "ready",
                "default_profile": config.get("default_profile"),
                "profiles": config.get("profiles", []),
            }
        if args.profile_command == "show":
            return profile_status(args.profile_id)
        if args.profile_command == "set":
            record = _profile_record(args)
            config = upsert_profile(record, make_default=not args.no_default)
            return {
                "status": "ready",
                "profile": record,
                "default_profile": config.get("default_profile"),
            }
        config = remove_profile(args.profile_id)
        return {
            "status": "removed",
            "profile_id": args.profile_id,
            "default_profile": config.get("default_profile"),
        }

    if args.command == "docs":
        if args.docs_command == "symbol":
            from .sdk_docs import describe

            return describe(args.query, sdk=args.sdk, limit=args.limit)
        root = _docs_root(args.docs_root, args.instance)
        if args.docs_command == "ensure":
            from .docs_ingest import ensure_docs

            return ensure_docs(root)
        if args.docs_command == "status":
            return docs_status(root)
        if args.docs_command == "query":
            return query_docs(root, args.query, module=args.module, limit=args.limit)
        return get_doc(root, args.source_ref, focus=args.focus, max_chars=args.max_chars)

    if args.command == "skill":
        if args.skill_command == "status":
            return skill_status(args.selection, target=args.target, root=args.root)
        if args.skill_command == "install":
            return install_skills(
                args.selection, target=args.target, root=args.root, force=args.force
            )
        return uninstall_skills(args.selection, target=args.target, root=args.root)

    raise ValueError(f"Unsupported command: {args.command}")


def _exit_code(payload: dict[str, Any]) -> int:
    return (
        0
        if payload.get("status")
        in {"ready", "passed", "completed", "accepted", "preserved", "removed"}
        or payload.get("ok") is True
        else 1
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    effective_argv = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(effective_argv)
    try:
        # Keep the public stdout contract to exactly one JSON document. Vendor
        # packages may print during import or execution; those diagnostics belong
        # on stderr and must not force callers to scrape a mixed stream.
        with redirect_stdout(sys.stderr):
            selected_profile = args.profile
            needs_profile = (
                args.command == "runtime"
                and args.runtime_command in {"worker", "serve"}
                and bool(selected_profile)
                or args.command == "context-addin"
                and args.context_addin_command in {"install", "uninstall", "refresh"}
                and bool(selected_profile or load_config().get("default_profile"))
                or args.command == "setup"
                and not args.skip_context_addin
                and bool(selected_profile or load_config().get("default_profile"))
                or args.command == "doctor"
                and args.repair
                and bool(selected_profile or load_config().get("default_profile"))
            )
            if needs_profile:
                ensure_profile_process(selected_profile, effective_argv)
            payload = dispatch(args)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        payload = {
            "status": "error",
            "error": {"type": exc.__class__.__name__, "message": str(exc)},
            "safe_next_actions": [
                "Run ansysem-agent doctor and resolve the reported identity or capability "
                "prerequisite."
            ],
        }
    _emit(payload, pretty=args.pretty)
    return _exit_code(payload)


if __name__ == "__main__":
    raise SystemExit(main())
