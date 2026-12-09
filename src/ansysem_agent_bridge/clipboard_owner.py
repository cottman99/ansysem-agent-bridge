"""Keep an X11 clipboard selection available until another application replaces it."""

from __future__ import annotations

import json
import sys
from contextlib import suppress


def main(argv: list[str] | None = None) -> None:
    import tkinter

    args = list(argv) if argv is not None else sys.argv[1:]
    json_mode = "--json" in args
    raw = sys.stdin.read(65537)
    if not raw or len(raw.encode("utf-8")) > 65536:
        raise ValueError("Clipboard context is empty or exceeds its size limit")
    html: str | None = None
    if json_mode:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not parsed.get("text"):
            raise ValueError("Clipboard JSON payload requires non-empty 'text'")
        text = str(parsed["text"])
        html = str(parsed["html"]) if parsed.get("html") else None
    else:
        text = raw
    root = tkinter.Tk()
    root.withdraw()
    root.clipboard_clear()
    root.clipboard_append(text)
    if html:
        html_bytes = html.encode("utf-8")

        def _serve_html(offset: str, maxbytes: str) -> str:
            start = int(offset)
            length = int(maxbytes)
            return html_bytes[start : start + length].decode("latin1")

        with suppress(Exception):
            handler = root.register(_serve_html)
            root.tk.call(
                "selection",
                "handle",
                "-selection",
                "CLIPBOARD",
                "-type",
                "text/html",
                ".",
                handler,
            )
    root.update()
    owner = str(root.tk.call("selection", "own", "-selection", "CLIPBOARD"))

    def check_owner() -> None:
        if str(root.tk.call("selection", "own", "-selection", "CLIPBOARD")) != owner:
            root.destroy()
        else:
            root.after(1000, check_owner)

    root.after(1000, check_owner)
    print("ready", flush=True)
    root.mainloop()


if __name__ == "__main__":
    main()
