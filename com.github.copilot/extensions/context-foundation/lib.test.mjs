// lib.mjs の単体テスト(node --test。tests/test_plugin.py から流す)
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  chooseFallback, commandHandler, dataHome, escapeMarkdown, failureMessage, findConfig, folderChoices, folderSchema, hasLocalVenv, indexFile, isStoredConfig, MAX_FOLDER_CHOICES, pickedFolders, WHOLE_WORKSPACE, initSources, joinOptions, keywordOnly, lastCwd, loadSdk, logTail,
  makeNotifier, modelFolderPrompt, modelFolderSchema, modelMissing, modelUseResult, parseIndexArgs, pickedModelFolder, parseProgress, parseSetupProgress, planIndex, pluginRoot, progressNote, repairCommand,
  ACCEL_RETRY, accelPrompt, accelSchema, askAccel, choiceSchema, modelNotUsedReason, REINDEX_AFTER_MODEL, setupStartText, setupWhat, CPU_CHOICE, pickedYes, SETUP_NO, SETUP_YES, currentModelFolder, GPU_CHOICE, modelChoice, modelStepPrompt, pickedAccel, setupArgs, setupConfirmText,
  setupStatus, setupSteps, SDK_NAMES, setupFailureMessage, setupProgressNote, setupRuntimeFolder, splitArgs, wantDialog, workspaceOf,
  askOneOf, CHANGE_YES, changeConfirmText, changedText, computeName, embedNote, embeddingLines, folderDefaults, folderPrompt, INDEX_BUILD, INDEX_CANCEL,
  INDEX_FOLDERS, INDEX_FULL, INDEX_UPDATE, INDEX_YES, indexConfirmText, indexMenuChoices, indexMenuText, indexState, MENU_RETRY, menuSchema, pickedAction,
  folderArgs, sourcesLine, sourcesPlan, userPath,
  AUTO_FRESH_MS, AUTO_WAIT_MS, autoAnchor, autoIndexDir, autoStarted, autoIndexStep, autoStartedAt, autoStateOf, parseAutoProgress,
  browserCommand, canOpenCanvas, canvasDeclineText, canvasOptions, FIND_COMMAND, findArgs, joinWithCanvas, killTreeCommand, parseReady,
  SEARCH_CANVAS_ID, SEARCH_LIFETIME_TEXT, SEARCH_READY_MS, searchCanvasDeclaration, searchFailureMessage, searchInstanceId,
  searchOpenedText, searchUrl, system32, uiArgs, uiServerPool, childEnv, findOnPath, hideToken, neutralCwd, pythonMissingMessage,
  SETTINGS_CANVAS_ID, settingsCanvasDeclaration, settingsCanvasDeclineText,
} from "./lib.mjs";

const here = fileURLToPath(new URL(".", import.meta.url));

