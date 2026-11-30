"""Persistent right-side EDA Agent companion panel for Ansys AEDT / HFSS.

Aligns 1:1 with Keysight ADS's right-sidebar AgentDockWidget:
- Stays open alongside AEDT and keeps a warm gRPC handle to read GetSelections() in <50 ms.
- Displays stacked cards for 未提交 (staging), 已提交 (dispatched), 执行中, ✓ 成功, and ✕ 失败.
- Supports both Qt (PySide6/PyQt6/PySide2/PyQt5) and stdlib tkinter backends.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .aedt_context_tool import (
    _desktop_identity,
    _ensure_tcl_tk_env,
    _load_vnext_batch,
    delete_aedt_staged_group,
    dispatch_aedt_batch,
    stage_selection_to_vnext,
    vnext_staging_path,
)

PANEL_TITLE = "EDA Agent · Ansys AEDT"


def _format_group_targets(group: dict[str, Any]) -> str:
    sel = group.get("selection") or []
    names = []
    for item in sel[:5]:
        if isinstance(item, dict):
            n = str(item.get("name") or item.get("id") or item.get("path") or "").strip()
            if n:
                names.append(n)
        elif item:
            names.append(str(item))
    cellview = str(group.get("cellview") or "").strip()
    if names:
        suffix = f" +{len(sel) - len(names)}" if len(sel) > len(names) else ""
        sel_text = ", ".join(names) + suffix
        return f"{cellview} · {sel_text}" if cellview else sel_text
    return cellview or "active AEDT design"


def _status_badge_spec(status: str, elapsed_ms: float | None = None) -> tuple[str, str]:
    st = str(status or "").lower()
    if st in {"staging", "collecting"}:
        return "未提交", "background:#fef3c7; color:#92400e; border:1px solid #fcd34d;"
    if st == "dispatched":
        return "已提交", "background:#dbeafe; color:#1d4ed8; border:1px solid #93c5fd;"
    if st == "running":
        return "执行中…", "background:#e0f2fe; color:#0369a1; border:1px solid #7dd3fc;"
    if st == "succeeded":
        ms = f" · {elapsed_ms:.1f} ms" if isinstance(elapsed_ms, int | float) else ""
        return f"✓ 成功{ms}", "background:#dcfce7; color:#166534; border:1px solid #86efac;"
    if st == "failed":
        return "✕ 失败", "background:#fee2e2; color:#991b1b; border:1px solid #fca5a5;"
    return st or "空闲", "background:#f1f5f9; color:#475569; border:1px solid #cbd5e1;"


class AedtPanelController:
    """Headless testable state controller backing both Qt and tkinter AEDT panels."""

    def __init__(
        self,
        *,
        staging_path: Path | None = None,
        selection_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.staging_path = staging_path or vnext_staging_path()
        self._selection_provider = selection_provider or _desktop_identity
        self.last_error: str = ""
        self.last_capture_ms: float | None = None

    def snapshot(self) -> dict[str, Any]:
        return _load_vnext_batch(self.staging_path)

    def capture_current_selection(self, note: str = "") -> dict[str, Any]:
        started = time.monotonic()
        try:
            identity = self._selection_provider()
            batch = stage_selection_to_vnext(
                identity,
                note=note.strip(),
                dispatch=False,
                staging_path=self.staging_path,
            )
            self.last_capture_ms = round((time.monotonic() - started) * 1000, 1)
            self.last_error = ""
            return batch
        except Exception as exc:
            self.last_error = str(exc)
            return self.snapshot()

    def dispatch_all(self) -> dict[str, Any]:
        self.last_error = ""
        return dispatch_aedt_batch(staging_path=self.staging_path)

    def delete_group(self, group_id: str) -> dict[str, Any]:
        self.last_error = ""
        return delete_aedt_staged_group(group_id, staging_path=self.staging_path)

    def clear_groups(self) -> dict[str, Any]:
        self.last_error = ""
        return stage_selection_to_vnext({}, clear=True, staging_path=self.staging_path)


def _import_qt():
    for mod in ("PySide6", "PyQt6", "PySide2", "PyQt5"):
        try:
            qt_core = __import__(f"{mod}.QtCore", fromlist=["QtCore"])
            qt_widgets = __import__(f"{mod}.QtWidgets", fromlist=["QtWidgets"])
            return qt_core, qt_widgets
        except Exception:
            continue
    return None, None


def _run_qt_panel(
    controller: AedtPanelController,
    *,
    geometry: tuple[int, int, int, int] | None = None,
    auto_close_ms: int | None = None,
) -> bool:
    QtCore, QtWidgets = _import_qt()
    if QtCore is None or QtWidgets is None:
        return False

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _flag(name: str):
        cls = getattr(QtCore.Qt, "WindowType", QtCore.Qt)
        return getattr(cls, name)

    def _scroll_pol(name: str):
        cls = getattr(QtCore.Qt, "ScrollBarPolicy", QtCore.Qt)
        return getattr(cls, name)

    win = QtWidgets.QWidget()
    win.setWindowTitle(PANEL_TITLE)
    win.setWindowFlags(_flag("Window") | _flag("WindowStaysOnTopHint"))
    win.setObjectName("EdaAedtPanelRoot")
    win.setStyleSheet(
        "QWidget#EdaAedtPanelRoot { background: #f8fafc; }"
        "QFrame#EdaCard { background: #ffffff; border: 1px solid #dce3ec; border-radius: 6px; }"
        "QFrame#EdaCardFailed { background: #fffafb; border: 1px solid #f5b7c0;"
        " border-radius: 6px; }"
        "QFrame#EdaCardSuccess { background: #f9fefb; border: 1px solid #b6e3c6;"
        " border-radius: 6px; }"
        "QLineEdit { background: #ffffff; border: 1px solid #cbd5e1;"
        " border-radius: 5px; padding: 5px 8px; font-size: 11.5px; }"
        "QPushButton { padding: 4px 9px; border-radius: 5px; border: 1px solid #cbd5e1;"
        " background: #ffffff; color: #1e293b; font-size: 11px; }"
        "QPushButton:hover { background: #f1f5f9; }"
        "QPushButton#PrimaryBtn { background: #6d28d9; color: #ffffff;"
        " border: 1px solid #5b21b6; font-weight: bold; }"
        "QPushButton#PrimaryBtn:hover { background: #5b21b6; }"
        "QPushButton#PrimaryBtn:disabled { background: #cbd5e1; color: #64748b;"
        " border-color: #cbd5e1; }"
    )
    if geometry:
        win.setGeometry(*geometry)
    else:
        win.resize(300, 620)

    outer = QtWidgets.QVBoxLayout(win)
    outer.setContentsMargins(9, 9, 9, 9)
    outer.setSpacing(7)

    hdr = QtWidgets.QHBoxLayout()
    header_badge = QtWidgets.QLabel("选区队列空闲")
    header_badge.setStyleSheet(
        "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
        "background: #e2e8f0; color: #334155;"
    )
    hdr.addWidget(header_badge, 0)
    hdr.addStretch(1)

    clear_btn = QtWidgets.QPushButton("清空")
    dispatch_btn = QtWidgets.QPushButton("提交全部")
    dispatch_btn.setObjectName("PrimaryBtn")
    hdr.addWidget(clear_btn)
    hdr.addWidget(dispatch_btn)
    outer.addLayout(hdr)

    note_input = QtWidgets.QLineEdit()
    note_input.setPlaceholderText("可选：输入本组批注后点击下方按钮…")
    outer.addWidget(note_input)

    cap_btn = QtWidgets.QPushButton("+ 记入当前选中对象 (热读取)")
    cap_btn.setStyleSheet(
        "QPushButton { padding: 5px 10px; border-radius: 5px; border: 1px dashed #8b5cf6; "
        "background: #f5f3ff; color: #5b21b6; font-size: 11.5px; font-weight: bold; }"
        "QPushButton:hover { background: #ede9fe; }"
    )
    outer.addWidget(cap_btn)

    status_line = QtWidgets.QLabel("")
    status_line.setWordWrap(True)
    status_line.setStyleSheet("font-size: 10.5px; color: #64748b;")
    outer.addWidget(status_line)

    scroll = QtWidgets.QScrollArea(win)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(_scroll_pol("ScrollBarAlwaysOff"))
    cards_host = QtWidgets.QWidget(scroll)
    cards_host.setStyleSheet("background: transparent;")
    cards_layout = QtWidgets.QVBoxLayout(cards_host)
    cards_layout.setContentsMargins(0, 0, 0, 0)
    cards_layout.setSpacing(7)
    cards_layout.addStretch(1)
    scroll.setWidget(cards_host)
    outer.addWidget(scroll, 1)

    def _make_badge(text: str, css: str):
        b = QtWidgets.QLabel(text)
        b.setStyleSheet(
            f"font-size: 10.5px; font-weight: bold; padding: 1px 7px; border-radius: 8px; {css}"
        )
        return b

    def _render():
        snap = controller.snapshot()
        groups = list(snap.get("groups") or [])
        history = list(snap.get("history") or [])
        state = str(snap.get("state") or "staging")

        if groups and state in {"staging", "collecting"}:
            header_badge.setText(f"未提交 · {len(groups)} 组")
            header_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #fef3c7; color: #92400e; border: 1px solid #fcd34d;"
            )
        elif groups and state == "dispatched":
            header_badge.setText(f"已提交 · {len(groups)} 组")
            header_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #dbeafe; color: #1d4ed8; border: 1px solid #93c5fd;"
            )
        else:
            header_badge.setText("选区队列空闲")
            header_badge.setStyleSheet(
                "font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 9px; "
                "background: #e2e8f0; color: #334155;"
            )

        dispatch_btn.setEnabled(bool(groups) and state in {"staging", "collecting"})
        clear_btn.setEnabled(bool(groups))

        if controller.last_error:
            status_line.setText(f"⚠ {controller.last_error}")
            status_line.setStyleSheet("font-size: 10.5px; color: #991b1b;")
        elif controller.last_capture_ms is not None:
            status_line.setText(f"● gRPC 热连接就绪 · 最近读取 {controller.last_capture_ms:.1f} ms")
            status_line.setStyleSheet("font-size: 10.5px; color: #059669;")
        else:
            status_line.setText("● 与 ADS 同套卡片协议 · 选中后直接点击上方按钮")
            status_line.setStyleSheet("font-size: 10.5px; color: #64748b;")

        while cards_layout.count() > 0:
            item = cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if groups:
            st_lbl = "未提交" if state in {"staging", "collecting"} else "已提交"
            sec = QtWidgets.QLabel(f"当前选区（{st_lbl} · {len(groups)}）")
            sec.setStyleSheet("font-size: 11px; font-weight: bold; color: #64748b;")
            cards_layout.addWidget(sec)
            for grp in groups:
                card = QtWidgets.QFrame(cards_host)
                card.setObjectName("EdaCard")
                v = QtWidgets.QVBoxLayout(card)
                v.setContentsMargins(9, 7, 9, 7)
                v.setSpacing(4)
                top = QtWidgets.QHBoxLayout()
                lbl = QtWidgets.QLabel(f"<b>{grp.get('label') or '选区'}</b>")
                lbl.setStyleSheet("font-size: 12px; color: #0f172a;")
                top.addWidget(lbl)
                bt, bc = _status_badge_spec(state)
                top.addWidget(_make_badge(bt, bc))
                top.addStretch(1)
                if state in {"staging", "collecting"}:
                    gid = str(grp.get("group_id") or "")
                    db = QtWidgets.QPushButton("×")
                    db.setFixedSize(20, 20)
                    db.setStyleSheet("padding: 0px; font-size: 12px; font-weight: bold;")
                    db.clicked.connect(lambda *_a, g=gid: (controller.delete_group(g), _render()))
                    top.addWidget(db)
                v.addLayout(top)
                tw = QtWidgets.QLabel(_format_group_targets(grp))
                tw.setWordWrap(True)
                tw.setStyleSheet("font-size: 11px; color: #475569;")
                v.addWidget(tw)
                nt = str(grp.get("note") or "").strip()
                if nt:
                    nw = QtWidgets.QLabel(nt)
                    nw.setWordWrap(True)
                    nw.setStyleSheet(
                        "font-size: 11.5px; color: #1e293b; background: #f8fafc;"
                        " padding: 4px 6px; border-radius: 4px;"
                    )
                    v.addWidget(nw)
                cards_layout.addWidget(card)

        if history:
            sec = QtWidgets.QLabel(f"执行记录（{len(history)}）")
            sec.setStyleSheet("font-size: 11px; font-weight: bold; color: #64748b;")
            cards_layout.addWidget(sec)
            for item in history:
                st = str(item.get("status") or "")
                card = QtWidgets.QFrame(cards_host)
                card.setObjectName(
                    "EdaCardFailed"
                    if st == "failed"
                    else ("EdaCardSuccess" if st == "succeeded" else "EdaCard")
                )
                v = QtWidgets.QVBoxLayout(card)
                v.setContentsMargins(9, 7, 9, 7)
                v.setSpacing(4)
                top = QtWidgets.QHBoxLayout()
                sw = QtWidgets.QLabel(f"<b>{item.get('summary') or 'AEDT Copy-Solve'}</b>")
                sw.setWordWrap(True)
                sw.setStyleSheet("font-size: 11.5px; color: #0f172a;")
                top.addWidget(sw, 1)
                bt, bc = _status_badge_spec(st, item.get("elapsed_ms"))
                top.addWidget(_make_badge(bt, bc), 0)
                v.addLayout(top)
                if item.get("cellview"):
                    mw = QtWidgets.QLabel(str(item["cellview"]))
                    mw.setWordWrap(True)
                    mw.setStyleSheet("font-size: 10.5px; color: #64748b;")
                    v.addWidget(mw)
                err = str(item.get("error") or "").strip()
                if st == "failed" and err:
                    ew = QtWidgets.QLabel(err)
                    ew.setWordWrap(True)
                    ew.setStyleSheet(
                        "font-size: 11px; color: #991b1b; background: #fef2f2; "
                        "padding: 4px 6px; border-radius: 4px; border: 1px solid #fecaca;"
                    )
                    v.addWidget(ew)
                cards_layout.addWidget(card)

        cards_layout.addStretch(1)

    def _on_capture():
        controller.capture_current_selection(note_input.text())
        note_input.clear()
        _render()

    cap_btn.clicked.connect(_on_capture)
    note_input.returnPressed.connect(_on_capture)
    dispatch_btn.clicked.connect(lambda: (controller.dispatch_all(), _render()))
    clear_btn.clicked.connect(lambda: (controller.clear_groups(), _render()))

    # Poll vnext-staging.json mtime so external Agent runs update cards live
    last_mtime = [0.0]

    def _poll():
        with contextlib.suppress(OSError):
            mt = controller.staging_path.stat().st_mtime
            if mt != last_mtime[0]:
                last_mtime[0] = mt
                _render()

    timer = QtCore.QTimer(win)
    timer.timeout.connect(_poll)
    timer.start(500)

    _render()
    win.show()
    if auto_close_ms:
        QtCore.QTimer.singleShot(auto_close_ms, app.quit)
    app.exec()
    return True


def _run_tk_panel(
    controller: AedtPanelController,
    *,
    geometry: tuple[int, int, int, int] | None = None,
    auto_close_ms: int | None = None,
) -> bool:
    try:
        _ensure_tcl_tk_env()
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
    except Exception:
        return False

    root.title(PANEL_TITLE)
    root.attributes("-topmost", True)
    if geometry:
        x, y, w, h = geometry
        root.geometry(f"{w}x{h}+{x}+{y}")
    else:
        root.geometry("310x580+1560+180")

    outer = ttk.Frame(root, padding=10)
    outer.pack(fill="both", expand=True)

    hdr = ttk.Frame(outer)
    hdr.pack(fill="x", pady=(0, 6))
    status_lbl = ttk.Label(hdr, text="选区队列空闲")
    status_lbl.pack(side="left")

    dispatch_btn = ttk.Button(hdr, text="提交全部")
    dispatch_btn.pack(side="right")
    clear_btn = ttk.Button(hdr, text="清空")
    clear_btn.pack(side="right", padx=4)

    note_var = tk.StringVar()
    note_entry = ttk.Entry(outer, textvariable=note_var)
    note_entry.pack(fill="x", pady=(0, 6))

    cap_btn = ttk.Button(outer, text="+ 记入当前选中对象 (热读取)")
    cap_btn.pack(fill="x", pady=(0, 8))

    listbox = tk.Text(outer, state="disabled", wrap="word", font=("Segoe UI", 9))
    listbox.pack(fill="both", expand=True)

    def _render():
        snap = controller.snapshot()
        groups = list(snap.get("groups") or [])
        history = list(snap.get("history") or [])
        state = str(snap.get("state") or "staging")
        state_cn = "未提交" if state in {"staging", "collecting"} else "已提交"
        status_lbl.config(text=f"{state_cn} · {len(groups)} 组" if groups else "选区队列空闲")
        lines = []
        if groups:
            lines.append(f"=== 当前选区 ({state_cn}) ===")
            for g in groups:
                lines.append(f"[{g.get('label')}] {_format_group_targets(g)}")
                if g.get("note"):
                    lines.append(f"  批注: {g['note']}")
            lines.append("")
        if history:
            lines.append("=== 执行记录 ===")
            for h in history:
                bt, _ = _status_badge_spec(str(h.get("status") or ""), h.get("elapsed_ms"))
                lines.append(f"[{bt}] {h.get('summary')}")
                if h.get("error"):
                    lines.append(f"  错误: {h['error']}")
        listbox.config(state="normal")
        listbox.delete("1.0", "end")
        listbox.insert("1.0", "\n".join(lines) or "选中对象后点击上方「+ 记入当前选中对象」")
        listbox.config(state="disabled")

    def _on_cap(*_a):
        controller.capture_current_selection(note_var.get())
        note_var.set("")
        _render()

    cap_btn.config(command=_on_cap)
    note_entry.bind("<Return>", _on_cap)
    dispatch_btn.config(command=lambda: (controller.dispatch_all(), _render()))
    clear_btn.config(command=lambda: (controller.clear_groups(), _render()))

    _render()
    if auto_close_ms:
        root.after(auto_close_ms, root.destroy)
    root.mainloop()
    return True


def launch_aedt_agent_panel(
    *,
    staging_path: Path | None = None,
    selection_provider: Callable[[], dict[str, Any]] | None = None,
    geometry: tuple[int, int, int, int] | None = None,
    auto_close_ms: int | None = None,
) -> bool:
    """Launch the persistent right-side AEDT Agent card panel (Qt preferred, tkinter fallback)."""
    controller = AedtPanelController(
        staging_path=staging_path,
        selection_provider=selection_provider,
    )
    if _run_qt_panel(controller, geometry=geometry, auto_close_ms=auto_close_ms):
        return True
    return _run_tk_panel(controller, geometry=geometry, auto_close_ms=auto_close_ms)
