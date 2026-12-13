// /context-index と /context-setup の、Copilot の SDK に依らない部分(テストできるように分けた。lib.test.mjs を
// tests/test_plugin.py が node --test で流す)。出し方(makeNotifier など)は cxxref の拡張と同じ作り。
import { existsSync, lstatSync, readdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, posix, resolve, win32 } from "node:path";

// ダイアログを出せないホストでだけ使う、引数の形(ダイアログを出せるホストでは、引数は取らずに尋ねる)
export const USAGE = "使い方: /context-index [full] [<フォルダ> ...]";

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

// 引数を空白で分ける。"…" で囲んだところは 1 つにする(空白を含むフォルダ)
export function splitArgs(arg) {
  const out = [];
  for (const m of (arg ?? "").matchAll(/"([^"]*)"|(\S+)/g)) out.push(m[1] ?? m[2]);
  return out.filter((s) => s !== "");
}

// /context-index の引数。先頭が full なら、前の索引の埋め込みを使い回さずに作り直す(残りはフォルダ)。
// full という名前のフォルダは ./full と書く
export function parseIndexArgs(arg) {
  const words = splitArgs(arg);
  const full = words.length > 0 && words[0].toLowerCase() === "full";
  return { full, folders: full ? words.slice(1) : words };
}

// 何をするか。{ action: "index", workspace, config, full } か { action: "init", workspace, folders, full } か
// { action: "choose", workspace, full } か { error }。config は設定の場所(索引か config.toml。findConfig。env は環境変数)。
// - 設定があれば(CF_CONFIG か、作業フォルダか親)、その索引を作り直す(フォルダを並べたら断る。設定を黙って書き換えない)
// - 無ければ、並べたフォルダで作業フォルダに索引を作る(設定は索引に持たせる)。並べていなければ、フォルダを選ばせる(choose)
export function planIndex(arg, cwd, env = {}) {
  const { full, folders } = parseIndexArgs(arg);
  let config;
  try {
    config = findConfig(cwd, env);
  } catch (err) {
    return { error: `${err.message}(CF_CONFIG を外すか、指す先を直してください)` };
  }
  if (config) {
    if (folders.length) {
      return {
        error: `${isStoredConfig(config) ? "索引" : "設定"}がすでにあります(${config})。フォルダを並べずに /context-index と打つと、` +
          "その設定で索引を作り直します。検索するフォルダを変えるなら、" +
          (isStoredConfig(config) ? "ターミナルで ctxf.py index --reconfigure <フォルダ> ... を実行してください"
            : "設定ファイルの [[source]] を直してください"),
      };
    }
    return { action: "index", workspace: workspaceOf(config), config, full };
  }
  if (!folders.length) return { action: "choose", workspace: resolve(cwd), full };
  const missing = folders.map((f) => resolve(cwd, f)).filter((p) => !isDir(p));
  if (missing.length) return { error: `フォルダがありません: ${missing.join(", ")}` };
  return { action: "init", workspace: resolve(cwd), folders, full };
}

// ---- 初めての /context-index で、索引に入れるフォルダを選ばせる

// 選ぶ候補から外すフォルダ。ingest.py の DEFAULT_EXCLUDED_DIRS と同じ名前(どこにあっても索引に入らない。
// そろっていることは tests/test_plugin.py で確かめる)。名前が . で始まるものも外す
export const SKIP_DIRS = new Set([
  ".git", ".svn", ".hg", ".p4", ".vs", ".vscode", ".idea", ".cf", ".index", ".cache", ".venv", "venv",
  "__pycache__", "node_modules", "build", "out", "bin", "obj", "dist", "target", "intermediate", "binaries",
  "deriveddatacache", "saved", ".gradle", "packages",
]);
export const MAX_FOLDER_CHOICES = 40;
// 選択肢の「作業フォルダ全体」(直下のファイルも入る)。選ぶと、ほかの選択は使わない
export const WHOLE_WORKSPACE = ". (作業フォルダ全体。直下のファイルも入る)";

// 作業フォルダの直下の、選ぶ候補のフォルダ。{ names, omitted }。names は名前の順で、多すぎれば先頭の
// MAX_FOLDER_CHOICES 個(omitted は、出せなかった数)。フォルダへのリンク・ジャンクションも候補にする
// (ingest.py は、リンクそのものを source の root にできる)。読めなければ { names: [], omitted: 0 }
export function folderChoices(ws) {
  let entries;
  try {
    entries = readdirSync(ws, { withFileTypes: true });
  } catch {
    return { names: [], omitted: 0 };
  }
  const all = entries
    .filter((e) => !e.name.startsWith(".") && !SKIP_DIRS.has(e.name.toLowerCase()))
    .filter((e) => e.isDirectory() || (e.isSymbolicLink() && isDir(join(ws, e.name))))
    .map((e) => e.name)
    .sort((a, b) => a.localeCompare(b));
  return { names: all.slice(0, MAX_FOLDER_CHOICES), omitted: Math.max(0, all.length - MAX_FOLDER_CHOICES) };
}

// フォルダを選ばせるダイアログの形(複数選べる)。初めは、候補のフォルダをすべて選んである(checked を渡せば、
// それだけを選んである。フォルダを変えるときの、今の選び方)。
// 出せなかったフォルダがあれば(omitted)、そう書く(Other に書き込めば足せる)。listed は、直下のフォルダのうち
// 一覧に出した数(names に、直下に無い今の source を足しているときに渡す)
export function folderSchema(names, omitted = 0, checked = null, listed = names.length) {
  const more = omitted
    ? `。名前の順で ${listed} 個まで出しています(ほかに ${omitted} 個。入れるなら Other に名前を書いてください)`
    : "";
  return {
    type: "object",
    properties: {
      folders: {
        type: "array",
        title: "検索するフォルダ",
        description: `エンジンのソース・参考にするアプリ・設計文書など。後から /context-index で変えられます${more}`,
        minItems: 1,
        items: { type: "string", enum: [...names, WHOLE_WORKSPACE] },
        default: checked ? [...checked] : [...names],
      },
    },
    required: ["folders"],
  };
}

// ダイアログの答え(content)から、index に渡すフォルダ。作業フォルダ全体を選んでいれば ["."]。
// Copilot CLI は選択肢に「Other」(書き込む欄)を足すので、候補に無い答えは、書き込まれたパス(作業フォルダの外も可)
// として後ろに足す(前後の空白・囲みの引用符・末尾の区切りを外す。無いフォルダなら init が断る)。
// 書き込まれたものが候補の名前と同じなら(大文字小文字は見ない。Windows では同じフォルダ)、候補を選んだのと同じ
// に扱い、同じフォルダを 2 度渡さない
export function pickedFolders(content, names) {
  const v = content?.folders;
  const got = (Array.isArray(v) ? v : typeof v === "string" ? [v] : []).filter((s) => typeof s === "string");
  const whole = got.includes(WHOLE_WORKSPACE);
  const clean = got.filter((s) => s !== WHOLE_WORKSPACE)
    .map((s) => s.trim().replace(/^"(.*)"$/, "$1").trim().replace(/(?<=[^:\\/])[\\/]+$/, "")).filter(Boolean);
  const key = (s) => s.toLowerCase();
  if (whole) {
    // 作業フォルダ全体を選んだら、中のフォルダは要らない。絶対パスか .. で始まるもの(作業フォルダの外を指しうる)は残す
    const seen = new Set();
    const outside = clean.filter((s) => /^([A-Za-z]:[\\/]|[\\/]|\.\.([\\/]|$))/.test(s) && !seen.has(key(s)) && seen.add(key(s)));
    return [".", ...outside];
  }
  const chosen = new Set(clean.map(key));
  const picked = names.filter((n) => chosen.has(key(n)));
  const seen = new Set(picked.map(key));
  for (const s of clean) {
    if (!seen.has(key(s))) {
      seen.add(key(s));
      picked.push(s);
    }
  }
  return picked;
}

