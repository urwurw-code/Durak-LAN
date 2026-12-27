"""Небольшой детерминированный бот, использующий только движок правил.

Бот не претендует на силу турнирного ИИ: он выбирает дешёвую карту для
атаки, бережёт козыри, охотно переводит ход и бьёт самой младшей подходящей
картой. Его достаточно для одиночной игры и для «прогонов» партий в тестах.
"""

from __future__ import annotations

from ..engine import (
    Action,
    Attack,
    Defend,
    Game,
    Pass,
    SwapTrump,
    Take,
    Transfer,
)

__all__ = ["SimpleBot"]


class SimpleBot:
    """Детерминированный бот для подкидного и переводного «Дурака»."""

    def __init__(self, name: str = "Бот") -> None:
        self.name = name

    # ------------------------------------------------------------------
    # Оценки карт
    # ------------------------------------------------------------------
    @staticmethod
    def _attack_key(action: Attack, *, trump_suit, table_empty: bool) -> tuple[int, int, int]:
        card = action.card
        is_trump = trump_suit is not None and card.suit == trump_suit
        # В атаку выгоднее класть младшие некозырные карты.
        return (1 if is_trump else 0, card.rank, card.suit.value)

    @staticmethod
    def _defend_cost(action: Defend, *, trump_suit) -> tuple[int, int, int, int]:
        card = action.card
        target = action.target
        if target is not None and trump_suit is not None and target.suit == trump_suit:
            # Козырь придётся крыть козырем — выбираем младший из возможных.
            cost = 40 + card.rank
        elif trump_suit is not None and card.suit == trump_suit:
            cost = 100 + card.rank
        else:
            cost = card.rank
        return (cost, card.rank, target.rank if target is not None else 0, 0)

    # ------------------------------------------------------------------
    # Основной выбор
    # ------------------------------------------------------------------
    def choose_action(self, game: Game, player: str) -> Action | None:
        """Возвращает допустимое действие для игрока или ``None``."""
        legal = game.legal_actions(player)
        if not legal:
            return None
        for action in legal:
            if isinstance(action, SwapTrump):
                return action

        hand = game.hand(player)
        trump = game.trump_suit

        attacks = [action for action in legal if isinstance(action, Attack)]
        pass_action = next((a for a in legal if isinstance(a, Pass)), None)
        if attacks:
            table_empty = not game.table
            best = min(
                attacks,
                key=lambda a: self._attack_key(a, trump_suit=trump, table_empty=table_empty),
            )
            best_is_trump = trump is not None and best.card.suit == trump
            # Не тратим козыри на подкидывание, если можно просто спастись пасом.
            if not table_empty and best_is_trump and pass_action is not None and len(hand) > 2:
                return pass_action
            return best
        if pass_action is not None:
            return pass_action

        defends = [action for action in legal if isinstance(action, Defend)]
        transfers = [action for action in legal if isinstance(action, Transfer)]
        take_action = next((a for a in legal if isinstance(a, Take)), None)

        if transfers:
            transfer = min(
                transfers,
                key=lambda a: (
                    1 if (trump is not None and a.card.suit == trump) else 0,
                    a.card.rank,
                ),
            )
            cheapest_defend = min(defends, key=lambda a: self._defend_cost(a, trump_suit=trump)) if defends else None
            if cheapest_defend is None:
                return transfer
            use_trump_to_defend = trump is not None and cheapest_defend.card.suit == trump
            # Перевод выгоден, если на столе несколько карт, если приходится
            # крыть козырем, или если переводимая карта некозырная.
            if len(game.table) >= 2 or use_trump_to_defend or (trump is None or transfer.card.suit != trump):
                return transfer

        if defends:
            return min(defends, key=lambda a: self._defend_cost(a, trump_suit=trump))
        if transfers:
            return transfers[0]
        if take_action is not None:
            return take_action
        return legal[0] if legal else None

    def __repr__(self) -> str:  # pragma: no cover - отладочное представление
        return f"SimpleBot(name={self.name!r})"
