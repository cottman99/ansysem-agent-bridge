"""Launcher source embedded in the AEDT IronPython menu and ribbon callbacks.

AEDT only captures the selection and hands it to a detached CPython process through
a UTF-8 snapshot file (no environment-size limit, no IronPython 2.7 non-ASCII env
crash). AEDT never waits for that process, so the window does not freeze while it
starts; the child records its own timings or failure in ``logs/copy-for-ai.jsonl``.
"""

import json
import os
import sys
import tempfile
import time


def _elapsed_ms(started):
    return round((time.time() - started) * 1000.0, 1)


def _remove_quiet(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _report_failure(desktop, phase, error, started, capture_ms):
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ok": False,
        "phase": phase,
        "error": ": ".join((type(error).__name__, repr(error))),
        "aedt_capture_ms": capture_ms if capture_ms is not None else _elapsed_ms(started),
        "total_ms": _elapsed_ms(started),
    }
    try:
        home = os.environ.get("ANSYSEM_AGENT_HOME") or "~/.ansysem-agent"
        logs = os.path.join(os.path.abspath(os.path.expanduser(home)), "logs")
        try:
            os.makedirs(logs)
        except OSError:
            if not os.path.isdir(logs):
                raise
        with open(os.path.join(logs, "copy-for-ai.jsonl"), "ab") as stream:
            stream.write((json.dumps(entry, ensure_ascii=True) + "\n").encode("ascii"))
    except Exception:
        # Report the original copy failure in AEDT even when the log path is unwritable.
        pass
    try:  # noqa: SIM105 -- contextlib.suppress is unavailable in AEDT IronPython.
        desktop.AddMessage("", "", 2, "Copy for AI error: " + entry["error"])
    except Exception:
        pass


def _spawn_detached(command, env):
    if os.name == "nt" and sys.platform == "cli":
        # IronPython 2.7 subprocess rejects creationflags; start through .NET instead.
        import subprocess

        from System.Diagnostics import Process, ProcessStartInfo

        info = ProcessStartInfo(command[0], subprocess.list2cmdline(command[1:]))
        info.UseShellExecute = False
        info.CreateNoWindow = True
        for name, value in env.items():
            info.EnvironmentVariables[name] = value
        Process.Start(info)
        return
    if os.name == "posix":
        import subprocessdotnet as subprocess
    else:
        import subprocess
    kwargs = {"env": env}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    subprocess.Popen(command, **kwargs)


def run_copy_for_ai(desktop, bridge_python, scope):
    started = time.time()
    capture_ms = None
    phase = "capture"
    snapshot_path = None
    try:
        base = os.path.join(
            desktop.GetPersonalLibDirectory(), "Toolkits", "Project", "CopyAgentContext"
        )
        source = os.path.join(base, "Lib", "native_selection.py")
        selection = {"__name__": "eda_agent_native_selection"}
        with open(source) as stream:
            exec(compile(stream.read(), source, "exec"), selection)
        payload = json.dumps(selection["capture"](desktop, scope), ensure_ascii=True)
        capture_ms = _elapsed_ms(started)
        phase = "spawn"
        handle, snapshot_path = tempfile.mkstemp(prefix="eda-aedt-ctx-", suffix=".json")
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload.encode("utf-8"))
        env = dict(os.environ)
        env["ANSYSEM_COPY_T0"] = repr(started)
        env["ANSYSEM_COPY_CAPTURE_MS"] = repr(capture_ms)
        if os.name == "posix":
            for name in ("LD_LIBRARY_PATH", "TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
                env.pop(name, None)
        command = [
            bridge_python,
            "-m",
            "ansysem_agent_bridge.aedt_context_tool",
            "copy",
            "--bootstrapped",
            "--snapshot-file",
            snapshot_path,
            "--delete-snapshot",
        ]
        _spawn_detached(command, env)
    except Exception as error:
        _remove_quiet(snapshot_path)
        _report_failure(desktop, phase, error, started, capture_ms)
