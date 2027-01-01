"""コマンドライン: index / search / status / eval / serve / validate / model / copilot / wizard。

  ctxf index                    設定(.cf/config.toml)に従って索引を作り直す
  ctxf auto-index               セッションの始まりに hook が裏で流す差分更新(変わっていなければ何もしない)
  ctxf search "<質問>"          検索する(端末なら人が読む形、そうでなければエージェント向けの形)
  ctxf status                   索引の版・件数・作成日時
  ctxf sources                  検索するフォルダ(設定の [[source]])を見る・替える(--set <フォルダ> ...)
  ctxf references <親> [質問]   親フォルダの直下の索引を並べる(検索を取り次ぐツールが候補を絞る。--format json)
  ctxf eval --cases cases.jsonl 評価(keyword・semantic・hybrid を回して要約を書く。別に取った結果も並べる)
  ctxf serve                    読み取り専用の MCP サーバー(stdio)
  ctxf ui                       人が使う検索の画面(手元だけの HTTP サーバー。ブラウザーで開く)
  ctxf validate --cases ...     cases.jsonl / results.jsonl の検査
  ctxf model download           埋め込みモデルを取得する(--reranker なら、検索結果を並べ直すモデル)
  ctxf model use <フォルダ>     手元に置いた埋め込みモデルを使う(利用者ごとの設定に覚える)
  ctxf copilot register         Copilot CLI・アプリへの登録(unregister で解除)
  ctxf wizard index|search|ui|eval .bat から呼ぶ、対話の形
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, command_hint
from .config import MODES, NO_MEMORY_AGENT, NO_MEMORY_HUMAN, ConfigError, find_config, load_config

EXIT_USAGE, EXIT_NO_INDEX = 2, 3
# index: 埋め込みの計算が途中で誤りになったか、メモリが足りなくて止まった(計算した分は残してあり、もう一度流すと
# 続きから計算する)。
# 4 は、入口 ctxf.py が「用意が済んでいない」に使う
EXIT_EMBED_FAILED = 5
# serve が、要るパッケージを読めずに終わったとき(入口 ctxf.py の VENV_IMPORT_FAILED と同じ値。入口はこれを見て、
# 道具を出さないサーバーとして答え直す)
EXIT_IMPORT_FAILED = 104


def _utf8_stdio() -> None:
    """標準出力を UTF-8 にする(shell の既定のコードページで、日本語のパスや本文が化けないように)。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _for_agent(args) -> bool:
    fmt = getattr(args, "format", None)
    return fmt == "agent" or (fmt is None and not sys.stdout.isatty())


def _load(args):
    """設定を読む。見つからなければ、読み手(人かエージェント)に合わせた文面で終わる。"""
    path = find_config(getattr(args, "config", None))
    if path is None:
        if _for_agent(args):
            from .config import NO_INDEX_ADVICE
            sys.stdout.write("No context-foundation index: no .cf folder found from " + os.getcwd() + " upward. "
                             + NO_INDEX_ADVICE + "\n")
        else:
            sys.stderr.write(
                "索引(.cf/index.db)が見つかりません。作業フォルダで "
                f"`{command_hint('index <フォルダ> [<フォルダ> ...]')}` を実行するか、"
                "--config で場所を指定してください\n")
        raise SystemExit(EXIT_NO_INDEX)
    return load_config(path)


