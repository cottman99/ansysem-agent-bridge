"""Install and reconcile the single Copy for AI AEDT Automation action and right-click menus."""
# ruff: noqa: E501

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import shutil
import sys
import uuid
import xml.etree.ElementTree as ET
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import avoid_home_cwd_for_pyaedt as _avoid_home_cwd_for_pyaedt

PANEL = "Panel_PyAEDT_Installer"
LEGACY_PANEL = "Panel_EDA_Agent"
LEGACY_SHARED_PANEL = "Panel_PyAEDT_Extensions"

TOOL_LABEL = "Copy for AI"
TOOL_DIRECTORY = "CopyAgentContext"
TOOLS = {
    TOOL_LABEL: "copy_agent_context.py",
}
TOOL_DIRECTORIES = {
    TOOL_LABEL: TOOL_DIRECTORY,
}
LEGACY_DIRECTORIES = (
    "StageSelectionforAgent",
    "StageAgentSelection",
    "Stage Selection for Agent",
    "UseCurrentDesignwithAgent",
    "UseCurrentDesign",
    "Use Current Design with Agent",
    "AgentConnectionStatus",
    "Agent Connection Status",
    "Copy Agent Context",
    "Copy for AI",
    "EDA Agent Menus",
)
LEGACY_BUTTON_NAMES = (
    "Stage Selection for Agent",
    "StageSelectionforAgent",
    "StageAgentSelection",
    "Use Current Design with Agent",
    "UseCurrentDesignwithAgent",
    "UseCurrentDesign",
    "Agent Connection Status",
    "AgentConnectionStatus",
    "Copy Agent Context",
    "CopyAgentContext",
    TOOL_LABEL,
)
MANIFEST = ".ansysem-agent-context.json"
OWNED_DIRECTORIES = (TOOL_DIRECTORY,)
_EXPECTED_ROOT_PY = frozenset({"run_pyaedt_toolkit_script.py"})
_EXPECTED_LIB_PY = frozenset({"copy_agent_context.py", "native_selection.py"})


def _configured_personal_lib(profile_id: str | None = None) -> Path:
    from .config import load_config

    config = load_config()
    profile_id = profile_id or config.get("default_profile")
    roots = {
        Path(record["personal_lib"]).expanduser().resolve()
        for record in config.get("context_addins", [])
        if not profile_id or record.get("profile") in (None, profile_id)
    }
    if len(roots) == 1:
        return roots.pop()
    raise ValueError(
        "Select the actual AEDT PersonalLib with --personal-lib, or provide "
        "--version, --port and --process-id from the exact live session."
    )


def _runtime_version() -> str:
    try:
        return importlib.metadata.version("eda-bridge-runtime")
    except importlib.metadata.PackageNotFoundError:
        try:
            import eda_bridge_runtime

            return str(getattr(eda_bridge_runtime, "__version__", "dev"))
        except ImportError:
            return "unknown"


def _signature() -> dict[str, Any]:
    from . import __version__

    sources = [
        Path(__file__),
        Path(__file__).with_name("aedt_context_tool.py"),
        Path(__file__).with_name("clipboard_owner.py"),
        Path(__file__).with_name("profiles.py"),
        Path(__file__).with_name("context_menu.py"),
    ]
    sources.extend(sorted(_assets_root().glob("*.py")))
    return {
        "bridge_version": __version__,
        "runtime_version": _runtime_version(),
        "python": os.path.abspath(sys.executable),
        "source_sha256": hashlib.sha256(b"".join(p.read_bytes() for p in sources)).hexdigest(),
    }


def _backup(root: Path) -> Path:
    from .config import agent_home

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    destination = agent_home(ensure=True) / "addin-backups" / stamp
    destination.mkdir(parents=True)
    project = root / "Toolkits" / "Project"
    for name in ("TabConfig.xml", MANIFEST, *OWNED_DIRECTORIES, *LEGACY_DIRECTORIES):
        path = project / name
        if path.is_dir():
            shutil.copytree(path, destination / name)
        elif path.is_file():
            shutil.copy2(path, destination / name)
    return destination


