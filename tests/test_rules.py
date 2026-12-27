"""Тесты карт, вариантов правил, действий и чистых функций правил."""

from __future__ import annotations

import json
import random
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from durak_lan.engine import (
    RANKS_36,
    RANKS_52,
    SUITS,
    Action,
    ActionError,
    Attack,
    Card,
    Defend,
    Pass,
    RuleVariant,
    Suit,
    SwapTrump,
    Take,
    Transfer,
    action_from_dict,
    action_to_dict,
    build_deck,
    shuffle_deck,
)
from durak_lan.engine.actions import ActionKind
from durak_lan.engine.rules import (
    beats,
    can_defend,
    can_throw_in,
    can_transfer,
    table_limit,
    table_ranks,
)
from durak_lan.engine.variants import DEFAULT_RULES, RuleVariantError

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _card(code: str) -> Card:
    return Card.from_code(code)


# ---------------------------------------------------------------------------
# Карты и колода
# ---------------------------------------------------------------------------
def test_build_deck_36_has_expected_composition() -> None:
    deck = build_deck(36)
    assert isinstance(deck, tuple)
    assert len(deck) == 36
    assert len(set(deck)) == 36
    assert set(deck) == {Card(rank, suit) for suit in SUITS for rank in RANKS_36}
    assert {card.rank for card in deck} == set(RANKS_36)
    assert {card.suit for card in deck} == set(SUITS)
    assert min(card.rank for card in deck) == 6
    assert max(card.rank for card in deck) == 14


def test_build_deck_52_has_expected_composition() -> None:
    deck = build_deck(52)
    assert len(deck) == 52
    assert len(set(deck)) == 52
    assert set(deck) == {Card(rank, suit) for suit in SUITS for rank in RANKS_52}
    assert {card.rank for card in deck} == set(RANKS_52)
    assert {card.rank for card in deck if card.rank < 6} == {2, 3, 4, 5}
    assert min(card.rank for card in deck) == 2


def test_build_deck_default_is_36_and_order_is_deterministic() -> None:
    assert build_deck() == build_deck(36)
    assert build_deck(36) == build_deck(36)
    assert build_deck(52) == build_deck(52)
    deck = build_deck(36)
    assert [card.suit for card in deck[:9]] == [Suit.SPADES] * 9
    assert [card.rank for card in deck[:9]] == list(RANKS_36)


@pytest.mark.parametrize("size", [0, 1, 35, 37, 40, 53, 54, -36, True, False, "36", None, 36.5])
def test_build_deck_rejects_invalid_sizes(size: object) -> None:
    with pytest.raises(ValueError):
        build_deck(size)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("code", "rank", "suit", "canonical"),
    [
        ("6S", 6, Suit.SPADES, "6S"),
        ("10H", 10, Suit.HEARTS, "TH"),
        ("TH", 10, Suit.HEARTS, "TH"),
        ("JD", 11, Suit.DIAMONDS, "JD"),
        ("QC", 12, Suit.CLUBS, "QC"),
        ("KH", 13, Suit.HEARTS, "KH"),
        ("AS", 14, Suit.SPADES, "AS"),
    ],
)
def test_card_code_and_from_code(code: str, rank: int, suit: Suit, canonical: str) -> None:
    card = Card(rank=rank, suit=suit)
    assert card.code == canonical
    assert card.rank_code == canonical[0]
    assert Card.from_code(code) == card
    assert Card.from_code(canonical) == card
    assert Card.from_code(code).code == canonical


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        (" 10H ", "TH"),
        ("10h", "TH"),
        ("th", "TH"),
        ("T♥", "TH"),
        (" 7 s ", "7S"),
        ("6П", "6S"),
        ("6п", "6S"),
        ("6♠", "6S"),
        ("6З", "6C"),
        ("6♣", "6C"),
        ("6Б", "6D"),
        ("6♦", "6D"),
        ("6Ч", "6H"),
        ("6♥", "6H"),
        ("A♦", "AD"),
    ],
)
def test_card_from_code_accepts_aliases(alias: str, expected: str) -> None:
    assert Card.from_code(alias).code == expected