// ctxf.py index・sources --set に渡すフォルダの並び。- で始まる名前は、オプションと読まれないように ./ を付ける
// (相対パスは作業フォルダから数えるので、同じフォルダを指す)
export const folderArgs = (folders) => folders.map((f) => (f.startsWith("-") ? `./${f}` : f));

// 利用者がダイアログで入れたモデルのフォルダを、子に渡す前に絶対パスにする。拡張の子は家のフォルダで
// 動く(cwd。neutralCwd)ので、相対パスのまま渡すと、家のフォルダから数えられてしまう。base は、そのパスを数える起点
// (セッションの作業フォルダ)。~ で始まるものは家のフォルダから数える(ctxf.py の expanduser と同じ)。空はそのまま。
// 索引に入れるフォルダ(folderArgs)は、相対のまま渡す。ctxf.py は、それを --workspace・--config の作業フォルダ
// から数える(今のフォルダは見ない)。ここで絶対にすると、作業フォルダがジャンクションのとき、ctxf.py が解決した
// 作業フォルダの外のパスに見えて、設定に相対で書かれなくなる
export function userPath(base, p, home = homedir()) {
  const s = (p ?? "").trim();
  if (!s) return s;
  if (s === "~") return resolve(home);
  if (/^~[\\/]/.test(s)) return resolve(home, s.slice(2));
  return resolve(base, s);
}


// ダイアログを出せないときの文(並べて打つ例に、候補のフォルダを使う)
export function chooseFallback(ws, names) {
  const example = names.length ? names.slice(0, 3).map((n) => (/\s/.test(n) ? `"${n}"` : n)).join(" ") : ".";
  return `まだ索引がありません(${ws} とその親に .cf が無い)。このホストでは、フォルダを選ぶダイアログを出せないので、` +
    "検索したいフォルダ(エンジンのソース、参考にするアプリ、設計文書など)を並べて打ってください。" +
    "相対パスは作業フォルダから数えます。\n" +
    `${USAGE}(例: /context-index ${example})`;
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
  const m = (out ?? "").match(/then run: (.+)$/m) ?? (out ?? "").match(/ask the user to run (.+?); after that/);
  return m ? m[1].trim() : "";
}

// ログの最後の、空でない n 行(失敗したときに添える)
export function logTail(text, n = 4) {
  return (text ?? "").split(/\r?\n/).map((s) => s.trimEnd()).filter(Boolean).slice(-n).join("\n");
}

// ctxf.py init の出力から、作った source の一覧("id: ルート" の行)を返す
export function initSources(out) {
  return [...(out ?? "").matchAll(/^\s+source (\S+): (.+)$/gm)].map((m) => `${m[1]}: ${m[2].trim()}`);
}

// できた索引が keyword だけか(埋め込みモデルが無かった)。ctxf.py index のログから見る
// ctxf.py setup のログ(model_report の行)から、埋め込みモデルがインストールされていないか。されていなければ
// { command, name, about, ask }。command は利用者が自分で取得するコマンド(フォルダが決まっているときは "")、
// name はモデルの名前、about は括弧の中(名前・ライセンス・大きさ・置き場)、ask は手元のフォルダを尋ねて
// `model use` で覚えてよいか(作業フォルダの設定の [embedding] model_dir が置き場を決めているときは、覚えても
// そちらが先に使われるので尋ねない)。されている・使わない・分からないときは null
export function modelMissing(out) {
  const text = out ?? "";
  const head = text.match(/^ {2}埋め込みモデル: インストールされていません\((.*)\)$/m);
  if (!head) return null;
  const m = text.match(/^ {4}使うには、モデルの入手先とライセンスを確かめてから、次を実行します: (.+)$/m);
  return {
    command: m ? m[1].trim() : "",
    name: head[1].split("、")[0].trim(),
    about: head[1],
    ask: !/\[embedding\] model_dir のフォルダ:/.test(head[1]),
  };
}

// ---- /context-setup の、手元に置いた埋め込みモデルのフォルダを尋ねるダイアログ(取得はしない)

// フォルダを書き込む欄の形。now は初めの値(今のモデルのフォルダ。無ければ空)
export function modelFolderSchema(now = "") {
  return {
    type: "object",
    properties: {
      folder: {
        type: "string",
        title: "モデルのフォルダ",
        description: "onnx\\model.onnx(か model.onnx)と tokenizer.json の入ったフォルダ。Hugging Face のキャッシュのフォルダ" +
          "(models--<org>--<name>)や、使う .onnx のファイルのパスでも構いません。" +
          (now ? "そのまま送っても、空にして送っても、今のモデルを使います" : "空のままで飛ばします"),
        ...(now ? { default: now } : {}),
      },
    },
  };
}

// ダイアログの文。missing は modelMissing の戻り値(モデルが入っていて、別のフォルダに替えるときは null)、
// retry は前の答えがだめだったわけ(初めは "")
export function modelFolderPrompt(missing, retry = "") {
  return "context-foundation: " + (retry ? `${retry}\n` : "") +
    (missing ? `埋め込みモデル(${missing.about})がありません。` : "使う埋め込みモデルのフォルダを、もう一度入れてください。") +
    "意味での検索(日本語や言葉での質問で、英語のコードを探すなど)に要ります。" +
    "この PC に置いてあれば、そのフォルダを入れてください。1 回読み込んで確かめてから、この PC のすべての作業フォルダで使うように" +
    "覚えます(写しも取得もしません)。" +
    (missing ? "無ければ空のまま送るか取り消すと、keyword だけの検索で続けます" : "空のまま送るか取り消すと、今のモデルのまま続けます");
}

// ダイアログの答えから、フォルダのパス(前後の空白と囲みの引用符を外す)。無ければ ""
export function pickedModelFolder(content) {
  const v = content?.folder;
  return typeof v === "string" ? v.trim().replace(/^"(.*)"$/, "$1").trim() : "";
}

