"""Встроенная headless-проверка сборки: движок, сеть, боты и отрисовка UI.

Запускается командой ``DurakLAN.exe --self-test``. Не открывает настоящее
окно (SDL dummy) и не требует сети; код возврата 0 означает успех. Полезен
для проверки, что onefile-сборка PyInstaller содержит все нужные модули.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from pathlib import Path

from .ai.simple_bot import SimpleBot
from .config import AppSettings, RuleVariant
from .local_game import LocalGame
from .network.protocol import MessageReader, decode_message, encode_message, make_join

logger = logging.getLogger(__name__)

__all__ = ["run_selftest"]


def _check_engine_and_bots() -> int:
    """Сыграть несколько партий «бот за человека против ботов» и вернуть число действий."""
    cases = [
        (RuleVariant(transfer_enabled=True), 2, 1),
        (RuleVariant(transfer_enabled=True, trump_swap_enabled=True, deck_size=52), 2, 2),
        (RuleVariant(trump_swap_enabled=True), 5, 3),
    ]
    bot = SimpleBot("Проверка")
    moves = 0
    for rules, opponents, seed in cases:
        game = LocalGame(rules, "Тест", opponents, seed=seed)
        steps = 0
        while not game.is_over and steps < 5000:
            if game.next_bot_action() is not None:
                game.step_bot()
            else:
                action = bot.choose_action(game.game, game.human_id)
                if action is None:
                    raise RuntimeError("Самопроверка: нет допустимого действия человека.")
                game.apply_human(action)
            steps += 1
        if not game.is_over:
            raise RuntimeError("Самопроверка: партия с ботами не завершилась.")
        game.game.validate()
        moves += steps
    return moves


def _check_protocol() -> None:
    """Проверить кадрирование и сборку сообщения без открытия сокетов."""
    first = encode_message(make_join("Проверка", "1.0.0"))
    second = encode_message({"type": "ping", "t": 7})
    reader = MessageReader()
    messages = reader.feed(first[:5])
    if messages:
        raise RuntimeError("Самопроверка: неполный кадр разобран преждевременно.")
    messages = reader.feed(first[5:] + second)
    if [decode_message(first).get("type"), *[m.get("type") for m in messages]] != [
        "join",
        "join",
        "ping",
    ]:
        raise RuntimeError("Самопроверка: протокол кадрирования вернул неожиданные данные.")


def _check_ui(data_dir: Path) -> None:
    """Создать App в dummy-режиме, сменить тему, отрисовать лобби и пару кадров партии."""
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    from .ui.app import App

    app = App(
        data_dir=str(data_dir),
        settings=AppSettings(player_name="Проверка", theme="night"),
        window_size=(1000, 700),
        auto_discovery=False,
    )
    try:
        app.update(0.016)
        app.render()
        app.set_theme("light")
        app.update(0.016)
        app.render()
        app.set_theme("night")
        if not app.begin_offline(1, RuleVariant(transfer_enabled=True, trump_swap_enabled=True)):
            raise RuntimeError("Самопроверка: не удалось открыть одиночную партию.")
        for _ in range(20):
            app.update(0.1)
            app.render()
            if getattr(app.screen, "result", None) is not None:
                break
        if app.screen_kind != "game" or getattr(app.screen, "state", None) is None:
            raise RuntimeError("Самопроверка: игровой экран не получил состояние.")
    finally:
        app.shutdown()


def run_selftest(*, data_dir: str | os.PathLike[str] | None = None) -> int:
    """Выполняет самопроверку. Возвращает 0 при успехе, 1 при ошибке."""
    started = time.monotonic()
    base = Path(data_dir) if data_dir is not None else None
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        if base is None:
            temp_dir = tempfile.TemporaryDirectory(prefix="durak-lan-selftest-")
            base = Path(temp_dir.name)
        base.mkdir(parents=True, exist_ok=True)
        moves = _check_engine_and_bots()
        _check_protocol()
        _check_ui(base / "ui")
        elapsed = time.monotonic() - started
        message = f"SELFTEST OK: engine/bots/protocol/UI; {moves} действий, {elapsed:.2f} с"
        print(message, flush=True)
        logger.info(message)
        return 0
    except Exception as exc:  # noqa: BLE001 - самопроверка должна вернуть код, а не traceback
        print(f"SELFTEST FAILED: {type(exc).__name__}: {exc}", flush=True)
        logger.exception("Самопроверка сборки не пройдена")
        return 1
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_selftest())
