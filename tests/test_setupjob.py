"""検索の画面から始める用意(setupjob.py)と、用意の前の画面(webui.BareState)。

用意そのもの(PyPI からの取得)は流さない。入口のスクリプト(ctxf.py)の代わりに、同じ名前の関数を持つ小さな
スクリプトを置き、切り離したプロセスがそれを流すところ・様子の読み方・頼みのファイルの受け渡しを確かめる。
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from context_foundation import setupjob, webui
from context_foundation.webui import UI_RESTART, BareState, UiServer, UiState

from test_webui import api, post_json, request, stop

REPO = Path(__file__).resolve().parents[1]

# 入口の代わり。setup は、ログに本物と同じ形の行を書いて、FAKE_SETUP_EXIT の終了コードで終わる
FAKE_LAUNCHER = '''
import json, os, sys

HOME = os.environ["FAKE_CF_HOME"]
LOCAL_VENV = "local .venv"


def data_home():
    return HOME


def runtime_dir():
    return os.path.join(HOME, "runtime")


def ui_setup_request_path():
    return os.path.join(runtime_dir(), "ui-setup-request.json")


def _read_stamp():
    try:
        with open(os.path.join(runtime_dir(), "deps.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def find_python():
    return (sys.executable, "runtime", "") if _read_stamp().get("deps_hash") else (None, "", "not set up")


def ui_bare_reason(reason):
    return "not_set_up"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("== context-foundation の用意(setup)")
    print("  仮想環境を作ります ...")
    print("  Python のパッケージを PyPI から入れます(初めては約 200 MB)...")
    code = int(os.environ.get("FAKE_SETUP_EXIT", "0"))
    if code:
        print("  pip が失敗しました(終了コード 1)。ネットワークにつながっているかを確かめてください。")
        raise SystemExit(code)
    os.makedirs(runtime_dir(), exist_ok=True)
    with open(os.path.join(runtime_dir(), "deps.json"), "w", encoding="utf-8") as f:
        json.dump({"deps_hash": "x", "gpu": "--gpu" in sys.argv, "python": "3.13.1", "argv": sys.argv[1:]}, f)
    print("  Python のパッケージ: 入れました")
    print("用意ができました。")
'''


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """入口の代わりのスクリプトと、空の利用者ごとの置き場。置き場のフォルダを返す。"""
    home = tmp_path / "cf-home"
    entry = tmp_path / "plugin" / "ctxf.py"
    entry.parent.mkdir()
    entry.write_text(FAKE_LAUNCHER, encoding="utf-8")
    monkeypatch.setenv("CF_LAUNCHER", str(entry))
    monkeypatch.setenv("FAKE_CF_HOME", str(home))
    monkeypatch.delenv("FAKE_SETUP_EXIT", raising=False)
    monkeypatch.setenv("CF_UI_TOKEN", "t" * 43)
    monkeypatch.setattr(setupjob, "_launcher", None)
    yield home
    setupjob._launcher = None


def wait_done(seconds: float = 120) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = setupjob.read_job()
        if job and job["state"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("用意が終わりません")


def serve(state):
    server = UiServer(state)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return SimpleNamespace(server=server, state=state, token=server.token, port=server.port)


def test_the_boot_line_starts_from_the_package_folder_alone():
    r = subprocess.run([sys.executable, "-I", "-c", setupjob.BOOT, setupjob.PKG_PARENT, "nope"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 2


def test_the_page_before_setup_needs_only_the_standard_library(tmp_path):
    # 用意の前の画面は、仮想環境の無い python で動く。numpy などを読もうとしたら、ここで分かる
    code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
            "import builtins\n"
            "real = builtins.__import__\n"
            "def guard(name, *a, **k):\n"
            "    if name.split('.')[0] in ('numpy', 'onnxruntime', 'tokenizers', 'tree_sitter', 'jsonschema'):\n"
            "        raise ImportError('not before setup: ' + name)\n"
            "    return real(name, *a, **k)\n"
            "builtins.__import__ = guard\n"
            "from pathlib import Path\n"
            "from context_foundation.webui import BareState, UiServer\n"
            "from context_foundation import cli\n"
            "s = BareState(Path(sys.argv[2]), 'not_set_up')\n"
            "s.begin(); s.poll(); s.status(); s.settings(); s.activity()\n"
            "UiServer(s).server_close()\n"
            "print('ok')\n")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(REPO / "src"), str(tmp_path)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr


def test_info_reports_the_state_and_read_job_never_raises(fake):
    info = setupjob.info("runtime")
    assert info["ready"] is False and info["reason"] == "not_set_up" and info["managed"] is True
    assert info["home"] == str(fake) and info["job"] is None and info["python"] is None
    assert setupjob.info("local_venv")["managed"] is False and setupjob.info("???")["kind"] == "custom"
    fake.mkdir()
    setupjob.state_path().write_text("{ not json", encoding="utf-8")
    assert setupjob.read_job() is None
    setupjob.state_path().write_text(json.dumps({"state": "running", "id": "a", "pid": 2 ** 22 + 12345}),
                                     encoding="utf-8")
    gone = setupjob.read_job()
    assert gone["state"] == "stopped" and gone["result"] == "stopped"


def test_a_setup_record_that_is_being_replaced_is_read_again(fake, being_replaced):
    # 1 度であきらめると、失敗した用意が「始めていない」と読まれ、画面は、用意ができたと出す
    from context_foundation.indexjob import _write
    fake.mkdir()
    _write(setupjob.state_path(), {"state": "done", "id": "a", "result": "failed", "code": 1})
    refused = being_replaced(setupjob.STATE_NAME, 3)
    assert setupjob.read_job()["result"] == "failed" and len(refused) == 3


def test_without_a_launcher_there_is_nothing_to_report(monkeypatch, tmp_path):
    monkeypatch.setenv("CF_LAUNCHER", str(tmp_path / "missing.py"))
    monkeypatch.setattr(setupjob, "_launcher", None)
    assert setupjob.info() is None and setupjob.ready() is False


def test_progress_is_read_from_the_lines_setup_writes(tmp_path):
    log = tmp_path / "log"
    assert setupjob.read_progress(log) == {"phase": "start"}
    lines = ["== context-foundation の用意(setup)", "  仮想環境を作ります ...",
             "  Python のパッケージを PyPI から入れます(初めては約 200 MB)...", "  Python のパッケージ: 入れました",
             "用意ができました。次は、…"]
    for n, phase in ((1, "start"), (2, "venv"), (3, "packages"), (4, "packaged"), (5, "done")):
        log.write_text("\n".join(lines[:n]) + "\n", encoding="utf-8")
        assert setupjob.read_progress(log) == {"phase": phase}


def test_start_runs_setup_detached_and_records_the_result(fake):
    job = setupjob.start(True)
    assert job["state"] in ("running", "done") and job["gpu"] is True
    done = wait_done()
    assert done["result"] == "ok" and done["code"] == 0 and done["id"] == job["id"]
    stamp = json.loads((fake / "runtime" / "deps.json").read_text(encoding="utf-8"))
    assert stamp["argv"] == ["setup", "--no-model", "--gpu"]          # 決まった引数だけを渡す
    assert setupjob.read_progress() == {"phase": "done"}
    assert setupjob.ready() is True and setupjob.info()["gpu"] is True


def test_a_failed_setup_keeps_the_last_lines_as_the_reason(fake, monkeypatch):
    monkeypatch.setenv("FAKE_SETUP_EXIT", "1")
    setupjob.start(None)
    done = wait_done()
    assert done["result"] == "failed" and done["code"] == 1 and "pip が失敗しました" in done["message"]
    assert setupjob.ready() is False


def test_a_request_is_taken_only_by_the_page_that_asked(fake, monkeypatch):
    assert setupjob.take_request() is None
    setupjob.write_request(True)
    path = setupjob.request_path()
    assert "t" * 43 not in path.read_text(encoding="utf-8")           # 合言葉そのものは書かない
    monkeypatch.setenv("CF_UI_TOKEN", "u" * 43)                        # 後から開いた、別の画面
    assert setupjob.take_request() is None and path.is_file()
    monkeypatch.setenv("CF_UI_TOKEN", "t" * 43)
    assert setupjob.take_request() == {"gpu": True} and not path.exists()
    # 古い頼みは、だれのものでも捨てる
    setupjob.write_request(False)
    raw = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(dict(raw, at=raw["at"] - setupjob.REQUEST_MAX_AGE_SECONDS - 5)), encoding="utf-8")
    assert setupjob.take_request() is None and not path.exists()


# ---- 用意の前の画面

def test_before_setup_the_page_says_so_and_refuses_the_rest(fake, tmp_path):
    ui = serve(BareState(tmp_path, "not_set_up"))
    try:
        status, st = api(ui, "/api/status")
        assert status == 200 and st["runtime"] is False and st["no_index"] is True and st["index"] is None
        assert st["setup"]["ready"] is False and st["setup"]["reason"] == "not_set_up" and st["busy"] is False
        status, d = api(ui, "/api/settings")
        assert status == 200 and d["runtime"] is False and d["setup"]["home"] == str(fake)
        assert api(ui, "/api/activity")[1]["runtime"] is False
        assert api(ui, "/api/search?q=x")[1]["error"]["code"] == "not_set_up"
        for path, body in (("/api/index", {"action": "update"}), ("/api/index/stop", {}),
                           ("/api/model", {"action": "forget"}), ("/api/open", {"source": "a", "path": "b", "line": 1})):
            status, out = post_json(ui, path, body)
            assert status == 409 and out["error"]["code"] == "not_set_up", path
        status, _, page = request(ui, "GET", f"/?t={ui.token}")
        assert status == 200                                          # 画面そのものは開く
        assert f'translate="no">{tmp_path.name}</h1>' in page.decode("utf-8")   # 名前も入っている
    finally:
        stop(ui)


def test_setup_starts_only_from_the_page_and_with_a_fixed_shape(fake, tmp_path, monkeypatch):
    started: list = []
    monkeypatch.setattr(setupjob, "start", lambda gpu: started.append(gpu) or {"id": "j1", "state": "running"})
    info = {"ready": False, "reason": "not_set_up", "kind": "runtime", "managed": True, "gpu": False,
            "gpu_supported": True, "home": str(fake), "python": None, "log": "", "job": None}
    monkeypatch.setattr(webui, "_setup_info", lambda kind: dict(info))
    ui = serve(BareState(tmp_path, "not_set_up"))
    try:
        assert post_json(ui, "/api/setup", {}, origin=False)[0] == 403            # 合言葉だけでは受けない
        assert post_json(ui, "/api/setup", {"gpu": "yes"})[1]["error"]["code"] == "bad_request"
        assert post_json(ui, "/api/setup", ["gpu"])[1]["error"]["code"] == "bad_request"
        assert started == []
        status, out = post_json(ui, "/api/setup", {"gpu": True})
        assert status == 200 and out["started"] is True and started == [True]
        assert ui.state.watching == "j1"
        info["gpu_supported"] = False
        assert post_json(ui, "/api/setup", {"gpu": True})[1]["error"]["code"] == "bad_request"
        assert post_json(ui, "/api/setup", {})[0] == 200 and started == [True, None]
        info["job"] = {"id": "j1", "state": "running"}
        assert post_json(ui, "/api/setup", {})[1]["error"]["code"] == "setup_busy"
        info["managed"] = False
        assert post_json(ui, "/api/setup", {})[1]["error"]["code"] == "not_managed"
    finally:
        stop(ui)


def test_the_page_before_setup_hands_over_when_setup_is_done(fake, tmp_path):
    state = BareState(tmp_path, "not_set_up")
    state.begin()
    assert state.poll() is False                          # まだ済んでいない
    state.start_setup({})
    wait_done()
    assert state.poll() is True                           # 済んだ。入口に、起こし直してもらう


def test_a_page_asked_to_redo_setup_waits_for_it_even_though_setup_looks_done(fake, tmp_path):
    (fake / "runtime").mkdir(parents=True)
    (fake / "runtime" / "deps.json").write_text(json.dumps({"deps_hash": "x"}), encoding="utf-8")
    setupjob.write_request(False)
    state = BareState(tmp_path, "requested")
    assert state.status()["setup"]["ready"] is False and state.status()["setup"]["reason"] == "requested"
    state.begin()                                         # 頼みを読んで、すぐ始める
    assert state.watching and not setupjob.request_path().exists()
    wait_done()
    assert state.poll() is True
    # 入れたものを読めないとき: 用意は済んで見えるが、用意をやり直すまでは起こし直さない
    broken = BareState(tmp_path, "packages_lost")
    broken.begin()
    assert broken.poll() is False and broken.hold is True
    # 頼まれたはずなのに頼みが無い(ほかの画面のもの・古いもの): そのまま、元のサーバーに戻る
    lost = BareState(tmp_path, "requested")
    lost.begin()
    assert lost.poll() is True


def test_run_uses_the_given_token_and_exits_with_the_restart_code(fake, tmp_path, monkeypatch):
    import io
    handover = tmp_path / "handover.json"
    monkeypatch.setenv("CF_UI_HANDOVER", str(handover))
    monkeypatch.delenv("CF_UI_RESTARTED", raising=False)
    (fake / "runtime").mkdir(parents=True)
    (fake / "runtime" / "deps.json").write_text(json.dumps({"deps_hash": "x"}), encoding="utf-8")   # もう済んでいる
    out = io.StringIO()
    code = webui.run(None, as_json=True, workspace=tmp_path, bare="not_set_up", out=out, poll_seconds=0.05)
    assert code == UI_RESTART
    ready = json.loads(out.getvalue())
    assert ready["url"].endswith("?t=" + "t" * 43)
    assert json.loads(handover.read_text(encoding="utf-8")) == {"port": ready["port"]}
    # 起こし直された側は、同じ番号で待ち受け、用意ができた知らせは出さない
    monkeypatch.setenv("CF_UI_RESTARTED", "1")
    (fake / "runtime" / "deps.json").unlink()
    out2 = io.StringIO()
    state_seen: list = []
    real_poll = BareState.poll

    def poll_once(self):
        state_seen.append(1)
        return len(state_seen) > 1 or real_poll(self)

    monkeypatch.setattr(BareState, "poll", poll_once)
    assert webui.run(None, as_json=True, port=ready["port"], workspace=tmp_path, bare="not_set_up", out=out2,
                     poll_seconds=0.05) == UI_RESTART
    assert out2.getvalue() == ""


def test_a_badly_shaped_token_from_the_environment_is_not_used(monkeypatch):
    monkeypatch.setenv("CF_UI_TOKEN", "short")
    assert webui._given_token() is None
    monkeypatch.setenv("CF_UI_TOKEN", "a/b" * 20)
    assert webui._given_token() is None


# ---- 用意が済んでいる画面から、用意をやり直す

def test_redoing_setup_from_a_running_page_writes_a_request_and_asks_for_a_restart(fake, tmp_path, monkeypatch):
    info = {"ready": True, "reason": None, "kind": "runtime", "managed": True, "gpu": False, "gpu_supported": True,
            "home": str(fake), "python": "3.13.1", "log": "", "job": None}
    monkeypatch.setattr(webui, "_setup_info", lambda kind: dict(info))
    monkeypatch.delenv("CF_UI_HANDOVER", raising=False)
    ui = serve(UiState(None, workspace=tmp_path, editor=None))
    try:
        st = api(ui, "/api/status")[1]
        assert st["runtime"] is True and st["setup"]["ready"] is True
        # 入口の見張りの下で動いていなければ、頼めない(起こし直してくれるものが無い)
        status, out = post_json(ui, "/api/setup", {"gpu": True})
        assert status == 409 and out["error"]["code"] == "not_managed" and not ui.state.restart.is_set()
        monkeypatch.setenv("CF_UI_HANDOVER", str(tmp_path / "handover.json"))
        assert post_json(ui, "/api/setup", {"gpu": True}, origin=False)[0] == 403
        status, out = post_json(ui, "/api/setup", {"gpu": True})
        assert status == 200 and out == {"started": False, "restarting": True}
        assert ui.state.restart.is_set()
        assert setupjob.take_request() == {"gpu": True}
    finally:
        stop(ui)


# ---- 埋め込みモデルのフォルダを、画面から覚える・外す(POST /api/model)

def test_the_model_folder_is_checked_and_remembered_from_the_page(tmp_path, monkeypatch, outside_any_workspace):
    import numpy as np

    from context_foundation import embed
    from test_model_use import put_model
    monkeypatch.setenv("CF_HOME", str(tmp_path / "cf-home"))
    monkeypatch.delenv("CF_SETTINGS")                     # 置き場の settings.json に覚える
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path / "no-models"))
    monkeypatch.setattr(webui, "_setup_info", lambda kind: None)
    loaded: list = []

    class FakeOnnx:
        def __init__(self, spec, **kw):
            loaded.append(Path(spec.model_dir))

        def embed_query(self, text):
            return np.ones(384, dtype=np.float32)

    monkeypatch.setattr(embed, "OnnxEmbedder", FakeOnnx)
    ws = tmp_path / "ws"
    model = put_model(ws / "models" / "e5")
    ui = serve(UiState(None, workspace=ws, editor=None))
    settings = tmp_path / "cf-home" / "settings.json"
    try:
        use = {"action": "use", "folder": "models/e5"}
        assert post_json(ui, "/api/model", use, origin=False)[0] == 403          # 合言葉だけでは受けない
        for bad in ({}, {"action": "download"}, {"action": "use"}, {"action": "use", "folder": "  "},
                    {"action": "use", "folder": "a\nb"}, {"action": "use", "folder": "x" * 3000},
                    {"action": "use", "folder": "models/e5", "model": "no/such-model"}, ["use"]):
            status, out = post_json(ui, "/api/model", bad)
            assert status == 400 and out["error"]["code"] == "bad_request", bad
        # モデルの無いフォルダ: 何が足りないかを、入れたフォルダの名前ごと返す
        (ws / "empty").mkdir()
        status, out = post_json(ui, "/api/model", {"action": "use", "folder": "empty"})
        assert status == 400 and out["error"]["code"] == "model_error"
        assert "empty" in out["error"]["message"] and "tokenizer.json" in out["error"]["message"]
        assert not settings.exists() and loaded == []
        # 相対のパスは、作業フォルダから数える
        status, out = post_json(ui, "/api/model", use)
        assert status == 200 and out["saved"] is True and out["dim"] == 384 and Path(out["folder"]) == model.resolve()
        assert loaded == [model.resolve()]
        saved = json.loads(settings.read_text(encoding="utf-8"))
        assert model.resolve().as_posix() in json.dumps(saved).replace("\\\\", "/")
        emb = api(ui, "/api/settings")[1]["embedding"]
        assert emb["model"]["folder_source"] == "user" and emb["model"]["installed"] is True
        assert emb["remembered"] == {out["name"]: out["folder"]}
        assert [m["name"] for m in emb["models"] if m["default"]] == [out["name"]]
        # 外す
        status, out = post_json(ui, "/api/model", {"action": "forget"})
        assert status == 200 and out["forgotten"] is True
        assert api(ui, "/api/settings")[1]["embedding"]["remembered"] == {}
        assert post_json(ui, "/api/model", {"action": "forget"})[1]["forgotten"] is False
    finally:
        stop(ui)


def test_a_lack_of_memory_is_told_apart_from_a_broken_model(tmp_path, monkeypatch, outside_any_workspace):
    """PC のメモリが足りずに読み込めなかったのは、入れたフォルダのせいではない。別の code で返し、覚えもしない。"""
    from context_foundation import embed
    from test_model_use import put_model
    monkeypatch.setenv("CF_HOME", str(tmp_path / "cf-home"))
    monkeypatch.delenv("CF_SETTINGS")
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path / "no-models"))
    monkeypatch.setattr(webui, "_setup_info", lambda kind: None)
    errors = [MemoryError("Unable to allocate 286. MiB"), RuntimeError("Protobuf parsing failed")]

    def broken(spec, **kw):
        raise errors.pop(0)

    monkeypatch.setattr(embed, "OnnxEmbedder", broken)
    put_model(tmp_path / "ws" / "models" / "e5")
    ui = serve(UiState(None, workspace=tmp_path / "ws", editor=None))
    try:
        use = {"action": "use", "folder": "models/e5"}
        status, out = post_json(ui, "/api/model", use)
        assert (status, out["error"]["code"]) == (503, "model_memory")
        assert "PC のメモリが足りず" in out["error"]["message"] and "もう一度試してください" in out["error"]["message"]
        status, out = post_json(ui, "/api/model", use)
        assert (status, out["error"]["code"]) == (400, "model_error") and "壊れている" in out["error"]["message"]
        assert errors == [] and not (tmp_path / "cf-home" / "settings.json").exists()
    finally:
        stop(ui)


def test_a_model_folder_with_doubts_is_saved_only_after_yes(tmp_path, monkeypatch, outside_any_workspace):
    from context_foundation import embed
    monkeypatch.setenv("CF_HOME", str(tmp_path / "cf-home"))
    monkeypatch.delenv("CF_SETTINGS")
    monkeypatch.setattr(webui, "_setup_info", lambda kind: None)
    saved: list = []
    real = embed.resolve_model
    located = SimpleNamespace(folder=tmp_path / "m")

    def probe(cfg, folder, **kw):
        return real(cfg), located, "", 384, ["tokenizer.json の大きさが、控えと違います"]

    monkeypatch.setattr(embed, "probe_model_folder", probe)
    monkeypatch.setattr(embed, "save_user_model_dir", lambda *a: saved.append(a) or (tmp_path / "s.json"))
    ui = serve(UiState(None, workspace=tmp_path, editor=None))
    try:
        status, out = post_json(ui, "/api/model", {"action": "use", "folder": "m"})
        assert status == 200 and out["saved"] is False and out["result"] == "warnings" and len(out["notes"]) == 1
        assert saved == []
        status, out = post_json(ui, "/api/model", {"action": "use", "folder": "m", "yes": True})
        assert status == 200 and out["saved"] is True and len(saved) == 1
    finally:
        stop(ui)


def test_setup_is_not_started_again_between_its_end_and_the_hand_over(fake, tmp_path, monkeypatch):
    """用意が済んでから、検索のサーバーに入れ替わるまでの間に押されても、用意をもう一度は始めない。"""
    started: list = []
    monkeypatch.setattr(setupjob, "start", lambda gpu: started.append(gpu) or {"id": "j1", "state": "running"})
    info = {"ready": True, "reason": "", "kind": "runtime", "managed": True, "gpu": False,
            "gpu_supported": True, "home": str(fake), "python": None, "log": "", "job": None}
    monkeypatch.setattr(webui, "_setup_info", lambda kind: dict(info))
    state = BareState(tmp_path, "not_set_up")
    monkeypatch.setattr(state, "poll", lambda: True)       # 用意は済んでいて、起こし直すところ
    ui = serve(state)
    try:
        status, body = post_json(ui, "/api/setup", {})
        assert status == 409 and body["error"]["code"] == "restarting" and started == []
    finally:
        stop(ui)


def test_a_second_setup_steps_aside_and_leaves_the_running_one_alone(fake):
    import os

    from context_foundation.indexjob import JobBusy, _write
    from context_foundation.sysinfo import process_start_id
    setupjob.home().mkdir(parents=True, exist_ok=True)
    running = {"id": "first", "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
               "started": "2026-01-01T00:00:00+0000", "state": "running", "gpu": None}
    _write(setupjob.state_path(), running)
    setupjob.log_path().write_text("first setup's log\n", encoding="utf-8")
    assert setupjob._run(setupjob.state_path(), "second", str(setupjob.launcher_path()), "[]") == 3
    assert setupjob._launch(setupjob.state_path(), "second", str(setupjob.launcher_path()), "[]") == 0
    with pytest.raises(JobBusy):
        setupjob.start(None)
    assert json.loads(setupjob.state_path().read_text(encoding="utf-8")) == running
    assert setupjob.log_path().read_text(encoding="utf-8") == "first setup's log\n"


def test_a_request_that_meets_a_running_setup_leaves_its_record_alone(fake, monkeypatch, tmp_path):
    """用意の前の画面が、起動のときに頼みを拾ったが、ほかの画面から始めた用意が、もう走っていた。その用意の様子を
    「失敗」で書き直さず、終わるのを待つ(書き直している最中の仮想環境で、起こし直さない)。"""
    import os

    from context_foundation import indexjob
    from context_foundation.sysinfo import process_start_id
    running = {"id": "theirs", "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
               "started": indexjob._now(), "gpu": False, "state": "running"}
    setupjob.home().mkdir(parents=True, exist_ok=True)
    indexjob._write(setupjob.state_path(), running)
    monkeypatch.setattr(setupjob, "take_request", lambda: {"gpu": True})
    state = BareState(tmp_path, "requested")
    assert state.hold is True
    state.begin()
    assert json.loads(setupjob.state_path().read_text(encoding="utf-8")) == running
    assert state.hold is True and state.watching == "theirs"
    assert state.poll() is False                           # 走っている間は、起こし直さない
