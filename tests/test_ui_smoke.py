"""Headless-проверки интерфейса Durak LAN (SDL dummy, без реального дисплея)."""

from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Any, Callable

import pygame
import pytest

from durak_lan.config import AppSettings
from durak_lan.engine import Attack, Defend, Pass, SwapTrump, Take, Transfer
from durak_lan.network import DurakClient
from durak_lan.ui.app import App


def _free_tcp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _click(app: App, pos: tuple[float, float] | list[float]) -> None:
    event = pygame.event.Event(pygame.MOUSEBUTTONDOWN, {"pos": (int(pos[0]), int(pos[1])), "button": 1})
    app.process_event(event)


def _key(app: App, key: int, mod: int = 0) -> None:
    event = pygame.event.Event(pygame.KEYDOWN, {"key": key, "mod": mod, "unicode": "", "scancode": 0})
    app.process_event(event)


def _text(app: App, text: str) -> None:
    app.process_event(pygame.event.Event(pygame.TEXTINPUT, {"text": text}))


def _render(app: App, dt: float = 0.016) -> None:
    app.update(dt)
    app.render()


def _find_button(app: App, action: str, data: Any = None) -> Any:
    for button in app.screen.buttons:
        if button.action == action and (data is None or button.data == data):
            return button
    return None


def _click_button(app: App, action: str, data: Any = None) -> bool:
    button = _find_button(app, action, data)
    if button is None or not button.enabled:
        return False
    _click(app, button.rect.center)
    return True


def _pump(app: App, seconds: float, until: Callable[[], bool], *, dt: float = 0.03) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _render(app, dt)
        if until():
            return True
        time.sleep(0.008)
    return bool(until())


def _drive_human_action(screen: Any) -> bool:
    """Делает одно действие человека через те же методы, что и кнопки экрана."""
    for action in screen._legal:
        if isinstance(action, SwapTrump):
            screen._on_action("swap")
            return True
    if screen.state.get("turn") != screen.you:
        return False
    legal = screen._legal
    for cls, kind in (
        (Defend, "defend"),
        (Attack, "attack"),
        (Transfer, "transfer"),
        (Take, "take"),
        (Pass, "pass"),
    ):
        options = [a for a in legal if isinstance(a, cls)]
        if not options:
            continue
        action = options[0]
        if cls is Defend:
            screen._select_hand_card(action.card.code)
            if action.target is not None:
                screen._select_table_target(action.target.code)
            screen._on_action("defend")
        elif cls in (Attack, Transfer):
            screen._select_hand_card(action.card.code)
            screen._on_action(kind)
        else:
            screen._on_action(kind)
        return True
    return False


@pytest.fixture
def app_factory(tmp_path: Path):
    created: list[App] = []
    counter = {"n": 0}

    def factory(window_size: tuple[int, int] = (1000, 700), **settings_kwargs: Any) -> App:
        counter["n"] += 1
        data_dir = tmp_path / f"app-{counter['n']}"
        settings = AppSettings(**settings_kwargs)
        app = App(
            data_dir=str(data_dir),
            settings=settings,
            window_size=window_size,
            auto_discovery=False,
        )
        created.append(app)
        return app

    yield factory
    for app in reversed(created):
        app.shutdown()