@pytest.mark.parametrize(
    "code",
    ["", " ", "6", "H", "1H", "15S", "0H", "11H", "6X", "6Ж", "XX", "JOKER", "6SS", None, 10, b"6S", ["6S"]],
)
def test_card_from_code_rejects_invalid_codes(code: object) -> None:
    with pytest.raises(ValueError):
        Card.from_code(code)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("code", "rank_label", "label", "rank_name", "full_label", "is_red"),
    [
        ("6S", "6", "6♠", "шестёрка", "Шестёрка ♠", False),
        ("10H", "10", "10♥", "десятка", "Десятка ♥", True),
        ("JC", "В", "В♣", "валет", "Валет ♣", False),
        ("QD", "Д", "Д♦", "дама", "Дама ♦", True),
        ("KH", "К", "К♥", "король", "Король ♥", True),
        ("AS", "Т", "Т♠", "туз", "Туз ♠", False),
    ],
)
def test_card_labels(code: str, rank_label: str, label: str, rank_name: str, full_label: str, is_red: bool) -> None:
    card = _card(code)
    assert card.rank_label == rank_label
    assert card.label == label
    assert str(card) == label
    assert card.rank_name == rank_name
    assert card.full_label == full_label
    assert card.is_red is is_red


@pytest.mark.parametrize(
    ("suit", "code", "symbol", "title_ru", "is_red"),
    [
        (Suit.SPADES, "S", "♠", "пики", False),
        (Suit.CLUBS, "C", "♣", "трефы", False),
        (Suit.DIAMONDS, "D", "♦", "бубны", True),
        (Suit.HEARTS, "H", "♥", "червы", True),
    ],
)
def test_suit_properties(suit: Suit, code: str, symbol: str, title_ru: str, is_red: bool) -> None:
    assert suit.code == code
    assert suit.symbol == symbol
    assert suit.title_ru == title_ru
    assert suit.is_red is is_red
    assert suit.value == suit.name.lower()
    assert SUITS == tuple(Suit)


def test_suit_from_token_accepts_code_english_and_russian_names() -> None:
    for suit in Suit:
        for token in (
            suit.code,
            suit.code.lower(),
            suit.value,
            suit.value.upper(),
            suit.title_ru,
            suit.title_ru.capitalize(),
            f"  {suit.title_ru}  ",
        ):
            assert Suit.from_token(token) is suit


@pytest.mark.parametrize("token", ["", "  ", "x", "hearts!", "черви", "s p a d e s", "пика", "0"])
def test_suit_from_token_rejects_unknown(token: str) -> None:
    with pytest.raises(ValueError):
        Suit.from_token(token)


@pytest.mark.parametrize("rank", [1, 0, 15, 100, -2])
def test_card_rejects_out_of_range_rank(rank: int) -> None:
    with pytest.raises(ValueError):
        Card(rank=rank, suit=Suit.SPADES)


@pytest.mark.parametrize("rank", [True, False, "6", 6.0, None])
def test_card_rejects_non_integer_rank(rank: object) -> None:
    with pytest.raises(TypeError):
        Card(rank=rank, suit=Suit.SPADES)  # type: ignore[arg-type]


def test_card_accepts_english_suit_value() -> None:
    card = Card(rank=6, suit="hearts")  # type: ignore[arg-type]
    assert card.suit is Suit.HEARTS
    assert Card(6, Suit.HEARTS) == card


@pytest.mark.parametrize("suit", ["bogus", "", "H", "Пики", 1, None])
def test_card_rejects_invalid_suit(suit: object) -> None:
    with pytest.raises(ValueError):
        Card(rank=6, suit=suit)  # type: ignore[arg-type]