def _remember(root: Path, profile_id: str | None) -> None:
    from .config import load_config, save_config

    config = load_config()
    records = [r for r in config.get("context_addins", []) if r["personal_lib"] != str(root)]
    records.append(
        {"personal_lib": str(root), "profile": profile_id or config.get("default_profile")}
    )
    config["context_addins"] = records
    save_config(config)


def _connect_desktop(*, version: str, port: int, process_id: int):
    _avoid_home_cwd_for_pyaedt()
    import ansys.aedt.core

    return ansys.aedt.core.Desktop(
        new_desktop=False,
        version=version,
        port=port,
        aedt_process_id=process_id,
        close_on_exit=False,
    )


def _live_personal_lib(desktop: Any) -> Path:
    value = getattr(desktop, "personallib", None)
    if not value:
        raise RuntimeError("The live AEDT session did not report its PersonalLib path")
    return Path(value).expanduser().resolve()


def _assets_root() -> Path:
    return Path(__file__).parent / "aedt_addin_assets"


def _release_desktop(desktop: Any) -> None:
    if desktop is None:
        return
    release = getattr(desktop, "release_desktop", None)
    if callable(release):
        with suppress(Exception):
            release(close_projects=False, close_on_exit=False)


def _fast_copy_launcher_source(*, bridge_python: str) -> str:
    """Direct IronPython Copy for AI launcher (~15-50 ms, zero PyAEDT import, zero popups)."""
    return (
        "# Fast Copy for AI launcher. Runs directly inside AEDT IronPython:\n"
        "# zero PyAEDT import, zero gRPC reconnect, zero modal popups.\n"
        "import json\n"
        "import os\n"
        "import sys\n"
        "import tempfile\n"
        "import time\n"
        "\n"
        "_BRIDGE_PYTHON = " + repr(bridge_python) + "\n"
        "_WAIT_TIMEOUT_SEC = 5.0\n"
        "\n"
        "def _read_text(path):\n"
        "    try:\n"
        "        with open(path, 'rb') as fh:\n"
        "            return fh.read().decode('utf-8', 'replace').strip()\n"
        "    except Exception:\n"
        "        return ''\n"
        "\n"
        "def _remove_quiet(path):\n"
        "    if not path:\n"
        "        return\n"
        "    try:\n"
        "        if os.path.exists(path):\n"
        "            os.remove(path)\n"
        "    except Exception:\n"
        "        pass\n"
        "\n"
        "def _quote_dotnet_args(args):\n"
        "    parts = []\n"
        "    for arg in args:\n"
        "        need_quote = (not arg) or (' ' in arg) or ('\\t' in arg) or ('\"' in arg)\n"
        "        if not need_quote:\n"
        "            parts.append(arg)\n"
        "            continue\n"
        "        buf = ['\"']\n"
        "        bs = 0\n"
        "        for ch in arg:\n"
        "            if ch == '\\\\':\n"
        "                bs += 1\n"
        "            elif ch == '\"':\n"
        "                buf.append('\\\\' * (bs * 2 + 1))\n"
        "                buf.append('\"')\n"
        "                bs = 0\n"
        "            else:\n"
        "                if bs:\n"
        "                    buf.append('\\\\' * bs)\n"
        "                    bs = 0\n"
        "                buf.append(ch)\n"
        "        if bs:\n"
        "            buf.append('\\\\' * (bs * 2))\n"
        "        buf.append('\"')\n"
        "        parts.append(''.join(buf))\n"
        "    return ' '.join(parts)\n"
        "\n"
        "def _run_child_dotnet(cmd):\n"
        "    from System.Diagnostics import Process, ProcessStartInfo\n"
        "    from System.Text import Encoding\n"
        "    psi = ProcessStartInfo(cmd[0], _quote_dotnet_args(cmd[1:]))\n"
        "    psi.UseShellExecute = False\n"
        "    psi.CreateNoWindow = True\n"
        "    psi.RedirectStandardOutput = True\n"
        "    psi.RedirectStandardError = True\n"
        "    psi.StandardOutputEncoding = Encoding.UTF8\n"
        "    psi.StandardErrorEncoding = Encoding.UTF8\n"
        "    if os.name == 'posix':\n"
        "        psi.WorkingDirectory = tempfile.gettempdir()\n"
        "        try:\n"
        "            psi.EnvironmentVariables['ANSYSEM_CONTEXT_BOOTSTRAPPED'] = '1'\n"
        "        except Exception:\n"
        "            pass\n"
        "        for key in ('LD_LIBRARY_PATH', 'TCL_LIBRARY', 'TK_LIBRARY', 'TKPATH'):\n"
        "            try:\n"
        "                if psi.EnvironmentVariables.ContainsKey(key):\n"
        "                    psi.EnvironmentVariables.Remove(key)\n"
        "            except Exception:\n"
        "                pass\n"
        "    out_lines = []\n"
        "    err_lines = []\n"
        "    proc = Process()\n"
        "    proc.StartInfo = psi\n"
        "    def _on_out(_sender, ev):\n"
        "        try:\n"
        "            if ev.Data is not None:\n"
        "                out_lines.append(ev.Data)\n"
        "        except Exception:\n"
        "            pass\n"
        "    def _on_err(_sender, ev):\n"
        "        try:\n"
        "            if ev.Data is not None:\n"
        "                err_lines.append(ev.Data)\n"
        "        except Exception:\n"
        "            pass\n"
        "    proc.OutputDataReceived += _on_out\n"
        "    proc.ErrorDataReceived += _on_err\n"
        "    try:\n"
        "        proc.Start()\n"
        "        proc.BeginOutputReadLine()\n"
        "        proc.BeginErrorReadLine()\n"
        "        if not proc.WaitForExit(int(_WAIT_TIMEOUT_SEC * 1000)):\n"
        "            try:\n"
        "                proc.Kill()\n"
        "            except Exception:\n"
        "                pass\n"
        "            try:\n"
        "                proc.WaitForExit(1000)\n"
        "            except Exception:\n"
        "                pass\n"
        "            return None, '', ''\n"
        "        proc.WaitForExit()\n"
        "        return int(proc.ExitCode), '\\n'.join(out_lines).strip(), '\\n'.join(err_lines).strip()\n"
        "    finally:\n"
        "        try:\n"
        "            proc.Dispose()\n"
        "        except Exception:\n"
        "            pass\n"
        "\n"
        "def _run_child_subprocess(cmd):\n"
        "    import subprocess\n"
        "    out_path = None\n"
        "    err_path = None\n"
        "    try:\n"
        "        out_fd, out_path = tempfile.mkstemp(prefix='eda-aedt-out-', suffix='.txt')\n"
        "        err_fd, err_path = tempfile.mkstemp(prefix='eda-aedt-err-', suffix='.txt')\n"
        "        kwargs = {}\n"
        "        if os.name == 'posix':\n"
        "            env = dict(os.environ)\n"
        "            env['ANSYSEM_CONTEXT_BOOTSTRAPPED'] = '1'\n"
        "            for key in ('LD_LIBRARY_PATH', 'TCL_LIBRARY', 'TK_LIBRARY', 'TKPATH'):\n"
        "                env.pop(key, None)\n"
        "            kwargs['env'] = env\n"
        "            kwargs['cwd'] = tempfile.gettempdir()\n"
        "        elif os.name == 'nt' and sys.platform != 'cli':\n"
        "            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)\n"
        "        out_fh = None\n"
        "        err_fh = None\n"
        "        try:\n"
        "            out_fh = os.fdopen(out_fd, 'wb')\n"
        "            out_fd = None\n"
        "            err_fh = os.fdopen(err_fd, 'wb')\n"
        "            err_fd = None\n"
        "            kwargs['stdout'] = out_fh\n"
        "            kwargs['stderr'] = err_fh\n"
        "            proc = subprocess.Popen(cmd, **kwargs)\n"
        "            deadline = time.time() + _WAIT_TIMEOUT_SEC\n"
        "            rc = proc.poll()\n"
        "            while rc is None and time.time() < deadline:\n"
        "                time.sleep(0.02)\n"
        "                rc = proc.poll()\n"
        "            if rc is None:\n"
        "                try:\n"
        "                    proc.terminate()\n"
        "                except Exception:\n"
        "                    pass\n"
        "                kill_deadline = time.time() + 0.5\n"
        "                while proc.poll() is None and time.time() < kill_deadline:\n"
        "                    time.sleep(0.02)\n"
        "                if proc.poll() is None:\n"
        "                    try:\n"
        "                        proc.kill()\n"
        "                    except Exception:\n"
        "                        pass\n"
        "                    reap_deadline = time.time() + 0.5\n"
        "                    while proc.poll() is None and time.time() < reap_deadline:\n"
        "                        time.sleep(0.02)\n"
        "                return None, '', ''\n"
        "        finally:\n"
        "            if out_fh is not None:\n"
        "                try:\n"
        "                    out_fh.close()\n"
        "                except Exception:\n"
        "                    pass\n"
        "            elif out_fd is not None:\n"
        "                try:\n"
        "                    os.close(out_fd)\n"
        "                except Exception:\n"
        "                    pass\n"
        "            if err_fh is not None:\n"
        "                try:\n"
        "                    err_fh.close()\n"
        "                except Exception:\n"
        "                    pass\n"
        "            elif err_fd is not None:\n"
        "                try:\n"
        "                    os.close(err_fd)\n"
        "                except Exception:\n"
        "                    pass\n"
        "        return rc, _read_text(out_path), _read_text(err_path)\n"
        "    finally:\n"
        "        _remove_quiet(out_path)\n"
        "        _remove_quiet(err_path)\n"
        "\n"
        "def _run_copy_for_ai():\n"
        "    base = os.path.join(\n"
        "        oDesktop.GetPersonalLibDirectory(), 'Toolkits', 'Project', 'CopyAgentContext'\n"
        "    )\n"
        "    snap_path = globals().get('_eda_snapshot_file')\n"
        "    owns_snap = False\n"
        "    try:\n"
        "        if not snap_path or not os.path.isfile(snap_path):\n"
        "            ns_file = os.path.join(base, 'Lib', 'native_selection.py')\n"
        "            ns = {'__name__': 'eda_agent_native_selection'}\n"
        "            with open(ns_file, 'r') as fh:\n"
        "                exec(compile(fh.read(), ns_file, 'exec'), ns)\n"
        "            identity = ns['capture'](oDesktop, 'auto')\n"
        "            payload = json.dumps(identity, ensure_ascii=True).encode('utf-8')\n"
        "            fd, snap_path = tempfile.mkstemp(prefix='eda-aedt-ctx-', suffix='.json')\n"
        "            owns_snap = True\n"
        "            try:\n"
        "                with os.fdopen(fd, 'wb') as out_fh:\n"
        "                    fd = None\n"
        "                    out_fh.write(payload)\n"
        "            finally:\n"
        "                if fd is not None:\n"
        "                    try:\n"
        "                        os.close(fd)\n"
        "                    except Exception:\n"
        "                        pass\n"
        "        cmd = [\n"
        "            _BRIDGE_PYTHON,\n"
        "            '-m',\n"
        "            'ansysem_agent_bridge.aedt_context_tool',\n"
        "            'copy',\n"
        "            '--bootstrapped',\n"
        "            '--snapshot-file',\n"
        "            snap_path,\n"
        "        ]\n"
        "        if sys.platform == 'cli':\n"
        "            rc, stdout_text, stderr_text = _run_child_dotnet(cmd)\n"
        "        else:\n"
        "            rc, stdout_text, stderr_text = _run_child_subprocess(cmd)\n"
        "        if rc is None:\n"
        "            oDesktop.AddMessage(\n"
        "                '',\n"
        "                '',\n"
        "                2,\n"
        "                'Copy for AI timed out after %.1fs; clipboard may still hold previous content.'\n"
        "                % _WAIT_TIMEOUT_SEC,\n"
        "            )\n"
        "            return\n"
        "        if rc != 0:\n"
        "            detail = stderr_text.splitlines()[-1] if stderr_text else ('exit code ' + str(rc))\n"
        "            oDesktop.AddMessage('', '', 2, 'Copy for AI failed: ' + detail)\n"
        "        elif stdout_text:\n"
        "            # Linux MainWin may abort on Unicode in AddMessage. Keep the\n"
        "            # original UTF-8 link on the clipboard, not in the status line.\n"
        "            summary = 'Copied to clipboard.' if os.name == 'posix' else stdout_text.splitlines()[-1]\n"
        "            oDesktop.AddMessage('', '', 0, 'Copy for AI: ' + summary)\n"
        "    finally:\n"
        "        if owns_snap:\n"
        "            _remove_quiet(snap_path)\n"
        "\n"
        "try:\n"
        "    _run_copy_for_ai()\n"
        "except Exception as _exc:\n"
        "    try:\n"
        "        oDesktop.AddMessage('', '', 2, 'Copy for AI error: %s' % (_exc,))\n"
        "    except Exception:\n"
        "        try:\n"
        "            oDesktop.AddMessage('', '', 2, 'Copy for AI error: ' + repr(_exc))\n"
        "        except Exception:\n"
        "            pass\n"
    )