// ctxf.py model use の結果(終了コードと出力)を読む。英語の result: の行と終了コードで決める。
// { state: "saved" | "warnings" | "error", notes(「注意:」の行), detail(だめだったわけ。ログの最後の行) }
export function modelUseResult(code, out) {
  const text = out ?? "";
  const notes = [...text.matchAll(/^\s*注意: (.+)$/gm)].map((m) => m[1].trim());
  const result = text.match(/^result: (.+)$/m)?.[1] ?? "";
  if (code === 0 && result.startsWith("saved")) return { state: "saved", notes, detail: "" };
  if (code === 4 && result.startsWith("not saved (warnings")) return { state: "warnings", notes, detail: "" };
  const detail = text.split(/\r?\n/).map((s) => s.trim())
    .filter((s) => s && !s.startsWith("result: ") && !s.startsWith("モデルを読み込んで確かめます")).slice(-3).join("\n");
  return { state: "error", notes, detail: detail || `終了コード ${code}` };
}

export const keywordOnly = (out) => /keyword\(BM25\)だけの索引を作ります|今回は keyword だけの索引になります/.test(out ?? "");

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

// index が 0 以外で終わったときの文(終了コードは readme-ja.md の「コマンド」・docs/copilot.md の「索引を更新する」)。
// out はログの中身、log はログのパス、setup は用意のやり直し方(既定のコマンド)、index は索引のファイル(indexFile)
export function failureMessage(code, out, log, setup, index = ".cf\\index.db") {
  const tail = logTail(out);
  const more = tail ? `\n${tail}` : "";
  switch (code) {
    case 1:
      return `索引を置き換えられませんでした(この索引で検索しているプログラムが開いている)。できあがった索引は ${index}.new に` +
        `残したので、少し待ってからもう一度 /context-index を打つと、そこから使い回します。ログ: ${log}${more}`;
    case 2:
      return `索引を作れませんでした(設定の誤り・フォルダが無い・入るファイルが無い・モデルを読めないなど)。前の索引はそのまま使えます。ログ: ${log}${more}`;
    case 4: {
      const cmd = repairCommand(out) || setup;
      // 隣の .venv(リポジトリを取得した人)を直すのは setup.bat などで、/context-setup では直らない
      const how = usesLocalVenv(cmd)
        ? "ターミナルで次を実行してから、もう一度 /context-index を打ってください"
        : "/context-setup を打つか、ターミナルで次を実行して用意をしてから、もう一度 /context-index を打ってください";
      return "この PC の用意(setup)が済んでいないか、古くなっているので、索引を作りませんでした。" + how +
        `(PyPI から約 200 MB のパッケージを取得し、数分かかります):\n${cmd}`;
    }
    case 5:
      return "埋め込みの計算が途中で誤りになり、索引づくりが止まりました。計算した分は残してあるので、もう一度 /context-index を" +
        `打つと、続きから計算します(「すべて作り直す」を選ぶと、初めから計算します)。前の索引はそのまま使えます。ログ: ${log}${more}`;
    case 130:
      return `索引づくりが止められました。次の /context-index は、計算済みの埋め込みを使い回して続きから計算します。ログ: ${log}`;
    default:
      return `索引づくりに失敗しました(終了コード ${code})。ログ: ${log}${more}`;
  }
}

// 直すコマンドが、隣の .venv(リポジトリを取得した人)向けか(ctxf.py の repair_command の形)
const usesLocalVenv = (cmd) => /setup\.bat|-m venv --clear \.venv/.test(cmd ?? "");

// ---- /context-index(引数は取らず、ダイアログで尋ねてから ctxf.py sources・index を動かす)

// 1 行の JSON(出力の最後の行)を読む。読めなければ null
function lastJson(out) {
  const line = (out ?? "").trim().split(/\r?\n/).pop() ?? "";
  try {
    const v = JSON.parse(line);
    return v && typeof v === "object" ? v : null;
  } catch {
    return null;
  }
}

// ctxf.py sources --json の出力(検索するフォルダ・索引・埋め込みの今の状態)を読む。読めなければ null
export function indexState(out) {
  const v = lastJson(out);
  return v && typeof v.workspace === "string" && Array.isArray(v.sources) ? v : null;
}

// ctxf.py sources --set … --json の出力(残す・足す・外す source)を読む。読めなければ null
export function sourcesPlan(out) {
  const v = lastJson(out);
  return v && typeof v.result === "string" && [v.keep, v.add, v.remove].every(Array.isArray) ? v : null;
}

// 一覧から 1 つ選ばせる。ask(retry) はダイアログを出して、その答え({ action, content })を返す。pick(content) は
// 答えを読む(読めなければ null)。読めない答え(選択肢に無い、書き込まれた文)は、黙って初めの値にせず、
// retryText を添えて尋ね直す(tries 回まで)。返すのは読めた答えか、null(取り消した・尋ね直しても読めなかった・
// 尋ね直しのダイアログを出せなくなった)。始めのダイアログを出せなければ、投げる(呼ぶ側が、尋ねない形に替える)
export async function askOneOf(ask, pick, retryText, tries = 3) {
  let retry = "";
  for (let i = 0; i < tries; i++) {
    let r;
    try {
      r = await ask(retry);
    } catch (err) {
      if (i === 0) throw err;
      return null;
    }
    if (r?.action !== "accept") return null;
    const v = pick(r.content);
    if (v !== null) return v;
    retry = retryText;
  }
  return null;
}

const indexHead = (n, total) => (total > 1 ? `context-foundation の索引(${n}/${total}): ` : "context-foundation の索引: ");

// 埋め込みの計算先の呼び名。provider は onnxruntime の実行先の名前(GPU で計算しないときは "")
export const computeName = (provider) => (provider === "DmlExecutionProvider" ? "GPU(DirectML)"
  : provider === "CUDAExecutionProvider" ? "GPU(CUDA)" : provider ? `GPU(${provider})` : "CPU");

// 検索の種類と埋め込みの計算先を言う行(確かめの文と、今の状態の文に入れる)。state は indexState の戻り値
export function embeddingLines(state, platform = process.platform) {
  const e = state?.embedding;
  if (!e) return [];
  const m = e.model ?? {};
  if (!e.enabled || m.state === "off") return ["- 検索: keyword だけ(作業フォルダの設定で、埋め込みを切っています)"];
  if (m.state === "missing") {
    return [`- 検索: keyword だけ(埋め込みモデル ${m.name} がありません。意味での検索を使うなら、先に /context-setup で` +
      "モデルのフォルダを入れてください)"];
  }
  if (m.state !== "installed") return [`- 埋め込みモデル: 分かりません(${m.error ?? "状態を読めません"})`];
  const cpuHint = !e.provider && e.device !== "cpu" && platform === "win32" ? "(GPU で計算するなら、/context-setup で GPU を選びます)" : "";
  return [`- 検索: 意味と keyword(埋め込みモデル ${m.name})`, `- 埋め込みの計算: ${computeName(e.provider)}${cpuHint}`];
}

// 今の索引でしていること(選択肢。ダイアログの答えは、この文がそのまま返る)
export const INDEX_UPDATE = "更新する(変わったファイルの分だけ計算する)";
export const INDEX_BUILD = "索引を作る";
export const INDEX_FOLDERS = "検索するフォルダを変える";
export const INDEX_FULL = "すべて作り直す(埋め込みを計算し直す。時間がかかる)";
export const INDEX_CANCEL = "やめる";
export const MENU_RETRY = "前の答えを読めませんでした。一覧から選んでください。";

