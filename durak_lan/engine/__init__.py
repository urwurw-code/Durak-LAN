"""Чистый движок правил Durak LAN.

Пакет не зависит от Pygame и сетевых модулей: его можно использовать
в тестах, ботах и серверной части без графического окружения.
"""

from __future__ import annotations

from .actions import (
    Action,
    ActionError,
    Attack,
    Defend,
    Pass,
    SwapTrump,
    Take,
    Transfer,
    action_from_dict,
    action_to_dict,
)
from .cards import (
    RANKS_36,
    RANKS_52,
    SUITS,
    Card,
    Suit,
    build_deck,
    shuffle_deck,
)
from .game import (
    Game,
    GameError,
    GameEvent,
    IllegalActionError,
    InvalidStateError,
    Phase,
    TableSlot,
    UnknownPlayerError,
)
from .variants import DEFAULT_RULES, RuleVariant

__all__ = [
    "Action",
    "ActionError",
    "Attack",
    "Card",
    "DEFAULT_RULES",
    "Defend",
    "Game",
    "GameError",
    "GameEvent",
    "IllegalActionError",
    "InvalidStateError",
    "Pass",
    "Phase",
    "RANKS_36",
    "RANKS_52",
    "RuleVariant",
    "SUITS",
    "Suit",
    "SwapTrump",
    "TableSlot",
    "Take",
    "Transfer",
    "UnknownPlayerError",
    "action_from_dict",
    "action_to_dict",
    "build_deck",
    "shuffle_deck",
]