def _pyaedt_icon() -> Path:
    _avoid_home_cwd_for_pyaedt()
    import ansys.aedt.core.extensions

    icon = Path(ansys.aedt.core.extensions.__file__).parent / "images" / "large" / "pyansys.png"
    if not icon.is_file():
        raise RuntimeError(f"PyAEDT Automation icon is missing: {icon}")
    return icon


def _prune_stale_artifacts(project: Path) -> list[str]:
    """Delete stale legacy toolkit directories and removed helper scripts."""
    pruned: list[str] = []
    for legacy in LEGACY_DIRECTORIES:
        old = project / legacy
        if old.is_dir():
            shutil.rmtree(old)
            pruned.append(legacy)
    tool_dir = project / TOOL_DIRECTORY
    if tool_dir.is_dir():
        for py_file in list(tool_dir.glob("*.py")):
            if py_file.name not in _EXPECTED_ROOT_PY:
                py_file.unlink(missing_ok=True)
                pruned.append(str(py_file.relative_to(project)))
        lib_dir = tool_dir / "Lib"
        if lib_dir.is_dir():
            for py_file in list(lib_dir.glob("*.py")):
                if py_file.name not in _EXPECTED_LIB_PY:
                    py_file.unlink(missing_ok=True)
                    pruned.append(str(py_file.relative_to(project)))
    return pruned


