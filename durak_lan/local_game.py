"""Локальная партия «человек против ботов» поверх чистого движка.

Класс не импортирует Pygame и не знает об экране. Он управляет составом
игроков, выбором ходов ботов, снимками для сохранения и загрузки.
"""

from __future__ import annotations

from typing import Any, Mapping

from .ai.simple_bot import SimpleBot
from .config import normalize_player_name
from .engine import (
    Action,
    Game,
    GameError,
    GameEvent,
    InvalidStateError,
    RuleVariant,
    SwapTrump,
    action_from_dict,
)
from .storage import now_iso

__all__ = ["LocalGame", "HUMAN_ID", "SNAPSHOT_FORMAT", "SNAPSHOT_VERSION"]

HUMAN_ID = "you"
_BOT_PREFIX = "bot-"
SNAPSHOT_FORMAT = "durak_lan_local"
SNAPSHOT_VERSION = 1


class LocalGame:
    """Партия, в которой один человек играет против 1–5 простых ботов."""

    def __init__(
        self,
        rules: RuleVariant | None = None,
        human_name: str = "Игрок",
        opponents: int = 1,
        *,
        seed: int | None = None,
    ) -> None:
        if isinstance(opponents, bool) or not isinstance(opponents, int) or not 1 <= opponents <= 5:
            raise ValueError("Количество соперников-ботов должно быть от 1 до 5.")
        name = normalize_player_name(human_name)
        players = [HUMAN_ID] + [f"{_BOT_PREFIX}{i}" for i in range(1, opponents + 1)]
        names = {HUMAN_ID: name}
        for i in range(1, opponents + 1):
            names[f"{_BOT_PREFIX}{i}"] = f"Бот {i}"
        self.game = Game.new(
            rules if rules is not None else RuleVariant(),
            players,
            names,
            seed=seed,
        )
        self.human_id = HUMAN_ID
        self.opponents = opponents
        self._bots: dict[str, SimpleBot] = {pid: SimpleBot(names[pid]) for pid in players[1:]}

    # ------------------------------------------------------------------
    # Свойства
    # ------------------------------------------------------------------
    @property
    def human_name(self) -> str:
        return self.game.names[self.human_id]

    @property
    def is_over(self) -> bool:
        return self.game.is_over

    def view(self, *, event_limit: int = 80) -> dict[str, Any]:
        """Безопасное представление партии для человека (как для сети)."""
        return self.game.view(self.human_id, event_limit=event_limit)

    def legal_actions(self) -> tuple[Action, ...]:
        return self.game.legal_actions(self.human_id)

    # ------------------------------------------------------------------
    # Ходы
    # ------------------------------------------------------------------
    def apply_human(self, action: Action | Mapping[str, Any]) -> tuple[GameEvent, ...]:
        """Применяет ход человека; принимает Action или JSON-словарь."""
        if isinstance(action, Mapping):
            action = action_from_dict(action)
        if not isinstance(action, Action):
            raise InvalidStateError("Ход человека должен быть действием Action.")
        return self.game.apply(self.human_id, action)

    def next_bot_action(self) -> tuple[str, Action] | None:
        """Кто из ботов должен действовать и каким ходом (или ``None``)."""
        if self.game.is_over:
            return None
        # Обмен козыря — вне очереди и только до первого хода.
        for pid in self.game.players:
            if pid == self.human_id:
                continue
            for action in self.game.legal_actions(pid):
                if isinstance(action, SwapTrump):
                    return pid, action
        current = self.game.current_player
        if current is None or current == self.human_id:
            return None
        bot = self._bots.get(current)
        if bot is None:
            raise GameError(f"Для игрока {current!r} не найден бот.")
        action = bot.choose_action(self.game, current)
        if action is None:
            return None
        return current, action

    def step_bot(self) -> tuple[GameEvent, ...] | None:
        """Делает один ход бота. Возвращает события или ``None``, если ход не бота."""
        next_move = self.next_bot_action()
        if next_move is None:
            return None
        pid, action = next_move
        return self.game.apply(pid, action)

    def play_until_human(self, *, max_steps: int = 500) -> tuple[GameEvent, ...]:
        """Прокручивает ходы ботов, пока не потребуется ход человека или не конец.

        Удобно для тестов и консольных сценариев; интерфейс вызывает
        :meth:`step_bot` по таймеру, чтобы успевать анимировать ходы.
        """
        events: list[GameEvent] = []
        for _ in range(max_steps):
            produced = self.step_bot()
            if produced is None:
                return tuple(events)
            events.extend(produced)
        raise GameError("Боты не успели завершить серию ходов за отведённый лимит.")

    # ------------------------------------------------------------------
    # Сохранение и загрузка
    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Полный снимок локальной партии для файла сохранения."""
        return {
            "format": SNAPSHOT_FORMAT,
            "format_version": SNAPSHOT_VERSION,
            "saved_at": now_iso(),
            "human_id": self.human_id,
            "opponents": self.opponents,
            "game": self.game.to_dict(),
        }

    @classmethod
    def from_snapshot(cls, snapshot: Mapping[str, Any]) -> "LocalGame":
        """Восстанавливает партию из снимка :meth:`snapshot`.

        Все ошибки формата приводятся к :class:`InvalidStateError`.
        """
        if not isinstance(snapshot, Mapping):
            raise InvalidStateError("Снимок локальной партии должен быть объектом.")
        if snapshot.get("format") != SNAPSHOT_FORMAT:
            raise InvalidStateError("Это не сохранение локальной партии Durak LAN.")
        version = snapshot.get("format_version")
        if isinstance(version, bool) or version != SNAPSHOT_VERSION:
            raise InvalidStateError(f"Неподдерживаемая версия сохранения: {version!r}.")
        human_id = snapshot.get("human_id")
        if human_id != HUMAN_ID:
            raise InvalidStateError("В сохранении указан неизвестный идентификатор человека.")
        raw_game = snapshot.get("game")
        if not isinstance(raw_game, Mapping):
            raise InvalidStateError("В сохранении отсутствует состояние партии.")
        game = Game.from_dict(raw_game)
        if human_id not in game.players:
            raise InvalidStateError("Человек не найден среди игроков сохранённой партии.")
        opponents = snapshot.get("opponents", len(game.players) - 1)
        if (
            isinstance(opponents, bool)
            or not isinstance(opponents, int)
            or not 1 <= opponents <= 5
            or len(game.players) != opponents + 1
        ):
            raise InvalidStateError("Число соперников не согласовано с составом игроков.")
        result = object.__new__(cls)
        result.game = game
        result.human_id = HUMAN_ID
        result.opponents = opponents
        result._bots = {pid: SimpleBot(game.names[pid]) for pid in game.players if pid != HUMAN_ID}
        return result

    def __repr__(self) -> str:  # pragma: no cover - отладочное представление
        return f"LocalGame(human={self.human_name!r}, opponents={self.opponents}, game={self.game!r})"