def test_card_is_frozen_and_hashable() -> None:
    card = Card(6, Suit.SPADES)
    assert card == Card(6, Suit.SPADES)
    assert card != Card(7, Suit.SPADES)
    assert card != Card(6, Suit.CLUBS)
    assert hash(card) == hash(Card(6, Suit.SPADES))
    with pytest.raises(FrozenInstanceError):
        card.rank = 7  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        card.suit = Suit.HEARTS  # type: ignore[misc]


def test_card_sorting_orders_suits_then_ranks() -> None:
    hand = [_card(code) for code in ("AS", "6H", "6S", "10C", "6C", "7S", "AH")]
    ordered = sorted(hand, key=Card.sort_key)
    assert [card.code for card in ordered] == ["6S", "7S", "AS", "6C", "TC", "6H", "AH"]
    assert _card("6S").sort_key() == (0, 6)
    assert _card("AH").sort_key() == (3, 14)


def test_shuffle_deck_is_deterministic_and_does_not_mutate_source() -> None:
    source = build_deck(36)
    snapshot = list(source)
    first = shuffle_deck(source, random.Random(2024))
    second = shuffle_deck(source, random.Random(2024))
    assert isinstance(first, tuple)
    assert first == second
    assert sorted(first, key=Card.sort_key) == sorted(source, key=Card.sort_key)
    assert list(source) == snapshot


def test_shuffle_deck_without_rng_leaves_global_random_state_untouched() -> None:
    random.seed(12345)
    state = random.getstate()
    try:
        shuffle_deck(build_deck(36))
        assert random.getstate() == state
    finally:
        random.seed(0)


# ---------------------------------------------------------------------------
# RuleVariant
# ---------------------------------------------------------------------------
def test_rule_variant_defaults_and_factory_helpers() -> None:
    rules = RuleVariant()
    assert rules.transfer_enabled is False
    assert rules.max_throw_in_first_bout == 5
    assert rules.max_throw_in_later_bouts == 6
    assert rules.trump_swap_enabled is False
    assert rules.deck_size == 36
    assert DEFAULT_RULES == rules
    assert RuleVariant.standard() == rules
    assert RuleVariant.transfer() == RuleVariant(transfer_enabled=True)
    assert RuleVariant.transfer(max_throw_in_first_bout=3).max_throw_in_first_bout == 3
    assert RuleVariant.transfer().transfer_enabled is True


def test_rule_variant_title() -> None:
    assert RuleVariant().title == "Подкидной"
    assert RuleVariant(transfer_enabled=True).title == "Переводной"
    assert RuleVariant(trump_swap_enabled=True).title == "Подкидной · обмен козыря"
    assert RuleVariant(transfer_enabled=True, trump_swap_enabled=True).title == "Переводной · обмен козыря"


def test_rule_variant_is_frozen_and_replace_returns_copy() -> None:
    rules = RuleVariant()
    with pytest.raises(FrozenInstanceError):
        rules.transfer_enabled = True  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        rules.deck_size = 52  # type: ignore[misc]
    changed = rules.replace(deck_size=52, transfer_enabled=True)
    assert changed is not rules
    assert changed.deck_size == 52
    assert changed.transfer_enabled is True
    assert rules == RuleVariant()
    assert RuleVariant(deck_size=52).replace().deck_size == 52


@pytest.mark.parametrize("size", [0, 1, 35, 37, 40, 53, 54, -36, "36", None, 36.5, True, False])
def test_rule_variant_rejects_invalid_deck_size(size: object) -> None:
    with pytest.raises(RuleVariantError):
        RuleVariant(deck_size=size)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["transfer_enabled", "trump_swap_enabled"])
@pytest.mark.parametrize("value", [1, 0, "true", "", None, 1.0, []])
def test_rule_variant_rejects_non_bool_flags(field: str, value: object) -> None:
    with pytest.raises(RuleVariantError):
        RuleVariant(**{field: value})


@pytest.mark.parametrize("field", ["max_throw_in_first_bout", "max_throw_in_later_bouts"])
@pytest.mark.parametrize("value", [-1, 0, 13, 100, True, False, 5.0, "5", None])
def test_rule_variant_rejects_invalid_throw_limits(field: str, value: object) -> None:
    with pytest.raises(RuleVariantError):
        RuleVariant(**{field: value})


