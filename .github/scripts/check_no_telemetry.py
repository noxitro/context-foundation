"""Check that this tool keeps onnxruntime from sending usage records.

Run it where there is no network (CI uses `unshare -n`). onnxruntime (1.29 and
later; on Windows, 1.31 and later) creates a folder with a device id and a
cache of records when it starts its sender, and skips all of it when
ORT_DISABLE_TELEMETRY is set.

1. control: plain `import onnxruntime` must leave that folder. If it does not,
   this check could not notice a sender, so it fails and needs a look.
2. the tool: loading onnxruntime the way the tool does must leave nothing.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

# onnxruntime sends nothing when one of these is set, which would hide a problem
CI_NAMES = ("CI", "TF_BUILD", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI", "TRAVIS", "JENKINS_URL", "CODEBUILD_BUILD_ID",
            "BUILDKITE", "TEAMCITY_VERSION", "APPVEYOR", "BITBUCKET_BUILD_NUMBER", "SYSTEM_TEAMFOUNDATIONCOLLECTIONURI")
FOLDER_NAMES = ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_CACHE_HOME")


def clean_env(home: Path) -> dict[str, str]:
    """The environment of an ordinary PC, with the per-user folders in home."""
    drop = {*CI_NAMES, "ORT_DISABLE_TELEMETRY", "HF_HUB_DISABLE_TELEMETRY"}
    env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
    return env | {name: str(home) for name in FOLDER_NAMES}


def traces(home: Path) -> list[str]:
    return sorted(p.relative_to(home).as_posix() for p in Path(home).rglob("*") if "onnxruntime" in p.name.lower())


def run(code: str) -> list[str]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        subprocess.run([sys.executable, "-c", code], env=clean_env(Path(d)), check=True)
        return traces(Path(d))


def main() -> int:
    import socket
    try:
        socket.create_connection(("pypi.org", 443), timeout=5).close()
    except OSError:
        pass
    else:
        print("This machine has a network. Run this where nothing can be sent.")
        return 2
    control = run("import onnxruntime; print('onnxruntime', onnxruntime.__version__)")
    print("plain onnxruntime leaves:", control)
    tool = run("from context_foundation.embed import load_onnxruntime as f; f()")
    print("the tool leaves:", tool)
    if not control:
        print("NG: plain onnxruntime left nothing, so this check cannot notice a sender")
    if tool:
        print("NG: the tool started the sender")
    return 0 if control and not tool else 1


if __name__ == "__main__":
    raise SystemExit(main())
