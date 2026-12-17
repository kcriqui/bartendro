"""The build date and time in the corner of every page (build.py)."""

import subprocess

from bartendro.build import build_time


def package(tmp_path):
    p = tmp_path / "src" / "bartendro"
    p.mkdir(parents=True)
    return p


def test_the_build_file_wins(tmp_path):
    p = package(tmp_path)
    (p / "BUILD").write_text("2026-12-16T10:25:07-0800\n")  # as `date` in the Dockerfile writes it
    assert f"{build_time(p):%Y-%m-%d %H:%M}" == "2026-12-16 10:25"


def test_a_clone_uses_its_last_commit(tmp_path):
    p = package(tmp_path)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    assert build_time(p) is None  # no commits yet
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True,
                   env={"PATH": "/usr/bin:/bin", "GIT_COMMITTER_DATE": "2026-01-02T03:04:05-08:00"})
    assert f"{build_time(p):%Y-%m-%d %H:%M}" == "2026-01-02 03:04"


def test_unknown_is_none(tmp_path):
    p = package(tmp_path)
    assert build_time(p) is None
    (p / "BUILD").write_text("nonsense")
    assert build_time(p) is None