@pytest.mark.parametrize(("first", "later"), [(1, 1), (12, 12), (1, 12), (12, 1), (5, 6)])
def test_rule_variant_accepts_boundary_limits(first: int, later: int) -> None:
    rules = RuleVariant(max_throw_in_first_bout=first, max_throw_in_later_bouts=later)
    assert rules.max_throw_in_first_bout == first
    assert rules.max_throw_in_later_bouts == later


@pytest.mark.parametrize("size", [36, 52])
def test_rule_variant_accepts_supported_deck_sizes(size: int) -> None:
    assert RuleVariant(deck_size=size).deck_size == size
    assert RuleVariant(deck_size=size).to_dict()["deck_size"] == size


def test_rule_variant_to_dict_and_back_roundtrip() -> None:
    rules = RuleVariant(
        transfer_enabled=True,
        max_throw_in_first_bout=3,
        max_throw_in_later_bouts=7,
        trump_swap_enabled=True,
        deck_size=52,
    )
    data = rules.to_dict()
    assert data == {
        "transfer_enabled": True,
        "max_throw_in_first_bout": 3,
        "max_throw_in_later_bouts": 7,
        "trump_swap_enabled": True,
        "deck_size": 52,
    }
    assert RuleVariant.from_dict(data) == rules
    assert RuleVariant.from_dict(json.loads(json.dumps(data))) == rules
    assert RuleVariant().to_dict() == {
        "transfer_enabled": False,
        "max_throw_in_first_bout": 5,
        "max_throw_in_later_bouts": 6,
        "trump_swap_enabled": False,
        "deck_size": 36,
    }


def test_rule_variant_from_dict_fills_defaults_and_ignores_unknown_keys() -> None:
    assert RuleVariant.from_dict(None) == RuleVariant()
    assert RuleVariant.from_dict({}) == RuleVariant()
    assert RuleVariant.from_dict({"deck_size": 52}) == RuleVariant(deck_size=52)
    assert RuleVariant.from_dict({"transfer_enabled": True}) == RuleVariant(transfer_enabled=True)
    assert RuleVariant.from_dict(
        {"deck_size": 52, "future_field": {"anything": [1, 2, 3]}, "another": None}
    ) == RuleVariant(deck_size=52)


@pytest.mark.parametrize(
    "data",
    [
        [],
        "rules",
        "36",
        5,
        True,
        {"deck_size": 40},
        {"deck_size": "52"},
        {"transfer_enabled": 1},
        {"trump_swap_enabled": "yes"},
        {"max_throw_in_first_bout": 0},
        {"max_throw_in_first_bout": True},
        {"max_throw_in_later_bouts": 13},
        {"max_throw_in_later_bouts": "6"},
    ],
)
def test_rule_variant_from_dict_rejects_invalid_data(data: object) -> None:
    with pytest.raises(RuleVariantError):
        RuleVariant.from_dict(data)  # type: ignore[arg-type]


def test_rule_variant_error_is_value_error() -> None:
    assert issubclass(RuleVariantError, ValueError)
    with pytest.raises(ValueError):
        RuleVariant(deck_size=40)


def test_rule_variant_table_limit() -> None:
    rules = RuleVariant(max_throw_in_first_bout=3, max_throw_in_later_bouts=4)
    assert rules.table_limit(1) == 3
    assert rules.table_limit(2) == 4
    assert rules.table_limit(3) == 4
    assert rules.table_limit(100) == 4
    assert table_limit(rules, 1) == 3
    assert table_limit(rules, 2) == 4
    with pytest.raises(ValueError):
        rules.table_limit(0)
    with pytest.raises(ValueError):
        rules.table_limit(-1)
    with pytest.raises(ValueError):
        table_limit(rules, 0)


