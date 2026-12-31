// context-foundation の Copilot CLI 拡張。モデルは呼ばない(ctxf.py を動かし、結果をセッションに出すだけ)。
//
// /context-find
//     人が使う検索の画面を開く。ctxf.py ui(127.0.0.1 だけの HTTP サーバー。モデルは呼ばない)を作業フォルダの索引に
//     対して起動し(同じ索引には 1 つだけ。動いていれば使い回す)、canvas を描けるホストでは canvas「コード検索」に
//     (開いていれば、同じパネルを前に出す)、描けないホストでは既定のブラウザーで開く。合言葉(token)つきの URL は
//     セッションの記録に残るので、知らせには書かない(開けなかったときだけ、手で開くために 1 回書く)。
//     引数は取らない(0.8.2 から。0.8.1 までの、最初の質問と --browser は無くした。質問は画面の検索欄に打つ)。
//     サーバーの標準エラーは .cf\context-search.log。
//     サーバーは、拡張(このプロセス)が終わると一緒に終わる(止めるのは taskkill /T か、プロセスのグループ。
//     止め損ねても --parent-pid で終わる)。30 分使われなくても終わる。
//     名前が skill(context-search)と違うのは、GitHub Copilot app が、同じ名前のときに skill だけを候補に出すため。
//
//     索引を作る・更新する・検索するフォルダを変える・この PC の用意(setup)・埋め込みモデルのフォルダの指定は、
//     どれもこの画面の「設定」の表示からする(0.8.0 から。0.7 までの /context-index と、ダイアログで尋ねる形の
//     コマンドは無くした)。索引がまだ無くても、用意がまだでも、画面は開く(どちらのときも「設定」の表示から
//     始まる)。進み具合は、画面の上(上の段の下)に出る。拡張は、ダイアログを出さない(何かを待って止まることが無い)。
//     用意は、モデルが読む skill ではなく、モデルを呼ばないこのコマンドの画面でする(トークンを使わない。0.8.2 から。
//     0.8.2 にあった、設定の表示で開く /context-setup は、0.8.3 で無くした。入口はこのコマンド 1 つ)。
//
// セッションの始めの自動の更新の知らせ(0.5.2 から。コマンドではない)
//     hook が裏で始める索引の差分更新(.cf\auto-index.json)を数秒おきに見て、書き直しが始まったとき・
//     その進み具合・終わったとき(確かめだけで済んだときも 1 行)を、タイムラインに出す(watchAutoIndex)。
//     GitHub Copilot app はタイムラインの info を出さないので、アプリでは検索の画面の進み具合の欄で見る。
//
// 拡張は Copilot CLI の実験的機能で、実験的機能を有効にしたとき(--experimental か /settings experimental on。
// 1.0.114 で確かめた)か、機能フラグ EXTENSIONS を有効にしたとき(1.0.112・1.0.113 で確かめた)だけ読み込まれる。
// SDK は、ホストの版で名前が違う(lib.mjs の SDK_NAMES)ので、静的な import にせず、名前を順に試して読む。
import { spawn, spawnSync } from "node:child_process";
import { closeSync, existsSync, openSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  commandHandler, commandSafe, indexFile, joinOptions, lastCwd, loadSdk, makeNotifier, NO_SESSION_FOLDER_TEXT,
  pluginRoot, searchTarget, sessionFolder, stablePathKey, workspaceOf, AUTO_EVENTS_MS, AUTO_FRESH_MS, AUTO_POLL_MS,
  AUTO_WAIT_MS, autoAnchor, autoIndexDir, autoIndexStep, autoStarted, autoStartedAt, browserCommand, canOpenCanvas,
  canvasDeclineText, canvasOptions, FIND_COMMAND, joinWithCanvas, killTreeCommand, SEARCH_CANVAS_ID, SEARCH_READY_MS,
  searchCanvasDeclaration, searchFailureMessage, searchOpenedText, settingsCanvasDeclaration,
  settingsCanvasDeclineText, searchUrl, uiArgs, uiServerPool, childEnv, findOnPath, hideToken, neutralCwd,
  pythonMissingMessage, noArgsText, readAutoIndex
} from "./lib.mjs";

const sdk = await loadSdk((name) => import(name));
const { joinSession } = sdk;

