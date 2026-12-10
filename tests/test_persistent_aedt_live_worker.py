"""Real child-process tests with a synthetic PyAEDT module (no AEDT needed)."""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from eda_bridge_runtime.errors import ExecutionError

from ansysem_agent_bridge import runtime_adapter as runtime


@pytest.fixture
def live(tmp_path, monkeypatch):
    site = tmp_path / "site"
    core = site / "ansys" / "aedt" / "core"
    generic = core / "generic"
    generic.mkdir(parents=True)
    for directory in (site / "ansys", core.parent, core, generic):
        (directory / "__init__.py").write_text("", encoding="utf-8")
    (core / "__init__.py").write_text(
        """
import os, threading
count = 0
class Desktop:
    def __init__(self, **kw):
        global count
        count += 1
        self.kw = kw
        self.thread = threading.get_ident()
        self.odesktop = self
        self.invalid = False
        print("library stdout noise")
        os.write(1, b"native stdout noise\\n")
    def GetProcessID(self):
        assert threading.get_ident() == self.thread
        if self.invalid:
            raise RuntimeError("connection lost")
        return self.kw["aedt_process_id"]
    def project_list(self):
        return ["Sample"]
    def design_list(self, project):
        return ["D1"]
    def release_desktop(self, **kw):
        assert threading.get_ident() == self.thread
        assert kw == dict(close_projects=False, close_on_exit=False)
        with open(os.environ["FAKE_RELEASE_LOG"], "a") as stream:
            stream.write(str(os.getpid()) + "\\n")
def get_pyaedt_app(project, design):
    return type("App", (), {})()
""",
        encoding="utf-8",
    )
    (generic / "general_methods.py").write_text(
        "def active_sessions(version=None):\n    return {123: 50001}\n", encoding="utf-8"
    )
    monkeypatch.setenv("PYTHONPATH", str(site) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    release_log = tmp_path / "released.txt"
    monkeypatch.setenv("FAKE_RELEASE_LOG", str(release_log))
    monkeypatch.setattr(
        runtime, "select_installation", lambda version: SimpleNamespace(version="2026.1", root="")
    )
    adapter = runtime.AnsysBridgeAdapter()
    yield adapter, release_log
    adapter.close()


CODE = "import os\nresult = {'pid': os.getpid(), 'attachments': api.pyaedt.count}"


def request(adapter, code=CODE, *, session=None, action="inspect"):
    return adapter._aedt_live_subprocess(
        target={"session": session or {"pid": 123, "port": 50001}},
        req_payload={"action": action, "cellview": "Sample:D1", "code": code},
    )


def test_reuses_process_and_desktop_with_fresh_request_state(live):
    adapter, _ = live
    first = request(adapter)
    second = request(adapter, action="live_patch")
    assert first["program_result"] == second["program_result"]
    assert first["program_result"]["attachments"] == 1
    assert second["save_result"] == "not_saved"
    with ThreadPoolExecutor(max_workers=3) as executor:
        results = list(executor.map(lambda _: request(adapter), range(6)))
    assert all(r["program_result"] == first["program_result"] for r in results)


@pytest.mark.parametrize("exception", ["ValueError('user error')", "SystemExit('user error')"])
@pytest.mark.parametrize("action", ["inspect", "live_patch"])
def test_user_exception_keeps_worker(live, exception, action):
    adapter, _ = live
    before = request(adapter)["program_result"]
    with pytest.raises((RuntimeError, ExecutionError), match="user error"):
        request(adapter, f"raise {exception}", action=action)
    assert request(adapter)["program_result"] == before


def test_timeout_evicts_without_replay(live):
    adapter, _ = live
    before = request(adapter)["program_result"]
    pool = adapter._live_workers
    key, worker = next(iter(pool.workers.items()))
    with pytest.raises(subprocess.TimeoutExpired):
        pool.request(
            key,
            "",
            {},
            {"action": "inspect", "cellview": "Sample:D1", "code": "import time; time.sleep(30)"},
            0.05,
        )
    assert not pool.workers
    assert worker.process.poll() is not None
    assert request(adapter)["program_result"]["pid"] != before["pid"]


def test_crash_and_connection_loss_rebuild(live):
    adapter, _ = live
    first = request(adapter)["program_result"]["pid"]
    with pytest.raises(RuntimeError, match="exited"):
        request(adapter, "import os; os._exit(7)")
    second = request(adapter)["program_result"]["pid"]
    assert first != second
    with pytest.raises(RuntimeError, match="connection lost"):
        request(adapter, "api.desktop.invalid = True")
    assert not adapter._live_workers.workers
    assert request(adapter)["program_result"]["pid"] != second


@pytest.mark.parametrize(
    "changes",
    [
        {"pid": 456},
        {"port": 50002},
        {"display": ":9"},
        {"mode": "other"},
        {"non_graphical": True},
        {"session_id": "new"},
    ],
)
def test_session_identity_isolation(live, changes):
    adapter, _ = live
    first = request(adapter)["program_result"]["pid"]
    session = {"pid": 123, "port": 50001, **changes}
    assert request(adapter, session=session)["program_result"]["pid"] != first
    assert request(adapter)["program_result"]["pid"] == first


def test_close_releases_and_reaps(live):
    adapter, log = live
    pid = request(adapter)["program_result"]["pid"]
    pool = adapter._live_workers
    worker = next(iter(pool.workers.values()))
    adapter.close()
    adapter.close()
    assert worker.process.poll() == 0
    assert not worker.reader.is_alive()
    assert not pool.reaper.is_alive()
    assert not pool.workers
    assert str(pid) in log.read_text()


def test_idle_ttl_reclaims_without_requests(live, monkeypatch):
    adapter, _ = live
    monkeypatch.setenv("ANSYSEM_LIVE_WORKER_IDLE_TTL", "0.1")
    request(adapter)
    pool = adapter._live_workers
    worker = next(iter(pool.workers.values()))
    deadline = time.monotonic() + 5
    while worker.process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert worker.process.poll() == 0
    request(adapter)
    assert next(iter(pool.workers.values())).process.pid != worker.process.pid


def test_subprocess_monkeypatch_preserves_legacy_path(live, monkeypatch):
    adapter, _ = live
    original = subprocess.run
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert request(adapter)["ok"]
    assert len(calls) == 1
    assert adapter._live_workers is None


def test_python_and_version_key_isolation(live, monkeypatch):
    adapter, _ = live
    request(adapter)
    original_key = next(iter(adapter._live_workers.workers))
    assert original_key[0] == sys.executable
    monkeypatch.setattr(
        runtime, "select_installation", lambda version: SimpleNamespace(version="2025.2", root="")
    )
    request(adapter)
    assert len(adapter._live_workers.workers) == 2


def test_unicode_requests_and_unserializable_results_do_not_kill_worker(live):
    adapter, _ = live
    first = request(adapter)["program_result"]
    assert request(adapter, "result = {'文本': '中文'}")["program_result"] == {"文本": "中文"}
    with pytest.raises(RuntimeError, match="JSON serializable"):
        request(adapter, "result = {'value': object()}")
    assert request(adapter)["program_result"] == first


def test_dead_idle_worker_is_replaced_before_dispatch(live):
    adapter, _ = live
    first = request(adapter)["program_result"]["pid"]
    worker = next(iter(adapter._live_workers.workers.values()))
    worker.process.kill()
    worker.process.wait()
    assert request(adapter)["program_result"]["pid"] != first


def test_atexit_releases_worker(live):
    _, log = live
    script = """
from types import SimpleNamespace
from ansysem_agent_bridge import runtime_adapter as r
r.select_installation = lambda version: SimpleNamespace(version="2026.1", root="")
adapter = r.AnsysBridgeAdapter()
result = adapter._aedt_live_subprocess(
    target={"session": {"pid": 123, "port": 50001}},
    req_payload={"action": "inspect", "cellview": "Sample:D1",
                 "code": "import os; result = {'pid': os.getpid()}"},
)
print(result["program_result"]["pid"])
"""
    parent = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20, check=True
    )
    assert parent.stdout.strip() in log.read_text().splitlines()
    assert not runtime._pid_is_alive(int(parent.stdout.strip()))