# ---------------------------------------------------------------------------
# Действия
# ---------------------------------------------------------------------------
ACTION_SAMPLES = [
    Attack(_card("6S")),
    Defend(_card("7S")),
    Defend(_card("7S"), target=_card("6S")),
    Transfer(_card("6S")),
    Take(),
    Pass(),
    SwapTrump(),
]
ACTION_EXPECTED = [
    {"type": "attack", "card": "6S"},
    {"type": "defend", "card": "7S"},
    {"type": "defend", "card": "7S", "target": "6S"},
    {"type": "transfer", "card": "6S"},
    {"type": "take"},
    {"type": "pass"},
    {"type": "swap_trump"},
]
ACTION_IDS = ["attack", "defend", "defend_target", "transfer", "take", "pass", "swap"]


@pytest.mark.parametrize(("action", "expected"), list(zip(ACTION_SAMPLES, ACTION_EXPECTED)), ids=ACTION_IDS)
def test_action_roundtrip_all_types(action: Action, expected: dict[str, str]) -> None:
    data = action_to_dict(action)
    assert data == expected
    assert action.to_dict() == expected
    assert data["type"] == action.kind.value
    assert action_from_dict(data) == action
    assert action_from_dict(json.loads(json.dumps(data))) == action


def test_action_kind_values() -> None:
    assert {kind.value for kind in ActionKind} == {
        "attack",
        "defend",
        "transfer",
        "take",
        "pass",
        "swap_trump",
    }
    assert ActionKind.ATTACK == "attack"
    assert isinstance(ActionKind.TAKE, str)
    for action, expected in zip(ACTION_SAMPLES, ACTION_EXPECTED):
        assert action.kind.value == expected["type"]


def test_defend_to_dict_omits_target_only_when_none() -> None:
    plain = Defend(card=_card("7S"))
    assert "target" not in plain.to_dict()
    assert plain.target is None
    targeted = Defend(card=_card("7S"), target=_card("6S"))
    assert targeted.to_dict()["target"] == "6S"
    assert action_from_dict({"type": "defend", "card": "7S"}) == plain
    assert action_from_dict({"type": "defend", "card": "7S", "target": None}) == plain
    assert action_from_dict({"type": "defend", "card": "7S", "target": "6S"}) == targeted


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"type": "attack", "card": "10H"}, Attack(_card("10H"))),
        ({"type": "attack", "card": "TH", "extra": 123}, Attack(_card("TH"))),
        ({"type": "transfer", "card": "6П", "note": "x"}, Transfer(_card("6S"))),
        ({"type": "take", "card": "irrelevant"}, Take()),
        ({"type": "pass", "why": "no cards"}, Pass()),
        ({"type": "swap_trump", "extra": [1]}, SwapTrump()),
    ],
)
def test_action_from_dict_ignores_unknown_fields_and_accepts_aliases(data: dict[str, object], expected: Action) -> None:
    assert action_from_dict(data) == expected


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "attack",
        5,
        True,
        {},
        {"card": "6S"},
        {"type": None},
        {"type": 1},
        {"type": []},
        {"type": "bogus"},
        {"type": "ATTACK"},
        {"type": "attack"},
        {"type": "attack", "card": None},
        {"type": "attack", "card": 6},
        {"type": "attack", "card": "ZZ"},
        {"type": "attack", "card": "10"},
        {"type": "defend"},
        {"type": "defend", "card": "7S", "target": 5},
        {"type": "defend", "card": "7S", "target": "bad"},
        {"type": "defend", "target": "6S"},
        {"type": "transfer"},
        {"type": "transfer", "card": 6},
    ],
)
def test_action_from_dict_rejects_invalid_data(data: object) -> None:
    with pytest.raises(ActionError):
        action_from_dict(data)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [None, {"type": "pass"}, "pass", 5, []])
def test_action_to_dict_requires_action(value: object) -> None:
    with pytest.raises(ActionError):
        action_to_dict(value)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# beats / table helpers
