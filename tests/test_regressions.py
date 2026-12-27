"""Небольшие регрессионные тесты для ошибок, найденных при аудите."""

from __future__ import annotations

import pytest

from durak_lan.engine import (
    Card,
    Game,
    InvalidStateError,
    RuleVariant,
    Suit,
    UnknownPlayerError,
    build_deck,
)
from durak_lan.engine.variants import RuleVariantError
from durak_lan.local_game import LocalGame


def test_name_of_returns_display_name() -> None:
    game = Game.new(RuleVariant(), ["a", "b"], {"a": "Алиса", "b": "Боб"}, seed=1)
    assert game.name_of("a") == "Алиса"
    assert game.name_of("b") == "Боб"
    with pytest.raises(UnknownPlayerError):
        game.name_of("unknown")


def test_deck_size_requires_exact_int() -> None:
    with pytest.raises(RuleVariantError):
        RuleVariant(deck_size=36.0)  # type: ignore[arg-type]
    with pytest.raises(RuleVariantError):
        RuleVariant(deck_size=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_deck(36.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_deck(True)  # type: ignore[arg-type]
    assert len(build_deck(36)) == 36
    assert len(build_deck(52)) == 52


def test_bool_format_version_is_rejected() -> None:
    game = Game.new(RuleVariant(), ["a", "b"], seed=3)
    data = game.to_dict()
    data["format_version"] = True
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)
    big = LocalGame(RuleVariant(), "Игрок", 1, seed=3)
    snapshot = big.snapshot()
    snapshot["format_version"] = True
    with pytest.raises(InvalidStateError):
        LocalGame.from_snapshot(snapshot)


def test_invalid_defense_and_too_many_attacks_are_rejected() -> None:
    with pytest.raises(InvalidStateError):
        Game.from_setup(
            players=["a", "b"],
            hands={"a": ["8D"], "b": ["9D"]},
            attacker="a",
            defender="b",
            phase="defense",
            table=[("8S", "7C"), ("6D", None)],
        )
    with pytest.raises(InvalidStateError):
        Game.from_setup(
            players=["a", "b"],
            hands={"a": ["8D"], "b": ["9D"]},
            attacker="a",
            defender="b",
            phase="defense",
            table=[("6S", None), ("7S", None)],
        )


def test_card_helpers_roundtrip() -> None:
    ace = Card(14, Suit.SPADES)
    assert ace.code == "AS"
    assert Card.from_code(ace.code) == ace
    ten = Card.from_code("10H")
    assert ten.rank == 10 and ten.suit is Suit.HEARTS
    assert ten.code == "TH"
    assert ten.label == "10♥"


def test_builtin_selftest_passes(tmp_path) -> None:
    from durak_lan.selftest import run_selftest

    assert run_selftest(data_dir=tmp_path / "selftest") == 0