// 設定があるときの選択肢。索引がまだ無い・読めないときは、更新とすべて作り直すの代わりに「索引を作る」
export const indexMenuChoices = (state) => (state?.index && !state.index.error
  ? [INDEX_UPDATE, INDEX_FOLDERS, INDEX_FULL, INDEX_CANCEL] : [INDEX_BUILD, INDEX_FOLDERS, INDEX_CANCEL]);

export function menuSchema(choices) {
  return {
    type: "object",
    properties: { action: { type: "string", title: "すること", enum: choices, default: choices[0] } },
    required: ["action"],
  };
}

// 答えが選択肢のどれか。選択肢に無い答え(Other に書き込まれたもの)は null(呼ぶ側が、尋ね直す)
export function pickedAction(content, choices) {
  const v = typeof content?.action === "string" ? content.action.trim() : "";
  return choices.includes(v) ? v : null;
}

// フォルダの見せ方(. は作業フォルダ全体)
const showRoot = (root) => (root === "." ? "作業フォルダ全体" : root);
const listRoots = (items) => items.map((s) => showRoot(s.root)).join("、");

// 今の検索するフォルダを 1 行で。ほかの source の中にある source(ジャンクションなど)は、数だけを言う
export function sourcesLine(sources) {
  const top = sources.filter((s) => !s.inside);
  const nested = sources.length - top.length;
  return top.map((s) => showRoot(s.root) + (s.exists === false ? "(フォルダがありません)" : "")).join("、") +
    (nested ? `(ほかに、その中の ${nested} 個)` : "");
}

const count = (v) => Number(v ?? 0).toLocaleString("en-US");

// 設定があるときの、今の状態と「何をしますか」の文。retry は、前の答えを読めなかったときに添える文
export function indexMenuText(state, retry = "", platform = process.platform) {
  const ix = state.index;
  const now = state.embedding?.model;
  const usable = now?.state === "installed" && state.embedding?.enabled;
  // 索引の埋め込みが今のモデルと違うとき(keyword だけのときも)は、更新で、すべての passage を埋め込み直す
  const reembed = ix && !ix.error && usable && ix.model !== now.name
    ? (ix.model ? `。今のモデルは ${now.name} なので、更新すると、すべて埋め込み直します` : "。更新すると、意味での検索のための埋め込みを計算します")
    // モデルが無く、前の索引に埋め込みがあるとき: 索引づくりは、keyword だけの索引に置き換えずに止まる
    : ix && !ix.error && ix.model && now?.state === "missing"
      ? "。埋め込みモデルが無いので、更新は止まります(前の索引の埋め込みを捨てないため。先に /context-setup でモデルのフォルダを入れてください)"
      : "";
  const lines = [
    indexHead(1, 1) + (retry ? `${retry}\n` : "") +
      (!ix ? `設定はありますが、索引がまだありません(${state.workspace})。`
        : ix.error ? `この作業フォルダの索引を読めません(${state.workspace}。${ix.error})。作り直すと直ります。`
          : `この作業フォルダには索引があります(${state.workspace})。`),
    `- 検索するフォルダ: ${sourcesLine(state.sources)}`,
    ...(ix && !ix.error
      ? [`- 索引: ${String(ix.created_at ?? "").slice(0, 16).replace("T", " ")} に作成、${count(ix.files)} ファイル、${count(ix.passages)} passage` +
        (ix.model ? `、埋め込みモデル ${ix.model}` : "、keyword だけ") + reembed]
      : []),
    ...embeddingLines(state, platform),
    "何をしますか。取り消すと、何もしません(モデル(LLM)は呼びません)",
  ];
  return lines.join("\n");
}

// フォルダを選ぶ段の文。change は、今の選び方を変えるとき。missing は、無くなっていて選んでいない今のフォルダ
export function folderPrompt(n, total, ws, change = false, missing = []) {
  return indexHead(n, total) + (change
    ? `検索するフォルダを選び直してください(${ws})。今のフォルダに、チェックが付いています。` +
      (missing.length ? `無くなったフォルダ(${missing.map(showRoot).join("、")})は、選んでいません(このまま進むと、設定から外します)。` : "")
    : `まだ索引がありません。索引に入れるフォルダを選んでください(${ws})。`) +
    "一覧に無いフォルダは、Other にパスを書くと足せます(作業フォルダの外も可)。取り消すと、何もしません";
}

// フォルダを変えるときの、一覧に足す候補(直下に無い今の source)と、初めに選んでおくもの。
// names は直下のフォルダ(folderChoices)、sources は今の source(indexState の sources)。{ extra, checked, missing }
// - ほかの source の中にある source は出さない(親を選べば残り、選ばなければ外れる)
// - 作業フォルダ全体(.)が source なら、「作業フォルダ全体」を選んでおく。その外の source は、候補に足して選んでおく
// - フォルダが無くなった source は、選ばない(選ぶと、書き直しが「フォルダがありません」で止まる)。missing に返す
export function folderDefaults(names, sources) {
  const key = (s) => String(s).replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
  const byKey = new Map(names.map((n) => [key(n), n]));
  const extra = [];
  const checked = [];
  const missing = [];
  for (const s of sources) {
    if (s.inside) continue;
    if (s.exists === false) {
      missing.push(s.root);
      continue;
    }
    if (s.root === ".") {
      checked.push(WHOLE_WORKSPACE);
      continue;
    }
    const name = byKey.get(key(s.root));
    if (name) checked.push(name);
    else {
      extra.push(s.root);
      checked.push(s.root);
    }
  }
  return { extra, checked, missing };
}

export const INDEX_YES = "はい、索引を作る";
export const INDEX_NO = "やめる";

// 初めての索引の、まとめて確かめる文。folders は index に渡すフォルダ(. は作業フォルダ全体)
export function indexConfirmText(n, total, ws, folders, state, platform = process.platform) {
  return indexHead(n, total) + "次の内容で索引を作ります。よければ「" + INDEX_YES + "」を選んでください。\n" +
    `- 検索するフォルダ: ${folders.map(showRoot).join("、")}\n` +
    `- 設定と索引の置き場: ${join(ws, ".cf")}(索引には、ソースの本文の写しが入ります。git には入りません)\n` +
    embeddingLines(state, platform).map((l) => `${l}\n`).join("") +
    "- かかる時間: 大きなコードでは数十分(約 8,000 ファイルで 30 分ほど)\n" +
    "モデル(LLM)は呼びません";
}

export const CHANGE_YES = "はい、替えて索引を作り直す";

// フォルダを変えるときの、確かめの文。plan は sourcesPlan の戻り値(書く前の --dry-run のもの)
export function changeConfirmText(n, total, plan) {
  return indexHead(n, total) + "検索するフォルダを、次のように替えます。よければ「" + CHANGE_YES + "」を選んでください。\n" +
    (plan.add.length ? `- 足す: ${listRoots(plan.add)}\n` : "") +
    (plan.remove.length ? `- 外す: ${listRoots(plan.remove)}\n` : "") +
    (plan.keep.length ? `- そのまま: ${listRoots(plan.keep)}\n` : "") +
    (isStoredConfig(plan.config)
      ? `索引(${plan.config})に持たせた設定の検索するフォルダだけを替えます(除外などの、ほかの設定は変えません)。`
      : `設定(${plan.config})の [[source]] だけを書き直し、前の設定は ${backupName(plan)} に残します(除外などの、ほかの設定は` +
        "変えません)。") +
    "続けて索引を作り直します(変わっていないファイルの埋め込みは使い回します)";
}

