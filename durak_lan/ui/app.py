"""Главное приложение Durak LAN: окно, экраны, сетевые сессии и настройки."""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import warnings
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

from ..config import (
    APP_TITLE,
    APP_VERSION,
    MIN_WINDOW_HEIGHT,
    MIN_WINDOW_WIDTH,
    TCP_PORT_ATTEMPTS,
    AppSettings,
    normalize_player_name,
    normalize_room_name,
)
from ..engine import Action, GameError, InvalidStateError, RuleVariant, action_to_dict
from ..local_game import LocalGame
from ..network import DiscoveryListener, DurakClient, HostSession
from ..paths import default_data_dir, ensure_data_dirs
from ..storage import (
    AUTOSAVE_NAME,
    StorageError,
    delete_save,
    list_save_files,
    load_settings,
    load_snapshot,
    save_settings,
    save_snapshot,
)
from .themes import Theme, get_theme
from .widgets import FontBook, draw_panel, draw_text, wrap_text

logger = logging.getLogger(__name__)

__all__ = ["App"]


class App:
    """Окно Pygame и владелец всех экранов, сети и пользовательских данных."""

    FPS = 60

    def __init__(
        self,
        *,
        data_dir: str | os.PathLike[str] | None = None,
        settings: AppSettings | None = None,
        window_size: tuple[int, int] | None = None,
        auto_discovery: bool = True,
    ) -> None:
        self.data_dir: Path = default_data_dir(data_dir)
        ensure_data_dirs(self.data_dir)
        self.settings: AppSettings = settings if settings is not None else load_settings(self.data_dir)
        self.theme: Theme = get_theme(self.settings.theme)
        self.settings.theme = self.theme.key

        pygame.init()
        pygame.display.set_caption(f"{APP_TITLE} — сетевая карточная игра")
        width = max(MIN_WINDOW_WIDTH, self.settings.window_width)
        height = max(MIN_WINDOW_HEIGHT, self.settings.window_height)
        if window_size is not None:
            width = max(MIN_WINDOW_WIDTH, int(window_size[0]))
            height = max(MIN_WINDOW_HEIGHT, int(window_size[1]))
        try:
            self.surface = pygame.display.set_mode((width, height), pygame.RESIZABLE)
        except pygame.error as exc:  # pragma: no cover - зависит от окружения
            raise RuntimeError(f"Не удалось открыть окно Pygame: {exc}") from exc
        self.width, self.height = self.surface.get_size()
        self.settings.window_width = self.width
        self.settings.window_height = self.height
        self._apply_minimum_window_size()
        self.clock = pygame.time.Clock()
        self.fonts = FontBook()
        self._set_window_icon()

        self.running: bool = True
        self.time: float = 0.0
        self.toasts: list[dict[str, Any]] = []
        self._toast_seq: int = 0
        self._closing: bool = False

        self._settings_dirty: bool = False
        self._settings_dirty_at: float = 0.0

        self._discovery_enabled: bool = auto_discovery
        self.discovery: DiscoveryListener | None = None
        self.discovery_error: str | None = None

        self.net_role: str | None = None
        self.net_transport: DurakClient | HostSession | None = None
        self.net_player_id: str | None = None
        self.net_lobby: dict[str, Any] | None = None
        self.net_connecting: bool = False
        self.net_connect_target: tuple[str, int] | None = None
        self.net_server_address: tuple[str, int] | None = None
        self.net_error: str | None = None
        self._connect_generation: int = 0
        self._connect_results: queue.Queue[tuple[int, str, Any]] = queue.Queue()
        self._fatal_leave: bool = False

        self.local_game: LocalGame | None = None
        self._last_offline_config: tuple[int, RuleVariant] | None = None

        self.screen: Any = None
        self.screen_kind: str = ""

        self.show_lobby()

    # ------------------------------------------------------------------
    # Окно
    # ------------------------------------------------------------------
    def _apply_minimum_window_size(self) -> None:
        """Сообщает оконной системе минимальный размер 1000×700, если возможно."""
        with warnings.catch_warnings():
            # pygame-ce 2.5.8 помечает from_display_module() как устаревший, но
            # в классическом pygame 2.5 этого API ещё нет. Минимальный размер
            # дополнительно принудительно удерживается в _resize_window().
            warnings.simplefilter("ignore", DeprecationWarning)
            try:
                window = pygame.Window.from_display_module()
                window.minimum_size = (MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
            except Exception:  # noqa: BLE001 - старые версии Pygame не имеют Window API
                pass

    def _set_window_icon(self) -> None:
        try:
            icon = pygame.Surface((48, 48), pygame.SRCALPHA)
            icon.fill((0, 0, 0, 0))
            pygame.draw.rect(icon, self.theme.accent, pygame.Rect(4, 6, 32, 40), border_radius=7)
            pygame.draw.rect(icon, self.theme.card_face, pygame.Rect(10, 4, 32, 40), border_radius=7)
            pygame.draw.rect(icon, self.theme.card_border, pygame.Rect(10, 4, 32, 40), width=2, border_radius=7)
            title = self.fonts.render("Д", 27, self.theme.card_black, bold=True)
            icon.blit(title, title.get_rect(center=(26, 24)))
            pygame.display.set_icon(icon)
        except Exception:  # noqa: BLE001 - иконка не критична
            pass

    def _resize_window(self, width: int, height: int) -> None:
        width = max(MIN_WINDOW_WIDTH, int(width))
        height = max(MIN_WINDOW_HEIGHT, int(height))
        try:
            self.surface = pygame.display.set_mode((width, height), pygame.RESIZABLE)
        except pygame.error as exc:  # pragma: no cover - зависит от окружения
            logger.warning("Не удалось изменить размер окна: %s", exc)
            return
        self.width, self.height = self.surface.get_size()
        self.settings.window_width = self.width
        self.settings.window_height = self.height
        self.touch_settings()
        self._apply_minimum_window_size()
        if self.screen is not None and hasattr(self.screen, "on_resize"):
            self.screen.on_resize(self.width, self.height)

    # ------------------------------------------------------------------
    # Настройки и уведомления
    # ------------------------------------------------------------------
    def touch_settings(self) -> None:
        """Помечает настройки изменёнными; запись произойдёт с задержкой ~0.5 с."""
        self._settings_dirty = True
        self._settings_dirty_at = time.monotonic()

    def save_settings_now(self) -> bool:
        """Немедленно сохраняет настройки на диск."""
        self.settings.window_width = self.width
        self.settings.window_height = self.height
        try:
            save_settings(self.data_dir, self.settings)
        except StorageError as exc:
            logger.warning("Не удалось сохранить настройки: %s", exc)
            return False
        self._settings_dirty = False
        return True

    def set_theme(self, key: str) -> None:
        """Переключает цветовую тему и применяет её ко всем экранам."""
        theme = get_theme(key)
        self.theme = theme
        self.settings.theme = theme.key
        self.touch_settings()
        self._set_window_icon()
        if self.screen is not None and hasattr(self.screen, "on_theme_changed"):
            self.screen.on_theme_changed(theme)

    def toast(self, text: str, kind: str = "info", *, ttl: float = 3.6) -> None:
        """Показывает всплывающее уведомление внизу экрана."""
        message = str(text).strip()
        if not message:
            return
        now = time.monotonic()
        self._toast_seq += 1
        self.toasts.append(
            {
                "id": self._toast_seq,
                "text": message,
                "kind": kind,
                "created": now,
                "until": now + ttl,
            }
        )
        if len(self.toasts) > 6:
            self.toasts = self.toasts[-6:]

    def _draw_toasts(self, surface: pygame.Surface) -> None:
        now = time.monotonic()
        active = [t for t in self.toasts if t["until"] > now][-3:]
        if not active:
            return
        width = surface.get_width()
        y = 76
        used = 0
        for toast in reversed(active):
            kind = toast.get("kind", "info")
            color = {
                "success": self.theme.success,
                "error": self.theme.danger_hover,
                "warning": self.theme.warning,
            }.get(kind, self.theme.accent)
            max_text_width = min(640, width - 140)
            lines = wrap_text(toast["text"], self.fonts, 16, max_text_width) or [toast["text"]]
            panel_w = min(max_text_width, max(self.fonts.measure(line, 16)[0] for line in lines)) + 58
            panel_h = 18 + len(lines) * 22
            rect = pygame.Rect(0, 0, panel_w, panel_h)
            rect.midtop = (width // 2, y + used)
            draw_panel(
                surface,
                rect,
                self.theme,
                radius=13,
                fill=self.theme.panel_alt,
                border=color,
                shadow=True,
            )
            pygame.draw.rect(surface, color, pygame.Rect(rect.x + 1, rect.y + 10, 4, rect.h - 20), border_radius=2)
            glyph = {"success": "✓", "error": "!", "warning": "!"}.get(kind, "i")
            draw_text(
                surface,
                self.fonts,
                glyph,
                (rect.x + 24, rect.centery),
                16,
                color,
                bold=True,
                anchor="center",
                symbols=True,
            )
            for index, line in enumerate(lines):
                draw_text(
                    surface,
                    self.fonts,
                    line,
                    (rect.x + 42, rect.y + 9 + index * 22),
                    16,
                    self.theme.text,
                )
            used += panel_h + 8

    # ------------------------------------------------------------------
    # UDP-обнаружение
    # ------------------------------------------------------------------
    def ensure_discovery(self) -> None:
        """Запускает UDP-слушатель, если автопоиск включён и ещё не запущен."""
        if not self._discovery_enabled or self.discovery is not None:
            return
        if self.net_transport is not None or self.net_connecting:
            return
        try:
            listener = DiscoveryListener(port=self.settings.discovery_port)
            listener.start()
        except OSError as exc:
            self.discovery_error = str(exc)
            logger.info("Автопоиск недоступен (UDP %s): %s", self.settings.discovery_port, exc)
            return
        self.discovery = listener
        self.discovery_error = None

    def stop_discovery(self) -> None:
        """Останавливает UDP-слушатель."""
        listener = self.discovery
        self.discovery = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка остановки UDP-обнаружения")

    def refresh_discovery(self) -> None:
        """Очищает список найденных хостов и при необходимости перезапускает слушатель."""
        if self.discovery is not None:
            try:
                self.discovery.clear()
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка очистки списка хостов")
        elif self._discovery_enabled and self.net_transport is None and not self.net_connecting:
            self.discovery_error = None
            self.ensure_discovery()
        elif self.discovery_error:
            self.toast("Автопоиск недоступен. Подключитесь по IP вручную.", "warning", ttl=4.5)

    def discovered_hosts(self) -> list[Any]:
        """Актуальный список найденных столов (или пустой список)."""
        if self.discovery is None:
            return []
        try:
            return self.discovery.hosts()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка получения списка хостов")
            return []

    # ------------------------------------------------------------------
    # Переключение экранов
    # ------------------------------------------------------------------
    def show_lobby(self) -> None:
        """Открывает экран лобби (браузер столов или комнату, если есть сессия)."""
        from .lobby import LobbyScreen

        self.screen = LobbyScreen(self)
        self.screen_kind = "lobby"
        if self.net_transport is None:
            self.ensure_discovery()
        else:
            self.stop_discovery()

    def _show_offline_game(self, game: LocalGame) -> None:
        from .game_screen import GameScreen

        screen = GameScreen(self, mode="offline", you=game.human_id, local_game=game)
        self.screen = screen
        self.screen_kind = "game"
        self.stop_discovery()
        state = game.game.view(game.human_id, event_limit=100_000)
        screen.on_game_state(state, initial=True)

    def _show_network_game(self, message: Mapping[str, Any]) -> None:
        from .game_screen import GameScreen

        you = message.get("your_id") or self.net_player_id or ""
        screen = GameScreen(self, mode="network", you=str(you), local_game=None)
        self.screen = screen
        self.screen_kind = "game"
        screen.on_start_game(message)

    def leave_room(self) -> None:
        """Закрывает сетевую сессию или одиночную партию и возвращает в лобби."""
        self._connect_generation += 1
        self.net_connecting = False
        self.net_connect_target = None
        self._close_transport()
        self.local_game = None
        self.net_error = None
        self._fatal_leave = False
        self.show_lobby()

    def back_to_lobby(self) -> bool:
        """Просит хост вернуть завершённую сетевую партию в комнату ожидания."""
        if self.net_role == "host" and self.net_transport is not None:
            try:
                self.net_transport.back_to_lobby()  # type: ignore[union-attr]
                return True
            except Exception as exc:  # noqa: BLE001
                self.toast(f"Не удалось вернуться в лобби: {exc}", "error")
                return False
        return False

    def begin_offline(self, opponents: int, rules: RuleVariant) -> bool:
        """Запускает новую одиночную партию против ботов."""
        name = normalize_player_name(self.settings.player_name)
        self.stop_discovery()
        self._connect_generation += 1
        self.net_connecting = False
        self.net_connect_target = None
        self._close_transport()
        try:
            game = LocalGame(rules, name, opponents)
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось начать партию: {exc}", "error")
            self.ensure_discovery()
            return False
        self.local_game = game
        self._last_offline_config = (opponents, replace(rules))
        self.settings.rules = rules
        self.settings.bots_count = opponents
        self.touch_settings()
        self._show_offline_game(game)
        return True

    def restart_offline(self) -> bool:
        """Начинает новую одиночную партию с теми же настройками."""
        if self._last_offline_config is None:
            return False
        opponents, rules = self._last_offline_config
        return self.begin_offline(opponents, rules)

    def load_local_save(self, path: str | os.PathLike[str]) -> bool:
        """Загружает сохранение одиночной партии и открывает игровой экран."""
        try:
            snapshot = load_snapshot(self.data_dir, path)
            game = LocalGame.from_snapshot(snapshot)
        except (StorageError, InvalidStateError, GameError, ValueError, OSError) as exc:
            logger.info("Не удалось загрузить сохранение %s: %s", path, exc)
            self.toast(f"Не удалось загрузить партию: {exc}", "error", ttl=5.0)
            return False
        self.stop_discovery()
        self._connect_generation += 1
        self.net_connecting = False
        self.net_connect_target = None
        self._close_transport()
        self.local_game = game
        self._last_offline_config = (game.opponents, replace(game.game.rules))
        self.settings.rules = game.game.rules
        self.settings.bots_count = game.opponents
        self.touch_settings()
        self._show_offline_game(game)
        self.toast("Партия загружена.", "success")
        return True

    def save_local_manual(self) -> Path | None:
        """Сохраняет текущую одиночную партию в новый файл в папке saves."""
        if self.local_game is None:
            self.toast("Сохранять можно только одиночную партию с ботами.", "info")
            return None
        filename = f"save_{time.strftime('%Y-%m-%d_%H-%M-%S')}.json"
        try:
            path = save_snapshot(self.data_dir, filename, self.local_game.snapshot())
        except StorageError as exc:
            self.toast(f"Не удалось сохранить партию: {exc}", "error", ttl=5.0)
            return None
        self.toast(f"Партия сохранена: {path.name}", "success")
        return path

    def autosave_local(self) -> Path | None:
        """Тихо сохраняет незавершённую одиночную партию (или убирает старое автосохранение)."""
        game = self.local_game
        if game is None:
            return None
        target = self.data_dir / "saves" / AUTOSAVE_NAME
        try:
            if game.is_over:
                if target.exists():
                    delete_save(self.data_dir, target)
                return None
            return save_snapshot(self.data_dir, AUTOSAVE_NAME, game.snapshot())
        except (StorageError, OSError) as exc:
            logger.info("Автосохранение не удалось: %s", exc)
            return None

    def save_files(self) -> list[Path]:
        """Список файлов сохранений (для модального окна загрузки)."""
        try:
            return list_save_files(self.data_dir)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось получить список сохранений")
            return []

    # ------------------------------------------------------------------
    # Создание стола и подключение
    # ------------------------------------------------------------------
    def _close_transport(self) -> None:
        transport = self.net_transport
        self.net_transport = None
        self.net_role = None
        self.net_player_id = None
        self.net_lobby = None
        self.net_server_address = None
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка закрытия сетевой сессии")

    def start_host(self, player_name: str, room_name: str, rules: RuleVariant) -> bool:
        """Создаёт стол: запускает TCP-сервер и UDP-анонсы."""
        if self.net_connecting:
            self.toast("Дождитесь завершения подключения.", "info")
            return False
        self._connect_generation += 1
        self.stop_discovery()
        self._close_transport()
        name = normalize_player_name(player_name)
        room = normalize_room_name(room_name, f"Стол {name}")
        try:
            session = HostSession(
                host_name=name,
                room_name=room,
                tcp_port=self.settings.tcp_port,
                port_retries=TCP_PORT_ATTEMPTS,
                discovery_port=self.settings.discovery_port,
                announce=True,
                app_version=APP_VERSION,
            )
            session.start()
        except Exception as exc:  # noqa: BLE001
            message = str(exc).strip() or exc.__class__.__name__
            self.net_error = f"Не удалось создать стол: {message}"
            logger.warning("Не удалось запустить сервер: %s", exc)
            self.toast(self.net_error, "error", ttl=5.0)
            self.ensure_discovery()
            return False
        self.net_transport = session
        self.net_role = "host"
        self.net_player_id = session.player_id
        self.net_lobby = None
        self.net_server_address = (session.local_ip, session.tcp_port)
        self.net_error = None
        self.settings.rules = rules
        self.touch_settings()
        self._poll_network()
        return True

    def begin_connect(self, ip: str, port: int, player_name: str) -> bool:
        """Запускает подключение к столу в фоновом потоке."""
        if self.net_connecting or self.net_transport is not None:
            self.toast("Сначала завершите текущее подключение или выйдите из комнаты.", "info")
            return False
        host = (ip or "").strip()
        if not host:
            self.net_error = "Введите IP-адрес или имя хоста."
            self.toast(self.net_error, "error")
            return False
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            self.net_error = "Порт должен быть числом от 1 до 65535."
            self.toast(self.net_error, "error")
            return False
        name = normalize_player_name(player_name)
        self.stop_discovery()
        self.net_error = None
        self.net_connecting = True
        self.net_connect_target = (host, port)
        self.settings.last_host = host[:64]
        self.touch_settings()
        self._connect_generation += 1
        generation = self._connect_generation

        def worker() -> None:
            client: DurakClient | None = None
            try:
                client = DurakClient()
                client.connect(host, port, name)
            except Exception as exc:  # noqa: BLE001
                detail = str(exc).strip() or exc.__class__.__name__
                if client is not None:
                    try:
                        client.close()
                    except Exception:  # noqa: BLE001
                        pass
                self._connect_results.put((generation, "error", detail))
                return
            self._connect_results.put((generation, "ok", client))

        threading.Thread(target=worker, daemon=True, name="durak-connect").start()
        return True

    def cancel_connect(self) -> None:
        """Отменяет ожидание подключения (фоновый поток завершится сам)."""
        if not self.net_connecting:
            return
        self._connect_generation += 1
        self.net_connecting = False
        self.net_connect_target = None
        self.net_error = None
        self.toast("Подключение отменено.", "info")
        if self.screen_kind == "lobby":
            self.ensure_discovery()

    def _drain_connect_results(self) -> None:
        while True:
            try:
                generation, kind, payload = self._connect_results.get_nowait()
            except queue.Empty:
                break
            if generation != self._connect_generation or not self.net_connecting:
                if kind == "ok":
                    try:
                        payload.close()
                    except Exception:  # noqa: BLE001
                        pass
                continue
            self.net_connecting = False
            target = self.net_connect_target
            self.net_connect_target = None
            if kind == "ok":
                self.net_transport = payload
                self.net_role = "client"
                self.net_player_id = payload.player_id
                self.net_lobby = None
                host = getattr(payload, "host", target[0] if target else "")
                port = getattr(payload, "port", target[1] if target else 0)
                self.net_server_address = (str(host), int(port or 0))
                self.net_error = None
                self.stop_discovery()
            else:
                self.net_error = str(payload)
                self.toast(f"Не удалось подключиться: {payload}", "error", ttl=5.0)
                if self.screen_kind == "lobby":
                    self.ensure_discovery()

    # ------------------------------------------------------------------
    # Отправка сетевых сообщений
    # ------------------------------------------------------------------
    def send_action(self, action: Action | Mapping[str, Any]) -> bool:
        transport = self.net_transport
        if transport is None:
            self.toast("Нет соединения со столом.", "error")
            return False
        try:
            payload = action_to_dict(action) if isinstance(action, Action) else dict(action)
            transport.send_action(payload)
            return True
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось отправить ход: {exc}", "error")
            return False

    def send_chat(self, text: str) -> bool:
        transport = self.net_transport
        if transport is None:
            return False
        try:
            transport.send_chat(text)
            return True
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось отправить сообщение: {exc}", "error")
            return False

    def send_ready(self, ready: bool) -> bool:
        transport = self.net_transport
        if transport is None:
            return False
        try:
            transport.send_ready(bool(ready))
            return True
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось изменить готовность: {exc}", "error")
            return False

    def send_rules(self, rules: RuleVariant) -> bool:
        transport = self.net_transport
        if transport is None:
            return False
        try:
            if hasattr(transport, "send_rules"):
                transport.send_rules(rules)  # type: ignore[union-attr]
            else:
                transport.send({"type": "set_rules", "rules": rules.to_dict()})
            self.settings.rules = rules
            self.touch_settings()
            return True
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось изменить правила: {exc}", "error")
            return False

    def start_network_game(self) -> bool:
        transport = self.net_transport
        if transport is None or self.net_role != "host":
            return False
        try:
            transport.start_game()  # type: ignore[union-attr]
            return True
        except Exception as exc:  # noqa: BLE001
            self.toast(f"Не удалось начать игру: {exc}", "error")
            return False

    # ------------------------------------------------------------------
    # Входящие сетевые сообщения
    # ------------------------------------------------------------------
    def _poll_network(self) -> None:
        self._drain_connect_results()
        transport = self.net_transport
        if transport is not None:
            try:
                messages = transport.poll()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Ошибка чтения сетевых сообщений")
                messages = [{"type": "disconnected", "message": f"Соединение потеряно: {exc}"}]
            for message in messages:
                if not isinstance(message, Mapping):
                    continue
                if self.net_transport is not transport:
                    break
                self._handle_network_message(message)
        if self._fatal_leave:
            self._fatal_leave = False
            self._close_transport()
            self.show_lobby()

    def _handle_network_message(self, message: Mapping[str, Any]) -> None:
        message_type = message.get("type")
        if message_type == "joined":
            self.net_player_id = message.get("player_id", self.net_player_id)
        elif message_type == "lobby_state":
            self.net_lobby = dict(message)
            if self.screen_kind == "game" and message.get("phase") == "lobby":
                self.show_lobby()
        elif message_type == "start_game":
            if self.net_transport is not None:
                self._show_network_game(message)
        elif message_type == "game_state":
            state = message.get("state")
            if self.screen_kind == "game" and isinstance(state, Mapping):
                self.screen.on_game_state(dict(state))
        elif message_type == "chat":
            if self.screen_kind == "game" and hasattr(self.screen, "on_chat"):
                self.screen.on_chat(dict(message))
        elif message_type == "game_over":
            result = message.get("result")
            if self.screen_kind == "game" and isinstance(result, Mapping):
                self.screen.on_game_over(dict(result))
        elif message_type == "error":
            text = str(message.get("message") or "Ошибка сети.")
            self.toast(text, "error", ttl=4.5)
            if self.screen_kind == "game" and hasattr(self.screen, "on_network_error"):
                self.screen.on_network_error(dict(message))
            if message.get("fatal"):
                self._fatal_leave = True
        elif message_type in ("room_closed", "disconnected"):
            text = str(
                message.get("message")
                or ("Хозяин закрыл стол." if message_type == "room_closed" else "Соединение потеряно.")
            )
            self._close_transport()
            self.net_connect_target = None
            self.show_lobby()
            self.toast(text, "warning", ttl=5.0)
        elif message_type == "player_left":
            name = str(message.get("name") or "Игрок")
            self.toast(f"{name} покинул стол.", "info")
            if self.screen_kind == "game" and hasattr(self.screen, "on_player_left"):
                self.screen.on_player_left(dict(message))
        elif message_type == "pong":
            pass

    # ------------------------------------------------------------------
    # События и главный цикл
    # ------------------------------------------------------------------
    def process_event(self, event: pygame.event.Event) -> None:
        """Обрабатывает одно событие Pygame (глобальные и экранные)."""
        if event.type == pygame.QUIT:
            self.running = False
            return
        if event.type == pygame.VIDEORESIZE:
            size = getattr(event, "size", (event.w, event.h))
            self._resize_window(size[0], size[1])
            return
        if self.screen is not None:
            self.screen.handle_event(event)

    def update(self, dt: float) -> None:
        """Обновляет время, сеть, текущий экран и отложенную запись настроек."""
        self.time += dt
        self._poll_network()
        if self.screen is not None:
            self.screen.update(dt)
        if self._settings_dirty and time.monotonic() - self._settings_dirty_at >= 0.5:
            self.save_settings_now()
        now = time.monotonic()
        if self.toasts:
            self.toasts = [t for t in self.toasts if t["until"] > now]

    def render(self) -> None:
        """Рисует текущий экран и уведомления, затем обновляет окно."""
        if self.screen is not None:
            self.screen.draw(self.surface)
        self._draw_toasts(self.surface)
        pygame.display.flip()

    def run(self) -> None:
        """Главный цикл приложения до закрытия окна."""
        try:
            while self.running:
                dt = self.clock.tick(self.FPS) / 1000.0
                for event in pygame.event.get():
                    self.process_event(event)
                    if not self.running:
                        break
                if not self.running:
                    break
                self.update(min(dt, 0.05))
                self.render()
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        """Сохраняет данные, закрывает сеть и завершает Pygame (идемпотентно)."""
        if self._closing:
            return
        self._closing = True
        self.running = False
        try:
            if self.local_game is not None:
                self.autosave_local()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка автосохранения при выходе")
        try:
            self.save_settings_now()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка сохранения настроек при выходе")
        self._connect_generation += 1
        self.net_connecting = False
        try:
            self._close_transport()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка закрытия сети при выходе")
        self.stop_discovery()
        try:
            pygame.quit()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "App":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.shutdown()
