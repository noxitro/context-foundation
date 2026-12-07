"""親フォルダの直下にある索引の一覧(`ctxf references <親フォルダ> [質問]`)。埋め込みのベクトルは読まない。

検索を取り次ぐ側のツール(手元にソースを置かない VCS のための、リモートアクセスツールなど)が、数十の索引から
質問に合いそうなものを、keyword だけで安く絞るために使う。0.5 までは MCP の道具だったが、0.6.0 から CLI だけにした
(道具の定義は毎回モデルに送られるため。別のフォルダの索引は、postToolUse の hook が知らせる)。

見るのは親フォルダの直下のフォルダだけ。各フォルダの .cf(設定か索引)を読み、版・作成日時と、質問があれば
keyword で上位 2 件の場所(ヒント)を返す。安全の決まり: .cf・設定・索引のリンクやリパースポイントは読まない。
.cf の外を指す索引も読まない(取ってきたフォルダに入っていた .cf が、ほかの場所のファイルを読ませないため)。
"""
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
# agent の形の 1 ページの上限(出力の上限 HARD_MAX_BYTES に収まるように)。json の形には上限を置かない
MAX_PAGE_SIZE = 30
OUTSIDE_CF = "index resolves outside its .cf directory; not inspected"


def _quoted(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _display(path: Path, parent: Path) -> str:
    try:
        return str(path.relative_to(parent))
    except ValueError:
        return str(path)


ENTRY_KEYS = ("directory", "state", "snapshot", "revision", "created_at", "matched", "hints", "error")


def inspect_directory(path: Path, parent: Path, query: str | None) -> dict:
    """1 つのフォルダの索引の様子(JSON の entries の 1 つ。項目は ENTRY_KEYS の順)。読めないときも例外にせず、
    state を error にする。"""
    entry = _inspect(path, parent, query)
    return {key: entry[key] for key in ENTRY_KEYS if key in entry}


def _inspect(path: Path, parent: Path, query: str | None) -> dict:
    entry: dict = {"directory": str(path), "state": "not_indexed", "hints": []}
    if query:
        entry["matched"] = False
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
                return entry
            target = index
        cfg = load_config(target, reject_index_links=True)
        if not cfg.index_path.is_file():
            entry["state"] = "not_built"
            return entry
        if not cfg.index_path.resolve().is_relative_to(cfg.cf_dir.resolve()):
            entry.update(state="error", error=OUTSIDE_CF)
            return entry
        glossary = Glossary.load(None, cfg.search.builtin_glossary)
        searcher = Searcher(cfg.index_path, cfg.search, cfg.embedding, glossary=glossary, workspace=parent)
        info = searcher.index_info()
        hints = []
        if query:
            response = searcher.search(query, mode="keyword", top_k=2, check_stale=False)
            for passage in response.passages:
                if _outside_root(passage["path"]):
                    continue
                detail = passage.get("signature") or passage.get("scope") or ""
                hints.append({"source_id": passage["source_id"], "path": passage["path"], "detail": detail[:160]})
        entry.update(state="indexed", snapshot=bool(info["snapshot"]), revision=str(info["revision"] or ""),
                     created_at=info["created_at"], hints=hints)
        if query:
            entry["matched"] = bool(hints)
        return entry
    except (ConfigError, IndexError_, OSError, sqlite3.Error, ValueError, TypeError, KeyError) as e:
        detail = str(e).splitlines()[0] if str(e) else type(e).__name__
        entry.update(state="error", error=detail[:300], hints=[])
        if query:
            entry["matched"] = False
        return entry


def catalog(parent: Path, query: str | None, offset: int, limit: int) -> dict:
    """`references --format json` の中身。並べ替えない(名前の順)。"""
    children = sorted((p for p in parent.iterdir() if not p.name.startswith(".") and p.is_dir()),
                      key=lambda p: (p.name.casefold(), p.name))
    page = children[offset:offset + limit]
    next_offset = offset + len(page)
    return {"parent": str(parent), "offset": offset, "limit": limit, "total": len(children),
            "next_offset": next_offset if next_offset < len(children) else None,
            "entries": [inspect_directory(path, parent, query) for path in page]}


def _agent_line(entry: dict, parent: Path) -> tuple[bool, str]:
    name = _quoted(_display(Path(entry["directory"]), parent))
    state = entry["state"]
    if state == "not_indexed":
        return False, f"{name}: no own .cf index; not indexed"
    if state == "not_built":
        return False, f"{name}: index not built"
    if state == "error":
        if entry["error"] == OUTSIDE_CF:
            return False, f"{name}: {OUTSIDE_CF}"
        return False, f"{name}: cannot read index: {_quoted(entry['error'])}"
    kind = "snapshot" if entry["snapshot"] else "live index"
    text = f"{name}: {kind}, revision {revision_label(entry['revision'])}, indexed {_quoted(entry['created_at'])}"
    if "matched" in entry:
        if entry["hints"]:
            hints = []
            for hint in entry["hints"]:
                item = _quoted(f"{hint['source_id']}:{hint['path']}")
                if hint["detail"]:
                    item += " " + _quoted(hint["detail"])
                hints.append(item)
            return True, f"{text}; keyword hints: {', '.join(hints)}"
        text += "; no keyword hint"
    return False, text


def list_references(parent: Path, query: str | None, offset: int, limit: int) -> str:
    """`references` の agent の形(英語)。ヒントのあるフォルダを前に並べる。出力の上限を超えるときは ValueError。"""
    data = catalog(parent, query, offset, limit)
    entries = [_agent_line(entry, parent) for entry in data["entries"]]
    if query:
        entries.sort(key=lambda item: not item[0])

    header = f"Reference indexes under {_quoted(parent)} (direct children; offset {offset}):"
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
        # 並べ替えたページの途中までは、元の offset からは続けられない
        raise ValueError("Reference catalog output exceeds the limit; retry with a smaller --limit or a narrower "
                         "directory.")
    if not data["entries"]:
        lines.append("(no reference directories)")
    if data["next_offset"] is not None:
        lines.append(f"More directories: run references again with --offset {data['next_offset']}.")
    lines.append(footer)
    text = "\n".join(lines) + "\n"
    if len(text.encode("utf-8")) > HARD_MAX_BYTES:
        raise ValueError("Reference catalog output exceeds the limit; retry with a narrower directory.")
    return text
