// 拡張(/context-find と、自動の更新の知らせ)の、Copilot の SDK に依らない部分(テストできるように分けた。lib.test.mjs を
// tests/test_plugin.py が node --test で流す)。出し方(makeNotifier など)は cxxref の拡張と同じ作り。
import { existsSync, lstatSync, readFileSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, posix, resolve, win32 } from "node:path";

// プラグインのルート(plugin.json と ctxf.py のあるフォルダ)。start から親へさかのぼる
export function pluginRoot(start) {
  let d = start;
  for (let i = 0; i < 6; i++) {
    if (existsSync(join(d, "plugin.json")) && existsSync(join(d, "ctxf.py"))) return d;
    d = dirname(d);
  }
  throw new Error("context-foundation のプラグインのフォルダが見つかりません");
}

// セッションの作業フォルダ(最後の session.start / session.context_changed の cwd)
export function lastCwd(events) {
  let cwd = "";
  for (const e of events) {
    const c = e.data?.context?.cwd ?? (e.type === "session.context_changed" ? e.data?.cwd : undefined);
    if (typeof c === "string" && c) cwd = c;
  }
  return cwd;
}

// 作業フォルダとして使えるもの(絶対パスの文字列)のうち、最初のもの。無ければ ""。
// 分からないときに、拡張のプロセスの今のフォルダ(家のフォルダやプラグインの置き場のことがある)で代えない:
// 0.8.0 までは代えていて、関係のないフォルダを作業フォルダとして画面を開き、そこに .cf を作ることがあった。
// 相対パスも使わない(拡張の今のフォルダから数えることになる)
export function sessionFolder(...candidates) {
  for (const c of candidates) {
    if (typeof c === "string" && c && fullPath(c)) return c;
  }
  return "";
}

// どのフォルダからも数えない、完全なパスか。Windows では、ドライブか \\ から書いたものだけ(\work や /work は、
// 今のドライブから数えるので、使わない)
export function fullPath(p, platform = process.platform) {
  if (platform === "win32") return /^[A-Za-z]:[\\/]/.test(p) || /^[\\/]{2}[^\\/]/.test(p);
  return isAbsolute(p);
}

export const NO_SESSION_FOLDER_TEXT = "このセッションの作業フォルダが分からないので、検索の画面を開けませんでした。" +
  "作業フォルダを開いたセッションで、もう一度試してください";

// 設定の場所のパス。無ければ ""。設定は、索引(.cf\index.db。設定を索引に持つ)か、従来の設定ファイル(config.toml)。
// ctxf.py の find_config と同じ探し方で、MCP サーバーや検索と同じものを選ぶ: 環境変数 CF_CONFIG があればそれ
// (ファイルか、フォルダ。フォルダなら .cf\config.toml・.cf\index.db・config.toml・index.db の順に見る。0.6.0 から
// .cf が先で、作業フォルダの直下に無関係な config.toml があっても取り違えない。指す先に無ければ例外)、
// 無ければ作業フォルダから親へさかのぼって、最初の .cf\config.toml か .cf\index.db(同じ .cf にあれば config.toml が先)
export function findConfig(start, env = {}) {
  const explicit = env.CF_CONFIG;
  if (explicit) {
    const p = resolve(explicit.replace(/^~(?=$|[\\/])/, () => homedir()));
    if (isFile(p)) return p;
    if (isDir(p)) {
      for (const cand of [join(p, ".cf", "config.toml"), join(p, ".cf", "index.db"), join(p, "config.toml"), join(p, "index.db")]) {
        if (isFile(cand)) return cand;
      }
    }
    throw new Error(`環境変数 CF_CONFIG の指す設定または索引が見つかりません: ${explicit}`);
  }
  for (let d = resolve(start); ; d = dirname(d)) {
    for (const name of ["config.toml", "index.db"]) {
      const cand = join(d, ".cf", name);
      if (isFile(cand)) return cand;
    }
    if (dirname(d) === d) return "";
  }
}

// 設定が、索引に持たせたもの(.db)か。そうでなければ従来の設定ファイル(config.toml)
export const isStoredConfig = (config) => /\.(db|sqlite|sqlite3)$/i.test(config);

// 設定ファイルから見た作業フォルダ(.cf の親。.cf の中に無い設定なら、設定のあるフォルダ。config.py と同じ)
export function workspaceOf(config) {
  const dir = dirname(config);
  return basename(dir) === ".cf" ? dirname(dir) : dir;
}