// 前の設定の控えの名前(設定ファイルの名前に .bak。パスの区切りは、Windows の形も読む)
const backupName = (plan) => String(plan.backup || "config.toml.bak").split(/[\\/]/).pop();

// フォルダを替えた後の知らせ。plan は sourcesPlan の戻り値(書いた後のもの)。何も変わっていなければ ""。
// pending は、索引づくりと一緒に替える(まだ替えていない)とき
export function changedText(plan, pending = false) {
  if (!plan.add.length && !plan.remove.length) return "";
  return `検索するフォルダを${pending ? "替えます" : "替えました"}(` +
    [plan.add.length ? `${pending ? "足す" : "足した"}: ${listRoots(plan.add)}` : "",
      plan.remove.length ? `${pending ? "外す" : "外した"}: ${listRoots(plan.remove)}` : ""]
      .filter(Boolean).join("、") + (plan.backup ? `。前の設定: ${plan.backup}` : "") + ")。\n";
}

// ctxf.py index のログから、埋め込みをどこで計算したか(終わりの知らせに添える)。埋め込みの行が無ければ ""
export function embedNote(out) {
  const text = out ?? "";
  const m = text.match(/^埋め込み: ([\d,]+) passage を計算、([\d,]+) passage を使い回し.*、(?:GPU\(([^)]+)\)(、途中から CPU)?|CPU、\d+ プロセス)\)\s*$/m);
  if (!m) return "";
  if (m[1] === "0") return m[2] === "0" ? "" : "埋め込みは、すべて前の索引から使い回しました。";
  // GPU を選んでいても、始められなければ CPU に替えて続ける(indexer の注意の行)
  const fellBack = /^注意: GPU\(.*\)で埋め込みを始められないので、CPU で計算します/m.test(text);
  // GPU の実行が途中で誤りになり、やり直しても通らなければ、残りを CPU で計算する(埋め込みの行の終わりに出る)
  const midway = m[4] ? "GPU での計算が途中で誤りになったので、残りは CPU で計算しました(わけはログ)。" : "";
  return `埋め込みは ${computeName(m[3] ?? "")} で計算しました(${m[1]} passage。${m[2]} passage は使い回し)。` +
    (fellBack ? "GPU では始められなかったので、CPU に替えました(わけはログ)。" : "") + midway;
}

// ---- /context-setup(この PC の用意。引数は取らず、ダイアログで順に尋ねてから ctxf.py setup を動かす)

// 埋め込みの計算の選択肢(ダイアログの答えは、この文がそのまま返る)
export const GPU_CHOICE = "GPU(DirectML。DirectX 12 に対応した GPU)";
export const CPU_CHOICE = "CPU";

// ctxf.py setup --status の出力(1 行の JSON)を読む。読めなければ null
export function setupStatus(out) {
  const line = (out ?? "").trim().split(/\r?\n/).pop() ?? "";
  try {
    const v = JSON.parse(line);
    return v && typeof v === "object" && typeof v.ready === "boolean" ? v : null;
  } catch {
    return null;
  }
}

// モデルのフォルダを尋ねてよいか。作業フォルダの設定の [embedding] model_dir が置き場を決めているとき
// (覚えても、そちらが先に使われる)と、設定で埋め込みを切っているときは尋ねない
export const modelAskable = (m) => !m || (m.state !== "off" && !(m.own_folder && m.dir_source !== "user"));

// 入れたモデルのフォルダを使わなかったわけ(設定が置き場を決めている・埋め込みを切っている)。使えるなら ""
export function modelNotUsedReason(m) {
  if (modelAskable(m)) return "";
  return m.state === "off" ? "作業フォルダの設定で、埋め込みを切っているため"
    : `作業フォルダの設定の [embedding] model_dir${m.folder ? `(${m.folder})` : " "}が置き場を決めていて、そちらが先に使われるため`;
}

// 尋ねる段の並び: accel(GPU か CPU か。Windows だけ)、model(モデルのフォルダ)、confirm(まとめて確かめる)。
// 状態を読めなかったとき(null)は、GPU を選べるかを、この OS で決める
export function setupSteps(status, platform = process.platform) {
  const gpu = status ? status.gpu_supported : platform === "win32";
  return [...(gpu ? ["accel"] : []), ...(modelAskable(status?.model) ? ["model"] : []), "confirm"];
}

const stepHead = (n, total) => `context-foundation の用意(${n}/${total}): `;

// retry は、前の答えを読めなかったときに添える文(初めは "")
export function accelPrompt(n, total, status, retry = "") {
  return stepHead(n, total) + (retry ? `${retry}\n` : "") + "索引づくりで、埋め込み(意味での検索に使う数値)をどこで計算するかを選んでください。" +
    "GPU を選ぶと、onnxruntime の代わりに onnxruntime-directml を入れます。DirectML を使えない PC では、入れても CPU で" +
    "計算します。" + (status?.ready ? `今は ${status.gpu ? "GPU" : "CPU"} です(変えると、onnxruntime を入れ直します)。` : "") +
    "取り消すと、用意をやめます";
}

export function accelSchema(status) {
  return {
    type: "object",
    properties: {
      accel: {
        type: "string",
        title: "埋め込みの計算",
        enum: [GPU_CHOICE, CPU_CHOICE],
        default: status?.gpu ? GPU_CHOICE : CPU_CHOICE,
      },
    },
    required: ["accel"],
  };
}

// ダイアログの答えから、GPU を使うか。選択肢に無い答え(Other に書き込まれたもの)は、GPU・CPU の言葉で読む。
// 読めなければ null(呼ぶ側が、尋ね直す)
export function pickedAccel(content) {
  const v = typeof content?.accel === "string" ? content.accel.trim() : "";
  if (v === GPU_CHOICE) return true;
  if (v === CPU_CHOICE) return false;
  if (/gpu|directml/i.test(v)) return true;
  if (/cpu/i.test(v)) return false;
  return null;
}

export const ACCEL_RETRY = "前の答えを読めませんでした。GPU か CPU を選んでください。";

// GPU か CPU かを尋ねる(askOneOf)。返すのは true(GPU)・false(CPU)か、null(取り消した・尋ね直しても
// 読めなかった・尋ね直しのダイアログを出せなくなった)。始めのダイアログを出せなければ投げる(呼ぶ側が、尋ねずに用意する)
export const askAccel = (ask, tries = 3) => askOneOf(ask, pickedAccel, ACCEL_RETRY, tries);

// 今のモデルのフォルダ(入っているときだけ)。モデルのフォルダの欄の初めの値にする
export const currentModelFolder = (status) => (status?.model?.state === "installed" ? status.model.folder ?? "" : "");

