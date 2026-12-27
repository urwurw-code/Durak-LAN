"""Карты, масти и формирование колоды.

Колода — неизменяемый кортеж карт, где верхняя карта (с которой берут)
находится в начале, а нижняя (козырная) — в конце. Коды карт компактны и
используются в JSON-протоколе: ``"6S"``, ``"10H"`` (или ``"TH"``), ``"AS"``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Sequence

__all__ = [
    "Card",
    "Suit",
    "SUITS",
    "RANKS_36",
    "RANKS_52",
    "DECK_SIZES",
    "SUIT_ORDER",
    "RANK_NAMES_RU",
    "RANK_SHORT_RU",
    "RANK_CODES",
    "build_deck",
    "shuffle_deck",
]


class Suit(str, Enum):
    """Масть игральной карты."""

    SPADES = "spades"
    CLUBS = "clubs"
    DIAMONDS = "diamonds"
    HEARTS = "hearts"

    @property
    def symbol(self) -> str:
        """Символ масти для интерфейса и журнала."""
        return _SUIT_SYMBOLS[self]

    @property
    def code(self) -> str:
        """Латинская буква масти в коде карты."""
        return _SUIT_CODES[self]

    @property
    def is_red(self) -> bool:
        """Красная ли масть (бубны, червы)."""
        return self in (Suit.DIAMONDS, Suit.HEARTS)

    @property
    def title_ru(self) -> str:
        """Название масти в именительном падеже."""
        return _SUIT_NAMES_RU[self]

    @classmethod
    def from_token(cls, token: str) -> "Suit":
        """Разбирает букву, английское или русское название масти."""
        normalized = token.strip().lower()
        for suit in cls:
            if normalized in {
                suit.code.lower(),
                suit.value.lower(),
                suit.title_ru.lower(),
            }:
                return suit
        raise ValueError(f"Неизвестная масть: {token!r}")


_SUIT_SYMBOLS: dict[Suit, str] = {
    Suit.SPADES: "♠",
    Suit.CLUBS: "♣",
    Suit.DIAMONDS: "♦",
    Suit.HEARTS: "♥",
}
_SUIT_CODES: dict[Suit, str] = {
    Suit.SPADES: "S",
    Suit.CLUBS: "C",
    Suit.DIAMONDS: "D",
    Suit.HEARTS: "H",
}
_SUIT_NAMES_RU: dict[Suit, str] = {
    Suit.SPADES: "пики",
    Suit.CLUBS: "трефы",
    Suit.DIAMONDS: "бубны",
    Suit.HEARTS: "червы",
}

SUITS: tuple[Suit, ...] = tuple(Suit)
SUIT_ORDER: dict[Suit, int] = {suit: index for index, suit in enumerate(SUITS)}
RANKS_36: tuple[int, ...] = tuple(range(6, 15))
RANKS_52: tuple[int, ...] = tuple(range(2, 15))
DECK_SIZES: tuple[int, ...] = (36, 52)

RANK_CODES: dict[int, str] = {
    2: "2",
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "T",
    11: "J",
    12: "Q",
    13: "K",
    14: "A",
}
RANK_NAMES_RU: dict[int, str] = {
    2: "двойка",
    3: "тройка",
    4: "четвёрка",
    5: "пятёрка",
    6: "шестёрка",
    7: "семёрка",
    8: "восьмёрка",
    9: "девятка",
    10: "десятка",
    11: "валет",
    12: "дама",
    13: "король",
    14: "туз",
}
RANK_SHORT_RU: dict[int, str] = {
    2: "2",
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "10",
    11: "В",
    12: "Д",
    13: "К",
    14: "Т",
}
_RANK_TOKENS: dict[str, int] = {
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
    "8": 8,
    "9": 9,
    "10": 10,
    "T": 10,
    "J": 11,
    "Q": 12,
    "K": 13,
    "A": 14,
}


@dataclass(frozen=True, slots=True)
class Card:
    """Игральная карта: достоинство 2–14 и масть.

    Экземпляр неизменяем; карта сравнивается по достоинству и масти.
    """

    rank: int
    suit: Suit

    def __post_init__(self) -> None:
        if isinstance(self.rank, bool) or not isinstance(self.rank, int):
            raise TypeError("Достоинство карты должно быть целым числом.")
        if not 2 <= self.rank <= 14:
            raise ValueError(f"Недопустимое достоинство карты: {self.rank}.")
        if not isinstance(self.suit, Suit):
            try:
                object.__setattr__(self, "suit", Suit(self.suit))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Недопустимая масть карты: {self.suit!r}.") from exc

    @property
    def code(self) -> str:
        """Короткий код для JSON, например ``"AS"`` или ``"TH"``."""
        return f"{RANK_CODES[self.rank]}{self.suit.code}"

    @property
    def rank_code(self) -> str:
        """Буквенно-цифровой код достоинства."""
        return RANK_CODES[self.rank]

    @property
    def rank_label(self) -> str:
        """Русское короткое обозначение достоинства (6…10, В, Д, К, Т)."""
        return RANK_SHORT_RU[self.rank]

    @property
    def rank_name(self) -> str:
        """Русское название достоинства в именительном падеже."""
        return RANK_NAMES_RU[self.rank]

    @property
    def label(self) -> str:
        """Компактная подпись для интерфейса и событий: ``Т♠``."""
        return f"{self.rank_label}{self.suit.symbol}"

    @property
    def full_label(self) -> str:
        """Полная подпись: ``Туз ♠``."""
        return f"{self.rank_name.capitalize()} {self.suit.symbol}"

    @property
    def is_red(self) -> bool:
        """Красная ли карта."""
        return self.suit.is_red

    def sort_key(self) -> tuple[int, int]:
        """Ключ сортировки для стабильного отображения руки."""
        return (SUIT_ORDER[self.suit], self.rank)

    @classmethod
    def from_code(cls, code: str) -> "Card":
        """Создаёт карту по коду из JSON.

        Принимает ``"6S"``, ``"10H"``, ``"TH"`` и русскую букву масти
        (``"6П"``). Некорректный код приводит к :class:`ValueError`.
        """
        if not isinstance(code, str):
            raise ValueError("Код карты должен быть строкой.")
        token = code.strip().replace(" ", "").upper()
        if len(token) < 2:
            raise ValueError(f"Некорректный код карты: {code!r}.")
        rank_token, suit_token = token[:-1], token[-1]
        rank = _RANK_TOKENS.get(rank_token)
        if rank is None:
            raise ValueError(f"Неизвестное достоинство в коде карты: {code!r}.")
        suit_aliases = {
            "S": Suit.SPADES,
            "C": Suit.CLUBS,
            "D": Suit.DIAMONDS,
            "H": Suit.HEARTS,
            "П": Suit.SPADES,
            "З": Suit.CLUBS,
            "Б": Suit.DIAMONDS,
            "Ч": Suit.HEARTS,
            "♠": Suit.SPADES,
            "♣": Suit.CLUBS,
            "♦": Suit.DIAMONDS,
            "♥": Suit.HEARTS,
        }
        suit = suit_aliases.get(suit_token)
        if suit is None:
            raise ValueError(f"Неизвестная масть в коде карты: {code!r}.")
        return cls(rank=rank, suit=suit)

    def __str__(self) -> str:
        return self.label


def build_deck(deck_size: int = 36) -> tuple[Card, ...]:
    """Возвращает упорядоченную колоду из 36 или 52 карт.

    Для 36 карт используются достоинства от шестёрки до туза, для 52 —
    от двойки до туза. Порядок детерминирован и удобен для тестов.
    """
    if isinstance(deck_size, bool) or not isinstance(deck_size, int) or deck_size not in DECK_SIZES:
        raise ValueError("Размер колоды должен быть 36 или 52.")
    ranks: Iterable[int] = RANKS_36 if deck_size == 36 else RANKS_52
    return tuple(Card(rank=rank, suit=suit) for suit in SUITS for rank in ranks)


def shuffle_deck(
    cards: Sequence[Card],
    rng: random.Random | None = None,
) -> tuple[Card, ...]:
    """Возвращает перетасованную копию колоды.

    Если генератор не передан, используется новый ``random.Random()``;
    глобальное состояние модуля :mod:`random` не изменяется.
    """
    shuffled = list(cards)
    generator = rng if rng is not None else random.Random()
    generator.shuffle(shuffled)
    return tuple(shuffled)
