"""Tests for opening folders from the packaged app."""

import os
import sys
import time

import pytest

from funscript_gateway.ui.open_folder import open_folder, system_environment


def test_bundle_paths_are_removed():
    env = {
        "LD_LIBRARY_PATH": "/tmp/.mount_x/usr/bin/_internal",
        "PATH": "/tmp/.mount_x/usr/bin:/usr/bin",
        "QT_PLUGIN_PATH": "/tmp/.mount_x/usr/bin/_internal/PySide6",
        "HOME": "/home/u",
    }
    assert system_environment(env, ["/tmp/.mount_x"]) == {"PATH": "/usr/bin", "HOME": "/home/u"}


def test_original_library_path_is_restored():
    env = {"LD_LIBRARY_PATH": "/bundle:/mine", "LD_LIBRARY_PATH_ORIG": "/mine"}
    assert system_environment(env, ["/bundle"]) == {"LD_LIBRARY_PATH": "/mine"}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux packaging only")
def test_packaged_app_starts_xdg_open_with_clean_environment(tmp_path, monkeypatch):
    fake = tmp_path / "bin" / "xdg-open"
    fake.parent.mkdir()
    out = tmp_path / "out"
    fake.write_text(f'#!/bin/sh\necho "$1|$LD_LIBRARY_PATH|" > {out}.tmp && mv {out}.tmp {out}\n')
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/bundle", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle")
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    folder = tmp_path / "my logs"
    assert open_folder(folder)
    for _ in range(100):
        if out.exists():
            break
        time.sleep(0.02)
    assert out.read_text().strip() == f"{folder}||"