export function modelStepPrompt(n, total, status) {
  const m = status?.model;
  if (m?.state === "installed") {
    return stepHead(n, total) + `埋め込みモデル(${m.name})は入っています(${m.folder})。このまま使うなら、そのまま送って` +
      "ください。別のフォルダのモデルを使うなら、そのフォルダを入れてください(用意のあとで 1 回読み込んで確かめてから" +
      "覚えます)。欄を空にして送っても、今のモデルのままです" +
      // model forget が外すのは、model use で覚えたフォルダだけ(取得して既定の置き場にあるモデルには効かない)
      (m.dir_source === "user" ? "(覚えたフォルダを外すときは、ターミナルで ctxf.py model forget を実行します)" : "") +
      "。取り消すと、用意をやめます";
  }
  // 仮想環境が無いうちは、モデルの状態を読めない(model が無い)。そのときは、既定のモデルの名前を出す
  const about = m?.name ? `${m.name}、ライセンス ${m.license || "不明"}${m.size_mb ? `、約 ${m.size_mb} MB` : ""}`
    : status?.default_model ? `既定は ${status.default_model}。入手先 https://huggingface.co/${status.default_model}` : "";
  return stepHead(n, total) + `埋め込みモデル${about ? `(${about})` : ""}のフォルダを入れてください。意味での検索` +
    "(日本語や言葉での質問で、英語のコードを探すなど)に要ります。この PC に置いてあれば、そのフォルダを入れると、" +
    "用意のあとで 1 回読み込んで確かめてから、この PC のすべての作業フォルダで使うように覚えます(写しも取得も" +
    "しません)。無ければ空のまま送ると、keyword だけの検索で続けます。取り消すと、用意をやめます";
}

// モデルの段の答え: { kind: "keep" }(今のまま)、{ kind: "none" }(入れない)、{ kind: "use", folder }
export function modelChoice(folder, status) {
  const now = currentModelFolder(status);
  if (now && (!folder || pathKey(folder) === pathKey(now))) return { kind: "keep" };
  return folder ? { kind: "use", folder } : { kind: "none" };
}

// はい・いいえを、日本語の選択肢で尋ねる形(session.ui.confirm は、ホストが英語の Yes・No を出す)。
// 初めは yes を選んである
export function choiceSchema(yes, no) {
  return {
    type: "object",
    properties: { answer: { type: "string", title: "答え", enum: [yes, no], default: yes } },
    required: ["answer"],
  };
}

// 答えが yes か。選択肢に無い答え(Other に書き込まれたもの)は、yes とみなさない
export const pickedYes = (content, yes) => typeof content?.answer === "string" && content.answer.trim() === yes;

export const SETUP_YES = "はい、この内容で用意する";
export const SETUP_NO = "やめる";
// 用意の終わりに、続けて索引を作るかを尋ねるときの選択肢
export const AFTER_SETUP_YES = "索引を作る";
export const AFTER_SETUP_NO = "後でする";

// ctxf.py setup に渡す指定。gpu が null(尋ねていない)なら、前の setup の選び方を引き継ぐ
export const setupArgs = (plan) => (plan?.gpu === true ? ["--gpu"] : plan?.gpu === false ? ["--cpu"] : []);

// 用意で入れるもの。status は尋ねる前に読んだ状態(読めなかった・尋ねなかったときは null)、plan は答え(無ければ null)
export function setupWhat(plan, status) {
  const gpu = plan?.gpu ?? Boolean(status?.gpu);
  const changed = Boolean(status?.ready) && plan?.gpu != null && plan.gpu !== Boolean(status?.gpu);
  return !status ? "Python のパッケージ(初めは PyPI から約 200 MB。済んでいれば確かめるだけです)"
    : !status.ready ? "Python のパッケージ(PyPI から約 200 MB。初めは数分かかります)"
      : changed ? `onnxruntime を${gpu ? " GPU 用(onnxruntime-directml)" : " CPU 用"}に入れ直します(PyPI から取得します)`
        : "済んでいるので、確かめるだけです";
}

// 用意を始めたときの知らせ(確かめの段で出した「入れるもの」と同じことを言う)
export function setupStartText(plan, status, home) {
  return `用意(setup)を始めました。入れるもの: ${setupWhat(plan, status)}。置き場: ${home}(埋め込みモデルは取得しません)。`;
}

// 用意の後、モデルのフォルダを覚えたときに、今の索引について添える文。索引づくりは、索引の埋め込みが今のモデルと
// 違うとき(keyword だけのときも)だけ、すべて埋め込み直す(indexer の _previous_vectors)。ふつうは、すべて作り直す
// (index --full)のは要らない。違いは、モデルの名前・版・ONNX の大きさなどで見分ける(中身は比べない)ので、
// 名前も大きさも同じ別の重みに替えたときだけ、すべて作り直すのが要る
export const REINDEX_AFTER_MODEL = "今の索引が keyword だけか、別のモデルの埋め込みなら、/context-index で「更新する」を選ぶと、" +
  "このモデルで埋め込み直します(同じモデルの索引なら、変わった分だけです。名前も大きさも同じ別の重みに替えたときだけ、" +
  "「すべて作り直す」を選びます)。\n";

// 最後に、まとめて確かめる文
export function setupConfirmText(n, total, plan, status, home) {
  const gpu = plan.gpu ?? Boolean(status?.gpu);
  const what = setupWhat(plan, status);
  const m = plan.model;
  const s = status?.model;
  const model = !m
    ? (s?.state === "off" ? "使いません(作業フォルダの設定で、埋め込みを切っています)"
      : s?.own_folder ? `作業フォルダの設定の model_dir のフォルダ(${s.folder})`
        : s?.state === "installed" ? `今のまま(${s.folder})` : "用意のあとで、有無を知らせます")
    : m.kind === "keep" ? `今のまま(${status?.model?.folder ?? ""})`
      : m.kind === "use" ? `${m.folder}(用意のあとで、読み込んで確かめてから覚えます)`
        : "使いません(keyword だけの検索。後から /context-setup で入れられます)";
  return stepHead(n, total) + "次の内容で用意します。よければ「" + SETUP_YES + "」を選んでください。\n" +
    `- 入れるもの: ${what}\n` +
    (home ? `- 置き場: ${home}\n` : "") +
    `- 埋め込みの計算: ${gpu ? "GPU(DirectML)" : "CPU"}\n` +
    `- 埋め込みモデル: ${model}\n` +
    "埋め込みモデルは取得しません。モデル(LLM)は呼びません";
}
// ctxf.py の data_home と同じ、利用者ごとの置き場(CF_HOME。無ければ %LOCALAPPDATA%\context-foundation など)
export function dataHome(env, platform = process.platform, home = homedir()) {
  if (env.CF_HOME) return env.CF_HOME;
  if (platform === "win32" && env.LOCALAPPDATA) return join(env.LOCALAPPDATA, "context-foundation");
  return join(env.XDG_DATA_HOME || join(home, ".local", "share"), "context-foundation");
}

// プラグインの隣に .venv があるか(リポジトリを取得して register-copilot.bat で登録した人)。入口はその .venv を
// 先に使うので、ctxf.py setup が利用者ごとの置き場に作っても使われない(直すのは setup.bat)
export const hasLocalVenv = (plugin) => existsSync(join(plugin, ".venv"));

