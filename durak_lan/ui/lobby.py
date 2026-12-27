"""Экран лобби: поиск столов, создание комнаты, подключение и загрузка партий."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pygame

from ..config import MAX_PLAYERS, MIN_PLAYERS, normalize_player_name, normalize_room_name
from ..engine import RuleVariant
from ..local_game import LocalGame
from ..storage import AUTOSAVE_NAME, load_snapshot
from .common import Hotspot, clamp_int
from .themes import THEME_ORDER, THEME_SHORT_TITLES, draw_background, get_theme
from .widgets import (
    Button,
    TextInput,
    draw_panel,
    draw_pill,
    draw_text,
    draw_tooltip,
    fit_text,
    wrap_text,
)

if TYPE_CHECKING:  # pragma: no cover
    from .app import App

logger = logging.getLogger(__name__)

__all__ = ["LobbyScreen"]


def _rule_summary(rules: dict[str, Any]) -> str:
    """Короткая строка о правилах для карточки найденного стола."""
    transfer = bool(rules.get("transfer_enabled"))
    swap = bool(rules.get("trump_swap_enabled"))
    deck = rules.get("deck_size", 36)
    parts = ["Переводной" if transfer else "Подкидной", f"{deck} карт"]
    if swap:
        parts.append("обмен козыря")
    return " · ".join(parts)


def _format_saved_at(value: str, fallback_mtime: float | None = None) -> str:
    """Форматирует ISO-время сохранения в локальное «ДД.ММ.ГГГГ, ЧЧ:ММ»."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%d.%m.%Y, %H:%M")
    except (TypeError, ValueError):
        if fallback_mtime is not None:
            return datetime.fromtimestamp(fallback_mtime).strftime("%d.%m.%Y, %H:%M")
        return "дата неизвестна"


