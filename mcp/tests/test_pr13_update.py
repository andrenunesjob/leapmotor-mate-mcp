import os
from pathlib import Path
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/update-upstream.sh"


@pytest.mark.parametrize("scenario", ["clean", "conflict", "diverged"])
def test_monthly_update(tmp_path, scenario):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
               GIT_AUTHOR_EMAIL="fixture@example.test", GIT_COMMITTER_EMAIL="fixture@example.test")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, env=env, text=True).strip()

    git("init", "-b", "main")
    file = tmp_path / "mate.txt"
    file.write_text("base")
    git("add", ".")
    git("commit", "-m", "base")
    git("branch", "mcp")
    upstream = tmp_path / ".git/release"
    git("clone", "--no-local", ".", str(upstream))
    git("remote", "add", "upstream", str(upstream))
    (upstream / "mate.txt").write_text("release")
    git("-C", str(upstream), "commit", "-am", "release")
    git("-C", str(upstream), "tag", "v2")
    if scenario == "diverged":
        git("commit", "--allow-empty", "-m", "local")
    main = git("rev-parse", "main")
    git("switch", "mcp")
    (file if scenario == "conflict" else tmp_path / "fork").write_text("fork")
    git("add", ".")
    git("commit", "-m", "fork")
    fork = git("rev-parse", "HEAD")
    for cmd in ("python", "python3", "docker"):
        stub = tmp_path / ".git" / cmd
        stub.write_text('#!/bin/sh\necho "$@" >> .git/checks\n')
        stub.chmod(0o700)
    env["PATH"] = str(tmp_path / ".git") + os.pathsep + env["PATH"]
    result = subprocess.run(["bash", SCRIPT, "v2"], cwd=tmp_path, env=env, text=True, capture_output=True)
    assert git("rev-parse", "mcp") == fork
    checks = tmp_path / ".git/checks"
    if scenario == "diverged":
        assert result.returncode and "diverged" in result.stderr and not checks.exists()
        assert git("rev-parse", "main") == main
        return
    assert git("branch", "--show-current") == "upstream/v2"
    assert git("rev-parse", "main") == git("rev-parse", "v2")
    if scenario == "conflict":
        assert result.returncode and "Unmerged paths:\nmate.txt" in result.stderr and not checks.exists()
        assert git("diff", "--name-only", "--diff-filter=U") == "mate.txt"
    else:
        assert result.returncode == 0, result.stderr
        assert git("rev-parse", "HEAD^1") == fork
        assert git("rev-parse", "HEAD^2") == git("rev-parse", "v2")
        assert checks.read_text().splitlines() == ["-m pytest -q", "-m pytest -q mcp/tests",
            "mcp/scripts/check_docs.py .", "build -f mcp/Dockerfile -t leapmotor-mate-mcp:upstream-test ."]
