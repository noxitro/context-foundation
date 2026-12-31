"""プラグインとしての形: 定義ファイル、入口(ctxf.py)の python の探し方と用意の知らせ、init コマンド。

Copilot に実際に入れる確認は、手元で設定を分けて行う(docs/copilot.md の「確かめた範囲」)。ここでは、
入れる前に壊れていないことと、入口が利用者ごとの置き場の仮想環境を正しく扱うことを確かめる。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from context_foundation import __version__
from context_foundation.cli import main as cli_main
from context_foundation.config import load_config

REPO = Path(__file__).resolve().parents[1]


def load_launcher(monkeypatch, cf_home: Path):
    monkeypatch.setenv("CF_HOME", str(cf_home))
    monkeypatch.delenv("CF_PYTHON", raising=False)
    spec = importlib.util.spec_from_file_location("ctxf_under_test", REPO / "ctxf.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_versions_agree_and_changelog_has_the_current_version():
    # 版は 4 か所でそろえ、変更履歴の一番上の見出しが今の版になっている(版を上げたら、変更履歴も書く)
    plugin = json.loads((REPO / "plugin.json").read_text(encoding="utf-8"))
    (entry,) = json.loads((REPO / ".github" / "plugin" / "marketplace.json").read_text(encoding="utf-8"))["plugins"]
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert plugin["version"] == entry["version"] == project["version"] == __version__
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## (\d+\.\d+\.\d+)", changelog, re.M)
    assert versions and versions[0] == __version__
    latest = changelog.split("\n## ")[1]
    assert "### 更新のあとにすること" in latest
    # チームの Marketplace に載せる例の版も、今の版
    assert f'"version": "{__version__}"' in (REPO / "docs" / "copilot.md").read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_reporting_sections_ask_to_mask_the_paths_of_the_where_output():
    # where の出力は、利用者の名前を含む絶対パスを出す。issue は公開されるので、どちらの README も伏せるよう求める
    en = _section((REPO / "README.md").read_text(encoding="utf-8"), "Reporting problems")
    ja = _section((REPO / "readme-ja.md").read_text(encoding="utf-8"), "不具合の報告")
    assert "where" in en and "mask" in en
    assert "where" in ja and "伏せ" in ja


def test_documented_index_exit_codes_match_the_code():
    # 無人で流す index の終了コードの説明に、コードが返す値がすべてある(用意ができていない 4、埋め込みが止まった 5 を含む)
    from context_foundation import cli
    import re
    codes = {0, 1, cli.EXIT_USAGE, cli.EXIT_NO_INDEX, 4, cli.EXIT_EMBED_FAILED, 130}
    for name, heading in (("readme-ja.md", "コマンド"), ("docs/copilot.md", "索引を更新する")):
        part = _section((REPO / name).read_text(encoding="utf-8"), heading)
        para = part[part.index("終了コードは"):].split("\n\n", 1)[0]
        # 「130 が」の中の「0 が」に当てない(0 の説明が消えたら落ちる)。書いてある値と、コードの値が同じ
        assert {int(c) for c in re.findall(r"(?<!\d)(\d+) が", para)} == codes, name


def test_copilot_doc_names_the_default_surface():
    # アプリでの確かめ方は、既定の出し方(MCP の道具)を見るように書いてある
    doc = (REPO / "docs" / "copilot.md").read_text(encoding="utf-8")
    app = doc.split("\n### アプリ\n", 1)[1].split("\n### ", 1)[0]
    assert "context-foundation-search" in app


def test_documented_storage_paths_match_the_code(monkeypatch, tmp_path):
    # 「保存されるものと消し方」の表に、コードが使う置き場の名前が出ている
    from context_foundation import embed, wizard
    launcher = load_launcher(monkeypatch, tmp_path / "home")
    doc = (REPO / "docs" / "copilot.md").read_text(encoding="utf-8")
    names = [Path(launcher.runtime_dir()).name, Path(launcher.runtime_dir()).name + "\\venv",
             Path(launcher._stamp_path()).name, embed.default_cache_dir().name, wizard._state_file().name,
             ".local/share/context-foundation", ".cache/context-foundation", "index.db.partial", "index.db.new"]
    assert [n for n in names if n not in doc] == []


def test_plugin_manifest_marketplace_and_hook_agree():
    plugin = json.loads((REPO / "plugin.json").read_text(encoding="utf-8"))
    market = json.loads((REPO / ".github" / "plugin" / "marketplace.json").read_text(encoding="utf-8"))
    hooks = json.loads((REPO / "com.github.copilot" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert plugin["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    (entry,) = market["plugins"]
    assert entry["name"] == plugin["name"] == "context-foundation" and entry["source"] == "./"
    assert plugin["version"] == entry["version"] == project["version"] == __version__   # 版をそろえる
    (hook,) = hooks["hooks"]["sessionStart"]
    assert hook["command"] == 'python -I "${PLUGIN_ROOT}/ctxf.py" session-hint --mcp' and hook["timeoutSec"] <= 10
    # 道具の後(0.6.0 から): 道具が触れた別のフォルダに索引があれば知らせる。道具ごとに動くので、待つ上限は短く
    (post,) = hooks["hooks"]["postToolUse"]
    assert post == {"type": "command", "command": 'python -I "${PLUGIN_ROOT}/ctxf.py" path-hint --mcp',
                    "timeoutSec": 5}
    assert set(hooks["hooks"]) == {"sessionStart", "postToolUse"}
    # Agent Plugins 1.0: MCP サーバーの定義は、ルートの mcp.json(場所は固定)。入口 ctxf.py を通して起動する
    mcp = json.loads((REPO / "mcp.json").read_text(encoding="utf-8"))
    assert mcp["$schema"] == "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
    ((name, server),) = mcp["mcpServers"].items()
    assert name == "context-foundation" and server["type"] == "stdio" and server["command"] == "python"
    assert server["args"] == ["-I", "${PLUGIN_ROOT}/ctxf.py", "serve"]
    # Agent Plugins 1.0: skill は skills/ の下だけから読まれる。このプラグインには入れない(0.8.12 から)
    assert not (REPO / "skills").exists()


def run_node(*args, **kw):
    """node を流す(kw は subprocess.run に渡す)。終わらなければ、止めて、もう一度だけ流す: node には、まれに、プロセスの
    終わりで固まって終わらない不具合がある(nodejs/node#54918)。ふだんは 1 秒ほどで終わるものが、Windows の CI で 2 回、
    時間切れになった(構文を見るだけの --check でも、60 秒で終わらなかった)。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node が無い")
    for last in (False, True):
        try:
            return subprocess.run([node, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=60, **kw)
        except subprocess.TimeoutExpired:
            if last:
                raise


def test_extension_adds_only_the_find_command_and_its_library_passes_its_tests():
    # 検索の画面を開くスラッシュコマンド /context-find(モデルを呼ばない拡張)。Agent Plugins 1.0 では
    # com.github.copilot/extensions/ の下に置くと読まれる(cxxref で確かめた形)
    folder = REPO / "com.github.copilot" / "extensions" / "context-foundation"
    ext = (folder / "extension.mjs").read_text(encoding="utf-8")
    lib = (folder / "lib.mjs").read_text(encoding="utf-8")
    # コマンドは /context-find だけ(0.8.0 から。0.8.2 で足した /context-setup は 0.8.3 で無くした。索引づくりと用意は、
    # 画面の設定の表示からする)。名前は context-find(0.8.10 まで入っていた skill の context-search と同じ名前だと、
    # アプリが skill だけを候補に出した)
    assert re.findall(r"^\s+name: ([^,]+),$", ext, re.M) == ["FIND_COMMAND"]
    assert 'name: "context-search"' not in ext and ext.count("uiArgs(") == 1
    description = re.search(r'name: FIND_COMMAND,\s*description: "([^"]+)"', ext).group(1)
    assert description.endswith("引数は取らない(モデルは呼ばない)") and "設定" in description
    # ダイアログは出さない(利用者の答えを待って止まる所が無い)。知らせは say だけ
    for text in (ext, lib):
        assert "elicitation" not in text and "ui.confirm" not in text and "CF_DISPLAY" not in text
    assert "tell(" not in ext
    # 入口は、プラグインのルートの ctxf.py(1 か所で組み立てる)。拡張が動かすのは、検索の画面(ui。uiArgs が組み立てる)と、
    # 拡張を起動したときの自動の更新(auto-index-start。hook と同じ差分更新で、取得はしない。0.5.2 から)だけ。
    # 索引づくり・用意・モデルの確かめ・設定の書き換えは、拡張からは動かさない(画面のサーバーが、合言葉と Origin を
    # 確かめてから始める)
    assert ext.count('"ctxf.py")') == 1 and ext.count("ctxfPath()") >= 4
    assert ext.count('"auto-index-start"') == 1
    for word in ('"index"', '"init"', '"setup"', '"sources"', '"model"', '"download"', '"--download"', '"--set"',
                 '"--reconfigure"', '"--full"'):
        assert word not in ext, word
    # 開くのはシェルを通さないコマンドだけ(shell: true も、.cmd の起動も無い)
    assert "shell: true" not in ext and "exec(" not in ext
    # 子は、どれも消されないフォルダ(家のフォルダ)で、共通の設定(childOptions: cwd と環境)で起こす。プラグインの
    # ルートやセッションの作業フォルダを今のフォルダにしない(長く生きる子がつかむと、更新・アンインストールが
    # 失敗する)。python は名前のままではなく、PATH をたどった絶対パス(pythonExe)で起こす
    spawns = re.findall(r"\bspawn(?:Sync)?\(([^;]*)", ext)
    assert len(spawns) == 4 and all("childOptions(" in line for line in spawns), spawns
    assert "cwd: plugin()" not in ext and "cwd: cwd" not in ext
    assert re.search(r"const childOptions = .*cwd: neutralCwd\(\), env: childEnv\(", ext)
    assert all(not re.match(r'\s*"python"', line) and "PYTHON," not in line for line in spawns), spawns
    py = [line for line in spawns if "-I" in line]
    assert len(py) == 2 and all(line.startswith("pythonExe()") for line in py), py
    assert '"rundll32"' not in ext and '"taskkill"' not in ext
    # ログを開けなくても(.cf に書けないなど)、捨てて続ける(的外れな「python を起動できません」にしない)
    assert ext.count("openSync(") == 1 and "return openSync(log, \"w\");" in ext
    assert ext.count("openLog(") == 2 and 'fd === null ? "ignore" : fd' in ext
    # 誤りの文は、合言葉を伏せてから出す
    assert "hideToken(err?.message ?? err)" in ext and "hideToken(canvasDeclineText(" in ext
    assert "hideToken(settingsCanvasDeclineText(" in ext
    # 合言葉つきの URL を、知らせ(say)に直に書かない(searchOpenedText の manual だけが 1 回書く)
    for line in ext.splitlines():
        if re.search(r"\bsay\(", line):
            assert "${url}" not in line and "info.url" not in line, line
    # 無くしたコマンドを、案内の文が勧めない(頭の説明の、無くしたことを書く 1 か所だけに名前が残る)。
    assert ext.count("/context-index") == 1 and "context-index" not in lib
    assert ext.count("/context-setup") == 1 and "context-setup" not in lib
    plugin = json.loads((REPO / "plugin.json").read_text(encoding="utf-8"))
    assert "/context-find" in plugin["description"]
    assert "/context-index" not in plugin["description"]
    r = run_node("--check", str(folder / "extension.mjs"))
    assert r.returncode == 0, r.stderr
    # SDK に依らない部分(プラグインの場所・作業フォルダ・進み具合・失敗の文)の単体テスト
    r = run_node("--test", str(folder / "lib.test.mjs"))
    assert r.returncode == 0, r.stdout + r.stderr


FAKE_SDK = """export async function joinSession(opts) {
  return { capabilities: {}, ui: {}, getEvents: async () => { fake.reads += 1; return fake.events; },
    log: async (text, o) => { fake.said.push(`[${o?.level ?? "info"}] ${text}`); } };
}
"""
# 時計は、見回りの待ち(2 秒)のたびに、その分だけ進める(実際に待つのは 0.02 秒。python の起動に手間取っても進まない)。
# 様子と出来事の時刻は、流すたびに、ここで作る
DRIVE = """import { writeFileSync } from "node:fs";
import { join } from "node:path";
const [url, ws, pid, scene] = process.argv.slice(1);
const { AUTO_POLL_MS } = await import(new URL("lib.mjs", url));
const clock = Date.now, timer = setTimeout;
let now = clock(), polls = 0;
Date.now = () => now;
globalThis.setTimeout = (done, ms, ...rest) => {
  if (ms !== AUTO_POLL_MS) return timer(done, ms, ...rest);
  polls += 1;
  return timer(() => { now += ms; done(...rest); }, 20);
};
const until = async (ok) => {
  for (const end = clock() + 20000; !ok() && clock() < end;) await new Promise((done) => timer(done, 5));
};
const at = (ago) => new Date(Date.now() - ago * 1000).toISOString();
const event = (type, timestamp, data = {}) => fake.events.push({ type, timestamp, data });
const hookRan = (time) => event("hook.start", time, { hookType: "sessionStart" });
const state = (data) => writeFileSync(join(ws, ".cf", "auto-index.json"), JSON.stringify(data));
const updateDied = (time) => state({ state: "running", pid: Number(pid), started: time });   // 始まって、すぐに消えた更新
// 前の更新の後に、拡張の更新が、変わりなしで済む場面: hook が動いたのと、残っている様子の更新が始まったのは何秒前か、その結果
const twice = { together: [1, 1, "updated"], finishing: [1, 1, null], apart: [20, 20, "updated"], stale: [1, 20, "updated"],
  nohook: [null, 1, "updated"], failed: [1, 1, "failed"] }[scene];
const own = twice || scene === "restarted" || scene === "again";      // 拡張が、自分で更新を始める
globalThis.fake = { reads: 0, said: [], events: [] };
event("session.start", at(7200), { context: { cwd: ws } });
if (scene === "again") {                                     // すぐ前の更新の結果が残っている
  hookRan(at(20));
  state({ state: "done", pid: 1, started: at(20), seconds: 1, result: "failed", message: "前の回の失敗" });
} else if (twice) {
  const [hook, started, result] = twice;
  if (hook !== null) hookRan(at(hook));
  state(result ? { state: "done", pid: 1, started: at(started), seconds: 1, result, message: "書き直した" }
    : { state: "running", pid: process.pid, started: at(started) });         // 拡張が更新を始める間に、書き直して終わる
} else if (scene !== "now") {
  hookRan(at(3600));
  updateDied(at(3600));
}
if (scene === "resumed" || scene === "late") event("session.resume", at(0));
const began = Date.now();
await import(url);
const out = {};
if (scene === "resumed") {
  await until(() => polls > 10);
  Object.assign(out, { polls, reads: fake.reads, seconds: (Date.now() - began) / 1000, early: fake.said.length });
}
if (scene === "late" || own) await until(() => polls > 2);       // 前の更新の様子に気づいた後まで
if (scene === "reloaded") {
  await until(() => fake.reads > 0);
  await new Promise((done) => timer(done, 300));
} else {
  const time = at(0), read = fake.reads;
  polls = 0;
  if (twice)
    state({ state: "done", pid: 2, started: time, seconds: 0, result: "skipped", message: "変わったファイルはありません" });
  else updateDied(time);
  if (scene === "late") await until(() => fake.reads > read);      // hook の出来事が、更新の様子より後に届く
  if (!own) hookRan(time);
  await until(() => fake.said.length > 0);
  out.waited = polls;
}
process.stdout.write(JSON.stringify({ ...out, said: fake.said }), () => process.exit(0));
"""
# 拡張が更新を始めるときに呼ぶ入口の代わり。finishing では、その間に、hook の更新が書き直して終わる
FAKE_ENTRY = """import json, pathlib, sys
state = pathlib.Path(sys.argv[2], ".cf", "auto-index.json")
if state.parents[1].name == "finishing":
    done = {"state": "done", "seconds": 1, "result": "updated", "message": "書き直した"}
    state.write_text(json.dumps({**json.loads(state.read_text("utf-8")), **done}), "utf-8")
print(json.dumps({"started": 1}))
"""


def test_the_extension_tells_an_update_that_died_only_in_the_session_it_belongs_to(tmp_path):
    """途中で消えた自動の更新を、1 時間前の記録のまま、拡張が読み直されるたびに知らせない。再開して、依頼を送らずに置いた
    セッションでは、出来事(読むたびに、履歴の全部が届く)を読み続けず、更新が始まれば、次の見回りで気づく。hook の
    出来事が遅れて届いたときは、30 秒おきの読み直しで気づく。読み直された拡張が自分で始めた更新は、前の hook の時刻や、
    すぐ前の更新の結果が残っていても追う。始めた更新が変わりなしで済んだときは、そのことを知らせるが、ほぼ同時に動いた
    hook の更新が、もう書き直していたら、そちらの結果を知らせる。残っているのが、前の回のもの・このセッションの hook の
    ものでないもの・失敗したものなら、知らせない(本物の extension.mjs を、偽の SDK で動かす)。"""
    from test_auto_index import dead_pid
    plugin, name = tmp_path / "plugin", "com.github.copilot/extensions/context-foundation"
    shutil.copytree(REPO / name, plugin / name)
    for file in ("plugin.json", "ctxf.py"):                  # プラグインのルートの目印
        shutil.copy2(REPO / file, plugin / file)
    sdk = plugin / "node_modules" / "@microsoft" / "copilot-sdk"
    sdk.mkdir(parents=True)
    (sdk / "package.json").write_text(json.dumps({"name": "@microsoft/copilot-sdk", "type": "module",
                                                  "exports": {"./extension": "./extension.mjs"}}), encoding="utf-8")
    (sdk / "extension.mjs").write_text(FAKE_SDK, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CF_", "COPILOT_")) and k.upper() != "PATH"}
    out = {}
    own = ("restarted", "again", "together", "finishing", "apart", "stale", "nohook", "failed")
    for scene in ("reloaded", "now", "resumed", "late", *own):
        ws = tmp_path / scene
        (ws / ".cf").mkdir(parents=True)
        (ws / ".cf" / "index.db").write_bytes(b"")
        (ws / ".cf" / "auto-index.log").write_text("memory allocation of 340 bytes failed\n", encoding="utf-8")
        # PATH を空にして、拡張が自分では更新を始められないようにする(python を見つけられない)。own では、始めたと答える
        # 入口を置く
        path = str(ws)
        if scene in own:
            path = str(Path(sys.executable).parent)
            (plugin / "ctxf.py").write_text(FAKE_ENTRY, encoding="utf-8")
        r = run_node("--input-type=module", "-e", DRIVE, (plugin / name / "extension.mjs").as_uri(), str(ws),
                     str(dead_pid()), scene, cwd=tmp_path, env={**env, "PATH": path})
        assert r.returncode == 0, r
        out[scene] = json.loads(r.stdout)
    assert out["reloaded"]["said"] == []
    for scene, polls in (("now", 2), ("resumed", 2), ("late", 17), ("restarted", 2), ("again", 2)):
        (said,) = out[scene]["said"]
        assert said.startswith("[warning] ") and "自動の更新が、PC のメモリが足りず、終わる前に止まりました" in said
        assert out[scene]["waited"] <= polls, out
    for scene in ("together", "finishing"):
        (said,) = out[scene]["said"]
        assert "索引の自動の更新が終わりました(1 秒)。書き直した。" in said and "変わったファイルはありません" not in said, out
    for scene in ("apart", "stale", "nohook", "failed"):
        (said,) = out[scene]["said"]
        assert "索引は最新です" in said and "変わったファイルはありません" in said and "書き直した" not in said, out
    # 作業フォルダが分かるまでに 1 回、前の様子に気づいて 1 回、あとは 30 秒おき
    idle = out["resumed"]
    assert idle["polls"] > 10 and idle["early"] == 0 and 0 < idle["reads"] <= 2 + idle["seconds"] // 30, out


def test_launcher_without_a_runtime_says_how_to_set_up(monkeypatch, tmp_path):
    ctxf = load_launcher(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(ctxf, "HERE", str(tmp_path / "plugin"))     # 隣に .venv の無い、入れたばかりのプラグイン
    py, _, reason = ctxf.find_python()
    assert py is None and reason == "not set up"
    msg = ctxf.not_ready_message(reason)
    assert "ask the user" in msg and "ctxf.py\" setup" in msg and "grep" in msg
    # 利用者が自分で始める道は、検索の画面(/context-find。モデルを呼ばない)。無くしたコマンドは勧めない
    assert "type /context-find" in msg and "/context-setup" not in msg and "/context-index" not in msg


def test_launcher_uses_the_runtime_only_while_its_dependencies_match(monkeypatch, tmp_path):
    home = tmp_path / "home"
    ctxf = load_launcher(monkeypatch, home)
    monkeypatch.setattr(ctxf, "HERE", str(tmp_path / "plugin"))
    venv_py = home / "runtime" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"")
    stamp = home / "runtime" / "deps.json"
    stamp.write_text(json.dumps({"deps_hash": ctxf.deps_hash(ctxf.dependencies())}), encoding="utf-8")
    py, kind, _ = ctxf.find_python()
    assert py == str(venv_py) and kind == "runtime"
    stamp.write_text(json.dumps({"deps_hash": "older"}), encoding="utf-8")      # プラグインの更新で依存が変わった
    py, _, reason = ctxf.find_python()
    assert py is None and "dependencies changed" in reason


def test_launcher_without_a_finished_setup_says_so(monkeypatch, tmp_path):
    """仮想環境はあるが、setup が最後まで終わっていない(覚え書きが無い)とき。"""
    home = tmp_path / "home"
    ctxf = load_launcher(monkeypatch, home)
    monkeypatch.setattr(ctxf, "HERE", str(tmp_path / "plugin"))
    venv_py = home / "runtime" / "venv" / "Scripts" / "python.exe"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_bytes(b"")
    py, _, reason = ctxf.find_python()
    assert py is None and "did not finish" in reason


def test_setup_checks_its_arguments_before_downloading_anything(tmp_path):
    env = {"CF_HOME": str(tmp_path / "home"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "setup", "--help"], capture_output=True,
                       text=True, encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0 and r.stdout.startswith("使い方:") and "利用者に確かめてください" in r.stdout
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "setup", "--dry-run"], capture_output=True,
                       text=True, encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 2 and "知らない指定です" in r.stdout
    assert not (tmp_path / "home" / "runtime" / "venv").exists()      # 何も作っていない


def test_launcher_prefers_cf_python_then_the_local_venv(monkeypatch, tmp_path):
    ctxf = load_launcher(monkeypatch, tmp_path / "home")
    plugin = tmp_path / "plugin"
    local = plugin / ".venv" / "Scripts" / "python.exe"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"")
    monkeypatch.setattr(ctxf, "HERE", str(plugin))
    assert ctxf.find_python()[:2] == (str(local), "local .venv")
    monkeypatch.setenv("CF_PYTHON", "C:/somewhere/python.exe")
    assert ctxf.find_python()[:2] == ("C:/somewhere/python.exe", "CF_PYTHON")


def test_session_hint_says_not_ready_when_the_tool_is_not_set_up(indexed_workspace, tmp_path):
    """索引はあるが、この PC に用意が無いとき: 用意の仕方を知らせる(利用者に尋ねてから)。"""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "ctxf.py").write_bytes((REPO / "ctxf.py").read_bytes())       # 隣に .venv の無い写し
    (plugin / "pyproject.toml").write_bytes((REPO / "pyproject.toml").read_bytes())
    env = {"CF_HOME": str(tmp_path / "empty-home"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
    r = subprocess.run([sys.executable, "-I", str(plugin / "ctxf.py"), "session-hint"], capture_output=True,
                       input=json.dumps({"cwd": str(indexed_workspace)}), text=True, encoding="utf-8", env=env,
                       timeout=60)
    assert r.returncode == 0
    ctx = json.loads(r.stdout)["additionalContext"]
    assert "not set up" in ctx and "ask the user whether to set it up" in ctx and 'ctxf.py" setup' in ctx
    r = subprocess.run([sys.executable, "-I", str(plugin / "ctxf.py"), "search", "anything"], capture_output=True,
                       text=True, encoding="utf-8", env=env, cwd=indexed_workspace, timeout=60)
    assert r.returncode == 4 and "not set up" in r.stdout and "setup" in r.stdout


def test_init_writes_a_config_with_relative_and_absolute_roots(tmp_path, corpus_copy, monkeypatch):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    monkeypatch.chdir(ws)
    assert cli_main(["init", "docs", str(corpus_copy / "engine")]) == 0
    cfg = load_config(ws / ".cf" / "config.toml")
    assert [s.id for s in cfg.sources] == ["docs", "engine"]
    assert cfg.sources[0].root == ws / "docs" and cfg.sources[1].root == corpus_copy / "engine"
    assert (ws / ".cf" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert cli_main(["init", "docs"]) == 2                     # すでにあれば、--force なしでは書き直さない
    (ws / ".cf" / ".gitignore").write_text("*\n# mine\n", encoding="utf-8")
    assert cli_main(["init", "docs", "--force"]) == 0
    assert (ws / ".cf" / ".gitignore").read_text(encoding="utf-8") == "*\n# mine\n"   # あれば書き換えない
    assert (ws / ".cf" / "config.toml.bak").is_file()                                  # 前の設定を残す
    assert cli_main(["init", str(tmp_path / "no-such-folder"), "--force"]) == 2


def _dir_link(target: Path, link: Path) -> None:
    """フォルダのリンク(Windows ではジャンクション。Linux・macOS ではシンボリックリンクで代える)。"""
    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"ここではフォルダのリンクを作れない: {e}")


def test_init_keeps_a_linked_folder_under_the_workspace_as_written(tmp_path, corpus_copy, monkeypatch):
    """external の下のジャンクションは、解決せずに 'external/Engine' と書き、呼び名もリンクの名前から作る。
    作業フォルダ('.')と並べても、リンクの先のファイルは Engine の側だけに 1 回入る。"""
    from context_foundation.indexer import build_index
    from context_foundation.search import Searcher

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "Main.cpp").write_text("int app_main_entry();\n", encoding="utf-8")
    (ws / "external").mkdir()
    _dir_link(corpus_copy / "engine", ws / "external" / "Engine")
    monkeypatch.chdir(ws)
    assert cli_main(["init", ".", str(Path("external") / "Engine")]) == 0
    text = (ws / ".cf" / "config.toml").read_text(encoding="utf-8")
    assert f"root = '{Path('external') / 'Engine'}'" in text
    cfg = load_config(ws / ".cf" / "config.toml")
    assert [(s.id, s.root) for s in cfg.sources] == [("ws", ws), ("Engine", ws / "external" / "Engine")]
    cfg.embedding.enabled = False
    build_index(cfg, progress=False, log=lambda s: None)
    st = Searcher.from_config(cfg).status()
    assert st["stats"]["nested_roots"] == ["ws:external/Engine → Engine"]
    assert "skipped_dirs" not in st["stats"]
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(str(cfg.index_path))) as db:
        rows = list(db.execute("SELECT source_id, path FROM files"))
    assert ("ws", "src/Main.cpp") in rows
    assert not [p for sid, p in rows if sid == "ws" and p.startswith("external/")]
    assert ("Engine", "Render/BufferPool.cpp") in rows                 # リンクの先は Engine の側だけに入る


def _indexed(cfg) -> set[tuple[str, str]]:
    import sqlite3
    from contextlib import closing

    from context_foundation.indexer import build_index
    cfg.embedding.enabled = False
    build_index(cfg, progress=False, log=lambda s: None)
    with closing(sqlite3.connect(str(cfg.index_path))) as db:
        return set(db.execute("SELECT source_id, path FROM files"))


@pytest.mark.parametrize("given", [".", "external"])
def test_init_adds_a_source_for_each_linked_folder_inside_the_given_ones(tmp_path, corpus_copy, monkeypatch,
                                                                        capsys, given):
    """索引づくりで作業フォルダ全体や external を選んでも、中のジャンクションの先が入る(0.4.15 から)。"""
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "Main.cpp").write_text("int app_main_entry();\n", encoding="utf-8")
    (ws / "external").mkdir()
    _dir_link(corpus_copy / "engine", ws / "external" / "Engine")
    _dir_link(corpus_copy / "docs", ws / "external" / "Docs")
    monkeypatch.chdir(ws)
    assert cli_main(["init", given]) == 0
    out = capsys.readouterr().out
    cfg = load_config(ws / ".cf" / "config.toml")
    assert [s.id for s in cfg.sources] == [ws.name if given == "." else "external", "Docs", "Engine"]
    assert cfg.sources[2].root == ws / "external" / "Engine"
    assert f"  source Engine: {Path('external') / 'Engine'}\n" in out and "2 個を" in out
    rows = _indexed(cfg)
    assert ("Engine", "Render/BufferPool.cpp") in rows and ("Docs", "jobs.md") in rows
    assert not [p for sid, p in rows if sid not in ("Docs", "Engine") and "BufferPool" in p]


