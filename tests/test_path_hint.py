"""道具の後の hook(`ctxf.py path-hint`。Copilot の postToolUse。0.6.0 から)。

エージェントが道具で別のフォルダに触れたら、そこから親へたどって .cf/index.db を探し、作業フォルダのものでない
索引があれば、そのフォルダを検索に渡すように 1 文で知らせる。同じ索引はセッションごとに 1 回だけ。hook は
道具ごとに動くので、索引の中身は読まない(ファイルの有無だけを見る)。ここでの索引は、空の index.db で足りる。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_mcp_cli import assert_golden

REPO = Path(__file__).resolve().parents[1]
CTXF = REPO / "ctxf.py"
OWN_NOTE = "context-foundation-search tool with directory"
CLI_NOTE = "load the context-search skill and run its search with --config"


def make_index(folder: Path) -> Path:
    (folder / ".cf").mkdir(parents=True, exist_ok=True)
    (folder / ".cf" / "index.db").write_bytes(b"")
    return folder


def env_for(tmp_path: Path, **extra) -> dict:
    env = {"CF_HOME": str(tmp_path / "home"), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
           "CF_PYTHON": sys.executable}
    env.update(extra)
    return {k: v for k, v in env.items() if v is not None}


def run_hint(tmp_path: Path, payload, mcp: bool = True, env: dict | None = None, ctxf: Path = CTXF,
             raw: bytes | None = None) -> str:
    """hook を 1 回流し、出した文(additionalContext)を返す。何も出さなければ空。出すのは JSON 1 つか、何も無いか。"""
    data = raw if raw is not None else json.dumps(payload).encode("utf-8")
    r = subprocess.run([sys.executable, "-I", str(ctxf), "path-hint"] + (["--mcp"] if mcp else []), input=data,
                       capture_output=True, env=env if env is not None else env_for(tmp_path), timeout=60)
    assert r.returncode == 0, r.stderr
    if not r.stdout:
        return ""
    reply = json.loads(r.stdout)
    assert set(reply) == {"additionalContext"}
    return reply["additionalContext"]


def view(cwd: Path, path, session: str | None = "s1", tool: str = "view", **args) -> dict:
    payload = {"timestamp": 1, "cwd": str(cwd), "toolName": tool, "toolArgs": {"path": str(path), **args},
               "toolResult": {"resultType": "success"}}
    if session is not None:
        payload["sessionId"] = session
    return payload


def shell(cwd: Path, command: str, session: str = "s1", tool: str = "powershell") -> dict:
    return {"sessionId": session, "cwd": str(cwd), "toolName": tool,
            "toolArgs": {"command": command, "description": "run"}}


@pytest.fixture
def layout(tmp_path, outside_any_workspace):
    """索引のある作業フォルダ ws と、その外の索引 other/AppA。"""
    ws = make_index(tmp_path / "ws")
    (ws / "src").mkdir()
    (ws / "src" / "main.cpp").write_text("int main() {}\n", encoding="utf-8")
    app = make_index(tmp_path / "other" / "AppA")
    (app / "src").mkdir()
    (app / "src" / "a.cpp").write_text("void a() {}\n", encoding="utf-8")
    return ws, app


def load_launcher(monkeypatch, tmp_path):
    monkeypatch.setenv("CF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CF_PYTHON", sys.executable)
    monkeypatch.delenv("CF_PATH_HINT", raising=False)
    spec = importlib.util.spec_from_file_location("ctxf_path_hint_test", CTXF)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_view_announces_another_index_once_per_session(tmp_path, layout):
    ws, app = layout
    text = run_hint(tmp_path, view(ws, app / "src" / "a.cpp"))
    assert text.startswith(json.dumps(str(app)) + " has its own context-foundation index.")
    assert f"{OWN_NOTE} {json.dumps(str(app))} before grepping it." in text       # 作業フォルダに道具が出ている
    assert "load the context-search skill and search with --config" in text
    assert run_hint(tmp_path, view(ws, app / "src" / "a.cpp")) == ""              # 同じセッションでは 1 回だけ
    assert run_hint(tmp_path, view(ws, app)) == ""
    assert json.dumps(str(app)) in run_hint(tmp_path, view(ws, app, session="s2"))   # 別のセッションには知らせる


def test_tool_args_given_as_a_json_string(tmp_path, layout):
    """toolArgs は、旧版では JSON の文字列、新版ではオブジェクト。JSON として読めない文字列からは何も拾わない。"""
    ws, app = layout
    payload = view(ws, app / "src" / "a.cpp")
    payload["toolArgs"] = json.dumps(payload["toolArgs"])
    assert json.dumps(str(app)) in run_hint(tmp_path, payload)
    payload = view(ws, app, session="s2")
    payload["toolArgs"] = str(app)                         # JSON でない文字列
    assert run_hint(tmp_path, payload) == ""


@pytest.mark.parametrize("paths", ["string", "array"])
def test_grep_paths_as_a_string_or_an_array(tmp_path, layout, paths):
    ws, app = layout
    value = str(app / "src") if paths == "string" else [str(ws / "src"), str(app / "src")]
    payload = {"sessionId": "s1", "cwd": str(ws), "toolName": "grep",
               "toolArgs": {"pattern": "TODO", "paths": value, "glob": "*.cpp"}}
    assert json.dumps(str(app)) in run_hint(tmp_path, payload)


def test_paths_in_shell_commands_quoted_and_relative(tmp_path, layout):
    ws, _app = layout
    spaced = make_index(tmp_path / "other" / "App B")
    (spaced / "src").mkdir()
    text = run_hint(tmp_path, shell(ws, f'Get-Content "{spaced / "src" / "x.cpp"}" -TotalCount 5'))
    assert json.dumps(str(spaced)) in text
    rel = os.path.join("..", "other", "AppA", "src")
    text = run_hint(tmp_path, shell(ws, f"Get-ChildItem {rel} -Recurse; Select-String -Pattern x"))
    assert json.dumps(str(tmp_path / "other" / "AppA")) in text
    # bash の道具でも同じ。--name=<パス> の形も拾う
    other = make_index(tmp_path / "other" / "AppC")
    text = run_hint(tmp_path, shell(ws, f"rg foo --path={other / 'src'}", tool="bash"))
    assert json.dumps(str(other)) in text
    # PowerShell の -Path:<パス> と、引用符で包んだコマンドの列(bash -c "cd X && ls")
    colon = make_index(tmp_path / "other" / "AppD")
    text = run_hint(tmp_path, shell(ws, f"Get-Content -Path:{colon / 'x.txt'} -TotalCount 5"))
    assert json.dumps(str(colon)) in text
    inner = make_index(tmp_path / "other" / "AppE")
    text = run_hint(tmp_path, shell(ws, f'bash -c "cd {inner} && ls"'))
    assert json.dumps(str(inner)) in text


def test_urls_are_not_paths(tmp_path, layout, monkeypatch):
    ws, app = layout
    assert run_hint(tmp_path, shell(ws, "Invoke-WebRequest https://example.com/other/AppA/src")) == ""
    assert run_hint(tmp_path, view(ws, "file://" + str(app / "src"))) == ""
    ctxf = load_launcher(monkeypatch, tmp_path)
    assert ctxf._hint_path("https://example.com/a/b", str(ws)) is None


def test_the_workspace_index_itself_is_not_announced(tmp_path, layout):
    ws, _app = layout
    assert run_hint(tmp_path, view(ws, ws / "src" / "main.cpp")) == ""
    assert run_hint(tmp_path, view(ws, "src")) == ""                   # 相対パスは cwd から
    assert run_hint(tmp_path, shell(ws, r"Get-ChildItem .\src")) == ""
    # cwd が作業フォルダの下でも、作業フォルダの索引は知らせない
    (ws / "sub").mkdir()
    assert run_hint(tmp_path, view(ws / "sub", ws / "src" / "main.cpp")) == ""


def test_a_nested_index_inside_the_workspace_is_announced(tmp_path, layout):
    ws, _app = layout
    nested = make_index(ws / "sub")
    text = run_hint(tmp_path, view(ws, nested / "x.cpp"))
    assert text.startswith('"sub" has its own context-foundation index.')     # 作業フォルダの下なら相対パス
    assert f'{OWN_NOTE} "sub" before grepping it.' in text


def test_a_file_that_does_not_exist_yet_finds_the_index_above_it(tmp_path, layout):
    ws, app = layout
    payload = view(ws, app / "new" / "dir" / "file.cpp", tool="create", file_text="int x;\n")
    assert json.dumps(str(app)) in run_hint(tmp_path, payload)


def test_paths_in_file_text_and_other_fields_are_not_read(tmp_path, layout):
    ws, app = layout
    payload = view(ws, ws / "src" / "new.cpp", tool="create", file_text=f"// see {app / 'src' / 'a.cpp'}\n")
    assert run_hint(tmp_path, payload) == ""
    payload = view(ws, ws / "src" / "main.cpp", tool="edit", old_str=str(app), new_str=str(app / "src"))
    assert run_hint(tmp_path, payload) == ""
    payload = {"sessionId": "s1", "cwd": str(ws), "toolName": "grep",
               "toolArgs": {"pattern": str(app), "glob": str(app / "*.cpp"), "query": str(app)}}
    assert run_hint(tmp_path, payload) == ""
    # ほかのプラグインの道具の、入れ子の path は拾う
    payload = {"sessionId": "s1", "cwd": str(ws), "toolName": "other-plugin-open",
               "toolArgs": {"options": {"file_path": str(app / "src" / "a.cpp")}}}
    assert json.dumps(str(app)) in run_hint(tmp_path, payload)


def test_own_tools_and_own_cli_only_mark_the_index(tmp_path, layout):
    """このプラグインの道具(context-foundation-*)と、skill からの ctxf.py の検索では知らせない。そのとき渡した
    フォルダの索引は「知らせ済み」になり、後でそのフォルダに触れても知らせない。"""
    ws, app = layout
    payload = {"sessionId": "s1", "cwd": str(ws), "toolName": "context-foundation-search",
               "toolArgs": {"query": "where is a", "directory": str(app)}}
    assert run_hint(tmp_path, payload) == ""
    assert run_hint(tmp_path, view(ws, app / "src" / "a.cpp")) == ""
    payload = {"sessionId": "s2", "cwd": str(ws), "toolName": "context-foundation-search",
               "toolArgs": {"query": "x", "directories": [str(app)]}}
    assert run_hint(tmp_path, payload) == ""
    assert run_hint(tmp_path, view(ws, app, session="s2")) == ""
    command = f'python -I "{REPO / "skills" / "context-search" / "ctxf.py"}" search --config "{app}" "where is a"'
    assert run_hint(tmp_path, shell(ws, command, session="s3")) == ""
    assert run_hint(tmp_path, view(ws, app, session="s3")) == ""
    # --config に区切りの無い相対パスを渡したとき(知らせの文が勧める形)も、知らせ済みにする
    sub = make_index(ws / "sub")
    for session, value in (("s4", "sub"), ("s5", '"sub"')):
        command = f'python -I x{os.sep}ctxf.py search --config {value} "where is a"'
        assert run_hint(tmp_path, shell(ws, command, session=session)) == ""
        assert run_hint(tmp_path, view(ws, sub, session=session)) == ""
    assert run_hint(tmp_path, view(ws, sub, session="s6"))                      # 対照: 触れただけなら知らせる


def test_cf_config_and_the_switch_turn_it_off(tmp_path, layout):
    ws, app = layout
    assert run_hint(tmp_path, view(ws, app), env=env_for(tmp_path, CF_CONFIG=str(app))) == ""
    assert run_hint(tmp_path, view(ws, app), env=env_for(tmp_path, CF_PATH_HINT="0")) == ""
    assert json.dumps(str(app)) in run_hint(tmp_path, view(ws, app), env=env_for(tmp_path, CF_PATH_HINT="1"))


@pytest.mark.parametrize("raw", [b"", b"not json", b"[1, 2]", b"null", b"{", b"\xff\xfe",
                                 b'{"cwd": 5, "toolName": 1, "toolArgs": {"path": 7}}'])
def test_broken_input_is_silent(tmp_path, layout, raw):
    assert run_hint(tmp_path, None, raw=raw) == ""


@pytest.mark.parametrize("args", [None, 5, True, "", "[]", "{\"path\": 3}"])
def test_tool_args_that_hold_no_path(tmp_path, layout, args):
    ws, _app = layout
    assert run_hint(tmp_path, {"sessionId": "s", "cwd": str(ws), "toolName": "view", "toolArgs": args}) == ""


def test_huge_input_is_not_read(tmp_path, layout):
    ws, app = layout
    payload = view(ws, app, file_text="x" * (1 << 20))
    assert run_hint(tmp_path, payload) == ""
    payload = view(ws, app, file_text="x" * 1000)
    assert json.dumps(str(app)) in run_hint(tmp_path, payload)


def test_unc_and_depot_paths_are_dropped_before_touching_files(tmp_path, layout, monkeypatch, capsys):
    """UNC・デバイスのパスと depot のパスは、ファイルに一切触れずに捨てる(ネットワークへの問い合わせで待たせない)。"""
    ws, _app = layout
    ctxf = load_launcher(monkeypatch, tmp_path)
    touched = []

    def spy(name, real):
        def wrapper(path, *a, **k):
            touched.append((name, os.fspath(path) if isinstance(path, (str, os.PathLike)) else path))
            return real(path, *a, **k)
        return wrapper

    for module, name in ((os.path, "isfile"), (os.path, "isdir"), (os.path, "exists"), (os.path, "realpath"),
                         (os, "stat"), (os, "listdir"), (os, "open"), (os, "mkdir"), (os, "makedirs")):
        monkeypatch.setattr(module, name, spy(name, getattr(module, name)))
    unc = ["\\\\uncmark\\share\\UncMark\\x.cpp", "//depot/UncMark/src/x.cpp", "\\\\?\\C:\\UncMark\\x.cpp",
           "\\\\.\\uncmark\\x", "//?/C:/UncMark", "\\/uncmark/share"]
    for path in unc:
        payload = view(ws, path)
        ctxf.path_hint(mcp=True, stdin=io.BytesIO(json.dumps(payload).encode("utf-8")))
    ctxf.path_hint(mcp=True, stdin=io.BytesIO(json.dumps(shell(
        ws, "p4 files //depot/UncMark/...@123; Get-Item \\\\uncmark\\share\\x; dir '\\\\?\\C:\\y'; "
        + "ctxf search --config=\\\\uncmark\\share\\a q; Get-ChildItem -Path:\\\\uncmark\\share\\b; "
        + f"Get-Item {ws / 'src'}")).encode("utf-8")))
    # 作業フォルダそのものが UNC のときは、相対パスも絶対パスも調べない
    for path in ("rel\\x.cpp", str(ws / "src")):
        payload = view(ws, path)
        payload["cwd"] = "\\\\uncmark\\share\\ws"
        ctxf.path_hint(mcp=True, stdin=io.BytesIO(json.dumps(payload).encode("utf-8")))
    assert capsys.readouterr().out == ""
    bad = [t for t in touched if isinstance(t[1], str) and (t[1][:2] in ("\\\\", "//", "\\/", "/\\")
                                                           or "uncmark" in t[1].lower())]
    assert bad == []
    assert any(name == "isfile" for name, _ in touched)          # 作業フォルダの索引は見ている(差し替えが効いている)


def test_word_rules(monkeypatch, tmp_path):
    ctxf = load_launcher(monkeypatch, tmp_path)
    cwd = str(tmp_path)
    words = ctxf._hint_command_words('cat "a b/c.txt" \'d e\\f\' g/h; x=1 C:foo --cfg=i/j -k (l\\m) plain')
    # 引用符の中が空白を含み、パスの形で始まらないときは、1 語のまま残し、中身からも取る(断片は cwd の下になる)
    assert words == ["a b/c.txt", "b/c.txt", "d e\\f", "e\\f", "g/h", "C:foo", "i/j", "l\\m"]
    # 空白を含むパスそのもの(ドライブ・. ・~ ・区切りで始まる)は切り直さない
    assert ctxf._hint_command_words('type "C:\\App B\\x" "..\\App B\\y" "~/a b"') == [
        "C:\\App B\\x", "..\\App B\\y", "~/a b"]
    # 引用符で包んだコマンドの列(bash -c・powershell -Command・cmd /c)の中のパス。入れ子の引用符も 1 段まで
    assert ctxf._hint_command_words('bash -c "cd C:\\x\\AppA && ls"') == ["cd C:\\x\\AppA && ls", "C:\\x\\AppA"]
    assert ctxf._hint_command_words('powershell -Command "Get-Content \'C:\\a b\\x.txt\'"') == [
        "Get-Content 'C:\\a b\\x.txt'", "C:\\a b\\x.txt"]
    # PowerShell の -Name:<値>。1 文字の -C:\x はドライブかもしれないので割らない
    assert ctxf._hint_command_words("Get-Content -Path:C:\\x\\a.txt -C:\\y") == ["C:\\x\\a.txt", "-C:\\y"]
    # --config の値は、区切りが無くても取る(skill の検索)。後がオプションなら取らない
    assert ctxf._hint_command_words('python -I x/ctxf.py search --config sub "q"') == ["x/ctxf.py", "sub"]
    assert ctxf._hint_command_words("x --config=sub; y --config --format json") == ["sub"]
    assert ctxf._hint_path(str(tmp_path / "src" / "*.cpp"), cwd) == str(tmp_path / "src")
    assert ctxf._hint_path(str(tmp_path / "a?b"), cwd) == str(tmp_path / "a")
    if os.name == "nt":
        assert ctxf._hint_path("/s", cwd) is None and ctxf._hint_path("\\foo", cwd) is None
        assert ctxf._hint_path("/c", cwd) is None
        assert ctxf._hint_path("/e/dev/x", cwd) == "E:\\dev\\x"            # Git Bash の形
        assert ctxf._hint_path("/d/", cwd) == "D:\\"
        # 1 文字の区切りだけが並ぶ語は、詰めて書いた cmd のスイッチ(dir /s/b・findstr /s/i)。ドライブを調べない
        for switches in ("/s/b", "/s/i", "/a/b/", "/s/i/n"):
            assert ctxf._hint_path(switches, cwd) is None, switches
        assert ctxf._hint_path("C:foo", cwd) is None
    else:
        assert ctxf._hint_path("/s", cwd) == "/s"


def test_home_folder_tilde(tmp_path, layout):
    ws, _app = layout
    home = tmp_path / "user-home"
    proj = make_index(home / "proj")
    env = env_for(tmp_path, HOME=str(home), USERPROFILE=str(home))
    text = run_hint(tmp_path, view(ws, "~/proj/src/x.cpp"), env=env)
    assert json.dumps(str(proj)) in text
    text = run_hint(tmp_path, shell(ws, "Get-Content ~/proj/y.md", session="s2"), env=env)
    assert json.dumps(str(proj)) in text


@pytest.mark.skipif(os.name != "nt", reason="大文字と小文字を区別しないファイルシステム(Windows)")
def test_case_differences_are_the_same_index(tmp_path, layout):
    ws, app = layout
    assert run_hint(tmp_path, view(ws, str(ws / "src").upper())) == ""            # 作業フォルダのもの
    assert run_hint(tmp_path, view(ws, str(app).upper()))
    assert run_hint(tmp_path, view(ws, str(app).lower())) == ""                   # 同じ索引は 1 回だけ
    assert run_hint(tmp_path, view(ws, app)) == ""


def _dir_link(link: Path, target: Path) -> None:
    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"ここではフォルダのリンクを作れない: {e}")


def test_a_junction_and_its_target_are_the_same_index(tmp_path, layout):
    ws, app = layout
    link = tmp_path / "link-to-app"
    _dir_link(link, app)
    text = run_hint(tmp_path, view(ws, link / "src" / "a.cpp"))
    assert text.startswith(json.dumps(str(link)))                     # 書くのはリンクのパス(字面のまま)
    assert run_hint(tmp_path, view(ws, app / "src")) == ""             # 先のパスは、同じ索引
    # 作業フォルダを指すリンクの先も、作業フォルダの索引
    wlink = tmp_path / "link-to-ws"
    _dir_link(wlink, ws)
    assert run_hint(tmp_path, view(ws, wlink / "src")) == ""


def test_parallel_hooks_announce_once(tmp_path, layout):
    ws, app = layout
    data = json.dumps(view(ws, app)).encode("utf-8")
    procs = [subprocess.Popen([sys.executable, "-I", str(CTXF), "path-hint", "--mcp"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env_for(tmp_path))
             for _ in range(6)]
    outs = [p.communicate(data, timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs)
    said = [json.loads(out)["additionalContext"] for out, _err in outs if out]
    assert len(said) == 1 and json.dumps(str(app)) in said[0]


def test_an_unwritable_record_folder_announces_nothing(tmp_path, layout):
    ws, app = layout
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x", encoding="utf-8")
    assert run_hint(tmp_path, view(ws, app), env=env_for(tmp_path, CF_HOME=str(blocker))) == ""


def test_without_a_session_id_the_record_expires(tmp_path, layout):
    ws, app = layout
    assert run_hint(tmp_path, view(ws, app, session=None))
    assert run_hint(tmp_path, view(ws, app, session=None)) == ""
    old = time.time() - 3 * 3600
    for f in (tmp_path / "home" / "path-hint").rglob("*"):
        if f.is_file():
            os.utime(f, (old, old))
    assert run_hint(tmp_path, view(ws, app, session=None))             # 2 時間を過ぎた印は作り直す


def test_old_session_records_are_removed(tmp_path, layout):
    ws, app = layout
    stale = tmp_path / "home" / "path-hint" / "0123456789abcdef"
    stale.mkdir(parents=True)
    (stale / "fedcba9876543210").write_bytes(b"")
    fresh = tmp_path / "home" / "path-hint" / "1123456789abcdef"
    fresh.mkdir()
    old = time.time() - 8 * 86400
    os.utime(stale, (old, old))
    assert run_hint(tmp_path, view(ws, app, session="new"))
    assert not stale.exists() and fresh.exists()


def test_several_indexes_in_one_note_within_the_length_limit(tmp_path, layout, monkeypatch):
    ws, _app = layout
    folders = [make_index(tmp_path / "many" / (f"Project{i:02d}_" + "x" * 100)) for i in range(12)]
    command = "Get-ChildItem " + " ".join(f'"{f}"' for f in folders)
    first = run_hint(tmp_path, shell(ws, command))
    shown = [f for f in folders if json.dumps(str(f)) in first]
    ctxf = load_launcher(monkeypatch, tmp_path)
    assert 2 <= len(shown) <= ctxf.PATH_HINT_MAX_INDEXES and len(first) <= ctxf.PATH_HINT_MAX_TEXT
    assert " each have their own context-foundation index." in first and " and " in first
    assert "with that folder as directory (several as directories)" in first
    second = run_hint(tmp_path, shell(ws, command))                    # 入りきらなかったものは、次に知らせる
    rest = [f for f in folders if json.dumps(str(f)) in second]
    assert rest and not set(rest) & set(shown)


def test_not_set_up_means_silent_even_with_tools(tmp_path, layout):
    ws, app = layout
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    for name in ("ctxf.py", "pyproject.toml"):          # 隣に .venv の無い、入れたばかりのプラグイン
        shutil.copy2(REPO / name, plugin / name)
    env = env_for(tmp_path, CF_PYTHON=None, CF_HOME=str(tmp_path / "empty-home"))
    assert run_hint(tmp_path, view(ws, app), env=env, ctxf=plugin / "ctxf.py") == ""
    assert run_hint(tmp_path, view(ws, app), env=env, ctxf=plugin / "ctxf.py", mcp=False) == ""
    # 用意が済めば知らせる(用意が無かった間は、知らせ済みにしていない)
    assert run_hint(tmp_path, view(ws, app), env=dict(env, CF_PYTHON=sys.executable), ctxf=plugin / "ctxf.py")


def test_without_tools_the_note_points_to_the_skill_and_cli(tmp_path, layout):
    ws, app = layout
    text = run_hint(tmp_path, view(ws, app), mcp=False)                 # --mcp 無し
    assert OWN_NOTE not in text and f"{CLI_NOTE} {json.dumps(str(app))}." in text
    assert f'The command is python -I "{CTXF}" search --config "{app}" "<question>"' in text
    plain = tmp_path / "plain"                                          # 索引の無い作業フォルダ: 道具は出ていない
    plain.mkdir()
    text = run_hint(tmp_path, view(plain, app, session="s2"))
    assert OWN_NOTE not in text and CLI_NOTE in text
    # 作業フォルダに設定だけがあり索引が無い(サーバーは道具を出さない)
    cfg_only = tmp_path / "cfg-only"
    (cfg_only / ".cf").mkdir(parents=True)
    (cfg_only / ".cf" / "config.toml").write_text("[[source]]\nid = 'a'\nroot = '.'\n", encoding="utf-8")
    text = run_hint(tmp_path, view(cfg_only, app, session="s3"))
    assert OWN_NOTE not in text and CLI_NOTE in text


@pytest.mark.parametrize("name", ["a$(x)", "b;c", "d`e", "f%g%", "h&i"])
def test_unsafe_folder_names_get_no_command(tmp_path, layout, name):
    ws, _app = layout
    try:
        folder = make_index(tmp_path / "odd" / name)
    except OSError:
        pytest.skip(f"このファイルシステムでは作れない名前: {name}")
    text = run_hint(tmp_path, view(ws, folder), mcp=False)
    assert json.dumps(str(folder)) in text and CLI_NOTE in text and "The command is" not in text


def test_quotes_and_control_characters(tmp_path, monkeypatch):
    ctxf = load_launcher(monkeypatch, tmp_path)
    text = ctxf.path_hint_text([('a"b', str(tmp_path / 'a"b'))], False)
    assert '"a\\"b" has its own' in text and "The command is" not in text
    # PowerShell が引用符として読む文字(“ ‘ など)を含むパスも、コマンドの形では書かない。日本語の名前は書く
    smart = tmp_path / "a“b"
    assert "The command is" not in ctxf.path_hint_text([("a“b", str(smart))], False)
    japanese = tmp_path / "参照アプリ"
    assert f'--config "{japanese}"' in ctxf.path_hint_text([("参照アプリ", str(japanese))], False)
    assert ctxf._hint_folder_ok(str(tmp_path / "ok")) is True
    assert ctxf._hint_folder_ok(str(tmp_path / "bad\nline")) is False
    assert ctxf._hint_folder_ok(str(tmp_path / "bad\x1b")) is False
    assert ctxf._hint_folder_ok("C:\\" + "x" * 400) is False
    # 空白(全角スペース・NBSP)は通す。行区切り・書式文字は落とす
    assert ctxf._hint_folder_ok(str(tmp_path / "参照\u3000アプリ")) is True
    assert ctxf._hint_folder_ok(str(tmp_path / "App\u00a0X")) is True
    assert ctxf._hint_folder_ok(str(tmp_path / "a\u2028b")) is False
    assert ctxf._hint_folder_ok(str(tmp_path / "a\u200bb")) is False
    # ドライブの根の索引: "P:\" の \" が閉じ引用符を打ち消すので、コマンドの形では書かない
    text = ctxf.path_hint_text([("P:\\", "P:\\")], False)
    assert text.startswith('"P:\\\\" has its own') and "The command is" not in text


@pytest.mark.parametrize("name", ["参照\u3000アプリ", "App\u00a0X"])
def test_folders_with_unicode_spaces_are_announced(tmp_path, layout, name):
    ws, _app = layout
    folder = make_index(tmp_path / "other" / name)
    text = run_hint(tmp_path, view(ws, folder / "src" / "a.cpp"), mcp=False)
    assert json.dumps(str(folder), ensure_ascii=False) in text
    assert f'--config "{folder}" "<question>"' in text


def test_paths_under_the_plugin_are_not_examined(tmp_path, monkeypatch):
    ctxf = load_launcher(monkeypatch, tmp_path)
    paths = ctxf._hint_paths([("path", str(REPO / "skills" / "context-search" / "SKILL.md")),
                              ("path", str(tmp_path / "x"))], str(tmp_path))
    assert paths == [(str(tmp_path / "x"), False)]


def test_other_folders_in_a_command_that_runs_ctxf_are_announced(tmp_path, layout):
    """ctxf.py を動かすコマンドでも、知らせ済みにするのは --config の値だけ。同じコマンドのほかのパスは知らせる
    (0.6.1 から。それまでは "ctxf.py" の文字があるだけで、どのフォルダも黙って知らせ済みにしていた)。"""
    ws, app = layout
    text = run_hint(tmp_path, shell(ws, f"git diff -- ctxf.py; Get-ChildItem {app / 'src'}"))
    assert json.dumps(str(app)) in text
    other = make_index(tmp_path / "other" / "AppB")
    command = f'python -I x{os.sep}ctxf.py search --config "{app}" "q"; Get-ChildItem {other / "src"}'
    text = run_hint(tmp_path, shell(ws, command, session="s2"))
    assert json.dumps(str(other)) in text and json.dumps(str(app)) not in text
    assert run_hint(tmp_path, view(ws, app, session="s2")) == ""                # --config の値は知らせ済み


def test_config_equals_a_quoted_folder(tmp_path, layout, monkeypatch):
    """--config="空白のあるフォルダ" も、検索に渡したフォルダとして拾う。"""
    ws, _app = layout
    spaced = make_index(ws / "sub dir")
    command = 'python -I x/ctxf.py search --config="sub dir" "q"'
    assert run_hint(tmp_path, shell(ws, command)) == ""
    assert run_hint(tmp_path, view(ws, spaced)) == ""
    ctxf = load_launcher(monkeypatch, tmp_path)
    configs = []
    assert ctxf._hint_command_words(command, configs=configs) == ["x/ctxf.py", "sub dir"]
    assert configs == ["sub dir"]
    assert ctxf._hint_command_words("x --other= 'a b'") == []                   # --config 以外は、値を取りに行かない


def test_a_config_only_cf_in_the_workspace_is_where_the_workspace_stops(tmp_path, outside_any_workspace):
    """作業フォルダの .cf に config.toml だけ(索引はまだ無い)のときは、MCP サーバーと同じく、そこで止まる。
    親の索引は作業フォルダのものではないので、知らせる。道具は出ていないので CLI を案内する。"""
    root = make_index(tmp_path / "root")
    app = root / "app"
    (app / ".cf").mkdir(parents=True)
    (app / ".cf" / "config.toml").write_text("[[source]]\nid = 'a'\nroot = '.'\n", encoding="utf-8")
    (root / "lib").mkdir()
    text = run_hint(tmp_path, view(app, root / "lib" / "x.cpp"))
    assert json.dumps(str(root)) in text and CLI_NOTE in text


@pytest.mark.skipif(os.name != "nt", reason="ドライブ文字は Windows だけ")
def test_other_network_drives_are_not_examined(tmp_path, monkeypatch):
    """Windows: 作業フォルダと別の、割り当てたネットワークドライブは、ファイルに触れずに捨てる。"""
    ctxf = load_launcher(monkeypatch, tmp_path)
    types = {"Z:\\": 4, "Y:\\": 3}
    monkeypatch.setattr(ctxf, "_hint_drive_type", lambda root: types.get(root, 0))
    cache = {}
    assert ctxf._hint_remote("Z:\\proj\\a.cpp", "C:\\ws", cache) is True
    assert ctxf._hint_remote("Y:\\proj\\a.cpp", "C:\\ws", cache) is False
    assert ctxf._hint_remote("z:\\proj\\a.cpp", "Z:\\ws", cache) is False        # 作業フォルダと同じドライブは調べる


def test_huge_input_is_read_to_the_end(tmp_path, monkeypatch):
    """上限を超える入力も最後まで読み捨ててから終わる(書き込むホストの側でパイプを切らない)。"""
    ctxf = load_launcher(monkeypatch, tmp_path)
    stdin = io.BytesIO(b"x" * (3 * (1 << 20) + 5))
    assert ctxf.path_hint(mcp=True, stdin=stdin) == 0
    assert stdin.read() == b""


def test_path_hint_does_not_import_heavy_modules(tmp_path, layout):
    """hook は道具ごとに動く。where と setup だけが使う重いモジュールを読まない(時間ではなく import の有無を見る)。"""
    ws, app = layout
    r = subprocess.run([sys.executable, "-I", "-X", "importtime", str(CTXF), "path-hint", "--mcp"],
                       input=json.dumps(view(ws, app)), capture_output=True, text=True, encoding="utf-8",
                       env=env_for(tmp_path), timeout=60)
    assert r.returncode == 0 and "additionalContext" in r.stdout
    imported = {line.rsplit("|", 1)[-1].strip() for line in r.stderr.splitlines() if line.startswith("import time:")}
    assert "json" in imported
    assert not imported & {"shutil", "platform", "sqlite3"}, imported & {"shutil", "platform", "sqlite3"}


def test_note_text_is_the_golden_text(tmp_path, outside_any_workspace):
    """知らせる文の形(道具が出ているときと、出ていないとき)。文言を変えたら CF_UPDATE_GOLDEN=1 で書き直す。"""
    ws = make_index(tmp_path / "ws")
    engine = make_index(ws / "Engine")
    text = run_hint(tmp_path, view(ws, engine / "src" / "x.cpp"))
    assert_golden("path_hint_mcp.txt", text.encode("utf-8"))
    plain = tmp_path / "plain"
    engine = make_index(plain / "Engine")
    text = run_hint(tmp_path, view(plain, engine / "src" / "x.cpp", session="s2"), mcp=False)
    text = text.replace(str(CTXF), "<CTXF>").replace(str(engine), "<DIR>")
    assert_golden("path_hint_cli.txt", text.encode("utf-8"))
