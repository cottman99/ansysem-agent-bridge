"""Persisted substring postings for documentation metadata and source lines."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from eda_bridge_runtime.build_lock import build_lock

from .docs_ingest import docs_cache


def _grams(text: str, size: int) -> set[str]:
    return {text[i : i + size] for i in range(len(text) - size + 1)}


class SearchIndex:
    def __init__(self, data):
        self.records = data["records"]
        self.source_refs = data["source_refs"]
        self.lines = data["lines"]
        self.texts = data["texts"]
        self.postings = {key: set(value) for key, value in data["postings"].items()}

    def matches(self, terms):
        matches = set()
        for term in terms:
            postings = [self.postings.get(gram, set()) for gram in _grams(term, min(3, len(term)))]
            postings.sort(key=len)
            if postings:
                candidates = postings[0].intersection(*postings[1:])
                matches.update(i for i in candidates if term in self.texts[i])
        return sorted(matches)


def search_index(root: Path, version: str | None, fingerprint=None, *, refresh=False):
    cache = docs_cache(root, version) / "search.json"
    files = [
        root / "retrieval" / "indexes" / name
        for name in (
            "manifest.json",
            "topic_index.jsonl",
            "document_index.json",
            "filename_index.json",
            "symbol_index.json",
            "symbol_index.jsonl",
        )
    ] + [root / "retrieval" / "manifest.json"]
    signature = [str(root), version, fingerprint, 2]
    for path in files:
        try:
            stat = path.stat()
            signature.append([str(path), stat.st_mtime_ns, stat.st_size])
        except FileNotFoundError:
            signature.append([str(path), None])
    token = json.dumps(signature)
    if refresh:
        _load_index.cache_clear()
    return _load_index(str(root), str(cache), token, refresh)


@lru_cache(maxsize=4)
def _load_index(root_string, cache_string, token, refresh=False):
    from .docs_backend import (
        _candidate_path,
        _iter_index_records,
        _markdown_root,
        _record_text,
        _source_ref,
    )

    root, cache = Path(root_string), Path(cache_string)
    with build_lock(cache.parent / ".search.lock"):
        if not refresh and cache.is_file():
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                if data["signature"] == token:
                    return SearchIndex(data)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        records = list(_iter_index_records(root))
        texts = [_record_text(record).casefold() for record in records]
        source_refs = [_source_ref(root, _candidate_path(root, record)) for record in records]
        lines = []
        markdown = _markdown_root(root)
        for candidate in sorted(markdown.rglob("*.md")):
            try:
                relative = candidate.resolve().relative_to(root).as_posix()
                if candidate.stat().st_size > 32 * 1024 * 1024:
                    continue
                with candidate.open(encoding="utf-8", errors="replace") as stream:
                    for number, line in enumerate(stream, 1):
                        lines.append(
                            {
                                "kind": "content",
                                "module": candidate.relative_to(markdown).parts[0],
                                "title": candidate.stem,
                                "source_ref": relative,
                                "line": number,
                                "snippet": line.strip()[:500],
                                "validation_status": "local_source_match",
                            }
                        )
                        texts.append(line.casefold())
            except (OSError, ValueError):
                continue
        postings = {}
        for i, text in enumerate(texts):
            for gram in _grams(text, 2) | _grams(text, 3):
                postings.setdefault(gram, []).append(i)
        data = {
            "signature": token,
            "records": records,
            "source_refs": source_refs,
            "lines": lines,
            "texts": texts,
            "postings": postings,
        }
        temporary = cache.with_suffix(".tmp")
        temporary.write_text(json.dumps(data), encoding="utf-8")
        os.replace(temporary, cache)
        return SearchIndex(data)