def test_init_adds_only_linked_folders_that_point_somewhere_new(tmp_path, corpus_copy, monkeypatch):
    """中を指すもの・上のフォルダを指すもの・同じ先を指す 2 本目・足すリンクの先の中を指すもの・除く名前の
    フォルダの中と、その名前のリンク・3 段より下・壊れたリンクは足さない。"""
    ws = tmp_path / "ws"
    for d in ("src", "build", "a/b", "external"):
        (ws / d).mkdir(parents=True)
    _dir_link(corpus_copy / "engine", ws / "external" / "Engine")
    _dir_link(corpus_copy / "engine", ws / "external" / "Engine2")         # 同じ先の 2 本目
    _dir_link(ws / "src", ws / "external" / "Self")                         # 作業フォルダの中
    _dir_link(tmp_path, ws / "external" / "Up")                             # 作業フォルダを含む
    _dir_link(corpus_copy / "docs", ws / "build" / "Docs")                  # 除く名前のフォルダの中
    _dir_link(corpus_copy / "app", ws / "a" / "b" / "App")                  # 3 段目
    _dir_link(corpus_copy / "engine" / "Render", ws / "external" / "Render")  # 足すリンクの先の中
    _dir_link(corpus_copy / "docs", ws / "external" / "packages")           # 除く名前のリンク
    (tmp_path / "gone").mkdir()
    _dir_link(tmp_path / "gone", ws / "external" / "Broken")                # 壊れたリンク(先を後で消す)
    (tmp_path / "gone").rmdir()
    monkeypatch.chdir(ws)
    assert cli_main(["init", "."]) == 0
    cfg = load_config(ws / ".cf" / "config.toml")
    assert [s.id for s in cfg.sources] == [ws.name, "Engine"]


