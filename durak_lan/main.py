"""CLI-точка входа: аргументы, логирование и запуск приложения."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Sequence

from . import __version__
from .config import (
    APP_NAME,
    AppSettings,
    normalize_player_name,
)
from .paths import default_data_dir, ensure_data_dirs, logs_dir
from .storage import load_settings

logger = logging.getLogger("durak_lan")

__all__ = ["build_parser", "setup_logging", "main"]


def build_parser() -> argparse.ArgumentParser:
    """Создаёт парсер аргументов командной строки."""
    parser = argparse.ArgumentParser(
        prog="durak-lan",
        description="Durak LAN — сетевой «Дурак» для локальной сети (2–6 игроков).",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--host", action="store_true", help="открыть GUI сразу в режиме хозяина стола")
    parser.add_argument("--connect", metavar="IP", help="открыть GUI и подключиться к столу по адресу")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="TCP-порт стола для --host (по умолчанию 54322) или порт для --connect",
    )
    parser.add_argument(
        "--discovery-port",
        type=int,
        default=None,
        help="UDP-порт обнаружения столов (по умолчанию 54321)",
    )
    parser.add_argument("--name", default=None, help="имя игрока (до 20 символов)")
    parser.add_argument("--data-dir", default=None, help="папка для settings.json, saves/ и logs/")
    parser.add_argument("--debug", action="store_true", help="подробный журнал и вывод отладки в консоль")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="выполнить встроенную headless-проверку сборки (движок, сеть, боты, UI) и выйти",
    )
    return parser


def _valid_port_or_none(value: int | None, option: str) -> int | None:
    if value is None:
        return None
    if not 1024 <= value <= 65535:
        raise SystemExit(f"{option}: порт должен быть в диапазоне 1024…65535.")
    return value


def setup_logging(data_dir: Path, *, debug: bool = False) -> None:
    """Настраивает ротационный файл ``logs/durak_lan.log`` и (при debug) консоль."""
    logs = logs_dir(Path(data_dir))
    logs.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    if not any(getattr(h, "_durak_handler", False) for h in root.handlers):
        file_handler = RotatingFileHandler(
            logs / "durak_lan.log",
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG if debug else logging.INFO)
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        file_handler._durak_handler = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)
        if debug:
            console = logging.StreamHandler()
            console.setLevel(logging.DEBUG)
            console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
            console._durak_handler = True  # type: ignore[attr-defined]
            root.addHandler(console)
    # Pygame приветствие и шумные сторонние логгеры не нужны в обычном режиме.
    logging.getLogger("pygame").setLevel(logging.WARNING)


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI. Возвращает код завершения процесса."""
    parser = build_parser()
    args = parser.parse_args(argv)
    port = _valid_port_or_none(args.port, "--port")
    discovery_port = _valid_port_or_none(args.discovery_port, "--discovery-port")
    data_dir = default_data_dir(args.data_dir)
    ensure_data_dirs(data_dir)
    setup_logging(data_dir, debug=args.debug)
    settings: AppSettings = load_settings(data_dir)
    if args.name:
        settings.player_name = normalize_player_name(args.name)
    if port is not None:
        settings.tcp_port = port
    if discovery_port is not None:
        settings.discovery_port = discovery_port

    if args.self_test:
        # До импорта Pygame: настоящее окно и звук для самопроверки не нужны.
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ["SDL_AUDIODRIVER"] = "dummy"
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        from .selftest import run_selftest

        result = run_selftest(data_dir=data_dir / "selftest")
        return result

    try:
        from .ui.app import App
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось загрузить интерфейс: {exc}", file=sys.stderr)
        logger.exception("Ошибка импорта интерфейса")
        return 1
    try:
        app = App(data_dir=data_dir, settings=settings)
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось запустить {APP_NAME}: {exc}", file=sys.stderr)
        logger.exception("Ошибка запуска приложения")
        return 1
    try:
        if args.host:
            room = f"Стол {settings.player_name}"
            app.start_host(settings.player_name, room, settings.rules)
        elif args.connect:
            app.begin_connect(args.connect, port or settings.tcp_port, settings.player_name)
        app.run()
    except KeyboardInterrupt:
        logger.info("Получен SIGINT — завершаем работу.")
        app.shutdown()
    finally:
        app.shutdown()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
