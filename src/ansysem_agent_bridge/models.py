from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Installation:
    instance_id: str
    root: str
    version: str | None
    executable: str | None
    source: str
    docs_root: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