def install(
    personal_lib: str | Path | None = None,
    *,
    version: str | None = None,
    port: int | None = None,
    process_id: int | None = None,
    profile_id: str | None = None,
    aedt_root: str | Path | None = None,
) -> dict[str, Any]:
    live_args = (version, port, process_id)
    if any(value is not None for value in live_args) and not all(
        value is not None for value in live_args
    ):
        raise ValueError("version, port, and process_id must be provided together")
    resolved_personal_lib = Path(personal_lib).expanduser().resolve() if personal_lib else None
    resolved_aedt_root = Path(aedt_root).expanduser().resolve() if aedt_root is not None else None
    _avoid_home_cwd_for_pyaedt()
    try:
        from ansys.aedt.core.extensions.customize_automation_tab import add_script_to_menu
    except ImportError as exc:
        raise RuntimeError("PyAEDT is required to install the AEDT Context Add-in") from exc
    desktop = None
    if all(value is not None for value in live_args):
        desktop = _connect_desktop(version=str(version), port=int(port), process_id=int(process_id))
    try:
        root = (
            resolved_personal_lib
            if resolved_personal_lib is not None
            else _live_personal_lib(desktop)
            if desktop
            else _configured_personal_lib(profile_id)
        )
        if desktop and resolved_personal_lib is not None and root != _live_personal_lib(desktop):
            raise ValueError(
                f"Explicit PersonalLib {root} does not match live AEDT PersonalLib "
                f"{_live_personal_lib(desktop)}"
            )
        backup = _backup(root)
        project = root / "Toolkits" / "Project"
        previous_manifest: dict[str, Any] = {}
        with suppress(OSError, ValueError):
            previous_manifest = json.loads((project / MANIFEST).read_text(encoding="utf-8"))
        _remove_owned_buttons(root, panels=(PANEL, LEGACY_PANEL, LEGACY_SHARED_PANEL))
        installed = []
        for name, asset in TOOLS.items():
            ok = add_script_to_menu(
                TOOL_DIRECTORIES[name],
                script_file=str(_assets_root() / asset),
                icon_file=str(_pyaedt_icon()),
                product="Project",
                copy_to_personal_lib=True,
                panel=PANEL,
                personal_lib=str(root),
                odesktop=desktop.odesktop if desktop else None,
            )
            if not ok:
                raise RuntimeError(f"PyAEDT did not install Context Add-in action: {name}")
            installed.append(name)
        # Linux AEDT treats spaces in toolkit script paths as argument separators:
        # keep the whitespace-free directory (CopyAgentContext) and display "Copy for AI".
        tab_config = project / "TabConfig.xml"
        tree = ET.parse(tab_config)
        for button in tree.iter("button"):
            for label, directory in TOOL_DIRECTORIES.items():
                if button.get("label") == directory:
                    button.set("label", label)
        tree.write(tab_config, encoding="utf-8", xml_declaration=True)

        tool_dir = project / TOOL_DIRECTORY
        lib_dir = tool_dir / "Lib"
        lib_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_assets_root() / "native_selection.py", lib_dir / "native_selection.py")
        (tool_dir / "run_pyaedt_toolkit_script.py").write_text(
            _fast_copy_launcher_source(bridge_python=os.path.abspath(sys.executable)),
            encoding="utf-8",
        )

        from . import context_menu

        menu = context_menu.install(
            root,
            desktop=desktop,
            registration=previous_manifest.get("right_click"),
            backup=backup,
            aedt_root=resolved_aedt_root,
        )
        pruned = _prune_stale_artifacts(project)
        if desktop:
            desktop.odesktop.RefreshToolkitUI()
        checksums = {
            str(path.relative_to(project)): hashlib.sha256(path.read_bytes()).hexdigest()
            for name in OWNED_DIRECTORIES
            for path in sorted((project / name).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        }
        manifest = {"schema_version": 2, **_signature(), "files": checksums, "right_click": menu}
        (project / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _remember(root, profile_id)
        verified = status(root)
        if verified["automation_status"] != "ready":
            raise RuntimeError(
                f"Context Add-in registration failed verification: {verified['actions']}"
            )
        return {
            "status": verified["status"],
            "personal_lib": str(root),
            "installed": installed,
            "pruned": pruned,
            "refresh_required": desktop is None,
            "live_session": bool(desktop),
            "backup": str(backup),
            "verification": verified,
            "right_click": verified["right_click"],
        }
    finally:
        _release_desktop(desktop)


def status(personal_lib: str | Path | None = None) -> dict[str, Any]:
    if personal_lib is None:
        try:
            personal_lib = _configured_personal_lib()
        except ValueError:
            return {"status": "not_configured", "personal_lib": None, "actions": {}}
    root = Path(personal_lib).expanduser().resolve()
    project_root = root / "Toolkits" / "Project"
    tab_config = project_root / "TabConfig.xml"
    buttons: list[ET.Element] = []
    with suppress(OSError, ET.ParseError):
        buttons = list(ET.parse(tab_config).iter("button"))
    actions = {
        name: {
            "directory_present": (project_root / TOOL_DIRECTORIES[name]).is_dir(),
            "menu_registered": sum(node.get("label") == name for node in buttons) == 1
            and any(
                node.get("label") == name
                and node.get("script") == f"{TOOL_DIRECTORIES[name]}/run_pyaedt_toolkit_script"
                for node in buttons
            ),
            "script_present": (project_root / TOOL_DIRECTORIES[name] / "Lib" / asset).is_file(),
            "launcher_present": (
                project_root / TOOL_DIRECTORIES[name] / "run_pyaedt_toolkit_script.py"
            ).is_file(),
        }
        for name, asset in TOOLS.items()
    }
    manifest: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        loaded = json.loads((project_root / MANIFEST).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            manifest = loaded
    current = bool(manifest) and all(manifest.get(k) == v for k, v in _signature().items())
    intact = _files_intact(project_root, manifest.get("files"))
    stale_dirs_present = any((project_root / d).exists() for d in LEGACY_DIRECTORIES)
    ready = (
        all(all(checks.values()) for checks in actions.values())
        and current
        and intact
        and not stale_dirs_present
    )
    from . import context_menu

    menu = context_menu.status(manifest.get("right_click"))
    automation_status = "ready" if ready else "repair_required" if manifest else "not_installed"
    return {
        "status": automation_status
        if not ready or menu["status"] == "ready"
        else "attention_required",
        "automation_status": automation_status,
        "verification_scope": "installation_files",
        "ui_visibility": "not_checked",
        "right_click": menu,
        "personal_lib": str(root),
        "tab_config_present": tab_config.is_file(),
        "actions": actions,
        "runtime_current": current,
        "files_intact": intact,
    }


def _files_intact(project: Path, files: Any) -> bool:
    if not isinstance(files, dict) or not files:
        return False
    for name, digest in files.items():
        if not isinstance(name, str) or not name:
            return False
        relative = Path(name)
        if (
            relative.is_absolute()
            or not relative.parts
            or ".." in relative.parts
            or relative.parts[0] not in OWNED_DIRECTORIES
        ):
            return False
        path = project / relative
        try:
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return False
        except OSError:
            return False
    return True


def configured_status(profile_id: str | None = None) -> dict[str, Any]:
    from .config import load_config

    records = [
        r
        for r in load_config().get("context_addins", [])
        if not profile_id or r.get("profile") in (None, profile_id)
    ]
    installations = [status(r["personal_lib"]) for r in records]
    return {
        "status": "ready"
        if installations and all(i["status"] == "ready" for i in installations)
        else "attention_required",
        "installations": installations,
        "repair_command": (
            "ansysem-agent --profile <profile> doctor --repair --personal-lib <PersonalLib>"
        ),
    }


def reconcile_configured(profile_id: str | None = None) -> dict[str, Any]:
    """Refresh only previously configured add-ins after a package/environment upgrade."""
    from .config import load_config

    results = []
    for record in load_config().get("context_addins", []):
        if profile_id and record.get("profile") not in (None, profile_id):
            continue
        observed = status(record["personal_lib"])
        if (
            observed.get("automation_status") != "ready"
            or observed.get("right_click", {}).get("status") == "repair_required"
        ):
            observed = install(record["personal_lib"], profile_id=record.get("profile"))
        results.append(observed)
    return {
        "status": "ready"
        if results and all(r["status"] == "ready" for r in results)
        else "attention_required"
        if results
        else "not_configured",
        "installations": results,
    }


def refresh(*, version: str, port: int, process_id: int) -> dict[str, Any]:
    desktop = _connect_desktop(version=version, port=port, process_id=process_id)
    try:
        desktop.odesktop.RefreshToolkitUI()
        root = _live_personal_lib(desktop)
        manifest_path = root / "Toolkits" / "Project" / MANIFEST
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            menu = manifest.get("right_click", {})
            if menu.get("name") and menu.get("status") != "permission_denied":
                previous = str(desktop.odesktop.GetCustomMenuSet())
                try:
                    desktop.odesktop.SetCustomMenuSet("Default")
                    desktop.odesktop.SetCustomMenuSet(menu["name"])
                except Exception:
                    with suppress(Exception):
                        desktop.odesktop.SetCustomMenuSet(previous)
                    raise
                if str(desktop.odesktop.GetCustomMenuSet()) != menu["name"]:
                    with suppress(Exception):
                        desktop.odesktop.SetCustomMenuSet(previous)
                    raise RuntimeError("AEDT did not reload the Agent context menu")
                menu["activation_required"] = False
                manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {
            "status": "ready",
            "version": version,
            "port": port,
            "process_id": process_id,
            "personal_lib": str(root),
            "refreshed": True,
        }
    finally:
        _release_desktop(desktop)


def uninstall(
    personal_lib: str | Path | None = None,
    *,
    version: str | None = None,
    port: int | None = None,
    process_id: int | None = None,
) -> dict[str, Any]:
    from .config import load_config, save_config

    live_args = (version, port, process_id)
    if any(value is not None for value in live_args) and not all(
        value is not None for value in live_args
    ):
        raise ValueError("version, port, and process_id must be provided together")
    desktop = None
    if all(value is not None for value in live_args):
        desktop = _connect_desktop(version=str(version), port=int(port), process_id=int(process_id))
    try:
        root = (
            Path(personal_lib).expanduser().resolve()
            if personal_lib
            else _live_personal_lib(desktop)
            if desktop
            else _configured_personal_lib()
        )
        backup = _backup(root)
        project_root = root / "Toolkits" / "Project"
        from . import context_menu

        right_click_warning: str | None = None
        with suppress(FileNotFoundError):
            manifest = json.loads((project_root / MANIFEST).read_text(encoding="utf-8"))
            try:
                context_menu.uninstall(manifest.get("right_click"), backup=backup, desktop=desktop)
            except PermissionError as exc:
                right_click_warning = f"Could not update read-only AEDT menu directory: {exc}"
        removed = []
        _remove_owned_buttons(root, panels=(PANEL, LEGACY_PANEL, LEGACY_SHARED_PANEL))
        for name in (*OWNED_DIRECTORIES, *LEGACY_DIRECTORIES):
            owned = project_root / name
            if owned.is_dir():
                shutil.rmtree(owned)
                removed.append(name)
        (project_root / MANIFEST).unlink(missing_ok=True)
        config = load_config()
        config["context_addins"] = [
            record
            for record in config.get("context_addins", [])
            if Path(record["personal_lib"]).expanduser().resolve() != root
        ]
        save_config(config)
        result: dict[str, Any] = {
            "status": "removed",
            "personal_lib": str(root),
            "removed": removed,
            "backup": str(backup),
        }
        if right_click_warning:
            result["right_click_warning"] = right_click_warning
        return result
    finally:
        _release_desktop(desktop)


def _remove_owned_buttons(root: Path, *, panels: tuple[str, ...]) -> None:
    del panels
    tab_config = root / "Toolkits" / "Project" / "TabConfig.xml"
    if not tab_config.is_file():
        return
    try:
        tree = ET.parse(tab_config)
    except (OSError, ET.ParseError):
        return
    owned_labels = set(LEGACY_BUTTON_NAMES)
    owned_prefixes = tuple(f"{d}/" for d in (*OWNED_DIRECTORIES, *LEGACY_DIRECTORIES))
    xml_root = tree.getroot()
    changed = False
    for parent in xml_root.iter():
        for child in list(parent):
            if child.tag != "button":
                continue
            label = child.get("label") or ""
            script = child.get("script") or ""
            if label in owned_labels or script.startswith(owned_prefixes):
                parent.remove(child)
                changed = True
    if changed:
        tree.write(tab_config, encoding="utf-8", xml_declaration=True)
