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


def _quote_dotnet_args(args):
    """Quote arguments for ProcessStartInfo (Windows CommandLineToArgvW rules)."""
    parts = []
    for arg in args:
        if arg and not any(ch in arg for ch in ' \t"'):
            parts.append(arg)
            continue
        buf = ['"']
        slashes = 0
        for ch in arg:
            if ch == "\\":
                slashes += 1
            elif ch == '"':
                buf.append("\\" * (slashes * 2 + 1) + '"')
                slashes = 0
            else:
                buf.append("\\" * slashes + ch)
                slashes = 0
        buf.append("\\" * (slashes * 2) + '"')
        parts.append("".join(buf))
    return " ".join(parts)


_DROPPED_ENV = ("LD_LIBRARY_PATH", "TCL_LIBRARY", "TK_LIBRARY", "TKPATH")


def _spawn_detached(command, env):
    """Start the worker without waiting for it; AEDT returns to the user at once."""
    if sys.platform == "cli":
        # AEDT IronPython on Windows and Linux: subprocess(dotnet) can crash the CLR on
        # Unicode or reject creationflags, so start through .NET directly.
        from System.Diagnostics import Process, ProcessStartInfo

        info = ProcessStartInfo(command[0], _quote_dotnet_args(command[1:]))
        info.UseShellExecute = False
        info.CreateNoWindow = True
        variables = info.EnvironmentVariables
        for name, value in env.items():
            variables[name] = value
        if os.name == "posix":
            info.WorkingDirectory = tempfile.gettempdir()
            for name in _DROPPED_ENV:
                if variables.ContainsKey(name):
                    variables.Remove(name)
        process = Process()
        process.StartInfo = info
        try:
            process.Start()
        finally:
            try:  # noqa: SIM105 -- contextlib.suppress is unavailable in AEDT IronPython.
                process.Dispose()  # Releases the handle only; the worker keeps running.
            except Exception:
                pass
        return
    import subprocess

    kwargs = {"env": env}
    if os.name == "posix":
        kwargs["cwd"] = tempfile.gettempdir()
        for name in _DROPPED_ENV:
            env.pop(name, None)
    else:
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
        with open(source, "rb") as stream:  # compile() decodes UTF-8 itself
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
        env["ANSYSEM_CONTEXT_BOOTSTRAPPED"] = "1"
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
