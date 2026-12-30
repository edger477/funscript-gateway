"""Entry point for funscript-gateway."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from funscript_gateway.config import CONFIG_DIR, LOG_PATH, load_config, save_config


def setup_logging(debug: bool = False) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        LOG_PATH,
        maxBytes=1 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=[handler],
    )
    # Also log to stderr so the user sees output when running from a terminal.
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(level)
    console.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(console)


logger = logging.getLogger(__name__)


def install_exception_logging() -> None:
    """Route otherwise-unreported exceptions into the log file.

    Exceptions raised in Qt slots, worker threads and asyncio callbacks are
    by default only printed to stderr, which the packaged Windows exe and the
    AppImage do not show.
    """
    def _sys_hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        logger.error(
            "Unhandled exception in thread %s",
            args.thread.name if args.thread else "?",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def _asyncio_exception_handler(loop, context: dict) -> None:
    exc = context.get("exception")
    logger.error(
        "Unhandled asyncio error: %s", context.get("message", ""),
        exc_info=(type(exc), exc, exc.__traceback__) if exc else None,
    )


async def async_main(
    app_state, player_manager, engine, output_manager, input_poller, data_logger, arousal_monitor
) -> None:
    """Start all async components and keep running until cancelled."""
    await player_manager.start()
    await output_manager.start()
    await input_poller.start()
    await data_logger.start()
    await arousal_monitor.start()
    try:
        # Run until QApplication quits (which cancels the event loop).
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        pass
    finally:
        logger.info("Shutting down…")
        await arousal_monitor.shutdown()
        await data_logger.stop()
        await input_poller.stop()
        await output_manager.stop()
        await player_manager.stop()
        try:
            save_config(app_state.config)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to save config on shutdown: %s", exc)


def main() -> None:
    parser = argparse.ArgumentParser(description="funscript-gateway")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    setup_logging(debug=args.debug)
    install_exception_logging()
    logger.info("funscript-gateway starting.")

    # Qt must be imported after logging setup.
    from PySide6.QtWidgets import QApplication
    import qasync

    from funscript_gateway.app_state import AppState
    from funscript_gateway.arousal.monitor import ArousalMonitor
    from funscript_gateway.funscript.engine import FunscriptEngine
    from funscript_gateway.outputs.data_logger import DataLogger
    from funscript_gateway.outputs.input_poller import InputPoller
    from funscript_gateway.outputs.manager import OutputManager
    from funscript_gateway.player.manager import PlayerConnectionManager
    from funscript_gateway.ui.main_window import MainWindow
    from funscript_gateway.ui.tray import SystemTrayIcon

    app = QApplication(sys.argv)
    app.setApplicationName("funscript-gateway")
    app.setQuitOnLastWindowClosed(False)

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)
    loop.set_exception_handler(_asyncio_exception_handler)

    # Build shared state.
    app_state = AppState()
    app_state.config = load_config()
    app_state.inputs = app_state.config.inputs  # same list — mutations always visible to both

    # Build components.
    player_manager = PlayerConnectionManager(app_state)
    engine = FunscriptEngine(app_state)
    output_manager = OutputManager(app_state, engine)
    input_poller = InputPoller(app_state)
    data_logger = DataLogger(app_state)
    arousal_monitor = ArousalMonitor(app_state)

    # Connect player state changes to the funscript engine.
    app_state.player_state_changed.connect(engine.on_player_state_changed)

    # Build UI.
    window = MainWindow(app_state, engine, output_manager, player_manager, data_logger, arousal_monitor)
    tray = SystemTrayIcon(window, app_state)
    tray.show()
    window.show()

    with loop:
        main_task = asyncio.ensure_future(
            async_main(
                app_state, player_manager, engine, output_manager, input_poller, data_logger, arousal_monitor
            )
        )
        tray.quit_requested.connect(main_task.cancel)
        loop.run_until_complete(main_task)

    logger.info("funscript-gateway exited.")


if __name__ == "__main__":
    main()
