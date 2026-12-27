"""Игровой экран Durak LAN: стол, рука, действия, чат, журнал и анимации."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pygame

from ..config import MAX_CHAT_LENGTH
from ..engine import (
    Action,
    Attack,
    Card,
    Defend,
    GameError,
    Pass,
    SwapTrump,
    Take,
    Transfer,
    action_from_dict,
)
from ..engine.actions import ActionError
from .themes import draw_background
from .widgets import (
    ChatBox,
    TextInput,
    draw_card,
    draw_panel,
    draw_pill,
    draw_text,
    draw_tooltip,
    ease_out_cubic,
    fit_text,
    wrap_text,
)

if TYPE_CHECKING:  # pragma: no cover
    from .app import App

logger = logging.getLogger(__name__)

__all__ = ["GameScreen"]

_ACTION_CLASSES: dict[str, type[Action]] = {
    "attack": Attack,
    "defend": Defend,
    "take": Take,
    "transfer": Transfer,
    "pass": Pass,
    "swap": SwapTrump,
}


@dataclass(slots=True)
class _Flight:
    """Летящая карта: появление на столе или уход со стола."""

    kind: str  # "in" | "out"
    card: str
    start: tuple[float, float]
    end: tuple[float, float] | None
    t0: float
    duration: float
    w: int = 0
    h: int = 0


def _rect(x: float, y: float, w: float, h: float) -> pygame.Rect:
    return pygame.Rect(int(round(x)), int(round(y)), int(round(w)), int(round(h)))


class GameScreen:
    """Экран партии. Работает и с локальным движком, и с сетевыми state-словарями."""

    def __init__(
        self,
        app: "App",
        *,
        mode: str,
        you: str,
        local_game: Any = None,
    ) -> None:
        self.app = app
        self.mode = mode
        self.you = you
        self.local_game = local_game
        self.state: dict[str, Any] | None = None
        self.result: dict[str, Any] | None = None
        self.confirm_leave: bool = False

        self.journal: list[dict[str, Any]] = []
        self._last_event_seq: int = 0
        self._journal_scroll: int = 0
        self._journal_follow: bool = True
        self._journal_max_scroll: int = 0
        self._journal_panel_rect = pygame.Rect(0, 0, 0, 0)

        self.chat = ChatBox()
        self.chat_input = TextInput(
            "",
            "Сообщение…",
            max_length=MAX_CHAT_LENGTH,
            on_submit=self._submit_chat,
        )
        self.active_input: TextInput | None = None
        self._chat_input_rect: pygame.Rect | None = None
        self._chat_panel_rect = pygame.Rect(0, 0, 0, 0)
        self.tab: str = "chat"
        self.unread_chat: int = 0

        self._legal: list[Action] = []
        self.selected_card: str | None = None
        self.selected_target: str | None = None
        self.buttons: list[Any] = []

        self.flights: list[_Flight] = []
        self._last_slot_rects: dict[str, pygame.Rect] = {}
        self._last_hand_rects: dict[str, pygame.Rect] = {}
        self._hand_hit_rects: list[tuple[str, pygame.Rect]] = []
        self._last_player_chips: dict[str, pygame.Rect] = {}
        self._last_deck_rect = pygame.Rect(0, 0, 0, 0)
        self._last_hand_center: tuple[int, int] = (0, 0)
        self._last_table_rect = pygame.Rect(0, 0, 0, 0)

        self._bot_timer: float = 0.6
        self._mouse: tuple[int, int] = (0, 0)
        self._mouse_override: tuple[int, int] | None = None

    # ------------------------------------------------------------------
    # Входящие сетевые сообщения
    # ------------------------------------------------------------------
    def on_start_game(self, message: dict[str, Any]) -> None:
        """Вызывается при получении start_game от сервера."""
        your_id = message.get("your_id")
        if isinstance(your_id, str) and your_id:
            self.you = your_id

    def on_game_state(self, state: dict[str, Any], *, initial: bool = False) -> None:
        """Применяет новое безопасное состояние партии (из сети или движка)."""
        if not isinstance(state, dict) or not state.get("players"):
            return
        self._set_state(state, initial=initial or self.state is None)

    def on_chat(self, message: dict[str, Any]) -> None:
        """Добавляет сообщение чата в панель."""
        text = str(message.get("text") or "")
        if not text:
            return
        name = str(message.get("name") or "Игрок")
        system = bool(message.get("system"))
        own = (not system) and message.get("from") == self.you
        self.chat.add(
            name,
            text,
            system=system,
            own=own,
            timestamp=message.get("timestamp") if isinstance(message.get("timestamp"), str) else None,
        )
        if self.tab != "chat" and not own and not system:
            self.unread_chat += 1

    def on_game_over(self, result: dict[str, Any]) -> None:
        """Показывает итоговое окно (в том числе при обрыве связи)."""
        self.result = dict(result)
        self.confirm_leave = False
        self._blur_chat()

    def on_network_error(self, message: dict[str, Any]) -> None:
        """Сервер отклонил действие: уведомление уже показано через App.toast."""
        # Небольшая визуальная разблокировка: выбор сбрасывается, чтобы игрок
        # мог сразу выбрать другую карту.
        self.selected_target = None

    def on_player_left(self, message: dict[str, Any]) -> None:
        """Уведомление об уходе игрока уже показано; ждём game_over от сервера."""

    def on_theme_changed(self, theme: Any) -> None:
        """Тема применяется при следующей отрисовке."""

    # ------------------------------------------------------------------
    # Вспомогательные сеттеры и синхронизация
    # ------------------------------------------------------------------
    def _set_state(self, state: dict[str, Any], *, initial: bool = False) -> None:
        new_state = dict(state)
        now = time.monotonic()
        animations = bool(self.app.settings.animations)
        if not animations:
            self.flights.clear()

        if self.state is not None and not initial and animations:
            self._schedule_flights(new_state, now)

        # События: дописываем только те, что ещё не видели (по seq).
        events = new_state.get("events")
        if isinstance(events, list):
            known = self._last_event_seq
            for event in events:
                if not isinstance(event, dict):
                    continue
                seq = event.get("seq")
                if isinstance(seq, int) and not isinstance(seq, bool) and seq > known:
                    self.journal.append(event)
                    known = seq
            self._last_event_seq = max(self._last_event_seq, known)
            if len(self.journal) > 700:
                self.journal = self.journal[-700:]

        self.state = new_state
        legal: list[Action] = []
        for raw in new_state.get("legal_actions") or []:
            try:
                legal.append(action_from_dict(raw))
            except (ActionError, TypeError, ValueError):
                continue
        self._legal = legal
        hand = [str(code) for code in new_state.get("hand") or []]
        if self.selected_card not in hand:
            self.selected_card = None
            self.selected_target = None
        valid_targets = {
            str(slot.get("attack"))
            for slot in new_state.get("table") or []
            if isinstance(slot, dict) and not slot.get("defense")
        }
        if self.selected_target not in valid_targets:
            self.selected_target = None
        if initial:
            self.selected_card = None
            self.selected_target = None
            self._journal_follow = True

        if new_state.get("is_over") and self.result is None:
            result = new_state.get("result")
            if isinstance(result, dict):
                self.result = dict(result)
                self._blur_chat()
        if self.result is not None:
            self._blur_chat()

    def _schedule_flights(self, new_state: dict[str, Any], now: float) -> None:
        """Планирует перелёты карт по разнице старого и нового состояния."""
        old_state = self.state
        if old_state is None:
            return
        if not self._last_slot_rects and old_state.get("table"):
            # Первого кадра разметки ещё не было — не анимируем наугад.
            return
        old_codes: set[str] = set()
        for slot in old_state.get("table") or []:
            if isinstance(slot, dict):
                old_codes.add(str(slot.get("attack")))
                if slot.get("defense"):
                    old_codes.add(str(slot.get("defense")))
        new_codes: set[str] = set()
        for slot in new_state.get("table") or []:
            if isinstance(slot, dict):
                new_codes.add(str(slot.get("attack")))
                if slot.get("defense"):
                    new_codes.add(str(slot.get("defense")))
        added = new_codes - old_codes
        removed = old_codes - new_codes

        old_seq = self._last_event_seq
        new_events = [
            ev
            for ev in (new_state.get("events") or [])
            if isinstance(ev, dict) and isinstance(ev.get("seq"), int) and ev["seq"] > old_seq
        ]
        taken_by: dict[str, str] = {}
        for event in new_events:
            if event.get("type") == "take":
                data = event.get("data") or {}
                for code in data.get("cards") or []:
                    if isinstance(code, str) and event.get("player"):
                        taken_by[code] = str(event["player"])
        bout_closed = any(ev.get("type") == "bout_done" for ev in new_events)

        for code in added:
            actor: str | None = None
            for event in reversed(new_events):
                data = event.get("data") or {}
                if event.get("type") in ("attack", "defend", "transfer") and data.get("card") == code:
                    actor = str(event.get("player")) if event.get("player") else None
                    break
            if actor == self.you:
                rect = self._last_hand_rects.get(code)
                start = rect.center if rect is not None else self._last_hand_center
            elif actor:
                chip = self._last_player_chips.get(actor)
                start = (
                    chip.center if chip is not None else (self._last_table_rect.centerx, self._last_table_rect.top + 16)
                )
            else:
                start = self._last_deck_rect.center if self._last_deck_rect.w else self._last_table_rect.center
            self.flights.append(
                _Flight(
                    kind="in",
                    card=code,
                    start=(float(start[0]), float(start[1])),
                    end=None,
                    t0=now,
                    duration=0.30,
                )
            )
        for code in removed:
            rect = self._last_slot_rects.get(code)
            if rect is None:
                continue
            start = rect.center
            if code in taken_by:
                target = self._anchor_for_player(taken_by[code])
            elif bout_closed and self._last_deck_rect.w:
                target = self._last_deck_rect.center
            else:
                target = start
            self.flights.append(
                _Flight(
                    kind="out",
                    card=code,
                    start=(float(start[0]), float(start[1])),
                    end=(float(target[0]), float(target[1])),
                    t0=now,
                    duration=0.32,
                    w=rect.w,
                    h=rect.h,
                )
            )

    def _anchor_for_player(self, pid: str) -> tuple[int, int]:
        """Точка, к которой летят карты, уходящие игроку ``pid``."""
        if pid == self.you:
            if self._last_hand_center != (0, 0):
                return self._last_hand_center
        chip = self._last_player_chips.get(pid)
        if chip is not None:
            return chip.center
        if self._last_table_rect.w:
            return self._last_table_rect.center
        return (0, 0)

    def _sync_from_local(self, *, initial: bool = False) -> None:
        game = self.local_game
        if game is None:
            return
        try:
            state = game.game.view(game.human_id, event_limit=100_000)
        except GameError as exc:
            self.app.toast(f"Ошибка состояния партии: {exc}", "error")
            return
        self._set_state(state, initial=initial or self.state is None)

    # ------------------------------------------------------------------
    # Ввод чата
    # ------------------------------------------------------------------
    def _blur_chat(self) -> None:
        if self.chat_input is not None:
            self.chat_input.active = False
        if self.active_input is not None:
            try:
                pygame.key.stop_text_input()
            except Exception:  # noqa: BLE001
                pass
        self.active_input = None

    def _focus_chat(self) -> None:
        if self.mode != "network" or self.app.net_transport is None:
            return
        if self.result is not None or self.confirm_leave:
            return
        if self.tab != "chat":
            return
        self.active_input = self.chat_input
        self.chat_input.active = True
        try:
            pygame.key.start_text_input()
            rect = self._chat_input_rect or self.chat_input.rect
            if rect is not None and rect.w > 0:
                pygame.key.set_text_input_rect(rect)
        except Exception:  # noqa: BLE001
            pass

    def _submit_chat(self, text: str) -> None:
        message = text.strip()
        if not message:
            return
        if self.mode != "network":
            return
        ok = self.app.send_chat(message)
        if ok:
            self.chat_input.set_text("")

    # ------------------------------------------------------------------
    # Действия
    # ------------------------------------------------------------------
    def _add_button(
        self,
        surface: pygame.Surface,
        buttons: list[Any],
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
    ) -> Any:
        from .widgets import Button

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

    def _resolve_button_action(self, kind: str) -> Action | None:
        """Подбирает конкретное действие для кнопки с учётом выбранной карты/цели."""
        cls = _ACTION_CLASSES.get(kind)
        if cls is None:
            return None
        candidates = [a for a in self._legal if isinstance(a, cls)]
        if not candidates:
            return None
        if kind in ("take", "pass", "swap"):
            return candidates[0]
        if kind == "defend":
            if self.selected_card is not None:
                options = [
                    a
                    for a in candidates
                    if isinstance(a, Defend)
                    and a.card.code == self.selected_card
                    and (
                        self.selected_target is None or (a.target is not None and a.target.code == self.selected_target)
                    )
                ]
                return options[0] if options else None
            return candidates[0] if len(candidates) == 1 else None
        if kind in ("attack", "transfer"):
            if self.selected_card is not None:
                options = [a for a in candidates if getattr(a.card, "code", None) == self.selected_card]
                return options[0] if options else None
            return candidates[0] if len(candidates) == 1 else None
        return None

    def _perform(self, action: Action | None) -> None:
        if action is None or self.state is None:
            return
        if self.result is not None or self.confirm_leave:
            return
        self.selected_card = None
        self.selected_target = None
        if self.mode == "offline":
            if self.local_game is None:
                return
            try:
                self.local_game.apply_human(action)
            except GameError as exc:
                self.app.toast(str(exc), "error")
                return
            self._bot_timer = 0.45
            self._sync_from_local(initial=False)
            self.app.autosave_local()
        else:
            self.app.send_action(action)

    def _select_hand_card(self, code: str) -> None:
        if self.state is None or self.result is not None or self.confirm_leave:
            return
        if code not in [str(c) for c in self.state.get("hand") or []]:
            return
        if self.selected_card == code:
            self.selected_card = None
            self.selected_target = None
            return
        self.selected_card = code
        defend_options = [
            a for a in self._legal if isinstance(a, Defend) and a.card.code == code and a.target is not None
        ]
        if self.state.get("defender") == self.you and defend_options:
            allowed = {a.target.code for a in defend_options if a.target is not None}
            if self.selected_target not in allowed:
                self.selected_target = defend_options[0].target.code if defend_options[0].target else None
        elif self.state.get("defender") != self.you:
            self.selected_target = None

    def _select_table_target(self, attack_code: str) -> None:
        if self.state is None or self.result is not None or self.confirm_leave:
            return
        if self.state.get("phase") != "defense" or self.state.get("defender") != self.you:
            return
        target: str | None = None
        for slot in self.state.get("table") or []:
            if slot.get("attack") == attack_code and not slot.get("defense"):
                target = attack_code
                break
        if target is None:
            return
        if self.selected_target == target:
            self.selected_target = None
        else:
            self.selected_target = target

    def _on_action(self, action: str, data: Any = None) -> None:
        if action in ("attack", "defend", "take", "transfer", "pass", "swap"):
            self._perform(self._resolve_button_action(action))
            return
        if action == "tab_chat":
            self.tab = "chat"
            self.unread_chat = 0
            return
        if action == "tab_journal":
            self.tab = "journal"
            self._blur_chat()
            self._journal_follow = True
            return
        if action == "save":
            self.app.save_local_manual()
            return
        if action == "leave_offline":
            self.app.autosave_local()
            self.app.leave_room()
            return
        if action == "leave":
            if self.mode == "offline":
                self.app.autosave_local()
                self.app.leave_room()
            else:
                self.confirm_leave = True
                self._blur_chat()
            return
        if action == "cancel_leave":
            self.confirm_leave = False
            return
        if action == "confirm_leave":
            self.confirm_leave = False
            self.app.leave_room()
            return
        if action == "back_to_lobby":
            self.app.back_to_lobby()
            return
        if action == "close_room":
            self.app.leave_room()
            return
        if action == "leave_room":
            self.app.leave_room()
            return
        if action == "play_again":
            self.app.restart_offline()
            return

    # ------------------------------------------------------------------
    # События
    # ------------------------------------------------------------------
    def _dispatch_button(self, pos: tuple[int, int]) -> bool:
        for button in reversed(self.buttons):
            if button.enabled and button.hit(pos):
                self._on_action(button.action, button.data)
                return True
        return False

    def handle_event(self, event: pygame.event.Event) -> None:
        """Обрабатывает мышь, клавиатуру и ввод текста на игровом экране."""
        if event.type == pygame.MOUSEWHEEL:
            self._handle_wheel(event)
            return
        overlay = self.result is not None or self.confirm_leave
        if event.type == pygame.TEXTINPUT:
            if self.active_input is not None and not overlay:
                self.active_input.handle_event(event)
            return
        if event.type == pygame.KEYDOWN:
            if self.active_input is not None:
                if event.key in (pygame.K_ESCAPE, pygame.K_TAB):
                    self._blur_chat()
                    return
                self.active_input.handle_event(event)
                return
            if overlay:
                if event.key == pygame.K_ESCAPE and self.confirm_leave:
                    self.confirm_leave = False
                return
            if event.key == pygame.K_ESCAPE:
                self.selected_card = None
                self.selected_target = None
                return
            return
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            pos = event.pos
            if self._chat_input_rect is not None and self.tab == "chat" and self.mode == "network":
                if self._chat_input_rect.collidepoint(pos):
                    self._focus_chat()
                    return
            if self._dispatch_button(pos):
                return
            if overlay:
                return
            self._blur_chat()
            if self.state is None:
                return
            # Клик по руке (верхняя карта — правее; выбранная рисуется последней).
            for code, rect in reversed(self._hand_hit_rects):
                if rect.collidepoint(pos):
                    self._select_hand_card(code)
                    return
            # Клик по непобитой атаке на столе — выбор цели защиты.
            for code, rect in self._last_slot_rects.items():
                if not rect.collidepoint(pos):
                    continue
                for slot in self.state.get("table") or []:
                    if slot.get("attack") == code and not slot.get("defense"):
                        self._select_table_target(code)
                        return
                if slot_attack := next(
                    (s.get("attack") for s in self.state.get("table") or [] if s.get("defense") == code),
                    None,
                ):
                    # Клик по защитной карте выбирает атаку, которую она покрывает.
                    self._select_table_target(str(slot_attack))
                    return

    def _handle_wheel(self, event: pygame.event.Event) -> None:
        if self.result is not None or self.confirm_leave:
            return
        if self.tab == "chat":
            try:
                widget = self.chat_input if self.mode == "network" else None
                self.chat.handle_wheel(event, self._chat_panel_rect, input_widget=widget)
            except Exception:  # noqa: BLE001
                logger.debug("Ошибка прокрутки чата", exc_info=True)
            return
        if self.tab == "journal" and self._journal_panel_rect.collidepoint(self._mouse):
            self._journal_scroll = max(0, min(self._journal_max_scroll, self._journal_scroll - int(event.y) * 48))
            self._journal_follow = self._journal_scroll >= self._journal_max_scroll

    def update(self, dt: float) -> None:
        """Продвигает ходы ботов в одиночной партии; сеть опрашивает App."""
        if self.mode != "offline" or self.local_game is None:
            return
        if self.result is not None or self.confirm_leave:
            return
        try:
            pending = self.local_game.next_bot_action()
        except GameError as exc:
            self.app.toast(str(exc), "error")
            return
        if pending is None:
            self._bot_timer = 0.0
            return
        self._bot_timer -= dt
        if self._bot_timer > 0:
            return
        try:
            produced = self.local_game.step_bot()
        except GameError as exc:
            self.app.toast(str(exc), "error")
            self._bot_timer = 1.0
            return
        if produced is None:
            self._bot_timer = 0.2
            return
        self._bot_timer = 0.58
        self._sync_from_local(initial=False)
        self.app.autosave_local()

    # ------------------------------------------------------------------
    # Разметка
    # ------------------------------------------------------------------
    def _compute_layout(self, surface: pygame.Surface) -> dict[str, pygame.Rect]:
        width, height = surface.get_size()
        margin = 16
        topbar = pygame.Rect(margin, 12, width - 2 * margin, 52)
        content_top = topbar.bottom + 10
        content_bottom = height - 14
        sidebar_w = max(292, min(332, int(width * 0.27)))
        main_w = width - 2 * margin - sidebar_w - 12
        sidebar = pygame.Rect(margin + main_w + 12, content_top, sidebar_w, content_bottom - content_top)
        hand_h = min(132, max(104, int(height * 0.175)))
        actions_h = 44
        actions_y = content_bottom - actions_h
        hint_h = 24
        hint_y = actions_y - 4 - hint_h
        hand_bottom = hint_y - 4
        hand_top = hand_bottom - hand_h
        opponents_h = 50
        table_top = content_top + opponents_h + 8
        table_bottom = hand_top - 8
        main_x = margin
        return {
            "topbar": topbar,
            "opponents": pygame.Rect(main_x, content_top, main_w, opponents_h),
            "table": pygame.Rect(main_x, table_top, main_w, max(180, table_bottom - table_top)),
            "hand": pygame.Rect(main_x, hand_top, main_w, hand_h),
            "hint": pygame.Rect(main_x, hint_y, main_w, hint_h),
            "actions": pygame.Rect(main_x, actions_y, main_w, actions_h),
            "sidebar": sidebar,
        }

    # ------------------------------------------------------------------
    # Отрисовка: шапка
    # ------------------------------------------------------------------
    def _name(self, pid: Any) -> str:
        if self.state is None:
            return "—"
        for player in self.state.get("players") or []:
            if player.get("id") == pid:
                return str(player.get("name") or pid or "—")
        return "—"

    def _status_texts(self) -> tuple[str, str]:
        state = self.state
        if state is None:
            return "Получаем раздачу…", "Соединение со столом"
        bout = state.get("bout", 1)
        deck = state.get("deck_count", 0)
        discard = state.get("discard_count", 0)
        subtitle = f"Кон {bout} · Колода {deck} · В бито {discard}"
        if state.get("is_over"):
            return "Партия окончена", subtitle
        phase = state.get("phase")
        turn = state.get("turn")
        defender = state.get("defender")
        attacker = state.get("attacker")
        table = state.get("table") or []
        if state.get("you_finished"):
            return "Вы вышли из игры — наблюдайте", subtitle
        if phase == "attack":
            if turn == self.you:
                if not table:
                    return "Ваш ход — атакуйте", subtitle
                return "Ваш ход — подкиньте карту или пасуйте", subtitle
            name = self._name(turn)
            if turn == attacker and not table:
                return f"Ходит {name}: атака", subtitle
            return f"Ходит {name}: подкидывание", subtitle
        if phase == "defense":
            if defender == self.you:
                return "Вы защищаетесь", subtitle
            return f"{self._name(defender)} отбивается", subtitle
        if phase == "finished":
            return "Партия окончена", subtitle
        return "Ожидание хода", subtitle

    def _role_for(self, player: dict[str, Any]) -> str:
        state = self.state or {}
        pid = player.get("id")
        if player.get("finished"):
            return "Вышел"
        if state.get("phase") == "defense":
            if pid == state.get("defender"):
                return "Защищается"
            if pid == state.get("attacker"):
                return "Атакует"
            return "Ждёт"
        if pid == state.get("thrower"):
            if pid == state.get("attacker") and not (state.get("table") or []):
                return "Атакует"
            return "Подкидывает"
        if pid == state.get("attacker"):
            return "Атакует"
        if pid == state.get("defender"):
            return "Защищается"
        return "Ждёт"

    def _draw_topbar(self, surface: pygame.Surface, layout: dict[str, pygame.Rect], buttons: list[Any]) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        bar = layout["topbar"]
        draw_panel(surface, bar, theme, radius=16, fill=theme.panel, border=theme.panel_border)
        brand = draw_text(
            surface, fonts, "ДУРАК", (bar.x + 16, bar.centery), 22, theme.text, bold=True, anchor="midleft"
        )
        draw_pill(
            surface,
            fonts,
            "LAN",
            (brand.right + 8, bar.centery),
            theme,
            fg=theme.accent_text,
            bg=theme.accent,
            size=12,
            pad_x=7,
            pad_y=3,
            anchor="midleft",
            bold=True,
        )
        # Правая группа кнопок.
        leave_w = 112
        leave_rect = pygame.Rect(bar.right - 12 - leave_w, bar.y + 9, leave_w, 34)
        save_rect: pygame.Rect | None = None
        if self.mode == "offline":
            save_rect = pygame.Rect(leave_rect.x - 8 - 112, bar.y + 9, 112, 34)
        self._add_button(
            surface,
            buttons,
            leave_rect,
            "В лобби" if self.mode == "offline" else "Покинуть",
            "leave_offline" if self.mode == "offline" else "leave",
            style="secondary",
            font_size=14,
            icon="exit",
            tooltip="Сохранить и выйти в лобби" if self.mode == "offline" else "Покинуть стол",
        )
        if save_rect is not None:
            self._add_button(
                surface,
                buttons,
                save_rect,
                "Сохранить",
                "save",
                style="ghost",
                font_size=14,
                icon="save",
                tooltip="Сохранить партию в файл (saves/)",
            )
        status_x = bar.x + 166
        status_right = (save_rect.x if save_rect is not None else leave_rect.x) - 12
        title, subtitle = self._status_texts()
        title_color = theme.accent if self.state is not None and not self.result else theme.text_muted
        if self.state is not None and self.result is None and self.state.get("turn") == self.you:
            title_color = theme.accent
        elif self.state is not None and self.result is None:
            title_color = theme.text
        draw_text(
            surface,
            fonts,
            fit_text(fonts, title, 17, max(80, status_right - status_x)),
            (status_x, bar.y + 15),
            17,
            title_color,
            bold=True,
        )
        draw_text(
            surface,
            fonts,
            fit_text(fonts, subtitle, 12, max(80, status_right - status_x)),
            (status_x, bar.y + 36),
            12,
            theme.text_faint,
        )

    def _draw_opponents(self, surface: pygame.Surface, rect: pygame.Rect) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        self._last_player_chips = {}
        if self.state is None:
            return
        players = [p for p in self.state.get("players") or [] if p.get("id") != self.you]
        if not players:
            return
        gap = 8
        count = len(players)
        chip_w = min(260, (rect.w - gap * (count - 1)) // count)
        total = chip_w * count + gap * (count - 1)
        start_x = rect.x + max(0, (rect.w - total) // 2)
        turn = self.state.get("turn")
        phase = self.state.get("phase")
        for index, player in enumerate(players):
            chip = pygame.Rect(start_x + index * (chip_w + gap), rect.y, chip_w, rect.h)
            pid = str(player.get("id"))
            self._last_player_chips[pid] = chip
            is_current = pid == turn and phase != "finished"
            finished = bool(player.get("finished"))
            fill = theme.panel_alt if is_current else theme.panel
            border = theme.accent if is_current else theme.panel_border
            draw_panel(
                surface,
                chip,
                theme,
                radius=13,
                fill=fill,
                border=border,
                border_width=2 if is_current else 1,
                shadow=False,
            )
            name_color = theme.text_faint if finished else (theme.text if is_current else theme.text_muted)
            role = self._role_for(player)
            active_roles = {"Атакует", "Защищается", "Подкидывает"}
            role_color = theme.accent if role in active_roles else theme.text_faint
            if finished:
                role_color = theme.text_faint
            cards = int(player.get("cards", 0))
            draw_pill(
                surface,
                fonts,
                f"{cards}",
                (chip.right - 9, chip.y + 16),
                theme,
                fg=theme.accent_text if is_current else theme.text,
                bg=theme.accent if is_current else theme.chip_bg,
                border=None if is_current else theme.chip_border,
                size=12,
                pad_x=7,
                pad_y=3,
                anchor="midright",
                bold=True,
            )
            name = str(player.get("name") or "Игрок")
            draw_text(
                surface,
                fonts,
                fit_text(fonts, name, 14, chip_w - 54),
                (chip.x + 10, chip.y + 7),
                14,
                name_color,
                bold=True,
            )
            draw_text(
                surface,
                fonts,
                fit_text(fonts, role, 12, chip_w - 20),
                (chip.x + 10, chip.y + 27),
                12,
                role_color,
            )

    # ------------------------------------------------------------------
    # Отрисовка: стол
    # ------------------------------------------------------------------
    def _unbeaten_attack_codes(self) -> set[str]:
        if self.state is None:
            return set()
        return {
            str(slot.get("attack"))
            for slot in self.state.get("table") or []
            if isinstance(slot, dict) and not slot.get("defense")
        }

    def _selected_defend_targets(self) -> set[str]:
        targets: set[str] = set()
        if self.selected_card is None:
            return targets
        for action in self._legal:
            if isinstance(action, Defend) and action.card.code == self.selected_card and action.target is not None:
                targets.add(action.target.code)
        return targets

    def _draw_table(
        self,
        surface: pygame.Surface,
        table: pygame.Rect,
        buttons: list[Any],
        hidden_in: set[str],
        now: float,
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        self._last_table_rect = table
        self._last_slot_rects = {}
        state = self.state or {}
        table_slots = list(state.get("table") or [])
        bout = int(state.get("bout", 1))
        draw_panel(
            surface,
            table,
            theme,
            radius=26,
            fill=theme.table_felt,
            border=theme.table_edge,
            border_width=6,
            shadow=True,
        )
        pygame.draw.rect(surface, theme.table_line, table.inflate(-14, -14), width=1, border_radius=20)
        draw_pill(
            surface,
            fonts,
            f"КОН {bout}",
            (table.centerx, table.y + 10),
            theme,
            fg=theme.gold,
            bg=theme.table_felt_dark,
            border=theme.table_line,
            size=11,
            pad_x=10,
            pad_y=4,
            anchor="midtop",
            bold=True,
        )
        # Размер карт на столе зависит от высоты сукна.
        tc_h = int(max(92, min(122, table.h * 0.31)))
        tc_w = int(tc_h * 0.70)
        deck_x = table.x + 16
        content_y = table.y + 42
        self._last_deck_rect = pygame.Rect(deck_x, content_y + 20, tc_w, tc_h)
        deck_rect = self._last_deck_rect
        deck_count = int(state.get("deck_count", 0))
        # Колода.
        draw_text(surface, fonts, "КОЛОДА", (deck_x, content_y), 11, theme.gold, bold=True)
        if deck_count > 0:
            draw_card(surface, fonts, theme, deck_rect.move(5, 5), None, face_up=False, shadow=False)
            draw_card(surface, fonts, theme, deck_rect.move(2, 2), None, face_up=False, shadow=False)
            draw_card(surface, fonts, theme, deck_rect, None, face_up=False, shadow=True)
        else:
            empty = pygame.Surface(deck_rect.size, pygame.SRCALPHA)
            pygame.draw.rect(empty, (*theme.table_line, 150), empty.get_rect(), width=2, border_radius=9)
            surface.blit(empty, deck_rect.topleft)
            draw_text(surface, fonts, "пусто", deck_rect.center, 13, theme.table_line, anchor="center")
        draw_pill(
            surface,
            fonts,
            str(deck_count),
            (deck_rect.centerx, deck_rect.bottom - 2),
            theme,
            fg=theme.text,
            bg=theme.bg_deep,
            border=theme.gold,
            size=12,
            pad_x=8,
            pad_y=3,
            anchor="midtop",
            bold=True,
        )
        # Козырь.
        trump_label_y = deck_rect.bottom + 20
        draw_text(surface, fonts, "КОЗЫРЬ", (deck_x, trump_label_y), 11, theme.gold, bold=True)
        trump_suit = state.get("trump_suit")
        trump_card = state.get("trump")
        if trump_suit and trump_card:
            th = int(tc_h * 0.74)
            tw = int(th * 0.70)
            trump_rect = pygame.Rect(deck_x, trump_label_y + 18, tw, th)
            try:
                draw_card(surface, fonts, theme, trump_rect, str(trump_card), face_up=True, shadow=True)
            except Exception:  # noqa: BLE001
                draw_text(surface, fonts, "?", trump_rect.center, 20, theme.gold, anchor="center")
            caption = "в колоде" if deck_count > 0 else "вышел"
            draw_text(surface, fonts, caption, (deck_x, trump_rect.bottom + 4), 11, theme.table_line)
        else:
            # Козырей нет (6 игроков, колода 36): показываем символ без масти.
            none_rect = pygame.Rect(deck_x, trump_label_y + 22, tc_w, int(tc_h * 0.55))
            draw_panel(
                surface, none_rect, theme, radius=10, fill=theme.table_felt_dark, border=theme.table_line, shadow=False
            )
            draw_text(surface, fonts, "—", none_rect.center, 22, theme.gold, anchor="center", bold=True)
            draw_text(surface, fonts, "без козырей", (deck_x, none_rect.bottom + 4), 11, theme.table_line)

        center_x = table.x + tc_w + 46
        center_w = table.right - 16 - center_x
        available_top = table.y + 42
        available_bottom = table.bottom - 12
        defender_is_you = state.get("defender") == self.you and state.get("phase") == "defense"
        selected_targets = self._selected_defend_targets()
        pulse = 0.5 + 0.5 * math.sin(now * 5.0)

        if not table_slots:
            # Пустые места под карты — едва заметные контуры.
            slot_w = tc_w
            slot_h = tc_h
            per_row = 6
            cell_w = min(slot_w + 14, max(1, center_w // per_row))
            layer = pygame.Surface((center_w, table.h), pygame.SRCALPHA)
            for index in range(per_row):
                column = index * cell_w
                if column + slot_w > center_w:
                    break
                rect = pygame.Rect(
                    column, max(0, (available_bottom - available_top - slot_h) // 2 + 10), slot_w, slot_h
                )
                pygame.draw.rect(layer, (*theme.table_line, 64), rect, width=2, border_radius=10)
            surface.blit(layer, (center_x, table.y))
            msg_title = "Стол пуст"
            if state.get("you_finished"):
                msg_sub = "Вы вышли из игры"
            elif state.get("turn") == self.you and state.get("phase") == "attack":
                msg_sub = "Выберите карту в руке и нажмите «Атаковать»"
            elif state.get("phase") == "attack":
                msg_sub = f"Ходит {self._name(state.get('turn'))} — ожидайте своей очереди"
            else:
                msg_sub = "Ожидание хода"
            text_w = min(
                center_w - 16, max(fonts.measure(msg_title, 22, bold=True)[0], fonts.measure(msg_sub, 13)[0]) + 34
            )
            panel = pygame.Rect(0, 0, text_w, 64)
            panel.center = (center_x + center_w // 2, (available_top + available_bottom) // 2)
            draw_panel(
                surface, panel, theme, radius=16, fill=theme.table_felt_dark, border=theme.table_line, shadow=False
            )
            draw_text(
                surface,
                fonts,
                fit_text(fonts, msg_title, 20, panel.w - 24),
                (panel.centerx, panel.y + 12),
                20,
                theme.glow,
                bold=True,
                anchor="midtop",
            )
            draw_text(
                surface,
                fonts,
                fit_text(fonts, msg_sub, 13, panel.w - 24),
                (panel.centerx, panel.y + 38),
                13,
                theme.table_line,
                anchor="midtop",
            )
            return

        count = len(table_slots)
        per_row = 6 if count > 6 else count
        rows = (count + per_row - 1) // per_row
        cell_w = max(1, min(tc_w + 36, center_w // per_row))
        cell_h = tc_h + 20
        grid_w = per_row * cell_w
        grid_x = center_x + max(0, (center_w - grid_w) // 2)
        available_h = available_bottom - available_top
        grid_y = available_top + max(0, (available_h - rows * cell_h) // 2) + 4

        for index, slot in enumerate(table_slots):
            if not isinstance(slot, dict):
                continue
            row = index // per_row
            col = index % per_row
            attack_code = str(slot.get("attack"))
            defense_raw = slot.get("defense")
            defense_code = str(defense_raw) if defense_raw else None
            attack_rect = pygame.Rect(grid_x + col * cell_w, grid_y + row * cell_h, tc_w, tc_h)
            dx = max(4, min(34, cell_w - tc_w - 2))
            defense_rect = attack_rect.move(dx, 12)
            self._last_slot_rects[attack_code] = attack_rect
            if defense_code:
                self._last_slot_rects[defense_code] = defense_rect
            try:
                attack_card = Card.from_code(attack_code)
            except ValueError:
                continue
            beatable = bool(defender_is_you and defense_code is None and attack_code in selected_targets)
            is_target = self.selected_target == attack_code and defense_code is None
            if attack_code not in hidden_in:
                draw_card(
                    surface,
                    fonts,
                    theme,
                    attack_rect,
                    attack_card,
                    face_up=True,
                    selected=is_target,
                    highlighted=beatable and self.selected_card is not None,
                    shadow=True,
                )
            else:
                hint_layer = pygame.Surface(attack_rect.size, pygame.SRCALPHA)
                pygame.draw.rect(hint_layer, (*theme.table_line, 90), hint_layer.get_rect(), width=2, border_radius=10)
                surface.blit(hint_layer, attack_rect.topleft)
            if defense_code:
                try:
                    defense_card = Card.from_code(defense_code)
                except ValueError:
                    defense_card = None
                if defense_card is not None and defense_code not in hidden_in:
                    draw_card(
                        surface,
                        fonts,
                        theme,
                        defense_rect,
                        defense_card,
                        face_up=True,
                        shadow=True,
                    )
                    badge = (defense_rect.right - 3, defense_rect.top + 10)
                    pygame.draw.circle(surface, theme.success, badge, 9)
                    draw_text(surface, fonts, "✓", badge, 11, theme.accent_text, anchor="center", bold=True)
            # Подсветка целей защиты.
            if defender_is_you and defense_code is None:
                if is_target:
                    glow_rect = attack_rect.inflate(8, 8)
                    pygame.draw.rect(
                        surface,
                        theme.accent,
                        glow_rect,
                        width=3,
                        border_radius=12,
                    )
                elif self.selected_card is not None:
                    if beatable:
                        width = 2 + (1 if pulse > 0.5 else 0)
                        pygame.draw.rect(surface, theme.glow, attack_rect.inflate(5, 5), width=width, border_radius=11)
                elif selected_targets:
                    pygame.draw.rect(surface, theme.table_line, attack_rect.inflate(4, 4), width=2, border_radius=10)

    # ------------------------------------------------------------------
    # Отрисовка: рука и полоса действий
    # ------------------------------------------------------------------
    def _hand_legal_codes(self) -> set[str]:
        legal: set[str] = set()
        for action in self._legal:
            card = getattr(action, "card", None)
            if isinstance(action, (Attack, Defend, Transfer)) and card is not None:
                legal.add(card.code)
        return legal

    def _draw_hand(self, surface: pygame.Surface, hand_area: pygame.Rect) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        self._last_hand_rects = {}
        self._hand_hit_rects = []
        self._last_hand_center = hand_area.center
        if self.state is None:
            return
        hand = [str(code) for code in self.state.get("hand") or []]
        if not hand:
            msg = "Вы вышли из игры" if self.state.get("you_finished") else "У вас нет карт"
            draw_text(surface, fonts, msg, hand_area.center, 18, theme.text_faint, anchor="center")
            return
        count = len(hand)
        card_h = hand_area.h - 14
        card_w = int(card_h * 0.70)
        base_y = hand_area.y + 14
        usable = hand_area.w - 8
        if count == 1:
            x_positions = [hand_area.x + (hand_area.w - card_w) / 2]
            step = 0.0
        else:
            avail_step = (usable - card_w) / (count - 1)
            if avail_step >= card_w * 0.82:
                step = min(card_w + 6, avail_step)
            else:
                step = avail_step
            total = card_w + step * (count - 1)
            start = hand_area.x + max(4, (hand_area.w - total) / 2)
            x_positions = [start + i * step for i in range(count)]
        base_rects: dict[str, pygame.Rect] = {}
        for code, x in zip(hand, x_positions):
            base_rects[code] = _rect(x, base_y, card_w, card_h)
        # Наведение: верхняя карта под курсором (по базовым прямоугольникам).
        hover_code: str | None = None
        for code in reversed(hand):
            if base_rects[code].collidepoint(self._mouse):
                hover_code = code
                break
        legal_codes = self._hand_legal_codes()
        self._last_hand_rects = {code: rect.copy() for code, rect in base_rects.items()}

        def draw_one(code: str, lift: int, selected: bool, hovered: bool) -> None:
            rect = base_rects[code].move(0, -lift)
            try:
                card = Card.from_code(code)
            except ValueError:
                return
            draw_card(
                surface,
                fonts,
                theme,
                rect,
                card,
                face_up=True,
                selected=selected,
                hovered=hovered,
                shadow=True,
            )
            if code in legal_codes and not selected:
                dot = (rect.centerx, rect.top - 2)
                pygame.draw.circle(surface, theme.accent, dot, 4)
                pygame.draw.circle(surface, theme.accent_text, dot, 1)
            hit = rect.union(base_rects[code]) if lift else rect
            self._hand_hit_rects.append((code, hit))

        for code in hand:
            if code == self.selected_card or code == hover_code:
                continue
            draw_one(code, 0, False, False)
        if hover_code is not None and hover_code != self.selected_card:
            draw_one(hover_code, 7, False, True)
        if self.selected_card in base_rects:
            draw_one(self.selected_card, 14, True, True)

    def _draw_swap_button(self, surface: pygame.Surface, hint_rect: pygame.Rect, buttons: list[Any]) -> None:
        swap = next((a for a in self._legal if isinstance(a, SwapTrump)), None)
        if swap is None:
            return
        rect = pygame.Rect(hint_rect.right - 164, hint_rect.centery - 12, 164, 25)
        self._add_button(
            surface,
            buttons,
            rect,
            "Обменять козырь",
            "swap",
            style="gold",
            font_size=13,
            tooltip="Обменять младший козырь на козырную карту из колоды (до первого хода)",
        )

    def _hint_text(self) -> tuple[str, Any]:
        theme = self.app.theme
        state = self.state
        if state is None:
            return "Получаем раздачу…", theme.text_muted
        if state.get("is_over"):
            return "Партия окончена.", theme.text_muted
        if state.get("you_finished"):
            return "Вы вышли из игры — наблюдайте за оставшимися игроками.", theme.text_muted
        phase = state.get("phase")
        table = state.get("table") or []
        turn = state.get("turn")
        defender = state.get("defender")
        if phase == "attack" and turn == self.you:
            if self.selected_card is not None:
                action = self._resolve_button_action("attack")
                try:
                    card = Card.from_code(self.selected_card)
                    card_label = card.label
                except ValueError:
                    card_label = self.selected_card
                if action is not None:
                    verb = "Атаковать" if not table else "Подкинуть"
                    return f"Нажмите «{verb}», чтобы сыграть {card_label}.", theme.accent
                if table:
                    return (
                        f"Карту {card_label} сейчас нельзя подкинуть. Выберите другое достоинство или нажмите «Пас».",
                        theme.warning,
                    )
            if not table:
                return "Ваш ход. Выберите карту в руке и нажмите «Атаковать».", theme.text
            return "Выберите карту для подкидывания или нажмите «Пас».", theme.text
        if phase == "attack":
            return f"Ходит {self._name(turn)}. Ожидайте своей очереди.", theme.text_muted
        if phase == "defense" and defender == self.you:
            if self.selected_card is not None:
                try:
                    card = Card.from_code(self.selected_card)
                    card_label = card.label
                except ValueError:
                    card_label = self.selected_card
                if self.selected_target is not None:
                    action = self._resolve_button_action("defend")
                    try:
                        target_label = Card.from_code(self.selected_target).label
                    except ValueError:
                        target_label = self.selected_target
                    if action is not None:
                        return f"Нажмите «Побить», чтобы покрыть {target_label} картой {card_label}.", theme.accent
                    return (
                        f"Карта {card_label} не бьёт {target_label}. Выберите другую карту, другую цель или возьмите карты.",
                        theme.warning,
                    )
                return "Выберите атаку на столе или нажмите «Побить».", theme.text
            return "Вы защищаетесь. Выберите карту в руке или нажмите «Взять».", theme.text
        if phase == "defense":
            return f"{self._name(defender)} отбивается. Ожидайте своей очереди.", theme.text_muted
        return "Ожидание действия.", theme.text_muted

    def _draw_action_area(
        self,
        surface: pygame.Surface,
        layout: dict[str, pygame.Rect],
        buttons: list[Any],
    ) -> None:
        fonts = self.app.fonts
        hint_rect = layout["hint"]
        actions = layout["actions"]
        swap = next((a for a in self._legal if isinstance(a, SwapTrump)), None)
        hint_text, hint_color = self._hint_text()
        hint_w = hint_rect.w - (174 if swap is not None else 0)
        draw_text(
            surface,
            fonts,
            fit_text(fonts, hint_text, 14, max(80, hint_w)),
            (hint_rect.x + 2, hint_rect.centery),
            14,
            hint_color,
            anchor="midleft",
        )
        if swap is not None:
            self._draw_swap_button(surface, hint_rect, buttons)
        gap = 8
        count = 5
        button_w = (actions.w - gap * (count - 1)) // count
        table = (self.state or {}).get("table") or []
        defend_enabled = self._resolve_button_action("defend") is not None
        has_attack = any(isinstance(a, Attack) for a in self._legal)
        attack_label = "Атаковать" if not table else "Подкинуть"
        specs: list[tuple[str, str, str, str | None]] = [
            (
                "attack",
                attack_label,
                "primary" if has_attack else "secondary",
                "Положить выбранную карту в атаку или подкинуть её",
            ),
            (
                "defend",
                "Побить",
                "primary" if defend_enabled else "secondary",
                "Побить выбранную атаку выбранной картой",
            ),
            (
                "take",
                "Взять",
                "danger"
                if not defend_enabled
                and not self._resolve_button_action("transfer")
                and any(isinstance(a, Take) for a in self._legal)
                else "secondary",
                "Забрать все карты со стола",
            ),
            ("transfer", "Перевести", "secondary", "Перевести ход на следующего игрока (не в первом кону)"),
            ("pass", "Пас", "secondary", "Больше не подкидывать карты"),
        ]
        for index, (kind, label, style, tooltip) in enumerate(specs):
            action = self._resolve_button_action(kind)
            rect = pygame.Rect(actions.x + index * (button_w + gap), actions.y, button_w, actions.h)
            self._add_button(
                surface,
                buttons,
                rect,
                label,
                kind,
                style=style,
                enabled=action is not None,
                font_size=16,
                tooltip=tooltip,
            )

    # ------------------------------------------------------------------
    # Отрисовка: боковая панель, чат, журнал
    # ------------------------------------------------------------------
    def _draw_sidebar(
        self,
        surface: pygame.Surface,
        sidebar: pygame.Rect,
        buttons: list[Any],
    ) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        state = self.state or {}
        players = sorted(state.get("players") or [], key=lambda p: int(p.get("seat", 0)))
        draw_text(surface, fonts, "Игроки", (sidebar.x + 4, sidebar.y), 17, theme.text, bold=True)
        draw_text(
            surface,
            fonts,
            f"{len(players)} за столом",
            (sidebar.right - 4, sidebar.y + 12),
            12,
            theme.text_faint,
            anchor="midright",
        )
        y = sidebar.y + 27
        row_h = 29
        turn = state.get("turn")
        phase = state.get("phase")
        for index, player in enumerate(players):
            row = pygame.Rect(sidebar.x, y, sidebar.w, row_h - 2)
            pid = str(player.get("id"))
            is_you = pid == self.you
            is_turn = pid == turn and phase != "finished" and not player.get("finished")
            if is_you or is_turn:
                fill = theme.panel_alt if is_you else theme.chip_bg
                draw_panel(
                    surface,
                    row,
                    theme,
                    radius=9,
                    fill=fill,
                    border=theme.accent if is_turn else theme.panel_border,
                    border_width=2 if is_turn else 1,
                    shadow=False,
                )
                if is_turn:
                    pygame.draw.rect(
                        surface, theme.accent, pygame.Rect(row.x + 1, row.y + 5, 3, row.h - 10), border_radius=2
                    )
            seat_center = (row.x + 15, row.centery)
            pygame.draw.circle(surface, theme.accent if is_turn else theme.chip_bg, seat_center, 10)
            draw_text(
                surface,
                fonts,
                str(int(player.get("seat", index)) + 1),
                seat_center,
                11,
                theme.accent_text if is_turn else theme.text_muted,
                anchor="center",
                bold=True,
            )
            cards = int(player.get("cards", 0))
            badge_rect = pygame.Rect(row.right - 38, row.centery - 10, 34, 20)
            draw_panel(
                surface,
                badge_rect,
                theme,
                radius=7,
                fill=theme.bg_deep,
                border=theme.panel_border,
                shadow=False,
            )
            draw_text(surface, fonts, str(cards), badge_rect.center, 12, theme.text, anchor="center", bold=True)
            name = str(player.get("name") or "Игрок")
            if player.get("finished"):
                name += " · вышел"
            elif is_you:
                name += " · вы"
            name_color = theme.text_faint if player.get("finished") else (theme.text if is_you else theme.text_muted)
            draw_text(
                surface,
                fonts,
                fit_text(fonts, name, 14, row.w - 62 - 44),
                (row.x + 32, row.centery),
                14,
                name_color,
                bold=is_you,
                anchor="midleft",
            )
            y += row_h
        tabs_y = y + 8
        gap = 6
        tab_w = (sidebar.w - gap) // 2
        tab_h = 32
        chat_label = "Чат" + (f" • {self.unread_chat}" if self.unread_chat else "")
        self._add_button(
            surface,
            buttons,
            pygame.Rect(sidebar.x, tabs_y, tab_w, tab_h),
            chat_label,
            "tab_chat",
            style="tab",
            selected=self.tab == "chat",
            font_size=14,
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(sidebar.x + tab_w + gap, tabs_y, tab_w, tab_h),
            "Журнал",
            "tab_journal",
            style="tab",
            selected=self.tab == "journal",
            font_size=14,
        )
        panel_y = tabs_y + tab_h + 8
        panel = pygame.Rect(sidebar.x, panel_y, sidebar.w, max(110, sidebar.bottom - panel_y))
        if self.tab == "chat":
            self._draw_chat_panel(surface, panel)
        else:
            self._chat_input_rect = None
            self._draw_journal_panel(surface, panel)

    def _draw_chat_panel(self, surface: pygame.Surface, panel: pygame.Rect) -> None:
        self._chat_panel_rect = panel
        network = self.mode == "network"
        self.chat_input.active = self.active_input is self.chat_input
        widget = self.chat_input if network else None
        hint = None if network else "Чат доступен в сетевой партии."
        try:
            input_rect = self.chat.draw(
                surface,
                self.app.theme,
                self.app.fonts,
                panel,
                title="Чат",
                input_widget=widget,
                hint=hint,
                empty_text="Сообщений пока нет. Напишите первым!",
                font_size=14,
            )
        except Exception:  # noqa: BLE001 - интерфейс не должен падать из-за чата
            logger.exception("Ошибка отрисовки чата")
            input_rect = None
        if network and input_rect is not None:
            self._chat_input_rect = pygame.Rect(input_rect)
        else:
            self._chat_input_rect = None

    def _journal_lines(self, width: int) -> list[tuple[str, Any]]:
        theme = self.app.theme
        fonts = self.app.fonts
        colors = {
            "attack": theme.text,
            "defend": theme.text,
            "take": theme.warning,
            "transfer": theme.accent,
            "swap_trump": theme.gold,
            "bout_done": theme.success,
            "draw": theme.text_faint,
            "pass": theme.text_faint,
            "finish": theme.text_muted,
            "game_over": theme.gold,
        }
        lines: list[tuple[str, Any]] = []
        for event in self.journal:
            message = str(event.get("message") or "")
            if not message:
                continue
            color = colors.get(str(event.get("type")), theme.text_muted)
            wrapped = wrap_text("• " + message, fonts, 14, max(60, width))
            for line in wrapped:
                lines.append((line, color))
        return lines

    def _draw_journal_panel(self, surface: pygame.Surface, panel: pygame.Rect) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        draw_panel(surface, panel, theme, radius=18, fill=theme.panel, border=theme.panel_border)
        draw_text(surface, fonts, "Журнал партии", (panel.x + 14, panel.y + 12), 16, theme.text, bold=True)
        draw_text(
            surface,
            fonts,
            f"{len(self.journal)} событий",
            (panel.right - 14, panel.y + 20),
            12,
            theme.text_faint,
            anchor="midright",
        )
        inner = pygame.Rect(panel.x + 12, panel.y + 40, panel.w - 28, panel.h - 52)
        self._journal_panel_rect = inner
        pygame.draw.line(surface, theme.panel_border, (panel.x + 14, panel.y + 36), (panel.right - 14, panel.y + 36))
        lines = self._journal_lines(inner.w - 10)
        line_h = 19
        content_h = len(lines) * line_h
        self._journal_max_scroll = max(0, content_h - inner.h)
        if self._journal_follow:
            self._journal_scroll = self._journal_max_scroll
        self._journal_scroll = max(0, min(self._journal_max_scroll, self._journal_scroll))
        if not lines:
            draw_text(
                surface,
                fonts,
                "Событий пока нет",
                (inner.centerx, inner.centery - 8),
                15,
                theme.text_faint,
                anchor="center",
            )
            draw_text(
                surface,
                fonts,
                "Здесь появятся ходы, взятия и итог партии.",
                (inner.centerx, inner.centery + 16),
                12,
                theme.text_faint,
                anchor="center",
            )
            return
        previous_clip = surface.get_clip()
        surface.set_clip(inner)
        first_index = self._journal_scroll // line_h
        for row, (line, color) in enumerate(lines[first_index:]):
            y = inner.y + row * line_h - (self._journal_scroll % line_h)
            if y > inner.bottom:
                break
            draw_text(surface, fonts, line, (inner.x, y), 14, color)
        surface.set_clip(previous_clip)
        if self._journal_max_scroll > 0:
            track = pygame.Rect(panel.right - 9, inner.y, 4, inner.h)
            self._draw_scrollbar(
                surface,
                track,
                self._journal_scroll / self._journal_max_scroll,
                inner.h / max(1, content_h),
            )

    def _draw_scrollbar(
        self, surface: pygame.Surface, track: pygame.Rect, fraction: float, visible_fraction: float
    ) -> None:
        theme = self.app.theme
        pygame.draw.rect(surface, theme.bg_deep, track, border_radius=track.w // 2)
        thumb_h = max(24, int(track.h * min(1.0, max(0.08, visible_fraction))))
        travel = max(0, track.h - thumb_h)
        thumb_y = track.y + int(travel * max(0.0, min(1.0, fraction)))
        pygame.draw.rect(
            surface, theme.scrollbar, pygame.Rect(track.x, thumb_y, track.w, thumb_h), border_radius=track.w // 2
        )

    # ------------------------------------------------------------------
    # Отрисовка: перелёты карт и итоговые окна
    # ------------------------------------------------------------------
    def _draw_flights(self, surface: pygame.Surface, now: float) -> None:
        if not self.flights:
            return
        theme = self.app.theme
        fonts = self.app.fonts
        for flight in self.flights:
            progress = (now - flight.t0) / max(0.01, flight.duration)
            if progress < 0 or progress >= 1:
                continue
            eased = ease_out_cubic(max(0.0, min(1.0, progress)))
            if flight.kind == "in":
                end_rect = self._last_slot_rects.get(flight.card)
                if end_rect is None:
                    continue
                end = end_rect.center
                w, h = end_rect.w, end_rect.h
            else:
                if flight.end is None:
                    continue
                end = flight.end
                w, h = flight.w, flight.h
            cx = flight.start[0] + (end[0] - flight.start[0]) * eased
            cy = flight.start[1] + (end[1] - flight.start[1]) * eased
            rect = _rect(cx - w / 2, cy - h / 2, w, h)
            try:
                draw_card(surface, fonts, theme, rect, flight.card, face_up=True, shadow=True)
            except Exception:  # noqa: BLE001
                continue

    def _draw_confirm_overlay(self, surface: pygame.Surface, buttons: list[Any]) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        width, height = surface.get_size()
        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
        overlay.fill((*theme.overlay, 190))
        surface.blit(overlay, (0, 0))
        panel = pygame.Rect(0, 0, min(560, width - 80), 255)
        panel.center = (width // 2, height // 2)
        draw_panel(surface, panel, theme, radius=22, fill=theme.panel, border=theme.danger, border_width=2)
        draw_text(
            surface,
            fonts,
            "Покинуть партию?",
            (panel.centerx, panel.y + 30),
            26,
            theme.text,
            bold=True,
            anchor="midtop",
        )
        if self.app.net_role == "host":
            text = "Стол будет закрыт для всех подключённых игроков. Партия не сохранится."
        else:
            text = "Партия будет прервана для всех участников. Вы вернётесь в лобби."
        lines = wrap_text(text, fonts, 15, panel.w - 72)
        for index, line in enumerate(lines):
            draw_text(
                surface, fonts, line, (panel.centerx, panel.y + 82 + index * 22), 15, theme.text_muted, anchor="midtop"
            )
        btn_w = 170
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.centerx - btn_w - 8, panel.bottom - 62, btn_w, 40),
            "Остаться",
            "cancel_leave",
            style="secondary",
            font_size=16,
            icon="check",
        )
        self._add_button(
            surface,
            buttons,
            pygame.Rect(panel.centerx + 8, panel.bottom - 62, btn_w, 40),
            "Покинуть",
            "confirm_leave",
            style="danger",
            font_size=16,
            icon="exit",
        )

    def _draw_result_overlay(self, surface: pygame.Surface, buttons: list[Any]) -> None:
        theme = self.app.theme
        fonts = self.app.fonts
        result = self.result or {}
        width, height = surface.get_size()
        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
        overlay.fill((*theme.overlay, 196))
        surface.blit(overlay, (0, 0))
        aborted = bool(result.get("aborted"))
        is_draw = bool(result.get("is_draw"))
        fool = result.get("fool")
        fool_name = result.get("fool_name") or self._name(fool)
        if aborted:
            title = "Партия прервана"
            title_color = theme.warning
            subtitle = str(result.get("message") or "Один из игроков отключился.")
        elif is_draw:
            title = "Ничья!"
            title_color = theme.accent
            subtitle = "Все игроки вышли без карт — дурака в этой партии нет."
        elif fool == self.you:
            title = "Вы — дурак!"
            title_color = theme.warning
            subtitle = "В этот раз удача не на вашей стороне. Сыграем ещё?"
        elif fool:
            title = f"Дурак — {fool_name}!"
            title_color = theme.gold
            subtitle = "Поздравляем! Вы вышли из игры раньше дурака."
        else:
            title = "Игра окончена"
            title_color = theme.accent
            subtitle = ""
        revealed = result.get("revealed_hands") or {}
        fool_cards: list[str] = []
        if fool and isinstance(revealed, dict):
            fool_cards = [str(c) for c in revealed.get(fool, [])]
        players = result.get("players") or []

        panel_w = min(640, width - 70)
        sub_lines = wrap_text(subtitle, fonts, 16, panel_w - 80) if subtitle else []
        card_row_h = 124 if fool_cards else 0
        player_row_h = 27
        players_h = (len(players) * player_row_h + 16) if (players and not aborted) else 0
        panel_h = 58 + len(sub_lines) * 23 + 16 + card_row_h + players_h + 74
        panel_h = min(panel_h, height - 44)
        panel = pygame.Rect(0, 0, panel_w, panel_h)
        panel.center = (width // 2, height // 2)
        draw_panel(surface, panel, theme, radius=24, fill=theme.panel, border=title_color, border_width=2, shadow=True)
        cursor_y = panel.y + 24
        draw_text(
            surface,
            fonts,
            fit_text(fonts, title, 30, panel.w - 60),
            (panel.centerx, cursor_y),
            30,
            title_color,
            bold=True,
            anchor="midtop",
        )
        cursor_y += 46
        for line in sub_lines:
            draw_text(surface, fonts, line, (panel.centerx, cursor_y), 16, theme.text_muted, anchor="midtop")
            cursor_y += 23
        if fool_cards:
            cursor_y += 8
            label = f"Карты дурака ({len(fool_cards)}):"
            draw_text(surface, fonts, label, (panel.centerx, cursor_y), 13, theme.text_faint, anchor="midtop")
            cursor_y += 22
            show = fool_cards[:9]
            gap = 5
            avail = panel.w - 100
            card_h = min(88, max(50, (avail - gap * (len(show) - 1)) // max(1, len(show)) * 10 // 7))
            card_w = int(card_h * 0.70)
            if len(show) > 1:
                card_w = min(card_w, (avail - gap * (len(show) - 1)) // len(show))
                card_h = int(card_w / 0.70)
            total = len(show) * card_w + gap * (len(show) - 1)
            start_x = panel.centerx - total // 2
            for index, code in enumerate(show):
                try:
                    card = Card.from_code(code)
                    draw_card(
                        surface,
                        fonts,
                        theme,
                        pygame.Rect(start_x + index * (card_w + gap), cursor_y, card_w, card_h),
                        card,
                        face_up=True,
                    )
                except Exception:  # noqa: BLE001
                    continue
            if len(fool_cards) > len(show):
                draw_text(
                    surface,
                    fonts,
                    f"и ещё {len(fool_cards) - len(show)}",
                    (panel.centerx, cursor_y + card_h + 4),
                    12,
                    theme.text_faint,
                    anchor="midtop",
                )
            cursor_y += card_row_h
        if players and not aborted:
            cursor_y += 2
            for player in players:
                pid = player.get("id")
                name = str(player.get("name") or pid or "Игрок")
                cards_left = int(player.get("cards_left", 0))
                if pid == fool:
                    suffix, color = f"дурак · {cards_left} карт(ы)", theme.warning
                elif player.get("finished"):
                    suffix, color = "вышел из игры", theme.success
                else:
                    suffix, color = "в игре", theme.text_muted
                row = pygame.Rect(panel.x + 34, cursor_y, panel.w - 68, 24)
                name_text = fit_text(fonts, (name + (" (вы)" if pid == self.you else "")), 15, row.w - 170)
                draw_text(
                    surface,
                    fonts,
                    name_text,
                    (row.x, row.centery),
                    15,
                    theme.text,
                    bold=(pid == self.you),
                    anchor="midleft",
                )
                draw_text(surface, fonts, suffix, (row.right, row.centery), 13, color, anchor="midright")
                cursor_y += player_row_h
        # Кнопки.
        button_y = panel.bottom - 56
        button_h = 40
        if self.mode == "offline":
            specs = [
                ("В лобби", "leave_room", "secondary", 146, "exit"),
                ("Ещё партия", "play_again", "primary", 168, "play"),
            ]
        elif self.app.net_role == "host":
            specs = [
                ("Закрыть стол", "close_room", "secondary", 154, "exit"),
                ("В лобби", "back_to_lobby", "primary", 146, "play"),
            ]
        else:
            specs = [("Покинуть стол", "leave_room", "primary", 190, "exit")]
        total_w = sum(item[3] for item in specs) + 12 * (len(specs) - 1)
        x = panel.centerx - total_w // 2
        for label, action, style, button_w, icon in specs:
            self._add_button(
                surface,
                buttons,
                pygame.Rect(x, button_y, button_w, button_h),
                label,
                action,
                style=style,
                font_size=16,
                icon=icon,
            )
            x += button_w + 12

    # ------------------------------------------------------------------
    # Главная отрисовка
    # ------------------------------------------------------------------
    def _draw_tooltip(self, surface: pygame.Surface, buttons: list[Any]) -> None:
        for button in reversed(buttons):
            if button.rect.collidepoint(self._mouse) and button.tooltip:
                draw_tooltip(
                    surface,
                    self.app.fonts,
                    button.tooltip,
                    (self._mouse[0] + 16, self._mouse[1] + 20),
                    self.app.theme,
                    max_width=340,
                )
                return

    def draw(self, surface: pygame.Surface) -> None:
        """Полностью перерисовывает игровой экран."""
        self._mouse = self._mouse_override if self._mouse_override is not None else pygame.mouse.get_pos()
        theme = self.app.theme
        fonts = self.app.fonts
        now = time.monotonic()
        if self.flights:
            self.flights = [f for f in self.flights if now - f.t0 < f.duration]
        draw_background(surface, theme)
        layout = self._compute_layout(surface)
        if self.state is None:
            loading = pygame.Rect(0, 0, min(460, surface.get_width() - 80), 160)
            loading.center = (surface.get_width() // 2, surface.get_height() // 2)
            draw_panel(surface, loading, theme, radius=22, fill=theme.panel, border=theme.panel_border)
            draw_text(
                surface,
                fonts,
                "Получаем раздачу…",
                (loading.centerx, loading.y + 44),
                24,
                theme.text,
                bold=True,
                anchor="midtop",
            )
            draw_text(
                surface,
                fonts,
                "Соединение со столом установлено. Ждём состояние партии.",
                (loading.centerx, loading.y + 86),
                14,
                theme.text_muted,
                anchor="midtop",
            )
            self.buttons = []
            return
        buttons: list[Any] = []
        hidden_in = {flight.card for flight in self.flights if flight.kind == "in"}
        self._draw_topbar(surface, layout, buttons)
        self._draw_opponents(surface, layout["opponents"])
        self._draw_table(surface, layout["table"], buttons, hidden_in, now)
        self._draw_sidebar(surface, layout["sidebar"], buttons)
        self._draw_hand(surface, layout["hand"])
        self._draw_action_area(surface, layout, buttons)
        self._draw_flights(surface, now)
        if self.confirm_leave:
            buttons = []
            self._chat_input_rect = None
            self._draw_confirm_overlay(surface, buttons)
        elif self.result is not None:
            buttons = []
            self._chat_input_rect = None
            self._draw_result_overlay(surface, buttons)
        self.buttons = buttons
        self._draw_tooltip(surface, buttons)
