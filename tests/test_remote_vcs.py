"""手元にソースを置かない VCS(Perforce をサーバーから直接読むリモートアクセスツールなど)からの使い方(方式 A)。

取り次ぐ側のツール(このリポジトリの外)は、索引だけのフォルダ(例 dev\\cf\\AppA\\.cf)を持つ。索引づくりは
「コードと文書を一時的に dev\\cf\\AppA\\ に書き出す → index --workspace <dir> --snapshot --revision "<depot>@<CL>"
→ 書き出したファイルを消す」。検索は `search --config <dir> --format json` で、結果の path を depot のパスに
直して返す。候補の絞り込みは `references <親> <質問> --format json`。ここでは、その流れが道具の側で通ることを
確かめる(VCS は操作しない)。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from test_mcp_cli import run_cli

DEPOT = "//depot/AppA/..."


def export(app: Path, version: str) -> None:
    """取り次ぐ側のツールが、depot のコードと文書を一時的に書き出すところ。"""
    (app / "Source" / "Net").mkdir(parents=True, exist_ok=True)
    (app / "Docs").mkdir(parents=True, exist_ok=True)
    (app / "Source" / "Net" / "PacketQueue.cpp").write_text(
        "// Queues outgoing packets and retries them when the link drops.\n"
        "void PacketQueue::RetryOnDisconnect(int attempts) {\n"
        f"    // RemoteNeedle{version}\n"
        "    for (int i = 0; i < attempts; ++i) { Resend(); }\n"
        "}\n", encoding="utf-8")
    (app / "Docs" / "network.md").write_text(
        f"# Network\n\nPackets are retried on disconnect (RemoteNeedle{version}).\n", encoding="utf-8")


def remove_export(app: Path) -> None:
    """書き出したファイルを消す(.cf だけを残す)。"""
    for item in app.iterdir():
        if item.name == ".cf":
            continue
        shutil.rmtree(item) if item.is_dir() else item.unlink()


def search_json(config: Path, query: str, cwd: Path) -> dict:
    r = run_cli("search", "--config", str(config), "--format", "json", "--mode", "keyword", query, cwd=cwd)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_snapshot_index_of_exported_files_answers_after_they_are_removed(tmp_path):
    parent = tmp_path / "dev" / "cf"
    app = parent / "AppA"
    app.mkdir(parents=True)
    (parent / "AppB").mkdir()                                  # まだ索引の無いアプリ

    # 初回: フォルダを渡さない(作業フォルダ全体が対象。.cf は既定で入らない)
    export(app, "123")
    r = run_cli("index", "--workspace", str(app), "--snapshot", "--revision", f"{DEPOT}@123", "--quiet",
                "--no-embed", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    remove_export(app)
    assert sorted(p.name for p in app.iterdir()) == [".cf"]

    found = search_json(app, "RetryOnDisconnect RemoteNeedle123", tmp_path)
    assert found["index"]["revision"] == f"{DEPOT}@123" and found["index"]["snapshot"] is True
    top = found["passages"][0]
    assert top["path"] == "Source/Net/PacketQueue.cpp"         # アプリのルートからの相対(/ 区切り)
    assert top["start_line"] >= 1 and top["end_line"] >= top["start_line"]
    assert "RemoteNeedle123" in top["text"]                    # ソースが無くても、索引作成時の本文
    assert any(p["path"] == "Docs/network.md" for p in found["passages"])
    assert "roots" not in found                                # JSON に roots は出ない
    # depot のパスへの直し方(取り次ぐ側のツールがすること)の例
    assert DEPOT[:-3] + top["path"] == "//depot/AppA/Source/Net/PacketQueue.cpp"

    # 更新: すべてを書き出し直し、CL を上げて作り直す
    export(app, "456")
    r = run_cli("index", "--workspace", str(app), "--snapshot", "--replace-snapshot", "--revision", f"{DEPOT}@456",
                "--quiet", "--no-embed", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    remove_export(app)
    found = search_json(app, "RetryOnDisconnect RemoteNeedle456", tmp_path)
    assert found["index"]["revision"] == f"{DEPOT}@456"
    assert "RemoteNeedle456" in found["passages"][0]["text"]
    assert not any("RemoteNeedle123" in p["text"] for p in found["passages"])
    # --config には .cf フォルダそのものも渡せる
    assert search_json(app / ".cf", "RemoteNeedle456", tmp_path)["index"]["revision"] == f"{DEPOT}@456"

    # .cf ごと別の場所へ写しても引ける
    moved = tmp_path / "elsewhere" / "AppA"
    moved.mkdir(parents=True)
    shutil.copytree(app / ".cf", moved / ".cf")
    found = search_json(moved, "RetryOnDisconnect RemoteNeedle456", tmp_path)
    assert found["passages"][0]["path"] == "Source/Net/PacketQueue.cpp"
    assert "RemoteNeedle456" in found["passages"][0]["text"]

    # 候補の絞り込み: 親フォルダの直下から、keyword だけで
    r = run_cli("references", str(parent), "RetryOnDisconnect", "--format", "json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    catalog = json.loads(r.stdout)
    by_name = {Path(e["directory"]).name: e for e in catalog["entries"]}
    assert catalog["total"] == 2 and set(by_name) == {"AppA", "AppB"}
    a = by_name["AppA"]
    assert (a["state"], a["snapshot"], a["revision"], a["matched"]) == ("indexed", True, f"{DEPOT}@456", True)
    assert a["hints"][0]["path"] == "Source/Net/PacketQueue.cpp"
    assert by_name["AppB"]["state"] == "not_indexed"


def test_a_partial_export_makes_a_partial_index(tmp_path):
    """一部だけを書き出して作り直すと、索引も一部になる(文書に書く注意を確かめる)。"""
    app = tmp_path / "cf" / "AppA"
    app.mkdir(parents=True)
    export(app, "1")
    assert run_cli("index", "--workspace", str(app), "--snapshot", "--revision", f"{DEPOT}@1", "--quiet",
                   "--no-embed", cwd=tmp_path).returncode == 0
    remove_export(app)
    (app / "Docs").mkdir()
    (app / "Docs" / "network.md").write_text("# Network\n\nOnly docs (RemoteNeedle2).\n", encoding="utf-8")
    r = run_cli("index", "--workspace", str(app), "--snapshot", "--replace-snapshot", "--revision", f"{DEPOT}@2",
                "--quiet", "--no-embed", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    remove_export(app)
    found = search_json(app, "RetryOnDisconnect PacketQueue", tmp_path)
    assert not any(p["path"].startswith("Source/") for p in found["passages"])