def cmd_index(args) -> int:
    from .embed import ModelUnavailable, download_model, resolve_model
    from .indexer import BuildError, EmbedError, ReplaceError, build_index
    from .config import CONFIG_DIR_NAME, CONFIG_FILE_NAME, INDEX_FILE_NAME, SourceConfig, apply_overrides, new_config
    # 終わりの要約に使うものも、先に読む(後で読むと、索引ができたのに、メモリが足りずに読めなくて「失敗」になる)
    from .render import status_human
    from .search import Searcher

    if args.workspace and (args.config or os.environ.get("CF_CONFIG")):
        raise ConfigError("--workspace と --config / CF_CONFIG は同時に使えません")
    if args.workspace:
        workspace = Path(args.workspace).resolve()
        cf = workspace / CONFIG_DIR_NAME
        path = next((p for p in (cf / CONFIG_FILE_NAME, cf / INDEX_FILE_NAME) if p.is_file()), None)
    else:
        path = find_config(args.config)
        workspace = (Path(path).parent.parent if path and Path(path).parent.name == CONFIG_DIR_NAME
                     else Path(path).parent if path else Path(os.getcwd()).resolve())
    overrides = bool(args.folders or args.include is not None or args.exclude is not None or
                     args.model_dir is not None or args.auto_update is not None or args.settings)
    if path:
        cfg = load_config(path)
        if overrides and not args.reconfigure:
            raise ConfigError("既存の索引の設定を変更するには --reconfigure を指定してください")
        if overrides and path.suffix.lower() == ".toml":
            raise ConfigError("以前の設定を変更するには設定ファイルを編集するか、先に migrate してください")
        if args.folders:
            plan = _sources_plan(cfg, args.folders)
            if isinstance(plan, str):
                raise ConfigError(plan)
            keep, add, _removed = plan
            # 残す source は設定ごと残し、足すものだけを新しく作る(sources --set と同じ決め方)
            cfg.sources = keep + [SourceConfig(sid, Path(os.path.normpath(cfg.workspace / root))) for sid, root in add]
    else:
        if args.config or os.environ.get("CF_CONFIG"):
            raise ConfigError("指定した設定または索引が見つかりません")
        cfg = new_config(workspace, args.folders or ["."])
    if args.include is not None:
        for source in cfg.sources:
            source.include = args.include
    if args.exclude is not None:
        for source in cfg.sources:
            source.exclude = args.exclude
    if args.model_dir is not None:
        # コマンドで渡したフォルダは、今のフォルダから数える(設定に書いた相対のフォルダは、作業フォルダから数える
        # ので、絶対パスにしてから入れる)
        cfg.embedding.model_dir = os.path.abspath(os.path.expanduser(args.model_dir)) if args.model_dir else ""
    if args.auto_update is not None:
        cfg.index.auto_update = args.auto_update
    if args.settings:
        cfg = apply_overrides(cfg, args.settings)
    cfg.cf_dir.mkdir(parents=True, exist_ok=True)
    try:
        with (cfg.cf_dir / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except FileExistsError:
        pass
    use_embedding = False if args.no_embed else None
    try:
        if args.download and not args.no_embed and cfg.embedding.enabled:
            download_model(resolve_model(cfg.embedding), log=lambda s: print(s, file=sys.stderr))
        result = build_index(cfg, use_embedding=use_embedding, require_embedding=args.require_embedding,
                             progress=not args.quiet, revision=args.revision, reuse=not args.full,
                             snapshot=args.snapshot, replace_snapshot=args.replace_snapshot)
    except ModelUnavailable as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    except ReplaceError as e:            # 設定の誤りではない(開いているプログラムを閉じれば通る)
        sys.stderr.write(f"{e}\n")
        return 1
    except EmbedError as e:              # 設定の誤りではない(もう一度流すと、続きから計算する)
        sys.stderr.write(f"{e}\n")
        return EXIT_EMBED_FAILED
    except BuildError as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    if args.json:
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    else:
        sys.stdout.write(status_human(Searcher.from_config(cfg).status()))
    return 0


def cmd_init(args) -> int:
    """作業フォルダに .cf/config.toml を作る(対話なし。エージェントや .bat から呼ぶ)。"""
    from pathlib import Path

    from .config import (CONFIG_DIR_NAME, CONFIG_FILE_NAME, INDEX_FILE_NAME, config_template, linked_sources,
                         source_id_for, source_root)

    # フォルダのリンク・ジャンクションは解決しない(external\Engine のようなジャンクションを、そのパスで書く)
    ws = Path(os.path.abspath(args.workspace or os.getcwd()))
    cfg_path = ws / CONFIG_DIR_NAME / CONFIG_FILE_NAME
    index_path = ws / CONFIG_DIR_NAME / INDEX_FILE_NAME
    if cfg_path.is_file() and not args.force:
        sys.stderr.write(f"設定がすでにあります: {cfg_path}\n(作り直すなら --force。索引を作るなら `{command_hint('index')}`)\n")
        return EXIT_USAGE
    if index_path.is_file():
        sys.stderr.write(f"索引がすでにあります: {index_path}\n設定を変えるには `{command_hint('index --reconfigure')}` を使ってください\n")
        return EXIT_USAGE
    sources: list[tuple[str, str]] = []
    folders: list[Path] = []
    used: set[str] = set()
    for raw in args.folders:
        p = Path(raw)
        p = Path(os.path.abspath(ws / p if not p.is_absolute() else p))
        if not p.is_dir():
            sys.stderr.write(f"フォルダがありません: {p}\n")
            return EXIT_USAGE
        sid = source_id_for(p, used)        # リンクなら、リンクの名前から
        used.add(sid)
        sources.append((sid, source_root(p, ws)))
        folders.append(p)
    # 渡したフォルダの中のジャンクション(external\Engine など)は、索引づくりがたどらないので、source に足す
    links = linked_sources(folders, ws, used)
    sources += links
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    ignore = cfg_path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")       # 設定と索引を git に入れない
    if cfg_path.is_file():                  # --force: 手で書いた設定を失わないよう、前のものを残す
        backup = cfg_path.with_name(CONFIG_FILE_NAME + ".bak")
        backup.write_bytes(cfg_path.read_bytes())
        print(f"前の設定を残しました: {backup}")
    cfg_path.write_text(config_template(sources), encoding="utf-8")
    load_config(cfg_path)                   # 書いたものが読めることを確かめる
    print(f"設定を書きました: {cfg_path}")
    for sid, root in sources:
        print(f"  source {sid}: {root}")
    if links:
        print(f"  (フォルダのリンク・ジャンクションは、索引づくりがたどらないので、{len(links)} 個を、"
              "それを root にした source として足しました。要らないものは設定から消してください)")
    print(f"次は `{command_hint('index')}` で索引を作ります(大きなコードでは時間がかかります)。")
    print("Perforce を使うなら、.cf を .p4ignore に足してください(索引には、ソースの本文の写しが入ります)。")
    return 0


def cmd_migrate(args) -> int:
    """以前の設定を索引に保存し、設定ファイルをバックアップしてから切り替える。"""
    import sqlite3
    from contextlib import closing

    from .autoindex import LOCK_NAME, _release_lock, _take_lock
    from .config import INDEX_FILE_NAME, _reject_path_link, config_data
    from .indexer import config_digest
    from .store import IndexError_, open_readonly, read_meta, readonly_uri

    path = find_config(args.config)
    if path is None or path.suffix.lower() != ".toml":
        raise ConfigError("移行する以前の config.toml が見つかりません")
    _reject_path_link(path.parent)
    _reject_path_link(path)
    before = path.read_bytes()
    cfg = load_config(path, reject_index_links=True)
    original = cfg.index_path
    if not original.is_file():
        raise ConfigError(f"移行する索引がありません: {original}")
    _reject_path_link(original)
    if original.stat().st_nlink > 1:
        raise ConfigError(f"ハードリンクされた索引は移行できません: {original}")
    lock = cfg.cf_dir / LOCK_NAME
    if not _take_lock(lock):
        raise ConfigError(f"別の索引作成か自動更新が動いています: {lock}")
    temp = None
    try:
        if path.read_bytes() != before:
            raise ConfigError("設定が移行中に変更されました。もう一度実行してください")
        backup = path.with_name(path.name + ".migrated")
        number = 1
        while True:
            try:
                with backup.open("xb") as f:
                    f.write(before)
                    f.flush()
                    os.fsync(f.fileno())
                break
            except FileExistsError:
                backup = path.with_name(path.name + f".migrated.{number}")
                number += 1
        old_digest = config_digest(cfg)
        dest = cfg.cf_dir / INDEX_FILE_NAME
        if original != dest:
            if os.path.lexists(dest):
                raise ConfigError(f"移行先の索引がすでにあります: {dest}")
            temp = dest.with_name(dest.name + f".migrating-{os.getpid()}")
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with closing(open_readonly(original)) as source, closing(sqlite3.connect(str(temp))) as target:
                read_meta(source)
                source.backup(target)
            cfg.index.path = Path(INDEX_FILE_NAME)
            target_path = temp
        else:
            target_path = original
        uri = readonly_uri(target_path).replace("?mode=ro", "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("BEGIN IMMEDIATE")
            meta = read_meta(db)
            data = json.dumps({"version": 1, "data": config_data(cfg)}, ensure_ascii=False)
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('config', ?)", (data,))
            if original != dest and meta.get("config_digest") == old_digest:
                db.execute("UPDATE meta SET value = ? WHERE key = 'config_digest'",
                           (json.dumps(config_digest(cfg)),))
            db.commit()
        if temp is not None:
            os.link(temp, dest)
            temp.unlink()
            temp = None
        if path.read_bytes() != before:
            raise ConfigError(f"設定が移行中に変更されました。元の設定を残しました: {path}")
        path.unlink()
        print(f"設定を索引に移しました: {dest}\n以前の設定の控え: {backup}")
        if original != dest:
            print(f"以前の索引は残しています: {original}")
        return 0
    except (OSError, sqlite3.Error, IndexError_, ValueError) as e:
        raise ConfigError(f"設定を移行できませんでした。以前の設定は残しています: {e}") from e
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
        _release_lock(lock, False)


def _path_key(p) -> str:
    """フォルダを比べるための形(絶対パス。Windows では大文字小文字を区別しない)。リンクは解決しない。"""
    return os.path.normcase(os.path.abspath(p))


def _is_inside(child: str, parent: str) -> bool:
    """child が parent の中にあるか(どちらも _path_key の形。同じフォルダは「中」に数えない)。"""
    try:
        rel = os.path.relpath(child, parent)
    except ValueError:                      # ドライブが違う
        return False
    return rel not in (os.curdir, os.pardir) and not rel.startswith(os.pardir + os.sep)


def _sources_state(cfg, workspace: str) -> dict:
    """検索するフォルダ・索引・埋め込みの今の状態(`sources --json` が出す)。cfg は設定(無ければ None)。
    何も作らず、モデルも読み込まない。"""
    from .config import EmbeddingConfig, source_root
    from .embed import ModelUnavailable, gpu_provider, model_files, resolve_model

    ecfg = cfg.embedding if cfg else EmbeddingConfig()
    sources: list[dict] = []
    index = None
    if cfg:
        keys = {s.id: _path_key(s.root) for s in cfg.sources}
        for s in cfg.sources:
            # ほかの source の中にある source(external\Engine のジャンクションなど)は、一覧では親に含めて見せる
            inside = next((o.id for o in cfg.sources if o.id != s.id and _is_inside(keys[s.id], keys[o.id])), "")
            sources.append({"id": s.id, "root": source_root(s.root, cfg.workspace), "exists": s.root.is_dir(),
                            "inside": inside})
        if cfg.index_path.is_file():
            index = {"path": str(cfg.index_path)}
            try:
                from .search import Searcher
                st = Searcher.from_config(cfg).status()
                emb = st.get("embedding") or {}
                index.update(created_at=st.get("created_at") or "", files=st.get("stats", {}).get("files", 0),
                             passages=st.get("stats", {}).get("chunks", 0), model=emb.get("model") or "",
                             provider=emb.get("provider") or "")
            except Exception as e:           # 古い形・壊れた索引など。作り直せば直るので、わけだけを返す
                index["error"] = f"{type(e).__name__}: {(str(e).splitlines() or [''])[0]}"
    if not ecfg.enabled:
        model, provider = {"state": "off"}, ""
    else:
        try:
            spec = resolve_model(ecfg)
            model = {"state": "installed", "name": spec.name}
            try:
                model_files(spec)
            except ModelUnavailable:
                model["state"] = "missing"
        except ModelUnavailable as e:
            model = {"state": "unknown", "error": (str(e).splitlines() or [""])[0]}
        provider = (gpu_provider() or "") if ecfg.device != "cpu" else ""
    return {"config": str(cfg.config_path) if cfg else "", "workspace": str(cfg.workspace) if cfg else workspace,
            "sources": sources, "index": index,
            "embedding": {"enabled": ecfg.enabled, "device": ecfg.device, "provider": provider, "model": model}}


def _real_key(p) -> str:
    """リンク・ジャンクションを解決した形(同じ場所を、別の書き方で指していないかを見る)。"""
    return os.path.normcase(os.path.realpath(p))


def _sources_plan(cfg, folders: list[str]) -> tuple[list, list[tuple[str, str]], list] | str:
    """検索するフォルダを folders に替えるときの、(残す source, 足す (id, root), 外す source)。
    フォルダが無ければ、そのわけの文。

    - 選んだフォルダと同じ root の source は、中身(exclude など)ごと残す。同じかは、書かれたパスと、リンク・
      ジャンクションを解決したパスの両方で見る(ジャンクションを root にした source を、その先の絶対パスで
      選んでも、外して足し直さない)
    - 選んだフォルダの中にある source(ジャンクションを root にしたもの、手で分けたもの)も残す
    - 新しく選んだフォルダは足す。その中のフォルダのリンク・ジャンクションも、init と同じく source として足す
    - ほかは外す"""
    from pathlib import Path

    from .config import source_id_for, source_root
    from .ingest import linked_folders

    ws = cfg.workspace
    picked: list[Path] = []
    for raw in folders:
        p = Path(raw)
        p = Path(os.path.abspath(ws / p if not p.is_absolute() else p))
        if not p.is_dir():
            return f"フォルダがありません: {p}"
        if _path_key(p) not in {_path_key(q) for q in picked}:
            picked.append(p)
    picked_keys = [_path_key(p) for p in picked]
    picked_real = {_real_key(p) for p in picked}
    keep = [s for s in cfg.sources
            if _path_key(s.root) in picked_keys or _real_key(s.root) in picked_real
            or any(_is_inside(_path_key(s.root), k) for k in picked_keys)]
    remove = [s for s in cfg.sources if s not in keep]
    have = {_path_key(s.root) for s in keep} | {_real_key(s.root) for s in keep}
    used = {s.id for s in keep}
    new = [p for p in picked if _path_key(p) not in have and _real_key(p) not in have]
    add: list[tuple[str, str]] = []
    for p in new + linked_folders(new):
        if _path_key(p) in have or _real_key(p) in have:
            continue
        have.update((_path_key(p), _real_key(p)))
        sid = source_id_for(p, used)
        used.add(sid)
        add.append((sid, source_root(p, ws)))
    return keep, add, remove


def _rewritten_config(path, old_text: str, keep: list, add: list[tuple[str, str]]) -> str:
    """[[source]] を替えた設定の中身。行で区切って書き換えたものが、意図どおりか(残す source とほかの表は
    元のまま、足した source だけが増えている)を tomllib で読んで確かめ、違えば ConfigError(書かずに止まる)。"""
    import tomllib

    from .config import rewrite_sources

    try:
        new_text = rewrite_sources(old_text, {s.id for s in keep}, add)
        before, after = tomllib.loads(old_text), tomllib.loads(new_text)
        kept = [s for s in before.get("source", []) if s.get("id") in {k.id for k in keep}]
        want = kept + [{"id": sid, "root": root} for sid, root in add]
        rest = lambda d: {k: v for k, v in d.items() if k != "source"}     # noqa: E731
        by_id = lambda items: sorted(items, key=lambda s: str(s.get("id")))  # noqa: E731
        ok = by_id(after.get("source", [])) == by_id(want) and rest(before) == rest(after)
    except (ConfigError, tomllib.TOMLDecodeError):
        ok = False
    if not ok:
        raise ConfigError(f"設定を自動で書き換えられませんでした。{path} の [[source]] を手で直してください")
    return new_text


def cmd_sources(args) -> int:
    """検索するフォルダ(設定の [[source]])を見る・替える。検索の画面のフォルダの変更(indexjob)が、--set を使う。

    --set <フォルダ> ...: [[source]] だけを替える(ほかの表と、残す source の中身は変えない。前の設定は、
    設定ファイルの名前に .bak を付けて残す)。--dry-run を付けると、書かずに、何が変わるかだけを出す
    (書き換えられる設定かも、ここで確かめる)。"""
    from .config import source_root

    as_json = args.json
    if args.dry_run and not args.set:
        sys.stderr.write("--dry-run は --set と一緒に使います\n")
        return EXIT_USAGE
    path = find_config(args.config, start=args.workspace)
    if not args.set:
        cfg = load_config(path) if path else None
        state = _sources_state(cfg, os.path.abspath(args.workspace or os.getcwd()))
        if as_json:
            sys.stdout.write(json.dumps(state, ensure_ascii=False) + "\n")
            return 0
        if not cfg:
            sys.stderr.write("索引(.cf/index.db)が見つかりません。"
                             f"`{command_hint('index <フォルダ> [<フォルダ> ...]')}` で作ります\n")
            return EXIT_NO_INDEX
        print(f"設定: {cfg.config_path}")
        for s in state["sources"]:
            print(f"  source {s['id']}: {s['root']}" + ("" if s["exists"] else "(フォルダがありません)"))
        return 0
    if path is None:
        sys.stderr.write("索引(.cf/index.db)が見つかりません。"
                         f"`{command_hint('index <フォルダ> [<フォルダ> ...]')}` で作ります\n")
        return EXIT_NO_INDEX
    cfg = load_config(path)
    stored = path.suffix.lower() != ".toml"      # 設定を索引に保存している(設定ファイルは無い)
    if stored and not args.dry_run:
        sys.stderr.write("索引に保存された設定は、索引と一緒にだけ替えられます。"
                         f"`{command_hint('index --reconfigure <フォルダ> [<フォルダ> ...]')}` を使ってください\n")
        return EXIT_USAGE
    plan = _sources_plan(cfg, args.set)
    if isinstance(plan, str):
        sys.stderr.write(plan + "\n")
        return EXIT_USAGE
    keep, add, remove = plan
    changed = bool(add or remove)
    # 前の設定の控え(設定ファイルの名前に .bak。CF_CONFIG で別の名前の設定を使っていても、隣の別の控えを上書きしない)
    backup = path.with_name(path.name + ".bak")
    result = {"result": ("unchanged" if not changed else "would change" if args.dry_run else "changed"),
              "config": str(path),
              "keep": [{"id": s.id, "root": source_root(s.root, cfg.workspace)} for s in keep],
              "add": [{"id": sid, "root": root} for sid, root in add],
              "remove": [{"id": s.id, "root": source_root(s.root, cfg.workspace)} for s in remove],
              "backup": str(backup) if changed and not stored else ""}
    if changed and not stored:
        old_bytes = path.read_bytes()
        # 先頭の BOM(load_config は読み飛ばす)は、付いていれば付けたまま書く
        bom = b"\xef\xbb\xbf" if old_bytes.startswith(b"\xef\xbb\xbf") else b""
        new_text = _rewritten_config(path, old_bytes[len(bom):].decode("utf-8"), keep, add)     # --dry-run でも確かめる
        if not args.dry_run:
            backup.write_bytes(old_bytes)
            path.write_bytes(bom + new_text.encode("utf-8"))
            try:
                load_config(path)                # 書いたものが読めることを確かめる
            except ConfigError:
                path.write_bytes(old_bytes)      # 読めなければ、元に戻す
                raise
    if as_json:
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        return 0
    head = {"unchanged": "検索するフォルダは、変わりません", "would change": "検索するフォルダを、次のように替えます(まだ書いていません)",
            "changed": f"設定を書き直しました: {path}"}[result["result"]]
    print(head)
    for label, key_ in (("source", "keep"), ("足した source" if not args.dry_run else "足す source", "add"),
                        ("外した source" if not args.dry_run else "外す source", "remove")):
        for s in result[key_]:
            print(f"  {label} {s['id']}: {s['root']}")
    if changed and not args.dry_run:
        print(f"前の設定を残しました: {backup}")
        print(f"次は `{command_hint('index')}` で索引を作り直します(変わっていないファイルの埋め込みは使い回します)。")
    print("result: " + result["result"])
    return 0


def cmd_search(args) -> int:
    from .render import to_agent, to_human, to_json
    from .search import Searcher, UnknownSourceError
    from .store import IndexError_, index_error_for_agent

    cfg = _load(args)
    query = " ".join(args.query).strip()
    if not query:
        sys.stderr.write(f"質問を渡してください: {command_hint('search')} \"<質問>\"\n")
        return EXIT_USAGE
    fmt = args.format or ("human" if sys.stdout.isatty() else "agent")
    try:
        resp = Searcher.from_config(cfg).search(query, mode=args.mode, top_k=args.top_k, source_ids=args.source)
    except IndexError_ as e:
        if fmt == "agent":
            sys.stdout.write(index_error_for_agent(e) + "\n")
        else:
            sys.stderr.write(f"{e}\n")
        return EXIT_NO_INDEX
    except UnknownSourceError as e:         # エージェントが読む形(シェルからの検索)では、英語で返す
        sys.stderr.write((e.agent_text() if fmt == "agent" else str(e)) + "\n")
        return EXIT_USAGE
    except ValueError as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    except MemoryError:
        sys.stderr.write((NO_MEMORY_AGENT if fmt == "agent" else NO_MEMORY_HUMAN) + "\n")
        return 1
    if fmt == "json":
        sys.stdout.write(to_json(resp))
    elif fmt == "human":
        sys.stdout.write(to_human(resp))
    else:
        sys.stdout.write(to_agent(resp, args.max_bytes or cfg.search.max_output_bytes, args.line_numbers))
    return 0


def cmd_status(args) -> int:
    from .autoindex import read_state
    from .render import status_agent, status_human
    from .search import Searcher, freshness
    from .store import IndexError_, index_error_for_agent

    cfg = _load(args)
    fmt = args.format or ("human" if sys.stdout.isatty() else "agent")
    try:
        st = Searcher.from_config(cfg).status()
        if args.check:
            st["freshness"] = freshness(cfg)
    except IndexError_ as e:
        sys.stderr.write((index_error_for_agent(e) if fmt == "agent" else str(e)) + "\n")
        return EXIT_NO_INDEX
    st["auto_update"] = read_state(cfg)
    if fmt == "json":
        sys.stdout.write(json.dumps(st, ensure_ascii=False, indent=1) + "\n")
    else:
        sys.stdout.write(status_human(st) if fmt == "human" else status_agent(st))
    return 0


def cmd_references(args) -> int:
    """親フォルダの直下の索引を並べる(質問があれば keyword のヒントも)。検索を取り次ぐ側のツールが、候補を安く
    絞るためのもの。ベクトルは読まない。"""
    from .references import MAX_PAGE_SIZE, PAGE_SIZE, catalog, list_references

    parent = Path(os.path.abspath(os.path.expanduser(args.parent)))
    if not parent.is_dir():
        sys.stderr.write(f"フォルダがありません: {parent}\n")
        return EXIT_USAGE
    query = " ".join(args.query).strip() or None
    if query is not None and len(query.encode("utf-8", "surrogatepass")) > 8_192:
        sys.stderr.write("質問が長すぎます(8,192 バイトまで)\n")
        return EXIT_USAGE
    fmt = args.format or "agent"
    if args.offset < 0:
        sys.stderr.write("--offset は 0 以上です\n")
        return EXIT_USAGE
    if args.limit is None:
        args.limit = PAGE_SIZE
    if args.limit < 1 or (fmt == "agent" and args.limit > MAX_PAGE_SIZE):
        sys.stderr.write(f"--limit は 1 以上です(agent の形では {MAX_PAGE_SIZE} まで)\n")
        return EXIT_USAGE
    try:
        if fmt == "json":
            sys.stdout.write(json.dumps(catalog(parent, query, args.offset, args.limit), ensure_ascii=False, indent=1)
                             + "\n")
        else:
            sys.stdout.write(list_references(parent, query, args.offset, args.limit))
    except (OSError, ValueError) as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    return 0


def cmd_auto_index(args) -> int:
    """hook が切り離して始める差分更新。何が起きても 0 で終わる(経過と結果は .cf/auto-index.log と .json)。"""
    path = None
    try:
        from .autoindex import run

        path = find_config(getattr(args, "config", None))
        if path is None:
            sys.stderr.write("索引(.cf/index.db)が見つかりません。何もしません\n")
            return 0
        run(load_config(path))
    except BaseException as e:      # 設定の誤りなども、セッションを止めない
        try:
            sys.stderr.write(f"自動の差分更新を始められませんでした: {type(e).__name__}: {e}\n")
            if path is not None:
                from .autoindex import release_hook_lock
                release_hook_lock(path.parent)
        except Exception:
            pass
    return 0


def cmd_model(args) -> int:
    from .config import EmbeddingConfig
    from .embed import (MODEL_PRESETS, USE_HINT, ModelUnavailable, download_model, model_files, model_folder,
                        resolve_model)
    from .rerank import RERANKER, check_files, reranker_spec

    path = find_config(getattr(args, "config", None))
    ecfg = load_config(path).embedding if path else EmbeddingConfig()
    only_use = [o for o, given in (("--onnx-file", args.onnx_file), ("--yes", args.yes), ("--no-check", args.no_check))
                if given]
    if only_use and args.action != "use":
        sys.stderr.write(f"{', '.join(only_use)} は model use にだけ使えます\n")
        return EXIT_USAGE
    if args.reranker and (args.model or args.action in ("use", "forget")):
        sys.stderr.write("--reranker は model download と model info にだけ使えます(--model とは一緒に使えません)\n")
        return EXIT_USAGE
    if args.action in ("use", "forget"):
        return _model_folder_command(args, ecfg, path)
    if args.model:
        ecfg.model = args.model
    try:
        spec = reranker_spec(ecfg) if args.reranker else resolve_model(ecfg)
    except ModelUnavailable as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    if args.folder and args.action in ("download", "info"):
        sys.stderr.write(f"model {args.action} はフォルダを受け取りません(手元のモデルを使うときは model use)\n")
        return EXIT_USAGE
    if args.action == "download":
        try:
            # すぐ書き出す(出力をファイルに受ける呼び出し元が、この行で取得の段階を知る)
            folder = download_model(spec, log=lambda s: print(s, flush=True))
        except ModelUnavailable as e:
            sys.stderr.write(f"{e}\n")
            return EXIT_USAGE
        print(f"モデルを置きました: {folder}")
        if args.reranker:
            print("使うには、設定の [search] に rerank = true を書きます(設定を索引に持たせているなら、"
                  f"`{command_hint('index --reconfigure --set search.rerank=true')}`)")
        return 0
    preset = RERANKER if args.reranker else MODEL_PRESETS.get(spec.name)
    print(f"モデル: {spec.name}(版 {spec.revision[:12]}、ライセンス {spec.license or '不明'})")
    if preset:
        size = sum(preset.files[n][0] for n in (spec.onnx_file, spec.tokenizer_file) if n in preset.files)
        print(f"  大きさ: 約 {size / 1e6:.0f} MB" + ("" if args.reranker else f"  次元: {preset.dim}") + f"  {preset.note}")
    origin = {"config": "(設定の [embedding] model_dir)", "user": "(`model use` で指定したフォルダ)"}
    print(f"  置き場: {model_folder(spec)}{origin.get(spec.model_dir_source, '')}")
    try:
        model_files(spec)
        if args.reranker:
            try:
                check_files(spec)
            except ModelUnavailable:
                print("  状態: ファイルはありますが、配布元のものと違うので使いません。置き場のファイルを消して、"
                      f"`{command_hint('model download --reranker')}` で取り直してください")
                return 0
        print("  状態: 手元にあります")
    except ModelUnavailable:
        if args.reranker:
            print(f"  状態: まだありません(`{command_hint('model download --reranker')}` で取得。手元にあれば、"
                  f"{spec.onnx_file} と {spec.tokenizer_file} を上の置き場に置く)")
            return 0
        print(f"  状態: まだありません(`{command_hint('model download')}` で取得。手元にあれば "
              f"`{command_hint(USE_HINT)}`)")
    return 0


EXIT_MODEL_NOT_SAVED = 4             # model use: 確かめると気になる点があったので、覚えなかった(--yes で覚える)


def _model_folder_command(args, ecfg, config_path) -> int:
    """`model use <フォルダ>`: 手元に置いたモデルのフォルダを確かめて、利用者ごとの設定に覚え、使うモデルにする
    (どの作業フォルダにも効く)。`model forget`: 覚えたフォルダを外す。モデルのファイルは消さない。

    終わりに、英語の 1 行(result: ...)を出す。端末の文字コードで日本語が読めないエージェントのため。
    終了コードは 0 が覚えた・外した、2 が覚えられない(パス・ファイル・読み込み)、4 が気になる点があって覚えて
    いない(--yes で覚える)。"""
    from dataclasses import replace

    from .config import EmbeddingConfig
    from .embed import DEFAULT_MODEL, ModelUnavailable, probe_model_folder, resolve_model, save_user_model_dir

    if args.action == "forget":
        if args.folder:
            sys.stderr.write("model forget はフォルダを受け取りません(--model でモデルを選びます)\n")
            return EXIT_USAGE
        try:
            spec = resolve_model(replace(ecfg, model=args.model or ecfg.model, model_dir="", onnx_file=""))
            written = save_user_model_dir(spec.name, None) if spec.model_dir_source == "user" else None
        except ModelUnavailable as e:
            sys.stderr.write(f"{e}\n")
            return EXIT_USAGE
        if written is None:
            print(f"{spec.name} には、`model use` で覚えたフォルダがありません")
            print("result: nothing to forget")
        else:
            print(f"{spec.name} のフォルダ {spec.model_dir} を外しました(ファイルは消していません。設定: {written})")
            print("result: forgotten")
        return 0
    if not args.folder:
        sys.stderr.write("モデルのフォルダを渡してください: " + command_hint('model use "<フォルダ>"') + "\n")
        return EXIT_USAGE
    # 覚えるのは、名指ししたモデル(無ければ作業フォルダの設定のモデル、前に `model use` で選んだモデル、既定の
    # モデルの順)。--model を付けずに渡し直すと、今のモデルのフォルダを置き換える
    try:
        spec, located, onnx_file, dim, notes = probe_model_folder(
            ecfg, args.folder, model=args.model or "", onnx_file=args.onnx_file or "", check=not args.no_check,
            log=lambda line: print(line, flush=True))
    except ModelUnavailable as e:
        sys.stderr.write(f"{e}\n")
        print("result: not saved (error)")
        return EXIT_USAGE
    for n in notes:
        print(f"  注意: {n}")
    if notes and not args.yes:
        print("確かめると、上の気になる点がありました。覚えていません。このフォルダでよければ、--yes を付けて"
              "もう一度実行します")
        print("result: not saved (warnings; run again with --yes to save)")
        return EXIT_MODEL_NOT_SAVED
    try:
        before = resolve_model(EmbeddingConfig()).name
    except ModelUnavailable:
        before = ""
    try:
        written = save_user_model_dir(spec.name, str(located.folder), onnx_file)
    except ModelUnavailable as e:
        sys.stderr.write(f"{e}\n")
        print("result: not saved (error)")
        return EXIT_USAGE
    print(f"{spec.name} のフォルダを覚えました: {located.folder}" + (f"(ONNX: {onnx_file})" if onnx_file else "") +
          (f"(埋め込みの次元 {dim})" if dim else ""))
    print(f"  設定: {written}(この PC のすべての作業フォルダで、このモデルを使います。外すときは "
          f"`{command_hint('model forget')}`)")
    if ecfg.model_dir and config_path:
        print(f"  注意: {config_path} の [embedding] model_dir({ecfg.model_dir})が先に使われます。"
              "この作業フォルダでこのフォルダを使うときは、その行を消してください")
    try:
        after = resolve_model(EmbeddingConfig()).name
    except ModelUnavailable:
        after = before
    if before and after != before:
        print(f"  注意: 設定に model の無い作業フォルダのモデルが、{before} から {after} に変わりました。そこの索引は、"
              f"`{command_hint('index')}` で作り直します(作り直すまで、検索は keyword だけになります)")
    if ecfg.model and ecfg.model != spec.name and config_path:
        print(f"  注意: {config_path} の [embedding] model は {ecfg.model} です。この作業フォルダでは、そちらを使います")
    print("result: saved" + (" (model " + spec.name + ")" if spec.name != DEFAULT_MODEL else ""))
    return 0


def cmd_eval(args) -> int:
    from .evalkit.runner import main as eval_main
    return eval_main(args)


def cmd_validate(args) -> int:
    from .evalkit.validate import main as validate_main
    return validate_main(args)


def cmd_serve(args) -> int:
    try:
        from .mcp_server import serve
    except ImportError as e:     # 標準入力を読む前に終わる(標準出力には何も書かない)
        if (getattr(e, "name", None) or "").split(".")[0] == __package__:
            raise                # 道具そのものの誤り(依存を読めないのではない)。traceback を残す
        sys.stderr.write(f"検索に要るパッケージを読めません({type(e).__name__}: {e})。入れ直してください\n")
        return EXIT_IMPORT_FAILED
    return serve(config=args.config)


def _bare_workspace(args) -> Path:
    """用意の前の画面に出す作業フォルダ。--workspace、設定(索引)のあるフォルダ、今のフォルダの順。索引は開かない。"""
    if args.workspace:
        return Path(args.workspace).resolve()
    try:
        path = find_config(args.config)
    except ConfigError:
        path = None
    if path is None:
        return Path.cwd()
    try:
        return Path(load_config(path).workspace)
    except Exception:              # 読めない設定。置き場から決める(.cf の親)
        folder = Path(path).resolve().parent
        return folder.parent if folder.name == ".cf" else folder


def cmd_ui(args) -> int:
    """人が使う検索の画面(webui.py)。索引が無ければ、search と同じく 3 で終わる。
    入口(ctxf.py)が、用意(setup)の前の画面として起こしたとき(環境変数 CF_UI_BARE)は、索引を開かずに、
    標準ライブラリだけで動く画面を出す(画面から用意を始められる。0.7.5 から)。"""
    from .webui import UI_BARE_ENV, UI_RESTARTED_ENV, run

    if args.port < 0 or args.port > 65535:
        sys.stderr.write("--port は 0〜65535 です(0 なら空いている番号)\n")
        return EXIT_USAGE
    if args.idle_minutes < 0:
        sys.stderr.write("--idle-minutes は 0 以上です(0 なら使わなくても終わらない)\n")
        return EXIT_USAGE
    bare = os.environ.get(UI_BARE_ENV)
    if bare:
        try:
            return run(None, port=args.port, as_json=args.json, open_browser=not args.no_open,
                       idle_minutes=args.idle_minutes, parent_pid=args.parent_pid,
                       workspace=_bare_workspace(args), bare=bare)
        except OSError as e:
            sys.stderr.write(f"検索の画面のサーバーを起動できませんでした: {e}\n")
            return 1
    from .store import IndexError_

    def load(path):
        """設定を読む。索引に持たせた設定を読めない(索引が壊れている)ときは None(呼ぶ側が、索引を読めないときの
        3 で終わる。0.8.0 までは、使い方の誤りの 2 で終わり、拡張が、作り直しの案内を出せなかった)。"""
        try:
            return load_config(path)
        except ConfigError as e:
            if Path(path).suffix.lower() == ".toml":
                raise
            sys.stderr.write(f"{e}\n")
            return None

    cfg, workspace = None, None
    if args.workspace:
        # 索引がまだ無くても開く(設定の表示から索引を作れる)。あれば、その索引で開く
        from .config import CONFIG_DIR_NAME, CONFIG_FILE_NAME, INDEX_FILE_NAME
        if args.config or os.environ.get("CF_CONFIG"):
            raise ConfigError("--workspace と --config / CF_CONFIG は同時に使えません")
        workspace = Path(args.workspace).resolve()
        if not workspace.is_dir():
            sys.stderr.write(f"作業フォルダがありません: {workspace}\n")
            return EXIT_USAGE
        cf = workspace / CONFIG_DIR_NAME
        path = next((q for q in (cf / CONFIG_FILE_NAME, cf / INDEX_FILE_NAME) if q.is_file()), None)
        if path is not None:
            loaded = load(path)
            if loaded is None:
                return EXIT_NO_INDEX
            if loaded.index_path.is_file():
                cfg, workspace = loaded, None
    else:
        path = find_config(args.config)
        if path is None and os.environ.get(UI_RESTARTED_ENV) == "1":
            # 用意の前の画面から、用意が済んで起こし直された。その画面に出していた作業フォルダで続ける
            # (索引はまだ無い。設定の表示から作れる。0.8.0 までは、ここで 3 で終わり、開いていた画面が閉じた)
            workspace = _bare_workspace(args)
        elif path is None:
            sys.stderr.write("索引(.cf/index.db)が見つかりません。作業フォルダで "
                             f"`{command_hint('index <フォルダ> [<フォルダ> ...]')}` を実行するか、"
                             "--config で場所を指定してください(`ui --workspace <フォルダ>` なら、索引が無くても"
                             "開き、画面から作れます)\n")
            return EXIT_NO_INDEX
        else:
            cfg = load(path)
            if cfg is None:
                return EXIT_NO_INDEX
    try:
        return run(cfg, port=args.port, as_json=args.json, open_browser=not args.no_open,
                   idle_minutes=args.idle_minutes, parent_pid=args.parent_pid, workspace=workspace)
    except IndexError_ as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_NO_INDEX
    except OSError as e:                 # 番号が使われているなど
        sys.stderr.write(f"検索の画面のサーバーを起動できませんでした: {e}\n")
        return 1


def cmd_copilot(args) -> int:
    from .copilot_reg import main as copilot_main
    return copilot_main(args)


def cmd_wizard(args) -> int:
    from .wizard import main as wizard_main
    return wizard_main(args)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ctxf", description="コードと設計文書から、自然文の質問で根拠の箇所を探す検索の道具",
                                 allow_abbrev=False)
    ap.add_argument("--version", action="version", version=f"context-foundation {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<コマンド>")

    def common(p):
        p.add_argument("--config", help="設定ファイル、.cf フォルダ、またはその親フォルダ(省くと作業フォルダから親へ探す)")

    p = sub.add_parser("init", help="作業フォルダに設定(.cf/config.toml)を作る。検索したいフォルダを並べる",
                       allow_abbrev=False)
    p.add_argument("folders", nargs="+", help="検索したいフォルダ(エンジンのソース、参考にするアプリ、設計文書 など)")
    p.add_argument("--workspace", help="作業フォルダ(省くと今のフォルダ。Copilot を起動するフォルダ)")
    p.add_argument("--force", action="store_true", help="設定がすでにあっても書き直す")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("migrate", help="以前の設定を索引に移し、config.toml をバックアップする",
                       allow_abbrev=False)
    common(p)
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("sources", help="検索するフォルダ(設定の [[source]])を見る・替える", allow_abbrev=False)
    common(p)
    p.add_argument("--workspace", help="設定を探し始めるフォルダ(省くと今のフォルダ)")
    p.add_argument("--set", nargs="+", metavar="フォルダ",
                   help="検索するフォルダを、並べたものに替える([[source]] だけを書き直す。ほかの設定は変えない)")
    p.add_argument("--dry-run", action="store_true", help="--set で、書かずに、何が変わるかだけを出す")
    p.add_argument("--json", action="store_true", help="1 行の JSON で出す")
    p.set_defaults(func=cmd_sources)

    p = sub.add_parser("index", help="索引を作る(設定は索引に保存し、変わっていない passage の埋め込みを使い回す)",
                       allow_abbrev=False)
    common(p)
    p.add_argument("folders", nargs="*", help="検索対象のフォルダ(新規作成時、省くと作業フォルダ全体)")
    p.add_argument("--workspace", help="索引を置く作業フォルダ(省くと今のフォルダ)")
    p.add_argument("--reconfigure", action="store_true", help="既存索引の対象や設定の変更を明示する")
    p.add_argument("--include", action="append", help="含めるパターン(繰り返せる。全 source に適用)")
    p.add_argument("--exclude", action="append", help="除外するパターン(繰り返せる。全 source に適用)")
    p.add_argument("--model-dir", help="手元の埋め込みモデルのフォルダ")
    auto = p.add_mutually_exclusive_group()
    auto.add_argument("--auto-update", dest="auto_update", action="store_true", default=None,
                      help="セッション開始時の自動更新を有効にする")
    auto.add_argument("--no-auto-update", dest="auto_update", action="store_false",
                      help="セッション開始時の自動更新を無効にする")
    p.add_argument("--set", dest="settings", action="append", default=[], metavar="SECTION.KEY=VALUE",
                   help="保存設定を TOML 値で上書き(繰り返せる。例: --set search.top_k=12、--set \"source.docs.exclude=['**/old/**']\")")
    p.add_argument("--full", action="store_true", help="前の索引の分割と埋め込みも、途中までの埋め込み(.partial)も使い回さず、すべて分け直し、埋め込み直す")
    p.add_argument("--no-embed", action="store_true", help="埋め込みを作らない(keyword だけの索引。前の索引の埋め込みは捨てる)")
    p.add_argument("--download", action="store_true", help="埋め込みモデルが無ければ、先に取得する")
    p.add_argument("--require-embedding", action="store_true", help="モデルが無いとき、keyword だけで作らずに止まる")
    p.add_argument("--revision", default="", help="コーパスの版(コミットやチェンジリストの番号)。索引に記録する")
    p.add_argument("--snapshot", action="store_true",
                   help="ソースを後で外せる保存用索引にする(自動更新しない。検索結果は作成時の内容)")
    p.add_argument("--replace-snapshot", action="store_true",
                   help="既存の保存用索引を明示して置き換える(ソースが一部だけなら索引も一部になる)")
    p.add_argument("--quiet", action="store_true", help="途中の進み具合を出さない")
    p.add_argument("--json", action="store_true", help="結果(統計と所要時間)を JSON で出す")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("auto-index", help="差分更新を 1 回流す(セッションの始まりに hook が裏で使う。変わっていなければ何もしない)",
                       allow_abbrev=False)
    common(p)
    p.set_defaults(func=cmd_auto_index)

    p = sub.add_parser("search", help="検索する", allow_abbrev=False)
    common(p)
    p.add_argument("query", nargs="+", help="質問(自然文でよい。日本語も可)")
    p.add_argument("--mode", choices=MODES, help="検索の方法(省くと設定の値。既定は hybrid)")
    p.add_argument("--top-k", type=int, help="返す passage の数(既定 8)")
    p.add_argument("--source", action="append", default=[], metavar="ID", help="この source だけを探す(繰り返せる)")
    p.add_argument("--format", choices=("agent", "human", "json"),
                   help="出力の形(省くと、端末なら human、そうでなければ agent)")
    p.add_argument("--max-bytes", type=int, help="agent の形の出力の上限(既定 12000、最大 18000)")
    p.add_argument("--line-numbers", action="store_true", help="agent の形で、本文に行番号を付ける")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("status", help="索引の版・件数・作成日時", allow_abbrev=False)
    common(p)
    p.add_argument("--format", choices=("agent", "human", "json"))
    p.add_argument("--check", action="store_true",
                   help="索引の後に変わった・増えた・消えたファイルを数える(フォルダを歩いて読むので、大きいと時間がかかる)")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("references", help="親フォルダの直下の索引を並べる(質問があれば keyword のヒントも。ベクトルは読まない)",
                       allow_abbrev=False)
    p.add_argument("parent", help="索引を持つフォルダが並んだ親フォルダ(直下だけを見る)")
    p.add_argument("query", nargs="*", help="質問(省くとヒントを出さない)")
    p.add_argument("--offset", type=int, default=0, help="何番目のフォルダから並べるか(既定 0)")
    p.add_argument("--limit", type=int, help="1 回に並べる数(既定 20。agent の形では 30 まで)")
    p.add_argument("--format", choices=("agent", "json"), help="出力の形(既定は agent。英語の文)")
    p.set_defaults(func=cmd_references)

    p = sub.add_parser("eval", help="評価を回して要約を書く(検索だけの手法)。別に取った結果も並べる",
                       allow_abbrev=False)
    common(p)
    p.add_argument("--cases", required=True, help="cases.jsonl")
    p.add_argument("--out", required=True, help="結果を書くフォルダ(results.jsonl・runs.jsonl・summary.md・summary.json)")
    p.add_argument("--methods", default="keyword,semantic,hybrid", help="回す手法(, 区切り。none で回さない)")
    p.add_argument("--top-k", type=int, default=10, help="記録する passage の数(既定 10)")
    p.add_argument("--import", dest="imports", action="append", default=[], metavar="results.jsonl",
                   help="別に取った results.jsonl を取り込んで、同じ要約に並べる(繰り返せる)")
    p.add_argument("--import-runs", action="append", default=[], metavar="runs.jsonl",
                   help="取り込む結果の、実行ごとの情報(繰り返せる)")
    p.add_argument("--baseline", default="agent_grep", help="相対の条件で比べる、既存の手順の手法の名前")
    p.add_argument("--candidate", default="hybrid,agent_cf",
                   help="しきい値で判定する手法(, 区切り。実行の前に決めておく。既定は hybrid,agent_cf)")
    p.add_argument("--split", choices=("eval", "tune", "all"), default="eval",
                   help="使う質問(既定は eval。調整のときは tune)")
    p.add_argument("--run-id", help="この実行の名前(省くと日時から作る)")
    p.add_argument("--corpus-revision", default="", help="コーパスの版(コミットやチェンジリストの番号など)")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("validate", help="cases.jsonl / results.jsonl / runs.jsonl を検査する", allow_abbrev=False)
    common(p)
    p.add_argument("--cases", help="cases.jsonl")
    p.add_argument("--results", action="append", default=[], help="results.jsonl(繰り返せる)")
    p.add_argument("--runs", action="append", default=[], help="runs.jsonl(繰り返せる)")
    p.add_argument("--check-corpus", action="store_true",
                   help="expected_evidence の source_id・パス・行が、設定のコーパスにあるかも確かめる")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("serve", help="読み取り専用の MCP サーバー(stdio)", allow_abbrev=False)
    common(p)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("ui", help="人が使う検索の画面(127.0.0.1 だけの HTTP サーバー。モデルは呼ばない)",
                       allow_abbrev=False)
    common(p)
    p.add_argument("--workspace", help="この作業フォルダで開く。索引がまだ無くても開き、画面から作れる")
    p.add_argument("--port", type=int, default=0, help="待ち受ける番号(既定 0: 空いている番号)")
    p.add_argument("--no-open", action="store_true", help="ブラウザーを開かない")
    p.add_argument("--json", action="store_true",
                   help='用意ができたら、標準出力に 1 行の JSON {"url", "port", "pid"} を書く(拡張が読む)')
    p.add_argument("--idle-minutes", type=float, default=30.0,
                   help="この分数のあいだ使われなければ終わる(既定 30。0 なら終わらない)")
    p.add_argument("--parent-pid", type=int, help="このプロセスが終わったら、一緒に終わる")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("model", help="埋め込みモデルの取得と確認", allow_abbrev=False)
    common(p)
    p.add_argument("action", choices=("download", "info", "use", "forget"),
                   help="download: 取得する / info: 確かめる / use <フォルダ>: 手元に置いたモデルを使う / forget: use を外す")
    p.add_argument("folder", nargs="?", help="use: モデルのフォルダ(ONNX と tokenizer.json が入ったもの)")
    p.add_argument("--model", help="モデルの名前(省くと設定か既定のもの)")
    p.add_argument("--reranker", action="store_true", help="download・info: 検索結果を並べ直すモデル([search] rerank で使う)")
    p.add_argument("--no-check", action="store_true", help="use: モデルを読み込んで確かめるのを省く")
    p.add_argument("--onnx-file", help="use: 既定と違う名前の ONNX(フォルダからの相対パス。量子化したものなど)")
    p.add_argument("--yes", action="store_true", help="use: 確かめて気になる点があっても覚える")
    p.set_defaults(func=cmd_model)

    p = sub.add_parser("copilot", help="Copilot CLI・アプリへの登録と解除", allow_abbrev=False)
    p.add_argument("action", choices=("register", "unregister", "status"))
    p.add_argument("--mcp", action="store_true", help="何もしない(0.3 から、MCP サーバーはプラグインに入っている。前の指定を受け取るだけ)")
    p.add_argument("--yes", action="store_true", help="確認を尋ねない")
    p.set_defaults(func=cmd_copilot)

    p = sub.add_parser("wizard", help=".bat から呼ぶ、対話の形", allow_abbrev=False)
    p.add_argument("action", choices=("setup", "index", "search", "ui", "eval"))
    p.set_defaults(func=cmd_wizard)
    return ap


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    # Python 3.11 の argparse は、オプションの後ろに来た省ける位置引数(`model use --model <名前> <フォルダ>` の
    # フォルダ)を受け取らずに余りにする(3.12 からは受け取る)。その 1 つだけを、受け取ったものとして扱う
    if (len(extra) == 1 and not extra[0].startswith("-") and getattr(args, "func", None) is cmd_model
            and args.folder is None):
        args.folder, extra = extra[0], []
    # `references <親> --format json <質問>` のように、オプションの後ろに来た質問の語も、質問として受け取る
    if extra and getattr(args, "func", None) is cmd_references and not any(e.startswith("-") for e in extra):
        args.query, extra = list(args.query) + extra, []
    if extra:
        parser.error("unrecognized arguments: " + " ".join(extra))
    try:
        return int(args.func(args) or 0)
    except ConfigError as e:
        sys.stderr.write(f"{e}\n")
        return EXIT_USAGE
    except KeyboardInterrupt:
        sys.stderr.write("中断しました\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
