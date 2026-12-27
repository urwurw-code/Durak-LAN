"""Проверки, составляющие правила «Дурака».

Модуль не хранит состояние: только чистые функции. Класс :class:`Game`
использует их для генерации допустимых действий и проверки ходов.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from .cards import Card, Suit
from .variants import RuleVariant

__all__ = [
    "beats",
    "can_defend",
    "table_limit",
    "table_ranks",
    "can_throw_in",
    "can_transfer",
]


def beats(card: Card, attack: Card, trump_suit: Suit | None) -> bool:
    """Побивает ли ``card`` атакующую карту ``attack``.

    Правила: старшая карта той же масти или козырь против некозырной.
    Козырь бьётся только старшим козырем; некозырная карта козырь не бьёт.
    Если козыря нет (например, колода 36 полностью раздана шестерым), карту
    можно побить только старшей картой той же масти.
    """
    if not isinstance(card, Card) or not isinstance(attack, Card):
        raise TypeError("beats() ожидает две карты Card.")
    if card.suit == attack.suit:
        return card.rank > attack.rank
    if trump_suit is not None and card.suit == trump_suit and attack.suit != trump_suit:
        return True
    return False


def can_defend(card: Card, attack: Card, trump_suit: Suit | None) -> bool:
    """Синоним :func:`beats` для защитного хода."""
    return beats(card, attack, trump_suit)


def table_limit(rules: RuleVariant, bout: int) -> int:
    """Лимит карт на столе для указанного кона."""
    return rules.table_limit(bout)


def table_ranks(attack_cards: Iterable[Card], defense_cards: Iterable[Card | None]) -> set[int]:
    """Достоинства всех карт на столе — и атак, и защит."""
    ranks = {card.rank for card in attack_cards}
    ranks.update(card.rank for card in defense_cards if card is not None)
    return ranks


def can_throw_in(
    card: Card,
    table_ranks_on_table: Iterable[int],
    table_size: int,
    unbeaten_count: int,
    defender_hand_size: int,
    limit: int,
) -> bool:
    """Можно ли подкинуть карту в текущем кону.

    Условия: достоинство уже есть на столе, лимит карт не достигнут и у
    защищающегося хватает карт, чтобы в принципе побить ещё одну атаку.
    """
    if table_size >= limit:
        return False
    if unbeaten_count >= defender_hand_size:
        return False
    return card.rank in set(table_ranks_on_table)


def can_transfer(
    card: Card,
    attack_cards: Sequence[Card],
    *,
    beaten_count: int,
    rules: RuleVariant,
    bout: int,
    target_exists: bool,
    table_size: int,
    target_hand_size: int,
) -> bool:
    """Проверяет перевод хода на следующего игрока.

    Перевод доступен только в переводном варианте, не в первом кону, пока
    ни одна карта не побита, когда все атаки одного достоинства и у
    следующего игрока есть карта того же достоинства. У нового защищающегося
    должно хватать карт на все атаки, включая переведённую, а лимит стола не
    должен быть превышен.
    """
    if not rules.transfer_enabled or bout <= 1 or not target_exists:
        return False
    if beaten_count != 0 or not attack_cards:
        return False
    faces = {attack.rank for attack in attack_cards}
    if len(faces) != 1 or card.rank not in faces:
        return False
    if table_size + 1 > rules.table_limit(bout):
        return False
    if table_size + 1 > target_hand_size:
        return False
    return True