def test_source_root_is_relative_inside_the_workspace_and_absolute_outside(tmp_path):
    from context_foundation.config import source_root
    ws = tmp_path / "ws"
    (ws / "a" / "b").mkdir(parents=True)
    (tmp_path / "..foo").mkdir()
    (ws / "..foo").mkdir()
    assert source_root(ws, ws) == "."
    assert source_root(ws / "a" / "b", ws) == str(Path("a") / "b")
    assert source_root(ws / "..foo", ws) == "..foo"                   # 名前が .. で始まるだけなら中
    assert source_root(tmp_path / "..foo", ws) == str(tmp_path / "..foo")
    assert source_root(tmp_path, ws) == str(tmp_path)
    # 作業フォルダそのものをリンク越しに渡したとき: 字面では外でも、解決すると中なら、相対パスにする
    _dir_link(ws, tmp_path / "ws-link")
    assert source_root(ws / "a", tmp_path / "ws-link") == "a"


def test_register_status_reads_the_marketplace_name():
    from context_foundation.copilot_reg import PLUGIN_NAME, marketplace_name
    assert marketplace_name() == PLUGIN_NAME == "context-foundation"


# Copilot CLI 1.0.112 の `copilot plugin list --json` と `copilot plugin marketplace list --json` の実際の出力の形
# (パスだけ置き換えたもの)
PLUGIN_LIST = """[
  {"name": "context-foundation", "marketplace": "context-foundation", "version": "0.2.0", "enabled": true,
   "source": "live", "installedFrom": "%s"},
  {"name": "computer-use", "marketplace": "", "version": "0.1.97", "enabled": false, "source": "builtin"}
]"""
MARKET_LIST = """[
  {"name": "context-foundation", "source": "Local: %s", "isDefault": false},
  {"name": "awesome-copilot", "source": "GitHub: github/awesome-copilot", "isDefault": true}
]"""