// ctxf.py setup のログから、今の段階を返す。読めなければ { phase: "start" }
//   "venv"      仮想環境を作っている
//   "packages"  Python のパッケージを入れている
//   "packaged"  パッケージが入った(すでに入っていた)
//   "done"      用意ができた
export function parseSetupProgress(text) {
  let snap = { phase: "start" };
  for (const line of (text ?? "").split(/\r?\n/)) {
    if (/仮想環境を作(?:ります|り直します)/.test(line)) snap = { phase: "venv" };
    else if (/Python のパッケージを PyPI から入れます/.test(line)) snap = { phase: "packages" };
    else if (/^\s*Python のパッケージ: /.test(line)) snap = { phase: "packaged" };
    else if (/^用意ができました/.test(line)) snap = { phase: "done" };
  }
  return snap;
}

// ctxf.py setup のログの、利用者ごとの置き場("利用者ごとの置き場: …" の行)。無ければ ""
export const setupRuntimeFolder = (out) => ((out ?? "").match(/^\s*利用者ごとの置き場: (.+)$/m)?.[1] ?? "").trim();

// 用意の進み具合を画面に出すか決める(progressNote と同じ考え方)。出すのは、段階が変わったときと、
// 同じ段階が 1 分以上続いているとき(1 分ごと)。{ note(出さなければ ""), state(次の prev) }
export function setupProgressNote(prev, snap, now, elapsedSec) {
  const quiet = { note: "", state: prev };
  if (snap.phase === "done") return quiet;  // できたことは、終わりの知らせで出す
  const changed = prev.phase !== snap.phase;
  if (!changed && now - prev.at < 60000) return quiet;
  const state = { phase: snap.phase, at: now };
  if (snap.phase === "start" && changed) return { note: "", state };  // 始めてすぐは出さない
  // [何をしているか, 括弧に添えること]
  const what = {
    start: ["準備しています", ""],
    venv: ["仮想環境を作っています", ""],
    packages: ["Python のパッケージを PyPI から入れています", "初めては約 200 MB"],
    packaged: ["Python のパッケージが入りました", ""],
  }[snap.phase];
  if (what === undefined) return quiet;
  const [label, detail] = what;
  return { note: `context-foundation: ${label}(${detail ? `${detail}、` : ""}${elapsedSec} 秒)`, state };
}

