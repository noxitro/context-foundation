"""使う部品(onnxruntime・huggingface_hub)が、動作の記録を外へ送らないようにしていること。異常終了したときの、
Windows のエラー報告も動かさない。

ここでは送信を起こさない: 切っていない状態との比べ(送る仕組みが始まることの確認)は、ネットワークの無い所で
CI が行う(.github/scripts/check_no_telemetry.py)。"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import context_foundation
from context_foundation import embed, webui

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
from check_no_telemetry import clean_env, traces  # noqa: E402


def test_the_launcher_and_the_package_turn_off_the_same_things():
    tree = ast.parse((ROOT / "ctxf.py").read_text(encoding="utf-8"))
    launcher = next(ast.literal_eval(n.value) for n in tree.body
                    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "NO_TELEMETRY")
    assert launcher == context_foundation.NO_TELEMETRY


@pytest.mark.parametrize("code", ["import context_foundation", "import runpy; runpy.run_path('ctxf.py')"])
def test_a_user_setting_does_not_turn_it_back_on(code):
    env = dict(os.environ, ORT_DISABLE_TELEMETRY="0", HF_HUB_DISABLE_TELEMETRY="0", PYTHONPATH=os.pathsep.join(
        [str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]))
    check = "; import os; print(os.environ['ORT_DISABLE_TELEMETRY'], os.environ['HF_HUB_DISABLE_TELEMETRY'])"
    out = subprocess.run([sys.executable, "-c", code + check], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.split() == ["1", "1"], out.stderr


def test_huggingface_hub_sees_the_setting():
    code = ("import context_foundation.embed\nfrom huggingface_hub import constants\n"
            "print(constants.HF_HUB_DISABLE_TELEMETRY)")
    env = {k: v for k, v in os.environ.items() if k != "HF_HUB_DISABLE_TELEMETRY"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "True", out.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows のエラー報告は Windows だけ")
def test_a_crash_does_not_start_windows_error_reporting(monkeypatch):
    """報告に付くメモリの写しには、読んでいたファイルの一部が入ることがある。パッケージを読み込むと、エラー報告を
    動かさない設定(2)が足され、前からの設定(ここでは 1)は残る。画面から開くエディターには引き継がない。"""
    code = ("import ctypes; k = ctypes.windll.kernel32; k.SetErrorMode(1); before = k.GetErrorMode(); "
            "import context_foundation; print(before, k.GetErrorMode())")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]))
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.split() == ["1", "3"], out.stderr
    seen = {}
    monkeypatch.setattr(webui.subprocess, "Popen", lambda argv, **kw: seen.update(kw))
    webui.launch_detached(["editor.exe"])
    assert seen["creationflags"] & subprocess.CREATE_DEFAULT_ERROR_MODE


def test_onnxruntime_is_only_loaded_where_it_is_turned_off(monkeypatch):
    calls = []
    fake = SimpleNamespace(disable_telemetry_events=lambda: calls.append(1), get_available_providers=lambda: [])
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    assert embed.gpu_provider() is None and calls == [1]
    found = [f"{p.name}:{n.lineno}" for p in (ROOT / "src").rglob("*.py")
             for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
             if (isinstance(n, ast.Import) and any(a.name.split(".")[0] == "onnxruntime" for a in n.names))
             or (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "onnxruntime")]
    assert len(found) == 1 and found[0].startswith("embed.py:"), found


def test_loading_onnxruntime_starts_no_sender(tmp_path):
    """onnxruntime(1.29 から。Windows 版は 1.31 から)は、送る仕組みを始めると、PC を見分ける番号と、送る前の記録の
    置き場を作る。"""
    pytest.importorskip("onnxruntime")
    out = subprocess.run([sys.executable, "-c", "from context_foundation.embed import load_onnxruntime as f; f()"],
                         cwd=ROOT, env=clean_env(tmp_path), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert traces(tmp_path) == []


@pytest.mark.parametrize(("repo", "endpoint", "token"), [
    ("intfloat/multilingual-e5-small", "", False), ("intfloat/multilingual-e5-small", "https://mirror.example", None),
    ("hotchpotch/japanese-reranker-xsmall-v2", "", False), ("some-org/some-model", "", None)])
def test_a_public_model_is_fetched_without_the_saved_token(tmp_path, monkeypatch, repo, endpoint, token):
    import huggingface_hub
    seen = []

    def fetch(repo_id, filename, revision, local_dir, token):
        seen.append(token)
        (Path(local_dir) / filename).parent.mkdir(parents=True, exist_ok=True)
        (Path(local_dir) / filename).write_bytes(b"x")

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fetch)
    monkeypatch.setattr(embed, "model_folder", lambda spec: tmp_path / "model")
    monkeypatch.setenv("HF_ENDPOINT", endpoint)
    spec = SimpleNamespace(repo=repo, revision="r", onnx_file="model.onnx", tokenizer_file="tokenizer.json", files={},
                           model_dir="", model_dir_source="", license="MIT")
    embed.download_model(spec, log=lambda s: None)
    assert seen == [token, token]