// MCP サーバーと hook と同じく、PATH の python で入口(ctxf.py)を動かす。-I: 作業フォルダのファイルを読み込まない。
// 名前のまま spawn に渡すと、Windows は PATH より先に今のフォルダを探すので、PATH を自分でたどって絶対パスにして
// から起こす(lib.mjs の findOnPath。相対の項目・\\ で始まる項目・セッションの作業フォルダの下は使わない)。
// 子の今のフォルダは、消されないフォルダ(家のフォルダ。lib.mjs の neutralCwd)にする。プラグインのルートにすると、
// 長く生きる子(検索の画面のサーバー・索引づくり)がつかんで、その間はプラグインの更新・アンインストールが失敗する
let sessionDir = "";      // 最後に見たセッションの作業フォルダ(python を探すとき、その下のものを使わない)

// セッションの作業フォルダ。first は、ホストが知らせたもの(canvas を開くとき)。無ければ、セッションの出来事から読む。
// 分からなければ投げる(拡張の今のフォルダでは代えない。lib.mjs の sessionFolder)
async function sessionCwd(...first) {
  const cwd = sessionFolder(...first) || sessionFolder(lastCwd(await session.getEvents().catch(() => [])));
  if (!cwd) throw new Error(NO_SESSION_FOLDER_TEXT);
  sessionDir = cwd;
  return cwd;
}

function pythonExe() {
  const exe = findOnPath("python", { banned: [sessionDir] });
  if (!exe) throw new Error(pythonMissingMessage({ banned: [sessionDir] }));
  return exe;
}

// 子を起こすときの共通の設定(今のフォルダと環境)
const childOptions = (extra = {}) => ({ windowsHide: true, cwd: neutralCwd(), env: childEnv(process.env), ...extra });

// ログのファイルを開く。開けなければ(.cf に書けないなど)null(ログは捨てて続ける。的外れな文で止めない)
function openLog(log) {
  try {
    return openSync(log, "w");
  } catch {
    return null;
  }
}

// 子を動かして、出力を受け取る(ctxf.py はパイプにも UTF-8 で出す)
function runText(args) {
  return new Promise((done) => {
    let p;
    try {
      p = spawn(pythonExe(), ["-I", ...args], childOptions({ stdio: ["ignore", "pipe", "pipe"] }));
    } catch (err) {
      done({ code: null, error: err, out: "" });
      return;
    }
    let out = "";
    p.stdout.setEncoding("utf8");
    p.stderr.setEncoding("utf8");
    p.stdout.on("data", (s) => { out += s; });
    p.stderr.on("data", (s) => { out += s; });
    p.on("error", (err) => done({ code: null, error: err, out }));
    p.on("close", (code) => done({ code, out }));
  });
}

const cannotStart = (r) => `python を起動できません(PATH に Python 3.11 以上が要ります): ${hideToken(r.error.message)}`;

// 利用者に見せる文は say で出す(タイムライン。lib.mjs の makeNotifier)。GitHub Copilot app は session.log の info と
// warning を表示しない(error だけ出る)ので、アプリで動いているときに、読まれないと先へ進めない文は error で出す
// (mustSee)。ダイアログは出さない(0.8.0 から。することは、どれも検索の画面にある)。
// session は下の joinSession で決まり、コマンドが呼ばれるのはその後
const notifier = makeNotifier(() => session, process.env);
const { say } = notifier;
const mustSee = notifier.app ? "error" : undefined;
// 誤りの文は、合言葉つきの URL が混じりうるので伏せてから出す(lib.mjs の hideToken)
const handle = (fn) => commandHandler(fn, notifier.app, (err) => say(`context-foundation: ${hideToken(err?.message ?? err)}`, "error"));

const plugin = () => pluginRoot(dirname(fileURLToPath(import.meta.url)));
// 入口(プラグインのルートの ctxf.py)
const ctxfPath = () => join(plugin(), "ctxf.py");

// ---- /context-find

// ctxf.py ui を起こす。標準エラーは .cf\context-search.log。POSIX では、子をプロセスのグループの頭にする(止めるときに
// グループごと止める)。Windows はグループにせず、止めるときに taskkill /T で子のプロセスごと止める
// 索引がまだ無ければ、作業フォルダを渡して開く(画面の設定の表示から、索引を作れる。0.7.4 から)
const logPath = (config) => join(dirname(config), "context-search.log");
// 文に書くログの場所。作れなかったとき(.cf がまだ無い作業フォルダなど)は ""(無いファイルを指さない)
const logShown = (config) => (existsSync(logPath(config)) ? logPath(config) : "");

