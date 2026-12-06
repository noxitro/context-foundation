"""Discover nearby reference indexes without loading their embedding vectors."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .config import ConfigError, _reject_path_link, load_config
from .glossary import Glossary
from .render import HARD_MAX_BYTES
from .search import Searcher, _outside_root, revision_label
from .store import IndexError_

PAGE_SIZE = 20
MAX_PAGE_SIZE = 30


def _quoted(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _display(path: Path, workspace: Path) -> str:
    try:
        return str(path.relative_to(workspace))
    except ValueError:
        return str(path)


def _entry(path: Path, workspace: Path, query: str | None) -> tuple[bool, str]:
    name = _quoted(_display(path, workspace))
    config = path / ".cf" / "config.toml"
    index = path / ".cf" / "index.db"
    try:
        _reject_path_link(config.parent)
        _reject_path_link(config)
        if config.is_file():
            target = config
        else:
            _reject_path_link(index)
            if not index.is_file():
                return False, f"{name}: no own .cf index; not indexed"
            target = index
        cfg = load_config(target, reject_index_links=True)
        if not cfg.index_path.is_file():
            return False, f"{name}: index not built"
        if not cfg.index_path.resolve().is_relative_to(cfg.cf_dir.resolve()):
            return False, f"{name}: index resolves outside its .cf directory; not inspected"
        glossary = Glossary.load(None, cfg.search.builtin_glossary)
        searcher = Searcher(cfg.index_path, cfg.search, cfg.embedding, glossary=glossary, workspace=workspace)
        info = searcher.index_info()
        revision = revision_label(info["revision"])
        kind = "snapshot" if info["snapshot"] else "live index"
        text = f"{name}: {kind}, revision {revision}, indexed {_quoted(info['created_at'])}"
        if query:
            response = searcher.search(query, mode="keyword", top_k=2, check_stale=False)
            hints = []
            for passage in response.passages:
                if _outside_root(passage["path"]):
                    continue
                hint = _quoted(f"{passage['source_id']}:{passage['path']}")
                detail = passage.get("signature") or passage.get("scope")
                if detail:
                    hint += " " + _quoted(detail[:160])
                hints.append(hint)
            if hints:
                return True, f"{text}; keyword hints: {', '.join(hints)}"
            text += "; no keyword hint"
        return False, text
    except (ConfigError, IndexError_, OSError, sqlite3.Error, ValueError, TypeError, KeyError) as e:
        detail = str(e).splitlines()[0] if str(e) else type(e).__name__
        return False, f"{name}: cannot read index: {_quoted(detail[:300])}"


def list_references(container: Path, workspace: Path, query: str | None, offset: int, limit: int) -> str:
    children = sorted((p for p in container.iterdir() if not p.name.startswith(".") and p.is_dir()),
                      key=lambda p: (p.name.casefold(), p.name))
    page = children[offset:offset + limit]
    entries = [_entry(path, workspace, query) for path in page]
    if query:
        entries.sort(key=lambda item: not item[0])

    header = f"Reference indexes under {_quoted(container)} (direct children; offset {offset}):"
    footer = ("Keyword hints are not a relevance guarantee; unmatched references may still be useful. "
              "Select only the needed directories for search. Revisions are user-provided, not verified. "
              "No VCS operation or index build was performed.")
    lines = [header]
    consumed = 0
    for _, entry in entries:
        candidate = "\n".join(lines + ["- " + entry, footer])
        if len(candidate.encode("utf-8")) > HARD_MAX_BYTES - 120:
            break
        lines.append("- " + entry)
        consumed += 1
    if consumed < len(entries):
        # A reordered partial page cannot be resumed by its original offset.
        raise ValueError("Reference catalog output exceeds the limit; retry with a smaller limit or a narrower directory.")
    if not page:
        lines.append("(no reference directories)")
    next_offset = offset + len(page)
    if next_offset < len(children):
        lines.append(f"More directories: call references with offset {next_offset}.")
    lines.append(footer)
    text = "\n".join(lines) + "\n"
    if len(text.encode("utf-8")) > HARD_MAX_BYTES:
        raise ValueError("Reference catalog output exceeds the limit; retry with a narrower directory.")
    return text