def test_lobby_interactions_and_resize(app_factory) -> None:
    """Лобби: имя, темы, правила, лимиты, колода и защита минимального размера окна."""
    app = app_factory()
    _render(app)
    screen = app.screen
    assert app.screen_kind == "lobby"

    # Поле имени: фокус мышью, TEXTINPUT, Escape.
    screen.name_input.set_text("")
    _render(app)
    _click(app, screen._input_rects["name"].center)
    assert screen.active_input is screen.name_input
    _text(app, "Иван")
    assert screen.name_input.text == "Иван"
    _key(app, pygame.K_ESCAPE)
    assert screen.active_input is None
    assert app.settings.player_name == "Иван"

    # Пустой текст не сохраняется как пустое имя.
    screen.name_input.set_text("")
    _render(app)
    _click(app, screen._input_rects["name"].center)
    _text(app, "   ")
    _key(app, pygame.K_RETURN)
    assert screen.name_input.text == "Игрок"
    assert app.settings.player_name == "Игрок"

    # Темы: переключение кликом по кнопке-свотчу.
    assert _click_button(app, "theme", "light")
    _render(app)
    assert app.theme.key == "light"
    assert app.settings.theme == "light"
    assert _find_button(app, "theme", "light").selected is True

    # Чекбоксы-переключатели (hotspot-области).
    transfer_hotspot = next(h for h in screen.hotspots if h.action == "toggle_transfer")
    _click(app, transfer_hotspot.rect.center)
    _render(app)
    swap_hotspot = next(h for h in screen.hotspots if h.action == "toggle_swap")
    _click(app, swap_hotspot.rect.center)
    _render(app)
    assert screen._current_rules().transfer_enabled is True
    assert screen._current_rules().trump_swap_enabled is True

    # Лимиты и колода.
    assert _click_button(app, "inc_later")
    _render(app)
    assert screen._current_rules().max_throw_in_later_bouts == 7
    assert _click_button(app, "toggle_deck")
    _render(app)
    assert screen._current_rules().deck_size == 52

    # Боты: границы 1..5.
    for _ in range(10):
        _click_button(app, "inc_bots")
        _render(app)
    assert app.settings.bots_count == 5
    assert _find_button(app, "inc_bots").enabled is False
    for _ in range(10):
        _click_button(app, "dec_bots")
        _render(app)
    assert app.settings.bots_count == 1
    assert _find_button(app, "dec_bots").enabled is False

    # Числовое поле порта фильтрует буквы.
    screen.port_input.set_text("")
    _render(app)
    _click(app, screen._input_rects["port"].center)
    _text(app, "54a322")
    assert screen.port_input.text == "54322"

    # Окно не уменьшается ниже 1000×700.
    resize = pygame.event.Event(pygame.VIDEORESIZE, {"size": (700, 500), "w": 700, "h": 500})
    app.process_event(resize)
    assert app.surface.get_size() == (1000, 700)
    _render(app)

    # Повторное увеличение также не ломает отрисовку.
    bigger = pygame.event.Event(pygame.VIDEORESIZE, {"size": (1280, 820), "w": 1280, "h": 820})
    app.process_event(bigger)
    assert app.surface.get_size() == (1280, 820)
    _render(app)


def test_offline_game_ui_save_autosave_and_load(app_factory) -> None:
    """Одиночная партия: клики по картам и кнопкам, сохранение, загрузка, итог."""
    app = app_factory()
    _render(app)
    assert _click_button(app, "play_bot")
    _render(app)
    assert app.screen_kind == "game"
    game = app.screen
    assert game.mode == "offline" and game.state is not None
    assert game.local_game is not None

    # Прокручиваем ходы ботов, пока не потребуется действие человека.
    for _ in range(400):
        screen = app.screen
        if screen.result is not None:
            break
        if any(isinstance(a, SwapTrump) for a in screen._legal):
            break
        if screen.state.get("turn") == screen.you and screen._legal:
            break
        _render(app, 0.6)
    screen = app.screen
    assert screen.result is not None or screen._legal

    if screen.result is None:
        seq_before = screen.state["seq"]
        action = screen._legal[0]
        if isinstance(action, (Attack, Defend, Transfer)):
            hit = next(r for code, r in screen._hand_hit_rects if code == action.card.code)
            _click(app, hit.center)
            _render(app)
            assert screen.selected_card == action.card.code
            kind = "attack" if isinstance(action, Attack) else "defend" if isinstance(action, Defend) else "transfer"
            button = _find_button(app, kind)
            assert button is not None and button.enabled
            _click(app, button.rect.center)
        else:
            kind = {Take: "take", Pass: "pass", SwapTrump: "swap"}[type(action)]
            assert _click_button(app, kind)
        _render(app)
        assert app.screen.state["seq"] > seq_before
        # После хода человека появляется автосохранение (если партия ещё идёт).
        autosave = app.data_dir / "saves" / "autosave.json"
        assert autosave.exists() == (app.screen.result is None)

    # Ручное сохранение из верхней панели.
    _render(app)
    assert _click_button(app, "save")
    _render(app)
    manual = list((app.data_dir / "saves").glob("save_*.json"))
    assert manual, "Ручное сохранение не создано"

    # Доигрываем партию через экранные действия (без сети).
    for _ in range(1500):
        screen = app.screen
        if not hasattr(screen, "state") or screen.result is not None:
            break
        if _drive_human_action(screen):
            _render(app, 0.02)
        else:
            _render(app, 0.6)
    screen = app.screen
    assert screen.result is not None, "Партия с ботом не завершилась"
    assert "fool" in screen.result and "winners" in screen.result
    result_actions = {b.action for b in screen.buttons}
    assert {"play_again", "leave_room"} <= result_actions
    assert not (app.data_dir / "saves" / "autosave.json").exists()

    # «Ещё партия» начинает новую партию с теми же настройками.
    assert _click_button(app, "play_again")
    _render(app)
    assert app.screen_kind == "game"
    assert app.screen.state is not None and app.screen.state["seq"] == 0

    # Выход в лобби через верхнюю панель и загрузка ручного сохранения.
    # Сначала дожидаемся, пока человек снова сможет ходить, иначе кнопка та же.
    assert _click_button(app, "leave_offline")
    _render(app)
    assert app.screen_kind == "lobby"
    lobby = app.screen
    assert _click_button(app, "open_saves")
    _render(app)
    lobby = app.screen
    assert lobby.save_modal is True
    entries = [h for h in lobby.hotspots if h.action == "load_save"]
    assert any("save_" in str(h.data) for h in entries)
    target = next(h for h in entries if "save_" in str(h.data))
    _click(app, target.rect.center)
    _render(app)
    assert app.screen_kind == "game"
    assert app.screen.state is not None and app.screen.state["seq"] >= 0


