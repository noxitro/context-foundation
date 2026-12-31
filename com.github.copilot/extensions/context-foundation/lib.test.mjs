// lib.mjs の単体テスト(node --test。tests/test_plugin.py から流す)
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  commandHandler, commandSafe, escapeMarkdown, findConfig, fullPath, indexFile, isStoredConfig, joinOptions, lastCwd, loadSdk, logTail,
  makeNotifier, NO_SESSION_FOLDER_TEXT, parseProgress, pathKey, pluginRoot, progressNote, readAutoIndex, repairCommand, sessionFolder,
  stablePathKey,
  SDK_NAMES, workspaceOf,
  AUTO_FRESH_MS, AUTO_WAIT_MS, autoAnchor, autoIndexDir, autoStarted, autoIndexStep, autoStartedAt, autoStateOf, parseAutoProgress,
  browserCommand, canOpenCanvas, canvasDeclineText, canvasOptions, FIND_COMMAND, joinWithCanvas, killTreeCommand, parseReady,
  SEARCH_CANVAS_ID, SEARCH_LIFETIME_TEXT, SEARCH_READY_MS, searchCanvasDeclaration, searchFailureMessage,
  searchOpenedText, searchTarget, searchUrl, system32, uiArgs, uiServerPool, childEnv, findOnPath, hideToken, neutralCwd, pythonMissingMessage,
  SETTINGS_CANVAS_ID, settingsCanvasDeclaration, settingsCanvasDeclineText, noArgsText,
} from "./lib.mjs";

const here = fileURLToPath(new URL(".", import.meta.url));

function tree() {
  const root = mkdtempSync(join(tmpdir(), "cf-ext-"));
  mkdirSync(join(root, "ws", "sub"), { recursive: true });
  mkdirSync(join(root, "indexed", ".cf"), { recursive: true });
  mkdirSync(join(root, "indexed", "deep", "er"), { recursive: true });
  writeFileSync(join(root, "indexed", ".cf", "config.toml"), "");
  return root;
}

test("pluginRoot は plugin.json と ctxf.py のあるフォルダ(このリポジトリ)", () => {
  const root = pluginRoot(here);
  assert.equal(join(root, "com.github.copilot", "extensions", "context-foundation"), here.replace(/[\\/]$/, ""));
});

test("lastCwd は最後の作業フォルダ", () => {
  const events = [
    { type: "session.start", data: { context: { cwd: "C:\\a" } } },
    { type: "user.message", data: {} },
    { type: "session.context_changed", data: { cwd: "C:\\b" } },
  ];
  assert.equal(lastCwd(events), "C:\\b");
  assert.equal(lastCwd([]), "");
});

test("findConfig は親へさかのぼって .cf\\config.toml を探す(作業フォルダの直下の config.toml は見ない)", () => {
  const root = tree();
  const cfg = join(root, "indexed", ".cf", "config.toml");
  assert.equal(findConfig(join(root, "indexed", "deep", "er")), cfg);
  assert.equal(findConfig(join(root, "ws", "sub")), "");
  writeFileSync(join(root, "indexed", "config.toml"), "[app]\n");    // ほかの道具の設定
  assert.equal(findConfig(join(root, "indexed")), cfg);
  assert.equal(workspaceOf(cfg), join(root, "indexed"));
});

test("findConfig は CF_CONFIG を先に見る(ctxf.py の find_config と同じ)", () => {
  const root = tree();
  const cfg = join(root, "indexed", ".cf", "config.toml");
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: cfg }), cfg);
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: join(root, "indexed") }), cfg);
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: join(root, "indexed", ".cf") }), cfg);
  assert.throws(() => findConfig(join(root, "indexed"), { CF_CONFIG: join(root, "nowhere") }), /CF_CONFIG/);
  const flat = join(root, "shared");                                      // .cf の中に無い設定
  mkdirSync(flat);
  writeFileSync(join(flat, "config.toml"), "");
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: flat }), join(flat, "config.toml"));
  assert.equal(workspaceOf(join(flat, "config.toml")), flat);
  // フォルダを渡したら .cf が先(config.py の _resolve_explicit と同じ。0.6.0 から)。直下に無関係な config.toml・
  // index.db があっても、.cf のものを選ぶ
  const ws2 = join(root, "ws2");
  mkdirSync(join(ws2, ".cf"), { recursive: true });
  writeFileSync(join(ws2, ".cf", "index.db"), "");
  writeFileSync(join(ws2, "config.toml"), "[tool]\nname = \"x\"\n");      // ほかの道具の設定
  writeFileSync(join(ws2, "index.db"), "");
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: ws2 }), join(ws2, ".cf", "index.db"));
  writeFileSync(join(ws2, ".cf", "config.toml"), "");
  assert.equal(findConfig(join(root, "ws"), { CF_CONFIG: ws2 }), join(ws2, ".cf", "config.toml"));
});

test("設定を索引に持たせた作業フォルダ(.cf\\index.db だけ)も、設定として見つける", () => {
  const root = tree();
  const db = join(root, "ws", ".cf", "index.db");
  mkdirSync(join(root, "ws", ".cf"));
  writeFileSync(db, "");
  assert.equal(findConfig(join(root, "ws", "sub")), db);
  assert.equal(workspaceOf(db), join(root, "ws"));
  assert.equal(isStoredConfig(db), true);
  assert.equal(isStoredConfig(join(root, "indexed", ".cf", "config.toml")), false);
  assert.equal(indexFile(db), db);                                           // 設定が索引そのもの
  // 同じ .cf に両方あれば config.toml が先(ctxf.py の find_config と同じ)
  const both = join(root, "indexed", ".cf");
  writeFileSync(join(both, "index.db"), "");
  assert.equal(findConfig(join(root, "indexed")), join(both, "config.toml"));
  // CF_CONFIG は、索引のファイルでも、それを持つフォルダ(作業フォルダか .cf)でも指せる
  assert.equal(findConfig(root, { CF_CONFIG: db }), db);
  assert.equal(findConfig(root, { CF_CONFIG: join(root, "ws") }), db);
  assert.equal(findConfig(root, { CF_CONFIG: join(root, "ws", ".cf") }), db);
});

test("indexFile は [index] path を読む(無ければ index.db)", () => {
  const cfg = join("W", ".cf", "config.toml");
  const at = (name) => join("W", ".cf", name);
  assert.equal(indexFile(cfg, ""), at("index.db"));
  assert.equal(indexFile(cfg, '[[source]]\nid = "e"\nroot = "E"\npath = "x.db"\n'), at("index.db"));  // [index] の外
  assert.equal(indexFile(cfg, '[index]\nmax_line_chars = 9000\npath = "engine.db"  # 名前を変えた\n[search]\n'), at("engine.db"));
  assert.equal(indexFile(cfg, "[ index ]\r\npath='sub/a.db'\r\n"), at(join("sub", "a.db")));
  assert.equal(indexFile(cfg, "﻿[index]\npath = 'bom.db'\n"), at("bom.db"));   // 先頭に BOM のある設定(ctxf.py も読み飛ばす)
  assert.equal(indexFile(cfg, '[index]\npath = "a\\\\b.db"\n'), at("a\\b.db"));
  const root = tree();
  assert.equal(indexFile(join(root, "nowhere", "config.toml")), join(root, "nowhere", "index.db"));   // 読めない
  writeFileSync(join(root, "indexed", ".cf", "config.toml"), '[index]\npath = "engine.db"\n');
  assert.equal(indexFile(join(root, "indexed", ".cf", "config.toml")), join(root, "indexed", ".cf", "engine.db"));
});

// indexer.py の build_index が出す行の形(_Progress と log)
const LINES = [
  "  取り込み中: 1,200 ファイル / 9,000 passage",
  "取り込みと分割: 8,123 ファイル / 2,000,000 行 / 61,000 passage(36.0 秒)",
  "  前の索引の埋め込みを使い回します: 0 passage、",
  "  埋め込み中: 6,100 / 61,000 passage(40 件/秒、残り 約 1500 秒)",
  "埋め込み: 61,000 passage を計算、0 passage を使い回し、中身の無い 3 passage は埋め込まず(1500.0 秒、モデル m、CPU、4 プロセス)",
  "索引ができました: C:\\w\\.cf\\index.db(120.0 MB、合計 1600.0 秒)",
];

test("parseProgress は最後の段階を返す", () => {
  const upTo = (n) => LINES.slice(0, n).join("\n");
  assert.deepEqual(parseProgress(""), { phase: "start" });
  assert.deepEqual(parseProgress(upTo(1)), { phase: "ingest", files: 1200 });
  assert.deepEqual(parseProgress(upTo(3)), { phase: "ingested", files: 8123, passages: 61000 });
  assert.deepEqual(parseProgress(upTo(4)), { phase: "embed", done: 6100, total: 61000, eta: 1500 });
  assert.deepEqual(parseProgress(upTo(5)), { phase: "embedded" });
  assert.deepEqual(parseProgress(upTo(6)), { phase: "done" });
  // 分母の分かる取り込みの行(0.6.2 から)は、何 % かと残りの秒数も返す
  assert.deepEqual(parseProgress("  取り込み中: 1,200 ファイル / 9,000 passage(15%、残り 約 40 秒)"),
    { phase: "ingest", files: 1200, pct: 15, eta: 40 });
  assert.deepEqual(parseAutoProgress("[12:34:56]   取り込み中: 20 ファイル / 300 passage(100%、残り 約 0 秒)"),
    { phase: "ingest", files: 20, pct: 100, eta: 0 });
});