# ---------------------------------------------------------------------------
BEATS_CASES = [
    ("7S", "6S", Suit.SPADES, True),
    ("6S", "6S", Suit.SPADES, False),
    ("6S", "7S", Suit.SPADES, False),
    ("7H", "6S", Suit.HEARTS, True),
    ("6H", "AS", Suit.HEARTS, True),
    ("7S", "6H", Suit.HEARTS, False),
    ("AH", "6H", Suit.HEARTS, True),
    ("8H", "6H", Suit.HEARTS, True),
    ("6H", "8H", Suit.HEARTS, False),
    ("7S", "6S", None, True),
    ("6S", "7S", None, False),
    ("AH", "6S", None, False),
    ("6H", "7H", None, False),
    ("7D", "6C", Suit.SPADES, False),
    ("6C", "6D", None, False),
]


@pytest.mark.parametrize(("card", "attack", "trump", "expected"), BEATS_CASES)
def test_beats_returns_expected_result(card: str, attack: str, trump: Suit | None, expected: bool) -> None:
    assert beats(_card(card), _card(attack), trump) is expected


@pytest.mark.parametrize(("card", "attack", "trump", "expected"), BEATS_CASES)
def test_can_defend_is_alias_of_beats(card: str, attack: str, trump: Suit | None, expected: bool) -> None:
    assert can_defend(_card(card), _card(attack), trump) is expected


def test_beats_without_trump_only_allows_higher_same_suit() -> None:
    spades, hearts = Suit.SPADES, Suit.HEARTS
    assert beats(_card("AS"), _card("KS"), None) is True
    assert beats(_card("AH"), _card("6S"), None) is False
    assert beats(_card("6S"), _card("AS"), None) is False
    assert beats(_card("6H"), _card("6S"), None) is False
    # При наличии козыря та же червовая шестёрка бьёт пиковую.
    assert beats(_card("6H"), _card("6S"), hearts) is True
    assert beats(_card("6H"), _card("6S"), spades) is False


@pytest.mark.parametrize(
    ("card", "attack", "trump"),
    [
        ("6S", "7S", "S"),
        (None, "7S", "S"),
        ("6S", None, "S"),
        (6, "7S", "S"),
        ("6S", 7, None),
        ("6S", "7S", "hearts"),
    ],
)
def test_beats_requires_cards(card: object, attack: object, trump: object) -> None:
    with pytest.raises(TypeError):
        beats(card, attack, trump)  # type: ignore[arg-type]


def test_table_ranks_combines_attacks_and_defenses() -> None:
    attacks = [_card("6S"), _card("9H"), _card("6D")]
    defenses: list[Card | None] = [_card("8S"), None, _card("10D")]
    assert table_ranks(attacks, defenses) == {6, 8, 9, 10}
    assert table_ranks([], []) == set()
    assert table_ranks([], [None, None]) == set()
    # Функция принимает любые итерируемые объекты, включая генераторы.
    assert table_ranks((c for c in attacks), (c for c in defenses)) == {6, 8, 9, 10}
    assert table_ranks([_card("6S"), _card("6S")], [None]) == {6}


def _throw_in_case(**overrides: object) -> bool:
    kwargs: dict[str, object] = {
        "card": _card("6S"),
        "table_ranks_on_table": {6, 9},
        "table_size": 2,
        "unbeaten_count": 1,
        "defender_hand_size": 3,
        "limit": 5,
    }
    kwargs.update(overrides)
    return can_throw_in(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, True),
        ({"table_ranks_on_table": {7, 9}}, False),
        ({"table_ranks_on_table": set()}, False),
        ({"table_size": 5, "limit": 5}, False),
        ({"table_size": 4, "limit": 5}, True),
        ({"table_size": 6, "limit": 5}, False),
        ({"unbeaten_count": 1, "defender_hand_size": 1}, False),
        ({"unbeaten_count": 2, "defender_hand_size": 1}, False),
        ({"unbeaten_count": 0, "defender_hand_size": 0}, False),
        ({"unbeaten_count": 0, "defender_hand_size": 1}, True),
        ({"unbeaten_count": 0, "defender_hand_size": 1, "table_size": 5, "limit": 5}, False),
        ({"table_size": 0, "unbeaten_count": 0, "defender_hand_size": 1, "limit": 1}, True),
        ({"card": _card("QS")}, False),
        ({"card": _card("9C")}, True),
        ({"table_ranks_on_table": (rank for rank in (6, 6, 9))}, True),
    ],
)
def test_can_throw_in_conditions(overrides: dict[str, object], expected: bool) -> None:
    assert _throw_in_case(**overrides) is expected


