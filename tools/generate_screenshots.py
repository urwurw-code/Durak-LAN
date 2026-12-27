"""Генерирует иллюстрации для README в headless-режиме Pygame.

Запуск из корня проекта::

    python tools/generate_screenshots.py

Скрипт не требует дисплея, сети или реальных игроков: для игрового экрана
используется детерминированная позиция, построенная чистым движком.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pygame  # noqa: E402

from durak_lan.config import APP_VERSION, AppSettings  # noqa: E402
from durak_lan.engine import (  # noqa: E402
    Game,
    GameEvent,
    RuleVariant,
)
from durak_lan.network import HostInfo  # noqa: E402
from durak_lan.ui.app import App  # noqa: E402
from durak_lan.ui.game_screen import GameScreen  # noqa: E402

WIDTH, HEIGHT = 1280, 820


class _FakeDiscovery:
    """Статический список столов для красивого скриншота браузера лобби."""

    def __init__(self, hosts: list[HostInfo]) -> None:
        self._hosts = hosts

    def hosts(self) -> list[HostInfo]:
        return list(self._hosts)

    def clear(self) -> None:
        pass

    def stop(self) -> None:
        pass


def _demo_hosts(now: float) -> list[HostInfo]:
    rules_standard = RuleVariant().to_dict()
    rules_transfer = RuleVariant(transfer_enabled=True, deck_size=52).to_dict()
    rules_swap = RuleVariant(trump_swap_enabled=True, max_throw_in_later_bouts=8).to_dict()
    return [
        HostInfo(
            name="Стол «Пятница»",
            ip="192.168.1.42",
            tcp_port=54322,
            players=2,
            max_players=6,
            version=APP_VERSION,
            rules=rules_transfer,
            last_seen=now,
        ),
        HostInfo(
            name="Кухня на Маяковской",
            ip="192.168.1.57",
            tcp_port=54322,
            players=4,
            max_players=6,
            version=APP_VERSION,
            rules=rules_swap,
            last_seen=now,
        ),
        HostInfo(
            name="Подкидной у Алексея",
            ip="192.168.1.73",
            tcp_port=54322,
            players=1,
            max_players=6,
            version=APP_VERSION,
            rules=rules_standard,
            last_seen=now,
        ),
    ]


def _event(seq: int, kind: str, player: str | None, message: str, **data: object) -> GameEvent:
    return GameEvent(seq=seq, type=kind, message=message, player=player, data=dict(data))


def _demo_game() -> Game:
    """Валидная позиция: идёт второй кон, бьются 7♥, 9♣, не побита Д♦."""
    players = ["you", "bot-1", "bot-2"]
    names = {"you": "Игрок", "bot-1": "Марина", "bot-2": "Алексей"}
    hands = {
        "you": ["8S", "9S", "10S", "KD", "6H", "KH"],
        "bot-1": ["6C", "7C", "8C", "10C", "QC", "AC"],
        "bot-2": ["6D", "7D", "8D", "9D", "10D", "JD"],
    }
    deck = ["7S", "JS", "QS", "KS", "AS", "8H", "9H", "JH", "QH", "AH", "KC", "AD", "6S"]
    table = [
        {"attack": "7H", "defense": "10H"},
        {"attack": "9C", "defense": "JC"},
        {"attack": "QD", "defense": None},
    ]
    events = [
        _event(1, "attack", "bot-1", "Марина атакует: 7♥.", card="7H"),
        _event(2, "defend", "you", "Игрок бьёт 7♥ картой 10♥.", card="10H", target="7H"),
        _event(3, "attack", "bot-1", "Марина подкидывает: 9♣.", card="9C"),
        _event(4, "defend", "you", "Игрок бьёт 9♣ картой В♣.", card="JC", target="9C"),
        _event(5, "attack", "bot-1", "Марина подкидывает: Д♦.", card="QD"),
    ]
    return Game.from_setup(
        rules=RuleVariant(transfer_enabled=True, trump_swap_enabled=True),
        players=players,
        names=names,
        hands=hands,
        deck=deck,
        table=table,
        attacker="bot-1",
        defender="you",
        phase="defense",
        bout=2,
        event_log=events,
        seq=14,
    )


def _demo_result(screen: GameScreen) -> dict[str, object]:
    """Правдоподобный итог для иллюстрации окна результатов."""
    return {
        "is_over": True,
        "fool": "bot-2",
        "fool_name": "Алексей",
        "is_draw": False,
        "winners": ["you", "bot-1"],
        "finished": ["bot-1", "you"],
        "players": [
            {"id": "you", "name": "Игрок", "cards_left": 0, "finished": True},
            {"id": "bot-1", "name": "Марина", "cards_left": 0, "finished": True},
            {"id": "bot-2", "name": "Алексей", "cards_left": 4, "finished": False},
        ],
        "revealed_hands": {"bot-2": ["6D", "9D", "10D", "JD"]},
        "aborted": False,
        "reason": "finished",
    }


def _render(app: App, name: str) -> None:
    app.render()
    target = app.output_dir / name
    pygame.image.save(app.surface, str(target))
    print(f"  сохранено: {target.relative_to(ROOT)}")


def generate(output_dir: Path) -> None:
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    data_dir = ROOT / ".tmp" / "screenshots-data"
    if data_dir.exists():
        shutil.rmtree(data_dir, ignore_errors=True)
    app = App(
        data_dir=str(data_dir),
        settings=AppSettings(player_name="Игрок", theme="night"),
        window_size=(WIDTH, HEIGHT),
        auto_discovery=False,
    )
    app.output_dir = output_dir  # type: ignore[attr-defined]
    try:
        app.surface.fill(app.theme.bg)
        pygame.display.flip()
        # 1. Лобби с найденными столами и выбранным хостом.
        app.surface = pygame.display.set_mode((WIDTH, HEIGHT), pygame.RESIZABLE)
        app.width, app.height = app.surface.get_size()
        app.set_theme("night")
        app.screen._mouse_override = (WIDTH - 20, HEIGHT - 20)
        app.discovery = _FakeDiscovery(_demo_hosts(time.monotonic()))
        app.screen.ip_input.set_text("192.168.1.42")
        app.screen.port_input.set_text("54322")
        app.screen.selected_host_key = ("192.168.1.42", 54322)
        app.update(0.016)
        _render(app, "lobby_dark.png")

        # 2. Светлая тема лобби.
        app.set_theme("light")
        app.update(0.016)
        _render(app, "lobby_light.png")
        app.set_theme("night")

        # 3. Комната ожидания (хозяин и три гостя).
        rules = RuleVariant(transfer_enabled=True, trump_swap_enabled=True)
        players = [
            {"id": "host", "name": "Игрок", "seat": 0, "ready": True, "is_host": True, "connected": True},
            {"id": "m", "name": "Марина", "seat": 1, "ready": True, "is_host": False, "connected": True},
            {"id": "a", "name": "Алексей", "seat": 2, "ready": True, "is_host": False, "connected": True},
            {"id": "o", "name": "Ольга", "seat": 3, "ready": False, "is_host": False, "connected": True},
        ]
        app.discovery = None
        app.net_role = "host"
        app.net_player_id = "host"
        app.net_transport = None
        app.net_lobby = {
            "type": "lobby_state",
            "you": "host",
            "players": players,
            "rules": rules.to_dict(),
            "host_id": "host",
            "room_name": "Стол «Пятница»",
            "phase": "lobby",
            "can_start": False,
            "min_players": 2,
            "max_players": 6,
            "your_ready": True,
        }
        app.net_server_address = ("192.168.1.42", 54322)
        app.screen._mouse_override = (10, HEIGHT - 10)
        app.update(0.016)
        _render(app, "lobby_room.png")

        # 4. Игровой экран с картами на столе, чатом и выбранной картой.
        app.net_lobby = None
        app.net_role = None
        app.net_player_id = None
        app.net_server_address = None
        app.net_transport = None
        game = _demo_game()
        view = game.view("you")
        screen = GameScreen(app, mode="network", you="you", local_game=None)
        app.screen = screen
        app.screen_kind = "game"
        screen.on_game_state(view, initial=True)
        screen.chat.add("Марина", "Беру, пожалуй. Удача сегодня на моей стороне.", own=False)
        screen.chat.add("Игрок", "Посмотрим, посмотрим.", own=True)
        screen.chat.add("Алексей", "Не спеши с выводами, кон ещё не закрыт.", own=False)
        screen._mouse_override = (WIDTH - 12, 8)
        screen.selected_card = "KD"
        screen.selected_target = "QD"
        screen._mouse = screen._mouse_override
        app.set_theme("night")
        _render(app, "game_dark.png")

        # 5. Тот же стол в светлой теме.
        app.set_theme("light")
        _render(app, "game_light.png")

        # 6. Журнал партии в тёмной теме.
        app.set_theme("night")
        screen.tab = "journal"
        screen.selected_card = None
        screen.selected_target = None
        _render(app, "game_journal.png")
        screen.tab = "chat"
        screen.selected_card = "KD"
        screen.selected_target = "QD"

        # 7. Итоговое окно.
        screen.result = _demo_result(screen)
        _render(app, "result_dark.png")
    finally:
        app.discovery = None
        app.shutdown()


def main() -> int:
    parser_target = ROOT / "docs" / "screenshots"
    if len(sys.argv) > 1:
        parser_target = Path(sys.argv[1])
    print(f"Генерация скриншотов Durak LAN в {parser_target}…")
    generate(parser_target)
    print("Готово.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
