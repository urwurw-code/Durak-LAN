"""Типы действий игрока и их JSON-сериализация."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Mapping, TypeAlias

from .cards import Card

__all__ = [
    "ActionKind",
    "ActionError",
    "Action",
    "Attack",
    "Defend",
    "Transfer",
    "Take",
    "Pass",
    "SwapTrump",
    "AnyAction",
    "action_to_dict",
    "action_from_dict",
]


class ActionKind(str, Enum):
    """Типы ходов."""

    ATTACK = "attack"
    DEFEND = "defend"
    TRANSFER = "transfer"
    TAKE = "take"
    PASS = "pass"
    SWAP_TRUMP = "swap_trump"


class ActionError(ValueError):
    """Некорректное JSON-представление действия."""


@dataclass(frozen=True, slots=True)
class Action:
    """Базовый класс действия."""

    kind: ClassVar[ActionKind]

    def to_dict(self) -> dict[str, Any]:  # pragma: no cover - переопределяется
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Attack(Action):
    """Положить карту в атаку или подкинуть её."""

    card: Card
    kind: ClassVar[ActionKind] = ActionKind.ATTACK

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind.value, "card": self.card.code}


@dataclass(frozen=True, slots=True)
class Defend(Action):
    """Побить атакующую карту.

    ``target`` — атакующая карта, которую нужно побить. Если она не указана,
    движок выбирает первую подходящую непобитую атаку (слева направо).
    """

    card: Card
    target: Card | None = None
    kind: ClassVar[ActionKind] = ActionKind.DEFEND

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.kind.value, "card": self.card.code}
        if self.target is not None:
            data["target"] = self.target.code
        return data


@dataclass(frozen=True, slots=True)
class Transfer(Action):
    """Перевести все атаки на следующего игрока картой того же достоинства."""

    card: Card
    kind: ClassVar[ActionKind] = ActionKind.TRANSFER

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind.value, "card": self.card.code}


@dataclass(frozen=True, slots=True)
class Take(Action):
    """Забрать все карты со стола."""

    kind: ClassVar[ActionKind] = ActionKind.TAKE

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind.value}


@dataclass(frozen=True, slots=True)
class Pass(Action):
    """Пас: больше не подкидывать (завершает фазу подкидывания)."""

    kind: ClassVar[ActionKind] = ActionKind.PASS

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind.value}


@dataclass(frozen=True, slots=True)
class SwapTrump(Action):
    """Обменять младший козырь на козырную карту из колоды до первого хода."""

    kind: ClassVar[ActionKind] = ActionKind.SWAP_TRUMP

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.kind.value}


AnyAction: TypeAlias = Attack | Defend | Transfer | Take | Pass | SwapTrump


def action_to_dict(action: Action) -> dict[str, Any]:
    """Сериализует действие; проверяет, что передан известный тип."""
    if not isinstance(action, Action):
        raise ActionError("Ожидался объект Action.")
    return action.to_dict()


def _card_from_token(value: Any, field: str) -> Card:
    if not isinstance(value, str):
        raise ActionError(f"Поле {field} должно быть кодом карты (строкой).")
    try:
        return Card.from_code(value)
    except ValueError as exc:
        raise ActionError(str(exc)) from exc


def action_from_dict(data: Mapping[str, Any]) -> AnyAction:
    """Разбирает действие из JSON-словаря.

    Неизвестные поля игнорируются; отсутствие обязательных полей или
    неизвестный тип приводят к :class:`ActionError`.
    """
    if not isinstance(data, Mapping):
        raise ActionError("Действие должно быть JSON-объектом.")
    raw_type = data.get("type")
    try:
        kind = ActionKind(raw_type)
    except (ValueError, TypeError) as exc:
        raise ActionError(f"Неизвестный тип действия: {raw_type!r}.") from exc
    if kind is ActionKind.ATTACK:
        return Attack(card=_card_from_token(data.get("card"), "card"))
    if kind is ActionKind.DEFEND:
        card = _card_from_token(data.get("card"), "card")
        target_raw = data.get("target")
        target = None if target_raw is None else _card_from_token(target_raw, "target")
        return Defend(card=card, target=target)
    if kind is ActionKind.TRANSFER:
        return Transfer(card=_card_from_token(data.get("card"), "card"))
    if kind is ActionKind.TAKE:
        return Take()
    if kind is ActionKind.PASS:
        return Pass()
    if kind is ActionKind.SWAP_TRUMP:
        return SwapTrump()
    raise ActionError(f"Неподдерживаемый тип действия: {raw_type!r}.")