// 索引のファイルのパス。設定が索引そのもの(.db)なら、それ。設定ファイルなら、その [index] path
// (設定のあるフォルダからの相対。既定は index.db)。
// text は設定ファイルの中身(省けば読む)。TOML を全部は読まず、[index] の表の path = "…" か '…' の行だけを見る。
// 読めなければ既定の名前(誤りは ctxf.py が設定を読むときに出す)
export function indexFile(config, text) {
  if (isStoredConfig(config)) return config;
  if (text === undefined) {
    try {
      text = readFileSync(config, "utf8");
    } catch {
      text = "";
    }
  }
  let table = "";
  let name = "";
  for (const line of text.split(/\r?\n/)) {
    const head = /^\s*\[\s*([^\[\]]+?)\s*\]\s*(#.*)?$/.exec(line);
    if (head) {
      table = head[1];
      continue;
    }
    if (table !== "index") continue;
    const m = /^\s*path\s*=\s*(?:"((?:[^"\\]|\\.)*)"|'([^']*)')\s*(#.*)?$/.exec(line);
    if (m) name = m[1] !== undefined ? m[1].replace(/\\(["\\])/g, "$1") : m[2];
  }
  return join(dirname(config), name || "index.db");
}

function isFile(p) {
  try {
    return statSync(p).isFile();
  } catch {
    return false;
  }
}

function isDir(p) {
  try {
    return statSync(p).isDirectory();
  } catch {
    return false;
  }
}

// ctxf.py が「この PC の用意ができていない」ときに出す文(英語。エージェント向け)から、直すコマンドを取り出す。無ければ ""
export function repairCommand(out) {
  const m = (out ?? "").match(/then run: (.+)$/m);
  return m ? m[1].trim() : "";
}

// ログの最後の、空でない n 行(失敗したときに添える)
export function logTail(text, n = 4) {
  return (text ?? "").split(/\r?\n/).map((s) => s.trimEnd()).filter(Boolean).slice(-n).join("\n");
}

// ---- 索引づくりの進み具合(自動の更新のログを読む。下の autoIndexStep が使う)

// ctxf.py index の進み具合(標準エラーに出す行)から、今の段階を返す。読めなければ { phase: "start" }
//   "ingest"   ファイルを取り込んでいる({ files } 付き。分母が分かる行(0.6.2 から)なら { pct, eta } も付く。
//              pct は何 % か、eta は残りの秒数で、分からなければ null)
//   "ingested" 取り込みと分割が終わった({ files, passages } 付き)
//   "embed"    埋め込みを計算している({ done, total, eta } 付き。eta は残りの秒数、分からなければ null)
//   "embedded" 埋め込みが終わり、索引を書いている
//   "done"     索引ができた
export function parseProgress(text) {
  const num = (s) => Number(String(s).replace(/,/g, ""));
  let snap = { phase: "start" };
  for (const line of (text ?? "").split(/\r?\n/)) {
    let m;
    if ((m = line.match(/取り込み中: ([\d,]+) ファイル(?:.*?(\d+)%)?(?:.*残り 約 (\d+) 秒)?/))) {
      snap = { phase: "ingest", files: num(m[1]) };
      if (m[2] !== undefined) Object.assign(snap, { pct: Number(m[2]), eta: m[3] === undefined ? null : Number(m[3]) });
    } else if ((m = line.match(/^取り込みと分割: ([\d,]+) ファイル \/ [\d,]+ 行 \/ ([\d,]+) passage/))) {
      snap = { phase: "ingested", files: num(m[1]), passages: num(m[2]) };
    } else if ((m = line.match(/埋め込み中: ([\d,]+) \/ ([\d,]+) passage(?:.*残り 約 (\d+) 秒)?/))) {
      snap = { phase: "embed", done: num(m[1]), total: num(m[2]), eta: m[3] === undefined ? null : Number(m[3]) };
    } else if (/^埋め込み: /.test(line)) snap = { phase: "embedded" };
    else if (/^索引ができました/.test(line)) snap = { phase: "done" };
  }
  return snap;
}

const minutes = (sec) => (sec < 60 ? `${sec} 秒` : `${Math.round(sec / 60)} 分`);

// 進み具合を画面に出すか決める。prev は前に出したときの { phase, tenth, at }(初めは {})。
// 出すのは、段階が変わったとき・何 % かが分かる段階(埋め込みと、分母の分かる取り込み)が 1 割進んだとき
// (前に出してから minGap ms 以上あける)・同じ段階が 1 分以上続いているとき(1 分ごと)。
// 残りの時間と並ぶ文では、かかった時間に「経過」と付ける(「残り 約 2 分、12 秒」と読めないように)。
// { note(出さなければ ""), state(次の prev) }
export function progressNote(prev, snap, now, elapsedSec, minGap = 10000) {
  const quiet = { note: "", state: prev };
  const changed = prev.phase !== snap.phase;
  if (snap.phase === "done") return quiet;  // できたことは、終わりの知らせで出す
  const n = (v) => (v ?? 0).toLocaleString("en-US");
  const left = (eta) => (eta === null || eta === undefined ? "" : `、残り 約 ${minutes(eta)}`);
  let pct = null;
  let note = "";
  if (snap.phase === "embed" && snap.total > 0) {
    if (snap.done >= snap.total) return quiet;  // 終わったことは "embedded" で出す
    pct = Math.floor((snap.done * 100) / snap.total);
    note = `埋め込みを計算しています ${n(snap.done)}/${n(snap.total)} passage(${pct}%${left(snap.eta)}、経過 ${elapsedSec} 秒)`;
  } else if (snap.phase === "ingest" && typeof snap.pct === "number") {
    if (snap.pct >= 100) return quiet;          // 終わったことは "ingested" で出す
    pct = snap.pct;
    note = `ファイルを取り込んでいます(${pct}%、${n(snap.files)} ファイル${left(snap.eta)}、経過 ${elapsedSec} 秒)`;
  }
  if (pct !== null) {
    const tenth = Math.floor(pct / 10);
    const stepped = tenth > (prev.tenth ?? -1) && now - prev.at >= minGap;
    if (!changed && !stepped && now - prev.at < 60000) return quiet;
    return { note: `context-foundation: ${note}`, state: { phase: snap.phase, tenth, at: now } };
  }
  if (!changed && now - prev.at < 60000) return quiet;
  const sec = `(${elapsedSec} 秒)`;
  note = {
    start: "準備しています(埋め込みモデルの読み込みなど)" + sec,
    ingest: `ファイルを取り込んでいます(${n(snap.files)} ファイル、${elapsedSec} 秒)`,
    ingested: `取り込みと分割が終わりました(${n(snap.files)} ファイル、${n(snap.passages)} passage、${elapsedSec} 秒)`,
    embedded: "埋め込みが終わりました。索引を書いています" + sec,
  }[snap.phase];
  if (note === undefined) return quiet;
  if (snap.phase === "start" && changed) return { note: "", state: { phase: "start", at: now } };  // 始めてすぐは出さない
  return { note: `context-foundation: ${note}`, state: { phase: snap.phase, at: now } };
}

// ---- セッションの始めの自動の更新(0.5.2 から) ----
// hook(ctxf.py session-hint)が切り離して始める ctxf.py auto-index は、.cf\auto-index.json に様子を書く
// (state: running か done。書き直すと決まったら phase: updating と reason。終わったら result・message・seconds)。
// 拡張はそれを数秒おきに読み、更新の始まり・進み具合・終わりを画面に出す。
export const AUTO_POLL_MS = 2000;
// hook が動いてから(autoAnchor)、更新が現れるのを待つ長さ(現れなければ、何も出さずにやめる。自動の更新を
// 切ってある・ほかのセッションの更新が動いている、など)
export const AUTO_WAIT_MS = 60000;
// 起点より少し前に書かれた結果も、この長さの内なら、このセッションのものとして知らせる(時計の差の分)
export const AUTO_FRESH_MS = 5000;
// 起点がまだ無い間に、セッションの出来事を読み直す間隔(更新の様子が替わったときは、待たずに読む)
export const AUTO_EVENTS_MS = 30000;

// hook が見る索引の .cf(作業フォルダから親へさかのぼって、最初の .cf\index.db。ctxf.py の find_index と同じ)。無ければ ""
export function autoIndexDir(cwd) {
  if (!cwd) return "";
  for (let d = resolve(cwd); ; d = dirname(d)) {
    if (isFile(join(d, ".cf", "index.db"))) return join(d, ".cf");
    if (dirname(d) === d) return "";
  }
}

// 見回りの待ちの起点(ms)。hook が動いた時刻: sessionStart の hook.start か、無ければ最初の user.message。
// Copilot CLI の対話の画面は、sessionStart の hook を、起動したときではなく最初の依頼を送ったときに動かす
// (1.0.122 で確かめた)。まだ無ければ null(起点が来るまでは、待ちを打ち切らない)。
// 再開したセッションの出来事には、前の回の分も入っているので、最後の session.resume より後だけを見る
export function autoAnchor(events) {
  const all = events ?? [];
  let message = null;
  for (const e of all.slice(all.findLastIndex((x) => x?.type === "session.resume") + 1)) {
    const t = Date.parse(e?.timestamp ?? "");
    if (!Number.isFinite(t)) continue;
    if (e.type === "hook.start" && e.data?.hookType === "sessionStart") return t;
    if (e.type === "user.message" && message === null) message = t;
  }
  return message;
}

// ctxf.py auto-index-start の出力(1 行の JSON)から、更新を始めたか(started が pid)
export function autoStarted(out) {
  const line = String(out ?? "").trim().split(/\r?\n/).pop() ?? "";
  try {
    const v = JSON.parse(line);
    return Number.isInteger(v?.started) && v.started > 0;
  } catch {
    return false;
  }
}

// auto-index.json の中身。読めなければ null(書き換えの途中など)
export function autoStateOf(text) {
  try {
    const v = JSON.parse(text);
    return v && typeof v === "object" && !Array.isArray(v) ? v : null;
  } catch {
    return null;
  }
}

// auto-index.log の進み具合。行の頭の時刻([12:34:56] )を外してから、parseProgress で読む
export const parseAutoProgress = (text) => parseProgress((text ?? "").replace(/^\[\d\d:\d\d:\d\d\] /gm, ""));

// 見回り 1 回分の、自動の更新の様子(autoIndexStep に渡す)。ログは、走っていると書いてある間だけ読む: 進み具合と、
// 途中で消えたわけが要る(書き直しが始まる前に消えることもあるので、phase は見ない)
export function readAutoIndex(cf) {
  const file = join(cf, "auto-index.json");
  const logPath = join(cf, "auto-index.log");
  const read = (path) => {
    try {
      return readFileSync(path, "utf8");
    } catch {
      return "";
    }
  };
  const written = (path) => {
    try {
      return statSync(path).mtimeMs;
    } catch {
      return 0;                        // まだ無い
    }
  };
  const mtime = written(file);
  const st = autoStateOf(read(file));
  const running = st?.state === "running";
  return { st, mtime, log: running ? read(logPath) : "", logMtime: running ? written(logPath) : 0, logPath };
}

// "2026-12-07T10:00:00+0900"(Python の %z)を ms に。読めなければ null
export function autoStartedAt(s) {
  const t = Date.parse(String(s ?? "").replace(/([+-]\d\d)(\d\d)$/, "$1:$2"));
  return Number.isFinite(t) ? t : null;
}

const endPeriod = (s) => {
  const t = String(s ?? "").trim();
  return !t || /[。.]$/.test(t) ? t : `${t}。`;
};

// 途中で消えた更新のログの終わりが、メモリが足りなかったことを示しているか。indexjob.py の _says_out_of_memory と
// 同じ見分け方(部品が、割り当てられずにプロセスごと終わるときに書く行。何も書かずに終わったなら、最後の行が、
// 足りなくて待つときの知らせか、onnxruntime が割り当てに失敗した記録か)
const OUT_OF_MEMORY = new RegExp("OpenBLAS error: Memory allocation|memory allocation of \\d+ bytes failed" +
  "|^(?:memory allocation of |terminate called after throwing an instance of 'std::bad_alloc'" +
  "|(?:自動の差分更新を始められませんでした: )?[\\w.]*MemoryError(?::|\\s*$))", "m");
const SHORT_OF_MEMORY = new RegExp("^(?:\\[\\d\\d:\\d\\d:\\d\\d\\] )?注意: メモリが足りないので" +
  "|\\[E:onnxruntime:.*(?:bad allocation|bad_alloc|Failed to allocate memory)");
export function saysOutOfMemory(log) {
  const text = String(log ?? "").slice(-4096).replace(/\0/g, "").replace(/\x1b\[[0-9;]*m/g, "");
  return OUT_OF_MEMORY.test(text) || SHORT_OF_MEMORY.test(text.split(/\r?\n/).filter((x) => x.trim()).pop() ?? "");
}

// 1 回分の見回り。prev は前に返した state(初めは {})。input は
//   { st: auto-index.json の中身か null, mtime: その更新時刻(ms。無ければ 0), log: auto-index.log の中身,
//     logMtime: その更新時刻, logPath(ここまでは readAutoIndex が返すもの), now,
//     since: 待ちの起点(autoAnchor。まだ無ければ Infinity: 打ち切らず、走っている更新だけを拾う),
//     born: 拡張が動き始めた時刻(ms),
//     alive: pid を受け取り、生きていれば true・いなければ false・分からなければ null を返す関数 }
// { notes: [{ text, level }](level は "" か "warning"), state, stop(見回りをやめるか) } を返す。
// 出すのは: 書き直しが始まったとき・その進み具合(progressNote の間隔)・終わったとき(確かめだけで
// 済んだときも、その 1 行)・途中で消えたとき。前のセッションの更新が消えた跡と、終わってから時間のたった様子は、出さない
export function autoIndexStep(prev, input) {
  const { st, mtime = 0, now, since, born = 0, alive, log = "", logMtime = mtime, logPath = "" } = input;
  const seen = Boolean(prev.seen);
  // これより前のものは、前のセッションか、読み直す前の拡張が知らせたもの(拡張だけが読み直されると、起点は前のまま残る。
  // hook は拡張より先に動くことがあるので、その分は待つ長さだけ見る)
  const from = Math.max(since, born - AUTO_WAIT_MS) - AUTO_FRESH_MS;
  const notes = [];
  const wait = (state = prev) => ({ notes, state, stop: !state.seen && now - since > AUTO_WAIT_MS });
  if (st?.state === "running") {
    const live = typeof st.pid === "number" ? alive(st.pid) : null;
    if (live === false) {
      // 走っているところを一度も見ていないもの: from より前に始まっていれば、前に止まった更新の跡(このセッションの
      // ものではない)。後なら、見回りの間に始まって、すぐに消えたもの
      if (!seen && !(autoStartedAt(st.started) >= from)) return wait();
      // 手で流した更新(ctxf.py auto-index)は、ログを書き直さない。様子より前に書かれたままのログは、前の回のもの
      const short = logMtime >= mtime - AUTO_WAIT_MS && saysOutOfMemory(log);
      notes.push({
        text: `context-foundation: 索引の自動の更新が、${short ? "PC のメモリが足りず、" : ""}` +
          "終わる前に止まりました(前の索引のままです)。" +
          `次のセッションの始めに、もう一度確かめます。ログ: ${logPath}`,
        level: "warning",
      });
      return { notes, state: prev, stop: true };
    }
    const state = { ...prev, seen: true };
    if (st.phase === "updating") {
      if (!prev.updating) {
        state.updating = true;
        state.t0 = autoStartedAt(st.started) ?? now;
        state.progress = {};
        notes.push({
          text: `context-foundation: 索引を自動で更新しています。${endPeriod(st.reason || "ファイルが変わりました")}` +
            `終わるまでは、前の索引で検索します。終わったら知らせます。ログ: ${logPath}`,
          level: "",
        });
      } else {
        const r = progressNote(prev.progress ?? {}, parseAutoProgress(log), now, Math.round((now - prev.t0) / 1000));
        state.progress = r.state;
        if (r.note) notes.push({ text: r.note, level: "" });
      }
    }
    return { notes, state, stop: false };
  }
  if (st?.state === "done" && (seen || mtime >= from)) {
    const sec = typeof st.seconds === "number" ? `${st.seconds} 秒` : "";
    const msg = endPeriod(st.message);
    const text = {
      updated: `索引の自動の更新が終わりました(${sec})。${msg}次の検索から、新しい索引を使います`,
      // 変わったファイルが無いときは「最新」。保存用索引で飛ばしたときなどは、わけだけを出す
      skipped: /^変わったファイルはありません/.test(msg) ? `索引は最新です(確かめに ${sec})。${msg}` : `索引の自動の更新はしませんでした。${msg}`,
      busy: `索引の自動の更新はしませんでした。${msg}`,
    }[st.result];
    notes.push(text
      ? { text: `context-foundation: ${text}`, level: "" }
      : { text: `context-foundation: 索引の自動の更新が止まりました。${msg}検索は前の索引のままです。ログ: ${logPath}`, level: "warning" });
    return { notes, state: { ...prev, seen: true }, stop: true };
  }
  return wait();
}

// 拡張の SDK の名前。ホストが、この名前の import を自分の同梱の SDK に向ける。Copilot CLI 1.0.113 から
// @microsoft/copilot-sdk になった(1.0.112 まで と GitHub Copilot app のランタイム 1.0.106-8 は @github/copilot-sdk)。
// どちらか一方の名前しか向けないので、新しい名前から順に試す
export const SDK_NAMES = ["@microsoft/copilot-sdk/extension", "@github/copilot-sdk/extension"];

// SDK_NAMES の順に読み込み、最初に読めたものを返す。load は名前を受け取り import する関数(拡張の import(n))。
// その名前のパッケージが見つからないときだけ次を試す(SDK の中の誤りは、そのまま投げる)
export async function loadSdk(load, names = SDK_NAMES) {
  const missing = [];
  for (const name of names) {
    try {
      return await load(name);
    } catch (err) {
      const pkg = name.split("/").slice(0, 2).join("/");
      if (err?.code !== "ERR_MODULE_NOT_FOUND" || !String(err?.message ?? "").includes(pkg)) throw err;
      missing.push(name);
    }
  }
  throw new Error(`Copilot の拡張の SDK が見つかりません(${missing.join("、")})。Copilot CLI の新しい版で起動してください`);
}

// joinSession に渡す設定。スラッシュコマンドの置き場も SDK の版で違う: @microsoft/copilot-sdk は interaction.commands、
// @github/copilot-sdk は commands。どちらの SDK も、知らない方の置き場は読まないので、両方に同じものを置く
export const joinOptions = (commands) => ({ commands, interaction: { commands } });

// ---- /context-find(人が使う検索の画面。ctxf.py ui を動かし、canvas かブラウザーで開く)
// コマンドの名前は context-find。GitHub Copilot app は、skill の context-search を名前空間なしの /context-search で
// 候補に出し、同じ名前の拡張のコマンドを候補に出さない(1.6.2 で確かめた)ので、skill と違う名前にする。
// canvas の id は context-search のまま(コマンドの名前とは別のもの)

// 拡張のコマンドの名前(/ を付けずに)
export const FIND_COMMAND = "context-find";
// 拡張が宣言する canvas の id。GitHub Copilot app は、これを canvas のパネルに出す
export const SEARCH_CANVAS_ID = "context-search";
// 用意ができた 1 行を待つ時間(仮想環境の python の起動と、索引の読み込み)
export const SEARCH_READY_MS = 60000;
// サーバーの寿命の説明(webui.py の IDLE_MINUTES と --parent-pid に合わせる)
export const SEARCH_LIFETIME_TEXT = "この URL は、Copilot を終えるか、30 分使わないと使えなくなります";

// canvas の宣言(open の関数は拡張が足す)。description はエージェントにも見えるので、短く、開くように促さない
// (利用者が読む説明なので、日本語で書く。0.8.2 から)
export const searchCanvasDeclaration = () => ({
  id: SEARCH_CANVAS_ID,
  displayName: "コード検索",
  description: `利用者が /${FIND_COMMAND} で開く、コード検索の画面。`,
  inputSchema: { type: "object", properties: { q: { type: "string", description: "最初の質問" } } },
});

// canvas「コード検索の設定」(0.7.3 から)。検索の画面と同じページの、設定の表示(#view=settings)を開く。
// 索引の状況・検索するフォルダ・埋め込みモデルと、索引の書き直しの進み具合を見て、索引づくり・フォルダの変更・
// この PC の用意・モデルのフォルダの指定を、画面のボタンでする(0.7.4・0.7.5 から)。actions は宣言しない
// (actions はエージェントが呼べる。索引づくりや用意を、エージェントが始められる形にしない)
export const SETTINGS_CANVAS_ID = "context-settings";
export const settingsCanvasDeclaration = () => ({
  id: SETTINGS_CANVAS_ID,
  displayName: "コード検索の設定",
  description: "利用者が、コード検索の用意と索引を管理する画面。エージェントの操作は無い。",
});

// joinSession の canvases に渡す形。SDK の版で形が違う: 型の定義は { definitions: [...] }(SessionCanvasOptions)、
// canvas.d.ts の説明は配列。両方の読み方で同じものになるよう、definitions を持たせた配列にする
// (配列として JSON にすると definitions は落ちる。オブジェクトとして読めば definitions を読む)
export function canvasOptions(...canvases) {
  return Object.assign([...canvases], { definitions: [...canvases] });
}

// canvases を付けて joinSession し、断られたら(知らない設定を受けないホストなど)付けずにやり直す。
// { session, canvases: 宣言できたか, error: 付けたときの誤り(拡張は、これを知らせに出す) }。
// つなぎ直しも断られたら、その誤りを投げる(cause に、付けたときの誤りを持たせる)。
// fallbacks は、断られたときに順に試す、少ない組(canvas を 2 つ受けないホストでも、検索の canvas は残す)。
// 少ない組でつなげたときは canvases: true で、error に初めの誤りが入る
export async function joinWithCanvas(join, options, canvases, ...fallbacks) {
  if (!canvases) return { session: await join(options), canvases: false, error: null };
  let first;
  for (const set of [canvases, ...fallbacks.filter(Boolean)]) {
    try {
      return { session: await join({ ...options, canvases: set }), canvases: true, error: first ?? null };
    } catch (err) {
      first ??= err;
    }
  }
  try {
    return { session: await join(options), canvases: false, error: first };
  } catch (err) {
    if (err && typeof err === "object" && err.cause === undefined) {
      try { err.cause = first; } catch { /* 書けない誤り。そのまま投げる */ }
    }
    throw err;
  }
}

// canvas を宣言できなかったときの知らせ(コマンドは使える。/context-find はブラウザーで開く)
export const canvasDeclineText = (err) =>
  `context-foundation: 検索の画面のパネル(canvas)を用意できませんでした(${String(err?.message ?? err).split("\n")[0]})。` +
  `/${FIND_COMMAND} はブラウザーで開きます`;

// 設定の canvas だけを宣言できなかったときの知らせ(検索の canvas は使える。設定は、画面の切り替えから開ける)
export const settingsCanvasDeclineText = (err) =>
  `context-foundation: 設定のパネル(canvas)を用意できませんでした(${String(err?.message ?? err).split("\n")[0]})。` +
  "設定は、検索の画面の右上の「設定」から開けます";

// canvas のパネルに開けるか: canvas を宣言でき、ホストが canvas を描けると言い、開く RPC があるとき
// (Copilot CLI も canvas を開ける(端末とは別の窓に出す。実測)。どれかが欠けるホストでは、ブラウザーで開く)
export const canOpenCanvas = (session, declared) => Boolean(declared && session?.capabilities?.ui?.canvases === true &&
  typeof session?.rpc?.canvas?.open === "function");

// コマンドは引数を取らない(0.8.2 から。質問は、画面の検索欄に打つ)。打たれていたら、そのことを知らせる文
export const noArgsText = (command, args) => ((args ?? "").trim()
  ? `context-foundation: /${command} は引数を取りません(質問は、画面の検索欄に打ってください)`
  : "");

// /context-find が開く先を決める。{ config } か、開けないときは { message }。rebuild(config) は、索引を作るコマンドの文。
// 索引がまだ無くても、画面は開く(設定の表示から作れる)。そのときの config は、設定ファイルがあればそれ、無ければ、
// これから索引ができる場所(セッションの作業フォルダの .cf\index.db。サーバーを作業フォルダごとに 1 つにする鍵にも、
// サーバーに渡す作業フォルダのもとにもなる)。findConfig は、見つからないと "" を返す。それをそのまま使うと、
// 作業フォルダが「.」になり、子が動く家のフォルダを指してしまう(0.7.4 と 0.7.5 の不具合。0.8.0 で直した)
export function searchTarget(cwd, env = {}, rebuild = () => "", exists = existsSync) {
  let config;
  try {
    config = findConfig(cwd, env);
  } catch (err) {
    return { message: `${err.message}(CF_CONFIG を外すか、指す先を直してください)` };
  }
  if (config && exists(indexFile(config))) return { config };
  if (env.CF_CONFIG) {
    // CF_CONFIG で設定を指しているときは、画面からは作らない(ctxf.py ui --workspace は、CF_CONFIG と同時に使えない)
    const cmd = rebuild(config);
    return {
      message: `CF_CONFIG の指す設定(${config})には、まだ索引がありません。` +
        (cmd ? `ターミナルで次を実行すると作れます: ${cmd}` : "ターミナルで、その設定を --config に渡して ctxf.py index を実行すると作れます"),
    };
  }
  return { config: config || join(resolve(cwd), ".cf", "index.db") };
}

// ctxf.py ui の引数。workspace を渡すと、索引がまだ無い作業フォルダで開く(画面の設定の表示から、索引を作れる)
export const uiArgs = (ctxf, config, parentPid, workspace = "") =>
  [ctxf, "ui", "--json", "--no-open", ...(workspace ? ["--workspace", workspace] : ["--config", config]),
    "--parent-pid", String(parentPid)];

// ctxf.py ui --json の用意ができた 1 行を読む。形が違えば null(この形の URL だけを開く)
const UI_URL = /^http:\/\/127\.0\.0\.1:(\d{1,5})\/\?t=[A-Za-z0-9_-]{16,}$/;
export function parseReady(line) {
  let v;
  try {
    v = JSON.parse(line ?? "");
  } catch {
    return null;
  }
  const m = typeof v?.url === "string" ? UI_URL.exec(v.url) : null;
  if (!m || !Number.isInteger(v.port) || Number(m[1]) !== v.port || !Number.isInteger(v.pid) || v.pid <= 0) return null;
  return { url: v.url, port: v.port, pid: v.pid };
}

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;

// 画面の URL に、最初の質問を fragment で付ける(fragment はサーバーに送られない。URL の query には入れない)。
// 形の違う URL の誤りの文には、URL を入れない(合言葉を知らせに出さない)
export function searchUrl(url, query = "", view = "") {
  if (!UI_URL.test(url ?? "")) throw new Error("検索の画面の URL の形が違います");
  // 片割れのサロゲート(貼り付けた文字の切れ端)は、encodeURIComponent が投げるので、置き換える
  const q = (query ?? "").trim().replace(LONE_SURROGATE, "\uFFFD");
  // view が settings なら、設定の表示から始める(画面の app.js が #view=settings を読む)
  const parts = [...(q ? [`q=${encodeURIComponent(q)}`] : []), ...(view === "settings" ? ["view=settings"] : [])];
  return parts.length ? `${url}#${parts.join("&")}` : url;
}

// Windows の System32 にある道具の絶対パス(作業フォルダや PATH の同じ名前のものを拾わない)
export function system32(name, env = process.env) {
  const root = env.SystemRoot || env.SYSTEMROOT || env.windir || "C:\\Windows";
  return `${root.replace(/[\\/]+$/, "")}\\System32\\${name}`;
}

// 子を起こすときの、消されないフォルダ(cwd)。家のフォルダ。無ければ Windows は System32、ほかは /。
// プラグインのルートやセッションの作業フォルダにはしない(長く生きる子がつかむと、Windows ではその間、
// フォルダの改名・移動・削除(プラグインの更新やアンインストール)が失敗する)
export function neutralCwd(platform = process.platform, env = process.env, home = homedir, exists = isDir) {
  let h = "";
  try {
    h = home() || "";
  } catch {
    h = "";
  }
  if (h && exists(h)) return h;
  return platform === "win32" ? `${(env.SystemRoot || env.SYSTEMROOT || env.windir || "C:\\Windows").replace(/[\\/]+$/, "")}\\System32` : "/";
}

// 子に渡す環境。Windows では NoDefaultCurrentDirectoryInExePath=1(子が名前だけのコマンドを起こすときに、
// 今のフォルダを探さない)。CF_CONFIG が相対なら、拡張が設定を探したときと同じ起点(base)から数えた絶対パスに
// する(子は別のフォルダで動くので、相対のままだと別の所を指す)
export function childEnv(env = process.env, platform = process.platform, base = process.cwd(), home = homedir) {
  const out = { ...env };
  if (platform === "win32") out.NoDefaultCurrentDirectoryInExePath = "1";
  const c = out.CF_CONFIG;
  if (c) {
    const expanded = c.replace(/^~(?=$|[\\/])/, () => home());
    out.CF_CONFIG = (platform === "win32" ? win32 : posix).resolve(base, expanded);
  }
  return out;
}

// PATH の項目を順に見て、実行ファイル name の絶対パスを返す(ctxf.py の which_on_path と同じ考え)。無ければ null。
// 次の項目は使わない: 空・相対の項目、\\ で始まる項目(共有のフォルダや \\?\ のような別名になりうる形)、
// banned(セッションの作業フォルダなど)の下にあるもの(実体のパスでも比べる)。Windows では PATHEXT の拡張子を
// 順に付けて探す(name に拡張子があれば、そのまま)。spawn に名前だけを渡すと、Windows は今のフォルダを先に探す
// ので、名前のままは渡さない
export function findOnPath(name, { env = process.env, platform = process.platform, banned = [], isExe = isFile,
  real = realOrSame, home = homedir } = {}) {
  const p = platform === "win32" ? win32 : posix;
  const pathVar = env.PATH ?? env.Path ?? env.path ?? "";
  const exts = [""];
  if (platform === "win32") {
    // PATHEXT の順に探す。ただし .bat・.cmd は、シェルを通さないと起こせない(Node は断る)ので、.exe と .com だけ
    const pathext = (env.PATHEXT || ".COM;.EXE;.BAT;.CMD").split(";").filter((e) => /^\.(exe|com)$/i.test(e));
    const has = /\.(exe|com)$/i.test(name);
    if (!has) exts.splice(0, 1, ...(pathext.length ? pathext : [".EXE"]).map((e) => e.toLowerCase()));
  }
  const fold = (x) => (platform === "win32" ? x.toLowerCase() : x);
  const norm = (x) => fold(p.resolve(x)).replace(/[\\/]+$/, "");
  // 家のフォルダとドライブの根は禁じない(その下に、利用者ごとに入れた Python がある)
  let homeDir = "";
  try {
    homeDir = home() ? norm(home()) : "";
  } catch {
    homeDir = "";
  }
  const neutral = (b) => b === homeDir || p.dirname(b) === b || /^[a-z]:$/i.test(b) || b === "";
  const bans = banned.filter(Boolean).flatMap((b) => [norm(b), norm(real(b))]).filter((b) => !neutral(b));
  const under = (x) => {
    const n = norm(x);
    return bans.some((b) => n === b || n.startsWith(b + p.sep));
  };
  for (let entry of pathVar.split(platform === "win32" ? ";" : ":")) {
    entry = entry.trim().replace(/^"|"$/g, "");
    if (!entry || !p.isAbsolute(entry) || /^[\\/]{2}/.test(entry)) continue;
    if (platform === "win32" && !/^[A-Za-z]:[\\/]/.test(entry)) continue;   // \foo や \bar のようなドライブの無い形も捨てる
    if (under(entry) || under(real(entry))) continue;
    for (const ext of exts) {
      const cand = p.join(entry, name + ext);
      if (isExe(cand) && !under(real(cand))) return cand;
    }
  }
  return null;
}

// findOnPath("python", { banned }) が見つけられなかったときの文。Windows では、PATH の順に見て、拡張が使えない
// 形のうち最初に当たったものを書く:
// - セッションの作業フォルダの下の python.exe(作業フォルダの .venv など。検索するリポジトリに置かれたものは起こさない)
// - .bat・.cmd の shim(pyenv-win など。シェルを通さないと起こせない)
// - WindowsApps の python.exe(Microsoft Store の別名。Node からは中を確かめられない)
// どれでもなければ、py ランチャーだけがあるか、何も無いかを書く。exists は「名前がある」だけを見る(Store の別名は
// statSync が EACCES になるので、lstat で見る)
export function pythonMissingMessage({ env = process.env, platform = process.platform, banned = [], exists = present,
  home = homedir } = {}) {
  const install = "Python 3.11〜3.14 を入れ、python の名前で起動できるようにしてから、Copilot を開き直してください";
  if (platform !== "win32") return `PATH に python が見つかりません。${install}`;
  const fold = (x) => win32.resolve(x).toLowerCase().replace(/[\\/]+$/, "");
  let homeDir = "";
  try {
    homeDir = home() ? fold(home()) : "";
  } catch {
    homeDir = "";
  }
  // findOnPath と同じく、家のフォルダとドライブの根は作業フォルダとして禁じない
  const bans = banned.filter(Boolean).map(fold).filter((b) => !/^[a-z]:$/.test(b) && b !== homeDir);
  const under = (x) => bans.some((b) => fold(x) === b || fold(x).startsWith(b + "\\"));
  const pathVar = env.PATH ?? env.Path ?? env.path ?? "";
  const restart = "から、Copilot を開き直してください";
  for (let entry of pathVar.split(";")) {
    entry = entry.trim().replace(/^"|"$/g, "");
    if (!/^[A-Za-z]:[\\/]/.test(entry)) continue;
    const exe = win32.join(entry, "python.exe");
    if (under(entry) && exists(exe)) {
      return `PATH の python は作業フォルダの下の ${exe} です。拡張は、検索するリポジトリに置かれた python を起こしません。` +
        `作業フォルダの外の python.exe のあるフォルダを PATH に足して${restart}`;
    }
    for (const name of ["python.bat", "python.cmd"]) {
      const cand = win32.join(entry, name);
      if (exists(cand)) {
        return `PATH の python は ${cand}(バッチの shim)で、拡張からは起こせません(シェルを通さずに起こすため)。` +
          `python.exe のあるフォルダ(pyenv-win なら、使う版のフォルダ)を PATH の前のほうに足して${restart}`;
      }
    }
    if (/[\\/]WindowsApps$/i.test(entry.replace(/[\\/]+$/, "")) && exists(exe)) {
      return `PATH の python は ${exe}(Microsoft Store の別名)で、拡張は使いません。python.org の Python を` +
        `「Add python.exe to PATH」を選んで入れるか、python.exe のあるフォルダを PATH の前のほうに足して${restart}`;
    }
  }
  const py = findOnPath("py", { env, platform, isExe: exists, home: () => "" });
  if (py) {
    return `PATH に python.exe が無く、py ランチャー(${py})だけがあります。このプラグインは python の名前で起動します。` +
      "Python のインストーラーをもう一度動かして「Add python.exe to PATH」を選ぶか、python.exe のあるフォルダを PATH に" +
      `足して${restart}`;
  }
  return `PATH に python(python.exe)が見つかりません。${install}`;
}

// その名前のものがあるか(中は確かめない。Store の別名のような、statSync が断るものも「ある」とする)
function present(p) {
  try {
    lstatSync(p);
    return true;
  } catch {
    return false;
  }
}

// リンクを解決したパス。解決できなければ、そのまま
function realOrSame(x) {
  try {
    return realpathSync.native(x);
  } catch {
    return x;
  }
}

// 既定のブラウザーで URL を開くコマンド(シェルを通さない)。開けない OS なら null
export function browserCommand(url, platform = process.platform, env = process.env) {
  if (!/^http:\/\/127\.0\.0\.1:\d+\//.test(url ?? "")) return null;   // この画面の URL のほかは開かない
  if (platform === "win32") return { cmd: system32("rundll32.exe", env), args: ["url.dll,FileProtocolHandler", url] };
  if (platform === "darwin") return { cmd: "/usr/bin/open", args: [url] };
  if (platform === "linux" || platform.endsWith("bsd")) return { cmd: "xdg-open", args: [url] };
  return null;
}

// 子のプロセスを、その子のプロセスごと止めるコマンド。Windows は taskkill /T(python の入口 → 仮想環境の
// python → 本体の 3 段を止める)。ほかの OS は null(拡張は、detached で起こしたプロセスのグループに送る)
export function killTreeCommand(pid, platform = process.platform, env = process.env) {
  if (!Number.isInteger(pid) || pid <= 0) return null;
  if (platform === "win32") return { cmd: system32("taskkill.exe", env), args: ["/PID", String(pid), "/T", "/F"] };
  return null;
}

// 知らせに出す文から、合言葉(URL の ?t=… / &t=… / #t=…)を伏せる。子の出力やホストの誤りの文をそのまま出す
// 所は、どれもこれを通す(手で開くための URL を 1 回出す searchOpenedText("manual") だけは通さない)
export const hideToken = (text) => String(text ?? "").replace(/([?&#]t=)[^\s&#"'<>)]*/g, "$1…");

// 画面を開いた後の知らせ。how は canvas(パネルに開いた)・browser(ブラウザーで開いた)・manual(開けなかった)。
// 合言葉つきの URL は、セッションの記録に残るので、開けなかったとき(manual)にだけ、1 回だけ入れる
export function searchOpenedText(how, url) {
  if (how === "canvas") return "context-foundation: 検索の画面をパネルに開きました";
  if (how === "browser") return "context-foundation: 検索の画面をブラウザーで開きました";
  return `context-foundation: 検索の画面を開けませんでした。次の URL をブラウザーで開いてください(${SEARCH_LIFETIME_TEXT}): ${url}`;
}

// ctxf.py ui が用意の前に終わったときの文。code は終了コード、out は標準出力、log はログのパス(ログを作れなかった
// ときは ""。無いファイルを指さない)、setup は用意のコマンド、rebuild は索引を作るコマンド(分からなければ "")。
// 読めない索引は、索引のファイルを消すか名前を変えてから、作り直す(読めないままでは、CLI も、保存用の索引かを
// 確かめられずに終わる)。renamable が真なら、その後は画面から(/context-find)。偽(CF_CONFIG で設定を指している)
// なら、画面は開かないので、ターミナルのコマンド(rebuild)で。
// 用意(setup)がまだのときは、入口が用意の前の画面を出すので、ここには来ない(0.7.5 から)。4 で終わるのは、隣の
// .venv が壊れているとき(リポジトリを取得した人)と、用意の前の画面を動かせる python が無いときだけ
export function searchFailureMessage(code, out, log, setup, rebuild = "", renamable = true) {
  if (code === 4) {
    return "この PC の用意(setup)が済んでいないか、古くなっていて、検索の画面を開けませんでした。" +
      `ターミナルで次を実行してから、もう一度 /${FIND_COMMAND} を打ってください:\n${repairCommand(out) || setup}`;
  }
  if (code === 3) {
    const how = renamable
      ? `索引のファイル(.cf フォルダの index.db)を消すか、別の名前に変えてから /${FIND_COMMAND} を打つと、画面の「設定」から作り直せます`
      : rebuild
        ? `索引のファイルを消すか、別の名前に変えてから、ターミナルで次を実行すると、作り直せます:\n${rebuild}`
        : "CF_CONFIG の指す索引を、ターミナルで作り直してください";
    return "索引を読めなかったので、検索の画面を開けませんでした。" + (log ? `わけはログにあります: ${log}` : "") + `\n${how}`;
  }
  const tail = hideToken(logTail(out));
  return `検索の画面のサーバーを起動できませんでした(終了コード ${code})。${log ? `ログ: ${log}` : ""}${tail ? `\n${tail}` : ""}`;
}

// 案内するコマンドに、そのまま書けるパスか(ctxf.py の _HINT_COMMAND_SAFE_RE と同じ決め方)。$ ` " ' ; & | % ! などを
// 含むパスは、シェルが別の意味に読むので、コマンドの形では書かない
const COMMAND_SAFE = /^[A-Za-z0-9 \\/:._\-()+,~\u0080-\u2017\u2020-\u{10ffff}]+$/u;
export const commandSafe = (path) => COMMAND_SAFE.test(path ?? "");

// 検索の画面のサーバー(ctxf.py ui)を、設定(索引)ごとに 1 つだけ動かす。起こし方と止め方は渡す(テストで差し替える)。
//   start(config) → 子のプロセス(stdout が読める。exitCode・signalCode・pid を持つ)。起こせなければ投げてよい
//   killTree(child) → 子をそのプロセスごと止める
//   texts: { timeout(config), exit(code, out, config), error(err) } 利用者に見せる文
// ensure(config) は、用意ができた { url, port, pid } の Promise。動いていれば同じものを返す(使い回す)。
// 用意の前に終わった・打ち切った・起こせなかったときは、texts の文の Error で断る(そのときは子を止める)。
// stopAll() は、動いているものをすべて止める(拡張が終わるとき)。
// keyOf(config) は、同じ設定かを見分ける鍵(Windows では pathKey を渡す: 大文字と小文字・区切りの違いで、同じ
// 索引のサーバーを 2 つ起こさない)
export function uiServerPool({ start, killTree, texts, readyMs = SEARCH_READY_MS, timers = { setTimeout, clearTimeout },
  keyOf = (config) => config }) {
  const servers = new Map();
  const alive = (e) => Boolean(e && !e.closed && e.child.exitCode === null && e.child.signalCode === null);
  const forget = (key, entry) => {
    if (servers.get(key) === entry) servers.delete(key);
  };
  // 文を作る関数が投げても、決着はつける(close のリスナーから例外を漏らさない)
  const text = (make, fallback) => {
    try {
      return make();
    } catch (err) {
      return `${fallback}(${String(err?.message ?? err).split("\n")[0]})`;
    }
  };

  function ensure(config) {
    const key = keyOf(config);
    const have = servers.get(key);
    if (alive(have)) return have.ready;
    let child;
    try {
      child = start(config);
    } catch (err) {
      return Promise.reject(new Error(texts.error(err)));
    }
    const entry = { child, closed: false, info: null, ready: null };
    entry.ready = new Promise((done, fail) => {
      let out = "";
      let settled = false;
      const finish = (err, info) => {
        if (settled) return;
        settled = true;
        timers.clearTimeout(timer);
        if (err) {
          forget(key, entry);
          // 止められなくても(taskkill が投げても)、断りの決着は必ずつける(本体は --parent-pid で終わる)
          if (alive(entry)) {
            try {
              killTree(child);
            } catch {
              // 何もしない
            }
          }
          fail(err);
        } else {
          entry.info = info;
          done(info);
        }
      };
      const timer = timers.setTimeout(() => finish(new Error(texts.timeout(config))), readyMs);
      child.stdout.setEncoding?.("utf8");
      child.stdout.on("data", (s) => {
        if (settled) return;
        const from = out.lastIndexOf("\n") + 1;     // まだ見ていない行の頭
        out += s;
        // 届いた行を 1 行ずつ見る(用意の行の前に、ほかの知らせの行が出ることもある)
        const lines = out.slice(from).split("\n");
        lines.pop();                                    // 終わりの改行がまだ来ていない行は、次に見る
        for (const line of lines) {
          const info = parseReady(line.trim());
          if (info) {
            // 用意ができた後は、サーバーが拡張のプロセスを引き止めない(終わるときは stopAll と --parent-pid で止まる)
            child.unref?.();
            child.stdout.unref?.();
            finish(null, info);
            return;
          }
        }
        // 用意の行が来ないまま終わったときは、終了コードで文を決める
      });
      child.on("error", (err) => finish(new Error(texts.error(err))));
      // 終わったことは close で見る(exit の後も、標準出力に残りが届くことがある)
      child.on("close", (code) => {
        entry.closed = true;
        forget(key, entry);
        finish(new Error(text(() => texts.exit(code, out, config), `検索の画面のサーバーが終わりました(終了コード ${code})`)));
      });
    });
    entry.ready.catch(() => { });
    servers.set(key, entry);
    return entry.ready;
  }

  function stopAll() {
    for (const [key, entry] of [...servers]) {
      forget(key, entry);
      // 入口のプロセスがもう終わっていれば、何もしない(pid が別のプロセスに使い回されているかもしれない。
      // 残った本体は --parent-pid で終わる)
      if (alive(entry)) {
        try {
          killTree(entry.child);
        } catch {
          // 止められなくても、本体は --parent-pid で、拡張が終わったことに数秒で気づいて終わる
        }
      }
    }
  }

  return { ensure, stopAll, servers };
}

// ふつうの(level の無い)session.log は Markdown として表示され、\ の後ろが記号だと \ が消える(ws\.cf が ws.cf と
// 出る)。ただし Copilot CLI 1.0.115 は、ドライブ名で始まる絶対パスだけは \ をそのまま出す(そこで \ を二重にすると、
// E:\ws\\.cf と 2 つ出る)。どちらの読み方でもそのまま出るように、Windows の絶対パスはコードの囲み(`…`)に入れ
// (囲みの中は、どの版も文字どおりに出す)、ほかの場所の \ は、これまでどおり二重にする。元からある囲みの中は
// 触らない。error の表示はそのまま出るので通さない
// パスの並び: ドライブ名か \\ で始まり、空白・引用符・括弧・全角の句読点と括弧の手前まで。空白 1 つの後ろに、
// \ を含む続きがあれば(C:\Program Files\x のような、空白を含むパス)、そこまでを 1 つの囲みにする
// "…" で囲んだパス(コマンドの引数)は、引用符ごと囲みに入れる(Copilot CLI は囲みの両側に空白を出すので、引用符の
// 内側に囲みを置くと、写したコマンドのパスの前後に空白が入る)
const PATH_CHAR = "[^\\s`\"'<>|*?()、。「」()]";
const PATH_START = "(?:[A-Za-z]:[\\\\/]|\\\\\\\\(?=[^\\\\\\s]))";
const PATH_RUN = new RegExp(
  `"${PATH_START}[^"\`\\n]*"|(?<![A-Za-z0-9\`])${PATH_START}${PATH_CHAR}*(?: (?=${PATH_CHAR}*\\\\)${PATH_CHAR}+)*`, "g");
const doubleBackslash = (s) => s.replace(/\\(?=[!-/:-@[-`{-~])/g, "\\\\");
export function escapeMarkdown(s) {
  const outside = (text) => {
    let out = "";
    let last = 0;
    for (const m of text.matchAll(PATH_RUN)) {
      out += doubleBackslash(text.slice(last, m.index)) + "`" + m[0] + "`";
      last = m.index + m[0].length;
    }
    return out + doubleBackslash(text.slice(last));
  };
  // 元からあるコードの囲み(ctxf.py の文にある `ctxf.py index` など)は、そのまま残す
  return s.split(/(`[^`\n]*`)/).map((part, i) => (i % 2 ? part : outside(part))).join("");
}

// パスを比べられる形にする(\\?\ を外す・/ を \ に・末尾の \ を外す・小文字に)。在る場所なら実体に揃える。空なら ""
export function pathKey(p) {
  return realOrSelf(p).replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
}

// まだ無い場所も、在る所までは実体に揃えた鍵(Windows のパス)。索引のファイルは、作る前には無く、作った後には在る。
// pathKey だけだと、ジャンクション越しの作業フォルダで、作る前と後の鍵が食い違う(同じ索引にサーバーを 2 つ起こす)
export function stablePathKey(p, exists = existsSync) {
  let head = String(p ?? "");
  const tail = [];
  while (head && !exists(head)) {
    const up = win32.dirname(head);
    if (up === head) break;
    tail.unshift(win32.basename(head).toLowerCase());
    head = up;
  }
  return [pathKey(head), ...tail].join("\\");
}

function realOrSelf(p) {
  const plain = (s) => s.replace(/^\\\\\?\\UNC\\/i, "\\\\").replace(/^\\\\\?\\/, "");
  const s = plain(String(p ?? ""));
  if (!s) return "";
  try { return plain(realpathSync.native(s)); } catch { return s; }  // 無い場所は文字のまま
}

// CLI の配布物のフォルダか(npm で入れたもの・%LOCALAPPDATA%\copilot\pkg のもの、どちらにも npm-loader.js がある)
const looksLikeCliDist = (dir) => existsSync(join(dir, "npm-loader.js"));

// 拡張を動かしているのが Copilot CLI(画面に session.log を出す)か、GitHub Copilot app(info と warning を出さず、
// error だけを出す)か。違うのは拡張に渡す SDK の場所(COPILOT_SDK_PATH)で、CLI は自分の配布物の中のものを渡す。
// SDK の場所が分からなければアプリとみなす(アプリを CLI と取り違えると何も出ない。逆なら、一部の文が error の表示になるだけ)
export function runsUnderCli(env, isCliDist = looksLikeCliDist) {
  const sdk = pathKey(env.COPILOT_SDK_PATH);
  if (!sdk) return false;
  const dists = [env.COPILOT_CLI_RESOLVED_DIST_DIR, env.COPILOT_CLI_DIST_DIR].map(pathKey).filter(Boolean);
  return dists.some((d) => sdk === d || sdk.startsWith(`${d}\\`)) || isCliDist(win32.dirname(realOrSelf(env.COPILOT_SDK_PATH)));
}

// 利用者に見せる文の出し方。getSession は拡張のセッション(joinSession の戻り値)を返す関数、env は process.env。
// { say(文, level), app } を返す。
// - say はタイムライン(session.log)に出す。level の無い文は Markdown として表示されるので escapeMarkdown を通す。
//   error はそのまま出る
// - app は、GitHub Copilot app で動いているか(アプリは info と warning を表示しない。読まれないと先へ進めない文は、
//   呼ぶ側が error で出す)
// ダイアログは出さない(0.8.0 から。0.7 までは、アプリのとき、知らせをダイアログにも出していた)
export function makeNotifier(getSession, env) {
  return {
    say: (message, level) =>
      getSession().log(level ? message : escapeMarkdown(message), { ephemeral: true, ...(level ? { level } : {}) }),
    app: !runsUnderCli(env),
  };
}

// スラッシュコマンドのハンドラー。fn(ctx) は仕事の全体(失敗は onError で知らせる)。
// waits が真(GitHub Copilot app)なら、仕事が終わるまでコマンドを終えない(0.7 までと同じ。アプリは、canvas を開く
// 呼び出しを、コマンドの中から受ける形で確かめてある)。偽(Copilot CLI)なら、待たずに戻り、仕事は裏で続ける
// 知らせること(onError)も失敗したときは、黙って終える(待たない側で、拾われない reject にして拡張を落とさない)
export function commandHandler(fn, waits, onError) {
  return async (ctx) => {
    const work = Promise.resolve().then(() => fn(ctx)).catch((err) => onError(err)).catch(() => { });
    if (waits) await work;
  };
}