function startUiServer(config) {
  const fd = openLog(logPath(config));
  const workspace = existsSync(indexFile(config)) ? "" : workspaceOf(config);
  try {
    return spawn(pythonExe(), ["-I", ...uiArgs(ctxfPath(), config, process.pid, workspace)],
      childOptions({ stdio: ["ignore", "pipe", fd === null ? "ignore" : fd], detached: process.platform !== "win32" }));
  } finally {
    if (fd !== null) closeSync(fd);
  }
}

// 子(ctxf.py の入口)を、その子のプロセスごと止める。待つ(拡張が終わるときの exit の中でも動く)
function killUiTree(child) {
  if (!child?.pid) return;
  const k = killTreeCommand(child.pid);
  if (k) {
    spawnSync(k.cmd, k.args, childOptions({ stdio: "ignore", timeout: 10000 }));
  } else {
    try {
      process.kill(-child.pid, "SIGTERM");
    } catch {
      child.kill();
    }
  }
}

const uiPool = uiServerPool({
  start: startUiServer,
  killTree: killUiTree,
  texts: {
    timeout: (config) => `検索の画面のサーバーが ${SEARCH_READY_MS / 1000} 秒のうちに用意できませんでした。` +
      (logShown(config) ? `ログ: ${logShown(config)}` : ""),
    exit: (code, out, config) => searchFailureMessage(code, out, logShown(config),
      `python -I "${ctxfPath()}" setup`, rebuildCommand(config), !process.env.CF_CONFIG),
    error: (err) => cannotStart({ error: err }),
  },
  keyOf: process.platform === "win32" ? stablePathKey : undefined,
});
const ensureUiServer = (config) => uiPool.ensure(config);
// CF_CONFIG で設定を指しているときに勧める、ターミナルでの索引づくり(画面からは作れない)。設定ファイル
// (config.toml)を指しているときだけ(設定も索引の中にある形では、索引が無い・読めないと、設定も無い)。
// シェルが別の意味に読む文字($ や % など)を含むパスは、コマンドの形では書かない(lib.mjs の commandSafe)
function rebuildCommand(config) {
  if (!/\.toml$/i.test(config ?? "") || !commandSafe(ctxfPath()) || !commandSafe(config)) return "";
  return `python -I "${ctxfPath()}" index --config "${config}"`;
}

// 拡張が終わるときに、起こしたサーバーを止める(止め損ねても、本体は --parent-pid で、拡張が終わったことに
// 数秒で気づいて終わる)
process.on("exit", () => uiPool.stopAll());

// 既定のブラウザーで開く(シェルを通さない)。起動できたら true。CF_NO_BROWSER=1 で開かない(テスト用)
function openBrowser(url) {
  const c = browserCommand(url);
  if (!c || process.env.CF_NO_BROWSER === "1") return Promise.resolve(false);
  return new Promise((done) => {
    let p;
    try {
      p = spawn(c.cmd, c.args, childOptions({ stdio: "ignore", detached: true }));
    } catch {
      done(false);
      return;
    }
    p.once("spawn", () => {
      p.unref();
      done(true);
    });
    p.once("error", () => done(false));
  });
}

// 開く先(lib.mjs の searchTarget)。索引がまだ無くても、画面は開く
const searchConfig = (cwd) => searchTarget(cwd, process.env, rebuildCommand);

let canvasDeclared = false;

// canvas が開かれたとき(/context-find から、またはホストの画面から): サーバーを用意して URL を返す。
// 作業フォルダはホストが知らせるもの(無ければセッションの出来事から)。input の q は最初の質問。
// view が settings なら、同じページの設定の表示(索引の状況と、書き直しの進み具合)を開く
async function openCanvas(ctx, view = "") {
  const cwd = await sessionCwd(ctx?.workingDirectory, ctx?.session?.workingDirectory);
  const found = searchConfig(cwd);
  if (found.message) throw new Error(found.message);
  const info = await ensureUiServer(found.config);
  const q = typeof ctx?.input?.q === "string" ? ctx.input.q : "";
  const name = basename(workspaceOf(found.config));
  return { url: searchUrl(info.url, q, view), title: view === "settings" ? `コード検索の設定: ${name}` : `コード検索: ${name}` };
}