def _transfer_case(**overrides: object) -> bool:
    kwargs: dict[str, object] = {
        "card": _card("7H"),
        "attack_cards": [_card("7S")],
        "beaten_count": 0,
        "rules": RuleVariant(transfer_enabled=True),
        "bout": 2,
        "target_exists": True,
        "table_size": 1,
        "target_hand_size": 2,
    }
    kwargs.update(overrides)
    return can_transfer(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, True),
        ({"rules": RuleVariant()}, False),
        ({"rules": RuleVariant(transfer_enabled=False)}, False),
        ({"bout": 1}, False),
        ({"bout": 0}, False),
        ({"target_exists": False}, False),
        ({"beaten_count": 1}, False),
        ({"beaten_count": 2}, False),
        ({"attack_cards": []}, False),
        ({"attack_cards": [_card("7S"), _card("8H")], "table_size": 2, "target_hand_size": 3}, False),
        ({"card": _card("8H")}, False),
        ({"card": _card("7D")}, True),
        ({"attack_cards": [_card("7S"), _card("7H")], "table_size": 2, "target_hand_size": 3}, True),
        ({"attack_cards": [_card("7S"), _card("7H")], "table_size": 2, "target_hand_size": 2}, False),
        ({"table_size": 5, "target_hand_size": 7}, True),
        ({"table_size": 5, "target_hand_size": 5}, False),
        ({"table_size": 6, "target_hand_size": 7}, False),
        ({"table_size": 1, "target_hand_size": 1}, False),
        ({"table_size": 1, "target_hand_size": 0}, False),
        (
            {
                "rules": RuleVariant(transfer_enabled=True, max_throw_in_later_bouts=2),
                "table_size": 1,
                "target_hand_size": 5,
            },
            True,
        ),
        (
            {
                "rules": RuleVariant(transfer_enabled=True, max_throw_in_later_bouts=1),
                "table_size": 1,
                "target_hand_size": 5,
            },
            False,
        ),
        (
            {"rules": RuleVariant(transfer_enabled=True, max_throw_in_first_bout=2), "bout": 2, "table_size": 1},
            True,
        ),
    ],
)
def test_can_transfer_conditions(overrides: dict[str, object], expected: bool) -> None:
    assert _transfer_case(**overrides) is expected


# ---------------------------------------------------------------------------
# Изоляция движка
# ---------------------------------------------------------------------------
def test_engine_import_does_not_load_pygame_or_network_modules() -> None:
    code = (
        "import sys\n"
        "import durak_lan.engine\n"
        "forbidden = ('pygame', 'socket', 'socketserver', 'ssl', 'urllib', 'http', 'asyncio')\n"
        "loaded = [name for name in forbidden if name in sys.modules]\n"
        "loaded += [name for name in ('durak_lan.network', 'durak_lan.ui', 'durak_lan.ai', "
        "'durak_lan.local_game', 'durak_lan.storage') if name in sys.modules]\n"
        "print(','.join(sorted(loaded)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_helper_modules_import_without_pygame_or_network_modules() -> None:
    code = (
        "import sys\n"
        "import durak_lan.ai.simple_bot, durak_lan.config, durak_lan.local_game, durak_lan.storage\n"
        "forbidden = ('pygame', 'socket', 'socketserver', 'ssl', 'urllib', 'http', 'asyncio')\n"
        "loaded = [name for name in forbidden if name in sys.modules]\n"
        "loaded += [name for name in ('durak_lan.network', 'durak_lan.ui') if name in sys.modules]\n"
        "print(','.join(sorted(loaded)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