class LobbyScreen:
    """Лобби с двумя состояниями: браузер столов и комната ожидания."""

    def __init__(self, app: "App") -> None:
        self.app = app
        settings = app.settings
        self.rules: RuleVariant = settings.rules
        self._rules_override: RuleVariant | None = None
        self.name_input = TextInput(
            settings.player_name,
            "Ваше имя",
            max_length=20,
            on_change=self._on_name_change,
            on_submit=self._on_name_submit,
        )
        self.ip_input = TextInput(
            settings.last_host or "127.0.0.1",
            "IP или имя хоста",
            max_length=64,
            on_submit=self._on_ip_submit,
        )
        self.port_input = TextInput(
            str(settings.tcp_port),
            "54322",
            max_length=5,
            numeric=True,
            on_submit=self._on_ip_submit,
        )
        self.room_input = TextInput(
            f"Стол {normalize_player_name(settings.player_name)}",
            "Название стола",
            max_length=32,
        )
        self.inputs: dict[str, TextInput] = {
            "name": self.name_input,
            "ip": self.ip_input,
            "port": self.port_input,
            "room": self.room_input,
        }
        self.active_key: str | None = None
        self.active_input: TextInput | None = None
        self._input_rects: dict[str, pygame.Rect] = {}
        self._visible_input_keys: list[str] = []

        self.buttons: list[Button] = []
        self.hotspots: list[Hotspot] = []
        self._host_hitboxes: list[tuple[pygame.Rect, Any]] = []
        self._host_list_rect = pygame.Rect(0, 0, 0, 0)
        self._host_max_scroll = 0
        self.host_scroll = 0
        self.selected_host_key: tuple[str, int] | None = None

        self.save_modal: bool = False
        self.saves: list[dict[str, Any]] = []
        self.saves_scroll: int = 0
        self._saves_view_rect = pygame.Rect(0, 0, 0, 0)
        self._saves_max_scroll: int = 0

        self._was_in_room: bool = False
        self._mouse: tuple[int, int] = (0, 0)
        self._mouse_override: tuple[int, int] | None = None
        self._was_blocking: bool = False

    # ------------------------------------------------------------------
    # Состояние и фокус ввода
    # ------------------------------------------------------------------
    def _lobby(self) -> dict[str, Any] | None:
        return self.app.net_lobby

    def _in_room(self) -> bool:
        return self.app.net_lobby is not None and self.app.net_role in ("host", "client")

    def _is_host(self) -> bool:
        return self._in_room() and self.app.net_role == "host"

    def _blocking(self) -> str | None:
        if self.save_modal:
            return "save"
        if self.app.net_connecting:
            return "connecting"
        if self.app.net_transport is not None and self.app.net_lobby is None:
            return "waiting"
        return None

    def _mouse_pos(self) -> tuple[int, int]:
        if self._mouse_override is not None:
            return self._mouse_override
        return pygame.mouse.get_pos()

    def _focus(self, key: str) -> None:
        if self.active_key == key:
            return
        self._blur_input()
        widget = self.inputs.get(key)
        if widget is None:
            return
        self.active_input = widget
        self.active_key = key
        widget.active = True
        try:
            pygame.key.start_text_input()
            rect = self._input_rects.get(key)
            if rect is not None:
                pygame.key.set_text_input_rect(rect)
        except Exception:  # noqa: BLE001
            pass

    def _blur_input(self) -> None:
        if self.active_input is None:
            return
        self.active_input.active = False
        self.active_input = None
        self.active_key = None
        try:
            pygame.key.stop_text_input()
        except Exception:  # noqa: BLE001
            pass

    def _cycle_input(self, step: int = 1) -> None:
        keys = [k for k in self._visible_input_keys if k in self.inputs]
        if not keys:
            return
        if self.active_key not in keys:
            self._focus(keys[0])
            return
        index = (keys.index(self.active_key) + step) % len(keys)
        self._focus(keys[index])

    def _on_name_change(self, value: str) -> None:
        self.app.settings.player_name = normalize_player_name(value)
        self.app.touch_settings()

    def _on_name_submit(self, value: str) -> None:
        name = normalize_player_name(value)
        self.name_input.set_text(name)
        self.app.settings.player_name = name
        self.app.touch_settings()
        self._blur_input()

    def _on_ip_submit(self, _value: str) -> None:
        self._on_action("connect")

    def _player_name(self) -> str:
        return normalize_player_name(self.name_input.text)

    def _apply_name_to_settings(self, name: str) -> None:
        self.app.settings.player_name = name
        self.app.touch_settings()

    # ------------------------------------------------------------------
    # Правила
    # ------------------------------------------------------------------
    def _current_rules(self) -> RuleVariant:
        if self._in_room():
            if self._is_host() and self._rules_override is not None:
                return self._rules_override
            lobby = self._lobby() or {}
            raw = lobby.get("rules")
            if isinstance(raw, dict):
                try:
                    return RuleVariant.from_dict(raw)
                except Exception:  # noqa: BLE001
                    pass
            return self.rules
        return self.rules

    def _change_rule(self, action: str) -> None:
        rules = self._current_rules()
        try:
            if action == "toggle_transfer":
                new = rules.replace(transfer_enabled=not rules.transfer_enabled)
            elif action == "toggle_swap":
                new = rules.replace(trump_swap_enabled=not rules.trump_swap_enabled)
            elif action == "toggle_deck":
                new = rules.replace(deck_size=52 if rules.deck_size == 36 else 36)
            elif action == "dec_first":
                new = rules.replace(max_throw_in_first_bout=max(1, rules.max_throw_in_first_bout - 1))
            elif action == "inc_first":
                new = rules.replace(max_throw_in_first_bout=min(12, rules.max_throw_in_first_bout + 1))
            elif action == "dec_later":
                new = rules.replace(max_throw_in_later_bouts=max(1, rules.max_throw_in_later_bouts - 1))
            elif action == "inc_later":
                new = rules.replace(max_throw_in_later_bouts=min(12, rules.max_throw_in_later_bouts + 1))
            else:
                return
        except ValueError as exc:
            self.app.toast(str(exc), "error")
            return
        if self._in_room():
            if not self._is_host():
                return
            self._rules_override = new
            self.app.send_rules(new)
            self.app.settings.rules = new
            self.app.touch_settings()
        else:
            self.rules = new
            self.app.settings.rules = new
            self.app.touch_settings()

    # ------------------------------------------------------------------
    # Сохранения
    # ------------------------------------------------------------------
    def _collect_saves(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for path in self.app.save_files():
            try:
                snapshot = load_snapshot(self.app.data_dir, path)
                game = LocalGame.from_snapshot(snapshot)
                mtime = path.stat().st_mtime
            except Exception as exc:  # noqa: BLE001 - битые файлы пропускаем
                logger.info("Пропущено сохранение %s: %s", path.name, exc)
                continue
            saved_at = str(snapshot.get("saved_at") or "")
            entries.append(
                {
                    "path": path,
                    "is_autosave": path.name == AUTOSAVE_NAME,
                    "title": "Автосохранение" if path.name == AUTOSAVE_NAME else path.stem,
                    "saved_at": _format_saved_at(saved_at, mtime),
                    "human": game.human_name,
                    "opponents": game.opponents,
                    "rules": game.game.rules.title,
                    "is_over": game.is_over,
                    "cards": len(game.game.hand(game.human_id)),
                }
            )
        return entries

    def _open_saves(self) -> None:
        self._blur_input()
        self.saves = self._collect_saves()
        self.saves_scroll = 0
        self.save_modal = True

    def _close_saves(self) -> None:
        self.save_modal = False
        self.saves_scroll = 0

    # ------------------------------------------------------------------
    # Обработка действий
    # ------------------------------------------------------------------
    def _on_action(self, action: str, data: Any = None) -> None:
        app = self.app
        if action == "refresh":
            app.refresh_discovery()
            return
        if action == "theme":
            app.set_theme(str(data))
            return
        if action in {
            "toggle_transfer",
            "toggle_swap",
            "toggle_deck",
            "dec_first",
            "inc_first",
            "dec_later",
            "inc_later",
        }:
            self._change_rule(action)
            return
        if action in ("inc_bots", "dec_bots"):
            step = 1 if action == "inc_bots" else -1
            app.settings.bots_count = clamp_int(app.settings.bots_count + step, 1, 5)
            app.touch_settings()
            return
        if action == "create_host":
            self._blur_input()
            name = self._player_name()
            self._apply_name_to_settings(name)
            room = normalize_room_name(self.room_input.text, f"Стол {name}")
            app.start_host(name, room, self._current_rules())
            return
        if action == "connect":
            self._blur_input()
            try:
                port = int(self.port_input.text.strip() or str(app.settings.tcp_port))
            except ValueError:
                app.toast("Порт должен быть числом.", "error")
                return
            if not 1 <= port <= 65535:
                app.toast("Порт должен быть от 1 до 65535.", "error")
                return
            ip = self.ip_input.text.strip()
            if not ip:
                app.toast("Введите IP-адрес или имя хоста.", "error")
                return
            name = self._player_name()
            self._apply_name_to_settings(name)
            app.begin_connect(ip, port, name)
            return
        if action == "cancel_connect":
            app.cancel_connect()
            return
        if action == "play_bot":
            self._blur_input()
            name = self._player_name()
            self._apply_name_to_settings(name)
            app.begin_offline(max(1, min(5, app.settings.bots_count)), self._current_rules())
            return
        if action == "open_saves":
            self._open_saves()
            return
        if action == "close_saves":
            self._close_saves()
            return
        if action == "load_save":
            if data is None:
                return
            app.load_local_save(Path(str(data)))
            if self.app.screen is self and self.save_modal:
                self._close_saves()
            return
        if action == "ready":
            lobby = self._lobby() or {}
            app.send_ready(not bool(lobby.get("your_ready")))
            return
        if action == "start_game":
            app.start_network_game()
            return
        if action == "leave_room":
            app.leave_room()
            return

    def _select_host(self, host: Any) -> None:
        """Подставляет адрес выбранного стола в поля ручного подключения."""
        try:
            self.selected_host_key = (str(host.ip), int(host.tcp_port))
            self.ip_input.set_text(str(host.ip))
            self.port_input.set_text(str(int(host.tcp_port)))
        except Exception:  # noqa: BLE001
            return

    def _dispatch_click(self, pos: tuple[int, int]) -> bool:
        for button in reversed(self.buttons):
            if button.enabled and button.hit(pos):
                self._on_action(button.action, button.data)
                return True
        for hotspot in reversed(self.hotspots):
            if hotspot.enabled and hotspot.rect.collidepoint(pos):
                self._on_action(hotspot.action, hotspot.data)
                return True
        return False

    # ------------------------------------------------------------------
    # События
    # ------------------------------------------------------------------
    def handle_event(self, event: pygame.event.Event) -> None:
        """Обрабатывает мышь, клавиатуру и ввод текста в лобби."""
        if event.type == pygame.MOUSEWHEEL:
            self._handle_wheel(event)
            return
        blocking = self._blocking()
        if blocking is not None:
            if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                if blocking == "save":
                    self._close_saves()
                elif blocking == "connecting":
                    self._on_action("cancel_connect")
                return
            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                self._dispatch_click(event.pos)
            return
        if event.type == pygame.TEXTINPUT:
            if self.active_input is not None:
                self.active_input.handle_event(event)
            return
        if event.type == pygame.KEYDOWN:
            if self.active_input is not None:
                if event.key == pygame.K_ESCAPE:
                    self._blur_input()
                    return
                if event.key == pygame.K_TAB:
                    self._cycle_input(-1 if event.mod & pygame.KMOD_SHIFT else 1)
                    return
                self.active_input.handle_event(event)
                return
            if event.key == pygame.K_F5:
                self._on_action("refresh")
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            pos = event.pos
            for key, rect in self._input_rects.items():
                if rect.collidepoint(pos):
                    self._focus(key)
                    return
            self._blur_input()
            if self._dispatch_click(pos):
                return
            for rect, host in self._host_hitboxes:
                if rect.collidepoint(pos):
                    self._select_host(host)
                    return

    def _handle_wheel(self, event: pygame.event.Event) -> None:
        if self.save_modal:
            self.saves_scroll = clamp_int(self.saves_scroll - int(event.y) * 52, 0, self._saves_max_scroll)
            return
        if self._blocking() is not None or self._in_room():
            return
        if self._host_list_rect.collidepoint(self._mouse_pos()):
            self.host_scroll = clamp_int(
                self.host_scroll - (1 if event.y > 0 else -1 if event.y < 0 else 0),
                0,
                self._host_max_scroll,
            )

    def update(self, dt: float) -> None:
        """Синхронизирует локальные состояния с сетью."""
        room = self._in_room()
        if room != self._was_in_room:
            self._was_in_room = room
            self._blur_input()
            self.save_modal = False
            if room:
                self.host_scroll = 0
        blocking = self._blocking() is not None
        if blocking != self._was_blocking:
            self._was_blocking = blocking
            if blocking:
                self._blur_input()
        if self._rules_override is not None:
            lobby = self._lobby()
            if lobby is None or lobby.get("rules") == self._rules_override.to_dict():
                self._rules_override = None
        if not room and self._rules_override is not None:
            self._rules_override = None

    def on_theme_changed(self, theme: Any) -> None:
        """Тема применяется при следующей отрисовке; дополнительная логика не нужна."""

    # ------------------------------------------------------------------
    # Отрисовка: общие элементы
    # ------------------------------------------------------------------
    def _add_button(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        rect: pygame.Rect,
        label: str,
        action: str,
        *,
        data: Any = None,
        style: str = "secondary",
        enabled: bool = True,
        tooltip: str | None = None,
        font_size: int = 16,
        selected: bool = False,
        icon: str = "",
    ) -> Button:
        button = Button(
            rect=pygame.Rect(rect),
            label=label,
            action=action,
            data=data,
            style=style,
            enabled=enabled,
            tooltip=tooltip,
            font_size=font_size,
            selected=selected,
            icon=icon,
        )
        button.draw(
            surface,
            self.app.theme,
            self.app.fonts,
            hovered=button.enabled and button.rect.collidepoint(self._mouse),
            mouse_pos=self._mouse,
        )
        buttons.append(button)
        return button

    def _add_hotspot(
        self,
        hotspots: list[Hotspot],
        rect: pygame.Rect,
        action: str,
        *,
        data: Any = None,
        enabled: bool = True,
        tooltip: str | None = None,
    ) -> Hotspot:
        hotspot = Hotspot(pygame.Rect(rect), action, data=data, enabled=enabled, tooltip=tooltip)
        hotspots.append(hotspot)
        return hotspot

    def _draw_input(
        self,
        surface: pygame.Surface,
        key: str,
        rect: pygame.Rect,
        *,
        placeholder: str | None = None,
        font_size: int = 17,
    ) -> pygame.Rect:
        widget = self.inputs[key]
        drawn = widget.draw(
            surface,
            self.app.theme,
            self.app.fonts,
            pygame.Rect(rect),
            active=(self.active_key == key),
            font_size=font_size,
            placeholder=placeholder,
        )
        self._input_rects[key] = pygame.Rect(drawn)
        if key not in self._visible_input_keys:
            self._visible_input_keys.append(key)
        return pygame.Rect(drawn)

    def _draw_header(self, surface: pygame.Surface) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        # Небольшая эмблема-карта.
        emblem_back = pygame.Rect(28, 18, 34, 44)
        pygame.draw.rect(surface, theme.accent, emblem_back, border_radius=8)
        emblem_face = pygame.Rect(34, 22, 30, 40)
        pygame.draw.rect(surface, theme.card_face, emblem_face, border_radius=6)
        pygame.draw.rect(surface, theme.card_border, emblem_face, width=1, border_radius=6)
        draw_text(
            surface,
            fonts,
            "Д",
            emblem_face.center,
            24,
            theme.card_red,
            bold=True,
            anchor="center",
        )
        title_x = 78
        title_rect = draw_text(surface, fonts, "ДУРАК", (title_x, 14), 36, theme.text, bold=True)
        draw_pill(
            surface,
            fonts,
            "LAN",
            (title_rect.right + 12, 35),
            theme,
            fg=theme.accent_text,
            bg=theme.accent,
            size=15,
            pad_x=9,
            pad_y=4,
            anchor="midleft",
            bold=True,
        )
        draw_text(
            surface,
            fonts,
            "Сетевая карточная игра · 2–6 игроков · без интернета",
            (title_x, 56),
            13,
            theme.text_muted,
        )
        # Правая часть шапки зависит от состояния.
        width = surface.get_width()
        if self._in_room():
            host = self._is_host()
            text = "ХОЗЯИН СТОЛА" if host else "ГОСТЬ"
            draw_pill(
                surface,
                fonts,
                text,
                (width - 28, 38),
                theme,
                fg=theme.accent_text if host else theme.text,
                bg=theme.accent if host else theme.panel_alt,
                border=None if host else theme.panel_border,
                size=12,
                pad_x=12,
                pad_y=6,
                anchor="midright",
                bold=True,
            )
        else:
            if self.app.discovery_error and self.app.discovery is None:
                text = "Автопоиск недоступен · подключение по IP"
                color = theme.warning
            else:
                text = f"Локальная сеть · UDP-порт {self.app.settings.discovery_port}"
                color = theme.text_faint
            draw_text(surface, fonts, text, (width - 28, 42), 13, color, anchor="midright")

    def _draw_switch(
        self,
        surface: pygame.Surface,
        rect: pygame.Rect,
        label: str,
        on: bool,
        action: str,
        editable: bool,
        hotspots: list[Hotspot],
        *,
        tooltip: str | None = None,
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        track = pygame.Rect(rect.right - 40, rect.centery - 11, 38, 22)
        label_color = theme.text if editable else theme.text_muted
        text = fit_text(fonts, label, 15, max(40, rect.w - 46))
        draw_text(surface, fonts, text, (rect.x + 2, rect.centery), 15, label_color, anchor="midleft")
        pygame.draw.rect(
            surface,
            theme.accent if on else theme.input_bg,
            track,
            border_radius=11,
        )
        pygame.draw.rect(
            surface,
            theme.accent if on else theme.input_border,
            track,
            width=1,
            border_radius=11,
        )
        knob_x = track.right - 11 if on else track.x + 11
        pygame.draw.circle(
            surface,
            theme.accent_text if on else theme.text_muted,
            (knob_x, track.centery),
            7,
        )
        if editable:
            self._add_hotspot(hotspots, rect, action, tooltip=tooltip)

    def _draw_stepper(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        x: int,
        y: int,
        width: int,
        label: str,
        value: int,
        dec_action: str,
        inc_action: str,
        editable: bool,
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        draw_text(
            surface,
            fonts,
            fit_text(fonts, label, 12, width),
            (x + 2, y),
            12,
            theme.text_muted,
        )
        btn_w = 28
        btn_h = 32
        top = y + 22
        self._add_button(
            surface,
            buttons,
            pygame.Rect(x, top, btn_w, btn_h),
            "",
            dec_action,
            style="secondary",
            enabled=editable and value > 1,
            icon="minus",
            tooltip="Уменьшить",
        )
        draw_text(
            surface,
            fonts,
            str(value),
            (x + btn_w + (width - 2 * btn_w) // 2, top + btn_h // 2),
            17,
            theme.text if editable else theme.text_muted,
            bold=True,
            anchor="center",
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(x + width - btn_w, top, btn_w, btn_h),
            "",
            inc_action,
            style="secondary",
            enabled=editable and value < 12,
            icon="plus",
            tooltip="Увеличить",
        )

    def _draw_rules_controls(
        self,
        surface: pygame.Surface,
        x: int,
        y: int,
        width: int,
        rules: RuleVariant,
        editable: bool,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> int:
        """Рисует переключатели, лимиты и выбор колоды. Возвращает нижнюю границу."""
        half = (width - 14) // 2
        self._draw_switch(
            surface,
            pygame.Rect(x, y, half, 30),
            "Переводной",
            rules.transfer_enabled,
            "toggle_transfer",
            editable,
            hotspots,
            tooltip="Перевод хода на следующего игрока (не в первом кону)",
        )
        self._draw_switch(
            surface,
            pygame.Rect(x + half + 14, y, width - half - 14, 30),
            "Обмен козыря",
            rules.trump_swap_enabled,
            "toggle_swap",
            editable,
            hotspots,
            tooltip="Обмен младшего козыря на козырную карту до первого хода",
        )
        top = y + 54
        col_gap = 12
        col_w = (width - 2 * col_gap) // 3
        self._draw_stepper(
            surface,
            buttons,
            x,
            top,
            col_w,
            "Лимит 1-го кона",
            rules.max_throw_in_first_bout,
            "dec_first",
            "inc_first",
            editable,
        )
        self._draw_stepper(
            surface,
            buttons,
            x + col_w + col_gap,
            top,
            col_w,
            "Лимит далее",
            rules.max_throw_in_later_bouts,
            "dec_later",
            "inc_later",
            editable,
        )
        deck_x = x + 2 * (col_w + col_gap)
        draw_text(surface, self.app.fonts, "Колода", (deck_x + 2, top), 12, self.app.theme.text_muted)
        deck_btn_w = (col_w - 8) // 2
        for index, (size, label) in enumerate(((36, "36"), (52, "52"))):
            self._add_button(
                surface,
                buttons,
                pygame.Rect(deck_x + index * (deck_btn_w + 8), top + 22, deck_btn_w, 32),
                label,
                "toggle_deck",
                style="tab",
                enabled=editable,
                selected=rules.deck_size == size,
                font_size=14,
                tooltip=f"Колода из {size} карт",
            )
        return top + 54

    def _draw_rule_notes(
        self,
        surface: pygame.Surface,
        x: int,
        y: int,
        width: int,
        max_bottom: int,
        rules: RuleVariant,
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        transfer_text = (
            "Перевод хода включён, но в первом кону он недоступен."
            if rules.transfer_enabled
            else "Перевод хода выключен: игра идёт в подкидного дурака."
        )
        paragraphs = [
            "Лимит — максимум карт на столе вместе с побитыми.",
            transfer_text,
        ]
        if rules.deck_size == 36:
            paragraphs.append("При 6 игроках и колоде 36 карт колода раздаётся целиком — козырей в партии нет.")
        else:
            paragraphs.append("Колода 52 карты: достоинства от двойки до туза, козырь всегда есть.")
        cursor_y = y
        for paragraph in paragraphs:
            lines = wrap_text(paragraph, fonts, 13, max(80, width - 16))
            for line in lines:
                if cursor_y + 18 > max_bottom:
                    return
                pygame.draw.circle(surface, theme.accent, (x + 4, cursor_y + 9), 2)
                draw_text(surface, fonts, line, (x + 14, cursor_y), 13, theme.text_muted)
                cursor_y += 18
            cursor_y += 6

    # ------------------------------------------------------------------
    # Браузер столов
    # ------------------------------------------------------------------
    def _draw_browse(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        self._input_rects = {}
        self._visible_input_keys = []
        self._host_hitboxes = []
        theme = self.app.theme
        fonts = self.app.fonts
        width, height = surface.get_size()
        top = 88
        bottom = height - 22
        margin = 24
        gap = 16
        left_w = min(470, max(340, int((width - 2 * margin) * 0.36)))
        left_rect = pygame.Rect(margin, top, left_w, bottom - top)
        right_x = margin + left_w + gap
        right_w = width - margin - right_x

        self._draw_hosts_panel(surface, left_rect, buttons, hotspots)
        # Профиль и тема.
        profile = pygame.Rect(right_x, top, right_w, 94)
        draw_panel(surface, profile, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        draw_text(
            surface,
            fonts,
            "ИМЯ ИГРОКА",
            (profile.x + 18, profile.y + 12),
            12,
            theme.text_faint,
            bold=True,
        )
        name_w = max(180, min(240, int(right_w * 0.34)))
        self._draw_input(
            surface,
            "name",
            pygame.Rect(profile.x + 18, profile.y + 36, name_w, 40),
            placeholder="Игрок",
            font_size=17,
        )
        theme_x = profile.x + 18 + name_w + 22
        theme_area = profile.right - 18 - theme_x
        draw_text(surface, fonts, "ТЕМА", (theme_x, profile.y + 12), 12, theme.text_faint, bold=True)
        count = len(THEME_ORDER)
        theme_gap = 6
        theme_w = max(48, (theme_area - theme_gap * (count - 1)) // max(1, count))
        for index, key in enumerate(THEME_ORDER):
            theme_obj = get_theme(key)
            self._add_button(
                surface,
                buttons,
                pygame.Rect(
                    theme_x + index * (theme_w + theme_gap),
                    profile.y + 36,
                    theme_w,
                    40,
                ),
                THEME_SHORT_TITLES.get(key, theme_obj.title),
                "theme",
                data=key,
                style="tab",
                selected=self.app.theme.key == key,
                font_size=14,
                tooltip=f"Тема «{theme_obj.title}»",
            )

        strip_rect = pygame.Rect(right_x, bottom - 64, right_w, 64)
        host_top = profile.bottom + 14
        host_bottom = strip_rect.y - 14
        host_panel = pygame.Rect(right_x, host_top, right_w, max(260, host_bottom - host_top))
        self._draw_host_panel(surface, host_panel, buttons, hotspots)
        self._draw_local_strip(surface, strip_rect, buttons)

    def _draw_hosts_panel(
        self,
        surface: pygame.Surface,
        panel: pygame.Rect,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        draw_panel(surface, panel, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        hosts = self.app.discovered_hosts()
        draw_text(
            surface,
            fonts,
            fit_text(fonts, "Столы в сети", 21, panel.w - 170),
            (panel.x + 18, panel.y + 16),
            21,
            theme.text,
            bold=True,
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.right - 132, panel.y + 13, 114, 34),
            "Обновить",
            "refresh",
            style="ghost",
            enabled=not self.app.net_connecting,
            font_size=14,
            icon="refresh",
            tooltip="Очистить список и заново искать столы",
        )
        footer_top = panel.bottom - 104
        list_rect = pygame.Rect(panel.x + 14, panel.y + 60, panel.w - 28, footer_top - panel.y - 68)
        self._host_list_rect = list_rect
        self._host_hitboxes = []

        if not hosts:
            center_x = list_rect.centerx
            center_y = list_rect.centery - 16
            icon_rect = pygame.Rect(0, 0, 64, 64)
            icon_rect.center = (center_x, center_y - 28)
            pygame.draw.circle(surface, theme.panel_alt, icon_rect.center, 36)
            pygame.draw.circle(surface, theme.panel_border, icon_rect.center, 36, width=2)
            draw_text(surface, fonts, "♠", icon_rect.center, 28, theme.text_muted, anchor="center", symbols=True)
            if self.app.discovery_error and self.app.discovery is None:
                heading = "Автопоиск недоступен"
                lines = wrap_text(
                    "UDP-порт занят или сеть недоступна. Подключитесь по IP вручную — "
                    "или создайте стол на этом компьютере.",
                    fonts,
                    14,
                    max(140, list_rect.w - 50),
                )
                accent = theme.warning
            else:
                heading = "Ищем столы в сети…"
                lines = wrap_text(
                    "Запустите Durak LAN на другом компьютере и нажмите «Создать игру». "
                    "Стол появится здесь через пару секунд.",
                    fonts,
                    14,
                    max(140, list_rect.w - 50),
                )
                accent = theme.text
            draw_text(surface, fonts, heading, (center_x, center_y + 18), 18, accent, bold=True, anchor="midtop")
            for index, line in enumerate(lines):
                draw_text(
                    surface,
                    fonts,
                    line,
                    (center_x, center_y + 50 + index * 20),
                    14,
                    theme.text_muted,
                    anchor="midtop",
                )
        else:
            card_h = 82
            card_gap = 8
            step = card_h + card_gap
            visible = max(1, list_rect.h // step)
            max_scroll = max(0, len(hosts) - visible)
            self._host_max_scroll = max_scroll
            self.host_scroll = clamp_int(self.host_scroll, 0, max_scroll)
            shown = hosts[self.host_scroll : self.host_scroll + visible]
            for index, host in enumerate(shown):
                card = pygame.Rect(list_rect.x, list_rect.y + index * step, list_rect.w, card_h)
                key = (str(host.ip), int(host.tcp_port))
                selected = self.selected_host_key == key
                hovered = card.collidepoint(self._mouse)
                fill = theme.panel_alt if (selected or hovered) else theme.bg_deep
                border = theme.accent if selected else (theme.accent_hover if hovered else theme.panel_border)
                draw_panel(surface, card, theme, radius=14, fill=fill, border=border, border_width=2 if selected else 1)
                if selected:
                    pygame.draw.rect(
                        surface, theme.accent, pygame.Rect(card.x + 1, card.y + 14, 4, card.h - 28), border_radius=2
                    )
                count_text = f"{host.players}/{host.max_players}"
                self._draw_host_count(surface, card, count_text, hosts)
                draw_text(
                    surface,
                    fonts,
                    fit_text(fonts, host.name or "Стол", 17, card.w - 122),
                    (card.x + 16, card.y + 10),
                    17,
                    theme.text,
                    bold=True,
                )
                draw_text(
                    surface,
                    fonts,
                    f"{host.ip}:{host.tcp_port}",
                    (card.x + 16, card.y + 35),
                    13,
                    theme.text_muted,
                )
                rules_dict = host.rules if isinstance(host.rules, dict) else {}
                draw_text(
                    surface,
                    fonts,
                    fit_text(fonts, _rule_summary(rules_dict), 13, card.w - 30),
                    (card.x + 16, card.y + 56),
                    13,
                    theme.accent,
                )
                self._host_hitboxes.append((card, host))
            if len(hosts) > visible:
                self._draw_simple_scrollbar(
                    surface,
                    pygame.Rect(list_rect.right - 3, list_rect.y, 4, list_rect.h),
                    self.host_scroll / max(1, max_scroll),
                    visible / len(hosts),
                )

        # Ручное подключение.
        pygame.draw.line(
            surface,
            theme.panel_border,
            (panel.x + 16, footer_top),
            (panel.right - 16, footer_top),
        )
        draw_text(
            surface,
            fonts,
            "ПОДКЛЮЧИТЬСЯ ПО АДРЕСУ",
            (panel.x + 18, footer_top + 10 - 2),
            11,
            theme.text_faint,
            bold=True,
        )
        # Подпись не должна пересекаться с полями: рисуем поля ниже подписи.
        fields_y = footer_top + 26
        port_w = 82
        ip_rect = pygame.Rect(panel.x + 16, fields_y, list_rect.w - port_w - 8, 36)
        self._draw_input(surface, "ip", ip_rect, placeholder="192.168.1.10", font_size=16)
        self._draw_input(
            surface,
            "port",
            pygame.Rect(ip_rect.right + 8, fields_y, port_w, 36),
            placeholder="54322",
            font_size=16,
        )
        last_text = self.app.settings.last_host
        if self.selected_host_key is not None:
            try:
                selected = next(
                    (h for h in hosts if (str(h.ip), int(h.tcp_port)) == self.selected_host_key),
                    None,
                )
                if selected is not None:
                    last_text = selected.name
                else:
                    last_text = f"{self.selected_host_key[0]}:{self.selected_host_key[1]}"
            except Exception:  # noqa: BLE001
                pass
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.x + 16, fields_y + 42, list_rect.w, 34),
            "Подключиться",
            "connect",
            style="primary",
            enabled=bool(self.ip_input.text.strip()),
            font_size=16,
            icon="play",
            tooltip=(f"Подключиться к «{last_text}»" if last_text else "Подключиться к столу по указанному адресу"),
        )
        # Нижняя граница кнопки: fields_y + 76 = footer_top + 102 — чуть больше panel.bottom.
        # Поэтому корректируем отступы внутри панели: список заканчивается выше (footer_top).

    def _draw_host_count(self, surface: pygame.Surface, card: pygame.Rect, count_text: str, hosts: Any) -> None:
        """Маленький бейдж числа игроков в карточке стола."""
        theme = self.app.theme
        draw_pill(
            surface,
            self.app.fonts,
            count_text,
            (card.right - 12, card.y + 21),
            theme,
            fg=theme.text,
            bg=theme.chip_bg,
            border=theme.chip_border,
            size=12,
            pad_x=8,
            pad_y=4,
            anchor="midright",
            bold=True,
        )

    def _draw_local_strip(
        self,
        surface: pygame.Surface,
        strip: pygame.Rect,
        buttons: list[Button],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        draw_panel(surface, strip, theme, radius=18, fill=theme.panel, border=theme.panel_border)
        cy = strip.centery
        draw_text(surface, fonts, "Ботов:", (strip.x + 16, cy), 14, theme.text_muted, anchor="midleft")
        bots = self.app.settings.bots_count
        btn_w = 28
        self._add_button(
            surface,
            buttons,
            pygame.Rect(strip.x + 66, cy - 17, btn_w, 34),
            "",
            "dec_bots",
            style="secondary",
            enabled=bots > 1,
            icon="minus",
            tooltip="Меньше соперников",
        )
        draw_text(
            surface,
            fonts,
            str(bots),
            (strip.x + 66 + btn_w + 16, cy),
            17,
            theme.text,
            bold=True,
            anchor="center",
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(strip.x + 66 + btn_w + 32, cy - 17, btn_w, 34),
            "",
            "inc_bots",
            style="secondary",
            enabled=bots < 5,
            icon="plus",
            tooltip="Больше соперников",
        )
        play_x = strip.x + 66 + btn_w + 32 + btn_w + 12
        load_w = 126
        play_w = max(140, strip.right - 14 - load_w - 10 - play_x)
        self._add_button(
            surface,
            buttons,
            pygame.Rect(play_x, cy - 20, play_w, 40),
            "Играть с ботами",
            "play_bot",
            style="gold",
            font_size=16,
            icon="play",
            tooltip="Одиночная партия против простых ботов",
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(strip.right - 14 - load_w, cy - 20, load_w, 40),
            "Загрузить",
            "open_saves",
            style="ghost",
            font_size=15,
            icon="folder",
            tooltip="Загрузить сохранённую партию с ботами",
        )

    def _draw_host_panel(
        self,
        surface: pygame.Surface,
        panel: pygame.Rect,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        draw_panel(surface, panel, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        draw_text(surface, fonts, "Создать стол", (panel.x + 18, panel.y + 14), 22, theme.text, bold=True)
        draw_text(
            surface,
            fonts,
            "Вы — хозяин. Остальные подключаются по локальной сети.",
            (panel.x + 18, panel.y + 44),
            13,
            theme.text_muted,
        )
        inner_x = panel.x + 18
        inner_w = panel.w - 36
        rules = self._current_rules()
        y = self._draw_rules_controls(surface, inner_x, panel.y + 80, inner_w, rules, True, buttons, hotspots)
        draw_text(
            surface,
            fonts,
            "НАЗВАНИЕ СТОЛА",
            (inner_x, y + 4),
            11,
            theme.text_faint,
            bold=True,
        )
        input_y = y + 22
        self._draw_input(
            surface,
            "room",
            pygame.Rect(inner_x, input_y, inner_w, 34),
            placeholder=f"Стол {self._player_name()}",
            font_size=16,
        )
        button_rect = pygame.Rect(inner_x, panel.bottom - 54, inner_w, 40)
        note_y = input_y + 42
        max_bottom = button_rect.y - 8
        lines = wrap_text(
            "Гости увидят стол в списке автоматически. После создания вы попадёте в комнату ожидания, "
            "где сможете дождаться игроков и начать раздачу.",
            fonts,
            12,
            inner_w,
        )
        for index, line in enumerate(lines):
            if note_y + index * 17 + 16 > max_bottom:
                break
            draw_text(surface, fonts, line, (inner_x, note_y + index * 17), 12, theme.text_faint)
        self._add_button(
            surface,
            buttons,
            button_rect,
            "Создать игру",
            "create_host",
            style="primary",
            font_size=17,
            icon="play",
            tooltip="Запустить стол и перейти в комнату ожидания",
        )

    # ------------------------------------------------------------------
    # Комната ожидания
    # ------------------------------------------------------------------
    def _server_address_text(self) -> str:
        address = getattr(self.app, "net_server_address", None)
        if address:
            try:
                return f"{address[0]}:{address[1]}"
            except Exception:  # noqa: BLE001
                pass
        return "—"

    def _draw_room(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        self._input_rects = {}
        self._visible_input_keys = []
        self._host_hitboxes = []
        theme = self.app.theme
        fonts = self.app.fonts
        lobby = self._lobby() or {}
        width, height = surface.get_size()
        top = 88
        bottom = height - 22
        left = 24
        right_w = min(384, max(336, int(width * 0.31)))
        left_w = width - 2 * left - right_w - 18
        right_x = left + left_w + 18
        players = list(lobby.get("players") or [])
        you = lobby.get("you") or self.app.net_player_id
        host_id = lobby.get("host_id")
        is_host = self._is_host()
        room_name = str(lobby.get("room_name") or "Стол")
        max_players = int(lobby.get("max_players") or MAX_PLAYERS)
        min_players = int(lobby.get("min_players") or MIN_PLAYERS)
        phase = str(lobby.get("phase") or "lobby")

        # Карточка комнаты.
        info = pygame.Rect(left, top, left_w, 82)
        draw_panel(surface, info, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        draw_text(
            surface,
            fonts,
            fit_text(fonts, room_name, 24, left_w - 180),
            (info.x + 18, info.y + 11),
            24,
            theme.text,
            bold=True,
        )
        draw_pill(
            surface,
            fonts,
            "ОЖИДАНИЕ ИГРОКОВ" if phase == "lobby" else "ПАРТИЯ",
            (info.right - 16, info.y + 26),
            theme,
            fg=theme.success if phase == "lobby" else theme.accent,
            bg=theme.bg_deep,
            border=theme.panel_border,
            size=11,
            pad_x=9,
            pad_y=5,
            anchor="midright",
            bold=True,
        )
        host_player = next((p for p in players if p.get("id") == host_id), None)
        host_name = str((host_player or {}).get("name") or "—")
        line = f"Хозяин: {host_name}  ·  Адрес: {self._server_address_text()}  ·  Игроков: {len(players)}/{max_players}"
        draw_text(
            surface,
            fonts,
            fit_text(fonts, line, 13, left_w - 36),
            (info.x + 18, info.y + 50),
            13,
            theme.text_muted,
        )

        footer_y = bottom - 46
        players_panel = pygame.Rect(left, info.bottom + 14, left_w, footer_y - 12 - (info.bottom + 14))
        draw_panel(surface, players_panel, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        draw_text(surface, fonts, "За столом", (players_panel.x + 18, players_panel.y + 14), 20, theme.text, bold=True)
        can_start = bool(lobby.get("can_start"))
        if is_host:
            if can_start:
                status, status_color = "Все готовы — можно начинать!", theme.success
            elif len(players) < min_players:
                status, status_color = f"Ждём игроков: нужно минимум {min_players}", theme.text_muted
            else:
                status, status_color = "Ждём готовности гостей", theme.warning
        else:
            if lobby.get("your_ready"):
                status, status_color = "Вы готовы — ждём хозяина", theme.success
            else:
                status, status_color = "Нажмите «Я готов», когда будете готовы", theme.warning
        draw_text(
            surface,
            fonts,
            fit_text(fonts, status, 13, max(120, left_w // 2 - 10)),
            (players_panel.right - 18, players_panel.y + 28),
            13,
            status_color,
            anchor="midright",
        )
        draw_text(
            surface,
            fonts,
            "Рассадка по часовой стрелке; хозяин — первый. Место игрока указано слева.",
            (players_panel.x + 18, players_panel.y + 44),
            12,
            theme.text_faint,
        )
        rows_top = players_panel.y + 70
        row_h = 46
        by_seat = {int(p.get("seat", i)): p for i, p in enumerate(players)}
        max_rows = max(0, (players_panel.bottom - 12 - rows_top) // row_h)
        for seat in range(min(max_players, max_rows)):
            row = pygame.Rect(players_panel.x + 16, rows_top + seat * row_h, players_panel.w - 32, row_h - 4)
            player = by_seat.get(seat)
            is_you = bool(player and player.get("id") == you)
            if player is None:
                draw_panel(surface, row, theme, radius=11, fill=theme.bg_deep, border=theme.panel_border, shadow=False)
                badge_center = (row.x + 24, row.centery)
                pygame.draw.circle(surface, theme.panel_alt, badge_center, 12)
                draw_text(surface, fonts, str(seat + 1), badge_center, 12, theme.text_faint, anchor="center", bold=True)
                draw_text(
                    surface, fonts, "Свободное место", (row.x + 46, row.centery), 14, theme.text_faint, anchor="midleft"
                )
                continue
            fill = theme.panel_alt if is_you else theme.bg_deep
            border = theme.accent if is_you else theme.panel_border
            draw_panel(
                surface, row, theme, radius=11, fill=fill, border=border, border_width=2 if is_you else 1, shadow=False
            )
            badge_center = (row.x + 24, row.centery)
            is_host_player = player.get("id") == host_id
            pygame.draw.circle(surface, theme.accent if is_host_player else theme.chip_bg, badge_center, 13)
            if is_host_player:
                draw_text(
                    surface, fonts, "★", badge_center, 14, theme.accent_text, anchor="center", bold=True, symbols=True
                )
            else:
                draw_text(surface, fonts, str(seat + 1), badge_center, 12, theme.text, anchor="center", bold=True)
            right_cursor = row.right - 10
            if is_host_player:
                pill = draw_pill(
                    surface,
                    fonts,
                    "Хозяин",
                    (right_cursor, row.centery),
                    theme,
                    fg=theme.accent_text,
                    bg=theme.accent,
                    size=12,
                    pad_x=8,
                    pad_y=4,
                    anchor="midright",
                    bold=True,
                )
                right_cursor = pill.left - 6
            ready = bool(player.get("ready"))
            if ready:
                pill = draw_pill(
                    surface,
                    fonts,
                    "Готов",
                    (right_cursor, row.centery),
                    theme,
                    fg=theme.accent_text,
                    bg=theme.success,
                    size=12,
                    pad_x=8,
                    pad_y=4,
                    anchor="midright",
                    bold=True,
                )
            else:
                pill = draw_pill(
                    surface,
                    fonts,
                    "Не готов",
                    (right_cursor, row.centery),
                    theme,
                    fg=theme.text_muted,
                    bg=theme.chip_bg,
                    border=theme.chip_border,
                    size=12,
                    pad_x=8,
                    pad_y=4,
                    anchor="midright",
                )
            right_cursor = pill.left - 6
            name = str(player.get("name") or "Игрок")
            if is_you:
                name += "  ·  вы"
            name_width = max(40, right_cursor - (row.x + 46) - 6)
            draw_text(
                surface,
                fonts,
                fit_text(fonts, name, 16, name_width),
                (row.x + 46, row.centery),
                16,
                theme.text,
                bold=True,
                anchor="midleft",
            )

        # Нижние кнопки.
        if is_host:
            start_w = int((left_w - 12) * 0.60)
            self._add_button(
                surface,
                buttons,
                pygame.Rect(left, footer_y, start_w, 44),
                "Начать игру",
                "start_game",
                style="primary",
                enabled=can_start and len(players) >= min_players,
                font_size=17,
                icon="play",
                tooltip=(
                    "Раздать карты и начать партию"
                    if can_start
                    else "Нужно минимум два игрока, и все гости должны нажать «Я готов»"
                ),
            )
            self._add_button(
                surface,
                buttons,
                pygame.Rect(left + start_w + 12, footer_y, left_w - start_w - 12, 44),
                "Закрыть стол",
                "leave_room",
                style="secondary",
                font_size=16,
                icon="exit",
                tooltip="Закрыть комнату для всех подключённых игроков",
            )
        else:
            ready_w = int((left_w - 12) * 0.58)
            ready_now = bool(lobby.get("your_ready"))
            self._add_button(
                surface,
                buttons,
                pygame.Rect(left, footer_y, ready_w, 44),
                "Я не готов" if ready_now else "Я готов",
                "ready",
                style="primary" if not ready_now else "secondary",
                font_size=17,
                icon="check" if not ready_now else "",
                tooltip="Сообщить хозяину, что вы готовы" if not ready_now else "Отменить готовность",
            )
            self._add_button(
                surface,
                buttons,
                pygame.Rect(left + ready_w + 12, footer_y, left_w - ready_w - 12, 44),
                "Покинуть стол",
                "leave_room",
                style="secondary",
                font_size=16,
                icon="exit",
                tooltip="Выйти из комнаты и вернуться к поиску столов",
            )

        # Панель правил.
        rules_panel = pygame.Rect(right_x, top, right_w, bottom - top)
        draw_panel(surface, rules_panel, theme, radius=20, fill=theme.panel, border=theme.panel_border)
        draw_text(surface, fonts, "Правила стола", (rules_panel.x + 18, rules_panel.y + 14), 22, theme.text, bold=True)
        draw_text(
            surface,
            fonts,
            "Настройки можно менять до начала партии." if is_host else "Настройки задаёт хозяин стола.",
            (rules_panel.x + 18, rules_panel.y + 44),
            13,
            theme.text_muted,
        )
        rules = self._current_rules()
        end_y = self._draw_rules_controls(
            surface,
            rules_panel.x + 18,
            rules_panel.y + 82,
            rules_panel.w - 36,
            rules,
            is_host,
            buttons,
            hotspots,
        )
        pygame.draw.line(
            surface,
            theme.panel_border,
            (rules_panel.x + 18, end_y + 12),
            (rules_panel.right - 18, end_y + 12),
        )
        self._draw_rule_notes(
            surface,
            rules_panel.x + 18,
            end_y + 24,
            rules_panel.w - 36,
            rules_panel.bottom - 14,
            rules,
        )
        if not is_host:
            draw_text(
                surface,
                fonts,
                "Изменения правил сразу увидит вся комната.",
                (rules_panel.x + 18, rules_panel.bottom - 32),
                12,
                theme.text_faint,
            )

    # ------------------------------------------------------------------
    # Всплывающие состояния: подключение и загрузка
    # ------------------------------------------------------------------
    def _draw_blocked_overlay(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        width, height = surface.get_size()
        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
        overlay.fill((*theme.overlay, 190))
        surface.blit(overlay, (0, 0))
        panel_w = min(520, width - 80)
        panel_h = 210
        panel = pygame.Rect(0, 0, panel_w, panel_h)
        panel.center = (width // 2, height // 2)
        draw_panel(surface, panel, theme, radius=22, fill=theme.panel, border=theme.panel_border, shadow=True)
        if self.app.net_connecting:
            target = self.app.net_connect_target or ("", 0)
            title = "Подключение к столу…"
            subtitle = f"{target[0]}:{target[1]}"
            hint = "Устанавливаем соединение с хозяином стола."
        else:
            title = "Входим в комнату…"
            subtitle = ""
            hint = "Получаем список игроков и правила стола."
        draw_text(surface, fonts, title, (panel.centerx, panel.y + 40), 24, theme.text, bold=True, anchor="midtop")
        if subtitle:
            draw_text(surface, fonts, subtitle, (panel.centerx, panel.y + 76), 16, theme.accent, anchor="midtop")
        draw_text(surface, fonts, hint, (panel.centerx, panel.y + 104), 14, theme.text_muted, anchor="midtop")
        # Вращающийся индикатор.
        center = (panel.centerx, panel.y + 144)
        pygame.draw.circle(surface, theme.panel_alt, center, 13)
        start_angle = (self.app.time * 3.0) % 6.283185
        pygame.draw.arc(
            surface,
            theme.accent,
            pygame.Rect(center[0] - 13, center[1] - 13, 26, 26),
            start_angle,
            start_angle + 1.9,
            3,
        )
        if self.app.net_connecting:
            self._add_button(
                surface,
                buttons,
                pygame.Rect(panel.centerx - 80, panel.bottom - 48, 160, 34),
                "Отмена",
                "cancel_connect",
                style="secondary",
                font_size=15,
                icon="exit",
            )

    def _draw_simple_scrollbar(
        self, surface: pygame.Surface, track: pygame.Rect, fraction: float, visible_fraction: float
    ) -> None:
        """Рисует вертикальный ползунок прокрутки."""
        theme = self.app.theme
        pygame.draw.rect(surface, theme.bg_deep, track, border_radius=track.w // 2)
        thumb_h = max(24, int(track.h * min(1.0, max(0.08, visible_fraction))))
        travel = max(0, track.h - thumb_h)
        thumb_y = track.y + int(travel * max(0.0, min(1.0, fraction)))
        pygame.draw.rect(
            surface,
            theme.scrollbar,
            pygame.Rect(track.x, thumb_y, track.w, thumb_h),
            border_radius=track.w // 2,
        )

    def _draw_saves_modal(
        self,
        surface: pygame.Surface,
        buttons: list[Button],
        hotspots: list[Hotspot],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        width, height = surface.get_size()
        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
        overlay.fill((*theme.overlay, 195))
        surface.blit(overlay, (0, 0))
        panel_w = min(760, width - 80)
        panel_h = min(600, height - 70)
        panel = pygame.Rect(0, 0, panel_w, panel_h)
        panel.center = (width // 2, height // 2)
        draw_panel(surface, panel, theme, radius=24, fill=theme.panel, border=theme.panel_border, shadow=True)
        draw_text(surface, fonts, "Загрузить партию", (panel.x + 24, panel.y + 20), 25, theme.text, bold=True)
        draw_text(
            surface,
            fonts,
            "Сохранения одиночных партий с ботами. Выберите запись, чтобы продолжить.",
            (panel.x + 24, panel.y + 54),
            14,
            theme.text_muted,
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.right - 58, panel.y + 18, 36, 36),
            "×",
            "close_saves",
            style="ghost",
            font_size=22,
            tooltip="Закрыть (Esc)",
        )
        list_rect = pygame.Rect(panel.x + 24, panel.y + 88, panel.w - 48, panel.h - 166)
        self._saves_view_rect = list_rect
        row_h = 82
        gap = 10
        content_h = len(self.saves) * (row_h + gap) - gap if self.saves else 0
        self._saves_max_scroll = max(0, content_h - list_rect.h)
        self.saves_scroll = clamp_int(self.saves_scroll, 0, self._saves_max_scroll)
        if not self.saves:
            draw_panel(
                surface, list_rect, theme, radius=14, fill=theme.bg_deep, border=theme.panel_border, shadow=False
            )
            draw_text(
                surface,
                fonts,
                "Сохранений пока нет",
                (list_rect.centerx, list_rect.centery - 16),
                19,
                theme.text,
                bold=True,
                anchor="center",
            )
            draw_text(
                surface,
                fonts,
                "Начните игру с ботами и нажмите «Сохранить» в верхней панели партии.",
                (list_rect.centerx, list_rect.centery + 16),
                14,
                theme.text_muted,
                anchor="center",
            )
        else:
            previous_clip = surface.get_clip()
            surface.set_clip(list_rect)
            for index, entry in enumerate(self.saves):
                row = pygame.Rect(
                    list_rect.x,
                    list_rect.y + index * (row_h + gap) - self.saves_scroll,
                    list_rect.w - (10 if self._saves_max_scroll > 0 else 0),
                    row_h,
                )
                if row.bottom < list_rect.top or row.top > list_rect.bottom:
                    continue
                visible = row.clip(list_rect)
                hovered = (
                    visible.collidepoint(self._mouse) and row.top >= list_rect.top and row.bottom <= list_rect.bottom
                )
                draw_panel(
                    surface,
                    row,
                    theme,
                    radius=14,
                    fill=theme.panel_alt if hovered else theme.bg_deep,
                    border=theme.accent_hover if hovered else theme.panel_border,
                    border_width=2 if hovered else 1,
                    shadow=False,
                )
                title = str(entry["title"])
                title_color = theme.accent if entry["is_autosave"] else theme.text
                draw_text(
                    surface,
                    fonts,
                    fit_text(fonts, title, 18, row.w - 260),
                    (row.x + 16, row.y + 12),
                    18,
                    title_color,
                    bold=True,
                )
                meta = f"{entry['human']} против {entry['opponents']} бот(ов) · {entry['rules']}"
                draw_text(
                    surface,
                    fonts,
                    fit_text(fonts, meta, 13, row.w - 220),
                    (row.x + 16, row.y + 40),
                    13,
                    theme.text_muted,
                )
                draw_text(
                    surface,
                    fonts,
                    str(entry["saved_at"]),
                    (row.right - 14, row.y + 22),
                    13,
                    theme.text_muted,
                    anchor="midright",
                )
                if entry["is_over"]:
                    status_text, status_color = "завершена", theme.text_faint
                else:
                    status_text, status_color = f"в игре · карт на руках: {entry['cards']}", theme.success
                draw_text(
                    surface, fonts, status_text, (row.right - 14, row.bottom - 18), 12, status_color, anchor="midright"
                )
                if row.top >= list_rect.top and row.bottom <= list_rect.bottom:
                    self._add_hotspot(
                        hotspots, row, "load_save", data=str(entry["path"]), tooltip="Загрузить эту партию"
                    )
            surface.set_clip(previous_clip)
            if self._saves_max_scroll > 0:
                track = pygame.Rect(list_rect.right - 5, list_rect.y, 5, list_rect.h)
                self._draw_simple_scrollbar(
                    surface,
                    track,
                    self.saves_scroll / self._saves_max_scroll,
                    list_rect.h / content_h,
                )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.right - 148, panel.bottom - 52, 124, 36),
            "Закрыть",
            "close_saves",
            style="secondary",
            font_size=15,
            icon="exit",
        )
        if self.saves:
            draw_text(
                surface,
                fonts,
                f"Найдено сохранений: {len(self.saves)}",
                (panel.x + 24, panel.bottom - 34),
                13,
                theme.text_faint,
            )

    # ------------------------------------------------------------------
    # Отрисовка
    # ------------------------------------------------------------------
    def _draw_tooltip(self, surface: pygame.Surface, buttons: list[Button], hotspots: list[Hotspot]) -> None:
        if self.save_modal:
            return
        text: str | None = None
        for button in reversed(buttons):
            if button.rect.collidepoint(self._mouse) and button.tooltip:
                text = button.tooltip
                break
        if text is None:
            for hotspot in reversed(hotspots):
                if hotspot.rect.collidepoint(self._mouse) and hotspot.tooltip:
                    text = hotspot.tooltip
                    break
        if text:
            draw_tooltip(
                surface,
                self.app.fonts,
                text,
                (self._mouse[0] + 16, self._mouse[1] + 20),
                self.app.theme,
                max_width=340,
            )

    def draw(self, surface: pygame.Surface) -> None:
        """Полностью перерисовывает лобби."""
        self._mouse = self._mouse_pos()
        theme = self.app.theme
        draw_background(surface, theme)
        self._draw_header(surface)
        buttons: list[Button] = []
        hotspots: list[Hotspot] = []
        blocking = self._blocking()
        if blocking is None:
            if self._in_room():
                self._draw_room(surface, buttons, hotspots)
            else:
                self._draw_browse(surface, buttons, hotspots)
        else:
            dummy_buttons: list[Button] = []
            dummy_hotspots: list[Hotspot] = []
            if self._in_room():
                self._draw_room(surface, dummy_buttons, dummy_hotspots)
            else:
                self._draw_browse(surface, dummy_buttons, dummy_hotspots)
            if blocking == "save":
                buttons = []
                hotspots = []
                self._draw_saves_modal(surface, buttons, hotspots)
                self._input_rects = {}
                self._host_hitboxes = []
            else:
                buttons = []
                hotspots = []
                self._draw_blocked_overlay(surface, buttons, hotspots)
                self._input_rects = {}
                self._host_hitboxes = []
                self._visible_input_keys = []
        self.buttons = buttons
        self.hotspots = hotspots
        self._draw_tooltip(surface, buttons, hotspots)