def test_json_list_is_read_from_stdout_with_noise_around_it():
    from context_foundation.copilot_reg import StateUnreadable, parse_json_list
    noisy = "\x1b[33m[warn]\x1b[0m update available\n" + PLUGIN_LIST % "C:/x" + "\ntrailing notice\n"
    rows = parse_json_list(noisy)
    assert [r["name"] for r in rows] == ["context-foundation", "computer-use"]
    with pytest.raises(StateUnreadable):
        parse_json_list("no json here")


def test_plugin_and_marketplace_count_as_ours_only_when_they_point_here():
    from context_foundation.copilot_reg import (REPO_ROOT, find_marketplace, find_plugin, parse_json_list,
                                                plugin_is_ours)
    here = REPO_ROOT.as_posix()
    p = find_plugin(parse_json_list(PLUGIN_LIST % here))
    assert plugin_is_ours(p, "context-foundation")
    other = find_plugin(parse_json_list(PLUGIN_LIST % "C:/somewhere/else"))
    assert not plugin_is_ours(other, "context-foundation")
    m, ours = find_marketplace(parse_json_list(MARKET_LIST % here), "context-foundation")
    assert m is not None and ours
    m, ours = find_marketplace(parse_json_list(MARKET_LIST % "D:/old/clone"), "context-foundation")
    assert m is not None and not ours
    github = '[{"name": "context-foundation", "source": "GitHub: noxitro/context-foundation", "isDefault": false}]'
    m, ours = find_marketplace(parse_json_list(github), "context-foundation")
    assert m is not None and not ours