function tree() {
  const root = mkdtempSync(join(tmpdir(), "cf-ext-"));
  mkdirSync(join(root, "ws", "sub"), { recursive: true });
  mkdirSync(join(root, "ws", "Engine"));
  mkdirSync(join(root, "ws", "My Docs"));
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

test("splitArgs と parseIndexArgs: 引用符・full・./full", () => {
  assert.deepEqual(splitArgs(' Engine  "My Docs" '), ["Engine", "My Docs"]);
  assert.deepEqual(parseIndexArgs(""), { full: false, folders: [] });
  assert.deepEqual(parseIndexArgs("FULL"), { full: true, folders: [] });
  assert.deepEqual(parseIndexArgs("full Engine"), { full: true, folders: ["Engine"] });
  assert.deepEqual(parseIndexArgs("./full"), { full: false, folders: ["./full"] });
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

test("planIndex: 設定があれば作り直し、無ければフォルダを並べて init、並べていなければ選ばせる", () => {
  const root = tree();
  const config = join(root, "indexed", ".cf", "config.toml");
  assert.deepEqual(planIndex("", join(root, "indexed", "deep")), { action: "index", workspace: join(root, "indexed"), config, full: false });
  assert.deepEqual(planIndex("full", join(root, "indexed")), { action: "index", workspace: join(root, "indexed"), config, full: true });
  assert.match(planIndex("Engine", join(root, "indexed")).error, /設定がすでにあります/);  // 設定を黙って書き換えない
  // 設定を索引に持たせた作業フォルダ: その索引を作り直す。フォルダを替えるのは、index --reconfigure
  const db = join(root, "ws", ".cf", "index.db");
  mkdirSync(join(root, "ws", ".cf"));
  writeFileSync(db, "");
  assert.deepEqual(planIndex("", join(root, "ws", "sub")), { action: "index", workspace: join(root, "ws"), config: db, full: false });
  assert.match(planIndex("Engine", join(root, "ws")).error, /索引がすでにあります.*--reconfigure/);
  rmSync(join(root, "ws", ".cf"), { recursive: true });
  const ws = join(root, "ws");
  assert.deepEqual(planIndex("", ws), { action: "choose", workspace: ws, full: false });
  assert.deepEqual(planIndex("full", ws), { action: "choose", workspace: ws, full: true });
  assert.deepEqual(planIndex('Engine "My Docs"', ws), { action: "init", workspace: ws, folders: ["Engine", "My Docs"], full: false });
  assert.match(planIndex("Engine Nowhere", ws).error, /フォルダがありません: .*Nowhere/);
  // CF_CONFIG があれば、作業フォルダに設定が無くても、その索引を作り直す(MCP サーバーと検索も、その設定を使う)
  assert.deepEqual(planIndex("", ws, { CF_CONFIG: config }), { action: "index", workspace: join(root, "indexed"), config, full: false });
  assert.match(planIndex("", ws, { CF_CONFIG: join(root, "nowhere") }).error, /CF_CONFIG/);
});

test("folderChoices は直下のフォルダから、隠しフォルダと索引に入らない名前を除く", () => {
  const root = tree();
  const ws = join(root, "ws");
  for (const d of [".git", "node_modules", "Build", "Docs"]) mkdirSync(join(ws, d));
  writeFileSync(join(ws, "README.md"), "");
  assert.deepEqual(folderChoices(ws), { names: ["Docs", "Engine", "My Docs", "sub"], omitted: 0 });
  assert.deepEqual(folderChoices(join(root, "nowhere")), { names: [], omitted: 0 });
  const many = join(root, "many");
  for (let i = 0; i < MAX_FOLDER_CHOICES + 5; i++) mkdirSync(join(many, `d${String(i).padStart(2, "0")}`), { recursive: true });
  const m = folderChoices(many);
  assert.equal(m.names.length, MAX_FOLDER_CHOICES);
  assert.equal(m.omitted, 5);
  assert.match(folderSchema(m.names, m.omitted).properties.folders.description, /ほかに 5 個/);
  assert.doesNotMatch(folderSchema(["Docs"]).properties.folders.description, /ほかに/);
});

test("folderChoices はフォルダへのリンク・ジャンクションも候補にする(切れたリンクは出さない)", () => {
  const root = tree();
  const ws = join(root, "ws");
  // Windows ではジャンクション(管理者の権限が要らない)、ほかではフォルダへのシンボリックリンク
  symlinkSync(join(root, "indexed"), join(ws, "Linked"), "junction");
  symlinkSync(join(root, "gone"), join(ws, "Broken"), "junction");
  assert.deepEqual(folderChoices(ws).names, ["Engine", "Linked", "My Docs", "sub"]);
});

test("folderSchema と pickedFolders: 複数選べる形、初めは全部選んである、作業フォルダ全体は . にする", () => {
  const names = ["Docs", "Engine"];
  const s = folderSchema(names);
  assert.equal(s.properties.folders.type, "array");
  assert.deepEqual(s.properties.folders.items.enum, ["Docs", "Engine", WHOLE_WORKSPACE]);
  assert.deepEqual(s.properties.folders.default, ["Docs", "Engine"]);
  assert.deepEqual(pickedFolders({ folders: ["Engine"] }, names), ["Engine"]);
  assert.deepEqual(pickedFolders({ folders: ["Engine", WHOLE_WORKSPACE] }, names), ["."]);
  // 候補に無いもの(Other に書き込まれたパス)は後ろに足す
  assert.deepEqual(pickedFolders({ folders: [" \"D:\\Ref App\" ", "Engine", ""] }, names), ["Engine", "D:\\Ref App"]);
  assert.deepEqual(pickedFolders({ folders: "Docs" }, names), ["Docs"]);
  // 書き込まれたものが候補と同じフォルダなら、2 度渡さない(空白・引用符・末尾の区切り・大文字小文字)
  assert.deepEqual(pickedFolders({ folders: ["Engine", " \"Engine\" ", "engine\\", "Docs/", "D:\\", "D:\\"] }, names),
    ["Docs", "Engine", "D:\\"]);
  assert.deepEqual(pickedFolders(undefined, names), []);
  // - で始まる名前は、ctxf.py がオプションと読まないように ./ を付けて渡す
  assert.deepEqual(folderArgs(["Engine", "-old", "D:\\x", "."]), ["Engine", "./-old", "D:\\x", "."]);
});

test("userPath: 利用者が入れた相対パスは、子の今のフォルダではなく起点(作業フォルダ)から数える", () => {
  const ws = join(tmpdir(), "cf-ws");
  const home = join(tmpdir(), "cf-home-dir");
  assert.equal(userPath(ws, "Engine"), join(ws, "Engine"));
  // 区切りは、その OS のもので書く(POSIX では \ は区切りではなく、名前の 1 文字)
  assert.equal(userPath(ws, ` ${join("..", "ref")} `), join(ws, "..", "ref"));
  assert.equal(userPath(ws, "."), ws);
  assert.equal(userPath(ws, "-old"), join(ws, "-old"));
  assert.equal(userPath(ws, "~", home), home);
  assert.equal(userPath(ws, "~/models/e5", home), join(home, "models", "e5"));
  assert.equal(userPath(ws, ""), "");
  assert.equal(userPath(ws, undefined), "");
  const abs = join(tmpdir(), "elsewhere", "model");
  assert.equal(userPath(ws, abs), abs);                        // 絶対パスはそのまま
  assert.ok([userPath(ws, "x"), userPath(ws, "~/y", home)].every((a) => /^([A-Za-z]:[\\/]|[\\/])/.test(a)));
  assert.match(chooseFallback("C:\\w", ["Engine", "My Docs"]), /まだ索引がありません.*ダイアログを出せないので.*\n使い方: \/context-index.*例: \/context-index Engine "My Docs"/s);
  assert.match(chooseFallback("C:\\w", []), /例: \/context-index \./);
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

test("failureMessage は終了コードごとに、わけと次にすることを出す", () => {
  const log = "C:\\w\\.cf\\context-index.log";
  assert.match(failureMessage(4, "", log, "SETUP"), /setup.*\nSETUP$/s);
  assert.match(failureMessage(4, "", log, "SETUP"), /\/context-setup を打つか/);
  // 隣の .venv(リポジトリを取得した人)は setup.bat で直す。/context-setup は勧めない
  const local = 'context-foundation is broken. To repair it, ask the user to run "C:\\r\\setup.bat"; after that, the search tool ...';
  const m = failureMessage(4, local, log, "SETUP");
  assert.match(m, /\n"C:\\r\\setup\.bat"$/);
  assert.doesNotMatch(m, /context-setup/);
  assert.match(failureMessage(2, "a\nb\nsource のルートがありません:\n  engine: E:\\x\n", log, "S"), /前の索引はそのまま使えます.*engine: E:\\x$/s);
  assert.match(failureMessage(1, "", log, "S"), /index\.db\.new/);
  assert.match(failureMessage(1, "", log, "S", join("W", ".cf", "engine.db")), /engine\.db\.new に/);
  assert.match(failureMessage(130, "", log, "S"), /続きから/);
  assert.match(failureMessage(5, "a\n埋め込みの計算が途中で止まりました(887A0005)。\n", log, "S"),
    /埋め込みの計算が途中で誤りになり.*続きから計算します\(「すべて作り直す」を選ぶと、初めから計算します\)。前の索引はそのまま使えます。.*887A0005/s);
  assert.match(failureMessage(7, "", log, "S"), /終了コード 7/);
  assert.equal(logTail("1\n\n2\n3\n4\n5\n"), "2\n3\n4\n5");
});

const READY = {
  ready: true, gpu: true, gpu_supported: true, home: "H",
  model: { state: "installed", name: "intfloat/multilingual-e5-small", folder: "D:\\models\\e5", own_folder: true, dir_source: "user" },
};
const FRESH = { ready: false, gpu: false, gpu_supported: true, home: "H", model: null };

test("setupStatus は setup --status の最後の行の JSON を読み、読めなければ null", () => {
  assert.deepEqual(setupStatus(`warn\n${JSON.stringify(FRESH)}\n`), FRESH);
  assert.equal(setupStatus("python が見つかりません"), null);
  assert.equal(setupStatus('{"gpu": true}'), null);   // ready の無いものは使わない
  assert.equal(setupStatus(""), null);
});

test("setupSteps: GPU は Windows だけ、モデルは設定が置き場を決めていないときだけ尋ね、最後に確かめる", () => {
  assert.deepEqual(setupSteps(FRESH), ["accel", "model", "confirm"]);
  assert.deepEqual(setupSteps({ ...FRESH, gpu_supported: false }), ["model", "confirm"]);
  // 状態を読めなくても、尋ねて進める(GPU を選べるかは、この OS で決める)
  assert.deepEqual(setupSteps(null, "linux"), ["model", "confirm"]);
  assert.deepEqual(setupSteps(null, "win32"), ["accel", "model", "confirm"]);
  assert.deepEqual(setupSteps(READY), ["accel", "model", "confirm"]);   // model use で覚えたフォルダは替えられる
  const byConfig = { ...READY, model: { ...READY.model, dir_source: "config" } };
  assert.deepEqual(setupSteps(byConfig), ["accel", "confirm"]);
  assert.deepEqual(setupSteps({ ...READY, model: { state: "off" } }), ["accel", "confirm"]);
});

test("入れたモデルのフォルダを使わないわけ: 設定の model_dir と、埋め込みを切った設定", () => {
  assert.equal(modelNotUsedReason(null), "");
  assert.equal(modelNotUsedReason(READY.model), "");   // model use で覚えたものは替えられる
  assert.match(modelNotUsedReason({ ...READY.model, dir_source: "config" }), /model_dir\(D:\\models\\e5\)が置き場を決めていて/);
  assert.match(modelNotUsedReason({ own_folder: true, folder: "" }), /model_dir が置き場を決めていて/);
  assert.match(modelNotUsedReason({ state: "off" }), /埋め込みを切っているため/);
});

test("GPU の段: 前の選び方を初めの値にし、答えを GPU か CPU かに読む(読めなければ null で、前の選び方)", () => {
  assert.equal(accelSchema(READY).properties.accel.default, GPU_CHOICE);
  assert.equal(accelSchema(FRESH).properties.accel.default, CPU_CHOICE);
  assert.deepEqual(accelSchema(FRESH).properties.accel.enum, [GPU_CHOICE, CPU_CHOICE]);
  assert.match(accelPrompt(1, 3, READY), /^context-foundation の用意\(1\/3\): .*今は GPU です/);
  assert.doesNotMatch(accelPrompt(1, 3, FRESH), /今は/);
  // 読めない答えの後の尋ね直しは、段の頭の後ろにわけを添える
  assert.match(accelPrompt(1, 3, FRESH, "前の答えを読めませんでした。"), /^context-foundation の用意\(1\/3\): 前の答えを読めませんでした。\n索引づくりで/);
  assert.equal(pickedAccel({ accel: GPU_CHOICE }), true);
  assert.equal(pickedAccel({ accel: CPU_CHOICE }), false);
  assert.equal(pickedAccel({ accel: " directml " }), true);   // Other に書き込まれたもの
  assert.equal(pickedAccel({ accel: "cpu で" }), false);
  assert.equal(pickedAccel({ accel: "どちらでも" }), null);
  assert.equal(pickedAccel(undefined), null);
  assert.deepEqual(setupArgs({ gpu: true }), ["--gpu"]);
  assert.deepEqual(setupArgs({ gpu: false }), ["--cpu"]);
  assert.deepEqual(setupArgs({ gpu: null }), []);
  assert.deepEqual(setupArgs(null), []);   // 尋ねられなかった: 前の setup の選び方を引き継ぐ
});

test("モデルの段: 今のフォルダを初めの値にし、そのままなら今のまま、空なら入れない、別のフォルダなら確かめて覚える", () => {
  assert.equal(currentModelFolder(READY), "D:\\models\\e5");
  assert.equal(currentModelFolder(FRESH), "");
  assert.equal(modelFolderSchema(currentModelFolder(READY)).properties.folder.default, "D:\\models\\e5");
  assert.equal("default" in modelFolderSchema("").properties.folder, false);
  assert.match(modelStepPrompt(2, 3, READY), /^context-foundation の用意\(2\/3\): 埋め込みモデル\(intfloat\/multilingual-e5-small\)は入っています/);
  assert.match(modelStepPrompt(2, 3, FRESH), /空のまま送ると、keyword だけの検索で続けます/);
  // 入っているモデルは、欄を空にしても外れない(そう書く)
  assert.match(modelStepPrompt(2, 3, READY), /欄を空にして送っても、今のモデルのままです\(覚えたフォルダを外すときは.*model forget/);
  // model forget は、model use で覚えたフォルダにだけ効く。取得して既定の置き場にあるモデルには勧めない
  const downloaded = { ...READY, model: { ...READY.model, own_folder: false, dir_source: "" } };
  assert.match(modelStepPrompt(2, 3, downloaded), /今のモデルのままです。取り消すと/);
  assert.doesNotMatch(modelStepPrompt(2, 3, downloaded), /model forget/);
  assert.match(modelFolderSchema("D:\\m").properties.folder.description, /空にして送っても、今のモデルを使います/);
  // 仮想環境が無いうち(model が無い)は、既定のモデルの名前と入手先を出す
  assert.match(modelStepPrompt(2, 3, { ...FRESH, default_model: "org/name" }),
    /埋め込みモデル\(既定は org\/name。入手先 https:\/\/huggingface\.co\/org\/name\)のフォルダ/);
  assert.match(modelStepPrompt(2, 3, FRESH), /埋め込みモデルのフォルダを入れてください/);   // 名前を読めなければ、名前なしで尋ねる
  const missing = { ...FRESH, model: { state: "missing", name: "m", license: "MIT", size_mb: 487 } };
  assert.match(modelStepPrompt(2, 3, missing), /埋め込みモデル\(m、ライセンス MIT、約 487 MB\)のフォルダ/);
  assert.deepEqual(modelChoice("D:\\models\\e5\\", READY), { kind: "keep" });   // 末尾の区切りと大文字小文字は見ない
  assert.deepEqual(modelChoice("", READY), { kind: "keep" });
  assert.deepEqual(modelChoice("E:\\other", READY), { kind: "use", folder: "E:\\other" });
  assert.deepEqual(modelChoice("", FRESH), { kind: "none" });
  assert.deepEqual(modelChoice("E:\\m", FRESH), { kind: "use", folder: "E:\\m" });
  // 入っているモデルを替えるときの、尋ね直しの文(missing が無い)
  assert.match(modelFolderPrompt(null, "E:\\x は使えませんでした: だめ"), /^context-foundation: E:\\x は使えませんでした: だめ\n使う埋め込みモデルのフォルダを.*今のモデルのまま続けます$/s);
});

test("はい・いいえは日本語の選択肢で尋ね、選んだ yes だけを yes とみなす", () => {
  const s = choiceSchema(SETUP_YES, SETUP_NO).properties.answer;
  assert.deepEqual([s.enum, s.default], [[SETUP_YES, SETUP_NO], SETUP_YES]);
  assert.equal(pickedYes({ answer: SETUP_YES }, SETUP_YES), true);
  assert.equal(pickedYes({ answer: ` ${SETUP_YES} ` }, SETUP_YES), true);
  assert.equal(pickedYes({ answer: SETUP_NO }, SETUP_YES), false);
  assert.equal(pickedYes({ answer: "はい" }, SETUP_YES), false);   // Other に書き込まれたものは yes にしない
  assert.equal(pickedYes(undefined, SETUP_YES), false);
});

test("始めの知らせは、確かめの段と同じ「入れるもの」を言い、覚えた後の案内は full を勧めない", () => {
  assert.match(setupStartText({ gpu: true, model: { kind: "keep" } }, READY, "H"), /^用意\(setup\)を始めました。入れるもの: 済んでいるので、確かめるだけです。置き場: H/);
  assert.match(setupStartText({ gpu: false, model: null }, READY, "H"), /CPU 用に入れ直します/);
  assert.match(setupStartText({ gpu: true, model: null }, FRESH, "H"), /PyPI から約 200 MB。初めは数分/);
  assert.match(setupStartText(null, null, "H"), /済んでいれば確かめるだけです/);   // 尋ねられなかった(ダイアログを出せないホスト)
  assert.equal(setupWhat(null, READY), "済んでいるので、確かめるだけです");
  // 索引づくりは、モデルが違うときだけ自分ですべて埋め込み直す。full を勧めると、同じモデルでも埋め込み直してしまう
  assert.match(REINDEX_AFTER_MODEL, /\/context-index で「更新する」を選ぶと、このモデルで埋め込み直します/);
  // すべて作り直すのは、見分けられない入れ替え(名前も大きさも同じ別の重み)のときだけ。引数の形(full)は案内しない
  assert.match(REINDEX_AFTER_MODEL, /名前も大きさも同じ別の重みに替えたときだけ、「すべて作り直す」を選びます/);
  assert.doesNotMatch(REINDEX_AFTER_MODEL, /context-index full/);
});

// ---- /context-index(引数は取らず、ダイアログで尋ねる)

const STATE = {
  config: "C:\\w\\.cf\\config.toml", workspace: "C:\\w",
  sources: [
    { id: "Engine", root: "Engine", exists: true, inside: "" },
    { id: "docs", root: "D:\\shared\\docs", exists: true, inside: "" },
    { id: "Vendor", root: "Engine\\external\\Vendor", exists: true, inside: "Engine" },
  ],
  index: { path: "C:\\w\\.cf\\index.db", created_at: "2026-11-24T10:12:33+0900", files: 8084, passages: 72784, model: "org/model", provider: "DmlExecutionProvider" },
  embedding: { enabled: true, device: "auto", provider: "DmlExecutionProvider", model: { state: "installed", name: "org/model" } },
};

test("indexState と sourcesPlan は、最後の行の JSON を読み、読めなければ null", () => {
  assert.equal(indexState("注意: …\n" + JSON.stringify(STATE) + "\n").workspace, "C:\\w");
  assert.equal(indexState("context-foundation is not set up"), null);
  assert.equal(indexState('{"ready":true}'), null);
  const plan = { result: "would change", config: "c", keep: [], add: [{ id: "a", root: "a" }], remove: [], backup: "" };
  assert.deepEqual(sourcesPlan(JSON.stringify(plan)), plan);
  assert.equal(sourcesPlan('{"result":"changed"}'), null);
  assert.equal(sourcesPlan("フォルダがありません: C:\\w\\x"), null);
});

test("今の状態の文: フォルダ・索引・検索の種類・計算先を並べ、することを選ばせる", () => {
  const text = indexMenuText(STATE);
  assert.match(text, /^context-foundation の索引: この作業フォルダには索引があります\(C:\\w\)。/);
  // ほかの source の中にある source(ジャンクションなど)は、数だけを言う
  assert.match(text, /- 検索するフォルダ: Engine、D:\\shared\\docs\(ほかに、その中の 1 個\)/);
  assert.match(text, /- 索引: 2026-11-24 10:12 に作成、8,084 ファイル、72,784 passage、埋め込みモデル org\/model\n/);
  assert.match(text, /- 検索: 意味と keyword\(埋め込みモデル org\/model\)\n- 埋め込みの計算: GPU\(DirectML\)\n/);
  assert.match(text, /何をしますか。取り消すと、何もしません/);
  assert.deepEqual(indexMenuChoices(STATE), [INDEX_UPDATE, INDEX_FOLDERS, INDEX_FULL, INDEX_CANCEL]);
  assert.match(indexMenuText(STATE, MENU_RETRY), /^context-foundation の索引: 前の答えを読めませんでした。一覧から選んでください。\n/);
  // 索引がまだ無い・読めないときは、「索引を作る」
  const none = { ...STATE, index: null };
  assert.match(indexMenuText(none), /設定はありますが、索引がまだありません/);
  assert.deepEqual(indexMenuChoices(none), [INDEX_BUILD, INDEX_FOLDERS, INDEX_CANCEL]);
  const broken = { ...STATE, index: { path: "p", error: "IndexError_: 古い形" } };
  assert.match(indexMenuText(broken), /索引を読めません\(C:\\w。IndexError_: 古い形\)。作り直すと直ります/);
  assert.deepEqual(indexMenuChoices(broken), [INDEX_BUILD, INDEX_FOLDERS, INDEX_CANCEL]);
  // 索引の埋め込みが今のモデルと違う・無いときは、更新で埋め込み直すことを言う
  assert.match(indexMenuText({ ...STATE, index: { ...STATE.index, model: "old/model" } }), /今のモデルは org\/model なので、更新すると、すべて埋め込み直します/);
  assert.match(indexMenuText({ ...STATE, index: { ...STATE.index, model: "" } }), /keyword だけ。更新すると、意味での検索のための埋め込みを計算します/);
  // モデルが無くなったのに、索引には埋め込みがあるとき: 更新は止まる(keyword だけの索引に置き換えない)と言う
  const lost = { ...STATE, embedding: { ...STATE.embedding, model: { state: "missing", name: "org/model" } } };
  assert.match(indexMenuText(lost), /埋め込みモデル org\/model。埋め込みモデルが無いので、更新は止まります\(.*\/context-setup/);
  assert.equal(sourcesLine([{ id: "w", root: ".", exists: true, inside: "" }, { id: "gone", root: "gone", exists: false, inside: "" }]),
    "作業フォルダ全体、gone(フォルダがありません)");
});

test("検索の種類と計算先の行: モデルが無ければ keyword だけと、入れ方を言う", () => {
  const emb = (over) => ({ embedding: { ...STATE.embedding, ...over } });
  assert.deepEqual(embeddingLines(null), []);
  assert.deepEqual(embeddingLines(emb({ provider: "" }), "win32"),
    ["- 検索: 意味と keyword(埋め込みモデル org/model)", "- 埋め込みの計算: CPU(GPU で計算するなら、/context-setup で GPU を選びます)"]);
  // 設定で CPU に決めているとき・Windows でないときは、GPU を勧めない
  assert.equal(embeddingLines(emb({ provider: "", device: "cpu" }), "win32")[1], "- 埋め込みの計算: CPU");
  assert.equal(embeddingLines(emb({ provider: "" }), "linux")[1], "- 埋め込みの計算: CPU");
  assert.match(embeddingLines(emb({ model: { state: "missing", name: "org/model" } }))[0], /keyword だけ\(埋め込みモデル org\/model がありません。.*\/context-setup/);
  assert.match(embeddingLines(emb({ enabled: false, model: { state: "off" } }))[0], /keyword だけ\(作業フォルダの設定で、埋め込みを切っています\)/);
  assert.match(embeddingLines(emb({ model: { state: "unknown", error: "読めない" } }))[0], /分かりません\(読めない\)/);
  assert.equal(computeName("CUDAExecutionProvider"), "GPU(CUDA)");
  assert.equal(computeName(""), "CPU");
});

test("することの選択肢: 選んだものだけを読み、書き込まれた文は読めないとして尋ね直す", async () => {
  const choices = indexMenuChoices(STATE);
  assert.deepEqual(menuSchema(choices).properties.action, { type: "string", title: "すること", enum: choices, default: INDEX_UPDATE });
  assert.equal(pickedAction({ action: ` ${INDEX_FULL} ` }, choices), INDEX_FULL);
  assert.equal(pickedAction({ action: "full" }, choices), null);
  assert.equal(pickedAction({ action: INDEX_BUILD }, choices), null);   // この状態の選択肢に無い
  assert.equal(pickedAction({}, choices), null);
  const seen = [];
  const answers = [{ action: "accept", content: { action: "ぜんぶ" } }, { action: "accept", content: { action: INDEX_FOLDERS } }];
  const got = await askOneOf(async (retry) => {
    seen.push(retry);
    return answers[seen.length - 1];
  }, (c) => pickedAction(c, choices), MENU_RETRY);
  assert.equal(got, INDEX_FOLDERS);
  assert.deepEqual(seen, ["", MENU_RETRY]);
  assert.equal(await askOneOf(async () => ({ action: "cancel" }), (c) => pickedAction(c, choices), MENU_RETRY), null);
  await assert.rejects(askOneOf(async () => { throw new Error("no dialog"); }, () => null, MENU_RETRY), /no dialog/);
});

test("フォルダを変えるとき: 今の source にチェックを付け、直下に無い source は候補に足す", () => {
  const names = ["Docs", "Engine", "Tools"];
  // 直下の名前は、大文字小文字と区切りの違いを見ない。ほかの source の中にあるものは出さない
  assert.deepEqual(folderDefaults(names, STATE.sources), { extra: ["D:\\shared\\docs"], checked: ["Engine", "D:\\shared\\docs"], missing: [] });
  assert.deepEqual(folderDefaults(names, [{ id: "e", root: "engine/", inside: "" }]), { extra: [], checked: ["Engine"], missing: [] });
  // 作業フォルダ全体が source なら、それを選んでおく(中の source は出さない)。その外の source は、候補に足して選んでおく
  // (そのまま送ると、外の source が外れてしまわないように)
  const whole = [{ id: "w", root: ".", inside: "" }, { id: "Docs", root: "Docs", inside: "w" }, { id: "docs", root: "D:\\shared\\docs", inside: "" }];
  assert.deepEqual(folderDefaults(names, whole), { extra: ["D:\\shared\\docs"], checked: [WHOLE_WORKSPACE, "D:\\shared\\docs"], missing: [] });
  const wholeAll = [...names, "D:\\shared\\docs"];
  assert.deepEqual(pickedFolders({ folders: folderSchema(wholeAll, 0, folderDefaults(names, whole).checked, names.length).properties.folders.default }, wholeAll),
    [".", "D:\\shared\\docs"]);
  // 作業フォルダ全体と一緒に選んだ中のフォルダは要らない。Other に書いた外のパスは残す
  assert.deepEqual(pickedFolders({ folders: [WHOLE_WORKSPACE, "Engine", "E:\\ref", "..\\sibling", "e:\\REF"] }, names), [".", "E:\\ref", "..\\sibling"]);
  // フォルダが無くなった source は、選ばない(選ぶと、書き直しが止まる)。質問に、そのことを書く
  const gone = [{ id: "Engine", root: "Engine", exists: true, inside: "" }, { id: "app", root: "app", exists: false, inside: "" }];
  assert.deepEqual(folderDefaults(names, gone), { extra: [], checked: ["Engine"], missing: ["app"] });
  assert.match(folderPrompt(1, 2, "C:\\w", true, ["app"]), /無くなったフォルダ\(app\)は、選んでいません\(このまま進むと、設定から外します\)。/);
  assert.doesNotMatch(folderPrompt(1, 2, "C:\\w", true, []), /無くなった/);
  const { extra, checked } = folderDefaults(names, STATE.sources);
  const f = folderSchema([...names, ...extra], 5, checked, names.length).properties.folders;
  assert.deepEqual(f.items.enum, ["Docs", "Engine", "Tools", "D:\\shared\\docs", WHOLE_WORKSPACE]);
  assert.deepEqual(f.default, ["Engine", "D:\\shared\\docs"]);
  assert.match(f.description, /後から \/context-index で変えられます。名前の順で 3 個まで出しています\(ほかに 5 個/);
  assert.match(folderPrompt(1, 2, "C:\\w", true), /^context-foundation の索引\(1\/2\): 検索するフォルダを選び直してください\(C:\\w\)。今のフォルダに、チェックが付いています/);
  assert.match(folderPrompt(1, 2, "C:\\w"), /まだ索引がありません。索引に入れるフォルダを選んでください\(C:\\w\)。一覧に無いフォルダは、Other にパスを書くと足せます/);
});

test("確かめの文: 初めての索引は入れるフォルダ・置き場・検索の種類を、フォルダの変更は足す・外す・そのままを言う", () => {
  const first = indexConfirmText(2, 2, "C:\\w", [".", "D:\\x"], { ...STATE, index: null }, "win32");
  assert.match(first, /^context-foundation の索引\(2\/2\): 次の内容で索引を作ります。よければ「はい、索引を作る」を選んでください。\n/);
  assert.match(first, /- 検索するフォルダ: 作業フォルダ全体、D:\\x\n- 設定と索引の置き場: /);
  assert.match(first, /- 埋め込みの計算: GPU\(DirectML\)\n- かかる時間: /);
  assert.equal(INDEX_YES, "はい、索引を作る");
  // 直下にフォルダが無いときは、1 段だけ
  assert.match(indexConfirmText(1, 1, "C:\\w", ["."], null), /^context-foundation の索引: 次の内容で/);
  const plan = {
    result: "would change", config: "C:\\w\\.cf\\config.toml", backup: "",
    keep: [{ id: "Engine", root: "Engine" }], add: [{ id: "Tools", root: "Tools" }], remove: [{ id: "docs", root: "D:\\shared\\docs" }],
  };
  const change = changeConfirmText(2, 2, plan);
  assert.ok(change.includes(`よければ「${CHANGE_YES}」を選んでください。\n- 足す: Tools\n- 外す: D:\\shared\\docs\n- そのまま: Engine\n`));
  assert.match(change, /\[\[source\]\] だけを書き直し、前の設定は config\.toml\.bak に残します/);
  // 控えの名前は、設定ファイルの名前に .bak(CF_CONFIG で別の名前の設定を使っているとき)
  assert.match(changeConfirmText(2, 2, { ...plan, backup: "D:\\cfg\\my.toml.bak" }), /前の設定は my\.toml\.bak に残します/);
  assert.doesNotMatch(changeConfirmText(2, 2, { ...plan, remove: [] }), /- 外す/);
  // 設定を索引に持たせているとき: 書き直す設定ファイルも控えも無い
  const stored = { ...plan, config: "C:\\w\\.cf\\index.db" };
  assert.match(changeConfirmText(2, 2, stored), /索引\(C:\\w\\\.cf\\index\.db\)に持たせた設定の検索するフォルダだけを替えます/);
  assert.doesNotMatch(changeConfirmText(2, 2, stored), /\.bak|\[\[source\]\]/);
  assert.equal(changedText(plan, true), "検索するフォルダを替えます(足す: Tools、外す: D:\\shared\\docs)。\n");
  assert.equal(changedText({ ...plan, add: [], remove: [] }), "");
  assert.equal(changedText({ ...plan, result: "changed", backup: "C:\\w\\.cf\\config.toml.bak" }),
    "検索するフォルダを替えました(足した: Tools、外した: D:\\shared\\docs。前の設定: C:\\w\\.cf\\config.toml.bak)。\n");
});

test("embedNote は、索引づくりのログから、埋め込みをどこで計算したかを読む", () => {
  const gpu = "埋め込み: 1,234 passage を計算、70,000 passage を使い回し、中身の無い 12 passage は埋め込まず(12.3 秒、モデル org/model、GPU(DmlExecutionProvider))\n";
  assert.equal(embedNote("取り込みと分割: …\n" + gpu + "索引ができました: …"), "埋め込みは GPU(DirectML) で計算しました(1,234 passage。70,000 passage は使い回し)。");
  const cpu = "埋め込み: 50 passage を計算、0 passage を使い回し、中身の無い 0 passage は埋め込まず(3.0 秒、モデル org/model、CPU、4 プロセス)\n";
  assert.equal(embedNote(cpu), "埋め込みは CPU で計算しました(50 passage。0 passage は使い回し)。");
  // GPU を選んでいても、始められなければ CPU に替えて続ける。そのことを言う
  assert.match(embedNote("注意: GPU(DmlExecutionProvider)で埋め込みを始められないので、CPU で計算します(RuntimeError: x)\n" + cpu),
    /CPU で計算しました.*GPU では始められなかったので、CPU に替えました\(わけはログ\)。$/);
  // GPU の実行が途中で誤りになり、残りを CPU で計算したときも、そのことを言う
  assert.equal(embedNote(gpu.replace("GPU(DmlExecutionProvider))", "GPU(DmlExecutionProvider)、途中から CPU)")),
    "埋め込みは GPU(DirectML) で計算しました(1,234 passage。70,000 passage は使い回し)。" +
    "GPU での計算が途中で誤りになったので、残りは CPU で計算しました(わけはログ)。");
  assert.equal(embedNote(gpu.replace("1,234 passage を計算", "0 passage を計算")), "埋め込みは、すべて前の索引から使い回しました。");
  // 計算も使い回しも 0(埋め込む passage が無い)なら、何も言わない
  assert.equal(embedNote(cpu.replace("50 passage を計算", "0 passage を計算")), "");
  assert.equal(embedNote("keyword(BM25)だけの索引を作ります\n"), "");
});

test("askAccel: 読めない答えは尋ね直し、3 回読めなければやめる。尋ね直しで出せなくなっても、答えの一部では進めない", async () => {
  const run = async (answers) => {
    const seen = [];
    const got = await askAccel(async (retry) => {
      seen.push(retry);
      const a = answers[seen.length - 1];
      if (a instanceof Error) throw a;
      return a;
    });
    return { got, seen };
  };
  const ok = (accel) => ({ action: "accept", content: { accel } });
  assert.deepEqual(await run([ok(GPU_CHOICE)]), { got: true, seen: [""] });
  assert.deepEqual(await run([ok("どちらでも"), ok(CPU_CHOICE)]), { got: false, seen: ["", ACCEL_RETRY] });
  assert.deepEqual(await run([{ action: "cancel" }]), { got: null, seen: [""] });
  assert.deepEqual(await run([ok("?"), { action: "decline" }]), { got: null, seen: ["", ACCEL_RETRY] });
  // 3 回とも読めない(accel を返さないホストも含む): 終わらない輪にせず、やめる
  assert.deepEqual(await run([ok("?"), ok("?"), { action: "accept" }]), { got: null, seen: ["", ACCEL_RETRY, ACCEL_RETRY] });
  // 始めのダイアログを出せないときは投げる(呼ぶ側が、尋ねずに用意する)。尋ね直しで出せなくなったら、やめる
  await assert.rejects(run([new Error("no dialog")]), /no dialog/);
  assert.deepEqual(await run([ok("?"), new Error("gone")]), { got: null, seen: ["", ACCEL_RETRY] });
});

test("確かめの段: 入れるもの・置き場・計算・モデルをまとめる", () => {
  const first = setupConfirmText(3, 3, { gpu: true, model: { kind: "use", folder: "E:\\m" } }, FRESH, "H");
  assert.match(first, /^context-foundation の用意\(3\/3\): 次の内容で用意します/);
  assert.match(first, /入れるもの: Python のパッケージ\(PyPI から約 200 MB/);
  assert.match(first, /置き場: H\n/);
  assert.match(first, /埋め込みの計算: GPU\(DirectML\)/);
  assert.match(first, /埋め込みモデル: E:\\m\(用意のあとで/);
  assert.match(setupConfirmText(3, 3, { gpu: true, model: { kind: "keep" } }, READY, "H"), /確かめるだけです[\s\S]*今のまま\(D:\\models\\e5\)/);
  assert.match(setupConfirmText(3, 3, { gpu: false, model: { kind: "keep" } }, READY, "H"), /CPU 用に入れ直します/);
  assert.match(setupConfirmText(2, 2, { gpu: null, model: null }, null, "H"), /済んでいれば確かめるだけです/);   // 状態を読めなかった
  assert.match(setupConfirmText(2, 2, { gpu: null, model: { kind: "none" } }, { ...FRESH, gpu_supported: false }, ""),
    /埋め込みの計算: CPU\n- 埋め込みモデル: 使いません/);
  const byConfig = { ...READY, model: { ...READY.model, dir_source: "config" } };
  assert.match(setupConfirmText(2, 2, { gpu: true, model: null }, byConfig, "H"), /設定の model_dir のフォルダ\(D:\\models\\e5\)/);
});
test("dataHome は ctxf.py の data_home と同じ順で置き場を決める", () => {
  assert.equal(dataHome({ CF_HOME: "C:\\cf", LOCALAPPDATA: "C:\\L" }, "win32"), "C:\\cf");
  assert.equal(dataHome({ LOCALAPPDATA: "C:\\L" }, "win32"), join("C:\\L", "context-foundation"));
  assert.equal(dataHome({ XDG_DATA_HOME: "/x" }, "linux", "/h"), join("/x", "context-foundation"));
  assert.equal(dataHome({}, "linux", "/h"), join("/h", ".local", "share", "context-foundation"));
});

test("hasLocalVenv は、プラグインの隣の .venv を見る", () => {
  const root = mkdtempSync(join(tmpdir(), "cf-venv-"));
  assert.equal(hasLocalVenv(root), false);
  mkdirSync(join(root, ".venv"));
  assert.equal(hasLocalVenv(root), true);
});

// ctxf.py setup のログの形(_setup の _say と model_report の行)。setup は埋め込みモデルを取得しない
const SETUP_LINES = [
  "== context-foundation の用意(setup)",
  "  利用者ごとの置き場: C:\\cf\\runtime",
  "  仮想環境を作ります ...",
  "  Python のパッケージを PyPI から入れます(初めては約 200 MB)...",
  "  Python のパッケージ: 入れました",
  "  埋め込みモデル: インストールされていません(intfloat/multilingual-e5-small、ライセンス MIT、約 487 MB、入手先 https://huggingface.co/intfloat/multilingual-e5-small)",
  "    setup では入れません。PyPI の外の OSS で、使ってよいかは、この PC の環境(ライセンス・利用の条件・ネットワーク)によるためです。入るまで、検索は keyword(BM25)だけです。",
  '    使うには、モデルの入手先とライセンスを確かめてから、次を実行します: python -I "C:\\p\\ctxf.py" model download',
  '    この PC にモデルが置いてあれば、代わりに次を実行します: python -I "C:\\p\\ctxf.py" model use "<フォルダ>"',
];

test("parseSetupProgress は setup のログの最後の段階を返す", () => {
  const upto = (n) => parseSetupProgress(SETUP_LINES.slice(0, n).join("\r\n"));
  assert.deepEqual(upto(2), { phase: "start" });
  assert.deepEqual(upto(3), { phase: "venv" });
  assert.deepEqual(upto(4), { phase: "packages" });
  assert.deepEqual(upto(5), { phase: "packaged" });
  assert.deepEqual(upto(9), { phase: "packaged" });  // モデルの有無を出すだけで、取得の段階は無い
  assert.deepEqual(parseSetupProgress([...SETUP_LINES, "用意ができました。次は、..."].join("\n")), { phase: "done" });
  // 入れたパッケージを読めず、仮想環境を作り直すときも、仮想環境を作る段階
  assert.deepEqual(parseSetupProgress("  入れたパッケージを読み込めません(x)。仮想環境を作り直します ..."), { phase: "venv" });
  assert.equal(setupRuntimeFolder(SETUP_LINES.join("\n")), "C:\\cf\\runtime");
  assert.equal(setupRuntimeFolder("nothing"), "");
});

test("modelMissing は、setup のログから埋め込みモデルが無いことと、利用者が自分で取得するコマンドを読む", () => {
  const e5 = "intfloat/multilingual-e5-small、ライセンス MIT、約 487 MB、入手先 https://huggingface.co/intfloat/multilingual-e5-small";
  assert.deepEqual(modelMissing(SETUP_LINES.join("\r\n")),
    { command: 'python -I "C:\\p\\ctxf.py" model download', name: "intfloat/multilingual-e5-small", about: e5, ask: true });
  // 作業フォルダの設定の model_dir が置き場を決めている: model use で覚えても、そちらが先なので尋ねない
  const ownFolder = "  埋め込みモデル: インストールされていません(m、ライセンス 不明、[embedding] model_dir のフォルダ: D:\\m)\n" +
    "    setup では入れません。...\n    使うには、そのフォルダにモデルのファイルを置きます。\n";
  assert.deepEqual(modelMissing(ownFolder),
    { command: "", name: "m", about: "m、ライセンス 不明、[embedding] model_dir のフォルダ: D:\\m", ask: false });
  // model use で覚えたフォルダからファイルが無くなった: 尋ね直す
  const moved = "  埋め込みモデル: インストールされていません(m、ライセンス MIT、`model use` で覚えたフォルダ: D:\\old)\n" +
    "    そのフォルダに、モデルのファイルがもうありません。確かめてから、次を実行します: python -I \"C:\\p\\ctxf.py\" model use \"<フォルダ>\"\n";
  assert.equal(modelMissing(moved).ask, true);
  assert.equal(modelMissing(moved).command, "");
  assert.equal(modelMissing("  埋め込みモデル: 入っています(m、C:\\m)\n"), null);
  assert.equal(modelMissing("  埋め込みモデル: 使いません(C:\\w\\.cf\\config.toml で、埋め込みを切っています)\n"), null);
  assert.equal(modelMissing(""), null);
});

test("setupProgressNote は段階が変わったとき・同じ段階が 1 分続くたびに出す", () => {
  let r = setupProgressNote({}, { phase: "start" }, 0, 0);
  assert.equal(r.note, "");  // 始めてすぐは出さない
  assert.equal(setupProgressNote(r.state, { phase: "start" }, 61000, 61).note, "context-foundation: 準備しています(61 秒)");
  r = setupProgressNote(r.state, { phase: "packages" }, 5000, 5);
  assert.equal(r.note, "context-foundation: Python のパッケージを PyPI から入れています(初めては約 200 MB、5 秒)");
  assert.equal(setupProgressNote(r.state, { phase: "packages" }, 30000, 30).note, "");
  assert.match(setupProgressNote(r.state, { phase: "packages" }, 66000, 66).note, /約 200 MB、66 秒\)$/);
  r = setupProgressNote(r.state, { phase: "packaged" }, 70000, 70);
  assert.equal(r.note, "context-foundation: Python のパッケージが入りました(70 秒)");
  assert.equal(setupProgressNote(r.state, { phase: "done" }, 83000, 83).note, "");
});

test("setupFailureMessage は終了コードごとに、わけと次にすることを出す", () => {
  const log = "C:\\cf\\context-setup.log";
  assert.match(setupFailureMessage(2, "Python 3.15.0 は使えません ...\n", log), /この Python では.*3\.15\.0/s);
  assert.match(setupFailureMessage(3, "別の setup が動いています(x)。\n", log), /別の用意.*別の setup が動いています/s);
  assert.match(setupFailureMessage(1, "  入れます ...\n  pip が失敗しました(終了コード 1)。pip が PyPI に届きませんでした。\n", log),
    /終了コード 1.*pip が PyPI に届きませんでした。$/s);
});

test("initSources と keywordOnly は ctxf.py の出力を読む", () => {
  const init = "設定を書きました: C:\\w\\.cf\\config.toml\n  source Engine: Engine\n  source docs: D:\\Docs\n次は ...\n";
  assert.deepEqual(initSources(init), ["Engine: Engine", "docs: D:\\Docs"]);
  assert.equal(keywordOnly("注意: 埋め込みモデルが手元にありません\n      → keyword(BM25)だけの索引を作ります\n"), true);
  assert.equal(keywordOnly(LINES.join("\n")), false);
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

test("wantDialog: CF_DISPLAY で切り替える。既定はアプリのときだけ", () => {
  assert.equal(wantDialog({ CF_DISPLAY: "timeline" }, true), false);
  assert.equal(wantDialog({ CF_DISPLAY: "dialog" }, false), true);
  assert.equal(wantDialog({}, true), true);
  assert.equal(wantDialog({}, false), false);
});

test("makeNotifier: SDK の場所が分からなければアプリとみなし、error でない文をダイアログにも出す", async () => {
  const logs = [], dialogs = [];
  const session = {
    capabilities: { ui: { elicitation: true } },
    log: async (m, o) => { logs.push([m, o.level ?? ""]); },
    ui: { elicitation: async (o) => { dialogs.push(o.message); } },
  };
  const n = makeNotifier(() => session, {});
  await n.tell("できました C:\\w\\.cf");
  await n.tell("だめでした", "error");
  await n.say("進み具合");
  await n.say("止まりました", "warning");
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(logs, [["できました `C:\\w\\.cf`", ""], ["だめでした", "error"], ["進み具合", ""], ["止まりました", "warning"]]);
  assert.deepEqual(dialogs, ["できました `C:\\w\\.cf`"]);
});

test("makeNotifier: exclusive のダイアログを出している間の知らせのダイアログは、閉じてから出す", async () => {
  const order = [];
  let close;
  const session = {
    capabilities: { ui: { elicitation: true } },
    log: async () => { },
    ui: { elicitation: async (o) => { order.push(`open ${o.message}`); } },
  };
  const n = makeNotifier(() => session, {});
  const picked = n.exclusive(async () => {
    order.push("open pick");
    await new Promise((r) => { close = r; });
    order.push("close pick");
    return ["Engine"];
  });
  await new Promise((r) => setTimeout(r, 10));
  await n.tell("途中です", "warning");
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(order, ["open pick"]);
  close();
  assert.deepEqual(await picked, ["Engine"]);
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(order, ["open pick", "close pick", "open 途中です"]);
  // fn が失敗しても、列は止まらない
  await assert.rejects(n.exclusive(async () => { throw new Error("描けない"); }), /描けない/);
  await n.tell("次");
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(order.at(-1), "open 次");
});

// アプリは、どのコマンドも待っていないダイアログが開くと、スピナーを回し続ける。ダイアログを出すときは、
// 仕事が終わり、ダイアログがすべて閉じるまでコマンドを終えない
test("commandHandler: アプリでは、仕事と結果のダイアログを閉じるまで終えない", async () => {
  const closers = [];
  const session = {
    capabilities: { ui: { elicitation: true } },
    log: async () => { },
    ui: { elicitation: (o) => new Promise((r) => closers.push([o.message, r])) },
  };
  const n = makeNotifier(() => session, {});
  assert.equal(n.waits, true);
  let finishWork;
  const h = commandHandler(async () => {
    await n.tell("始めました");
    await new Promise((r) => { finishWork = r; });
    await n.tell("できました");
  }, n, () => { });
  let ended = false;
  const run = h({ args: "" }).then(() => { ended = true; });
  const tick = () => new Promise((r) => setTimeout(r, 10));
  await tick();
  assert.deepEqual(closers.map((c) => c[0]), ["始めました"]);
  closers[0][1]({ action: "accept" });  // 始めのダイアログを閉じても、仕事が続く間は終えない
  await tick();
  assert.equal(ended, false);
  finishWork();
  await tick();
  assert.deepEqual(closers.map((c) => c[0]), ["始めました", "できました"]);
  assert.equal(ended, false);  // 結果のダイアログが開いている
  closers[1][1]({ action: "accept" });
  await run;
  assert.equal(ended, true);
});

test("commandHandler: CLI(ダイアログを出さない)では待たずに戻り、失敗は onError に渡す", async () => {
  const session = { capabilities: { ui: { elicitation: true } }, log: async () => { }, ui: { elicitation: async () => { } } };
  const n = makeNotifier(() => session, { CF_DISPLAY: "timeline" });
  assert.equal(n.waits, false);
  let release, failed = null;
  const h = commandHandler(async () => {
    await new Promise((r) => { release = r; });
    throw new Error("こわれた");
  }, n, (err) => { failed = err.message; });
  await h({ args: "" });  // 仕事が終わる前に戻る
  assert.equal(failed, null);
  release();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(failed, "こわれた");
});

test("commandHandler: アプリで仕事が失敗しても、知らせてから終える", async () => {
  const session = { capabilities: { ui: { elicitation: true } }, log: async () => { }, ui: { elicitation: async () => { } } };
  const n = makeNotifier(() => session, {});
  let failed = null;
  await commandHandler(async () => { throw new Error("だめ"); }, n, (err) => { failed = err.message; })({});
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

test("searchFailureMessage: 用意が済んでいない・索引が無い・ほかの終わり方", () => {
  const notReady = "context-foundation is not set up on this computer yet. Search with grep; then run: python -I \"P\\ctxf.py\" setup";
  const m4 = searchFailureMessage(4, notReady, "L", "python -I x setup");
  assert.match(m4, /用意\(setup\)が済んでいない/);
  assert.match(m4, /\/context-setup/);
  assert.match(m4, /python -I "P\\ctxf.py" setup$/);
  assert.match(searchFailureMessage(3, "", "L", "S"), /\/context-index/);
  const m1 = searchFailureMessage(1, "line1\nOSError: port in use\n", "L.log", "S");
  assert.match(m1, /終了コード 1/);
  assert.match(m1, /L\.log/);
  assert.match(m1, /port in use/);
});

test("searchFailureMessage: 打ち直すコマンドは /context-find(skill の context-search ではない)", () => {
  const m4 = searchFailureMessage(4, "", "L", "python -I x setup");
  assert.ok(m4.includes(`/${FIND_COMMAND} `) && !m4.includes("/context-search"));
  assert.equal(FIND_COMMAND, "context-find");
  assert.equal(SEARCH_CANVAS_ID, "context-search");          // canvas の id は変えない
  assert.match(searchCanvasDeclaration().description, /\/context-find\b/);
});

test("findArgs: 先頭の --browser でブラウザーで開く。残りが最初の質問", () => {
  assert.deepEqual(findArgs(""), { browser: false, query: "" });
  assert.deepEqual(findArgs(undefined), { browser: false, query: "" });
  assert.deepEqual(findArgs("  buffer pool "), { browser: false, query: "buffer pool" });
  assert.deepEqual(findArgs("--browser"), { browser: true, query: "" });
  assert.deepEqual(findArgs(" --browser  buffer pool"), { browser: true, query: "buffer pool" });
  assert.deepEqual(findArgs("--browsers x"), { browser: false, query: "--browsers x" });
  assert.deepEqual(findArgs("x --browser"), { browser: false, query: "x --browser" });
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
      exit: (code, out) => `exit ${code} ${out.trim()}`,
      error: (err) => `cannot start: ${err.message}`,
    },
    timers: {
      setTimeout: (fn, ms) => { const t = { fn, ms, cleared: false }; timers.push(t); return t; },
      clearTimeout: (t) => { t.cleared = true; },
    },
  });
  return { pool, started, killed, timers };
}

const tick = () => new Promise((done) => setImmediate(done));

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

test("canvas の宣言: id・短い英語の説明・actions なし。canvases は配列としても { definitions } としても読める", () => {
  const d = searchCanvasDeclaration();
  assert.equal(d.id, SEARCH_CANVAS_ID);
  assert.ok(d.displayName && d.description.length < 100 && !/\n/.test(d.description));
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

test("searchInstanceId: 質問が無ければ同じ id(開いているパネルを前に出す)、あれば新しい id", () => {
  assert.equal(searchInstanceId(""), SEARCH_CANVAS_ID);
  assert.equal(searchInstanceId("q", 123), `${SEARCH_CANVAS_ID}-123`);
});

test("joinOptions: コマンドを、新しい SDK の interaction.commands と古い SDK の commands の両方に置く", () => {
  const commands = [{ name: "context-index", handler: () => { } }];
  const o = joinOptions(commands);
  assert.equal(o.commands, commands);
  assert.equal(o.interaction.commands, commands);
});

test("モデルのフォルダのダイアログ: 形・文・答えの読み方", () => {
  const schema = modelFolderSchema();
  assert.equal(schema.properties.folder.type, "string");
  assert.equal(schema.required, undefined);  // 空のまま送ると飛ばす
  const missing = modelMissing(SETUP_LINES.join("\n"));
  const first = modelFolderPrompt(missing);
  assert.match(first, /^context-foundation: 埋め込みモデル\(intfloat\/multilingual-e5-small、ライセンス MIT/);
  assert.match(first, /写しも取得もしません/);
  assert.match(modelFolderPrompt(missing, "D:\\x は使えませんでした: 無い"), /^context-foundation: D:\\x は使えませんでした: 無い\n埋め込みモデル/);
  assert.equal(pickedModelFolder({ folder: '  "D:\\models\\e5"  ' }), "D:\\models\\e5");
  assert.equal(pickedModelFolder({ folder: "   " }), "");
  assert.equal(pickedModelFolder({}), "");
  assert.equal(pickedModelFolder(undefined), "");
  assert.equal(pickedModelFolder({ folder: 3 }), "");
});

test("modelUseResult は model use の終了コードと result: の行で決める", () => {
  assert.deepEqual(modelUseResult(0, "モデルを読み込んで確かめます: D:\\m\nintfloat/multilingual-e5-small のフォルダを覚えました: D:\\m\n" +
    "  注意: C:\\w\\.cf\\config.toml の [embedding] model_dir(x)が先に使われます\nresult: saved\n"),
  { state: "saved", notes: ["C:\\w\\.cf\\config.toml の [embedding] model_dir(x)が先に使われます"], detail: "" });
  const warned = modelUseResult(4, "モデルを読み込んで確かめます: D:\\m\n  注意: model.onnx の大きさが違います\n確かめると…\n" +
    "result: not saved (warnings; run again with --yes to save)\n");
  assert.deepEqual(warned, { state: "warnings", notes: ["model.onnx の大きさが違います"], detail: "" });
  const err = modelUseResult(2, "フォルダがありません: D:\\nope\nresult: not saved (error)\n");
  assert.equal(err.state, "error");
  assert.equal(err.detail, "フォルダがありません: D:\\nope");
  // 終了コードと result: の行が合わないときは、覚えていないものとみなす
  assert.equal(modelUseResult(0, "").state, "error");
  assert.equal(modelUseResult(1, "result: saved\n").state, "error");
  assert.equal(modelUseResult(null, "").detail, "終了コード null");
});

// ---- セッションの始めの自動の更新の知らせ ----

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
  // 同じ様子なら繰り返さない。埋め込みが進めば、/context-index と同じ形で出す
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
  assert.match(gone.notes[0].text, /終わる前に止まりました/);
  assert.equal(gone.stop, true);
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
