"""Opens a folder in the system file manager."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QUrl
from PySide6.QtGui import QDesktopServices

logger = logging.getLogger(__name__)


def system_environment(env: dict[str, str], bundle_dirs: list[str]) -> dict[str, str]:
    """Return ``env`` as it was before the packaged app added its own folders.

    The packaged app points LD_LIBRARY_PATH at its bundled libraries. A system
    program that inherits this loads our Qt instead of its own and crashes.
    """
    result = dict(env)
    original = result.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is None:
        result.pop("LD_LIBRARY_PATH", None)
    else:
        result["LD_LIBRARY_PATH"] = original

    def is_ours(entry: str) -> bool:
        return any(entry == d or entry.startswith(d + "/") for d in bundle_dirs)

    for name in ("PATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        if name in result:
            kept = [e for e in result[name].split(":") if not is_ours(e)]
            if kept:
                result[name] = ":".join(kept)
            else:
                del result[name]
    return result


def open_folder(path: Path) -> bool:
    """Create the folder if needed and show it. Returns False if that failed."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Could not create folder %s: %s", path, exc)
        return False

    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        bundle_dirs = [d.rstrip("/") for d in (os.environ.get("APPDIR"), getattr(sys, "_MEIPASS", None)) if d]
        environment = QProcessEnvironment()
        for name, value in system_environment(dict(os.environ), bundle_dirs).items():
            environment.insert(name, value)
        process = QProcess()
        process.setProgram("xdg-open")
        process.setArguments([str(path)])
        process.setProcessEnvironment(environment)
        result = process.startDetached()
        opened = result[0] if isinstance(result, tuple) else bool(result)
    else:
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    if not opened:
        logger.warning("Could not open folder %s", path)
    return opened