// setup が 0 以外で終わったときの文(終了コードは ctxf.py の setup)。out はログの中身、log はログのパス
export function setupFailureMessage(code, out, log) {
  const tail = logTail(out, 6);
  const more = tail ? `\n${tail}` : "";
  switch (code) {
    case 2:
      return `用意を始められませんでした(この Python では用意できないか、指定が合わない)。ログ: ${log}${more}`;
    case 3:
      return `別の用意(setup)が動いています。終わってから、もう一度 /context-setup を打ってください。ログ: ${log}${more}`;
    default:
      return `用意に失敗しました(終了コード ${code})。わけはログの最後の行です。直してから、もう一度 /context-setup を打つと、` +
        `済んだところは飛ばして続けます。ログ: ${log}${more}`;
  }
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
// (1.0.122 で確かめた)。まだ無ければ null(起点が来るまでは、待ちを打ち切らない)
export function autoAnchor(events) {
  let message = null;
  for (const e of events ?? []) {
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

// "2026-12-07T10:00:00+0900"(Python の %z)を ms に。読めなければ null
export function autoStartedAt(s) {
  const t = Date.parse(String(s ?? "").replace(/([+-]\d\d)(\d\d)$/, "$1:$2"));
  return Number.isFinite(t) ? t : null;
}

const endPeriod = (s) => {
  const t = String(s ?? "").trim();
  return !t || /[。.]$/.test(t) ? t : `${t}。`;
};

// 1 回分の見回り。prev は前に返した state(初めは {})。input は
//   { st: auto-index.json の中身か null, mtime: その更新時刻(ms。無ければ 0), now,
//     since: 待ちの起点(autoAnchor。まだ無ければ Infinity: 打ち切らず、走っている更新だけを拾う),
//     alive: pid を受け取り、生きていれば true・いなければ false・分からなければ null を返す関数,
//     log: auto-index.log の中身(更新中のときだけ要る), logPath }
// { notes: [{ text, level }](level は "" か "warning"), state, stop(見回りをやめるか) } を返す。
// 出すのは: 書き直しが始まったとき・その進み具合(/context-index と同じ間隔)・終わったとき(確かめだけで
// 済んだときも、その 1 行)。走っていない古い様子と、終わってから時間のたった様子は、出さない
export function autoIndexStep(prev, input) {
  const { st, mtime = 0, now, since, alive, log = "", logPath = "" } = input;
  const seen = Boolean(prev.seen);
  const notes = [];
  const wait = (state = prev) => ({ notes, state, stop: !state.seen && now - since > AUTO_WAIT_MS });
  if (st?.state === "running") {
    const live = typeof st.pid === "number" ? alive(st.pid) : null;
    if (live === false) {
      if (!seen) return wait();          // 前に止まった更新の跡。このセッションのものではない
      notes.push({
        text: "context-foundation: 索引の自動の更新が、終わる前に止まりました(前の索引のままです)。" +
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
  if (st?.state === "done" && (seen || mtime >= since - AUTO_FRESH_MS)) {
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
export const searchCanvasDeclaration = () => ({
  id: SEARCH_CANVAS_ID,
  displayName: "コード検索",
  description: `Code search panel that the user opens with /${FIND_COMMAND}.`,
  inputSchema: { type: "object", properties: { q: { type: "string", description: "Initial search text" } } },
});

// canvas「コード検索の設定」(0.7.3 から)。検索の画面と同じページの、設定の表示(#view=settings)を開く。
// 索引の状況・検索するフォルダ・埋め込みモデルと、索引の書き直しの進み具合を見る。actions は宣言しない
// (actions はエージェントが呼べる。索引づくりや用意を、エージェントが始められる形にしない)
export const SETTINGS_CANVAS_ID = "context-settings";
export const settingsCanvasDeclaration = () => ({
  id: SETTINGS_CANVAS_ID,
  displayName: "コード検索の設定",
  description: "Read-only panel showing the code search index, its folders, model and update progress.",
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

// canvas のインスタンスの id。質問が無ければ同じ id(開いているパネルを前に出す)。質問があれば新しい id
// (同じ id で開き直すと、ホストは前のパネルを前に出すだけで、新しい質問を渡さないことがある)
export const searchInstanceId = (query, now = Date.now()) => (query ? `${SEARCH_CANVAS_ID}-${now}` : SEARCH_CANVAS_ID);

// /context-find の引数を読む。先頭の --browser で、canvas を使わずブラウザーで開く。残りが最初の質問
export function findArgs(args) {
  const text = (args ?? "").trim();
  const m = /^--browser(?:\s+|$)/.exec(text);
  return m ? { browser: true, query: text.slice(m[0].length).trim() } : { browser: false, query: text };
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

// 画面の URL に、最初の質問を fragment で付ける(fragment はサーバーに送られない。URL の query には入れない)。
// 形の違う URL の誤りの文には、URL を入れない(合言葉を知らせに出さない)
export function searchUrl(url, query = "", view = "") {
  if (!UI_URL.test(url ?? "")) throw new Error("検索の画面の URL の形が違います");
  const q = (query ?? "").trim();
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

// ctxf.py ui が用意の前に終わったときの文。code は終了コード、out は標準出力、log はログのパス、setup は用意のコマンド
export function searchFailureMessage(code, out, log, setup) {
  if (code === 4) {
    const cmd = repairCommand(out) || setup;
    const how = usesLocalVenv(cmd)
      ? `ターミナルで次を実行してから、もう一度 /${FIND_COMMAND} を打ってください`
      : `/context-setup を打つか、ターミナルで次を実行して用意をしてから、もう一度 /${FIND_COMMAND} を打ってください`;
    return `この PC の用意(setup)が済んでいないか、古くなっているので、検索の画面を開けませんでした。${how}:\n${cmd}`;
  }
  if (code === 3) return "この作業フォルダには、まだ索引がありません。/context-index を打つと作れます";
  const tail = hideToken(logTail(out));
  return `検索の画面のサーバーを起動できませんでした(終了コード ${code})。ログ: ${log}${tail ? `\n${tail}` : ""}`;
}

// 検索の画面のサーバー(ctxf.py ui)を、設定(索引)ごとに 1 つだけ動かす。起こし方と止め方は渡す(テストで差し替える)。
//   start(config) → 子のプロセス(stdout が読める。exitCode・signalCode・pid を持つ)。起こせなければ投げてよい
//   killTree(child) → 子をそのプロセスごと止める
//   texts: { timeout(config), exit(code, out, config), error(err) } 利用者に見せる文
// ensure(config) は、用意ができた { url, port, pid } の Promise。動いていれば同じものを返す(使い回す)。
// 用意の前に終わった・打ち切った・起こせなかったときは、texts の文の Error で断る(そのときは子を止める)。
// stopAll() は、動いているものをすべて止める(拡張が終わるとき)
export function uiServerPool({ start, killTree, texts, readyMs = SEARCH_READY_MS, timers = { setTimeout, clearTimeout } }) {
  const servers = new Map();
  const alive = (e) => Boolean(e && !e.closed && e.child.exitCode === null && e.child.signalCode === null);
  const forget = (config, entry) => {
    if (servers.get(config) === entry) servers.delete(config);
  };

  function ensure(config) {
    const have = servers.get(config);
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
          forget(config, entry);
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
        forget(config, entry);
        finish(new Error(texts.exit(code, out, config)));
      });
    });
    entry.ready.catch(() => { });
    servers.set(config, entry);
    return entry.ready;
  }

  function stopAll() {
    for (const [config, entry] of [...servers]) {
      forget(config, entry);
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
// SDK の場所が分からなければアプリとみなす(アプリを CLI と取り違えると何も出ない。逆ならダイアログが余分に出るだけ)
export function runsUnderCli(env, isCliDist = looksLikeCliDist) {
  const sdk = pathKey(env.COPILOT_SDK_PATH);
  if (!sdk) return false;
  const dists = [env.COPILOT_CLI_RESOLVED_DIST_DIR, env.COPILOT_CLI_DIST_DIR].map(pathKey).filter(Boolean);
  return dists.some((d) => sdk === d || sdk.startsWith(`${d}\\`)) || isCliDist(win32.dirname(realOrSelf(env.COPILOT_SDK_PATH)));
}

// 結果をダイアログにも出すか。CF_DISPLAY が timeline なら出さない、dialog なら出す、
// それ以外(auto)はアプリで動いているときだけ出す
export function wantDialog(env, app = !runsUnderCli(env)) {
  const mode = env.CF_DISPLAY;
  if (mode === "timeline") return false;
  if (mode === "dialog") return true;
  return app;
}

// 利用者に見せる文の出し方。getSession は拡張のセッション(joinSession の戻り値)を返す関数、env は process.env。
// { tell(文, level), say(文, level) } を返す。
// - タイムライン(session.log): level の無い文は Markdown として表示されるので escapeMarkdown を通す。error はそのまま出る
// - ダイアログ: wantDialog のとき、tell の文のうち error でないものをダイアログにも出す(error はアプリでも表示される)。
//   say(進み具合)はダイアログにしない。ダイアログは 1 つずつ出す。待たないので、コマンドは先へ進む。
//   waits はダイアログを出すか、settled() は出したダイアログがすべて閉じるのを待つ(commandHandler が使う)
// - アプリでダイアログを出せないときは、アプリでも表示される error で出し直す
export function makeNotifier(getSession, env) {
  const app = !runsUnderCli(env);
  const useDialog = wantDialog(env, app);
  let queue = Promise.resolve();
  const log = (message, level) =>
    getSession().log(level ? message : escapeMarkdown(message), { ephemeral: true, ...(level ? { level } : {}) });
  const show = async (message) => {
    const session = getSession();
    let why = "このホストはダイアログを出せません";
    if (session.capabilities?.ui?.elicitation) {
      try {
        await session.ui.elicitation({ message: app ? escapeMarkdown(message) : message, requestedSchema: { type: "object", properties: {} } });
        return;
      } catch (err) {
        why = `ダイアログを出せませんでした: ${err?.message ?? err}`;
      }
    }
    if (app) await log(`${message}\n(${why})`, "error");
  };
  return {
    // level を渡せば、その重さで出す(ダイアログにはしない。コマンドの外から出す知らせにも使う)
    say: (message, level) => log(message, level),
    tell: (message, level) => {
      if (useDialog && level !== "error") queue = queue.then(() => show(message)).catch(() => { });
      return log(message, level);
    },
    // ダイアログを出す fn を、知らせのダイアログと同じ列に並べて動かし、その結果を返す(先に出したダイアログが
    // 閉じてから出し、出している間の tell のダイアログは、閉じてから出す。重ねないため)
    exclusive: (fn) => {
      const p = queue.then(fn);
      queue = p.catch(() => { });
      return p;
    },
    waits: useDialog,
    // 待っている間に足されたダイアログも待つ
    settled: async () => {
      for (let q = null; q !== queue;) {
        q = queue;
        await q;
      }
    },
  };
}

// スラッシュコマンドのハンドラー。fn(ctx) は仕事の全体(失敗は onError で知らせる)。
// GitHub Copilot app は、どのコマンドも待っていないダイアログが開くと、閉じた後も実行中の表示(スピナー)を続け、
// スラッシュコマンドを使えなくする(m365 の拡張で見つけたこと)。そのため、ダイアログを出すとき(notifier.waits)は、
// 仕事が終わり、出したダイアログがすべて閉じるまで、コマンドを終えない。
// ダイアログを出さないとき(Copilot CLI の既定)は、これまでどおり待たずに戻り、仕事は裏で続ける
export function commandHandler(fn, notifier, onError) {
  return async (ctx) => {
    const work = Promise.resolve().then(() => fn(ctx)).catch((err) => onError(err));
    if (!notifier.waits) return;
    await work.catch(() => { });
    await notifier.settled();
  };
}
