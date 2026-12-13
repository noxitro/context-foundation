"""プラグインとして入れた人の道筋を、まっさらな環境で通しで確かめる(CI から呼ぶ。手元でも動く)。

  検索の画面からの用意(用意の前の画面 → POST /api/setup → 同じ URL のまま本来の画面に替わる)
  → setup(済んでいることを確かめる。モデルは取得しない)→ model download → init → index → search → eval
  → MCP サーバー → 始めの 1 文 → 道具の後の hook(postToolUse。別のフォルダの索引を知らせる)
  → 検索の画面からの索引づくりとフォルダの変更(POST /api/index。画面のボタンと同じ要求)
  → /context-find(Copilot CLI の拡張。node があるときだけ。SDK は偽物に差し替える)

テスト(pytest)は、埋め込みモデルの実物を使わない。ここでは、実物のモデルを取得して、テスト用の小さな
コーパス(tests/fixtures)で、検索が答えを上位に出すところまでを見る。標準ライブラリだけで動く。

usage: python plugin_smoke.py [--skip-setup]
  環境変数 CF_HOME(利用者ごとの置き場)を、空の一時フォルダに向けてから動かす。向けていないと、ふだんの
  置き場を書き換えないように、何もせずに止まる。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# プラグインとして写される形に近づける: 隣に .venv の無い写しを作り、そこから入口を動かす
PLUGIN_FILES = ("ctxf.py", "pyproject.toml", "plugin.json", "mcp.json")
PLUGIN_DIRS = ("src", "skills", "com.github.copilot")
QUESTION = "GPU のバッファをまとめて確保しておき、解放されたものを使い回している処理はどこですか"
EXPECTED_PATH = "Render/BufferPool.cpp"
# tests/fixtures の質問で、実物のモデルの hybrid が上位 5 件に根拠を出す割合の下限。手元の実測は 0.80
# (keyword・semantic も同じ)。OS による計算のわずかな差で 1 問動いても落ちないよう、1 問分の余裕を見る
HIT5_FLOOR = 0.7
# /context-find を試すための、偽の Copilot の SDK(コマンドを globalThis に置き、知らせを標準出力に出す)と、
# コマンドを呼んで終わるまで待つ取り次ぎ。本物の SDK は Copilot CLI が渡すので、ここでは動かせない。
# SDK の名前とコマンドの置き場は版で違う(Copilot CLI 1.0.113 からは @microsoft/copilot-sdk の interaction.commands、
# 1.0.112 まで と GitHub Copilot app は @github/copilot-sdk の commands)。偽物も、その版の置き場だけを読む。
# ダイアログ(ui.elicitation)は、呼ばれたら落とす(0.8.0 から、拡張はダイアログを出さない)
SDK_KINDS = {"@github/copilot-sdk": "opts.commands", "@microsoft/copilot-sdk": "opts.interaction?.commands"}
FAKE_SDK = """export async function joinSession(opts) {
  globalThis.__commands = __COMMANDS__;
  return {
    capabilities: { ui: { elicitation: true } },
    ui: { elicitation: async () => { throw new Error("the extension opened a dialog"); } },
    getEvents: async () => [{ type: "session.start", data: { context: { cwd: process.env.FAKE_CWD } } }],
    log: async (m, o) => { console.log(`[${o?.level ?? "info"}] ${m}`); },
  };
}
"""
DRIVER = """import { pathToFileURL } from "node:url";
await import(pathToFileURL(process.argv[2]).href);
console.log(`[commands] ${globalThis.__commands.map((c) => c.name).join(",")}`);
globalThis.__commands.find((c) => c.name === process.argv[3]).handler({ args: process.argv[4] ?? "" });
"""

def run(cmd, **kw) -> subprocess.CompletedProcess:
    t = time.time()
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    print(f"$ {' '.join(Path(str(c)).name if os.sep in str(c) else str(c) for c in cmd[:6])} ... "
          f"-> {p.returncode} ({time.time() - t:.1f}s)", flush=True)
    return p


def check(ok: bool, what: str, detail: str = "") -> None:
    print(("  ok: " if ok else "  FAILED: ") + what, flush=True)
    if not ok:
        if detail:
            print(detail[-3000:])
        raise SystemExit(1)


def stored_roots(workspace: Path) -> list[str]:
    """索引(.cf/index.db)に持たせた設定の、検索するフォルダ(source の root)を並べて返す。"""
    import sqlite3
    from contextlib import closing

    index = (workspace / ".cf" / "index.db").resolve()
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()
    return sorted(s["root"] for s in json.loads(row[0])["data"]["source"])


def mcp_call(proc: subprocess.Popen, mid: int, method: str, params: dict | None = None) -> dict:
    proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n")
                     .encode("utf-8"))
    proc.stdin.flush()
    return json.loads(proc.stdout.readline().decode("utf-8"))


class Page:
    """検索の画面のサーバー(ctxf.py ui)を起こし、画面と同じ要求を送る。拡張が起こすのと同じ引数で起こす。"""

    def __init__(self, ctxf: list, workspace: Path, env: dict, log: Path):
        self.log = log
        self.err = open(log, "w", encoding="utf-8")
        self.proc = subprocess.Popen([str(c) for c in (*ctxf, "ui", "--json", "--no-open", "--workspace", workspace)],
                                     stdout=subprocess.PIPE, stderr=self.err, env=env)
        line = self.proc.stdout.readline().decode("utf-8")
        try:
            self.info = json.loads(line)
        except ValueError:
            self.stop()
            check(False, "検索の画面のサーバーが、用意できたことを 1 行の JSON で知らせる", line + self.tail())
        self.base, _, self.token = self.info["url"].partition("/?t=")

    def tail(self) -> str:
        self.err.flush()
        return self.log.read_text(encoding="utf-8", errors="replace")[-2000:]

    def call(self, path: str, body: dict | None = None) -> dict:
        # ページの中からの要求と同じ頭(合言葉と Origin)を付ける
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode("utf-8"),
                                     headers={"X-CF-Token": self.token, "Origin": self.base,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def wait(self, done, what: str, seconds: float = 900) -> dict:
        """done(status) が真になるまで /api/status を引く。サーバーの入れ替わりの間のつながらなさは待つ。"""
        end, last = time.time() + seconds, None
        while time.time() < end:
            try:
                last = self.call("/api/status")
                if done(last):
                    return last
            except (urllib.error.URLError, OSError, ValueError):
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(1)
        check(False, what, json.dumps(last, ensure_ascii=False)[-1500:] + "\n" + self.tail())
        return {}

    def stop(self) -> None:
        # 入口(見張り役)と、その下のサーバーを止める。切り離して動く索引づくり・用意は、止めない
        if self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            else:
                try:
                    os.kill(int(self.info.get("pid", 0)) or self.proc.pid, signal.SIGTERM)
                except (OSError, AttributeError):
                    self.proc.terminate()
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc.stdout.close()
        self.err.close()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):          # Windows の既定の文字コードでも、日本語の知らせを出せるように
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if not os.environ.get("CF_HOME"):
        print("CF_HOME を、空の一時フォルダに向けてから動かしてください(ふだんの置き場を書き換えないため)")
        return 2
    env = dict(os.environ)
    env.pop("CF_PYTHON", None)
    env.pop("CF_CONFIG", None)
    work = Path(tempfile.mkdtemp(prefix="cf-smoke-"))
    plugin, ws, corpus = work / "plugin", work / "workspace", work / "corpus"
    plugin.mkdir()
    ws.mkdir()
    for name in PLUGIN_FILES:
        shutil.copy2(REPO / name, plugin / name)
    for name in PLUGIN_DIRS:
        shutil.copytree(REPO / name, plugin / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "tests" / "fixtures" / "corpus", corpus)
    ctxf = [sys.executable, "-I", plugin / "ctxf.py"]

    ws2 = work / "workspace2"            # 検索の画面から用意と索引づくりをする作業フォルダ(索引はまだ無い)
    ws2.mkdir()
    shutil.copytree(corpus / "engine", ws2 / "engine")
    shutil.copytree(corpus / "docs", ws2 / "docs")
    if "--skip-setup" not in sys.argv:
        # 用意がまだの PC でも画面は開き、画面のボタン(POST /api/setup)で用意が始まる。済むと、同じ URL のまま、
        # 仮想環境の python で動く本来の画面に替わる(0.7.5 から。0.8.0 で /context-setup を無くした後の道)
        page = Page(ctxf, ws2, env, work / "ui-setup.log")
        try:
            st = page.call("/api/status")
            check(st.get("runtime") is False, "用意がまだでも、検索の画面が開く(用意の前の画面)", json.dumps(st)[:500])
            started = page.call("/api/setup", {})
            check(started.get("started") is True, "画面から、用意が始まる", json.dumps(started)[:500])
            st = page.wait(lambda s: s.get("runtime") is True, "用意が済むと、同じ URL のまま本来の画面に替わる")
            check(st.get("no_index") is True, "用意の後の画面は、索引がまだ無い作業フォルダとして開く", json.dumps(st)[:500])
        finally:
            page.stop()
        p = run([*ctxf, "setup"], env=env)
        models = Path(env["CF_HOME"]) / "models"
        had_model = models.is_dir() and any(models.rglob("*.onnx"))      # CI のキャッシュから戻したもの
        check(p.returncode == 0 and "Python のパッケージ:" in p.stdout
              and ("埋め込みモデル: 入っています" if had_model else "埋め込みモデル: インストールされていません") in p.stdout,
              "setup が、画面から済ませた用意を確かめ、埋め込みモデルは取得せずに有無を知らせる", p.stdout + p.stderr)
        # モデルは、利用者が確かめたうえで自分で取得するもの。ここでは、その手順(model download)を流す
        p = run([*ctxf, "model", "download"], env=env)
        check(p.returncode == 0, "model download が、埋め込みモデルを取得する", p.stdout + p.stderr)
    p = run([*ctxf, "where"], env=env)
    check(p.returncode == 0 and "(runtime)" in p.stdout, "入口が、利用者ごとの置き場の仮想環境を使う", p.stdout)

    p = run([*ctxf, "init", corpus / "engine", corpus / "app", corpus / "docs", "--workspace", ws], env=env)
    check(p.returncode == 0 and (ws / ".cf" / "config.toml").is_file(), "init が、設定を作る", p.stdout + p.stderr)
    p = run([*ctxf, "index", "--config", ws, "--require-embedding"], env=env)
    check(p.returncode == 0 and (ws / ".cf" / "index.db").is_file(), "index が、埋め込みつきの索引を作る",
          p.stdout + p.stderr)

    p = run([*ctxf, "search", QUESTION, "--config", ws, "--format", "json"], env=env)
    check(p.returncode == 0, "search が動く", p.stdout + p.stderr)
    found = json.loads(p.stdout)
    top5 = [x["path"] for x in found["passages"][:5]]
    check(found["mode"] == "hybrid" and EXPECTED_PATH in top5,
          f"日本語の質問で、hybrid の上位 5 件に {EXPECTED_PATH} が入る", json.dumps(top5))

    out = work / "eval"
    p = run([*ctxf, "eval", "--config", ws, "--cases", REPO / "tests" / "fixtures" / "cases.jsonl", "--out", out],
            env=env)
    check(p.returncode == 0 and (out / "summary.json").is_file(), "eval が、要約を書く", p.stdout + p.stderr)
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    hits = {m["method"]: m["retrieval"]["hit5_passage"] for m in summary["methods"]}
    print("  上位 5 件に根拠が入った割合: " + ", ".join(f"{k} {v:.2f}" for k, v in sorted(hits.items())))
    check(hits.get("hybrid", 0) >= HIT5_FLOOR, f"テスト用のコーパスで、hybrid の上位 5 件が {HIT5_FLOOR} 以上")

    # MCP サーバー: Copilot と同じく、プラグインのフォルダを作業フォルダにして起動し、利用者の作業フォルダは
    # 環境変数で渡す
    proc = subprocess.Popen([str(c) for c in (*ctxf, "serve")], cwd=plugin, env=dict(env, COPILOT_SESSION_CWD=str(ws)),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        hello = mcp_call(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
        tools = mcp_call(proc, 2, "tools/list")
        names = [t["name"] for t in tools["result"]["tools"]]
        reply = mcp_call(proc, 3, "tools/call", {"name": "search", "arguments": {"query": QUESTION}})
        text = reply["result"]["content"][0]["text"]
        check(hello["result"]["serverInfo"]["name"] == "context-foundation"
              and names == ["search", "status"],
              "MCP サーバーが挨拶に答え、道具を 2 つ出す", json.dumps(names))
        check(reply["result"]["isError"] is False and EXPECTED_PATH in text,
              "MCP の search が、環境変数の作業フォルダの索引から答える", text)
    finally:
        proc.stdin.close()
        proc.wait(timeout=60)
        proc.stdout.close()
        proc.stderr.close()

    p = subprocess.run([str(c) for c in (*ctxf, "session-hint", "--mcp")], input=json.dumps({"cwd": str(ws)}),
                       capture_output=True, text=True, encoding="utf-8", env=env)
    hint = json.loads(p.stdout or "{}").get("additionalContext", "")
    check("context-foundation-search tool first" in hint, "始めの 1 文が、検索の道具を先に使うように促す", p.stdout)

    # 道具の後の hook(postToolUse): hooks.json のコマンドを、空の入力と、別のフォルダの索引に触れた入力で流す
    hooks = json.loads((plugin / "com.github.copilot" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    (post,) = hooks["hooks"]["postToolUse"]
    post_cmd = [str(c) for c in (*ctxf, *post["command"].split('ctxf.py" ', 1)[1].split())]
    p = subprocess.run(post_cmd, input="", capture_output=True, text=True, encoding="utf-8", env=env)
    check(p.returncode == 0 and (not p.stdout or isinstance(json.loads(p.stdout), dict)),
          "postToolUse の hook が、空の入力で 0 で終わり、何も出さないか JSON を 1 つ出す", p.stdout + p.stderr)
    view = {"sessionId": "smoke", "cwd": str(work), "toolName": "view",
            "toolArgs": {"path": str(ws / EXPECTED_PATH.split("/")[0])}}
    p = subprocess.run(post_cmd, input=json.dumps(view), capture_output=True, text=True, encoding="utf-8", env=env)
    note = json.loads(p.stdout or "{}").get("additionalContext", "")
    check(p.returncode == 0 and "has its own context-foundation index" in note and "--config" in note,
          "postToolUse の hook が、作業フォルダの外の索引を知らせる", p.stdout + p.stderr)

    # 検索の画面からの索引づくり(0.7.4 から。0.8.0 で /context-index を無くした後の道): 画面のボタンと同じ要求で、
    # 索引を作り、検索するフォルダを替える。本物のモデルで、埋め込みつきの索引になることを、検索で見る
    page = Page(ctxf, ws2, env, work / "ui-index.log")
    try:
        st = page.call("/api/status")
        check(st.get("runtime") is True and st.get("no_index") is True, "索引がまだ無くても、検索の画面が開く",
              json.dumps(st)[:500])
        idle = lambda s: not s.get("busy") and (s.get("job") or {}).get("state") == "done"      # noqa: E731
        started = page.call("/api/index", {"action": "create", "folders": ["engine", "docs"]})
        check(started.get("started") is True, "画面から、索引づくりが始まる", json.dumps(started)[:500])
        st = page.wait(idle, "画面から始めた索引づくりが終わる")
        check(st["job"].get("result") == "ok" and st.get("no_index") is False and stored_roots(ws2) == ["docs", "engine"]
              and not (ws2 / ".cf" / "config.toml").exists(),
              "画面から、選んだフォルダで、設定を持つ索引ができ、開き直さずに使い始める", json.dumps(st["job"])[:800])
        p = run([*ctxf, "search", QUESTION, "--config", ws2, "--format", "json"], env=env)
        found = json.loads(p.stdout) if p.returncode == 0 else {}
        check(found.get("mode") == "hybrid" and EXPECTED_PATH in [x["path"] for x in found["passages"][:5]],
              "画面から作った索引は埋め込みつきで、hybrid の上位 5 件に根拠が入る", p.stdout[-800:] + p.stderr)
        plan = page.call("/api/index", {"action": "folders", "folders": ["engine"], "dry_run": True})
        check(plan.get("started") is False and [x["root"] for x in plan["plan"]["remove"]] == ["docs"],
              "フォルダを替える前に、外すフォルダを確かめられる(書き換えない)", json.dumps(plan)[:500])
        first = st["job"]["id"]
        page.call("/api/index", {"action": "folders", "folders": ["engine"]})
        st = page.wait(lambda s: idle(s) and s["job"].get("id") != first, "フォルダを替える索引づくりが終わる")
        check(st["job"].get("result") == "ok" and stored_roots(ws2) == ["engine"],
              "画面から、検索するフォルダを替えて、索引を作り直す", json.dumps(st["job"])[:800])
    finally:
        page.stop()

    node = shutil.which("node")
    if node and shutil.which("python"):          # 拡張は、MCP サーバーと同じく PATH の python で入口を動かす
        def fake_sdk(name):  # 偽の SDK を 1 つだけ置く(ホストは、どちらか一方の名前しか向けない)
            shutil.rmtree(plugin / "node_modules", ignore_errors=True)
            sdk = plugin / "node_modules" / Path(*name.split("/"))
            sdk.mkdir(parents=True)
            (sdk / "package.json").write_text(json.dumps({"name": name, "type": "module",
                                                          "exports": {"./extension": "./extension.mjs"}}), encoding="utf-8")
            (sdk / "extension.mjs").write_text(FAKE_SDK.replace("__COMMANDS__", SDK_KINDS[name]), encoding="utf-8")

        (work / "drive.mjs").write_text(DRIVER, encoding="utf-8")
        ext = plugin / "com.github.copilot" / "extensions" / "context-foundation" / "extension.mjs"
        ws3 = work / "workspace3"                # 索引の無い作業フォルダ
        ws3.mkdir()
        shutil.copytree(corpus / "engine", ws3 / "engine")
        # CF_AUTO_INDEX=0: 拡張が起動したときに始める自動の更新(0.5.2 から)を切る(自動の更新は
        # tests/test_auto_index.py と lib.test.mjs で確かめる)。CF_NO_BROWSER=1: ブラウザーを開けないことにして、
        # 開けなかったときにだけ、手で開く URL を 1 回だけ知らせることを見る(偽の SDK は canvas を描けないホスト)
        ext_env = dict(env, CF_AUTO_INDEX="0", CF_NO_BROWSER="1")
        # コマンドは引数を取らない(0.8.2 から)。/context-setup は、同じ画面を「設定」の表示で開く
        for sdk_name, folder, command, args in (("@github/copilot-sdk", ws, "context-find", ""),
                                                ("@microsoft/copilot-sdk", ws, "context-setup", ""),
                                                ("@microsoft/copilot-sdk", ws3, "context-find", "buffer pool")):
            fake_sdk(sdk_name)
            # 拡張のプロセスの今のフォルダは、空のフォルダにする(作業フォルダを取り違えると、ここにログができる。
            # 0.7.4 と 0.7.5 は、索引の無い作業フォルダで、設定の場所を空の文字のまま使っていた)
            here = Path(tempfile.mkdtemp(prefix="cf-ext-cwd-", dir=work))
            p = run([node, work / "drive.mjs", ext, command, args], env=dict(ext_env, FAKE_CWD=str(folder)),
                    timeout=300, cwd=here)
            check(not any(here.iterdir()), "拡張が、自分の今のフォルダに何も書かない(作業フォルダを取り違えない)",
                  ", ".join(x.name for x in here.iterdir()))
            out = p.stdout.replace("\r\n", "\n")
            url = out[out.index("http://127.0.0.1:"):].split()[0] if "http://127.0.0.1:" in out else ""
            want_view = command == "context-setup"
            check(p.returncode == 0 and "[commands] context-find,context-setup\n" in out
                  and out.count("http://127.0.0.1:") == 1 and "#q=" not in url
                  and url.endswith("#view=settings") == want_view and "dialog" not in out + p.stderr
                  and ("引数を取りません" in out) == bool(args),
                  f"/{command}{' ' + args if args else ''} が、{'索引の無い作業フォルダでも、' if folder is ws3 else ''}"
                  f"検索の画面{'の「設定」' if want_view else ''}のサーバーを起こし、開けなかった URL を 1 回だけ知らせる"
                  f"(引数は取らない。拡張のコマンドは /context-find と /context-setup。{sdk_name})",
                  p.stdout + p.stderr)
    else:
        print("  skipped: /context-find・/context-setup(node か python が PATH に無い)")

    shutil.rmtree(work, ignore_errors=True)
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