// /context-find: 検索の画面を開く。引数は取らない
async function searchCommand(ctx) {
  const extra = noArgsText(FIND_COMMAND, ctx?.args);
  if (extra) await say(extra);
  const cwd = await sessionCwd();
  const found = searchConfig(cwd);
  if (found.message) {
    await say(`context-foundation: ${found.message}`, "error");
    return;
  }
  const info = await ensureUiServer(found.config);
  const url = searchUrl(info.url);
  if (canOpenCanvas(session, canvasDeclared)) {
    try {
      // いつも同じインスタンス(開いていれば、同じパネルを前に出す)
      await session.rpc.canvas.open({ canvasId: SEARCH_CANVAS_ID, instanceId: SEARCH_CANVAS_ID, input: {} });
      await say(searchOpenedText("canvas"));
      return;
    } catch (err) {
      await say(`context-foundation: パネルに開けませんでした(${hideToken(String(err?.message ?? err).split("\n")[0])})。ブラウザーで開きます`);
    }
  }
  // 開けなかったときの URL は、読まれないと画面にたどり着けない(アプリでも見える重さで出す)
  const opened = await openBrowser(url);
  await say(searchOpenedText(opened ? "browser" : "manual", url), opened ? undefined : mustSee);
}

const commands = [
  {
    name: FIND_COMMAND,
    description: "コードと設計文書を、検索の画面で探す(context-foundation)。この PC の用意・埋め込みモデルのフォルダの指定・索引づくりも、この画面の「設定」からする(用意か索引がまだなら、「設定」から開く)。canvas「コード検索」に開く(開けないホストではブラウザー)。質問は画面の検索欄に打つ。引数は取らない(モデルは呼ばない)",
    handler: handle(searchCommand),
  },
];
// canvas は、SDK が createCanvas を持つときだけ宣言する(実験的な API。持たない SDK・知らないホストでは宣言しない)。
// 宣言を付けた joinSession が断られたら、付けずにつなぎ直す(コマンドを使えなくしない)
const declareCanvas = (declaration, open) => {
  if (typeof sdk.createCanvas !== "function") return null;
  try {
    return sdk.createCanvas({ ...declaration, open });
  } catch {
    return null;
  }
};
const searchCanvas = declareCanvas(searchCanvasDeclaration(), (ctx) => openCanvas(ctx));
// 設定の表示(索引の状況と進み具合)。検索の canvas を宣言できたときだけ、並べて宣言する
const settingsCanvas = searchCanvas ? declareCanvas(settingsCanvasDeclaration(), (ctx) => openCanvas(ctx, "settings")) : null;
const canvases = [searchCanvas, settingsCanvas].filter(Boolean);
// 2 つの canvas を受けないホストでは、検索の canvas だけでつなぎ直す(今までの形を残す)
const joined = await joinWithCanvas(joinSession, joinOptions(commands), canvases.length ? canvasOptions(...canvases) : null,
  settingsCanvas ? canvasOptions(searchCanvas) : null);
const session = joined.session;
canvasDeclared = joined.canvases;
// canvas を宣言できなかったわけは黙って捨てずに、タイムラインに 1 行出す(コマンドは使える)
if (joined.error) {
  // 誤りの文は、合言葉を伏せてから出す
  const text = joined.canvases ? hideToken(settingsCanvasDeclineText(joined.error)) : hideToken(canvasDeclineText(joined.error));
  say(text, "warning").catch(() => { });
}

// pid のプロセスが生きているか。分からなければ null(Windows でも、kill の 0 は有無を確かめるだけ)
function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err?.code === "EPERM" ? true : err?.code === "ESRCH" ? false : null;
  }
}

// 見回りの待ちは、プロセスを引き止めない(unref。ホストとのつながりがある間は、そのまま動く。
// 偽の SDK で拡張を動かすスモークテストは、コマンドが終われば終わる)
const sleep = (ms) => new Promise((done) => setTimeout(done, ms).unref());

