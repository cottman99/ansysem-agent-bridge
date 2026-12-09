"""Launcher source embedded in the AEDT IronPython menu and ribbon callbacks."""

import json
import os
import time


def _elapsed_ms(started):
    return round((time.time() - started) * 1000.0, 1)


def _report_failure(desktop, phase, error, started, capture_ms):
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ok": False,
        "phase": phase,
        "error": ": ".join((type(error).__name__, str(error))),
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


def run_copy_for_ai(desktop, bridge_python, scope):
    started = time.time()
    capture_ms = None
    phase = "capture"
    try:
        base = os.path.join(
            desktop.GetPersonalLibDirectory(), "Toolkits", "Project", "CopyAgentContext"
        )
        source = os.path.join(base, "Lib", "native_selection.py")
        selection = {"__name__": "eda_agent_native_selection"}
        with open(source) as stream:
            exec(compile(stream.read(), source, "exec"), selection)
        snapshot = json.dumps(selection["capture"](desktop, scope), ensure_ascii=True)
        if len(snapshot) > 24000:
            raise RuntimeError("This selection is too large to copy. Select a smaller group.")
        capture_ms = _elapsed_ms(started)
        phase = "spawn"
        if os.name == "posix":
            import subprocessdotnet as subprocess
        else:
            import subprocess

        env = dict(os.environ)
        env["ANSYSEM_CONTEXT_CAPTURE"] = snapshot
        env["ANSYSEM_CONTEXT_BOOTSTRAPPED"] = "1"
        env["ANSYSEM_COPY_T0"] = repr(started)
        env["ANSYSEM_COPY_CAPTURE_MS"] = repr(capture_ms)
        if os.name == "posix":
            for name in ("LD_LIBRARY_PATH", "TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
                env.pop(name, None)
        kwargs = {"env": env}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        command = [bridge_python, "-m", "ansysem_agent_bridge.aedt_context_tool", "copy"]
        subprocess.Popen(command, **kwargs)
    except Exception as error:
        _report_failure(desktop, phase, error, started, capture_ms)