test("progressNote: 段階が変わったとき・1 割ごと・1 分ごとに出す", () => {
  let r = progressNote({}, { phase: "start" }, 0, 0);
  assert.equal(r.note, "");                                  // 始めてすぐは出さない
  assert.equal(progressNote(r.state, { phase: "start" }, 30000, 30).note, "");
  assert.match(progressNote(r.state, { phase: "start" }, 61000, 61).note, /準備しています.*61 秒/);
  r = progressNote(r.state, { phase: "ingest", files: 100 }, 62000, 62);
  assert.match(r.note, /^context-foundation: ファイルを取り込んでいます\(100 ファイル/);
  r = progressNote(r.state, { phase: "embed", done: 6100, total: 61000, eta: 1500 }, 70000, 70);
  assert.match(r.note, /6,100\/61,000 passage\(10%、残り 約 25 分、経過 70 秒\)/);
  // 同じ 1 割の中では出さない。次の 1 割でも、前から 10 秒たっていなければ出さない
  assert.equal(progressNote(r.state, { phase: "embed", done: 6200, total: 61000, eta: 1400 }, 90000, 90).note, "");
  assert.equal(progressNote(r.state, { phase: "embed", done: 12200, total: 61000, eta: 30 }, 75000, 75).note, "");
  assert.match(progressNote(r.state, { phase: "embed", done: 12200, total: 61000, eta: 30 }, 81000, 81).note, /20%、残り 約 30 秒/);
  assert.match(progressNote(r.state, { phase: "embedded" }, 82000, 82).note, /索引を書いています/);
  assert.equal(progressNote(r.state, { phase: "done" }, 83000, 83).note, "");
  // 同じ 1 割の中でも、1 分たてば出す(長い埋め込みで、何分も黙らない)
  r = progressNote({}, { phase: "embed", done: 6100, total: 61000, eta: 1500 }, 0, 0);
  assert.equal(progressNote(r.state, { phase: "embed", done: 6200, total: 61000, eta: 1400 }, 59000, 59).note, "");
  assert.match(progressNote(r.state, { phase: "embed", done: 6200, total: 61000, eta: 1400 }, 60000, 60).note, /6,200\/61,000 passage\(10%/);
});

test("progressNote: 分母の分かる取り込みは、何 % かと残りの時間を 1 割ごとに出す", () => {
  const at = (pct, files, eta) => ({ phase: "ingest", files, pct, eta });
  let r = progressNote({ phase: "start", at: 0 }, at(3, 300, 95), 5000, 5);
  assert.equal(r.note, "context-foundation: ファイルを取り込んでいます(3%、300 ファイル、残り 約 2 分、経過 5 秒)");
  // 同じ 1 割の中では出さない。次の 1 割でも、前から 10 秒たっていなければ出さない
  assert.equal(progressNote(r.state, at(9, 900, 90), 30000, 30).note, "");
  assert.equal(progressNote(r.state, at(12, 1200, 80), 9000, 9).note, "");
  r = progressNote(r.state, at(12, 1200, 80), 16000, 16);
  assert.match(r.note, /\(12%、1,200 ファイル、残り 約 1 分、経過 16 秒\)/);
  // 1 割進まなくても、1 分たてば出す(大きなコードで、1 割に何分もかかるとき)
  assert.equal(progressNote(r.state, at(14, 1400, 70), 75000, 75).note, "");
  assert.match(progressNote(r.state, at(14, 1400, 70), 76000, 76).note, /\(14%、1,400 ファイル/);
  // 100% は出さない(終わりは「取り込みと分割が終わりました」で出す)。残りの時間が無ければ、% だけ
  assert.equal(progressNote(r.state, at(100, 8000, 0), 90000, 90).note, "");
  assert.match(progressNote(r.state, at(50, 4000, null), 90000, 90).note, /\(50%、4,000 ファイル、経過 90 秒\)/);
});

test("repairCommand は入口の英語の知らせから直すコマンドを取り出す", () => {
  const out = "context-foundation is not set up on this PC. Search with grep meanwhile. To set it up, ask the user first " +
    '(it downloads ...), then run: python -I "C:\\p\\ctxf.py" setup\nA Copilot session that is already running ...\n';
  assert.equal(repairCommand(out), 'python -I "C:\\p\\ctxf.py" setup');
  assert.equal(repairCommand("nothing"), "");
});

test("logTail は、最後の空でない行を返す", () => {
  assert.equal(logTail("1\n\n2\n3\n4\n5\n"), "2\n3\n4\n5");
  assert.equal(logTail("a\nb\n", 1), "b");
  assert.equal(logTail(undefined), "");
});

test("escapeMarkdown は、Windows の絶対パスをコードの囲みに入れ、ほかの場所の記号の前の \\ を二重にする", () => {
  // 絶対パスは、\ を二重にしない(Copilot CLI 1.0.115 は、絶対パスの \ をそのまま出すので、二重にすると 2 つ出る)
  assert.equal(escapeMarkdown("E:\\src\\Proj\\.cf"), "`E:\\src\\Proj\\.cf`");
  assert.equal(escapeMarkdown("できました(2 秒、E:\\ws\\.cf\\index.db)。ログ: E:\\ws\\.cf\\x.log"),
    "できました(2 秒、`E:\\ws\\.cf\\index.db`)。ログ: `E:\\ws\\.cf\\x.log`");
  assert.equal(escapeMarkdown("設定(E:\\ws\\.cf\\config.toml。source: app)"), "設定(`E:\\ws\\.cf\\config.toml`。source: app)");
  // "…" で囲んだパス(コマンドの引数)は、引用符ごと囲む(囲みの両側に出る空白が、引用符の内側に入らないように)
  assert.equal(escapeMarkdown('python -I "D:\\home\\x y\\.copilot\\ctxf.py" setup'), 'python -I `"D:\\home\\x y\\.copilot\\ctxf.py"` setup');
  assert.equal(escapeMarkdown("\\\\srv\\share\\.cf と D:/a/.cf"), "`\\\\srv\\share\\.cf` と `D:/a/.cf`");
  // 空白を含むパスは、\ を含む続きまでを 1 つの囲みにする(次の語に \ が無ければ、そこで終わる)
  assert.equal(escapeMarkdown("置き場: C:\\Program Files\\cf\\.x です"), "置き場: `C:\\Program Files\\cf\\.x` です");
  assert.equal(escapeMarkdown("E:\\ws と ws\\.cf"), "`E:\\ws` と ws\\\\.cf");
  // 絶対パスでない場所は、これまでどおり \ を二重にする(そのままだと、\ が消える)
  assert.equal(escapeMarkdown("相対 ws\\.cf\\index.db"), "相対 ws\\\\.cf\\index.db");
  assert.equal(escapeMarkdown("NOTE:\\.x"), "NOTE:\\\\.x");                    // 語の途中の「E:\」は、ドライブ名ではない
  // 元からあるコードの囲みは、そのまま残す(中にパスがあっても、囲みを足さない)
  assert.equal(escapeMarkdown('次を実行: `python -I "E:\\p\\.x\\ctxf.py" index` と E:\\a\\.cf'),
    '次を実行: `python -I "E:\\p\\.x\\ctxf.py" index` と `E:\\a\\.cf`');
  assert.equal(escapeMarkdown("パスの無い文"), "パスの無い文");
});

test("makeNotifier: タイムラインに出す。ダイアログは出さない(0.8.0 から)", async () => {
  const logs = [];
  let dialogs = 0;
  const session = {
    capabilities: { ui: { elicitation: true } },
    log: async (m, o) => { logs.push([m, o.level ?? "", o.ephemeral]); },
    ui: { elicitation: async () => { dialogs += 1; } },
  };
  const n = makeNotifier(() => session, {});
  await n.say("できました C:\\w\\.cf");
  await n.say("だめでした C:\\w\\.cf", "error");
  await n.say("止まりました", "warning");
  await new Promise((r) => setTimeout(r, 10));
  // level の無い文は Markdown として出るので、パスを囲む。error と warning はそのまま
  assert.deepEqual(logs, [["できました `C:\\w\\.cf`", "", true], ["だめでした C:\\w\\.cf", "error", true], ["止まりました", "warning", true]]);
  assert.equal(dialogs, 0);
  assert.deepEqual(Object.keys(n).sort(), ["app", "say"]);
});

test("makeNotifier: SDK の場所が分からなければアプリとみなす(アプリは error しか表示しない)", () => {
  const session = { log: async () => { } };
  assert.equal(makeNotifier(() => session, {}).app, true);
  // Copilot CLI は、自分の配布物の中の SDK を渡す
  const cli = { COPILOT_SDK_PATH: "C:\\cli\\dist\\sdk", COPILOT_CLI_DIST_DIR: "C:\\cli\\dist" };
  assert.equal(makeNotifier(() => session, cli).app, false);
  assert.equal(makeNotifier(() => session, { ...cli, COPILOT_SDK_PATH: "D:\\app\\sdk" }).app, true);
});

// アプリでは、仕事(サーバーを起こして canvas を開く)が終わるまでコマンドを終えない(0.7 までと同じ)
test("commandHandler: 待つとき(アプリ)は、仕事が終わるまで終えない", async () => {
  let finishWork;
  const h = commandHandler(async () => { await new Promise((r) => { finishWork = r; }); }, true, () => { });
  let ended = false;
  const run = h({ args: "" }).then(() => { ended = true; });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ended, false);
  finishWork();
  await run;
  assert.equal(ended, true);
});

test("commandHandler: 待たないとき(CLI)は、すぐ戻り、失敗は onError に渡す", async () => {
  let release, failed = null;
  const h = commandHandler(async () => {
    await new Promise((r) => { release = r; });
    throw new Error("こわれた");
  }, false, (err) => { failed = err.message; });
  await h({ args: "" });  // 仕事が終わる前に戻る
  assert.equal(failed, null);
  release();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(failed, "こわれた");
});

test("commandHandler: 知らせることも失敗したら、黙って終える(拾われない reject で拡張を落とさない)", async () => {
  const unhandled = [];
  const onUnhandled = (err) => unhandled.push(err);
  process.on("unhandledRejection", onUnhandled);
  try {
    const fail = () => { throw new Error("知らせられない"); };
    await commandHandler(async () => { throw new Error("だめ"); }, false, fail)({});
    await commandHandler(async () => { throw new Error("だめ"); }, true, fail)({});
    await new Promise((r) => setTimeout(r, 20));
    assert.deepEqual(unhandled, []);
  } finally {
    process.off("unhandledRejection", onUnhandled);
  }
});

test("sessionFolder: 絶対パスの文字列だけを作業フォルダにする(拡張の今のフォルダでは代えない)", () => {
  const abs = process.platform === "win32" ? "C:\\work\\game" : "/work/game";
  assert.equal(sessionFolder(undefined, "", abs), abs);
  assert.equal(sessionFolder(abs, "/other"), abs);
  // 相対パス・文字列でないもの・空は使わない(拡張の今のフォルダから数えない)
  assert.equal(sessionFolder("game", ".", "..\\x", 12, null, {}), "");
  assert.equal(sessionFolder(), "");
  // Windows では、ドライブか \\\\ から書いたものだけ(\\work や /work は、今のドライブから数える)
  for (const p of ["C:\\w", "c:/w", "\\\\server\\share\\w"]) assert.ok(fullPath(p, "win32"), p);
  for (const p of ["\\work", "/work", "C:w", "w", "\\\\", ""]) assert.ok(!fullPath(p, "win32"), p);
  assert.ok(fullPath("/work", "linux") && !fullPath("work", "linux"));
  assert.match(NO_SESSION_FOLDER_TEXT, /作業フォルダが分からない/);
});

test("commandSafe: シェルが別の意味に読む文字を含むパスは、コマンドの形で書かない", () => {
  for (const ok of ["D:\\work\\a b\\.cf\\index.db", "/home/a/プロジェクト/.cf/index.db", "E:\\w (1)\\x+y,z~1"]) {
    assert.ok(commandSafe(ok), ok);
  }
  for (const bad of ["C:\\w\\$HOME\\x", "C:\\w\\%TEMP%\\x", "/w/`id`/x", '/w/a"b', "/w/a'b", "/w/a;b", "/w/a&b", "/w/a|b", "/w/a!b",
    "/w/\u2018x\u2019", "", undefined]) {
    assert.ok(!commandSafe(bad), String(bad));
  }
});

test("commandHandler: 待つときに仕事が失敗しても、知らせてから終える", async () => {
  let failed = null;
  await commandHandler(async () => { throw new Error("だめ"); }, true, (err) => { failed = err.message; })({});
  assert.equal(failed, "だめ");
});

// Copilot CLI 1.0.113 は @microsoft/copilot-sdk だけを、1.0.112 まで と GitHub Copilot app は @github/copilot-sdk だけを
// 同梱の SDK に向ける。見つからないときの誤りは、Node.js の ERR_MODULE_NOT_FOUND と同じ形にする
const notFound = (name) => Object.assign(new Error(`Cannot find package '${name.split("/").slice(0, 2).join("/")}' imported from x`),
  { code: "ERR_MODULE_NOT_FOUND" });

test("loadSdk: 新しい名前(@microsoft)を先に試す", async () => {
  const tried = [];
  const m = await loadSdk(async (n) => { tried.push(n); return { which: n }; });
  assert.deepEqual(m, { which: "@microsoft/copilot-sdk/extension" });
  assert.deepEqual(tried, ["@microsoft/copilot-sdk/extension"]);
  assert.deepEqual(SDK_NAMES, ["@microsoft/copilot-sdk/extension", "@github/copilot-sdk/extension"]);
});

test("loadSdk: 新しい名前が無ければ、古い名前(@github)を読む", async () => {
  const m = await loadSdk(async (n) => {
    if (n.startsWith("@microsoft/")) throw notFound(n);
    return { which: n };
  });
  assert.deepEqual(m, { which: "@github/copilot-sdk/extension" });
});

test("loadSdk: どちらも無ければ、名前を挙げて止まる", async () => {
  await assert.rejects(loadSdk(async (n) => { throw notFound(n); }),
    /SDK が見つかりません.@microsoft\/copilot-sdk\/extension、@github\/copilot-sdk\/extension./);
});

test("loadSdk: SDK の中の誤り(ほかのパッケージが無いなど)は、次を試さずに投げる", async () => {
  const tried = [];
  const inner = Object.assign(new Error("Cannot find package 'vscode-jsonrpc' imported from sdk"), { code: "ERR_MODULE_NOT_FOUND" });
  await assert.rejects(loadSdk(async (n) => { tried.push(n); throw inner; }), (e) => e === inner);
  assert.deepEqual(tried, ["@microsoft/copilot-sdk/extension"]);
  const syntax = new SyntaxError("Unexpected token");
  await assert.rejects(loadSdk(async () => { throw syntax; }), (e) => e === syntax);
});

const TOKEN = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-abcde";
const UI_READY = { url: `http://127.0.0.1:51234/?t=${TOKEN}`, port: 51234, pid: 4321 };

test("parseReady: ctxf.py ui --json の 1 行を読み、形の違うものは null", () => {
  assert.deepEqual(parseReady(JSON.stringify(UI_READY)), UI_READY);
  for (const bad of ["", "not json", "context-foundation is not set up", "null", "[]",
    JSON.stringify({ ...UI_READY, port: 1 }), JSON.stringify({ ...UI_READY, pid: 0 }), JSON.stringify({ ...UI_READY, pid: "1" }),
    JSON.stringify({ ...UI_READY, url: `http://localhost:51234/?t=${TOKEN}` }),
    JSON.stringify({ ...UI_READY, url: `http://127.0.0.1:51234/?t=${TOKEN}&x=1` }),
    JSON.stringify({ ...UI_READY, url: `http://127.0.0.1:51234/?t=short` }),
    JSON.stringify({ ...UI_READY, url: `https://127.0.0.1:51234/?t=${TOKEN}` }),
    JSON.stringify({ ...UI_READY, url: "file:///C:/x.html" })]) {
    assert.equal(parseReady(bad), null, bad);
  }
});

test("searchUrl: 最初の質問は fragment に入れる(query string には入れない)", () => {
  assert.equal(searchUrl(UI_READY.url), UI_READY.url);
  assert.equal(searchUrl(UI_READY.url, "  "), UI_READY.url);
  const u = searchUrl(UI_READY.url, "GPU のバッファ & pool #1");
  assert.equal(u, `${UI_READY.url}#q=${encodeURIComponent("GPU のバッファ & pool #1")}`);
  assert.equal(new URL(u).search, `?t=${TOKEN}`);
  assert.equal(decodeURIComponent(new URL(u).hash.slice(3)), "GPU のバッファ & pool #1");
  assert.throws(() => searchUrl("http://evil.example/?t=x", "q"), /URL の形が違います/);
  // 形の違う URL の誤りの文にも、URL(合言葉)を入れない
  assert.throws(() => searchUrl(`http://127.0.0.1:1/?t=${TOKEN}&x`), (e) => !e.message.includes(TOKEN));
});

test("searchUrl: 片割れのサロゲートがあっても投げない(置き換えて開く)", () => {
  const u = searchUrl(UI_READY.url, "abc\uD83D");
  assert.equal(decodeURIComponent(new URL(u).hash.slice(3)), "abc\uFFFD");
  assert.equal(decodeURIComponent(new URL(searchUrl(UI_READY.url, "\uDE00x")).hash.slice(3)), "\uFFFDx");
  // そろっているものは、そのまま
  assert.equal(decodeURIComponent(new URL(searchUrl(UI_READY.url, "a\u{1F600}b")).hash.slice(3)), "a\u{1F600}b");
});

test("uiArgs: 読み取りだけの ui を、JSON の 1 行・ブラウザーを開かない・親の pid つきで起こす", () => {
  assert.deepEqual(uiArgs("P/ctxf.py", "W/.cf/index.db", 99),
    ["P/ctxf.py", "ui", "--json", "--no-open", "--config", "W/.cf/index.db", "--parent-pid", "99"]);
  // 索引がまだ無い作業フォルダは、--workspace で開く(--config は付けない)
  assert.deepEqual(uiArgs("P/ctxf.py", "W/.cf/index.db", 99, "W"),
    ["P/ctxf.py", "ui", "--json", "--no-open", "--workspace", "W", "--parent-pid", "99"]);
});

test("browserCommand: シェルを通さず、OS の開き方で開く。この画面の URL のほかは開かない", () => {
  const u = searchUrl(UI_READY.url, "a&b|c");
  // Windows は System32 の rundll32.exe を絶対パスで(作業フォルダの rundll32 を拾わない)
  assert.deepEqual(browserCommand(u, "win32", { SystemRoot: "C:\\Windows" }),
    { cmd: "C:\\Windows\\System32\\rundll32.exe", args: ["url.dll,FileProtocolHandler", u] });
  assert.equal(browserCommand(u, "win32", { SystemRoot: "D:\\Win\\" }).cmd, "D:\\Win\\System32\\rundll32.exe");
  assert.deepEqual(browserCommand(u, "darwin"), { cmd: "/usr/bin/open", args: [u] });
  assert.deepEqual(browserCommand(u, "linux"), { cmd: "xdg-open", args: [u] });
  assert.equal(browserCommand(u, "aix"), null);
  for (const bad of ["C:\\Windows\\System32\\calc.exe", "file:///etc/passwd", "https://example.com/", "", undefined]) {
    assert.equal(browserCommand(bad, "win32"), null, String(bad));
  }
});

test("searchFailureMessage: 用意を直せない・索引を読めない・ほかの終わり方", () => {
  const notReady = "context-foundation is not set up on this computer yet. Search with grep; then run: python -I \"P\\ctxf.py\" setup";
  const m4 = searchFailureMessage(4, notReady, "L", "python -I x setup");
  assert.match(m4, /用意\(setup\)が済んでいない/);
  assert.match(m4, /ターミナルで次を実行してから、もう一度 \/context-find を打ってください:\npython -I "P\\ctxf.py" setup$/);
  // 入口の文から直すコマンドを読めなければ、渡された用意のコマンドを出す
  assert.match(searchFailureMessage(4, "", "L", "python -I x setup"), /\npython -I x setup$/);
  // 読めない索引は、索引のファイルを消すか名前を変えてから、画面で作り直す(コマンドは勧めない。読めないままでは、
  // CLI も終わる)
  const m3 = searchFailureMessage(3, "", "L.log", "S", "python -I x index --config C");
  assert.match(m3, /索引を読めなかった.*L\.log\n索引のファイル\(\.cf フォルダの index\.db\)を消すか、別の名前に変えてから \/context-find を打つと/s);
  assert.doesNotMatch(m3, /python -I x index/);
  // CF_CONFIG で設定を指しているときは、画面は開かない。消してから、ターミナルのコマンドで(書けなければ、文だけ)
  const fixed = searchFailureMessage(3, "", "L.log", "S", "python -I x index --config C", false);
  assert.match(fixed, /索引のファイルを消すか、別の名前に変えてから、ターミナルで次を実行すると、作り直せます:\npython -I x index --config C$/);
  assert.doesNotMatch(fixed, /context-find/);
  assert.match(searchFailureMessage(3, "", "L.log", "S", "", false), /L\.log\nCF_CONFIG の指す索引を、ターミナルで作り直してください$/);
  // ログを作れなかったとき("")は、無いファイルを指さない
  assert.doesNotMatch(searchFailureMessage(3, "", "", "S"), /ログ/);
  assert.doesNotMatch(searchFailureMessage(1, "boom\n", "", "S"), /ログ/);
  const m1 = searchFailureMessage(1, "line1\nOSError: port in use\n", "L.log", "S");
  assert.match(m1, /終了コード 1/);
  assert.match(m1, /L\.log/);
  assert.match(m1, /port in use/);
  // 無くしたコマンドは、どの文も勧めない(0.8.0 から)
  for (const m of [m4, m3, m1]) assert.doesNotMatch(m, /context-(index|setup)/);
});

test("searchFailureMessage: 打ち直すコマンドは /context-find(skill の context-search ではない)", () => {
  const m4 = searchFailureMessage(4, "", "L", "python -I x setup");
  assert.ok(m4.includes(`/${FIND_COMMAND} `) && !m4.includes("/context-search"));
  assert.equal(FIND_COMMAND, "context-find");
  assert.equal(SEARCH_CANVAS_ID, "context-search");          // canvas の id は変えない
  assert.match(searchCanvasDeclaration().description, /\/context-find\b/);
});

test("searchTarget: 索引がどこにも無ければ、セッションの作業フォルダに作る場所を返す(家のフォルダを指さない)", () => {
  const root = tree();
  try {
    const ws = join(root, "ws", "sub");
    // 0.7.4 と 0.7.5 は、ここで "" を返し、作業フォルダが「.」(子が動く家のフォルダ)になっていた
    const none = searchTarget(ws, {});
    assert.deepEqual(none, { config: join(ws, ".cf", "index.db") });
    assert.equal(workspaceOf(none.config), ws);
    assert.deepEqual(uiArgs("C", none.config, 7, workspaceOf(none.config)).slice(1, 6), ["ui", "--json", "--no-open", "--workspace", ws]);
    // 設定ファイルだけがある(索引はまだ): その設定のまま開く(親へさかのぼって見つける)
    const cfg = join(root, "indexed", ".cf", "config.toml");
    assert.deepEqual(searchTarget(join(root, "indexed", "deep", "er"), {}), { config: cfg });
    // 索引がある: その設定で開く
    assert.deepEqual(searchTarget(join(root, "indexed"), {}, () => "", () => true), { config: cfg });
    // CF_CONFIG で指した設定に索引が無ければ、画面は開かず、ターミナルのコマンドを知らせる
    const m = searchTarget(ws, { CF_CONFIG: cfg }, (c) => `REBUILD ${c}`).message;
    // 作り直すコマンドを書けないパスでも、文が途中で切れない
    const bare = searchTarget(ws, { CF_CONFIG: cfg }, () => "").message;
    assert.match(bare, /まだ索引がありません。ターミナルで、その設定を --config に渡して ctxf\.py index を実行すると作れます$/);
    assert.match(m, /まだ索引がありません。ターミナルで次を実行すると作れます: REBUILD /);
    assert.ok(m.endsWith(cfg) && !/context-index/.test(m));
    // CF_CONFIG の指す先が無い
    assert.match(searchTarget(ws, { CF_CONFIG: join(root, "nope") }).message, /見つかりません.*CF_CONFIG を外すか/);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("noArgsText: コマンドは引数を取らない。打たれていたら、そのことを 1 行で知らせる(画面は開く)", () => {
  assert.equal(FIND_COMMAND, "context-find");
  for (const args of ["", "   ", undefined, null]) assert.equal(noArgsText(FIND_COMMAND, args), "");
  assert.equal(noArgsText(FIND_COMMAND, " buffer pool"),
    "context-foundation: /context-find は引数を取りません(質問は、画面の検索欄に打ってください)");
  assert.match(noArgsText(FIND_COMMAND, "--browser"), /\/context-find は引数を取りません/);
});

test("system32・killTreeCommand: Windows は System32 の taskkill.exe を絶対パスで、子のプロセスごと(/T)止める", () => {
  assert.equal(system32("x.exe", { SystemRoot: "C:\\Windows" }), "C:\\Windows\\System32\\x.exe");
  assert.equal(system32("x.exe", { windir: "E:\\W" }), "E:\\W\\System32\\x.exe");
  assert.equal(system32("x.exe", {}), "C:\\Windows\\System32\\x.exe");
  assert.deepEqual(killTreeCommand(123, "win32", { SystemRoot: "C:\\Windows" }),
    { cmd: "C:\\Windows\\System32\\taskkill.exe", args: ["/PID", "123", "/T", "/F"] });
  assert.equal(killTreeCommand(123, "linux"), null);        // ほかの OS は、プロセスのグループに送る
  for (const bad of [0, -1, 1.5, "123", undefined]) assert.equal(killTreeCommand(bad, "win32"), null, String(bad));
});

test("searchOpenedText: パネル・ブラウザーで開けたときは URL を書かない。開けなかったときだけ 1 回書く", () => {
  const u = searchUrl(UI_READY.url, "q");
  for (const how of ["canvas", "browser"]) {
    const t = searchOpenedText(how, u);
    assert.ok(!t.includes(TOKEN) && !t.includes("http"), how);
  }
  const m = searchOpenedText("manual", u);
  assert.equal(m.split(TOKEN).length - 1, 1);
  assert.match(searchOpenedText("canvas"), /: 検索の画面をパネルに開きました$/);
  assert.ok(m.endsWith(u) && m.includes(SEARCH_LIFETIME_TEXT));
  // 寿命の説明は、サーバーの実際の終わり方(親が終わるか、30 分使わない)に合わせる
  assert.match(SEARCH_LIFETIME_TEXT, /Copilot を終える/);
  assert.match(SEARCH_LIFETIME_TEXT, /30 分/);
  assert.ok(!/セッションの間だけ/.test(SEARCH_LIFETIME_TEXT));
});

// ---- uiServerPool(ensureUiServer の一生): 偽の子のプロセスと時計で確かめる
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";

function fakeChild(pid) {
  const c = new EventEmitter();
  c.pid = pid;
  c.exitCode = null;
  c.signalCode = null;
  c.stdout = new PassThrough();
  c.unrefed = false;
  c.unref = () => { c.unrefed = true; };
  c.ready = (info = UI_READY) => c.stdout.write(JSON.stringify({ ...info, pid }) + "\n");
  c.end = (code) => {
    c.exitCode = code;
    c.emit("exit", code, null);
    c.stdout.end();
    setImmediate(() => c.emit("close", code, null));
  };
  return c;
}

function fakePool(opts = {}) {
  const started = [];
  const killed = [];
  const timers = [];
  const pool = uiServerPool({
    start: (config) => {
      if (opts.throws) throw new Error("spawn EACCES");
      const c = fakeChild(1000 + started.length);
      started.push({ config, child: c });
      return c;
    },
    killTree: (child) => {
      killed.push(child.pid);
      if (opts.killThrows) throw new Error("taskkill failed");
    },
    texts: {
      timeout: (config) => `timeout ${config}`,
      exit: (code, out) => {
        if (opts.exitThrows) throw new Error("文を作れない");
        return `exit ${code} ${out.trim()}`;
      },
      error: (err) => `cannot start: ${err.message}`,
    },
    ...(opts.keyOf ? { keyOf: opts.keyOf } : {}),
    timers: {
      setTimeout: (fn, ms) => { const t = { fn, ms, cleared: false }; timers.push(t); return t; },
      clearTimeout: (t) => { t.cleared = true; },
    },
  });
  return { pool, started, killed, timers };
}

const tick = () => new Promise((done) => setImmediate(done));

test("uiServerPool: 同じ設定かは keyOf で見分ける(Windows では、大文字と小文字・区切りの違いで 2 つ起こさない)", async () => {
  const { pool, started } = fakePool({ keyOf: (c) => c.replace(/\//g, "\\").toLowerCase() });
  const p1 = pool.ensure("E:\\ws\\.cf\\index.db");
  const p2 = pool.ensure("e:/WS/.cf/index.db");
  assert.equal(started.length, 1);
  assert.equal(p1, p2);
  started[0].child.ready();
  await p1;
  // 鍵を渡さなければ、書かれたまま比べる
  const plain = fakePool();
  plain.pool.ensure("/ws/A/.cf/index.db");
  plain.pool.ensure("/ws/a/.cf/index.db");
  assert.equal(plain.started.length, 2);
  // 本物の鍵(pathKey)は、\\?\ と末尾の区切りも揃える
  assert.equal(pathKey("\\\\?\\Z:\\No\\Such\\"), pathKey("z:/no/such"));
});

test("stablePathKey: 索引を作る前と後で、同じ鍵になる(ジャンクション越しの作業フォルダでも)", { skip: process.platform !== "win32" }, () => {
  const root = mkdtempSync(join(tmpdir(), "cf-key-"));
  try {
    mkdirSync(join(root, "real", "ws"), { recursive: true });
    symlinkSync(join(root, "real"), join(root, "link"), "junction");
    const index = join(root, "link", "ws", ".cf", "index.db");
    const before = stablePathKey(index);                    // .cf も index.db も、まだ無い
    mkdirSync(join(root, "link", "ws", ".cf"));
    writeFileSync(index, "");
    assert.equal(stablePathKey(index), before);
    assert.equal(before, stablePathKey(join(root, "real", "ws", ".cf", "index.db")));
    assert.equal(before, stablePathKey(index.toUpperCase().replace(/\\/g, "/")));
    assert.notEqual(before, stablePathKey(join(root, "real", "other", ".cf", "index.db")));
    assert.equal(stablePathKey(""), "");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("uiServerPool: 終わったときの文を作る関数が投げても、断りの決着がつく", async () => {
  const { pool, started } = fakePool({ exitThrows: true });
  const p = pool.ensure("W/.cf/index.db");
  started[0].child.end(3);
  await assert.rejects(p, /終了コード 3.*文を作れない/);
});

test("uiServerPool: 起動して用意の 1 行を待ち、動いている間は同じ設定に使い回す", async () => {
  const { pool, started, killed, timers } = fakePool();
  const p1 = pool.ensure("W/.cf/index.db");
  assert.equal(started.length, 1);
  assert.equal(timers[0].ms, SEARCH_READY_MS);
  const line = JSON.stringify({ ...UI_READY, pid: 1000 });
  started[0].child.stdout.write(line.slice(0, 10));         // 行の途中は待つ
  await tick();
  assert.equal(timers[0].cleared, false);
  started[0].child.stdout.write(line.slice(10) + "\n");
  const info = await p1;
  assert.deepEqual(info, { ...UI_READY, pid: 1000 });
  assert.ok(timers[0].cleared && started[0].child.unrefed);
  assert.equal(pool.ensure("W/.cf/index.db"), p1);          // 同じ設定は使い回す(起こし直さない)
  assert.equal(started.length, 1);
  pool.ensure("X/.cf/index.db");                            // 別の設定は別に起こす
  assert.equal(started.length, 2);
  assert.deepEqual(killed, []);
});

test("uiServerPool: 用意の前に終わったら、その文で断り、次は起こし直す。close まで待つ", async () => {
  const { pool, started, killed } = fakePool();
  const p = pool.ensure("W");
  started[0].child.stdout.write("context-foundation is not set up\n");
  started[0].child.end(4);
  await assert.rejects(p, /exit 4 context-foundation is not set up/);
  assert.equal(pool.servers.size, 0);
  assert.deepEqual(killed, []);                             // もう終わっているものは止めない
  pool.ensure("W");
  assert.equal(started.length, 2);
});

test("uiServerPool: 打ち切り(60 秒)では、子をプロセスごと止めて断る。後から終わっても新しいものを消さない", async () => {
  const { pool, started, killed, timers } = fakePool();
  const p = pool.ensure("W");
  timers[0].fn();                                           // 時間切れ
  await assert.rejects(p, /timeout W/);
  assert.deepEqual(killed, [1000]);
  assert.equal(pool.servers.size, 0);
  const p2 = pool.ensure("W");                              // 起こし直す
  assert.equal(started.length, 2);
  started[0].child.end(1);                                  // 古い子が後から終わっても
  await tick();
  await tick();
  assert.equal(pool.servers.get("W")?.child, started[1].child);   // 新しいものは残る
  started[1].child.ready();
  assert.equal((await p2).pid, 1001);
});

test("uiServerPool: 起こせない(spawn の誤り)ときは、その文で断る", async () => {
  const { pool } = fakePool({ throws: true });
  await assert.rejects(pool.ensure("W"), /cannot start: spawn EACCES/);
  const b = fakePool();
  const p = b.pool.ensure("W");
  b.started[0].child.emit("error", new Error("ENOENT python"));
  await assert.rejects(p, /cannot start: ENOENT python/);
  assert.equal(b.pool.servers.size, 0);
});

test("uiServerPool: 終わるとき(stopAll)は、動いているものだけをプロセスごと止める", async () => {
  const { pool, started, killed } = fakePool();
  const a = pool.ensure("A");
  pool.ensure("B");
  started[0].child.ready();
  await a;
  started[1].child.exitCode = 0;                            // B の入口はもう終わっている(pid を使い回されたかもしれない)
  pool.stopAll();
  assert.deepEqual(killed, [1000]);
  assert.equal(pool.servers.size, 0);
  // 止める関数が投げても、ほかを止め続ける
  const c = uiServerPool({
    start: () => fakeChild(7), killTree: () => { throw new Error("denied"); },
    texts: { timeout: () => "", exit: () => "", error: () => "" },
    timers: { setTimeout: () => 0, clearTimeout: () => { } },
  });
  c.ensure("A");
  c.ensure("B");
  assert.doesNotThrow(() => c.stopAll());
  assert.equal(c.servers.size, 0);
});

test("uiServerPool: 終わったサーバーは使い回さず、起こし直す", async () => {
  const { pool, started } = fakePool();
  const p = pool.ensure("W");
  started[0].child.ready();
  await p;
  started[0].child.end(0);                                  // 使われずに 30 分たって終わった
  await tick();
  await tick();
  assert.equal(pool.servers.size, 0);
  const p2 = pool.ensure("W");
  assert.notEqual(p2, p);
  assert.equal(started.length, 2);
});

// 説明は、利用者が読むので日本語(0.8.2 から)。エージェントにも見えるので、開くように促さない
const JAPANESE = /[\u3041-\u3096]/;
const INVITES = /開いて|開く(?:と|こと)|してください|use this|open (?:this|it)/i;

test("canvas の宣言: id・短い日本語の説明・actions なし。canvases は配列としても { definitions } としても読める", () => {
  const d = searchCanvasDeclaration();
  assert.equal(d.id, SEARCH_CANVAS_ID);
  assert.ok(d.displayName && d.description.length < 100 && !/\n/.test(d.description));
  assert.ok(JAPANESE.test(d.description) && !INVITES.test(d.description), d.description);
  assert.ok(JAPANESE.test(d.inputSchema.properties.q.description));
  assert.equal(d.actions, undefined);
  const canvas = { declaration: d };
  const opts = canvasOptions(canvas);
  assert.ok(Array.isArray(opts));
  assert.deepEqual([...opts], [canvas]);
  assert.deepEqual(opts.definitions, [canvas]);
  assert.equal(JSON.stringify(canvasOptions({ id: "x" })), '[{"id":"x"}]');
});

test("設定の canvas: 別の id・actions なし(エージェントから索引づくりを始められない)。検索の canvas と並べて渡せる", () => {
  const d = settingsCanvasDeclaration();
  assert.equal(d.id, SETTINGS_CANVAS_ID);
  assert.notEqual(d.id, SEARCH_CANVAS_ID);
  assert.ok(d.displayName && d.description.length < 100 && !/\n/.test(d.description));
  assert.ok(JAPANESE.test(d.description) && !INVITES.test(d.description), d.description);
  assert.equal(d.actions, undefined);
  assert.equal(d.inputSchema, undefined);
  const a = { declaration: searchCanvasDeclaration() };
  const b = { declaration: d };
  const opts = canvasOptions(a, b);
  assert.deepEqual([...opts], [a, b]);
  assert.deepEqual(opts.definitions, [a, b]);
});

test("searchUrl: 設定の表示は fragment の view=settings(質問があれば、その後ろ)", () => {
  assert.equal(searchUrl(UI_READY.url, "", "settings"), `${UI_READY.url}#view=settings`);
  assert.equal(searchUrl(UI_READY.url, "a b", "settings"), `${UI_READY.url}#q=a%20b&view=settings`);
  assert.equal(searchUrl(UI_READY.url, "a b", "other"), `${UI_READY.url}#q=a%20b`);
});

test("joinWithCanvas: canvases を付けてつなぎ、断られたら付けずにつなぎ直す。宣言しないときは付けない", async () => {
  const calls = [];
  const ok = await joinWithCanvas(async (o) => { calls.push(o); return { s: 1 }; }, { commands: [] }, ["c"]);
  assert.deepEqual(ok, { session: { s: 1 }, canvases: true, error: null });
  assert.deepEqual(calls, [{ commands: [], canvases: ["c"] }]);
  calls.length = 0;
  const boom = new Error("unknown option canvases");
  const back = await joinWithCanvas(async (o) => {
    calls.push(o);
    if (o.canvases) throw boom;
    return { s: 2 };
  }, { commands: [] }, ["c"]);
  assert.deepEqual(back, { session: { s: 2 }, canvases: false, error: boom });
  assert.deepEqual(calls, [{ commands: [], canvases: ["c"] }, { commands: [] }]);
  calls.length = 0;
  const none = await joinWithCanvas(async (o) => { calls.push(o); return { s: 3 }; }, { commands: [] }, null);
  assert.deepEqual(none, { session: { s: 3 }, canvases: false, error: null });
  assert.deepEqual(calls, [{ commands: [] }]);
  // つなぎ直しも失敗したら、その誤りを投げる(黙って先へ進まない)。付けたときの誤りは cause に残す
  let n = 0;
  await assert.rejects(joinWithCanvas(async () => { throw new Error(n++ ? "down" : "first"); }, {}, ["c"]),
    (e) => e.message === "down" && e.cause?.message === "first");
  // 宣言できなかったわけを知らせる文(1 行目だけ。コマンドは使えると書く)
  const t = canvasDeclineText(new Error("unknown option canvases\nstack..."));
  assert.match(t, /unknown option canvases/);
  assert.ok(!t.includes("stack") && t.includes(`/${FIND_COMMAND}`));
});

test("joinWithCanvas: 2 つの canvas を断られたら、少ない組(検索の canvas だけ)でつなぎ直す", async () => {
  const calls = [];
  const boom = new Error("only one canvas\nstack...");
  const join = async (o) => {
    calls.push(o.canvases ?? null);
    if (o.canvases?.length > 1) throw boom;
    return { s: 1 };
  };
  const got = await joinWithCanvas(join, {}, ["a", "b"], ["a"]);
  assert.deepEqual(got, { session: { s: 1 }, canvases: true, error: boom });
  assert.deepEqual(calls, [["a", "b"], ["a"]]);
  // 少ない組も断られたら、付けずにつなぐ(誤りは初めのもの)。少ない組が無ければ、今までどおり
  calls.length = 0;
  const none = await joinWithCanvas(async (o) => {
    calls.push(o.canvases ?? null);
    if (o.canvases) throw (o.canvases.length > 1 ? boom : new Error("second"));
    return { s: 2 };
  }, {}, ["a", "b"], ["a"], null);
  assert.deepEqual(none, { session: { s: 2 }, canvases: false, error: boom });
  assert.deepEqual(calls, [["a", "b"], ["a"], null]);
  const t = settingsCanvasDeclineText(boom);
  assert.ok(t.includes("only one canvas") && !t.includes("stack") && t.includes("設定"));
});

test("canOpenCanvas: 宣言でき、ホストが canvas を描けると言い、開く RPC があるときだけ", () => {
  const s = (canvases, open = async () => ({})) => ({ capabilities: { ui: { canvases } }, rpc: { canvas: { open } } });
  assert.equal(canOpenCanvas(s(true), true), true);
  assert.equal(canOpenCanvas(s(true), false), false);
  assert.equal(canOpenCanvas(s(undefined), true), false);   // 知らせないホスト(CLI の端末など)はブラウザー
  assert.equal(canOpenCanvas(s(false), true), false);
  assert.equal(canOpenCanvas(s(true, null), true), false);
  assert.equal(canOpenCanvas({}, true), false);
  assert.equal(canOpenCanvas(undefined, true), false);
});

test("joinOptions: コマンドを、新しい SDK の interaction.commands と古い SDK の commands の両方に置く", () => {
  const commands = [{ name: "context-find", handler: () => { } }];
  const o = joinOptions(commands);
  assert.equal(o.commands, commands);
  assert.equal(o.interaction.commands, commands);
});

const T = 1_800_000_000_000;
const step = (prev, over) => autoIndexStep(prev, {
  st: null, mtime: 0, now: T, since: T - 4000, alive: () => true, log: "", logPath: "L", ...over,
});
const texts = (r) => r.notes.map((n) => [n.text, n.level]);

test("autoIndexDir: 作業フォルダから親へ、最初の .cf\\index.db の .cf(ctxf.py の find_index と同じ)", () => {
  const root = tree();
  try {
    writeFileSync(join(root, "indexed", ".cf", "index.db"), "");
    assert.equal(autoIndexDir(join(root, "indexed", "deep", "er")), join(root, "indexed", ".cf"));
    assert.equal(autoIndexDir(join(root, "ws")), "");          // config.toml だけでは、hook は何も始めない
    assert.equal(autoIndexDir(""), "");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("autoStateOf と autoStartedAt と parseAutoProgress", () => {
  assert.deepEqual(autoStateOf('{"state":"done"}'), { state: "done" });
  assert.equal(autoStateOf("{"), null);
  assert.equal(autoStateOf("[1]"), null);
  assert.equal(autoStartedAt("2026-12-07T10:00:00+0900"), Date.parse("2026-12-07T01:00:00Z"));
  assert.equal(autoStartedAt("x"), null);
  const log = "[10:00:00] 自動の差分更新を始めます: x\n  埋め込み中: 1,000 / 4,000 passage\n[10:00:05] 取り込みと分割: 3 ファイル / 9 行 / 4,000 passage\n";
  assert.deepEqual(parseAutoProgress(log), { phase: "ingested", files: 3, passages: 4000 });
  assert.deepEqual(parseAutoProgress("  埋め込み中: 1,000 / 4,000 passage"), { phase: "embed", done: 1000, total: 4000, eta: null });
});

test("autoIndexStep: 確かめだけで済んだら、最新だと 1 行出してやめる", () => {
  const running = step({}, { st: { state: "running", pid: 5, started: "2026-12-07T10:00:00+0900" }, mtime: T });
  assert.deepEqual(running.notes, []);                         // 確かめの間は出さない(すぐ終わるため)
  assert.equal(running.stop, false);
  const done = step(running.state, {
    st: { state: "done", result: "skipped", seconds: 0.1, message: "変わったファイルはありません(1,212 ファイルを確かめました)" }, mtime: T,
  });
  assert.deepEqual(texts(done), [["context-foundation: 索引は最新です(確かめに 0.1 秒)。変わったファイルはありません(1,212 ファイルを確かめました)。", ""]]);
  assert.equal(done.stop, true);
});

test("autoIndexStep: 書き直しの始まり・進み具合・終わりを出す", () => {
  const st = { state: "running", pid: 5, started: new Date(T - 20000).toISOString(), phase: "updating", reason: "変わったファイルがあります(src:a.cpp など)" };
  const a = step({}, { st });
  assert.deepEqual(texts(a), [["context-foundation: 索引を自動で更新しています。変わったファイルがあります(src:a.cpp など)。" +
    "終わるまでは、前の索引で検索します。終わったら知らせます。ログ: L", ""]]);
  // 同じ様子なら繰り返さない。埋め込みが進めば、進み具合の文で出す
  const b = step(a.state, { st, now: T + 2000, log: "  埋め込み中: 100 / 1,000 passage" });
  assert.deepEqual(texts(b), [["context-foundation: 埋め込みを計算しています 100/1,000 passage(10%、経過 22 秒)", ""]]);
  const c = step(b.state, { st, now: T + 4000, log: "  埋め込み中: 150 / 1,000 passage" });
  assert.deepEqual(c.notes, []);
  const d = step(c.state, {
    st: { state: "done", result: "updated", seconds: 31.5, phase: "updating", message: "変わったファイルがあります(src:a.cpp など)。720 ファイル(分け直し 1・埋め込み 3 passage)で作り直しました" },
    now: T + 90000, mtime: T + 90000,
  });
  assert.deepEqual(texts(d), [["context-foundation: 索引の自動の更新が終わりました(31.5 秒)。変わったファイルがあります(src:a.cpp など)。" +
    "720 ファイル(分け直し 1・埋め込み 3 passage)で作り直しました。次の検索から、新しい索引を使います", ""]]);
  assert.equal(d.stop, true);
});

test("autoIndexStep: 止まった・手動の索引づくりと重なった・保存用索引は、そう出す", () => {
  const failed = step({}, { st: { state: "done", result: "failed", seconds: 2, message: "モデルを読めません(前の索引は変更していません)" }, mtime: T });
  assert.deepEqual(texts(failed), [["context-foundation: 索引の自動の更新が止まりました。モデルを読めません(前の索引は変更していません)。検索は前の索引のままです。ログ: L", "warning"]]);
  const busy = step({}, { st: { state: "done", result: "busy", message: "手動の索引づくり(pid 9)が動いていたので、始めませんでした" }, mtime: T });
  assert.deepEqual(texts(busy), [["context-foundation: 索引の自動の更新はしませんでした。手動の索引づくり(pid 9)が動いていたので、始めませんでした。", ""]]);
  const snap = step({}, { st: { state: "done", result: "skipped", seconds: 0, message: "保存用索引は自動更新しません。更新するときは明示的に索引を作ってください" }, mtime: T });
  assert.match(snap.notes[0].text, /^context-foundation: 索引の自動の更新はしませんでした。保存用索引は/);
  // 見ていた更新の pid が消えたら、終わる前に止まったと出す
  const seen = step({}, { st: { state: "running", pid: 5, phase: "updating", reason: "r" } }).state;
  const gone = step(seen, { st: { state: "running", pid: 5, phase: "updating", reason: "r" }, alive: () => false });
  assert.equal(gone.notes[0].level, "warning");
  assert.match(gone.notes[0].text, /索引の自動の更新が、終わる前に止まりました/);
  assert.equal(gone.stop, true);
  // メモリが足りずにプロセスごと終わったときは、ログの終わりから、そう出す
  for (const line of ["OpenBLAS error: Memory allocation still failed after 10 retries, giving up.",
    "memory allocation of 340 bytes failed\nnote: run with `RUST_BACKTRACE=1` environment variable",
    "terminate called after throwing an instance of 'std::bad_alloc'\n  what():  std::bad_alloc",
    "[10:00:09] 注意: メモリが足りないので、2 秒待ってからやり直します(bad allocation)"]) {
    const r = step(seen, { st: { state: "running", pid: 5, phase: "updating", reason: "r" }, alive: () => false, log: `x\n${line}\n` });
    assert.match(r.notes[0].text, /索引の自動の更新が、PC のメモリが足りず、終わる前に止まりました/);
  }
});

test("autoIndexStep: 書き直しを始める前に消えた更新も、わけを添えて出す", () => {
  // numpy を読むところで消えると、phase(書き直しの印)を書く前なので、走っていたことだけが残る
  const cf = mkdtempSync(join(tmpdir(), "cf-auto-"));
  try {
    const put = (st, log) => {
      writeFileSync(join(cf, "auto-index.json"), JSON.stringify(st));
      writeFileSync(join(cf, "auto-index.log"), log);
    };
    const look = (prev, over) => step(prev, { ...readAutoIndex(cf), ...over });
    const at = (ms) => new Date(ms).toISOString();
    const gaveUp = "[10:00:00] 自動の差分更新を始めます: x\nOpenBLAS error: Memory allocation still failed after 10 retries, giving up.\n";
    const why = "context-foundation: 索引の自動の更新が、PC のメモリが足りず、終わる前に止まりました(前の索引のままです)。" +
      `次のセッションの始めに、もう一度確かめます。ログ: ${join(cf, "auto-index.log")}`;
    put({ state: "running", pid: 5, started: at(T - 1000) }, gaveUp);
    // 走っているところを見てから消えた
    const seen = look({}, {});
    assert.deepEqual([seen.notes, seen.stop], [[], false]);
    assert.deepEqual(texts(look(seen.state, { alive: () => false })), [[why, "warning"]]);
    // 見回りの前に消えた。待ちの起点(この例では 4 秒前)より後に始まっているので、このセッションのもの
    const gone = look({}, { alive: () => false });
    assert.deepEqual([texts(gone), gone.stop], [[[why, "warning"]], true]);
    // 手で流した更新は、ログを書き直さない。前の回のログのわけを、いま消えた更新のわけにしない
    const before = new Date(Date.now() - AUTO_WAIT_MS - 5000);
    utimesSync(join(cf, "auto-index.log"), before, before);
    assert.deepEqual(texts(look({}, { alive: () => false })), [[why.replace("PC のメモリが足りず、", ""), "warning"]]);
    // 前のセッションの更新が消えた跡は、出さない。hook がまだ動いていない(起点が無い)間も、出さない
    assert.deepEqual(look({}, { alive: () => false, since: Infinity }).notes, []);
    put({ state: "running", pid: 5, started: at(T - 4000 - AUTO_FRESH_MS - 1) }, gaveUp);
    const old = look({}, { alive: () => false });
    assert.deepEqual([old.notes, old.stop], [[], false]);
  } finally {
    rmSync(cf, { recursive: true, force: true });
  }
});

test("readAutoIndex: ログは、走っていると書いてある間だけ読む。まだ無い・書きかけなら st は null", () => {
  const cf = mkdtempSync(join(tmpdir(), "cf-auto-"));
  try {
    const logPath = join(cf, "auto-index.log");
    assert.deepEqual(readAutoIndex(cf), { st: null, mtime: 0, log: "", logMtime: 0, logPath });
    writeFileSync(logPath, "x\n");
    writeFileSync(join(cf, "auto-index.json"), '{"state":"done"}');
    const done = readAutoIndex(cf);
    assert.deepEqual([done.st, done.log], [{ state: "done" }, ""]);
    assert.ok(done.mtime > 0);
    writeFileSync(join(cf, "auto-index.json"), '{"state":"running","pid":5}');
    const running = readAutoIndex(cf);
    assert.deepEqual([running.log, running.logMtime > 0], ["x\n", true]);
    writeFileSync(join(cf, "auto-index.json"), '{"state":');
    assert.deepEqual([readAutoIndex(cf).st, readAutoIndex(cf).log], [null, ""]);
  } finally {
    rmSync(cf, { recursive: true, force: true });
  }
});

test("autoIndexStep: 古い様子は出さず、更新が現れなければ黙ってやめる", () => {
  // 前のセッションの結果(終わってから時間がたった)は、このセッションのものではない
  const old = step({}, { st: { state: "done", result: "skipped", message: "m" }, mtime: T - 4000 - AUTO_FRESH_MS - 1 });
  assert.deepEqual(old.notes, []);
  assert.equal(old.stop, false);
  // 拡張が加わる少し前に終わった結果は、出す
  assert.equal(step({}, { st: { state: "done", result: "skipped", message: "m" }, mtime: T - 4000 - AUTO_FRESH_MS }).notes.length, 1);
  // 走っていたまま止まった跡(pid がいない)は、見ていなければ出さない
  const stale = step({}, { st: { state: "running", pid: 5 }, alive: () => false });
  assert.deepEqual(stale.notes, []);
  assert.equal(stale.stop, false);
  // 待つ長さを過ぎたら、やめる。見はじめた後なら、待つ長さを過ぎても続ける
  assert.equal(step({}, { now: T - 4000 + AUTO_WAIT_MS + 1 }).stop, true);
  assert.equal(step({ seen: true }, { now: T - 4000 + AUTO_WAIT_MS + 1 }).stop, false);
  // pid の生死が分からなければ、走っているとみなす
  assert.equal(step({}, { st: { state: "running", pid: 5, phase: "updating" }, alive: () => null }).notes.length, 1);
});

test("autoIndexStep: 拡張だけが読み直されても(起点は前のまま)、前に出したものを、もう一度は出さない", () => {
  const long = { since: T - 3_600_000, born: T - 2000, alive: () => false };        // hook は 1 時間前
  const died = (ms) => step({}, { ...long, st: { state: "running", pid: 5, started: new Date(ms).toISOString() } }).notes;
  const failed = (ms) => step({}, { ...long, st: { state: "done", result: "failed", message: "m" }, mtime: ms }).notes;
  for (const ms of [T - 3_500_000, T - 120_000]) assert.deepEqual([died(ms), failed(ms)], [[], []]);
  // 読み直した後のものは出す。hook が拡張より先に始めたもの(copilot -p では、そうなる)も出す
  for (const ms of [T - 1000, T - 2000 - AUTO_WAIT_MS]) assert.deepEqual([died(ms).length, failed(ms).length], [1, 1]);
});

test("autoAnchor: 再開したセッションでは、最後の session.resume より後の出来事だけを見る", () => {
  const ev = (type, iso, hookType) => ({ type, timestamp: iso, data: hookType ? { hookType } : {} });
  const before = [ev("session.start", "2026-12-06T00:00:00Z"), ev("hook.start", "2026-12-06T00:00:01Z", "sessionStart"),
    ev("user.message", "2026-12-06T00:00:02Z")];
  const resumed = [...before, ev("session.resume", "2026-12-07T00:00:00Z")];
  assert.equal(autoAnchor(before), Date.parse("2026-12-06T00:00:01Z"));
  assert.equal(autoAnchor(resumed), null);                       // 今回の hook は、まだ動いていない
  assert.equal(autoAnchor([...resumed, ev("hook.start", "2026-12-07T00:00:05Z", "sessionStart")]), Date.parse("2026-12-07T00:00:05Z"));
  assert.equal(autoAnchor([...resumed, ev("hook.start", "2026-12-07T00:00:05Z", "sessionStart"), ev("session.resume", "2026-12-08T00:00:00Z")]), null);
});

test("autoAnchor: sessionStart の hook.start の時刻。無ければ最初の user.message。どちらも無ければ null", () => {
  const ev = (type, iso, data = {}) => ({ type, timestamp: iso, data });
  assert.equal(autoAnchor([ev("session.start", "2026-12-07T00:00:00Z")]), null);
  assert.equal(autoAnchor([ev("session.start", "2026-12-07T00:00:00Z"), ev("user.message", "2026-12-07T00:03:00Z"),
    ev("user.message", "2026-12-07T00:05:00Z")]), Date.parse("2026-12-07T00:03:00Z"));
  assert.equal(autoAnchor([ev("user.message", "2026-12-07T00:03:00Z"), ev("hook.start", "2026-12-07T00:03:01Z", { hookType: "preToolUse" }),
    ev("hook.start", "2026-12-07T00:03:02Z", { hookType: "sessionStart" })]), Date.parse("2026-12-07T00:03:02Z"));
  assert.equal(autoAnchor([ev("user.message", "x")]), null);
  assert.equal(autoAnchor(undefined), null);
});

test("autoIndexStep: hook がまだ動いていない(起点が無い)間は、打ち切らず、終わった結果も拾わない", () => {
  const before = { since: Infinity, now: T + 10 * AUTO_WAIT_MS };
  // 起動してから長くたっても、待ち続ける
  assert.equal(step({}, before).stop, false);
  // ほかのセッションの、終わったばかりの結果は拾わない(このセッションの hook は、まだこれから)
  const other = step({}, { ...before, st: { state: "done", result: "skipped", message: "m" }, mtime: before.now });
  assert.deepEqual(other.notes, []);
  assert.equal(other.stop, false);
  // 走っている更新は拾う(ほかのセッションが始めたものでも、索引は今まさに書き直されている)
  assert.equal(step({}, { ...before, st: { state: "running", pid: 5, phase: "updating", reason: "r" } }).notes.length, 1);
});

test("autoStarted: auto-index-start の出力から、更新を始めたかを読む", () => {
  assert.equal(autoStarted(JSON.stringify({ index: "C:\\w\\.cf\\index.db", started: 4242 }) + "\n"), true);
  assert.equal(autoStarted('注意\n{"index": "x", "started": null}'), false);
  assert.equal(autoStarted('{"index": null, "started": null}'), false);
  assert.equal(autoStarted("context-foundation is not set up"), false);
  assert.equal(autoStarted(""), false);
});

// ---- 子を起こすときの python・今のフォルダ・環境(0.7.0 の再レビュー)

test("findOnPath: PATH を自分でたどり、絶対パスを返す(相対・\\\\ で始まる項目・作業フォルダの下は使わない)", () => {
  const have = new Set([
    "C:\\Work\\repo\\python.exe", "C:\\Work\\repo\\tools\\python.exe", "\\\\server\\share\\python.exe",
    "C:\\Python313\\python.exe", "C:\\Home\\me\\AppData\\Local\\Programs\\Python\\Python313\\python.exe",
    "C:\\Bat\\python.bat", "C:\\Linked\\python.exe",
  ].map((x) => x.toLowerCase()));
  const isExe = (x) => have.has(x.toLowerCase());
  const real = (x) => (x.toLowerCase().startsWith("c:\\linked") ? "C:\\Work\\repo\\bin" + x.slice(9) : x);
  const env = (path) => ({ PATH: path, PATHEXT: ".COM;.EXE;.BAT;.CMD" });
  const opts = (path, banned = ["C:\\Work\\repo"]) => ({ env: env(path), platform: "win32", banned, isExe, real, home: () => "C:\\Home\\me" });
  // 相対の項目・\\ で始まる項目・ドライブの無い項目・作業フォルダの下は飛ばし、その先の C:\Python313 を返す
  assert.equal(findOnPath("python", opts(".;tools;\\\\server\\share;\\Work\\repo;C:\\Work\\repo\\tools;C:\\Python313")),
    "C:\\Python313\\python.exe");
  // 大文字小文字が違っても、作業フォルダの下と分かる
  assert.equal(findOnPath("python", opts("c:\\WORK\\Repo;C:\\Python313")), "C:\\Python313\\python.exe");
  // リンクの先が作業フォルダの下なら使わない
  assert.equal(findOnPath("python", opts("C:\\Linked;C:\\Python313")), "C:\\Python313\\python.exe");
  // .bat はシェルを通さないと起こせないので探さない
  assert.equal(findOnPath("python", opts("C:\\Bat")), null);
  // 家のフォルダとドライブの根は禁じない(その下の、利用者ごとに入れた Python を使う)
  const userPy = "C:\\Home\\me\\AppData\\Local\\Programs\\Python\\Python313";
  assert.equal(findOnPath("python", opts(userPy, ["C:\\Home\\me", "C:\\"])), userPy + "\\python.exe");
  assert.equal(findOnPath("python", opts("")), null);
  // POSIX: 実行できるファイルだけ。相対の項目は使わない
  const px = new Set(["/usr/bin/python", "/home/me/ws/bin/python"]);
  assert.equal(findOnPath("python", { env: { PATH: "bin:/home/me/ws/bin:/usr/bin" }, platform: "linux", banned: ["/home/me/ws"],
    isExe: (x) => px.has(x), real: (x) => x, home: () => "/home/me" }), "/usr/bin/python");
});

test("pythonMissingMessage: 起こせない形(.bat・.cmd の shim、py ランチャーだけ)を見分けて書く", () => {
  const msg = (path, files, banned = []) => pythonMissingMessage({ env: { PATH: path, PATHEXT: ".COM;.EXE;.BAT;.CMD" },
    platform: "win32", banned, home: () => "C:\\Home\\me",
    exists: (x) => files.map((f) => f.toLowerCase()).includes(x.toLowerCase()) });
  // pyenv-win の shim(.bat)。py ランチャーがあっても、PATH の python が shim であることを先に書く
  const shim = msg("C:\\pyenv\\shims;C:\\Windows", ["C:\\pyenv\\shims\\python.bat", "C:\\Windows\\py.exe"]);
  assert.match(shim, /C:\\pyenv\\shims\\python\.bat/);
  assert.match(shim, /shim/);
  assert.match(msg("C:\\tools", ["C:\\tools\\python.cmd"]), /python\.cmd\(バッチの shim\)/);
  // python.exe が無く、py ランチャーだけ
  const py = msg("C:\\Windows;C:\\Other", ["C:\\Windows\\py.exe"]);
  assert.match(py, /py ランチャー\(C:\\Windows\\py\.exe\)だけ/);
  assert.match(py, /Add python\.exe to PATH/);
  // 作業フォルダの .venv を activate した PATH: 「py だけ」ではなく、作業フォルダの下だから使わないと書く
  const venv = msg("C:\\Work\\repo\\.venv\\Scripts;C:\\Windows", ["C:\\Work\\repo\\.venv\\Scripts\\python.exe",
    "C:\\Windows\\py.exe"], ["c:\\work\\REPO"]);
  assert.match(venv, /作業フォルダの下の C:\\Work\\repo\\\.venv\\Scripts\\python\.exe/);
  // 作業フォルダが家のフォルダなら、その下は禁じない(findOnPath と同じ)ので、この文にはしない
  assert.doesNotMatch(msg("C:\\Home\\me\\py;C:\\Windows", ["C:\\Home\\me\\py\\python.exe", "C:\\Windows\\py.exe"],
    ["C:\\Home\\me"]), /作業フォルダの下/);
  // Store の別名(WindowsApps)。py ランチャーも別名だけなら、py ランチャーとして数える
  const store = "C:\\Profiles\\one\\Microsoft\\WindowsApps";
  assert.match(msg(store, [`${store}\\python.exe`, `${store}\\py.exe`]), /Microsoft Store の別名/);
  assert.match(msg(store, [`${store}\\py.exe`]), /py ランチャー\(.*WindowsApps\\py\.exe\)だけ/);
  // どちらも無い・相対の項目の shim は数えない
  const none = msg("tools;C:\\Other", ["tools\\python.bat"]);
  assert.match(none, /^PATH に python\(python\.exe\)が見つかりません。Python 3\.11〜3\.14/);
  // POSIX は入れ方だけ
  assert.match(pythonMissingMessage({ env: { PATH: "/usr/bin" }, platform: "linux", exists: () => false }),
    /^PATH に python が見つかりません。/);
});

test("neutralCwd・childEnv: 子の今のフォルダは家のフォルダ(無ければ System32 か /)。Windows では今のフォルダを探させない", () => {
  assert.equal(neutralCwd("win32", {}, () => "C:\\Home\\me", () => true), "C:\\Home\\me");
  assert.equal(neutralCwd("win32", { SystemRoot: "D:\\Win\\" }, () => "", () => false), "D:\\Win\\System32");
  assert.equal(neutralCwd("linux", {}, () => { throw new Error("no home"); }, () => false), "/");
  assert.equal(neutralCwd(), homedirOf());                  // この PC では、家のフォルダ
  const w = childEnv({ PATH: "x", CF_CONFIG: "ws\\.cf" }, "win32", "C:\\Work", () => "C:\\Home\\me");
  assert.equal(w.NoDefaultCurrentDirectoryInExePath, "1");
  assert.equal(w.CF_CONFIG, "C:\\Work\\ws\\.cf");                    // 相対の CF_CONFIG は、拡張の起点から数える
  assert.equal(childEnv({ CF_CONFIG: "~\\x" }, "win32", "C:\\Work", () => "C:\\Home\\me").CF_CONFIG, "C:\\Home\\me\\x");
  assert.equal(childEnv({ CF_CONFIG: "D:\\abs\\index.db" }, "win32", "C:\\Work").CF_CONFIG, "D:\\abs\\index.db");
  const l = childEnv({ CF_CONFIG: "ws/.cf" }, "linux", "/work", () => "/home/me");
  assert.equal(l.NoDefaultCurrentDirectoryInExePath, undefined);
  assert.equal(l.CF_CONFIG, "/work/ws/.cf");
  assert.equal(childEnv({}, "linux").CF_CONFIG, undefined);
});

function homedirOf() {
  return process.env.USERPROFILE || process.env.HOME || "";
}

test("hideToken: 知らせに出す文から合言葉を伏せる(URL の形のまま、t= の値だけ)", () => {
  const url = `http://127.0.0.1:51234/?t=${TOKEN}`;
  assert.equal(hideToken(`open failed: ${url}#q=x`), "open failed: http://127.0.0.1:51234/?t=…#q=x");
  assert.equal(hideToken(`a?x=1&t=${TOKEN} b`), "a?x=1&t=… b");
  assert.ok(!hideToken(`("${url}")`).includes(TOKEN));
  assert.equal(hideToken("no token here"), "no token here");
  assert.equal(hideToken(undefined), "");
  // 子の出力の末尾を出す失敗の文も伏せる
  assert.ok(!searchFailureMessage(1, `boom\n${url}\n`, "C:\\w\\.cf\\context-search.log", "x").includes(TOKEN));
});

test("uiServerPool: 用意の行の前に、JSON でない知らせの行があっても気づく(行ごとに見る)", async () => {
  const { pool, started, timers } = fakePool();
  const p = pool.ensure("cfg");
  const c = started[0].child;
  c.stdout.write("注意: 古い設定を読みました\n{\"not\": \"ready\"}\n");
  await tick();
  c.stdout.write(JSON.stringify({ ...UI_READY, pid: c.pid }).slice(0, 20));    // 行の途中で切れて届く
  await tick();
  c.stdout.write(JSON.stringify({ ...UI_READY, pid: c.pid }).slice(20) + "\n");
  const info = await p;
  assert.equal(info.url, UI_READY.url);
  assert.ok(timers[0].cleared);
});

test("uiServerPool: 打ち切りで止める道具が投げても、断りの決着がつく(例外をタイマーから漏らさない)", async () => {
  const { pool, started, killed, timers } = fakePool({ killThrows: true });
  const p = pool.ensure("cfg");
  timers[0].fn();
  await assert.rejects(p, /timeout cfg/);
  assert.deepEqual(killed, [started[0].child.pid]);
  assert.equal(pool.servers.size, 0);
});
