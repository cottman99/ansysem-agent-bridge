import json
from pathlib import Path

import pytest

from ansysem_agent_bridge.docs_backend import get_doc, query_docs


def _docs_fixture(tmp_path: Path) -> Path:
    markdown = tmp_path / "sources" / "markdown" / "hfss_3d_layout"
    markdown.mkdir(parents=True)
    source = markdown / "ScriptingGuide.md"
    source.write_text(
        "# Guide\n\nAddRefPortUsingEdges assigns a reference edge.\n", encoding="utf-8"
    )
    indexes = tmp_path / "retrieval" / "indexes"
    indexes.mkdir(parents=True)
    (indexes / "manifest.json").write_text('{"schema_version": 1}\n', encoding="utf-8")
    record = {
        "module": "hfss_3d_layout",
        "title": "HFSS 3D Layout Scripting Guide",
        "relative_path": "hfss_3d_layout/ScriptingGuide.md",
        "keywords": ["AddRefPortUsingEdges", "reference edge"],
    }
    (indexes / "topic_index.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    return tmp_path


def test_query_and_get_use_bounded_source_refs(tmp_path: Path) -> None:
    root = _docs_fixture(tmp_path)
    result = query_docs(root, "AddRefPortUsingEdges", module="hfss_3d_layout")
    assert result["result_count"] == len(result["results"])
    assert len(result["results"]) == 1
    source_ref = result["results"][0]["source_ref"]
    assert source_ref == "sources/markdown/hfss_3d_layout/ScriptingGuide.md"
    expanded = get_doc(root, source_ref, focus="AddRefPortUsingEdges")
    assert expanded["returned_chars"] == len(expanded["excerpt"])
    assert "assigns a reference edge" in expanded["excerpt"]


def test_get_rejects_escape(tmp_path: Path) -> None:
    root = _docs_fixture(tmp_path)
    with pytest.raises(ValueError, match="escapes"):
        get_doc(root, "../outside.md")


def test_query_falls_back_to_bounded_markdown_content(tmp_path: Path) -> None:
    root = _docs_fixture(tmp_path)
    (root / "retrieval" / "indexes" / "topic_index.jsonl").write_text("", encoding="utf-8")
    result = query_docs(root, "AddRefPortUsingEdges", module="hfss_3d_layout")
    assert result["search_mode"] == "local-index+bounded-content"
    assert result["results"][0]["kind"] == "content"
    assert result["results"][0]["line"] == 3


def test_hot_queries_and_disk_reload_do_not_scan_or_parse_sources(tmp_path, monkeypatch):
    from ansysem_agent_bridge import docs_backend, docs_ingest, docs_search

    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "home"))
    root = _docs_fixture(tmp_path / "corpus")
    expected = query_docs(root, "reference edge")

    def forbidden(*args, **kwargs):
        raise AssertionError("Hot query scanned or parsed source files")

    monkeypatch.setattr(docs_ingest, "ensure_docs", forbidden)
    monkeypatch.setattr(docs_ingest, "source_fingerprint", forbidden)
    monkeypatch.setattr(docs_backend, "_iter_index_records", forbidden)
    monkeypatch.setattr(Path, "rglob", forbidden)
    for reload in (False, True):
        if reload:
            docs_search._load_index.cache_clear()
        assert query_docs(root, "reference edge") == expected
        content = query_docs(root, "assigns")
        assert content["results"][0]["kind"] == "content"
        assert content["results"][0]["line"] == 3
        assert query_docs(root, "no_such_symbol")["results"] == []
        assert query_docs(root, "ss")["results"][0]["kind"] in {"content", "topic"}


def test_refresh_and_manifest_changes_invalidate_search(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "home"))
    root = _docs_fixture(tmp_path / "corpus")
    assert not query_docs(root, "new_symbol")["results"]
    source = root / "sources/markdown/hfss_3d_layout/ScriptingGuide.md"
    source.write_text("new_symbol\n", encoding="utf-8")
    assert not query_docs(root, "new_symbol")["results"]
    assert query_docs(root, "new_symbol", refresh=True)["results"]
    source.write_text("manifest_symbol\n", encoding="utf-8")
    (root / "retrieval/indexes/manifest.json").write_text('{"revision": "next"}')
    assert query_docs(root, "manifest_symbol")["results"]


def test_raw_corpus_hot_query_uses_published_generation(tmp_path, monkeypatch):
    from ansysem_agent_bridge import docs_ingest, docs_search

    monkeypatch.setenv("ANSYSEM_AGENT_HOME", str(tmp_path / "home"))
    root = tmp_path / "raw"
    root.mkdir()
    (root / "api.html").write_text("<main>needle_function</main>")
    expected = query_docs(root, "needle_function", version="2026.1")
    assert expected["results"]
    docs_search._load_index.cache_clear()

    def forbidden(*args, **kwargs):
        raise AssertionError("Published corpus must bypass source discovery")

    monkeypatch.setattr(docs_ingest, "ensure_docs", forbidden)
    monkeypatch.setattr(Path, "rglob", forbidden)
    assert query_docs(root, "needle_function", version="2026.1") == expected
