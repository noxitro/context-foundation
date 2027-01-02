// 検索の画面(ctxf ui)。API は webui.py の先頭の説明のとおり。データ(本文・パス・質問)は、すべて文字として入れる
// (textContent とテキストのノード。innerHTML は使わない)。
"use strict";

(function () {
  const DICT = self.CF_I18N;
  const LANG = pickLang();
  const TEXT = DICT[LANG];
  const NF = new Intl.NumberFormat(LANG === "ja" ? "ja-JP" : "en-US");
  const MODES = ["hybrid", "keyword", "semantic"];
  const POLL_MS = 2000;
  const WATCH_MS = 5000;        // 何も走っていない間、索引の書き直しが始まったかを見に行く間隔
  const DONE_MS = 8000;         // 終わった知らせを、進み具合の欄に出しておく時間
  const GRACE_MS = 30000;       // サーバーが入れ替わる間(用意の前後)、つながらなくても待つ時間
  const RETRY_MS = 700;         // その間、つなぎ直す間隔
  const ERR_TRIES = 3;          // 状態を読めないとき、索引が替わるのを待たずに読み直す回数
  const STOP_GUARD_MS = 600;    // 索引づくりを始めてから、「止める」を受けない時間(押し間違いを防ぐ)
  const INDEX_SENDS = ["create", "update", "rebuild", "folders", "stop"];
  const NARROW = "(max-width: 1023.98px)";
  const RECENT_KEY = "cf.recent";
  const RECENT_MAX = 8;

  const S = {
    token: "",
    status: null,
    mode: "hybrid",
    modePicked: false,          // 利用者が方法を選んだ(選ぶまでは、使えるようになったら既定に戻す)
    sourceIds: [],
    active: new Set(),
    q: "",
    topK: 20,
    resp: null,
    items: [],
    sel: -1,
    seq: 0,
    busyTimer: 0,
    recent: [],
    memRecent: [],
    dead: null,                 // "gone"(サーバーが終わった) | "forbidden"(合言葉が合わない)
    pollTimer: 0,
    view: "search",             // "search" | "settings"
    settings: null,             // /api/settings の中身
    settingsErr: null,
    setSeq: 0,
    statSeq: 0,                 // /api/status を頼んだ順
    statApplied: 0,             // そのうち、画面に使った最後のもの(それより前に頼んだ答えは、後から届いても使わない)
    statusErr: "",              // /api/status を読めないでいるときの、その誤りの文(読めたら、この文だけを消す)
    errStamp: null,             // 読めないでいる間に見た、索引のファイルの印(替わったら、読み直す。まだ見ていなければ null)
    errTries: 0,                // そのまま読み直した回数(ERR_TRIES まで)
    started: false,             // 最初の状態を読んで、URL の質問などを始めた
    startedAt: 0,               // 索引づくりを始めた時刻(直後の「止める」は、押し間違いとして受けない)
    done: null,                 // 終わった書き直しの知らせ { kind: "ok" | "info" | "warn", text }
    doneTimer: 0,
    edit: null,                 // フォルダ選び { mode: "create" | "folders", picked, whole, extra, typed, plan, note, err }
    ask: "",                    // 確かめを出している操作("rebuild" | "swap" | "forget")
    setup: { gpu: null, err: null },    // 用意の面: 選んだ計算先(null は、今のまま)と、誤り
    model: null,                // モデルのフォルダの指定 { name, folder, touched, notes, err }
    modelMsg: null,             // モデルの面の知らせ { text, notes }
    failSince: 0,               // サーバーが入れ替わる間、つながらなくなった時刻
    graceUntil: 0,              // 用意のやり直しを頼んだ(この時刻まで、入れ替わりを待つ)
    sending: "",                // サーバーに送っている操作(その間は、ボタンを押せない)
    actErr: null,               // 索引の面の操作の誤り(文)
    jobId: "",                  // この画面から始めた索引づくり(終わりを、1 度だけ知らせる)
    offer: null,                // "ready"(意味の検索が使えるようになった) | "updated"(索引を更新した)
    firstRun: false,            // 用意か索引がまだの状態で開いた(はじめの手順を、検索に移るまで設定の表示に出す)
    cmdMsg: null,               // モデルを取得するコマンドを写した知らせ { ok, text }
    err: null,
    wide: true,
    flashTimer: 0,
    toldUnavailable: null,      // 意味の検索が使えず keyword で引いたと知らせた結果(知らせるのは 1 度だけ)
    open: new Set(),            // 設定の表示で開いている「詳しく」の折りたたみ(描き直しても開いたままにする)
  };

  // ---- 言葉

  function pickLang() {
    let first = "";
    try {
      first = (navigator.languages && navigator.languages[0]) || navigator.language || "";
    } catch (e) {
      first = "";
    }
    return String(first).toLowerCase().startsWith("ja") ? "ja" : "en";
  }

  function t(key, vars) {
    let s = Object.prototype.hasOwnProperty.call(TEXT, key) ? TEXT[key] : null;
    if (s === null) {
      console.error("context-foundation: no text for " + key);
      s = key;
    }
    if (vars) s = s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
    return s;
  }

  // 文の {名前} を、値の要素(数は .num)に置き換えて node に入れる
  function fill(node, key, vars) {
    node.replaceChildren();
    const parts = t(key).split(/(\{\w+\})/);
    for (const part of parts) {
      const m = /^\{(\w+)\}$/.exec(part);
      if (m && vars && m[1] in vars) {
        const v = vars[m[1]];
        if (v instanceof Node) node.append(v);
        else node.append(el("span", typeof v === "number" ? "num" : "val", typeof v === "number" ? NF.format(v) : String(v)));
      } else if (part) {
        node.append(document.createTextNode(part));
      }
    }
    return node;
  }

  // ---- DOM の小道具

  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function button(cls, text) {
    const b = el("button", cls, text);
    b.type = "button";
    return b;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    stale: ["M12 3.8 2.8 19.8h18.4L12 3.8z", "M12 10v4.4", "M12 17.2v.1"],
    missing: ["M12 3.5a8.5 8.5 0 1 1 0 17a8.5 8.5 0 1 1 0-17z", "M6 6l12 12"],
    copy: ["M9.5 8h9A1.5 1.5 0 0 1 20 9.5v9a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 8 18.5v-9A1.5 1.5 0 0 1 9.5 8z",
      "M16 8V5.5A1.5 1.5 0 0 0 14.5 4h-9A1.5 1.5 0 0 0 4 5.5v9A1.5 1.5 0 0 0 5.5 16H8"],
    open: ["M14 4h6v6", "M20 4l-9 9", "M18 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"],
    info: ["M12 3.5a8.5 8.5 0 1 1 0 17a8.5 8.5 0 1 1 0-17z", "M12 11v5", "M12 7.9v.1"],
    power: ["M12 3.5v8", "M6.6 6.9a7.6 7.6 0 1 0 10.8 0"],
    check: ["M5 12.5l4.5 4.5L19 7.5"],
    error: ["M12 3.5a8.5 8.5 0 1 1 0 17a8.5 8.5 0 1 1 0-17z", "M12 7.5v5.5", "M12 16.2v.1"],
    search: ["M10.5 4a6.5 6.5 0 1 1 0 13a6.5 6.5 0 1 1 0-13z", "M15.5 15.5 20 20"],
    settings: ["M4 7h9", "M17 7h3", "M15 5a2 2 0 1 1 0 4a2 2 0 1 1 0-4z", "M4 17h3", "M11 17h9",
      "M9 15a2 2 0 1 1 0 4a2 2 0 1 1 0-4z"],
    back: ["M19 12H5", "M11 6l-6 6 6 6"],
    chevron: ["M7 10l5 5 5-5"],
  };

  function icon(name) {
    const s = document.createElementNS(SVG_NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    s.setAttribute("focusable", "false");
    s.setAttribute("class", "ico");
    for (const d of ICONS[name]) {
      const p = document.createElementNS(SVG_NS, "path");
      p.setAttribute("d", d);
      s.append(p);
    }
    return s;
  }

  function announce(msg) {
    const live = $("live");
    live.textContent = "";
    setTimeout(() => { live.textContent = msg; }, 40);
  }

  function isTextField(n) {
    return !!n && (n.tagName === "INPUT" || n.tagName === "TEXTAREA" || n.tagName === "SELECT" || n.isContentEditable);
  }

  // focus が描き直しで消えた(body に落ちた)か
  function focusLost() {
    const a = document.activeElement;
    return !a || a === document.body || !a.isConnected;
  }

  // 描き直すときに、box の中で focus のあったボタンを、描いた後の同じ役のボタンに戻す
  // (状態を 2 秒ごとに読み直す間も、押そうとしていたボタンから focus が外れないように)
  function focusKey(n) {
    if (!n || !n.dataset) return "";
    const d = n.dataset;
    return [n.tagName, n.className, d.act || "", d.mode || "", d.q || "", d.source || "", d.all || "", d.k || ""]
      .join("\u0001");
  }

  // 送っている間は、押したボタンが押せなくなって、focus を失う(body に落ちる)。そのボタンを少しの間 覚えておき、
  // 押せるようになった描き直しで返す(断られた後に、キーボードの位置が頭に戻らないように)
  const LOST_FOCUS_MS = 15000;
  const lostFocus = new WeakMap();

  function keepFocus(box, draw) {
    const a = document.activeElement;
    const lost = lostFocus.get(box);
    lostFocus.delete(box);
    let key = a && box.contains(a) ? focusKey(a) : "";
    if (!key && lost && focusLost() && Date.now() - lost.at < LOST_FOCUS_MS) key = lost.key;
    draw();
    if (!key || !focusLost()) return;
    const again = Array.from(box.querySelectorAll("button, input, select, summary, [tabindex]"))
      .find((n) => focusKey(n) === key && !n.disabled);
    if (again) again.focus({ preventScroll: true });
    else lostFocus.set(box, { key, at: lost && lost.key === key ? lost.at : Date.now() });
  }

  // ---- 通信

  class ApiErr extends Error {
    constructor(code, status, message) {
      super(code);
      this.code = code;
      this.status = status;
      this.serverMessage = message || "";
    }
  }

  async function api(path, opts) {
    const o = opts || {};
    const headers = Object.assign({ "X-CF-Token": S.token }, o.headers || {});
    let r;
    try {
      r = await fetch(path, { method: o.method || "GET", headers, body: o.body, cache: "no-store", credentials: "same-origin" });
    } catch (e) {
      throw new ApiErr("network", 0);
    }
    let body = null;
    try {
      body = await r.json();
    } catch (e) {
      body = null;
    }
    if (!r.ok) {
      const err = body && body.error ? body.error : {};
      throw new ApiErr(err.code || (r.status === 403 ? "forbidden" : "http"), r.status, err.message);
    }
    if (body === null) throw new ApiErr("bad_response", r.status);
    return body;
  }

  // 問いの長さの上限(サーバーが知らせる値。読む前は、サーバーの既定)
  function maxQueryBytes() {
    const n = S.status && Number(S.status.max_query_bytes);
    return n > 0 ? n : 8192;
  }

  function errorText(e) {
    const key = "err_" + e.code;
    // 文に差し込むもの(問いの長さの上限・HTTP の状態)は、どの文にも両方渡す(err_http も、ここに来る)
    const vars = { max: NF.format(maxQueryBytes()), status: e.status || "?" };
    if (Object.prototype.hasOwnProperty.call(TEXT, key)) return t(key, vars);
    if (LANG === "ja" && e.serverMessage) return e.serverMessage;
    return t("err_http", vars);
  }

  // 用意(setup)の前の画面か(サーバーが、標準ライブラリだけで動いている)
  function isBare(st) {
    return !!st && st.runtime === false;
  }

  // 用意の前後は、サーバーが同じ URL のまま入れ替わる。その間は、つながらなくても、閉じた状態にせずに待つ
  function lostServer(quiet) {
    if (isBare(S.status) || Date.now() < S.graceUntil) {
      if (!S.failSince) S.failSince = Date.now();
      if (Date.now() - S.failSince < GRACE_MS) {
        clearTimeout(S.pollTimer);
        S.pollTimer = setTimeout(() => loadStatus(false), RETRY_MS);
        return undefined;
      }
    }
    return goDead("gone", quiet);
  }

  // 通信が切れた・合言葉が違う → 画面を閉じた状態にする。ほかは、そのわけを出す
  function handleFail(e) {
    if (e.code === "network") return lostServer();
    if (e.status === 403) return goDead("forbidden");
    S.err = errorText(e);
    renderNotes();
    announce(S.err);
  }

  // ---- 状態(/api/status)

  async function loadStatus(first) {
    const seq = ++S.statSeq;
    let st;
    try {
      st = await api("/api/status");
    } catch (e) {
      if (seq < S.statApplied) return true;   // 後から頼んだものが、もう届いている。この誤りは古い
      if (e.code === "network" || e.status === 403) {
        handleFail(e);
        return false;
      }
      // サーバーは動いている(索引を読めない、など)。わけを出して、見に行くのは続ける(直ったことに気づけるように。
      // 0.8.0 までは、ここで見に行くのをやめ、索引を作り直しても、読み込み直すまで画面が変わらなかった)
      const text = errorText(e);
      const fresh = !S.statusErr;
      if (S.err !== text) {
        S.err = text;
        renderNotes();
        announce(text);
      }
      S.statusErr = text;
      // 覚えた索引の印は、読めない間、持ち続ける(断られるたびに捨てると、断られてから次に見に行くまでの間に
      // 索引が替わったのを、見落とす。ターミナルで作り直したときが、ちょうどそれに当たる)
      if (fresh) {
        S.errStamp = null;
        S.errTries = 0;
      }
      // 設定の表示は、まだ読めていなければ、そこにもわけを出す(「読み込み中」のままにしない)
      if (fresh && S.view === "settings") loadSettings();
      schedulePoll();
      return false;
    }
    // 後から頼んだものが先に届いていたら、古い答えで上書きしない(順に届いたものは、どちらも使う)
    if (seq < S.statApplied) return true;
    S.statApplied = seq;
    const wasDead = !!S.dead;
    if (S.dead) revive();
    S.failSince = 0;
    if (S.statusErr) {
      if (S.err === S.statusErr) S.err = null;     // ほかの誤り(問いが長い、など)は消さない
      S.statusErr = "";
    }
    // 最初の状態を読めた(読めないまま待って、後から読めたときも)。URL の質問などを、ここで 1 度だけ始める
    const starting = !S.started;
    S.started = true;
    if (starting) first = true;
    const prev = S.status;
    S.status = st;
    if (starting && (isBare(st) || st.no_index)) S.firstRun = true;
    setupSources(st);
    const usable = st.modes || ["keyword"];
    if (!S.modePicked || !usable.includes(S.mode)) {
      S.mode = usable.includes(st.default_mode) ? st.default_mode : (usable.includes("hybrid") ? "hybrid" : "keyword");
      if (S.modePicked && !usable.includes(S.mode)) S.modePicked = false;
    }
    const was = prev ? runOf(prev) : null;
    const run = runOf(st);
    // 索引のファイルが替わった(更新・作り直しが済んだ)。確かめだけで済んだ自動の更新では替わらない
    const replaced = !!(prev && prev.index_stamp && st.index_stamp && prev.index_stamp !== st.index_stamp);
    // 索引が無い ⇄ ある が替わった(この画面から作った・ターミナルで作った)
    const flipped = !!prev && !!prev.no_index !== !!st.no_index;
    // この画面から始めた索引づくりが、終わっている
    const mine = !!(S.jobId && st.job && st.job.id === S.jobId && st.job.state !== "running");
    // 見に行く前に始まって終わったもの(自動の更新は、始まってすぐに消えることがある)。索引の無い画面(用意の前の画面も)
    // は、自動の更新の様子を持たないので、そこから替わったとき(flipped)は、前からあった古いものも、ここに入る
    const autoEnded = !!prev && !was && !run && endMark(prev.auto_update) !== endMark(st.auto_update);
    const jobEnded = !!prev && !was && !run && endMark(prev.job) !== endMark(st.job);
    // サーバーが入れ替わった(用意の前の画面 ⇄ 本来の画面)
    const swapped = !!prev && isBare(prev) !== isBare(st);
    if (flipped || swapped) {
      S.edit = null;
      S.err = null;
    }
    if (swapped) {
      S.graceUntil = 0;
      S.ask = "";
      S.model = null;
      S.setup.err = null;
    }
    if (run) S.ask = "";
    if (prev && !first) {
      const becameReady = prev.embedding.state !== "ready" && st.embedding.state === "ready";
      if (replaced && S.resp) S.offer = "updated";
      if (becameReady && S.resp && S.resp.mode !== S.mode) S.offer = "ready";    // 方法が替わるほうを先に知らせる
      if (!was && run) announce(t("prog_" + run.kind));
      if (was && !run) finishRun(was, st, replaced);
      else if (!was && !run && mine) finishRun({ kind: "build", here: true }, st, replaced);   // 見に行く前に終わった
      else if (autoEnded && !flipped && autoFailed(st.auto_update)) finishRun({ kind: "update" }, st, replaced);
    }
    if (mine) S.jobId = "";
    renderBand();
    renderModes();
    if ((first || flipped || swapped) && !S.resp) renderResults();
    renderNotes();
    if (S.resp) renderListFoot();
    // つなぎ直せたら(押した「つなぎ直す」は消えている)、検索欄に戻す
    if (wasDead && focusLost() && S.view === "search") focusQuery();
    if (S.view === "settings") {
      // 設定の中身は、開いたとき・書き直しが済んだとき・つなぎ直したときに読み直す(走っている間は「いま」の行だけ)
      if (first || replaced || flipped || swapped || mine || (was && !run) || !S.settings || S.settingsErr) loadSettings();
      // ボタンを押せるか・止められるかが替わる。前の回の終わり方が替わる。意味の検索の状態が替わる
      else if (!was !== !run || autoEnded || jobEnded || (prev && prev.embedding.state !== st.embedding.state)) renderSettings();
      else renderSetNow();
    }
    schedulePoll();
    if (starting) startFromHash();
    return true;
  }

  // 最初の状態を読んだところで: 索引がまだ無ければ、作るところ(設定の表示)から始める。URL の質問で検索する
  function startFromHash() {
    const none = !!(S.status && S.status.no_index);
    if (none && S.view === "search") setView("settings", { silent: true, focus: focusLost() || document.activeElement === $("q") });
    const q = hashQuery();
    applyHashMode();
    applyHashSources();
    if (q && !none) {
      $("q").value = q;
      search(q, {});
    }
  }

  // 索引を書き直しているもの。{ kind: "check"(自動の更新の確かめ)| "update"(自動の更新の書き直し)|
  // "build"(手動の索引づくり), progress, reason }。無ければ null
  function runOf(st) {
    if (!st) return null;
    // この PC の用意(パッケージの導入)。やり直しを頼んでから、サーバーが入れ替わるまでの間も
    const sj = st.setup ? st.setup.job : null;
    if ((sj && sj.state === "running") || (Date.now() < S.graceUntil && !isBare(st))) {
      return { kind: "setup", progress: sj && sj.state === "running" ? sj.progress || null : null, reason: "" };
    }
    const au = st.auto_update;
    if (au && au.state === "running") {
      return { kind: au.phase === "updating" ? "update" : "check", progress: au.progress || null, reason: au.reason || "" };
    }
    // here: この画面から始めた索引づくり(止められる)
    if (st.build) return { kind: "build", progress: st.build.progress || null, reason: "", here: !!st.build.stoppable };
    return null;
  }

  function isUpdating(st) {
    return !!runOf(st);
  }

  // 自動の更新・索引づくりの、前の回の印(始めた時刻と終わり方)
  function endMark(x) {
    return x ? [x.state, x.started, x.result].join(" ") : "";
  }

  // 自動の更新が、うまく終わらなかったか(途中で消えた・失敗した)
  function autoFailed(au) {
    return !!au && au.enabled !== false && (au.state === "stopped" || (au.state === "done" && au.result === "failed"));
  }

  // 埋め込みの読み込み中と、索引の書き直し中は、状態を 2 秒おきに読み直す。落ち着いている間は、画面が見えている
  // ときだけ、軽い問い合わせ(/api/activity?watch=1)で、書き直しが始まったかを見に行く(この問い合わせは、
  // 何も走っていなければ、サーバーの「使われていない時間」を数え直さない)
  function schedulePoll() {
    clearTimeout(S.pollTimer);
    const st = S.status;
    if (S.dead) return;
    if (S.statusErr) {
      // 状態を読めない間は、軽い問い合わせで待つ(/api/status を引き続けると、サーバーが、使われていないと
      // 気づけない)。索引のファイルが替わったら、読み直す(watch)
      if (document.visibilityState !== "hidden") S.pollTimer = setTimeout(watch, WATCH_MS);
      return;
    }
    if (!st) return;
    if (st.embedding.state === "loading" || isUpdating(st)) {
      S.pollTimer = setTimeout(() => loadStatus(false), POLL_MS);
    } else if (document.visibilityState !== "hidden") {
      // 用意の前の画面では、用意が済んだこと(サーバーの入れ替わり)に、早く気づく
      S.pollTimer = setTimeout(watch, isBare(st) ? POLL_MS : WATCH_MS);
    }
  }

  async function watch() {
    let act;
    try {
      act = await api("/api/activity?watch=1");
    } catch (e) {
      // 見に行っただけのときは、focus を動かさずに、閉じた状態にする(読んでいる途中の結果はそのまま残る)
      if (e.code === "network") lostServer(true);
      else if (e.status === 403) goDead("forbidden", true);
      else schedulePoll();
      return;
    }
    if (S.dead) return;
    if (S.statusErr) {
      // 状態を読めないでいる。索引のファイルが替わった(作り直した・置き直した)か、書き直しが走っていれば、読み直す
      // はじめの数回は、そのまま読み直す(1 度きりの誤りなら、ここで直る)
      const moved = S.errStamp !== null && act.index_stamp !== S.errStamp;
      S.errStamp = act.index_stamp;
      const again = S.errTries < ERR_TRIES;
      if (again) S.errTries += 1;
      if (moved || act.busy || again) loadStatus(false);
      else schedulePoll();
      return;
    }
    if (act.busy || (S.status && (act.index_stamp !== S.status.index_stamp
      || (act.runtime === false) !== isBare(S.status)
      || endMark(act.auto_update) !== endMark(S.status.auto_update) || endMark(act.job) !== endMark(S.status.job)))) {
      loadStatus(false);
      return;
    }
    // 索引の古さを数え終えた・数え直した(索引は替わっていないので、renderBand で上の段・進み具合の欄・
    // 結果の上の行だけ描き直す)
    if (S.status && JSON.stringify(act.freshness || null) !== JSON.stringify(S.status.freshness || null)) {
      S.status.freshness = act.freshness;
      renderBand();
    }
    schedulePoll();
  }

  // 書き直しが終わったことを、進み具合の欄に少しの間 出す
  function finishRun(was, st, replaced) {
    let kind = "ok";
    let text = "";
    const job = st.job;
    if (was.kind === "setup") {
      const sj = st.setup ? st.setup.job : null;
      if (sj && sj.state !== "running" && sj.result !== "ok") {
        kind = "warn";
        text = t("doneSetupFailed");
      } else {
        text = t("doneSetup");
      }
    } else if (was.kind === "build" && was.here && job && job.state !== "running") {
      // この画面から始めた索引づくり: 終わり方を、サーバーの記録から
      if (job.result === "ok") {
        text = t("doneBuilt");
      } else if (job.state === "stopped") {       // 途中で消えた(利用者が止めたものは、state が done)
        kind = "warn";
        text = job.cause === "memory" ? t("doneJobMemory") : t("doneJobDied");
      } else if (job.result === "stopped") {
        kind = "warn";
        text = t("doneJobStopped");
      } else {
        kind = "warn";
        text = t("doneJobFailed");
      }
    } else if (was.kind === "build") {
      kind = replaced ? "ok" : "info";
      text = t(replaced ? "doneBuilt" : "doneBuildSame");
    } else {
      const au = st.auto_update || {};
      const result = au.state === "stopped" ? "stopped" : au.result;
      // 日本語の画面では、サーバーの詳しい文(確かめたファイルの数・失敗のわけ)を使う
      const detail = LANG === "ja" && au.message ? String(au.message) : "";
      if (result === "off") return;
      if (result === "updated") {
        text = t("doneUpdated", { sec: au.seconds !== undefined && au.seconds !== null ? au.seconds : "?" });
      } else if (result === "skipped") {
        text = detail || t("doneSkipped");
      } else if (result === "busy") {
        kind = "info";
        text = detail || t("doneBusy");
      } else if (result === "stopped") {
        kind = "warn";
        text = au.cause === "memory" ? t("doneStoppedMemory") : t("doneStopped");
      } else {
        kind = "warn";
        text = t("doneFailed") + (detail ? ": " + detail : "");
      }
    }
    S.done = { kind, text };
    clearTimeout(S.doneTimer);
    S.doneTimer = setTimeout(() => {
      S.done = null;
      renderProg();
    }, DONE_MS);
    announce(text);
  }

  function setupSources(st) {
    const ids = ((st.index && st.index.sources) || []).map((s) => s.id);
    const same = ids.length === S.sourceIds.length && ids.every((id, i) => id === S.sourceIds[i]);
    if (same) return;
    S.sourceIds = ids;
    const kept = ids.filter((id) => S.active.has(id));
    S.active = new Set(kept.length ? kept : ids);
    renderFilter();
  }

  // ---- 上の段(作業フォルダの名前・検索欄)と、結果の上の 1 行(件数・索引の古さ・意味の検索の状態)

  function renderBand() {
    const st = S.status;
    if (!st) return;
    const ws = $("ws");
    ws.textContent = st.workspace.name;
    ws.title = st.workspace.path;
    const none = !!st.no_index;
    // 結果の上の行には、知らせることがあるときだけ出す(索引の事実そのものは、設定の表示に出す)
    const facts = $("facts");
    facts.replaceChildren();
    if (!none && st.index && st.index.snapshot) facts.append(el("span", "fresh is-quiet", t("factsSnapshotShort")));
    renderFresh(facts, st);
    // 索引が無い間は、検索欄を使えない(空の状態が、設定の表示へ案内する)
    $("q").disabled = none || !!S.dead;
    $("go").disabled = none || !!S.dead;
    $("mode").hidden = none;
    // 意味の検索は、使えないときと読み込み中だけ知らせる(使えるときは、何も出さない)
    const emb = $("emb");
    emb.replaceChildren();
    const state = st.embedding.state;
    emb.hidden = !S.dead && (none || state === "ready");
    if (S.dead) {
      emb.className = "emb is-closed";
      emb.append(icon("power"), el("span", null, t("embClosed")));
    } else if (state !== "ready") {
      emb.className = "emb is-" + state;
      emb.append(el("span", null, t("embLabel") + t("emb_" + state)));
      emb.title = state === "unavailable" && LANG === "ja" && st.embedding.reason ? st.embedding.reason : "";
    }
    renderProg();
  }

  // 索引の古さの知らせ。{ text, lines(詳しい説明の行) }。知らせることが無ければ null
  function freshNote(st) {
    const f = st && st.freshness;
    if (!f || st.no_index || f.state === "snapshot" || f.state === "checking" || f.state === "failed") return null;
    const changed = (f.changed || 0) + (f.added || 0) + (f.removed || 0);
    let text = "";
    if (f.whole && f.whole !== "tool_version" && f.whole !== "config" && f.whole !== "chunking") {
      text = t("freshWhole_other");
    } else if (f.whole) {
      text = t("freshWhole_" + f.whole);
    } else if (changed) {
      text = t("freshChanged", { n: NF.format(changed) });
    } else if (f.problems) {
      text = t("freshProblems", { n: NF.format(f.problems) });
    }
    if (!text) return null;
    const lines = [];
    if (f.whole && LANG === "ja" && f.reason) lines.push(String(f.reason));
    if (changed) {
      lines.push(t("freshDetail", {
        changed: NF.format(f.changed || 0), added: NF.format(f.added || 0), removed: NF.format(f.removed || 0),
      }));
    }
    if (f.problems && (changed || f.whole)) lines.push(t("freshProblems", { n: NF.format(f.problems) }));
    lines.push(t("freshAt", { at: formatTime(f.checked_at), n: NF.format(f.checked || 0) }));
    return { text, lines };
  }

  // 索引の古さ(索引の後に変わったファイルの数)。変わったものがあるときだけ、結果の上の行に出す。押すと設定の表示
  // (「更新する」がある)へ移る。書き直している間は出さない(進み具合の欄が出る)
  function renderFresh(facts, st) {
    if (S.dead || runOf(st)) return;
    const n = freshNote(st);
    if (!n) return;
    const b = button("fresh is-stale", "");
    b.append(icon("stale"), el("span", null, n.text));
    const lines = n.lines.concat([t("freshHint")]);
    b.title = lines.join("\n");
    b.setAttribute("aria-label", [n.text].concat(lines).join(". "));
    b.addEventListener("click", () => setView("settings", { focus: true }));
    facts.append(b);
  }

  // ---- 進み具合の欄(上の段の下。検索と設定のどちらの表示でも見える)

  function phaseText(p) {
    if (!p) return "";
    if (p.phase === "ingest") return t("progIngest", { files: NF.format(p.files || 0) });
    if (p.phase === "embed") return t("progEmbed", { done: NF.format(p.done || 0), total: NF.format(p.total || 0) });
    if (p.phase === "ingested") return t("progIngested");
    if (p.phase === "embedded") return t("progEmbedded");
    if (p.phase === "venv" || p.phase === "packages" || p.phase === "packaged") return t("setupPhase_" + p.phase);
    return "";
  }

  function etaText(sec) {
    if (typeof sec !== "number") return "";
    return sec < 60 ? t("etaSec", { n: sec }) : t("etaMin", { n: Math.round(sec / 60) });
  }

  function renderProg() {
    const box = $("prog");
    const what = $("prog-what");
    const bar = $("prog-bar");
    const num = $("prog-num");
    const run = S.dead ? null : runOf(S.status);
    if (run) {
      box.hidden = false;
      box.className = "prog is-run";
      what.replaceChildren(el("b", null, t("prog_" + run.kind)));
      const phase = phaseText(run.progress);
      if (phase) what.append(el("span", "prog-phase", phase));
      // 何 % かが分からない間(確かめ・段の切れ目・ターミナルから始めた索引づくり)は、値を持たせない
      const pct = run.progress && typeof run.progress.percent === "number" ? run.progress.percent : null;
      bar.hidden = false;
      if (pct === null) bar.removeAttribute("value");
      else bar.value = pct;
      num.replaceChildren();
      if (pct !== null) num.append(el("span", "num", pct + "%"));
      const eta = etaText(run.progress ? run.progress.eta_seconds : null);
      if (eta) num.append(el("span", "prog-eta", eta));
    } else if (S.done && !S.dead) {
      box.hidden = false;
      box.className = "prog is-done is-" + S.done.kind;
      what.replaceChildren(icon(S.done.kind === "ok" ? "check" : "info"), el("span", null, S.done.text));
      bar.hidden = true;
      num.replaceChildren();
    } else {
      box.hidden = true;
    }
  }

  // ---- 表示の切り替え(検索 | 設定)

  // silent: URL の # を書き直さない(開いたときの #q= を、検索が済む前に消さない)。focus: 切り替えた先へ focus を移す
  function setView(view, opts) {
    const o = opts || {};
    S.view = view === "settings" ? "settings" : "search";
    const settings = S.view === "settings";
    // 索引ができてから検索に移ったら、はじめの手順は済み(設定の表示に、もう出さない)
    if (!settings && S.status && !S.status.no_index && !isBare(S.status)) S.firstRun = false;
    document.body.classList.toggle("is-settings", settings);
    $("bar").hidden = settings;
    $("work").hidden = settings;
    $("find").hidden = settings;
    $("setv").hidden = !settings;
    $("set-title").hidden = !settings;
    // 検索の表示では右上の「設定」、設定の表示では左上の「戻る」だけを出す
    for (const b of document.querySelectorAll(".view-b")) b.hidden = b.dataset.view === S.view;
    document.title = t(settings ? "titleSettings" : "title");
    if (!o.silent) writeHash();
    if (settings) {
      renderSettings();
      // 最初の状態を読む前(#view=settings で開いたとき)は、読まない(状態を読んだところで、設定も読む。2 度は頼まない)。
      // 状態を読めないでいるときは、読む(設定の表示に、わけを出す)
      if (!S.dead && (S.status || S.statusErr)) loadSettings();
      if (o.focus) $("setv").focus({ preventScroll: true });
    } else if (o.focus) {
      // 閉じた状態では検索欄は押せないので、「もう一度つなぐ」へ
      const retry = S.dead ? $("notes").querySelector('[data-act="retry"]') : null;
      if (retry) retry.focus();
      else focusQuery();
    }
    schedulePoll();
  }

  // ---- 設定の表示(索引・検索するフォルダ・埋め込みモデル)。索引づくりは、ここのボタンから始める

  async function loadSettings() {
    const seq = ++S.setSeq;
    let d;
    try {
      d = await api("/api/settings");
    } catch (e) {
      if (seq !== S.setSeq) return;
      if (e.code === "network") return lostServer();
      if (e.status === 403) return goDead("forbidden");
      S.settingsErr = errorText(e);
      renderSettings();
      announce(S.settingsErr);
      return;
    }
    if (seq !== S.setSeq) return;
    S.settings = d;
    S.settingsErr = null;
    renderSettings();
  }

  function hasText(key) {
    return Object.prototype.hasOwnProperty.call(TEXT, key);
  }

  // 大きさ。数は、その言語の書き方で(小数点と桁の区切り)。数と単位の間は、行を分けない空白
  function sizeText(bytes) {
    const n = Number(bytes) || 0;
    const num = (v, digits) => new Intl.NumberFormat(LANG === "ja" ? "ja-JP" : "en-US",
      { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(v);
    if (n >= 1e9) return num(n / 1e9, 2) + "\u00a0GB";
    return num(n / 1e6, n >= 1e7 ? 0 : 1) + "\u00a0MB";
  }

  // 実行先の名前(onnxruntime の DmlExecutionProvider など)を、短い呼び名にする
  function providerName(p) {
    const s = String(p || "").replace(/ExecutionProvider$/, "");
    return s === "Dml" ? "DirectML" : s;
  }

  function para(cls, text) {
    const n = el("p", cls, text);
    if (cls === "led-path" || cls === "led-mono") n.setAttribute("translate", "no");
    return n;
  }

  function flagLine(kind, iconName, text) {
    const n = el("p", "led-flag is-" + kind);
    n.append(icon(iconName), el("span", null, text));
    return n;
  }

  // 台帳の 1 行(項目の名前 | 値)。値は、文字か要素を並べる
  function ledRow(key, nodes) {
    const r = el("div", "led-r");
    const dd = el("dd");
    for (const n of nodes) {
      if (n) dd.append(typeof n === "string" ? el("p", null, n) : n);
    }
    r.append(el("dt", null, t(key)), dd);
    return r;
  }

  // 項の見出しと 1 行の説明。act は、その項の全体を変えるボタン(見出しの右に置く)
  function section(id, titleKey, leadKey, act) {
    const s = el("section", "set");
    const h = el("h2", "set-h", t(titleKey));
    h.id = "set-h-" + id;
    s.setAttribute("aria-labelledby", h.id);
    const lead = leadKey ? el("p", "set-lead", t(leadKey)) : null;
    if (!act) {
      s.append(h);
      if (lead) s.append(lead);
      return s;
    }
    const head = el("div", "act-r is-head");
    const text = el("div", "act-t");
    text.append(h);
    if (lead) text.append(lead);
    head.append(text, actsRow(act));
    s.append(head);
    return s;
  }

  // 操作の 1 行: 名前と説明を左、ボタンを右に置く(狭い画面では、ボタンを下に移す)
  function actionRow(titleKey, hint, ...buttons) {
    const r = el("div", "act-r");
    const text = el("div", "act-t");
    text.append(el("p", "act-n", t(titleKey)), hint);
    r.append(text, actsRow(...buttons));
    return r;
  }

  // 「詳しく」の折りたたみ。開いたかどうかは S.open に覚える(2 秒ごとに描き直しても、閉じない)
  function moreBox(key, labelKey, rows, extra) {
    const d = el("details", "more");
    d.dataset.key = key;
    d.open = S.open.has(key);
    const sum = el("summary", "more-s");
    sum.dataset.k = "more-" + key;
    sum.append(icon("chevron"), el("span", null, t(labelKey)));
    const dl = el("dl", "led");
    for (const r of rows) {
      if (r) dl.append(r);
    }
    d.append(sum, dl);
    if (extra) d.append(extra);
    d.addEventListener("toggle", () => {
      if (d.open) S.open.add(key);
      else S.open.delete(key);
    });
    return d;
  }

  // 「いま」の行: 書き直しているものと、そのわけ(走っている間、2 秒おきに描き直すのは、この行だけ)
  // 「状態」の行。走っていなければ、索引があれば「使えます」、無ければ「まだありません」
  function setNowNodes() {
    const run = S.dead ? null : runOf(S.status);
    if (!run) {
      const has = !!(S.status && !S.status.no_index);
      const p = el("p");
      p.append(stateDot(has ? (freshNote(S.status) ? "wait" : "ok") : "off"),
        el("span", null, t(has ? "setStateIdle" : "setStateNone")));
      return [p];
    }
    const out = [el("p", "led-strong")];
    out[0].append(stateDot("run"), el("span", null, t("prog_" + run.kind)));
    const phase = phaseText(run.progress);
    if (phase) out.push(el("p", "led-sub", phase));
    if (run.reason && LANG === "ja") out.push(el("p", "led-sub", t("setWhy", { reason: run.reason })));
    return out;
  }

  // 「いま」と「自動の更新」の行は、状態(/api/status)から描く(設定の中身を読み直さなくても、今の様子になる)
  // 索引がある画面の「状態」の行: いまの書き直しと、索引の後に変わったファイル
  function indexNowNodes() {
    const out = setNowNodes();
    const fresh = S.dead || runOf(S.status) ? null : freshNote(S.status);
    if (fresh) out.push(flagLine("warn", "stale", fresh.text));
    return out;
  }

  function renderSetNow() {
    const now = $("set-now");
    if (now) now.replaceChildren(...(S.status && !S.status.no_index ? indexNowNodes() : setNowNodes()));
    const auto = $("set-auto");
    if (auto) auto.replaceChildren(...autoNodes(liveAuto()));
    const su = $("setup-now");
    if (su && liveSetup(S.settings)) su.replaceChildren(...setupNowNodes(liveSetup(S.settings)));
  }

  function liveAuto() {
    return S.status ? S.status.auto_update : (S.settings ? S.settings.auto_update : null);
  }

  function autoNodes(au) {
    const on = !au || au.enabled !== false;
    const out = [el("p", null, t(on ? "setAutoOn" : "setAutoOff"))];
    if (!on || (au && au.state === "running")) return out;
    if (!au || !au.state) {
      out.push(el("p", "led-sub", t("setAutoNever")));
      return out;
    }
    const result = au.state === "stopped" ? "stopped" : au.result;
    const key = "autoResult_" + result;
    out.push(fill(el("p", "led-sub"), "setAutoLast", {
      when: el("span", "num", formatTime(au.finished || au.started)),
      result: hasText(key) ? t(key) : String(result || t("unknown")),
    }));
    if (result === "stopped") out.push(...diedNodes(au, ".cf/auto-index.log"));
    else if (LANG === "ja" && au.message) out.push(el("p", "led-sub", au.message));
    return out;
  }

  function indexSection(d) {
    const s = section("index", "setIndexH", "setIndexLead");
    const idx = d.index || {};
    const st = S.status;
    const dl = el("dl", "led");
    const now = ledRow("setState", indexNowNodes());
    now.lastChild.id = "set-now";
    const ver = idx.tool_version || t("unknown");
    const old = !!(st && idx.tool_version && idx.tool_version !== st.version);
    dl.append(
      now,
      ledRow("setBuilt", [
        fill(el("p"), "setBuiltLine", {
          when: el("span", "num", formatTime(idx.created_at)),
          files: idx.files || 0,
          passages: idx.passages || 0,
        }),
        old ? flagLine("warn", "stale", t("setToolVersionOld", { v: ver, now: st.version })) : null,
        idx.snapshot ? flagLine("warn", "info", t("setSnapshot")) : null,
      ]),
    );
    // 前の索引づくりと自動の更新は、うまく終わらなかったときだけ、畳まずに出す
    const job = S.status ? S.status.job : null;
    const last = lastJobRow();
    const failed = !!(job && last && job.result !== "ok");
    if (last && failed) dl.append(last);
    const auto = ledRow("setAuto", autoNodes(liveAuto()));
    auto.lastChild.id = "set-auto";
    const autoOpen = autoFailed(liveAuto());
    if (autoOpen) dl.append(auto);
    s.append(dl, indexActs(d), moreBox("index", "setMore", [
      ledRow("setContents", [
        fill(el("p"), "setContentsLine", {
          files: idx.files || 0,
          passages: idx.passages || 0,
          size: el("span", "num", sizeText(idx.bytes)),
        }),
      ]),
      autoOpen ? null : auto,
      ledRow("setVersion", [para(null, ver)]),
      ledRow("setPlace", [para("led-path", idx.path || "")]),
      ledRow("setConfig", [d.config_kind === "toml" ? para("led-path", d.config || "") : t("setConfigStored")]),
      last && !failed ? last : null,
    ]));
    return s;
  }

  // ---- 索引づくりのボタン(更新・作り直し・止める・フォルダ選び)

  function actButton(act, key, opts) {
    const o = opts || {};
    const b = button("btn" + (o.big ? "" : " sm") + (o.primary ? " primary" : ""), t(key));
    b.dataset.act = act;
    if (o.disabled) b.disabled = true;
    return b;
  }

  // 操作の行の説明: 送っている間・走っている間は、押せないわけを言う
  function hintLine(idleKey, run) {
    return el("p", "set-hint", t(INDEX_SENDS.includes(S.sending) ? "actSending" : (run ? "actBusy" : idleKey)));
  }

  function actsRow(...nodes) {
    const r = el("div", "set-acts");
    for (const n of nodes) {
      if (n) r.append(n);
    }
    return r;
  }

  function focusAct(act) {
    const b = $("setv").querySelector('[data-act="' + act + '"]:not(:disabled), [data-k="' + act + '"]:not(:disabled)');
    if (b) b.focus({ preventScroll: true });
    else if (focusLost()) $("setv").focus({ preventScroll: true });
  }

  // ログから取った行(訳させない)
  function logLine(text) {
    const p = para("led-sub", text);
    p.setAttribute("translate", "no");
    return p;
  }

  // 途中で消えたもの(state が stopped)のわけと、ログの場所
  function diedNodes(job, log) {
    return [para("led-sub", job.cause === "memory" ? t("diedMemory") : t("diedUnknown")), para("led-path", log)];
  }

  // 前の索引づくり(この画面から始めたもの)の終わり方。利用者が止めたものは、state が done で result が stopped
  function lastJobRow() {
    const job = S.status ? S.status.job : null;
    if (!job || job.state === "running") return null;
    const when = el("span", "num", formatTime(job.finished || job.started));
    const failed = job.result !== "ok";
    const died = job.state === "stopped";
    const stopped = died || job.result === "stopped";
    const line = el("p");
    if (!failed) fill(line, "jobOk", { when, sec: job.seconds !== undefined && job.seconds !== null ? job.seconds : "?" });
    else fill(line, died ? "jobDied" : (stopped ? "jobStopped" : "jobFailed"), { when });
    const nodes = [failed ? flagLine(stopped ? "warn" : "err", stopped ? "info" : "error", line.textContent) : line];
    // わけ(ログの終わりの行)。日本語のことが多いが、英語の画面にも出す(出さないと、手がかりが何も無い)
    if (failed && !stopped && job.message) nodes.push(logLine(job.message));
    if (died) nodes.push(...diedNodes(job, ".cf/context-index.log"));
    return ledRow("setLastJob", nodes);
  }

  function indexActs(d) {
    const run = S.dead ? null : runOf(S.status);
    const wrap = el("div", "set-do");
    if (d.index && d.index.snapshot) {
      wrap.append(flagLine("warn", "info", t("actSnapshot")));
      return wrap;
    }
    const off = !!run || !!S.sending || !!S.dead;
    if (S.ask === "rebuild" && !run) {
      wrap.append(
        el("p", "set-ask", t("askRebuild")),
        actsRow(actButton("idx-rebuild-yes", "actRebuildYes", { primary: true, disabled: off }),
          actButton("idx-cancel", "actCancel")),
      );
    } else {
      const stale = !!freshNote(S.status);
      wrap.append(actionRow("rowIndex", hintLine("actUpdateHint", run),
        actButton("idx-update", "actUpdate", { primary: stale, disabled: off }),
        actButton("idx-rebuild", "actRebuild", { disabled: off }),
        run && run.here ? actButton("idx-stop", "actStop", { disabled: !!S.sending }) : null));
    }
    if (S.actErr) wrap.append(flagLine("err", "error", S.actErr));
    return wrap;
  }

  // 誤りの文。フォルダ・設定・起動の誤りは、日本語の画面では、サーバーの詳しい文を出す
  function actErrorText(e) {
    const detailed = ["bad_folder", "config_error", "job_failed", "model_error", "model_memory"].includes(e.code);
    return detailed && LANG === "ja" && e.serverMessage ? e.serverMessage : errorText(e);
  }

  async function post(path, body) {
    return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }

  // 索引づくりを始める。始まったら true。誤りは、フォルダ選びの中(ed があれば)か、索引の面に出す
  async function startIndex(action, folders) {
    if (S.sending || S.dead) return false;
    const ed = folders ? S.edit : null;
    S.sending = action;
    S.actErr = null;
    if (ed) ed.err = null;
    renderSettings();
    let r = null;
    let fail = null;
    try {
      r = await post("/api/index", folders ? { action, folders } : { action });
    } catch (e) {
      fail = e;
    }
    S.sending = "";
    if (fail) {
      if (sendFailed(fail)) return false;
      const text = actErrorText(fail);
      if (ed) ed.err = text;
      else S.actErr = text;
      renderSettings();
      announce(text);
      return false;
    }
    S.ask = "";
    if (r.started) {
      S.jobId = r.job && r.job.id ? r.job.id : "";
      S.startedAt = Date.now();
      if (action !== "create") S.edit = null;       // 作っている間は、選んだフォルダをそのまま見せる
    } else if (ed) {
      ed.plan = null;
      ed.note = t("foldSame");
    }
    await loadStatus(false);
    if (r.started) S.startedAt = Date.now();        // 「止める」が出るのは、ここ(状態を読んだ後)
    if (S.view === "settings") {
      renderSettings();
      if (r.started) focusAct("idx-stop");
    }
    return !!r.started;
  }

  async function stopIndex() {
    if (S.sending || S.dead) return;
    S.sending = "stop";
    renderSettings();
    try {
      await post("/api/index/stop", {});
    } catch (e) {
      S.sending = "";
      if (sendFailed(e)) return;
      S.actErr = errorText(e);
      renderSettings();
      announce(S.actErr);
      return;
    }
    S.sending = "";
    await loadStatus(false);
    if (S.view === "settings") {
      renderSettings();
      focusAct("idx-update");
    }
  }

  // ---- フォルダ選び(索引を作るとき・検索するフォルダを変えるとき)

  function folderData(d) {
    return (d && d.folders) || { items: [], whole: false, omitted: 0 };
  }

  // 一覧に出すフォルダ: サーバーが知らせたもの(直下のフォルダと、今の検索するフォルダ)と、欄で足したもの
  function folderItems(d) {
    const items = folderData(d).items;
    const seen = new Set(items.map((i) => i.path.toLowerCase()));
    const extra = (S.edit ? S.edit.extra : []).filter((p) => !seen.has(p.toLowerCase()))
      .map((p) => ({ path: p, exists: true, listed: false }));
    return items.concat(extra);
  }

  function startEdit(mode, d) {
    const f = folderData(d);
    S.edit = {
      mode,
      picked: new Set(f.items.filter((i) => i.checked).map((i) => i.path)),
      whole: !!f.whole,
      extra: [],
      typed: "",
      plan: null,
      sent: null,
      note: null,
      err: null,
    };
  }

  // 作業フォルダの外を指しているか(絶対パスか、.. で始まる)
  function isOutside(path) {
    return /^([a-zA-Z]:[\\/]|[\\/]|\.\.([\\/]|$))/.test(path);
  }

  function pickedList() {
    const ed = S.edit;
    const out = [];
    if (!ed) return out;
    if (ed.whole) out.push(".");
    for (const it of folderItems(S.settings)) {
      if (it.exists === false || !ed.picked.has(it.path)) continue;
      if (ed.whole && (it.listed || !isOutside(it.path))) continue;     // 全体に入っている
      out.push(it.path);
    }
    return out;
  }

  function pickItem(key, value, checked, disabled, nodes) {
    const lab = el("label", "fold-i" + (disabled ? " is-off" : ""));
    const box = el("input");
    box.type = "checkbox";
    box.value = value;
    box.dataset.k = key;
    box.checked = checked;
    box.disabled = disabled;
    const text = el("span", "fold-t");
    for (const n of nodes) {
      if (n) text.append(n);
    }
    lab.append(box, text);
    return lab;
  }

  function folderPicker(d) {
    const ed = S.edit;
    const f = folderData(d);
    // 作っている間(索引がまだ無いときの面)は、選び直せない
    const off = !!S.sending || !!S.dead || (ed.mode === "create" && !!runOf(S.status));
    const box = el("fieldset", "fold");
    box.append(el("legend", "fold-h", t("pickH")));
    const list = el("ul", "fold-l");
    const whole = el("li", "fold-whole");
    whole.append(pickItem("whole", ".", ed.whole, off, [
      el("span", "fold-n", t("pickWhole")), el("span", "fold-sub", t("pickWholeSub")),
    ]));
    list.append(whole);
    for (const it of folderItems(d)) {
      const covered = ed.whole && (it.listed || !isOutside(it.path));
      const gone = it.exists === false;
      const name = el("span", "fold-n mono", it.path);
      name.setAttribute("translate", "no");
      const li = el("li");
      li.append(pickItem("f:" + it.path, it.path, !gone && (covered || ed.picked.has(it.path)), off || covered || gone,
        [name, gone ? el("span", "fold-sub", t("srcMissing")) : null]));
      list.append(li);
    }
    box.append(list);
    if (f.omitted) box.append(el("p", "set-hint", t("pickOmitted", { n: NF.format(f.omitted) })));
    const add = el("div", "fold-add");
    const label = el("label", "fold-add-l", t("pickAddLabel"));
    label.htmlFor = "pick-path";
    const row = el("div", "fold-add-r");
    const input = el("input", "fold-path");
    input.type = "text";
    input.id = "pick-path";
    input.name = "folder";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("autocapitalize", "off");
    input.dataset.k = "path";
    input.value = ed.typed;
    input.disabled = off;
    row.append(input, actButton("pick-add", "pickAdd", { disabled: off }));
    add.append(label, row);
    box.append(add);
    return box;
  }

  function addTyped() {
    const ed = S.edit;
    if (!ed) return;
    const path = ed.typed.trim();
    if (!path) return;
    ed.typed = "";
    ed.plan = null;
    ed.note = null;
    ed.err = null;
    if (path === ".") {
      ed.whole = true;
    } else {
      const known = folderItems(S.settings).find((i) => i.path.toLowerCase() === path.toLowerCase());
      if (!known) ed.extra.push(path);
      ed.picked.add(known ? known.path : path);
    }
    renderSettings();
    focusAct("path");
    announce(t("pickAdded", { path }));
  }

  function editError(text) {
    S.edit.err = text;
    renderSettings();
    announce(text);
  }

  // フォルダを変える前に、何が変わるかをサーバーに確かめる(書き換えない)
  async function checkFolders() {
    const ed = S.edit;
    if (!ed || S.sending || S.dead) return;
    const folders = pickedList();
    if (!folders.length) return editError(t("pickNone"));
    S.sending = "check";
    ed.err = null;
    ed.note = null;
    renderSettings();
    let r = null;
    let fail = null;
    try {
      r = await post("/api/index", { action: "folders", folders, dry_run: true });
    } catch (e) {
      fail = e;
    }
    S.sending = "";
    if (S.edit !== ed) return;
    if (fail) {
      if (sendFailed(fail)) return;
      return editError(actErrorText(fail));
    }
    if (r.result === "unchanged") {
      ed.note = t("foldSame");
      renderSettings();
      focusAct("fold-check");
      announce(ed.note);
      return;
    }
    ed.plan = r.plan || {};
    ed.sent = folders;
    renderSettings();
    focusAct("fold-apply");
    announce(t("planLead"));
  }

  function createIndex(d) {
    if (d.preset) return startIndex("create");
    const folders = pickedList();
    if (!folders.length) return editError(t("pickNone"));
    return startIndex("create", folders);
  }

  function planNames(list) {
    const p = para("led-mono", (list || []).map((x) => x.root || x.id).join(LANG === "ja" ? "、" : ", "));
    return p;
  }

  function planBox(plan) {
    const box = el("div", "plan");
    box.append(el("p", "set-ask", t("planLead")));
    const dl = el("dl", "led");
    if ((plan.add || []).length) dl.append(ledRow("planAdd", [planNames(plan.add)]));
    if ((plan.remove || []).length) dl.append(ledRow("planRemove", [planNames(plan.remove), para("led-sub", t("planRemoveSub"))]));
    if ((plan.keep || []).length) dl.append(ledRow("planKeep", [planNames(plan.keep)]));
    box.append(dl);
    return box;
  }

  // 索引がまだ無いときの面: フォルダを選んで、索引を作る
  function createSection(d) {
    const s = section("create", "setCreateH", "setCreateLead");
    const run = S.dead ? null : runOf(S.status);
    const off = !!run || !!S.sending || !!S.dead;
    const dl = el("dl", "led");
    const now = ledRow("setState", setNowNodes());
    now.lastChild.id = "set-now";
    dl.append(now);
    const last = lastJobRow();
    if (last) dl.append(last);
    s.append(dl);
    const body = el("div", "set-do");
    let can = true;
    if (d.preset) {
      // 設定ファイルがあるときは、そこに書いてあるフォルダで作る
      if (d.preset.error) {
        can = false;
        body.append(flagLine("err", "error", t("setPresetError")), para("led-path", d.preset.config || ""));
        if (LANG === "ja") body.append(para("led-sub", d.preset.error));
      } else {
        body.append(el("p", "set-ask", t("setPresetLead")), para("led-path", d.preset.config || ""),
          planNames((d.preset.sources || []).map((x) => ({ root: x.folder || x.id }))));
      }
    } else {
      body.append(folderPicker(d));
    }
    if (S.edit && S.edit.err) body.append(flagLine("err", "error", S.edit.err));
    if (S.actErr) body.append(flagLine("err", "error", S.actErr));
    body.append(
      actsRow(
        actButton("idx-create", "actCreate", { primary: true, big: true, disabled: off || !can }),
        run && run.here ? actButton("idx-stop", "actStop", { big: true, disabled: !!S.sending }) : null,
      ),
      hintLine("setCreateNote", run),
    );
    s.append(body, moreBox("create", "setMore", [ledRow("setPlace", [para("led-path", d.index_place || "")])]));
    return s;
  }

  function sourcesSection(d) {
    const ed = S.edit && S.edit.mode === "folders" ? S.edit : null;
    const run = S.dead ? null : runOf(S.status);
    const off = !!run || !!S.sending || !!S.dead;
    const s = section("sources", "setSourcesH", "setSourcesLead",
      ed || (d.index && d.index.snapshot) ? null : actButton("fold-edit", "foldEdit", { disabled: off }));
    if (ed) {
      const body = el("div", "set-do is-first");
      if (ed.plan) {
        body.append(planBox(ed.plan));
        if (ed.err) body.append(flagLine("err", "error", ed.err));
        body.append(actsRow(
          actButton("fold-apply", "foldApply", { primary: true, disabled: off }),
          actButton("fold-back", "foldBack", { disabled: !!S.sending }),
          actButton("fold-cancel", "actCancel", { disabled: !!S.sending }),
        ));
        if (run) body.append(el("p", "set-hint", t("actBusy")));
      } else {
        body.append(folderPicker(d));
        if (ed.err) body.append(flagLine("err", "error", ed.err));
        if (ed.note) body.append(flagLine("warn", "info", ed.note));
        body.append(actsRow(
          actButton("fold-check", "foldCheck", { primary: true, disabled: !!S.sending || !!S.dead }),
          actButton("fold-cancel", "actCancel", { disabled: !!S.sending }),
        ));
      }
      s.append(body);
      return s;
    }
    const table = el("table", "srcs");
    const head = el("tr");
    head.append(el("th", null, t("colFolder")), el("th", "n", t("colFiles")), el("th", "n", t("colPassages")));
    for (const th of head.children) th.scope = "col";
    const thead = el("thead");
    thead.append(head);
    const body = el("tbody");
    for (const src of d.sources || []) {
      const tr = el("tr");
      const name = el("th", "src");
      name.scope = "row";
      const line = el("div", "src-name");
      const label = el("span", "src-id", src.id);
      label.setAttribute("translate", "no");
      line.append(label);
      // 場所は、作業フォルダからの相対(外にあるフォルダは絶対パス)。名前と同じなら、くり返さない
      const place = src.folder || src.root || "";
      name.append(line);
      if (place && place !== src.id) name.append(para("led-path", place));
      if (!src.exists) name.append(flagLine("err", "missing", t("srcMissing")));
      if (!src.in_config) name.append(flagLine("warn", "stale", t("srcRemoved")));
      else if (src.files === null || src.files === undefined) name.append(flagLine("warn", "info", t("srcNotIndexed")));
      const num = (v) => el("td", "n", v === null || v === undefined ? "—" : NF.format(v));
      tr.append(name, num(src.files), num(src.passages));
      body.append(tr);
    }
    table.append(thead, body);
    s.append(table);
    return s;
  }

  function stateDot(kind) {
    const n = el("span", "dot is-" + kind);
    n.setAttribute("aria-hidden", "true");
    return n;
  }

  function modelSection(d) {
    const s = section("model", "setModelH", "setModelLead");
    const e = d.embedding || {};
    const st = S.status;
    const dl = el("dl", "led");
    if (st && !st.no_index) {
      const state = st.embedding.state;
      const why = st.embedding.cause === "memory" ? modesWhy(st)
        : state === "unavailable" && LANG === "ja" && st.embedding.reason ? st.embedding.reason : "";
      const line = el("p", "led-strong");
      line.append(stateDot(state === "ready" ? "ok" : state === "loading" ? "wait" : "off"),
        el("span", null, t("emb_" + state)));
      dl.append(ledRow("setSemantic", [line, why ? para("led-sub", why) : null]));
    }
    const m = e.model;
    const details = [];
    if (!e.enabled) {
      dl.append(ledRow("setModel", [t("setEmbOff")]));
    } else if (!m || m.error) {
      dl.append(ledRow("setModel", [
        flagLine("err", "error", t("setModelError")),
        m && m.error && LANG === "ja" ? para("led-sub", m.error) : null,
      ]));
    } else {
      const folderKey = "modelFolder_" + m.folder_source;
      dl.append(
        ledRow("setModel", [
          para("led-mono", m.name),
          m.installed ? null : flagLine("warn", "stale", t("setModelAway")),
        ]),
        ledRow("setCompute", [
          e.provider ? t("setComputeGpu", { provider: providerName(e.provider) })
            : t(e.device === "cpu" ? "setComputeCpuForced" : "setComputeCpu"),
        ]),
      );
      details.push(
        ledRow("setModelInfo", [t("setModelMeta", {
          rev: m.revision || t("unknown"),
          license: m.license || t("unknown"),
          dim: m.dim ? NF.format(m.dim) : t("unknown"),
        })]),
        ledRow("setModelFolder", [
          para("led-path", m.folder || ""),
          hasText(folderKey) ? para("led-sub", t(folderKey)) : null,
        ]),
      );
    }
    const differs = !!(e.enabled && m && m.name && e.index_model && e.index_model !== m.name);
    if (!d.no_index) {
      const row = ledRow("setIndexModel", [
        e.index_model ? para("led-mono", e.index_model) : t("setIndexModelNone"),
        differs ? flagLine("warn", "stale", t("setIndexModelDiffers")) : null,
      ]);
      // 索引を作ったモデルと今のモデルが違うときだけ、畳まずに出す
      if (differs) dl.append(row);
      else details.push(row);
    }
    s.append(dl);
    if (e.enabled && m && !m.error && !m.installed) s.append(modelGetBox(d, m));
    const acts = modelActs(d);
    if (acts) s.append(acts);
    if (details.length) s.append(moreBox("model", "setMore", details));
    return s;
  }

  // ---- モデルのフォルダの指定(この PC の設定に覚える。取得はしない)

  function radioItem(group, value, checked, disabled, nodes) {
    const lab = el("label", "fold-i" + (disabled ? " is-off" : ""));
    const box = el("input");
    box.type = "radio";
    box.name = group;
    box.value = value;
    box.dataset.k = group + ":" + value;
    box.checked = checked;
    box.disabled = disabled;
    const text = el("span", "fold-t");
    for (const n of nodes) {
      if (n) text.append(n);
    }
    lab.append(box, text);
    return lab;
  }

  function noteList(notes) {
    // 中身は、サーバーが返した日本語の文。英語の画面でも、何が気になるのかは見せる(読み上げの言語を合わせる)
    const ul = el("ul", "set-notes");
    if (LANG !== "ja") ul.lang = "ja";
    for (const n of notes || []) ul.append(el("li", null, n));
    return ul;
  }

  function startModelEdit(d) {
    const e = (d && d.embedding) || {};
    const models = e.models || [];
    const now = e.model && e.model.name;
    const pick = models.find((m) => m.name === now) || models.find((m) => m.default) || models[0];
    const name = pick ? pick.name : "";
    S.model = { name, folder: (e.remembered || {})[name] || "", touched: false, notes: null, err: null };
    S.modelMsg = null;
    S.ask = "";
  }

  function modelPicker(e, off) {
    const ed = S.model;
    const box = el("fieldset", "fold");
    box.append(el("legend", "fold-h", t("modelPickH")));
    const list = el("ul", "fold-l is-rows");
    for (const m of e.models || []) {
      const name = el("span", "fold-n mono", m.name);
      name.setAttribute("translate", "no");
      const meta = t("modelMeta", { license: m.license || t("unknown"), size: NF.format(m.size_mb || 0) })
        + (m.default ? t("modelDefault") : "");
      const li = el("li");
      li.append(radioItem("model", m.name, ed.name === m.name, off, [
        name, el("span", "fold-sub", meta), LANG === "ja" && m.note ? el("span", "fold-sub", m.note) : null,
      ]));
      list.append(li);
    }
    box.append(list);
    const add = el("div", "fold-add");
    const label = el("label", "fold-add-l", t("modelFolderLabel"));
    label.htmlFor = "model-path";
    const row = el("div", "fold-add-r");
    const input = el("input", "fold-path");
    input.type = "text";
    input.id = "model-path";
    input.name = "model-folder";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("autocapitalize", "off");
    input.setAttribute("aria-describedby", "model-path-hint");
    input.dataset.k = "model-path";
    input.value = ed.folder;
    input.disabled = off;
    if (ed.err) input.setAttribute("aria-invalid", "true");
    row.append(input);
    const hint = el("p", "set-hint", t("modelFolderHint"));
    hint.id = "model-path-hint";
    add.append(label, row, hint);
    box.append(add);
    return box;
  }

  function modelActs(d) {
    const e = d.embedding || {};
    if (!e.enabled || !(e.models || []).length) return null;
    const run = S.dead ? null : runOf(S.status);
    const off = !!run || !!S.sending || !!S.dead;
    const ed = S.model;
    const wrap = el("div", "set-do");
    if (ed && ed.notes) {
      // 確かめると、気になる点があった。覚えるかを、同じ場所で尋ねる
      wrap.append(el("p", "set-ask", t("modelWarn")));
      wrap.append(noteList(ed.notes));
      if (ed.err) wrap.append(flagLine("err", "error", ed.err));
      wrap.append(actsRow(
        actButton("model-yes", "modelUseAnyway", { primary: true, disabled: off }),
        actButton("model-back", "foldBack", { disabled: !!S.sending }),
        actButton("model-cancel", "actCancel", { disabled: !!S.sending }),
      ));
    } else if (ed) {
      wrap.append(modelPicker(e, off));
      if (ed.err) wrap.append(flagLine("err", "error", ed.err));
      wrap.append(
        actsRow(
          actButton("model-use", "modelUse", { primary: true, disabled: off }),
          actButton("model-cancel", "actCancel", { disabled: !!S.sending }),
        ),
        el("p", "set-hint", t(S.sending === "model" ? "modelChecking" : (run ? "actBusy" : "modelUseHint"))),
      );
    } else if (S.ask === "forget" && !run) {
      wrap.append(
        el("p", "set-ask", t("askForget")),
        actsRow(actButton("model-forget-yes", "modelForgetYes", { primary: true, disabled: off }),
          actButton("model-ask-cancel", "actCancel")),
      );
    } else {
      const mine = !!(e.model && e.model.folder_source === "user");
      wrap.append(actionRow("rowModel", el("p", "set-hint", t(run ? "actBusy" : "modelEditHint")),
        actButton("model-edit", "modelEdit", { disabled: off }),
        mine ? actButton("model-forget", "modelForget", { disabled: off }) : null));
    }
    if (S.modelMsg) {
      const ok = el("p", "led-flag");
      ok.append(icon("check"), el("span", null, S.modelMsg.text));
      wrap.append(ok);
      if ((S.modelMsg.notes || []).length) wrap.append(noteList(S.modelMsg.notes));
    }
    return wrap;
  }

  // 操作の誤りを受ける。閉じた状態にしたら true
  function sendFailed(fail) {
    if (fail.code === "network") {
      lostServer();
      return true;
    }
    if (fail.status === 403 && fail.code !== "not_from_page") {
      goDead("forbidden");
      return true;
    }
    return false;
  }

  async function useModel(yes) {
    const ed = S.model;
    if (!ed || S.sending || S.dead) return;
    const folder = ed.folder.trim();
    if (!folder) {
      ed.err = t("modelNeedFolder");
      renderSettings();
      focusAct("model-path");
      announce(ed.err);
      return;
    }
    S.sending = "model";
    ed.err = null;
    S.modelMsg = null;
    renderSettings();
    let r = null;
    let fail = null;
    try {
      r = await post("/api/model", { action: "use", folder, model: ed.name, yes: !!yes });
    } catch (e) {
      fail = e;
    }
    S.sending = "";
    if (fail) {
      if (sendFailed(fail)) return;
      ed.err = actErrorText(fail);
      renderSettings();
      focusAct(ed.notes ? "model-back" : "model-path");
      announce(ed.err);
      return;
    }
    if (!r.saved) {
      ed.notes = r.notes || [];
      renderSettings();
      focusAct("model-back");
      announce(t("modelWarn"));
      return;
    }
    S.model = null;
    S.modelMsg = { text: t("modelSaved", { name: r.name }), notes: LANG === "ja" ? r.notes || [] : [] };
    await loadStatus(false);
    await loadSettings();
    focusAct("model-edit");
    announce(S.modelMsg ? S.modelMsg.text : "");
  }

  async function forgetModel() {
    if (S.sending || S.dead) return;
    const m = S.settings && S.settings.embedding ? S.settings.embedding.model : null;
    S.sending = "model";
    S.modelMsg = null;
    renderSettings();
    let r = null;
    let fail = null;
    try {
      r = await post("/api/model", { action: "forget", model: m && m.name ? m.name : "" });
    } catch (e) {
      fail = e;
    }
    S.sending = "";
    S.ask = "";
    if (fail) {
      if (sendFailed(fail)) return;
      S.modelMsg = null;
      S.settingsErr = actErrorText(fail);
      renderSettings();
      announce(S.settingsErr);
      return;
    }
    S.modelMsg = { text: t(r.forgotten ? "modelForgotten" : "modelNothing"), notes: [] };
    await loadStatus(false);
    await loadSettings();
    focusAct("model-edit");
    announce(S.modelMsg ? S.modelMsg.text : "");
  }

  // ---- この PC の用意(setup)。Python のパッケージを入れる。用意の前の画面では、これだけを出す

  function liveSetup(d) {
    return (S.status && S.status.setup) || (d ? d.setup : null) || null;
  }

  function setupNowNodes(su) {
    const job = su.job;
    if (job && job.state === "running") {
      const out = [el("p", "led-strong", t("prog_setup"))];
      const phase = phaseText(job.progress);
      if (phase) out.push(el("p", "led-sub", phase));
      return out;
    }
    const key = "setupWhy_" + (su.reason || "not_set_up");
    return [el("p", null, t(hasText(key) ? key : "setupWhy_not_set_up"))];
  }

  // 前の用意(この画面から始めたもの)が、うまく終わらなかったとき
  function lastSetupRow(su) {
    const job = su.job;
    if (!job || job.state === "running" || job.result === "ok") return null;
    const stopped = job.result === "stopped" || job.state === "stopped";
    const when = el("span", "num", formatTime(job.finished || job.started));
    const line = fill(el("p"), stopped ? "jobDied" : "jobFailed", { when });       // 用意には、止める操作が無い
    const nodes = [flagLine(stopped ? "warn" : "err", stopped ? "info" : "error", line.textContent)];
    if (!stopped && job.message) nodes.push(logLine(job.message));
    nodes.push(para("led-path", su.log || ""));
    return ledRow("setupLast", nodes);
  }

  function computePicker(su, off) {
    const gpu = S.setup.gpu !== null ? S.setup.gpu : !!su.gpu;
    const box = el("fieldset", "fold");
    box.append(el("legend", "fold-h", t("setupCompute")));
    const list = el("ul", "fold-l");
    const item = (value, on, nameKey, subKey) => {
      const li = el("li");
      li.append(radioItem("compute", value, on, off, [el("span", "fold-n", t(nameKey)), el("span", "fold-sub", t(subKey))]));
      return li;
    };
    list.append(item("cpu", !gpu, "setupCpu", "setupCpuSub"), item("gpu", gpu, "setupGpu", "setupGpuSub"));
    box.append(list);
    return box;
  }

  // 用意の前の画面: 用意を始める
  function setupFirst(d) {
    const su = liveSetup(d);
    const s = section("setup", "setSetupH");
    if (!su) {
      s.append(flagLine("err", "error", t("err_not_managed")));
      return s;
    }
    const run = !!(su.job && su.job.state === "running");
    const off = run || !!S.sending || !!S.dead;
    s.append(el("p", "set-lead", t("setupLead")));
    const dl = el("dl", "led");
    const now = ledRow("setState", setupNowNodes(su));
    now.lastChild.id = "setup-now";
    dl.append(now, ledRow("setupHome", [para("led-path", su.home || "")]));
    const last = lastSetupRow(su);
    if (last) dl.append(last);
    s.append(dl);
    const body = el("div", "set-do");
    if (su.gpu_supported) body.append(computePicker(su, off));
    if (S.setup.err) body.append(flagLine("err", "error", S.setup.err));
    body.append(
      actsRow(actButton("setup-start", "setupStart", { primary: true, big: true, disabled: off })),
      el("p", "set-hint", t(S.sending === "setup" ? "actSending" : (run ? "setupRunning" : "setupNote"))),
    );
    s.append(body);
    return s;
  }

  // 用意が済んでいる画面: 今の様子と、CPU 用・GPU 用の入れ替え
  // 用意が済んでいる画面: 状態の 1 行だけを出し、パッケージ・置き場・CPU 用と GPU 用の入れ替えは「詳しく」に畳む
  function setupSection(d) {
    const su = liveSetup(d);
    if (!su) return null;
    const s = section("setup", "setSetupH");
    const dl = el("dl", "led");
    const ready = el("p");
    ready.append(stateDot("ok"), el("span", null, su.python ? t("setupReadyPy", { py: su.python }) : t("setupReady")));
    dl.append(ledRow("setState", [ready]));
    const last = lastSetupRow(su);
    if (last) dl.append(last);
    s.append(dl);
    const rows = [
      ledRow("setupPackage", [t(su.gpu ? "setupPkgGpu" : "setupPkgCpu")]),
      ledRow("setupHome", [para("led-path", su.home || "")]),
    ];
    if (!su.managed) {
      s.append(moreBox("setup", "setMore", rows,
        el("p", "set-foot", t(su.kind === "local_venv" ? "setupKind_local_venv" : "setupKind_custom"))));
      return s;
    }
    if (!su.gpu_supported) {
      s.append(moreBox("setup", "setMore", rows));
      return s;
    }
    const run = S.dead ? null : runOf(S.status);
    const off = !!run || !!S.sending || !!S.dead;
    // 入れ替えを確かめている間と、誤りがあるときは、開いておく
    if (S.ask === "swap" || S.setup.err) S.open.add("setup");
    const wrap = el("div", "set-do");
    if (S.ask === "swap" && !run) {
      wrap.append(
        el("p", "set-ask", t(su.gpu ? "askToCpu" : "askToGpu")),
        actsRow(actButton("setup-swap-yes", "setupSwapYes", { primary: true, disabled: off }),
          actButton("setup-cancel", "actCancel")),
      );
    } else {
      wrap.append(actionRow("setupCompute", el("p", "set-hint", t(S.sending === "setup" ? "actSending" : (run ? "actBusy" : "setupSwapHint"))),
        actButton("setup-swap", su.gpu ? "setupToCpu" : "setupToGpu", { disabled: off })));
    }
    if (S.setup.err) wrap.append(flagLine("err", "error", S.setup.err));
    s.append(moreBox("setup", "setMore", rows, wrap));
    return s;
  }

  // 用意を始める(用意の前の画面)・やり直しを頼む(済んでいる画面。サーバーが入れ替わって、用意が始まる)
  async function startSetup(gpu) {
    if (S.sending || S.dead) return;
    const su = liveSetup(S.settings);
    const body = {};
    if (su && su.gpu_supported) body.gpu = typeof gpu === "boolean" ? gpu : (S.setup.gpu !== null ? S.setup.gpu : !!su.gpu);
    S.sending = "setup";
    S.setup.err = null;
    renderSettings();
    let r = null;
    let fail = null;
    try {
      r = await post("/api/setup", body);
    } catch (e) {
      fail = e;
    }
    S.sending = "";
    S.ask = "";
    if (fail) {
      if (sendFailed(fail)) return;
      S.setup.err = actErrorText(fail);
      renderSettings();
      announce(S.setup.err);
      return;
    }
    if (r.restarting) S.graceUntil = Date.now() + GRACE_MS;
    await loadStatus(false);
    if (S.view === "settings") {
      renderSettings();
      if (focusLost()) $("setv").focus({ preventScroll: true });
    }
  }

  // ---- はじめの案内(用意か索引がまだの状態で開いたとき)。いま何をするかを 1 枠で出す(手順の一覧は出さない)。
  // 索引ができた後は、検索に移るまで「検索を始める」を出す

  function guideAt(d) {
    if (d.runtime === false) return "setup";
    if (d.no_index) return "index";
    return S.firstRun ? "done" : "";
  }

  function modelReady(d) {
    const e = d.embedding || {};
    return !!(e.enabled && e.model && !e.model.error && e.model.installed);
  }

  function guideSection(d) {
    const at = guideAt(d);
    if (!at) return null;
    const run = S.dead ? null : runOf(S.status);
    const su = liveSetup(d);
    const setupRun = !!(su && su.job && su.job.state === "running") || !!(run && run.kind === "setup");
    const buildRun = !!(run && run.kind === "build");
    let lead = "guideLeadDone";
    if (at === "setup") lead = setupRun ? "guideLeadSetupRun" : "guideLeadSetup";
    else if (at === "index") lead = buildRun ? "guideLeadIndexRun" : "guideLeadIndex";
    const s = el("section", "guide is-" + at);
    s.setAttribute("aria-label", t("guideH"));
    const body = el("div", "guide-b");
    body.append(el("p", "guide-h", t(at === "done" ? "guideDoneH" : "guideH")), el("p", "guide-t", t(lead)));
    if (at === "done" && !modelReady(d)) body.append(el("p", "guide-t", t("guideLeadDoneNoModel")));
    s.append(body);
    if (at === "done") s.append(actButton("to-search", "guideGo", { primary: true }));
    return s;
  }

  // モデルがこの PC に無いとき: 意味の検索を足す道(取得はしない。入手先・ライセンス・コマンドを出し、写せるようにする)
  function modelGetBox(d, m) {
    const e = d.embedding || {};
    const info = (e.models || []).find((x) => x.name === m.name) || null;
    const box = el("div", "set-do get");
    box.append(el("p", "set-ask led-strong", t("modelGetH")), el("p", "set-ask", t("modelGetLead")));
    const dl = el("dl", "led get-led");
    if (info && info.url) dl.append(ledRow("modelGetSource", [para("led-path", info.url)]));
    if (info) {
      dl.append(ledRow("modelGetLicense", [info.license || t("unknown")]));
      if (info.size_mb) dl.append(ledRow("modelGetSize", [el("p", "num", sizeText(info.size_mb * 1e6))]));
    }
    if (e.download_command) {
      const cmd = el("code", "cmd", e.download_command);
      cmd.setAttribute("translate", "no");
      dl.append(ledRow("modelGetCmd", [cmd]));
    }
    box.append(dl);
    if (e.download_command) {
      box.append(actsRow(actButton("copy-cmd", "modelGetCopy")));
      if (S.cmdMsg) {
        if (S.cmdMsg.ok) {
          const ok = el("p", "led-flag");
          ok.append(icon("check"), el("span", null, S.cmdMsg.text));
          box.append(ok);
        } else {
          box.append(flagLine("warn", "info", S.cmdMsg.text));
        }
      }
    }
    box.append(el("p", "set-hint", t(d.no_index ? "modelGetAfterNoIndex" : "modelGetAfter")),
      el("p", "set-hint", t("modelGetHere")));
    return box;
  }

  async function copyCommand() {
    const e = S.settings && S.settings.embedding;
    const cmd = e ? e.download_command : "";
    if (!cmd) return;
    const ok = await copyText(cmd);
    S.cmdMsg = { ok, text: t(ok ? "modelGetCopied" : "modelGetCopyFail") };
    renderSettings();
    announce(S.cmdMsg.text);
  }

  function renderSettings() {
    const box = $("setv");
    const a = document.activeElement;
    const onStop = !!a && box.contains(a) && a.dataset.act === "idx-stop";
    keepFocus(box, () => drawSettings(box));
    // 「止める」は、走っていたものが終わると消える。そこに focus があったら、次に押すもの(更新)へ移す(body に落とさない)
    if (onStop && focusLost()) focusAct("idx-update");
  }

  function drawSettings(box) {
    // 押した直後の開閉(toggle の知らせはまだ来ていない)も、描き直す前に覚える
    for (const d of box.querySelectorAll("details.more[data-key]")) {
      if (d.open) S.open.add(d.dataset.key);
      else S.open.delete(d.dataset.key);
    }
    const inner = el("div", "setv-in");
    box.replaceChildren(inner);
    if (S.dead) inner.append(closedPanel());
    if (S.settingsErr && !S.dead) inner.append(note("error", "error", S.settingsErr));
    const d = S.settings;
    if (!d) {
      if (!S.dead && !S.settingsErr) inner.append(el("p", "set-wait", t("setLoading")));
      return;
    }
    const guide = guideSection(d);
    if (guide) inner.append(guide);
    if (d.runtime === false) {
      // 用意の前の画面: 手順と、用意の面だけ(索引とモデルは、用意が済むと出る)
      const only = el("div", "set-col");
      only.append(setupFirst(d));
      inner.append(only);
      return;
    }
    const col = el("div", "set-col");
    if (d.no_index) {
      if (!d.preset && !(S.edit && S.edit.mode === "create")) startEdit("create", d);
      col.append(createSection(d));
    } else {
      if (S.edit && S.edit.mode === "create") S.edit = null;
      col.append(indexSection(d), sourcesSection(d));
    }
    col.append(modelSection(d));
    const setup = setupSection(d);
    if (setup) col.append(setup);
    inner.append(col);
  }

  function formatTime(iso) {
    if (!iso) return "—";
    const fixed = String(iso).replace(/([+-]\d{2})(\d{2})$/, "$1:$2");
    const d = new Date(fixed);
    if (isNaN(d.getTime())) return String(iso);
    const now = new Date();
    const opts = { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false };
    if (d.getFullYear() !== now.getFullYear()) opts.year = "numeric";
    return new Intl.DateTimeFormat(LANG === "ja" ? "ja-JP" : "en-US", opts).format(d);
  }

  // ---- 方法の切り替え

  // 方法の呼び名(画面に出す名前)。API と URL では hybrid などの名前のまま
  function modeName(m) {
    return hasText("modeName_" + m) ? t("modeName_" + m) : String(m);
  }

  // 使えない方法と、そのわけの文。どれも使えるときは ""。サーバーの文(reason)は、日本語だけ
  function modesWhy(st) {
    const off = MODES.filter((m) => !st.modes.includes(m));
    if (!off.length) return "";
    const { state, cause, reason } = st.embedding;
    const key = state === "loading" ? "modeWhyLoading" : cause === "memory" ? "modeWhyMemory" : "modeWhyUnavailable";
    const text = t(key, { modes: off.map(modeName).join(t("listSep")) });
    return state === "unavailable" && LANG === "ja" && reason ? text + "。" + reason : text;
  }

  function renderModes() {
    const box = $("mode");
    const st = S.status;
    const usable = st ? st.modes : MODES;       // 状態を読む前は、どれも使えないとは書かない
    // 選択肢は初めの 1 回だけ作り、あとは属性だけを替える(読み込み中は 2 秒ごとに呼ばれる。作り直すと、
    // 開いていた選択肢が閉じる)
    if (box.options.length !== MODES.length) {
      box.replaceChildren();
      for (const m of MODES) {
        const o = el("option", null, modeName(m));
        o.value = m;
        o.title = t("modeTip_" + m);
        box.append(o);
      }
    }
    // 値は、違うときだけ書く(開いている選択肢の、キーボードの位置を戻さない)
    for (const o of box.options) {
      const off = !usable.includes(o.value);
      if (o.disabled !== off) o.disabled = off;
    }
    if (box.value !== S.mode) box.value = S.mode;
    box.title = t("modeTip_" + S.mode);
    box.disabled = !!S.dead;
    const why = $("mode-why");
    why.textContent = st ? modesWhy(st) : "";
    why.hidden = !why.textContent;
    if (why.hidden) box.removeAttribute("aria-describedby");
    else box.setAttribute("aria-describedby", "mode-why");
  }

  // focusAfter: 結果の中のボタン(「〜で引く」)から選んだとき。押したボタンは描き直しで消えるので、結果に移す
  function pickMode(m, focusAfter) {
    const usable = S.status ? S.status.modes : ["keyword"];
    if (!usable.includes(m)) {
      announce($("mode-why").textContent || t("modeWhyUnavailable", { modes: modeName(m) }));
      renderModes();
      return;
    }
    if (m === S.mode && S.modePicked) return;
    S.mode = m;
    S.modePicked = true;
    renderModes();
    const q = S.pendingQ || S.q;
    if (q) search(q, { keepSel: false, focusAfter: !!focusAfter });
  }

  // ---- フォルダの絞り込み(結果の上の行の右端の、開いて選ぶ一覧。フォルダが 2 つ以上のときだけ)

  function renderFilter() {
    const box = $("filter");
    const wrap = $("filter-d");
    const sources = (S.status && S.status.index && S.status.index.sources) || [];
    wrap.hidden = sources.length < 2 || !!(S.status && S.status.no_index);
    const sum = $("filter-s");
    const label = S.active.size >= sources.length ? t("filterSumAll")
      : (S.active.size === 1 ? Array.from(S.active)[0] : t("filterSumSome", { n: NF.format(S.active.size) }));
    sum.replaceChildren(el("span", "filter-v", label), icon("chevron"));
    sum.setAttribute("aria-label", t("filterLabel") + ": " + label);
    keepFocus(box, () => {
      box.replaceChildren();
      for (const s of sources) {
        const on = S.active.has(s.id);
        const item = button("filt");
        const name = el("span", "filt-n", s.id);
        name.translate = false;
        item.append(icon("check"), name, el("span", "filt-c num", NF.format(s.files || 0)));
        item.title = t("filterTip", { folder: s.folder || s.root || s.id, files: NF.format(s.files || 0) });
        item.dataset.source = s.id;
        item.setAttribute("aria-pressed", String(on));
        if (S.dead) item.disabled = true;
        box.append(item);
      }
      if (S.active.size < sources.length) {
        const all = button("filt-all", t("filterAll"));
        all.dataset.all = "1";
        if (S.dead) all.disabled = true;
        box.append(all);
      }
    });
  }

  function toggleSource(id) {
    if (S.active.has(id)) {
      if (S.active.size === 1) {
        announce(t("filterKeepOne"));
        return;
      }
      S.active.delete(id);
    } else {
      S.active.add(id);
    }
    afterFilter(id);
  }

  function allSources() {
    const fromFilter = !!(document.activeElement && document.activeElement.closest && document.activeElement.closest("#filter"));
    S.active = new Set(S.sourceIds);
    // 結果の中の「すべてのフォルダ」から押したときは、押したボタンが消えるので、引いた後に結果へ移す
    afterFilter(fromFilter ? S.sourceIds[0] : null, !fromFilter);
  }

  // 絞り込みを替えたら描き直す(押したボタンに、focus を戻す)
  function afterFilter(focusId, focusAfter) {
    renderFilter();
    if (focusId) {
      const again = $("filter").querySelector('[data-source="' + CSS.escape(focusId) + '"]')
        || $("filter").querySelector("button");
      if (again) again.focus();
    }
    announce(t("filterNow", { list: Array.from(S.active).join(", ") }));
    const q = S.pendingQ || S.q;
    if (q) search(q, { keepSel: false, focusAfter: !!focusAfter });
  }

  function filtered() {
    return S.active.size < S.sourceIds.length;
  }

  // ---- 検索

  async function search(raw, opts) {
    const o = opts || {};
    const q = String(raw || "").trim();
    if (!q) {
      $("q").focus();
      queryMsg(t("needQuery"));
      return;
    }
    queryMsg("");
    if (S.dead) return;
    const st = S.status;
    if (new TextEncoder().encode(q).length > maxQueryBytes()) {
      S.err = t("err_query_too_long", { max: NF.format(maxQueryBytes()) });
      renderNotes();
      announce(S.err);
      return;
    }
    const topK = o.topK || (st ? st.top_k.default : 20);
    const params = new URLSearchParams({ q, mode: S.mode, top_k: String(topK) });
    if (filtered()) for (const id of S.active) params.append("source", id);
    const seq = ++S.seq;
    S.pendingQ = q;                          // 答えを待つ間に方法やフォルダを替えたら、この問いで引き直す
    const typed = $("q").value;              // 答えを待つ間に打ち直したら、その字を書き戻さない
    setBusy(true);
    let r;
    try {
      r = await api("/api/search?" + params.toString());
    } catch (e) {
      if (seq !== S.seq) return;
      setBusy(false);
      renderCount();                 // 「引いています…」を、前の結果の件数に戻す
      handleFail(e);
      return;
    }
    if (seq !== S.seq) return;
    setBusy(false);
    const was = o.keepSel && S.sel >= 0 ? S.items[S.sel] : null;
    const seen = new Set(S.items.map(passageKey));
    S.q = q;
    S.resp = r;
    S.topK = topK;
    S.items = byFile(Array.isArray(r.passages) ? r.passages : []);
    // 選んでいた箇所は、並びが替わっても同じ箇所を選んだままにする(無くなっていたら 1 件目)
    const keep = was ? S.items.findIndex((p) => passageKey(p) === passageKey(was)) : -1;
    S.sel = S.items.length ? Math.max(0, keep) : -1;
    // もっと見る: 足された箇所のうち、並びで最初のもの
    const added = o.more ? S.items.findIndex((p) => !seen.has(passageKey(p))) : -1;
    S.err = null;
    S.offer = null;
    if ($("q").value === typed && typed.trim() !== q) $("q").value = q;
    remember(q);
    writeHash();
    renderAll();
    if (S.items.length) {
      const p = S.items[0];
      announce(t("announceResults", { n: NF.format(S.items.length), first: p.source + " " + p.path + " " + rangeText(p) }));
    } else {
      announce(t("zeroTitle", { q }));
    }
    if (o.more && added >= 0) {
      focusRow(added);                                 // もっと見る: 足された 1 件目へ
    } else if (o.focusAfter || focusLost()) {
      // 押したボタン(最近の問い・言い換え・引き直す・〜で引く)は描き直しで消える。1 位の行か、検索欄へ
      if (S.sel >= 0) focusRow(S.sel);
      else $("q").focus();
    }
    // 新しく引いたときは、結果の列を頭から見せる(前の問いで下まで送ってあっても)。狭い幅では、結果の頭を画面に
    // 入れる(1 位の行に focus を移した後に送る。先に送ると、行へ送り直されて頭がずれる)
    if (!o.keepSel) showListTop();
  }

  function passageKey(p) {
    return [p.source, p.path, p.start_line, p.end_line].join("\u0001");
  }

  // 結果をファイルごとにまとめる。ファイルの順は、そのファイルで最も上の順位の順。同じファイルの中は順位の順
  function byFile(list) {
    const order = new Map();
    for (const p of list) {
      const k = p.source + "\u0001" + p.path;
      if (!order.has(k)) order.set(k, order.size);
    }
    return list.map((p, i) => ({ p, i, f: order.get(p.source + "\u0001" + p.path) }))
      .sort((a, b) => a.f - b.f || a.i - b.i)
      .map((x) => x.p);
  }

  function showListTop() {
    $("list-body").scrollTop = 0;
    if (S.wide) return;
    const top = $("list").getBoundingClientRect().top;
    if (top < 0 || top > window.innerHeight - 80) $("list").scrollIntoView({ block: "start" });
  }

  // 検索欄の下に出す短い知らせ(空の問いなど)。空の文字で消す
  function queryMsg(text) {
    const m = $("q-msg");
    m.textContent = text;
    m.hidden = !text;
    if (text) announce(text);
  }

  function setBusy(on) {
    clearTimeout(S.busyTimer);
    const list = $("list");
    list.setAttribute("aria-busy", String(on));
    // 引いている間も、次の問いを Enter で引ける(古い答えは S.seq で捨てる)
    $("go").disabled = !!S.dead || !!(S.status && S.status.no_index);
    if (on) {
      S.busyTimer = setTimeout(() => {
        list.classList.add("is-busy");
        fill($("count"), "searching");
      }, 120);
    } else {
      list.classList.remove("is-busy");
    }
  }

  function writeHash() {
    try {
      // 選んだ方法と、絞り込んだフォルダも残す(読み込み直したとき、同じ形で引けるように)。既定のままなら
      // #q= だけ(拡張が開く URL と同じ形)。設定の表示を開いているときは、view=settings を足す
      const parts = [];
      if (S.resp && S.q) {
        parts.push("q=" + encodeURIComponent(S.q));
        if (S.modePicked) parts.push("mode=" + encodeURIComponent(S.mode));
        if (filtered()) for (const id of S.active) parts.push("source=" + encodeURIComponent(id));
      }
      if (S.view === "settings") parts.push("view=settings");
      history.replaceState(null, "", location.pathname + location.search + (parts.length ? "#" + parts.join("&") : ""));
    } catch (e) {
      // iframe などで履歴を書けないときは、URL を替えない(検索は続ける)
    }
  }

  function hashParam(name) {
    const h = location.hash.replace(/^#/, "");
    if (!h) return "";
    try {
      return new URLSearchParams(h).get(name) || "";
    } catch (e) {
      return "";
    }
  }

  function hashQuery() {
    return hashParam("q");
  }

  // #...&source=A&source=B のような絞り込み。索引にあるフォルダだけを使う(1 つも無ければ、すべて)。
  // 替わったら true
  function applyHashSources() {
    let wanted = [];
    try {
      wanted = new URLSearchParams(location.hash.replace(/^#/, "")).getAll("source");
    } catch (e) {
      wanted = [];
    }
    const known = wanted.filter((id) => S.sourceIds.includes(id));
    const next = known.length ? new Set(known) : new Set(S.sourceIds);
    const same = next.size === S.active.size && Array.from(next).every((id) => S.active.has(id));
    if (same) return false;
    S.active = next;
    renderFilter();
    return true;
  }

  // #...&mode=keyword のような方法の指定。今 使える方法なら、それを選んだことにする
  function applyHashMode() {
    const m = hashParam("mode");
    const usable = S.status ? S.status.modes : ["keyword"];
    if (!MODES.includes(m) || !usable.includes(m) || (m === S.mode && S.modePicked)) return;
    S.mode = m;
    S.modePicked = true;
    renderModes();
  }

  // ---- 最近の問い(このセッションの間だけ)

  function loadRecent() {
    try {
      const raw = sessionStorage.getItem(RECENT_KEY);
      const list = raw ? JSON.parse(raw) : [];
      if (Array.isArray(list)) return list.filter((x) => typeof x === "string").slice(0, RECENT_MAX);
    } catch (e) {
      // 使えない(iframe の制限など)ときは、この画面の中だけで覚える
    }
    return S.memRecent.slice();
  }

  function remember(q) {
    S.recent = [q].concat(S.recent.filter((x) => x !== q)).slice(0, RECENT_MAX);
    S.memRecent = S.recent.slice();
    try {
      sessionStorage.setItem(RECENT_KEY, JSON.stringify(S.recent));
    } catch (e) {
      // 覚えておけなくても、この画面の中では使える
    }
    renderRecent();
  }

  // 最近の問いは、結果が無いとき(開いた直後・0 件)だけ、結果の列の下に出す
  function renderRecent() {
    const box = $("recent");
    keepFocus(box, () => {
      box.replaceChildren();
      box.hidden = !S.recent.length || S.items.length > 0 || !!(S.status && S.status.no_index);
      if (box.hidden) return;
      box.append(el("p", "recent-k", t("recentLabel")));
      const list = el("div", "recent-l");
      for (const q of S.recent) {
        const b = button("rq", q);
        b.dataset.q = q;
        b.title = q;
        if (q === S.q) b.setAttribute("aria-current", "true");
        if (S.dead) b.disabled = true;
        list.append(b);
      }
      box.append(list);
    });
  }

  // ---- 結果を描く

  function renderAll() {
    renderCount();
    renderNotes();
    renderResults();
    renderListFoot();
    renderRecent();
  }

  function renderCount() {
    const c = $("count");
    if (!S.resp) {
      c.replaceChildren();
      return;
    }
    const ms = Number(S.resp.elapsed_ms) || 0;
    const secs = ms / 1000;
    const files = new Set(S.items.map((p) => p.source + "\u0001" + p.path)).size;
    fill(c, "countLine", {
      n: S.items.length,
      files,
      time: el("span", "num", secs < 0.01 ? secs.toFixed(3) : secs.toFixed(2)),
    });
  }

  function degradedReason() {
    const r = S.resp;
    if (!r) return null;
    if (r.fallback) return r.fallback.reason;
    const st = S.status;
    if (st && r.mode === "keyword" && !S.modePicked && st.default_mode !== "keyword" && st.embedding.state !== "ready") {
      return st.embedding.state;
    }
    return null;
  }

  function note(kind, iconName, textNode, action) {
    const n = el("div", "note is-" + kind);
    const body = el("p", "note-t");
    if (typeof textNode === "string") body.textContent = textNode;
    else body.append(textNode);
    n.append(icon(iconName), body);
    if (action) n.append(action);
    return n;
  }

  function renderNotes() {
    const box = $("notes");
    keepFocus(box, () => drawNotes(box));
  }

  function drawNotes(box) {
    box.replaceChildren();
    if (S.dead) {
      box.append(closedPanel());
      return;
    }
    if (S.err) box.append(note("error", "error", S.err));
    const r = S.resp;
    if (S.offer && S.q) {
      const b = button("btn sm", t("rerun"));
      b.dataset.act = "rerun";
      box.append(note("info", "info", t(S.offer === "ready" ? "offerReady" : "offerUpdated", { mode: modeName(S.mode) }), b));
    }
    if (!r) return;
    // 意味の検索が使えない(unavailable)ことは、方法の下(mode-why)に出ている。代わりに keyword で引いた知らせは、
    // 初めて代わったときの結果にだけ出す(読み込み中(loading)と、途中でメモリが足りなくなったとき(memory)は、次の検索では
    // 使えるかもしれないので、毎回出す)
    let reason = degradedReason();
    if (reason === "unavailable") {
      if (!S.toldUnavailable) S.toldUnavailable = r;
      if (S.toldUnavailable !== r) reason = null;
    }
    if (reason) {
      const from = (r.fallback && r.fallback.from) || (S.status && S.status.default_mode) || "hybrid";
      const key = { loading: "fbLoading", memory: "fbMemory" }[reason] ||
        (S.status && S.status.embedding.cause === "memory" ? "fbNoMemory" : "fbUnavailable");
      box.append(note("warn", "info", t(key, { from: modeName(from) })));
    }
    if (r.rerank_skipped) {
      box.append(note("warn", "info", t(r.rerank_skipped === "memory" ? "rerankMemory" : "rerankUnavailable")));
    }
    if (Array.isArray(r.added_terms) && r.added_terms.length) {
      box.append(note("info", "info", t("addedTerms", { terms: r.added_terms.join(", ") })));
    }
    const stale = S.items.filter((p) => p.stale).length;
    if (stale) box.append(note("warn", "stale", t("staleSome", { n: NF.format(stale) })));
  }

  function closedPanel() {
    const p = el("div", "closed");
    p.append(icon("power"));
    const body = el("div", "closed-b");
    body.append(el("h2", "closed-h", t(S.dead === "gone" ? "deadGoneTitle" : "deadTokenTitle")));
    body.append(el("p", null, t(S.dead === "gone" ? "deadGoneBody" : "deadTokenBody")));
    const how = el("p", "closed-how");
    fill(how, "deadHow", { a: el("code", null, "/context-find"), b: el("code", null, "ctxf ui") });
    body.append(how);
    const retry = button("btn sm", t("retry"));
    retry.dataset.act = "retry";
    body.append(retry);
    p.append(body);
    return p;
  }

  function sameFile(a, b) {
    return a.source === b.source && a.path === b.path;
  }

  function renderCols() {
    $("list").classList.toggle("has-rows", S.items.length > 0 && !S.dead);
  }

  function renderResults() {
    const box = $("results");
    box.replaceChildren();
    renderCols();
    renderRecent();
    if (!S.resp) {
      box.append(emptyState());
      renderPreview();
      return;
    }
    if (!S.items.length) {
      box.append(zeroState());
      renderPreview();
      return;
    }
    const ul = el("ul", "files");
    ul.setAttribute("aria-label", t("resultsLabel", { n: NF.format(S.items.length) }));
    let i = 0;
    while (i < S.items.length) {
      let j = i + 1;
      while (j < S.items.length && sameFile(S.items[j], S.items[i])) j++;
      ul.append(fileGroup(i, j));
      i = j;
    }
    box.append(ul);
    renderSelection();
  }

  function dirOf(path) {
    const k = path.lastIndexOf("/");
    return k < 0 ? "" : path.slice(0, k + 1);
  }

  function baseOf(path) {
    const k = path.lastIndexOf("/");
    return k < 0 ? path : path.slice(k + 1);
  }

  // 1 ファイルの見出し(ファイル名・フォルダ・件数)と、その中で当たった箇所の行
  function fileGroup(from, to) {
    const li = el("li", "file");
    const first = S.items[from];
    const head = el("p", "file-h");
    head.translate = false;
    head.title = first.source + "/" + first.path;
    head.append(el("span", "file-n", baseOf(first.path)),
      el("span", "file-d", (S.sourceIds.length > 1 ? first.source + "/" : "") + dirOf(first.path)));
    if (to - from > 1) head.append(el("span", "file-c num", NF.format(to - from)));
    li.append(head);
    const ol = el("ol", "rows");
    for (let k = from; k < to; k++) ol.append(row(k));
    li.append(ol);
    return li;
  }

  function lineCount(p) {
    return Math.max(1, (p.end_line || p.start_line) - p.start_line + 1);
  }

  function rangeText(p) {
    return p.end_line && p.end_line !== p.start_line ? p.start_line + "–" + p.end_line : String(p.start_line);
  }

  function howText(p) {
    const r = p.ranks || {};
    const k = r.keyword !== null && r.keyword !== undefined;
    const s = r.semantic !== null && r.semantic !== undefined;
    if (k && s) return t("howBoth");
    if (s) return t("howSemantic");
    if (k) return t("howKeyword");
    return "—";
  }

  function sigText(p) {
    if (p.signature) return p.signature;
    const line = String(p.text || "").split("\n").find((x) => x.trim());
    return line ? line.trim() : baseOf(p.path);
  }

  // 宣言の行の番号。宣言が passage の頭に無いとき(前に注釈がある等)も、その行を指す
  function sigLine(p) {
    if (p.signature) {
      const head = p.signature.trim().slice(0, 40);
      const at = String(p.text || "").split("\n").findIndex((x) => x.includes(head));
      if (at > 0) return p.start_line + at;
    }
    return p.start_line;
  }

  // 結果の 1 行: 行番号と、宣言(無ければ最初の行)。問いの語に印を付ける
  function row(i) {
    const p = S.items[i];
    const li = el("li", "row");
    li.dataset.i = String(i);
    const pick = button("pick");
    pick.id = "r" + i;
    pick.dataset.act = "pick";
    pick.tabIndex = -1;
    const no = el("span", "row-no num", String(sigLine(p)));
    no.setAttribute("aria-hidden", "true");
    const sig = el("code", "row-sig");
    sig.append(marked(sigText(p), termRegex()));
    sig.translate = false;
    pick.title = sigText(p);
    pick.append(no, sig);
    if (p.missing || p.stale) {
      const f = el("span", "flag is-" + (p.missing ? "missing" : "stale"));
      f.title = t(p.missing ? "flagMissing" : "flagStale");
      f.append(icon(p.missing ? "missing" : "stale"));
      pick.append(f);
    }
    const parts = [t("rowAria", { rank: p.rank || i + 1, sig: sigText(p), loc: locationOf(p), how: howText(p) })];
    if (p.missing) parts.push(t("flagMissing"));
    else if (p.stale) parts.push(t("flagStale"));
    pick.setAttribute("aria-label", parts.join(t("ariaJoin")));
    li.append(pick);
    return li;
  }

  function rowsInDom() {
    return Array.from($("results").querySelectorAll("li.row"));
  }

  function renderSelection() {
    const rows = rowsInDom();
    for (const r of rows) {
      const i = Number(r.dataset.i);
      const on = i === S.sel;
      r.classList.toggle("is-sel", on);
      const pick = r.querySelector(".pick");
      pick.tabIndex = on || (S.sel < 0 && i === 0) ? 0 : -1;
      if (on) pick.setAttribute("aria-current", "true");
      else pick.removeAttribute("aria-current");
      for (const x of r.querySelectorAll(":scope > .inplace")) x.remove();
    }
    const p = S.items[S.sel];
    const r = rows.find((x) => Number(x.dataset.i) === S.sel);
    // 狭い幅では、選んだ行の下に本文を開く(広い幅では、右の列に出す)
    if (p && r && !S.wide) {
      const box = el("div", "inplace");
      buildPreview(box, p, true);
      r.append(box);
      showFirstMark(box.querySelector(".code"));
    }
    renderPreview();
  }

  // 本文の箱(.code)の中で、問いの語に当たった最初の印が見える所まで送る(箱の外は動かさない)
  function showFirstMark(code) {
    if (!code) return;
    const m = code.querySelector("mark");
    if (!m) return;
    const line = m.closest(".ln") || m;
    const want = line.offsetTop - Math.round(code.clientHeight / 4);
    code.scrollTop = Math.max(0, want);
  }

  function renderPreview() {
    const pv = $("pv");
    pv.replaceChildren();
    if (!S.wide) return;
    const p = S.items[S.sel];
    if (!p) {
      const e = el("div", "pv-empty");
      e.append(el("p", null, t(S.resp && !S.items.length ? "pvEmptyZero" : "pvEmpty")));
      pv.append(e);
      return;
    }
    buildPreview(pv, p, false);
    showFirstMark(pv.querySelector(".code"));
  }

  // 本文の側: 場所と操作(写す・エディターで開く)の 1 行、種類とスコープの 1 行、本文
  function buildPreview(box, p, compact) {
    const top = el("div", "pv-top");
    // 長い場所は、頭のほうを省く(ファイル名と行の番号を残す)
    const loc = el("p", "pv-loc");
    const locT = el("span", null, locationOf(p));
    locT.dir = "ltr";
    loc.append(locT);
    loc.translate = false;
    loc.title = locationOf(p);
    const btns = el("div", "acts-b");
    const st = S.status;
    const editor = st && st.editor && st.editor.available;
    const copy = button("btn icon-b");
    copy.dataset.act = "copy";
    copy.title = t("copyLoc");
    copy.setAttribute("aria-label", t("copyLoc"));
    copy.append(icon("copy"));
    btns.append(copy);
    if (editor) {
      const open = button("btn sm");
      open.dataset.act = "open";
      open.append(icon("open"), el("span", null, t("openIn", { editor: st.editor.name || "VS Code" })));
      if (S.dead) open.disabled = true;
      btns.append(open);
    }
    top.append(loc, btns);
    box.append(top);
    const sub = [];
    if (p.kind && p.kind !== "lines") sub.push(kindText(p.kind));
    if (p.scope) sub.push(p.scope);
    sub.push(t("linesN", { n: NF.format(lineCount(p)) }));
    const meta = el("p", "pv-meta", sub.join(" · "));
    meta.translate = false;
    if (compact) meta.title = sigText(p);
    box.append(meta);
    box.append(el("div", "acts-out"));
    if (p.missing || p.stale) {
      const w = el("p", "pv-warn" + (p.missing ? " is-missing" : ""));
      w.append(icon(p.missing ? "missing" : "stale"), el("span", null, t(p.missing ? "warnMissing" : "warnStale")));
      box.append(w);
    }
    const code = codeBlock(p, Infinity, "code");
    code.tabIndex = 0;
    code.setAttribute("role", "region");
    code.setAttribute("aria-label", t("codeAria", { range: rangeText(p) }));
    box.append(code);
  }

  function kindText(kind) {
    const key = "kind_" + kind;
    return Object.prototype.hasOwnProperty.call(TEXT, key) ? t(key) : kind;
  }

  // ---- 本文(行番号つき。質問の語に印)

  function queryTerms() {
    const r = S.resp;
    const src = [S.q].concat(r && Array.isArray(r.added_terms) ? r.added_terms : []).join(" ");
    const found = src.match(/[A-Za-z0-9_]{2,}|[ァ-ヺー]{2,}|[㐀-鿿]{2,}/g) || [];
    const seen = new Set();
    const out = [];
    for (const w of found) {
      const k = w.toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(w);
    }
    return out.sort((a, b) => b.length - a.length).slice(0, 40);
  }

  function termRegex() {
    const terms = queryTerms();
    if (!terms.length) return null;
    return new RegExp("(" + terms.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "gi");
  }

  function marked(text, re) {
    const frag = document.createDocumentFragment();
    if (!re || !text) {
      frag.append(document.createTextNode(text));
      return frag;
    }
    let last = 0;
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m[0] === "") {
        re.lastIndex++;
        continue;
      }
      if (m.index > last) frag.append(document.createTextNode(text.slice(last, m.index)));
      frag.append(el("mark", null, m[0]));
      last = m.index + m[0].length;
    }
    if (last < text.length) frag.append(document.createTextNode(text.slice(last)));
    return frag;
  }

  function passageLines(p) {
    const lines = String(p.text || "").replace(/\r\n?/g, "\n").split("\n");
    if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();
    return lines;
  }

  function codeBlock(p, limit, cls, from) {
    const lines = passageLines(p);
    const first = Math.max(0, Math.min(from || 0, lines.length - 1));
    const shown = Math.min(lines.length - first, limit);
    const lastNo = p.start_line + first + shown - 1;
    const box = el("div", cls + " g" + Math.min(6, Math.max(2, String(lastNo).length)));
    box.translate = false;
    const re = termRegex();
    for (let k = first; k < first + shown; k++) {
      const ln = el("div", "ln");
      const no = el("span", "no", String(p.start_line + k));
      no.setAttribute("aria-hidden", "true");
      const tx = el("span", "tx");
      tx.append(marked(lines[k], re));
      ln.append(no, tx);
      box.append(ln);
    }
    return box;
  }

  // ---- 何も無いとき・0 件・当たらないとき

  // 索引がまだ無い: 設定の表示で作る
  function noIndexState(st) {
    const box = el("div", "empty");
    const bare = isBare(st);
    box.append(el("h2", "empty-h", t(bare ? "noRuntimeTitle" : "noIndexTitle")));
    const p = el("p", "empty-lead");
    const ws = el("b", "mono", st.workspace.name);
    ws.setAttribute("translate", "no");
    if (bare) p.textContent = t("noRuntimeBody");
    else fill(p, "noIndexBody", { ws });
    box.append(p);
    const go = button("btn primary", t(bare ? "noRuntimeGo" : "noIndexGo"));
    go.dataset.act = "to-settings";
    const row = el("div", "set-acts");
    row.append(go);
    box.append(row);
    return box;
  }

  function emptyState() {
    const st = S.status;
    if (st && st.no_index) return noIndexState(st);
    const box = el("div", "empty");
    box.append(el("h2", "empty-h", t("emptyTitle")));
    if (st) {
      const idx = st.index;
      const p = el("p", "empty-lead");
      fill(p, "emptyBody", { ws: el("b", "mono", st.workspace.name), files: idx.files || 0, passages: idx.passages || 0 });
      box.append(p);
    }
    // 問いの書き方の見本。押すと、そのまま引く(どの作業フォルダでも何かは返る、ありふれた処理の言い方)
    const tries = el("div", "tries");
    tries.append(el("span", "tries-l", t("tryLabel")));
    for (const k of ["tryEx1", "tryEx2", "tryEx3"]) {
      const b = button("btn sm", t(k));
      b.dataset.act = "query";
      b.dataset.q = t(k);
      tries.append(b);
    }
    box.append(tries);
    return box;
  }

  function zeroState() {
    const box = el("div", "zero");
    const h = el("h2", "zero-h");
    fill(h, "zeroTitle", { q: el("q", null, S.q) });
    box.append(h);
    box.append(rephrase(true));
    return box;
  }

  function rephrase(zero) {
    const box = el("div", "reph" + (zero ? " is-zero" : ""));
    if (!zero) box.append(el("h2", "reph-h", t("notWantedTitle")));
    const acts = el("div", "reph-a");
    const r = S.resp;
    const usable = S.status ? S.status.modes : ["keyword"];
    if (r && Array.isArray(r.added_terms) && r.added_terms.length && /[^\x00-\x7F]/.test(S.q)) {
      const b = button("btn sm", t("tryTerms", { terms: r.added_terms.join(" ") }));
      b.dataset.act = "query";
      b.dataset.q = r.added_terms.join(" ");
      acts.append(b);
    }
    for (const m of MODES) {
      if (r && m === r.mode) continue;
      if (!usable.includes(m)) continue;
      const b = button("btn sm", t("tryMode", { mode: modeName(m) }));
      b.dataset.act = "mode";
      b.dataset.mode = m;
      acts.append(b);
    }
    if (filtered()) {
      const b = button("btn sm", t("filterAll"));
      b.dataset.act = "all";
      acts.append(b);
    }
    if (acts.childElementCount) box.append(acts);
    const tips = el("ul", "tips");
    tips.append(el("li", null, t("rephraseTip")));
    tips.append(el("li", null, t("grepTip")));
    box.append(tips);
    return box;
  }

  function renderListFoot() {
    const box = $("list-foot");
    keepFocus(box, () => drawListFoot(box));
  }

  function drawListFoot(box) {
    box.replaceChildren();
    if (!S.resp || !S.items.length) return;
    const max = S.status ? S.status.top_k.max : 50;
    if (S.items.length >= S.topK && S.topK < max) {
      const more = button("btn more", t("showMore", { n: NF.format(max) }));
      more.dataset.act = "more";
      if (S.dead) more.disabled = true;
      box.append(more);
    } else {
      box.append(el("p", "foot-end", t(S.items.length < S.topK ? "allShown" : "maxShown", { n: NF.format(S.items.length) })));
    }
    box.append(rephrase(false));
  }

  // ---- 場所(写す文字)

  function norm(path) {
    return String(path || "").replace(/\\/g, "/").replace(/\/+$/, "");
  }

  function rootOf(source) {
    const r = S.resp && S.resp.roots ? S.resp.roots[source] : null;
    if (r) return r;
    const s = S.status && S.status.index && (S.status.index.sources || []).find((x) => x.id === source);
    return s ? s.root : null;
  }

  // 作業フォルダの下なら、作業フォルダからの相対(/ 区切り)。外なら絶対パス(その OS の区切り)。どちらも :行-行 を付ける
  function locationOf(p) {
    const range = p.end_line && p.end_line !== p.start_line ? p.start_line + "-" + p.end_line : String(p.start_line);
    const root = rootOf(p.source);
    const ws = S.status ? S.status.workspace.path : null;
    if (!root) return p.source + ":" + p.path + ":" + range;
    const win = /^[A-Za-z]:[\\/]|^\\\\/.test(root);
    const nr = norm(root);
    const nw = norm(ws);
    const eq = (a, b) => (win ? a.toLowerCase() === b.toLowerCase() : a === b);
    if (nw) {
      if (eq(nr, nw)) return p.path + ":" + range;
      const head = nr.slice(0, nw.length + 1);
      if (eq(head, nw + "/")) return nr.slice(nw.length + 1) + "/" + p.path + ":" + range;
    }
    const sep = win ? "\\" : "/";
    const abs = root.replace(/[\\/]+$/, "") + sep + (win ? p.path.replace(/\//g, "\\") : p.path);
    return abs + ":" + range;
  }

  // ---- 写す・開く

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) {
      // 次の方法を試す
    }
    const active = document.activeElement;
    try {
      const ta = el("textarea", "offscreen");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.setAttribute("aria-hidden", "true");
      document.body.append(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      if (active && active.focus) active.focus({ preventScroll: true });
      if (ok) return true;
    } catch (e) {
      if (active && active.focus) active.focus({ preventScroll: true });
    }
    return false;
  }

  function outBox() {
    const box = S.wide ? $("pv") : $("results").querySelector(".row.is-sel .inplace");
    return box ? box.querySelector(".acts-out") : null;
  }

  function flash(kind, msg, field) {
    const out = outBox();
    announce(msg);
    if (!out) return;
    clearTimeout(S.flashTimer);
    out.replaceChildren();
    out.className = "acts-out is-" + kind;
    out.append(icon(kind === "ok" ? "check" : kind === "warn" ? "info" : "error"), el("span", null, msg));
    if (field) {
      const f = el("input", "copy-field");
      f.type = "text";
      f.readOnly = true;
      f.value = field;
      f.setAttribute("aria-label", t("copyFieldLabel"));
      out.append(f);
      f.focus();
      f.select();
      return;
    }
    S.flashTimer = setTimeout(() => {
      out.replaceChildren();
      out.className = "acts-out";
    }, 5000);
  }

  async function copyItem(i, prefix) {
    const p = S.items[i];
    if (!p) return;
    const loc = locationOf(p);
    const ok = await copyText(loc);
    const lead = prefix ? prefix + t("ariaJoin") : "";
    if (ok) flash(prefix ? "warn" : "ok", lead + t("copied", { loc }));
    else flash("warn", lead + t("copyManual"), loc);
  }

  async function openItem(i) {
    const p = S.items[i];
    const st = S.status;
    if (!p) return;
    if (!st || !st.editor.available) {
      await copyItem(i);
      return;
    }
    if (S.dead) return;
    try {
      await api("/api/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: p.source, path: p.path, line: sigLine(p) }),
      });
      flash("ok", t("opened", { editor: st.editor.name || "VS Code", loc: baseOf(p.path) + ":" + sigLine(p) }));
    } catch (e) {
      if (e.code === "network" || e.status === 403) {
        handleFail(e);
        return;
      }
      await copyItem(i, errorText(e));
    }
  }

  // ---- 選ぶ・動く

  function focusRow(i) {
    const pick = $("r" + i);
    if (!pick) return;
    pick.focus({ preventScroll: true });
    const r = pick.closest(".row");
    if (r) r.scrollIntoView({ block: "nearest" });
  }

  function select(i, focus) {
    if (i < 0 || i >= S.items.length) return;
    if (i !== S.sel) {
      S.sel = i;
      renderSelection();
    }
    if (focus) focusRow(i);
  }

  function clearSelection() {
    S.sel = -1;
    renderSelection();
  }

  function move(delta) {
    const n = S.items.length;
    if (!n) return;
    const from = S.sel < 0 ? (delta > 0 ? -1 : n) : S.sel;
    select(Math.max(0, Math.min(n - 1, from + delta)), true);
  }

  function focusQuery() {
    const q = $("q");
    q.focus();
    q.select();
  }

  // ---- 閉じた状態

  // quiet: 見に行っただけで分かったとき。focus を動かさず、読み上げもしない
  function goDead(kind, quiet) {
    S.dead = kind;
    clearTimeout(S.pollTimer);
    clearTimeout(S.doneTimer);
    S.done = null;
    setBusy(false);
    $("filter-d").open = false;
    document.body.classList.add("is-dead");
    $("q").disabled = true;
    $("go").disabled = true;
    renderBand();
    renderModes();
    renderFilter();
    renderRecent();
    renderNotes();
    renderCols();
    if (S.resp) {
      renderListFoot();
      renderSelection();
    } else {
      $("results").replaceChildren();
      renderPreview();
    }
    if (S.view === "settings") renderSettings();
    if (quiet) return;
    // 押せるものは閉じたので、focus を「つなぎ直す」に移す(body に落とさない)
    const retry = $(S.view === "settings" ? "setv" : "notes").querySelector('[data-act="retry"]');
    if (retry) {
      $("list-body").scrollTop = 0;
      retry.focus();
    }
    announce(t(kind === "gone" ? "deadGoneTitle" : "deadTokenTitle"));
  }

  function revive() {
    S.dead = null;
    document.body.classList.remove("is-dead");
    $("q").disabled = false;
    $("go").disabled = false;
    renderFilter();
    renderRecent();
    renderCols();
    if (S.resp) {
      renderListFoot();
      renderSelection();
    }
  }

  // ---- 入力

  // 設定の表示のボタン
  const SET_ACTS = {
    "to-settings": () => setView("settings", { focus: true }),
    "to-search": () => setView("search", { focus: true }),
    "copy-cmd": () => copyCommand(),
    "idx-create": () => createIndex(S.settings || {}),
    "idx-update": () => startIndex("update"),
    "idx-rebuild": () => {
      S.ask = "rebuild";
      S.actErr = null;
      renderSettings();
      focusAct("idx-cancel");
    },
    "idx-rebuild-yes": () => startIndex("rebuild"),
    "idx-cancel": () => {
      S.ask = "";
      renderSettings();
      focusAct("idx-rebuild");
    },
    // 始めた直後の「止める」は受けない(始めたボタンのあった所に出るので、続けて押すと止めてしまう)
    "idx-stop": () => (Date.now() - S.startedAt < STOP_GUARD_MS ? undefined : stopIndex()),
    "fold-edit": () => {
      startEdit("folders", S.settings);
      renderSettings();
      focusAct("whole");
    },
    "fold-check": () => checkFolders(),
    "fold-apply": () => (S.edit && S.edit.sent ? startIndex("folders", S.edit.sent) : undefined),
    "fold-back": () => {
      if (!S.edit) return;
      S.edit.plan = null;
      S.edit.err = null;
      renderSettings();
      focusAct("fold-check");
    },
    "fold-cancel": () => {
      S.edit = null;
      renderSettings();
      focusAct("fold-edit");
      // ボタンは見出しの右。一覧の下まで送っていると画面の外にあるので、見出しから見えるようにする
      document.activeElement.closest(".act-r")?.scrollIntoView({ block: "nearest" });
    },
    "pick-add": () => addTyped(),
    "setup-start": () => startSetup(),
    "setup-swap": () => {
      S.ask = "swap";
      S.setup.err = null;
      renderSettings();
      focusAct("setup-cancel");
    },
    "setup-swap-yes": () => {
      const su = liveSetup(S.settings);
      return su ? startSetup(!su.gpu) : undefined;
    },
    "setup-cancel": () => {
      S.ask = "";
      renderSettings();
      focusAct("setup-swap");
    },
    "model-edit": () => {
      startModelEdit(S.settings);
      renderSettings();
      focusAct("model-path");
    },
    "model-use": () => useModel(false),
    "model-yes": () => useModel(true),
    "model-back": () => {
      if (!S.model) return;
      S.model.notes = null;
      S.model.err = null;
      renderSettings();
      focusAct("model-path");
    },
    "model-cancel": () => {
      S.model = null;
      renderSettings();
      focusAct("model-edit");
    },
    "model-forget": () => {
      S.ask = "forget";
      S.modelMsg = null;
      renderSettings();
      focusAct("model-ask-cancel");
    },
    "model-forget-yes": () => forgetModel(),
    "model-ask-cancel": () => {
      S.ask = "";
      renderSettings();
      focusAct("model-forget");
    },
  };

  // フォルダ選びのチェック
  function onChange(e) {
    const n = e.target;
    if (n instanceof HTMLInputElement && n.type === "radio" && n.checked) {
      if (n.name === "compute") {
        S.setup.gpu = n.value === "gpu";
      } else if (n.name === "model" && S.model) {
        S.model.name = n.value;
        // フォルダを自分で入れる前なら、そのモデルの覚えたフォルダを入れておく
        const known = (S.settings && S.settings.embedding && S.settings.embedding.remembered) || {};
        if (!S.model.touched) S.model.folder = known[n.value] || "";
        S.model.err = null;
      } else {
        return;
      }
      renderSettings();
      return;
    }
    const ed = S.edit;
    if (!ed || !(n instanceof HTMLInputElement) || n.type !== "checkbox" || !n.closest(".fold")) return;
    if (n.dataset.k === "whole") ed.whole = n.checked;
    else if (n.checked) ed.picked.add(n.value);
    else ed.picked.delete(n.value);
    ed.note = null;
    ed.err = null;
    renderSettings();
  }

  function onClick(e) {
    const target = e.target instanceof Element ? e.target : null;
    if (!target) return;
    const b = target.closest("button");
    if (!b || b.disabled) return;
    const act = b.dataset.act;
    // 押したボタンは隠れるので、移った先(設定の表示か検索欄)へ focus を移す
    if (b.dataset.view) return setView(b.dataset.view, { focus: true });
    if (b.dataset.mode && !act) return pickMode(b.dataset.mode);
    if (b.dataset.source) return toggleSource(b.dataset.source);
    if (b.dataset.all) return allSources();
    if (b.classList.contains("rq")) {
      $("q").value = b.dataset.q;
      return search(b.dataset.q, { focusAfter: true });
    }
    if (act && Object.prototype.hasOwnProperty.call(SET_ACTS, act)) return SET_ACTS[act]();
    const rowEl = b.closest(".row");
    const i = rowEl ? Number(rowEl.dataset.i) : S.sel;
    switch (act) {
      case "pick":
        return select(i, true);
      case "copy":
        if (rowEl && i !== S.sel) select(i, false);
        return copyItem(i);
      case "open":
        return openItem(i);
      case "more":
        return search(S.q, { topK: S.status ? S.status.top_k.max : 50, keepSel: true, more: true });
      case "rerun":
        return search(S.q, { keepSel: true, focusAfter: true });
      case "retry":
        return loadStatus(true);
      case "mode":
        return pickMode(b.dataset.mode, true);
      case "query":
        $("q").value = b.dataset.q;
        return search(b.dataset.q, { focusAfter: true });
      case "all":
        return allSources();
      default:
        return undefined;
    }
  }

  function onKey(e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
    const tgt = e.target instanceof Element ? e.target : null;
    // 押しっぱなしの Enter で、ボタンを続けて押さない(描き直しで同じ所に出た、次のボタンまで押してしまう)
    if (e.repeat && e.key === "Enter" && tgt && tgt.closest("button")) {
      e.preventDefault();
      return;
    }
    const typing = isTextField(tgt);
    if (e.key === "Enter" && tgt && tgt.id === "pick-path") {
      e.preventDefault();
      addTyped();
      return;
    }
    if (e.key === "Enter" && tgt && tgt.id === "model-path") {
      e.preventDefault();
      useModel(false);
      return;
    }
    // フォルダの一覧の中では、上下の矢印で項目を移る(結果の選択は動かさない)
    const fdl = $("filter-d");
    if (fdl.open && tgt && fdl.contains(tgt) && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const items = Array.from(fdl.querySelectorAll("#filter button:not(:disabled)"));
      const at = items.indexOf(tgt);
      const next = e.key === "ArrowDown" ? (at < 0 ? 0 : Math.min(items.length - 1, at + 1)) : Math.max(0, at - 1);
      if (items[next]) items[next].focus();
      return;
    }
    if (e.key === "Escape") {
      const fd = $("filter-d");
      if (fd.open && tgt && fd.contains(tgt)) {
        e.preventDefault();
        fd.open = false;
        $("filter-s").focus();
        return;
      }
      if (tgt && tgt.id === "q") {
        e.preventDefault();
        if (S.sel >= 0) focusRow(S.sel);
        else tgt.blur();
      } else if (tgt && tgt.closest("#results, #pv")) {
        e.preventDefault();
        clearSelection();
        focusQuery();
      }
      return;
    }
    if (typing) {
      if (tgt.id === "q" && e.key === "ArrowDown" && S.items.length) {
        e.preventDefault();
        select(Math.max(S.sel, 0), true);
      }
      return;
    }
    if (e.key === "/") {
      e.preventDefault();
      if (S.view === "settings") setView("search", { focus: true });
      else focusQuery();
      return;
    }
    // 設定の表示では、矢印キーをページを送るのに使う(隠れている結果の選択は動かさない)
    if (S.view !== "search" || !S.items.length) return;
    // 本文の箱の中では、矢印キーで本文を送る
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && tgt && tgt.closest(".code")) return;
    const inList = !!(tgt && tgt.closest("#results"));
    // 1 文字のキー(j・k・c)は、結果か本文の側に focus があるときだけ(ほかの所で打った文字を取らない。WCAG 2.1.4)
    if ((e.key === "j" || e.key === "k" || e.key === "c") && !(tgt && tgt.closest("#results, #pv"))) return;
    if (e.key === "ArrowDown" || e.key === "j") {
      if (e.key === "ArrowDown" && !inList && tgt && tgt.closest(".pv, .code")) return;
      e.preventDefault();
      move(1);
    } else if (e.key === "ArrowUp" || e.key === "k") {
      if (e.key === "ArrowUp" && !inList && tgt && tgt.closest(".pv, .code")) return;
      e.preventDefault();
      move(-1);
    } else if ((e.key === "Home" || e.key === "End") && inList) {
      e.preventDefault();
      select(e.key === "Home" ? 0 : S.items.length - 1, true);
    } else if (e.key === "Enter" && tgt && tgt.classList.contains("pick")) {
      e.preventDefault();
      openItem(Number(tgt.closest(".row").dataset.i));
    } else if (e.key === "c" && S.sel >= 0) {
      e.preventDefault();
      copyItem(S.sel);
    }
  }

  function applyStaticText() {
    document.documentElement.lang = LANG;
    document.title = t("title");
    for (const n of document.querySelectorAll("[data-i18n]")) n.textContent = t(n.dataset.i18n);
    for (const n of document.querySelectorAll("[data-i18n-label]")) n.setAttribute("aria-label", t(n.dataset.i18nLabel));
    for (const n of document.querySelectorAll("[data-i18n-ph]")) n.setAttribute("placeholder", t(n.dataset.i18nPh));
  }

  function boot() {
    const meta = document.querySelector('meta[name="cf-token"]');
    S.token = meta ? meta.getAttribute("content") || "" : "";
    applyStaticText();
    const mq = window.matchMedia(NARROW);
    S.wide = !mq.matches;
    const onLayout = () => {
      const wide = !mq.matches;
      if (wide === S.wide) return;
      S.wide = wide;
      if (S.resp) renderSelection();
      else renderPreview();
    };
    if (mq.addEventListener) mq.addEventListener("change", onLayout);
    else if (mq.addListener) mq.addListener(onLayout);
    $("find-ico").append(icon("search"));
    for (const b of document.querySelectorAll(".to-settings")) b.prepend(icon("settings"));
    for (const b of document.querySelectorAll(".to-search")) b.prepend(icon("back"));
    S.recent = loadRecent();
    renderModes();
    renderResults();
    $("mode").addEventListener("change", (e) => pickMode(e.target.value));
    // フォルダの一覧は、外を押すか、focus が外へ出ると閉じる
    document.addEventListener("click", (e) => {
      const d = $("filter-d");
      if (d.open && !(e.target instanceof Node && d.contains(e.target))) d.open = false;
    });
    $("filter-d").addEventListener("focusout", (e) => {
      const d = $("filter-d");
      const to = e.relatedTarget;
      if (d.open && to instanceof Node && !d.contains(to)) d.open = false;
    });
    for (const b of document.querySelectorAll(".to-settings")) b.title = t("viewSettings");
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKey);
    $("setv").addEventListener("change", onChange);
    $("setv").addEventListener("input", (e) => {
      if (S.edit && e.target && e.target.id === "pick-path") S.edit.typed = e.target.value;
      if (S.model && e.target && e.target.id === "model-path") {
        S.model.folder = e.target.value;
        S.model.touched = true;
      }
    });
    $("find").addEventListener("submit", (e) => {
      e.preventDefault();
      search($("q").value, {});
    });
    $("q").addEventListener("input", () => {
      if (!$("q-msg").hidden && $("q").value.trim()) queryMsg("");
    });
    document.addEventListener("visibilitychange", () => {
      // 見えるようになったら、すぐに見に行く(隠れている間は、見に行かない)
      if (document.visibilityState === "hidden" || S.dead || (!S.status && !S.statusErr)) return;
      clearTimeout(S.pollTimer);
      watch();
    });
    window.addEventListener("hashchange", () => {
      const view = hashParam("view") === "settings" ? "settings" : "search";
      if (view !== S.view) setView(view, { silent: true });
      const q = hashQuery();
      const before = S.mode;
      applyHashMode();
      const sources = applyHashSources();
      if (q && !S.dead && !(S.status && S.status.no_index) && (q !== S.q || S.mode !== before || sources)) {
        $("q").value = q;
        search(q, {});
      }
    });
    if (!S.token || S.token === "__CF_" + "TOKEN__") {
      goDead("forbidden");
      return;
    }
    // #view=settings で開いたら、設定の表示から始める(拡張の canvas「設定」が、この形で開く)
    if (hashParam("view") === "settings") setView("settings", { silent: true, focus: true });
    try {
      if (S.view === "search") $("q").focus();
    } catch (e) {
      // iframe で focus を許されないときは、そのまま
    }
    loadStatus(true);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