def test_register_stops_without_touching_a_marketplace_from_elsewhere(monkeypatch, capsys):
    """同じ名前の Marketplace が GitHub から登録されていれば、追加も削除もせずに止まる。"""
    from types import SimpleNamespace

    from context_foundation import copilot_reg
    calls = []

    def fake_run(exe, *args):
        calls.append(args)
        if args[:2] == ("plugin", "list"):
            return 0, "[]", ""
        if args[:3] == ("plugin", "marketplace", "list"):
            return 0, '[{"name": "context-foundation", "source": "GitHub: noxitro/context-foundation"}]', ""
        if args[:2] == ("skill", "list"):
            return 0, "[]", ""
        return 0, "", ""

    monkeypatch.setattr(copilot_reg, "_run", fake_run)
    monkeypatch.setattr(copilot_reg, "find_copilot", lambda: "copilot.exe")
    rc = copilot_reg.main(SimpleNamespace(action="register", mcp=False, yes=True))
    assert rc == 1 and "別の場所" in capsys.readouterr().err
    assert not any(a[:3] in (("plugin", "marketplace", "add"), ("plugin", "marketplace", "remove")) for a in calls)


def test_mcp_server_stays_up_without_tools_when_the_tool_is_not_set_up(tmp_path):
    """用意(setup)の前に MCP サーバーとして起動されても、落ちずに挨拶に答え、道具は 1 つも出さない。"""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "ctxf.py").write_bytes((REPO / "ctxf.py").read_bytes())       # 隣に .venv の無い写し
    (plugin / "pyproject.toml").write_bytes((REPO / "pyproject.toml").read_bytes())
    env = {"CF_HOME": str(tmp_path / "empty-home"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search", "arguments": {}}}]
    r = subprocess.run([sys.executable, "-I", str(plugin / "ctxf.py"), "serve"], capture_output=True,
                       input="".join(json.dumps(m) + "\n" for m in lines) + "not json" + "\n", text=True,
                       encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0
    # 理由と用意のしかたは、標準エラー(ホストの MCP のログ)に 1 行。標準出力は JSON-RPC の行だけ
    assert "not set up" in r.stderr and "ctxf.py\" setup" in r.stderr and "new session" in r.stderr
    replies = [json.loads(line) for line in r.stdout.splitlines()]
    assert [m["id"] for m in replies] == [1, 2, 3]                 # 通知と、壊れた行には答えない
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[0]["result"]["serverInfo"]["name"] == "context-foundation"
    assert replies[1]["result"] == {"tools": []}
    message = replies[2]["error"]["message"]
    assert "not set up" in message and "ctxf.py\" setup" in message and "new session" in message