def test_network_host_ui_chat_and_disconnect(app_factory, tmp_path: Path) -> None:
    """Хост-интерфейс + настоящий TCP-клиент: лобби, чат из UI и обрыв связи."""
    app = app_factory(
        tcp_port=_free_tcp_port(),
        discovery_port=_free_udp_port(),
        player_name="Хозяин",
    )
    _render(app)
    # Создаём стол кликом по кнопке; HostSession поднимется на выбранном порту.
    assert _click_button(app, "create_host")
    _render(app)
    assert app.net_role == "host" and app.net_lobby is not None
    assert app.screen_kind == "lobby" and app.screen._in_room()
    port = int(app.net_transport.tcp_port)

    client = DurakClient()
    received: list[dict[str, Any]] = []

    def drain_client() -> list[dict[str, Any]]:
        fresh = client.poll()
        received.extend(fresh)
        return fresh

    try:
        client.connect("127.0.0.1", port, "Гость", timeout=4.0)
        assert client.player_id
        assert _pump(
            app,
            4.0,
            lambda: (
                len((app.net_lobby or {}).get("players") or []) == 2
                and any(m.get("type") == "lobby_state" for m in drain_client())
            ),
        )
        _render(app)
        assert _find_button(app, "start_game").enabled is False
        client.send_ready(True)
        assert _pump(app, 4.0, lambda: bool((app.net_lobby or {}).get("can_start")) and bool(drain_client()))
        _render(app)
        assert _click_button(app, "start_game")
        assert _pump(
            app,
            4.0,
            lambda: (
                app.screen_kind == "game"
                and getattr(app.screen, "state", None) is not None
                and any(m.get("type") == "game_state" for m in drain_client())
            ),
        )
        _render(app)
        game = app.screen
        assert game.mode == "network" and game.state is not None
        assert game._chat_input_rect is not None

        # Фокус в поле чата, ввод текста и Enter.
        _click(app, game._chat_input_rect.center)
        assert game.active_input is game.chat_input
        _text(app, "Привет, гость!")
        _key(app, pygame.K_RETURN)
        _render(app)
        assert _pump(
            app,
            4.0,
            lambda: any(m.get("type") == "chat" and m.get("text") == "Привет, гость!" for m in drain_client()),
        )
        _render(app)
        assert any(m.text == "Привет, гость!" for m in game.chat.messages)
        assert game.chat_input.text == ""

        # Сообщение от гостя приходит в чат хоста.
        client.send_chat("Привет, хозяин!")
        assert _pump(app, 4.0, lambda: any(m.text == "Привет, хозяин!" for m in game.chat.messages))

        # Обрыв связи гостя: сервер присылает game_over с aborted.
        client.close()
        assert _pump(app, 5.0, lambda: getattr(game, "result", None) is not None)
        _render(app)
        assert game.result is not None
        assert game.result.get("aborted") is True
        assert game.result.get("reason") == "player_disconnected"
        assert game.result.get("fool") is None
        assert _find_button(app, "back_to_lobby") is not None

        # Хост возвращает стол в лобби; комната снова доступна.
        assert _click_button(app, "back_to_lobby")
        assert _pump(
            app,
            4.0,
            lambda: app.screen_kind == "lobby" and app.screen._in_room() and bool((app.net_lobby or {}).get("players")),
        )
        _render(app)
        assert _click_button(app, "leave_room")
        _render(app)
        assert app.screen_kind == "lobby" and app.net_transport is None
    finally:
        client.close()
        app.leave_room()


def test_cli_parser_defaults(tmp_path: Path) -> None:
    """CLI: основные флаги и значения по умолчанию."""
    from durak_lan.main import build_parser, setup_logging

    parser = build_parser()
    args = parser.parse_args(["--host", "--name", "Тест", "--port", "55000"])
    assert args.host is True and args.name == "Тест" and args.port == 55000
    args2 = parser.parse_args([])
    assert args2.host is False and args2.connect is None and args2.debug is False
    # setup_logging идемпотентен и создаёт файл журнала.
    setup_logging(tmp_path, debug=False)
    setup_logging(tmp_path, debug=False)
    assert (tmp_path / "logs" / "durak_lan.log").exists()