// auto-index.json が、どの回の更新の様子か(無ければ "")
const autoRun = (st) => (st ? `${st.pid} ${st.started}` : "");

// セッションの始めの自動の更新(hook が切り離して始める ctxf.py auto-index)を見て、書き直しの始まり・進み具合・
// 終わりを画面に出す(0.5.2 から。lib.mjs の autoIndexStep)。タイムラインに出す(アプリは info と warning を
// 出さないので、アプリでは見えない。アプリでは、検索の画面の進み具合の欄が同じことを出す)。
// 対話の画面の Copilot CLI は、sessionStart の hook を最初の依頼を送ったときに動かすので、拡張が起動したときに
// 同じ更新を自分で始める(ctxf.py auto-index-start。hook と同じロックなので、2 つは走らない)。始めなかったとき
// (自動の更新を切ってある・ほかの更新が動いているなど)は、hook が動いてから 1 分のうちに更新が現れなければ、
// 何も出さずにやめる
async function watchAutoIndex() {
  if (process.env.CF_AUTO_INDEX === "0") return;
  const born = Date.now();
  let cf = "";
  let anchor = null;      // 待ちの起点: 拡張が更新を始めた時刻か、hook が動いた時刻(lib.mjs の autoAnchor)
  let old = null;         // 拡張が更新を始める前からある様子。始めた更新が書き直すまでは、前の回のものなので、見ない
  let twin = false;       // old が、拡張とほぼ同時に動いた hook の更新のもの(copilot -p など)
  let readAt = 0;         // 出来事を読んだ時刻と、そのときの auto-index.json の更新時刻
  let readMtime = 0;
  let prev = {};
  for (;;) {
    await sleep(AUTO_POLL_MS);
    const now = Date.now();
    const mtime = cf ? readAutoIndex(cf).mtime : 0;
    // 作業フォルダと hook の時刻は、セッションの出来事から読む(拡張はプラグインのフォルダで動く)。読むたびに履歴の全部が
    // 届くので、作業フォルダが決まった後は、起点がまだ無くても(再開して、依頼を送らずに置いてあるなど)、更新の様子が
    // 替わったときと、しばらくたったとき(AUTO_EVENTS_MS)だけ読み直す
    if (!cf || (anchor === null && (mtime !== readMtime || now - readAt >= AUTO_EVENTS_MS))) {
      readAt = now;
      readMtime = mtime;
      const events = await session.getEvents().catch(() => []);
      anchor = autoAnchor(events);
      if (!cf) {
        const cwd = sessionFolder(lastCwd(events));
        if (!cwd) {
          if (anchor !== null && now - anchor > AUTO_WAIT_MS) return;
          continue;
        }
        cf = autoIndexDir(cwd);
        if (!cf) return;               // 索引が無い作業フォルダでは、hook も何も始めない
        const t0 = Date.now();
        const before = readAutoIndex(cf).st;
        sessionDir = cwd;                // python を探すとき、作業フォルダの下のものを使わない(コマンドより先に動く)
        const r = await runText([ctxfPath(), "auto-index-start", cwd]);
        // 始めたなら、その時刻から待ち、始める前の様子は見ない。拡張だけが読み直されると、hook の時刻と、前の回の結果が残って
        // いる。それを使うと、始めた更新が現れる前に見回りをやめたり、前の回の結果を、いまのこととして出したりする
        if (!r.error && autoStarted(r.out)) {
          twin = Math.min(anchor, autoStartedAt(before?.started)) >= born - AUTO_FRESH_MS;      // どちらかが無ければ null(0 と数える)
          [anchor, old] = [t0, before];
        }
      }
    }
    const auto = readAutoIndex(cf);
    if (old && autoRun(auto.st) === autoRun(old)) [old, auto.st] = [auto.st, null];
    // 始めた更新は変わりなしで済んだが、その直前に hook の更新が書き直していた。知らせるのは、書き直したほう
    else if (twin && auto.st?.result === "skipped" && old.result === "updated") auto.st = old;
    const r = autoIndexStep(prev, { ...auto, now, since: anchor ?? Infinity, born, alive: pidAlive });
    for (const n of r.notes) await say(n.text, n.level || undefined).catch(() => { });
    prev = r.state;
    if (r.stop) return;
  }
}
watchAutoIndex().catch(() => { });
