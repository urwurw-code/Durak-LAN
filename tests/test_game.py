"""Тесты игрового автомата «Дурака»: раздача, ходы, роли, сериализация."""

from __future__ import annotations

import copy
import json
import random
from collections import Counter

import pytest

from durak_lan.ai.simple_bot import SimpleBot
from durak_lan.engine import (
    Attack,
    Card,
    Defend,
    Game,
    GameEvent,
    IllegalActionError,
    InvalidStateError,
    Pass,
    Phase,
    RuleVariant,
    Suit,
    SwapTrump,
    TableSlot,
    Take,
    Transfer,
    UnknownPlayerError,
    action_to_dict,
    build_deck,
)


def _card(code: str) -> Card:
    return Card.from_code(code)


def _codes(cards: object) -> list[str]:
    return [card.code for card in cards]  # type: ignore[union-attr]


def _deck(game: Game) -> list[Card]:
    return [Card.from_code(code) for code in game.to_dict()["deck"]]


def _passed(game: Game) -> set[str]:
    return set(game.view(game.players[0])["passed"])


def _players(count: int) -> list[str]:
    return [f"p{index}" for index in range(count)]


def _game2(hands: dict[str, list[str]], **kwargs: object) -> Game:
    kwargs.setdefault("attacker", "a")
    kwargs.setdefault("defender", "b")
    return Game.from_setup(players=["a", "b"], hands=hands, **kwargs)


def _play_with_bots(game: Game, max_steps: int = 5000) -> int:
    """Доигрывает партию детерминированными ботами, проверяя инварианты на каждом шаге."""
    bots = {player: SimpleBot(player) for player in game.players}
    for step in range(max_steps):
        if game.is_over:
            return step
        game.validate()
        acted = False
        for player in game.players:
            legal = game.legal_actions(player)
            if not legal:
                continue
            action = bots[player].choose_action(game, player)
            assert action is not None, (step, player)
            assert action in legal, (step, player, action)
            game.apply(player, action)
            acted = True
            break
        assert acted, f"нет допустимых действий на шаге {step}"
    pytest.fail(f"партия не завершилась за {max_steps} шагов")


def _finished_fool_game() -> Game:
    game = _game2({"a": ["6S", "7H"], "b": ["8S"]})
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())
    game.apply("b", Defend(_card("8S")))
    game.apply("a", Pass())
    assert game.is_over
    assert game.fool_id == "a"
    return game


def _finished_draw_game() -> Game:
    game = _game2({"a": ["6S"], "b": ["7S"]})
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())
    game.apply("b", Defend(_card("7S")))
    game.apply("a", Pass())
    assert game.is_over
    assert game.fool_id is None
    return game


# ---------------------------------------------------------------------------
# Game.new: раздача
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("count", "deck_size"), [(players, deck) for players in range(2, 7) for deck in (36, 52)])
def test_new_partitions_full_deck_into_hands_and_deck(count: int, deck_size: int) -> None:
    players = _players(count)
    rules = RuleVariant(deck_size=deck_size)
    game = Game.new(rules, players, seed=100 + count * 10 + deck_size)

    assert game.players == tuple(players)
    assert game.rules == rules
    assert game.phase is Phase.ATTACK
    assert game.bout == 1
    assert game.seq == 0
    assert game.event_log == ()
    assert game.is_over is False
    assert game.discard_count == 0
    assert game.table == ()

    hand_cards: list[Card] = []
    for player in players:
        hand = game.hand(player)
        assert len(hand) == 6
        assert len(set(hand)) == 6
        assert list(hand) == sorted(hand, key=Card.sort_key)
        hand_cards.extend(hand)

    deck = _deck(game)
    expected_deck = deck_size - 6 * count
    assert game.deck_count == expected_deck
    assert len(deck) == expected_deck
    assert Counter(hand_cards + deck) == Counter(build_deck(deck_size))

    if deck:
        assert game.trump_card == deck[-1]
        assert game.trump_suit == deck[-1].suit
    else:
        assert game.trump_card is None
        assert game.trump_suit is None

    attacker_index = players.index(game.attacker)
    assert game.defender == players[(attacker_index + 1) % count]
    assert game.thrower == game.attacker
    game.validate()


def _lowest_trump_holder(game: Game) -> str:
    assert game.trump_suit is not None
    best_player: str | None = None
    best_rank = 99
    for player in game.players:
        for card in game.hand(player):
            if card.suit == game.trump_suit and card.rank < best_rank:
                best_rank = card.rank
                best_player = player
    assert best_player is not None, "в раздаче с непустой колодой должен найтись козырь в руках"
    return best_player


@pytest.mark.parametrize("seed", [1, 7, 99])
@pytest.mark.parametrize("count", [2, 3, 4, 5, 6])
def test_new_attacker_holds_lowest_trump_in_52_card_games(count: int, seed: int) -> None:
    game = Game.new(RuleVariant(deck_size=52), _players(count), seed=seed)
    assert game.trump_suit is not None
    assert game.attacker == _lowest_trump_holder(game)
    game.validate()


@pytest.mark.parametrize("seed", [1, 7, 99])
@pytest.mark.parametrize("count", [2, 3, 4, 5])
def test_new_attacker_holds_lowest_trump_in_36_card_games(count: int, seed: int) -> None:
    game = Game.new(RuleVariant(), _players(count), seed=seed)
    assert game.trump_suit is not None
    assert game.attacker == _lowest_trump_holder(game)
    game.validate()


def test_new_is_deterministic_for_same_seed() -> None:
    rules = RuleVariant(transfer_enabled=True, trump_swap_enabled=True, deck_size=52)
    first = Game.new(rules, _players(4), names={"p0": "Алиса"}, seed=12345)
    second = Game.new(rules, _players(4), names={"p0": "Алиса"}, seed=12345)
    assert first.to_dict() == second.to_dict()


def test_new_with_seeded_rng_is_deterministic() -> None:
    first = Game.new(RuleVariant(), _players(3), rng=random.Random(77))
    second = Game.new(RuleVariant(), _players(3), rng=random.Random(77))
    assert first.to_dict() == second.to_dict()


def test_new_different_seeds_change_the_deal() -> None:
    deals = {json.dumps(Game.new(RuleVariant(), ["a", "b"], seed=seed).to_dict(), sort_keys=True) for seed in range(6)}
    assert len(deals) > 1


def test_new_five_players_with_36_cards_has_six_cards_in_deck_and_trump() -> None:
    game = Game.new(RuleVariant(), _players(5), seed=17)
    assert game.deck_count == 6
    assert len(_deck(game)) == 6
    assert game.trump_card == _deck(game)[-1]
    assert game.trump_suit is not None
    assert game.attacker == _lowest_trump_holder(game)
    game.validate()


def test_new_six_players_with_36_cards_has_no_trump_and_finishes() -> None:
    players = _players(6)
    game = Game.new(RuleVariant(), players, seed=5)
    assert game.deck_count == 0
    assert game.trump_suit is None
    assert game.trump_card is None
    assert game.attacker in players
    assert game.defender in players and game.defender != game.attacker
    assert all(len(game.hand(player)) == 6 for player in players)

    steps = _play_with_bots(game)
    assert 0 < steps < 5000
    assert game.is_over
    assert game.phase is Phase.FINISHED
    assert game.result()["is_over"] is True
    assert game.legal_actions(game.players[0]) == ()
    game.validate()


def test_new_52_cards_with_four_players_keeps_deck_with_low_ranks() -> None:
    game = Game.new(RuleVariant(deck_size=52), _players(4), seed=21)
    assert game.deck_count == 28
    cards = [card for player in game.players for card in game.hand(player)] + _deck(game)
    assert len(cards) == 52
    assert len(set(cards)) == 52
    assert {card.rank for card in cards} == set(range(2, 15))
    for low_rank in (2, 3, 4, 5):
        assert any(card.rank == low_rank for card in cards)
    assert game.trump_card == _deck(game)[-1]
    assert game.trump_suit == game.trump_card.suit
    game.validate()


@pytest.mark.parametrize("count", [4, 5, 6])
def test_52_card_games_with_four_or_more_players_finish(count: int) -> None:
    game = Game.new(RuleVariant(deck_size=52), _players(count), seed=40 + count)
    assert game.deck_count == 52 - 6 * count
    assert game.trump_card == _deck(game)[-1]
    steps = _play_with_bots(game)
    assert 0 < steps < 5000
    assert game.is_over
    game.validate()


def test_new_uses_names_mapping_and_falls_back_to_player_ids() -> None:
    game = Game.new(
        RuleVariant(),
        ["a", "b"],
        {"a": "  Алиса  ", "b": "   ", "ignored": "Кто-то"},
        seed=1,
    )
    assert game.names == {"a": "Алиса", "b": "b"}


def test_name_of_returns_display_name() -> None:
    game = Game.new(RuleVariant(), ["a", "b"], {"a": "Алиса", "b": "Боб"}, seed=1)
    assert game.name_of("a") == "Алиса"
    assert game.name_of("b") == "Боб"


@pytest.mark.parametrize("players", [[], ["a"], _players(7)])
def test_new_rejects_wrong_player_counts(players: list[str]) -> None:
    with pytest.raises(ValueError):
        Game.new(RuleVariant(), players, seed=1)


@pytest.mark.parametrize(
    "players",
    [["a", "a"], ["a", ""], ["a", "   "], ["a", 1], ["a", None], "ab", None, 5, b"ab"],
)
def test_new_rejects_invalid_player_ids(players: object) -> None:
    with pytest.raises(ValueError):
        Game.new(RuleVariant(), players, seed=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("rules", [object(), {"deck_size": 36}, "standard", 36])
def test_new_rejects_non_rule_variant(rules: object) -> None:
    with pytest.raises(TypeError):
        Game.new(rules, ["a", "b"], seed=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Game.from_setup
# ---------------------------------------------------------------------------
def test_from_setup_fills_missing_cards_into_discard() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["6S", "7H"], "b": ["8S"]},
        attacker="a",
        defender="b",
        deck=["10H", "JH"],
    )
    used = {_card(code) for code in ("6S", "7H", "8S", "10H", "JH")}
    discard = {Card.from_code(code) for code in game.to_dict()["discard"]}

    assert game.deck_count == 2
    assert game.trump_card == _card("JH")
    assert game.trump_suit is Suit.HEARTS
    assert game.trump_swapped is False
    assert game.discard_count == 36 - len(used)
    assert len(discard) == game.discard_count
    assert discard == set(build_deck(36)) - used
    assert game.hand("a") == tuple(sorted([_card("6S"), _card("7H")], key=Card.sort_key))
    assert game.seq == 0
    assert game.event_log == ()
    game.validate()


def test_from_setup_deck_bottom_defines_trump() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["JS", "QS"], "b": ["KS", "AS"]},
        attacker="a",
        defender="b",
        deck=["6S", "7C", "9D", "10H"],
    )
    assert game.deck_count == 4
    assert game.trump_card == _card("10H")
    assert game.trump_suit is Suit.HEARTS
    assert [card.code for card in _deck(game)] == ["6S", "7C", "9D", "TH"]
    game.validate()


def test_from_setup_supports_trump_without_deck() -> None:
    hands = {"a": ["6S", "7H"], "b": ["8S", "6H"]}
    game = Game.from_setup(
        players=["a", "b"], hands=hands, attacker="a", defender="b", trump_suit="hearts", trump_card="JH"
    )
    assert game.deck_count == 0
    assert game.trump_suit is Suit.HEARTS
    assert game.trump_card == _card("JH")
    assert _card("JH") in {Card.from_code(code) for code in game.to_dict()["discard"]}
    game.validate()

    # Масть можно не указывать, если передана карта козыря.
    inferred = Game.from_setup(players=["a", "b"], hands=hands, attacker="a", defender="b", trump_card="JH")
    assert inferred.trump_suit is Suit.HEARTS
    assert inferred.trump_card == _card("JH")
    inferred.validate()

    # Без пары «масть + карта» и без колоды партия играется без козырей.
    no_trump = Game.from_setup(players=["a", "b"], hands=hands, attacker="a", defender="b")
    assert no_trump.trump_suit is None
    assert no_trump.trump_card is None
    no_trump.validate()


@pytest.mark.parametrize(
    "extra",
    [
        {"trump_suit": "hearts"},
        {"trump_suit": "spades", "trump_card": "JH"},
        {"trump_suit": "hearts", "trump_card": "JS"},
    ],
)
def test_from_setup_rejects_incomplete_or_mismatched_trump_pair(extra: dict[str, str]) -> None:
    with pytest.raises(InvalidStateError):
        Game.from_setup(
            players=["a", "b"],
            hands={"a": ["6S", "7H"], "b": ["8S", "6H"]},
            attacker="a",
            defender="b",
            **extra,
        )


@pytest.mark.parametrize(
    "extra",
    [
        {"trump_suit": "spades"},
        {"trump_card": "6S"},
        {"trump_suit": "spades", "trump_card": "10H"},
        {"trump_suit": "clubs", "trump_card": "9D"},
    ],
)
def test_from_setup_rejects_trump_contradicting_deck_bottom(extra: dict[str, str]) -> None:
    with pytest.raises(InvalidStateError):
        Game.from_setup(
            players=["a", "b"],
            hands={"a": ["JS", "QS"], "b": ["KS", "AS"]},
            attacker="a",
            defender="b",
            deck=["6S", "7C", "9D", "10H"],
            **extra,
        )


def test_from_setup_accepts_table_forms_and_sorts_hands() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["6S", "7S"], "b": ["8S", "9S"]},
        attacker="a",
        defender="b",
        phase="defense",
        table=[("6C", "8C"), {"attack": "7C"}, TableSlot(_card("9C"), _card("10C"))],
    )
    assert game.phase is Phase.DEFENSE
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.thrower is None
    assert [slot.to_dict() for slot in game.table] == [
        {"attack": "6C", "defense": "8C"},
        {"attack": "7C", "defense": None},
        {"attack": "9C", "defense": "TC"},
    ]
    assert _codes(game.hand("a")) == ["6S", "7S"]
    assert _codes(game.hand("b")) == ["8S", "9S"]
    game.validate()


@pytest.mark.parametrize(
    "overrides",
    [
        {"deck": ["6S"]},
        {"hands": {"a": ["7S"], "b": ["7S"]}},
        {"hands": {"a": ["5H"], "b": ["7S"]}},
        {"hands": {"z": ["6S"]}},
        {"table": [("6S", None)]},
        {"attacker": "z"},
        {"defender": "z"},
        {"thrower": "z"},
        {"passed": ["z"]},
        {"players": ["a"]},
        {"players": ["a", "a"]},
    ],
)
def test_from_setup_rejects_invalid_positions(overrides: dict[str, object]) -> None:
    kwargs: dict[str, object] = {
        "players": ["a", "b"],
        "hands": {"a": ["6S"], "b": ["7S"]},
        "attacker": "a",
        "defender": "b",
    }
    kwargs.update(overrides)
    with pytest.raises(InvalidStateError):
        Game.from_setup(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# view: отсутствие утечек и корректные допустимые действия
# ---------------------------------------------------------------------------
def _view_game() -> Game:
    return Game.from_setup(
        players=["a", "b", "c"],
        hands={"a": ["6S", "7S"], "b": ["QH", "KH"], "c": ["JD", "10D"]},
        attacker="a",
        defender="b",
        deck=["AC", "AD", "KC"],
    )


def test_view_shows_only_viewers_hand_and_card_counts() -> None:
    game = _view_game()
    view = game.view("a")
    assert view["you"] == "a"
    assert view["hand"] == ["6S", "7S"]
    assert view["seq"] == game.seq
    assert view["phase"] == "attack"
    assert view["rules"] == game.rules.to_dict()
    assert view["attacker"] == "a"
    assert view["defender"] == "b"
    assert view["thrower"] == "a"
    assert view["turn"] == "a"
    assert view["bout"] == 1
    assert view["table_limit"] == 5
    assert view["table"] == []
    assert view["passed"] == []
    assert view["deck_count"] == 3
    assert view["discard_count"] == game.discard_count
    assert view["trump"] == "KC"
    assert view["trump_suit"] == "clubs"
    assert view["trump_swapped"] is False
    assert view["is_over"] is False
    assert "result" not in view

    players = {entry["id"]: entry for entry in view["players"]}
    assert set(players) == {"a", "b", "c"}
    expected_keys = {
        "id",
        "name",
        "seat",
        "cards",
        "finished",
        "is_attacker",
        "is_defender",
        "is_thrower",
        "is_you",
    }
    for player, entry in players.items():
        assert set(entry) == expected_keys
        assert "hand" not in entry
        assert entry["cards"] == len(game.hand(player))
        assert entry["cards"] == 2
    assert players["a"]["seat"] == 0
    assert players["a"]["is_attacker"] is True
    assert players["a"]["is_thrower"] is True
    assert players["a"]["is_you"] is True
    assert players["b"]["is_defender"] is True
    assert players["b"]["is_you"] is False
    assert players["c"]["is_attacker"] is False
    assert view["legal_actions"] == [action_to_dict(action) for action in game.legal_actions("a")]
    assert {entry["type"] for entry in view["legal_actions"]} == {"attack"}

    # В сериализованном представлении нет ни чужих рук, ни закрытых карт колоды.
    serialized = json.dumps(view, ensure_ascii=False)
    hidden_cards = [card for player in ("b", "c") for card in game.hand(player)]
    hidden_cards += _deck(game)[:-1]  # нижняя карта колоды — открытый козырь
    for card in hidden_cards:
        assert card.code not in serialized, card.code
    assert "KC" in serialized
    assert players["b"]["name"] == "b"


def test_view_hand_depends_on_viewer() -> None:
    game = _view_game()
    assert game.view("b")["hand"] == ["QH", "KH"]
    assert game.view("c")["hand"] == ["TD", "JD"]
    assert game.view("b")["legal_actions"] == []
    assert game.view("c")["legal_actions"] == []
    assert game.view("b")["players"][0]["is_you"] is False
    assert game.view("b")["players"][1]["is_you"] is True


def test_view_unknown_player_raises_unknown_player_error() -> None:
    game = _view_game()
    for player in ("zzz", "", "A", None):
        with pytest.raises(UnknownPlayerError):
            game.view(player)  # type: ignore[arg-type]
        with pytest.raises(UnknownPlayerError):
            game.legal_actions(player)  # type: ignore[arg-type]
        with pytest.raises(UnknownPlayerError):
            game.hand(player)  # type: ignore[arg-type]
        with pytest.raises(UnknownPlayerError):
            game.name_of(player)  # type: ignore[arg-type]


def _view_defense_game() -> Game:
    return Game.from_setup(
        players=["a", "b", "c"],
        hands={"a": ["7S"], "b": ["8S", "9C"], "c": ["10D"]},
        attacker="a",
        defender="b",
        phase="defense",
        table=[("6S", None)],
        deck=["JH"],
    )


def test_view_legal_actions_belong_only_to_viewer() -> None:
    game = _view_defense_game()
    view_a = game.view("a")
    view_b = game.view("b")
    view_c = game.view("c")

    assert view_a["legal_actions"] == []
    assert view_c["legal_actions"] == []
    assert view_b["legal_actions"] == [action_to_dict(action) for action in game.legal_actions("b")]
    assert {entry["type"] for entry in view_b["legal_actions"]} == {"defend", "take"}
    assert view_a["turn"] == "b"
    assert view_b["turn"] == "b"
    assert view_b["hand"] == ["8S", "9C"]
    assert view_b["trump"] == "JH"
    # Рука защищающегося не попадает в чужое представление.
    serialized_a = json.dumps(view_a, ensure_ascii=False)
    assert "8S" not in serialized_a
    assert "9C" not in serialized_a
    assert "7S" in serialized_a
    assert "6S" in serialized_a


def test_view_event_limit_slices_events_and_validates_argument() -> None:
    game = _game2({"a": ["6S", "7S", "8S"], "b": ["9S", "10S", "JS"]})
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())
    assert len(game.event_log) == 2
    full = game.view("b")
    assert len(full["events"]) == 2
    assert full["events"] == [event.to_dict() for event in game.event_log]

    one = game.view("b", event_limit=1)
    assert one["events"] == [game.event_log[-1].to_dict()]
    assert [event["seq"] for event in one["events"]] == [game.event_log[-1].seq]
    assert game.view("b", event_limit=0)["events"] == []
    assert game.view("b", event_limit=999)["events"] == full["events"]

    for bad in (-1, True, False, "1", 1.5, None):
        with pytest.raises(ValueError):
            game.view("b", event_limit=bad)  # type: ignore[arg-type]


def test_draw_event_reveals_no_cards_and_drawn_cards_stay_private() -> None:
    game = _game2(
        {"a": ["6S", "7H"], "b": ["8S", "10H"]},
        deck=["9C", "8D", "9D"],
    )
    initial_discard = game.discard_count
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())  # -> DEFENSE
    game.apply("b", Defend(_card("8S")))  # -> ATTACK, все побито
    game.apply("a", Pass())  # -> кон закрыт, добор

    draw_events = [event for event in game.event_log if event.type == "draw"]
    assert len(draw_events) == 1
    draw_event = draw_events[0]
    assert draw_event.data == {"drawn": 3, "deck_count": 0}
    assert set(draw_event.data) == {"drawn", "deck_count"}
    draw_json = json.dumps(draw_event.to_dict(), ensure_ascii=False)
    for code in ("9C", "8D"):
        assert code not in draw_json
    assert "9C" not in draw_event.message and "8D" not in draw_event.message

    # Атакующий добрал первым и получил все три карты; защищающийся — ничего.
    assert set(_codes(game.hand("a"))) == {"7H", "9C", "8D", "9D"}
    assert _codes(game.hand("b")) == ["TH"]
    assert game.deck_count == 0
    assert game.discard_count == initial_discard + 2
    assert game.table == ()
    assert game.bout == 2
    assert game.phase is Phase.ATTACK
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"

    # Теперь 9C и 8D лежат в руке «a»; чужое представление их не раскрывает.
    serialized_b = json.dumps(game.view("b"), ensure_ascii=False)
    assert "9C" not in serialized_b
    assert "8D" not in serialized_b
    assert "7H" not in serialized_b
    # 9D — открытая козырная карта, она видна всем.
    assert game.view("b")["trump"] == "9D"
    game.validate()


def test_view_after_finish_reveals_only_fools_hand() -> None:
    game = _finished_fool_game()
    fool_hand = _codes(game.hand("a"))
    assert fool_hand == ["7H"]
    assert game.finished_players == ("b",)

    for player in game.players:
        view = game.view(player)
        result = view["result"]
        assert result["is_over"] is True
        assert result["fool"] == "a"
        assert result["fool_name"] == "a"
        assert result["is_draw"] is False
        assert result["winners"] == ["b"]
        assert result["finished"] == ["b"]
        assert result["revealed_hands"] == {"a": fool_hand}
        assert set(result["revealed_hands"]) == {"a"}
        assert result["aborted"] is False
        assert result["reason"] == "finished"
        assert result["players"] == [
            {"id": "a", "name": "a", "cards_left": 1, "finished": False},
            {"id": "b", "name": "b", "cards_left": 0, "finished": True},
        ]
        assert view["is_over"] is True
        assert view["fool"] == "a"
        assert view["is_draw"] is False
        assert view["you_finished"] is (player == "b")
        assert view["legal_actions"] == []


def test_view_after_draw_has_no_revealed_hands() -> None:
    game = _finished_draw_game()
    result = game.result()
    assert result["is_over"] is True
    assert result["fool"] is None
    assert result["fool_name"] is None
    assert result["is_draw"] is True
    assert result["winners"] == []
    assert result["revealed_hands"] == {}
    assert result["finished"] == ["a", "b"]
    assert all(entry["cards_left"] == 0 and entry["finished"] for entry in result["players"])

    for player in game.players:
        view = game.view(player)
        assert view["result"] == result
        assert view["hand"] == []
        assert view["is_over"] is True
        assert view["is_draw"] is True
        assert view["fool"] is None
        assert view["you_finished"] is True
        assert view["legal_actions"] == []
        assert view["players"][0]["is_you"] is (player == "a")


def test_result_is_empty_until_game_is_over() -> None:
    game = _game2({"a": ["6S", "7H"], "b": ["8S", "9S"]})
    assert game.result() == {}
    view = game.view("a")
    assert "result" not in view
    assert view["is_over"] is False
    assert view["is_draw"] is False
    assert view["fool"] is None


# ---------------------------------------------------------------------------
# Атака и защита
# ---------------------------------------------------------------------------
def test_first_attack_may_be_any_card_and_attacker_keeps_turn() -> None:
    game = _game2({"a": ["6S", "7H", "8D"], "b": ["9S", "10S", "9D"]})
    legal = game.legal_actions("a")
    assert set(legal) == {Attack(card) for card in game.hand("a")}
    assert len(legal) == 3
    assert not any(isinstance(action, Pass) for action in legal)
    assert game.legal_actions("b") == ()

    events = game.apply("a", Attack(_card("8D")))
    assert game.seq == 1
    assert game.table == (TableSlot(attack=_card("8D")),)
    assert game.phase is Phase.ATTACK
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.thrower == "a"
    assert game.current_player == "a"
    assert _codes(game.hand("a")) == ["6S", "7H"]
    assert game.legal_actions("a") == (Pass(),)
    assert len(events) == 1
    assert events[0].type == "attack"
    assert events[0].player == "a"
    assert events[0].data == {"card": "8D", "throw_in": False}
    game.validate()


def test_pass_is_forbidden_with_empty_table() -> None:
    game = _game2({"a": ["6S", "7H"], "b": ["8S", "9S"]})
    before = game.to_dict()
    with pytest.raises(IllegalActionError):
        game.apply("a", Pass())
    with pytest.raises(IllegalActionError):
        game.apply("b", Pass())
    assert game.to_dict() == before
    assert game.seq == 0
    assert all(not isinstance(action, Pass) for player in game.players for action in game.legal_actions(player))


def test_attack_then_pass_opens_defense_for_defender() -> None:
    game = _game2({"a": ["6S", "7H", "8D"], "b": ["9S", "10S", "9D"]})
    game.apply("a", Attack(_card("6S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"

    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.thrower is None
    assert game.current_player == "b"
    assert game.defender == "b"
    assert game.legal_actions("a") == ()

    legal = game.legal_actions("b")
    assert Take() in legal
    defends = [action for action in legal if isinstance(action, Defend)]
    assert {(action.card.code, action.target.code) for action in defends} == {
        ("9S", "6S"),
        ("TS", "6S"),
    }
    assert not any(isinstance(action, (Attack, Pass, Transfer)) for action in legal)
    with pytest.raises(IllegalActionError):
        game.apply("b", Pass())
    with pytest.raises(IllegalActionError):
        game.apply("b", Attack(_card("9D")))
    game.validate()


def test_illegal_attacks_are_rejected() -> None:
    game = Game.from_setup(
        players=["a", "b", "c"],
        hands={
            "a": ["6S", "8D", "9H"],
            "b": ["10S", "7H", "8C"],
            "c": ["JS", "10D", "6C"],
        },
        attacker="a",
        defender="b",
    )
    # Не атакующий не может начинать ход; карты вне руки тоже отклоняются.
    with pytest.raises(IllegalActionError):
        game.apply("b", Attack(_card("10S")))
    with pytest.raises(IllegalActionError):
        game.apply("c", Attack(_card("JS")))
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("KS")))
    with pytest.raises(IllegalActionError):
        game.apply("a", Pass())

    game.apply("a", Attack(_card("6S")))
    assert game.thrower == "c"
    # Теперь подкидывает только c; a вне очереди. Карта не того достоинства тоже запрещена.
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("8D")))
    with pytest.raises(IllegalActionError):
        game.apply("c", Attack(_card("10D")))
    with pytest.raises(IllegalActionError):
        game.apply("c", Attack(_card("JS")))
    game.apply("c", Attack(_card("6C")))
    assert [slot.attack.code for slot in game.table] == ["6S", "6C"]
    assert game.thrower == "a"
    # Подкинуть карту иного достоинства нельзя и в свою очередь.
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("8D")))
    assert game.legal_actions("a") == (Pass(),)
    game.validate()


def _defend_game(attack: str, defender_cards: list[str], *, trump: str | None = "H", trump_card: str = "JH") -> Game:
    kwargs: dict[str, object] = {
        "players": ["a", "b"],
        "hands": {"a": [], "b": defender_cards},
        "attacker": "a",
        "defender": "b",
        "phase": Phase.DEFENSE,
        "table": [(attack, None)],
    }
    if trump is not None:
        kwargs["trump_suit"] = trump
        kwargs["trump_card"] = trump_card
    return Game.from_setup(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("attack", "defender_cards", "expected"),
    [
        ("8S", ["7S", "9S"], {"9S"}),
        ("8S", ["6H", "7H", "9S"], {"6H", "7H", "9S"}),
        ("8S", ["6D", "KC", "AD"], set()),
        ("8H", ["7H", "9H", "AS"], {"9H"}),
        ("6H", ["AS", "AD", "7H"], {"7H"}),
        ("AH", ["6H", "KH"], set()),
        ("8S", ["8H"], {"8H"}),
    ],
)
def test_legal_defenses_follow_beats_rules(attack: str, defender_cards: list[str], expected: set[str]) -> None:
    game = _defend_game(attack, defender_cards)
    legal = game.legal_actions("b")
    defends = {(action.card.code, action.target.code) for action in legal if isinstance(action, Defend)}
    assert defends == {(code, attack) for code in expected}
    assert Take() in legal
    assert all(isinstance(action, (Defend, Take)) for action in legal)
    for card_code in expected:
        assert card_code in {card.code for card in game.hand("b")}
    game.validate()


def test_trump_does_not_beat_a_higher_trump_and_plain_card_cannot_beat_trump() -> None:
    game = _defend_game("AH", ["KH", "6H", "AS", "AD"])
    defends = [action for action in game.legal_actions("b") if isinstance(action, Defend)]
    assert defends == []


def test_defend_without_target_selects_first_suitable_attack() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["10C"], "b": ["9H", "8D"]},
        attacker="a",
        defender="b",
        phase=Phase.DEFENSE,
        table=[("6S", None), ("7D", None)],
        trump_suit="H",
        trump_card="JH",
    )
    # 9H — козырь, он подходит к обеим атакам; выбирается первая слева (6S).
    events = game.apply("b", Defend(_card("9H")))
    assert game.table[0].defense == _card("9H")
    assert game.table[1].defense is None
    assert game.phase is Phase.DEFENSE
    assert _codes(game.hand("b")) == ["8D"]
    assert len(events) == 1
    assert events[0].type == "defend"
    assert events[0].data == {"card": "9H", "target": "6S"}

    events = game.apply("b", Defend(_card("8D")))
    assert events[0].data["target"] == "7D"
    assert game.table[1].defense == _card("8D")
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert game.legal_actions("b") == ()
    game.validate()


def test_defend_with_explicit_target_rejects_beaten_missing_and_wrong_card() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["10H"], "b": ["9D", "10S", "8C"]},
        attacker="a",
        defender="b",
        phase=Phase.DEFENSE,
        table=[("6S", "7S"), ("8D", None)],
        trump_suit="H",
        trump_card="JH",
    )
    legal = game.legal_actions("b")
    assert {(action.card.code, action.target.code) for action in legal if isinstance(action, Defend)} == {("9D", "8D")}
    before = game.to_dict()
    bad_actions = [
        Defend(_card("9D"), target=_card("6S")),  # цель уже побита
        Defend(_card("9D"), target=_card("10H")),  # такой атаки нет на столе
        Defend(_card("9D"), target=_card("7S")),  # это защитная карта, а не атака
        Defend(_card("8C"), target=_card("8D")),  # карта не бьёт цель
        Defend(_card("10S")),  # без target нечего бить: 6S уже побита
    ]
    for action in bad_actions:
        with pytest.raises(IllegalActionError):
            game.apply("b", action)
        assert game.to_dict() == before
        assert game.seq == 0
        game.validate()

    events = game.apply("b", Defend(_card("9D"), target=_card("8D")))
    assert events[0].data == {"card": "9D", "target": "8D"}
    assert game.table[1] == TableSlot(attack=_card("8D"), defense=_card("9D"))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert _codes(game.hand("b")) == ["TS", "8C"]
    game.validate()


def test_defend_requires_card_in_hand() -> None:
    game = _defend_game("8S", ["9S"])
    with pytest.raises(IllegalActionError):
        game.apply("b", Defend(_card("AS"), target=_card("8S")))
    with pytest.raises(IllegalActionError):
        game.apply("b", Defend(_card("AS")))
    assert _codes(game.hand("b")) == ["9S"]
    assert game.table[0].defense is None
    game.validate()


def test_defend_out_of_turn_is_rejected() -> None:
    game = Game.from_setup(
        players=["a", "b", "c"],
        hands={"a": ["8S", "6D"], "b": ["9S", "7H"], "c": ["10S", "8H"]},
        attacker="a",
        defender="b",
    )
    # Защищаться нельзя, пока идёт фаза атаки.
    with pytest.raises(IllegalActionError):
        game.apply("b", Defend(_card("9S"), target=_card("8S")))
    game.apply("a", Attack(_card("8S")))
    assert game.thrower == "c"
    game.apply("c", Pass())
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "b"

    # Атакующий и третий игрок не могут бить вместо защищающегося.
    with pytest.raises(IllegalActionError):
        game.apply("a", Defend(_card("6D"), target=_card("8S")))
    with pytest.raises(IllegalActionError):
        game.apply("c", Defend(_card("10S"), target=_card("8S")))
    assert game.table[0].defense is None
    game.apply("b", Defend(_card("9S"), target=_card("8S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    game.validate()


def test_all_beaten_returns_to_attack_and_all_passes_close_bout() -> None:
    game = _game2({"a": ["8S", "6D"], "b": ["9S", "7H", "6C"]})
    assert game.discard_count == 36 - 5
    game.apply("a", Attack(_card("8S")))
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    events = game.apply("b", Defend(_card("9S")))
    assert game.table == (TableSlot(attack=_card("8S"), defense=_card("9S")),)
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert _passed(game) == set()
    assert game.legal_actions("a") == (Pass(),)
    assert not any(isinstance(action, Attack) for action in game.legal_actions("a"))
    assert not any(event.type == "bout_done" for event in events)
    assert game.discard_count == 36 - 5

    events = game.apply("a", Pass())
    assert any(event.type == "bout_done" for event in events)
    assert game.table == ()
    assert game.discard_count == 36 - 5 + 2
    discard = {Card.from_code(code) for code in game.to_dict()["discard"]}
    assert _card("8S") in discard and _card("9S") in discard
    assert _codes(game.hand("a")) == ["6D"]
    assert _codes(game.hand("b")) == ["6C", "7H"]
    assert game.phase is Phase.ATTACK
    assert game.bout == 2
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    assert game.current_player == "b"
    assert game.finished_players == ()
    assert game.is_over is False
    game.validate()


def test_after_all_beaten_attacker_may_throw_in_rank_of_defense_card() -> None:
    game = _game2({"a": ["8S", "6D", "9D"], "b": ["9S", "7H", "6C"]})
    game.apply("a", Attack(_card("8S")))
    game.apply("a", Pass())
    game.apply("b", Defend(_card("9S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    legal = game.legal_actions("a")
    # 9D подходит: девятка уже есть на столе как защитная карта. 6D — нет.
    assert set(legal) == {Attack(_card("9D")), Pass()}

    events = game.apply("a", Attack(_card("9D")))
    assert events[0].type == "attack"
    assert events[0].data == {"card": "9D", "throw_in": True}
    assert [slot.attack.code for slot in game.table] == ["8S", "9D"]
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert _codes(game.hand("a")) == ["6D"]

    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "b"
    # 7H и 6C не бьют 9D; остаётся только взять.
    assert game.legal_actions("b") == (Take(),)
    game.validate()


# ---------------------------------------------------------------------------
# Подкидывание, лимиты, очередь в 3-player
# ---------------------------------------------------------------------------
def test_throw_in_rank_matches_any_card_on_table_including_defense() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["7H", "6D", "9C", "AS", "8C", "7C"], "b": ["10H", "JH"]},
        attacker="a",
        defender="b",
        phase="attack",
        thrower="a",
        table=[("6S", "7S"), ("9D", None)],
        bout=2,
    )
    legal = game.legal_actions("a")
    attacks = {action.card.code for action in legal if isinstance(action, Attack)}
    assert attacks == {"7H", "6D", "9C", "7C"}
    assert Pass() in legal
    assert Attack(_card("AS")) not in legal
    assert Attack(_card("8C")) not in legal

    events = game.apply("a", Attack(_card("7H")))
    assert events[0].data == {"card": "7H", "throw_in": True}
    assert [slot.attack.code for slot in game.table] == ["6S", "9D", "7H"]
    assert game.thrower == "a"
    assert game.phase is Phase.ATTACK
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("AS")))
    game.validate()


def test_default_first_bout_limit_is_five_cards() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={
            "a": ["8C", "9S", "9C", "9D", "9H", "10S"],
            "b": ["6S", "6C", "6D", "6H", "10C", "10D"],
        },
        attacker="a",
        defender="b",
        phase="attack",
        thrower="a",
        bout=1,
        table=[("7S", None), ("7C", None), ("7D", None), ("7H", None), ("8S", None)],
    )
    # 8C подходит по рангу, у защищающегося 6 карт, но лимит первого кона уже достигнут.
    assert game.legal_actions("a") == (Pass(),)
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("8C")))
    game.validate()


def test_custom_first_bout_limit_blocks_extra_throw_in() -> None:
    rules = RuleVariant(max_throw_in_first_bout=2, max_throw_in_later_bouts=3)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["6S", "6C", "6D", "7S"], "b": ["7C", "8C", "9C", "10C"]},
        attacker="a",
        defender="b",
        phase="attack",
        thrower="a",
        bout=1,
        table=[("6H", None)],
    )
    legal = game.legal_actions("a")
    assert {action.card.code for action in legal if isinstance(action, Attack)} == {"6S", "6C", "6D"}
    assert Pass() in legal
    game.apply("a", Attack(_card("6S")))
    assert len(game.table) == 2
    assert game.legal_actions("a") == (Pass(),)
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("6C")))
    game.validate()


def test_custom_later_bout_limit_blocks_extra_throw_in() -> None:
    rules = RuleVariant(max_throw_in_first_bout=2, max_throw_in_later_bouts=3)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["6S", "6C", "6D", "7S"], "b": ["7C", "8C", "9C", "10C"]},
        attacker="a",
        defender="b",
        phase="attack",
        thrower="a",
        bout=2,
        table=[("6H", None), ("9D", None)],
    )
    legal = game.legal_actions("a")
    assert {action.card.code for action in legal if isinstance(action, Attack)} == {"6S", "6C", "6D"}
    assert Pass() in legal
    game.apply("a", Attack(_card("6S")))
    assert len(game.table) == 3
    assert game.legal_actions("a") == (Pass(),)
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("6C")))
    game.validate()


@pytest.mark.parametrize(
    ("defender_hand", "can_throw_in"),
    [(["9S"], False), (["9S", "10H"], True)],
)
def test_throw_in_blocked_when_defender_has_no_spare_cards(defender_hand: list[str], can_throw_in: bool) -> None:
    game = _game2(
        {"a": ["6D", "7H", "8D"], "b": defender_hand},
        phase="attack",
        thrower="a",
        table=[("6S", None)],
    )
    legal = game.legal_actions("a")
    if can_throw_in:
        assert set(legal) == {Attack(_card("6D")), Pass()}
    else:
        assert legal == (Pass(),)
        with pytest.raises(IllegalActionError):
            game.apply("a", Attack(_card("6D")))
    game.validate()


def test_three_player_throw_in_order_and_passed_reset() -> None:
    game = Game.from_setup(
        players=["a", "b", "c"],
        hands={
            "a": ["6S", "6D", "6C", "9D"],
            "b": ["7S", "8S", "9S", "10S"],
            "c": ["6H", "8D", "10H", "JH"],
        },
        attacker="a",
        defender="b",
    )
    # Первую атаку делает только основной атакующий, пасовать на пустом столе нельзя.
    assert {action.card.code for action in game.legal_actions("a") if isinstance(action, Attack)} == {
        "6S",
        "6D",
        "6C",
        "9D",
    }
    assert Pass() not in game.legal_actions("a")
    assert game.legal_actions("b") == ()
    assert game.legal_actions("c") == ()

    game.apply("a", Attack(_card("6S")))
    assert game.thrower == "c"
    assert set(game.legal_actions("c")) == {Attack(_card("6H")), Pass()}
    assert game.legal_actions("a") == ()

    game.apply("c", Pass())
    assert game.thrower == "a"
    assert _passed(game) == {"c"}
    assert {action.card.code for action in game.legal_actions("a") if isinstance(action, Attack)} == {
        "6D",
        "6C",
    }
    assert Pass() in game.legal_actions("a")

    # Новая атака сбрасывает пас c: он снова получает право подкинуть/спасовать.
    game.apply("a", Attack(_card("6D")))
    assert game.thrower == "c"
    assert _passed(game) == set()
    assert set(game.legal_actions("c")) == {Attack(_card("6H")), Pass()}
    assert [slot.attack.code for slot in game.table] == ["6S", "6D"]

    game.apply("c", Pass())
    assert game.thrower == "a"
    assert _passed(game) == {"c"}
    game.apply("a", Attack(_card("6C")))
    assert game.thrower == "c"
    assert _passed(game) == set()
    assert [slot.attack.code for slot in game.table] == ["6S", "6D", "6C"]
    assert set(game.legal_actions("c")) == {Attack(_card("6H")), Pass()}

    game.apply("c", Pass())
    assert game.thrower == "a"
    assert _passed(game) == {"c"}
    assert game.legal_actions("a") == (Pass(),)
    game.apply("a", Pass())

    assert game.phase is Phase.DEFENSE
    assert game.defender == "b"
    assert game.thrower is None
    assert game.current_player == "b"
    assert _passed(game) == set()
    assert game.bout == 1
    assert _codes(game.hand("a")) == ["9D"]
    assert _codes(game.hand("c")) == ["8D", "6H", "TH", "JH"]
    assert _codes(game.hand("b")) == ["7S", "8S", "9S", "TS"]
    game.validate()


# ---------------------------------------------------------------------------
# Взятие
# ---------------------------------------------------------------------------
def test_take_collects_all_table_cards_and_clears_table_then_roles() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["10H", "JH", "JD"], "b": ["10S", "KC"]},
        attacker="a",
        defender="b",
        phase="defense",
        table=[("6S", "8S"), ("9D", None)],
    )
    initial_discard = game.discard_count
    discard_codes = set(game.to_dict()["discard"])
    assert game.legal_actions("b") == (Take(),)

    events = game.apply("b", Take())
    assert events[0].type == "take"
    assert events[0].player == "b"
    assert events[0].data == {"cards": ["6S", "8S", "9D"]}
    assert not any(event.type == "bout_done" for event in events)

    # Защищающийся забирает и атаки, и уже сыгранные защиты.
    assert game.table == ()
    assert {card.code for card in game.hand("b")} == {"6S", "8S", "9D", "TS", "KC"}
    assert len(game.hand("b")) == 5
    assert {card.code for card in game.hand("a")} == {"TH", "JH", "JD"}
    assert game.discard_count == initial_discard
    assert set(game.to_dict()["discard"]) == discard_codes

    assert game.phase is Phase.ATTACK
    assert game.bout == 2
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.thrower == "a"
    assert game.current_player == "a"
    assert game.is_over is False
    game.validate()


def test_take_only_allowed_for_defender_in_defense_phase() -> None:
    game = _game2({"a": ["7S", "8D"], "b": ["9S", "10D"]}, phase="defense", table=[("6S", None)])
    assert game.legal_actions("a") == ()
    with pytest.raises(IllegalActionError):
        game.apply("a", Take())
    assert game.table == (TableSlot(attack=_card("6S")),)

    game.apply("b", Defend(_card("9S")))
    assert game.phase is Phase.ATTACK
    assert game.defender == "b"
    with pytest.raises(IllegalActionError):
        game.apply("b", Take())
    with pytest.raises(IllegalActionError):
        game.apply("a", Take())
    game.validate()


def test_take_draws_players_to_six_with_attacker_drawing_first() -> None:
    game = _game2(
        {
            "a": ["6S", "7H", "8H", "9H", "10H", "JH"],
            "b": ["9S", "7C", "8C", "9C"],
        },
        deck=["10S", "10C", "JD", "QD", "KD"],
    )
    initial_discard = game.discard_count
    assert initial_discard == 36 - 15
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())
    events = game.apply("b", Take())
    assert any(event.type == "draw" for event in events)
    draw_event = next(event for event in events if event.type == "draw")
    assert draw_event.data == {"drawn": 2, "deck_count": 3}

    # После взятия атакующий (a) добрал первым, защищающийся-взявший (b) — вторым.
    assert {card.code for card in game.hand("a")} == {"7H", "8H", "9H", "TH", "JH", "TS"}
    assert {card.code for card in game.hand("b")} == {"6S", "9S", "7C", "8C", "9C", "TC"}
    assert len(game.hand("a")) == 6
    assert len(game.hand("b")) == 6
    assert _deck(game) == [_card("JD"), _card("QD"), _card("KD")]
    assert game.deck_count == 3
    assert game.discard_count == initial_discard
    assert game.table == ()
    assert game.bout == 2
    assert game.phase is Phase.ATTACK
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.thrower == "a"
    assert game.is_over is False
    game.validate()


def test_three_player_take_sets_next_attacker_after_taker() -> None:
    game = Game.from_setup(
        players=["a", "b", "c"],
        hands={
            "a": ["7H", "8H"],
            "b": ["9S", "9D", "10D"],
            "c": ["10H", "JH", "JD"],
        },
        attacker="a",
        defender="b",
        phase="defense",
        table=[("6S", None)],
    )
    game.apply("b", Take())
    assert game.table == ()
    assert {card.code for card in game.hand("b")} == {"6S", "9S", "9D", "TD"}
    assert game.bout == 2
    assert game.phase is Phase.ATTACK
    assert game.attacker == "c"
    assert game.defender == "a"
    assert game.thrower == "c"
    assert game.current_player == "c"
    # После взятия партия продолжается: новый атакующий может начать кон.
    assert set(game.legal_actions("c")) == {
        Attack(_card("TH")),
        Attack(_card("JH")),
        Attack(_card("JD")),
    }
    assert game.finished_players == ()
    game.validate()


# ---------------------------------------------------------------------------
# Конец кона, добор, выход игроков, итог
# ---------------------------------------------------------------------------
def test_successful_defense_moves_cards_to_discard_and_sets_next_attacker() -> None:
    game = _game2({"a": ["6S", "8D", "9D"], "b": ["9S", "10S", "6D"]})
    initial_discard = game.discard_count
    assert initial_discard == 36 - 6
    game.apply("a", Attack(_card("6S")))
    game.apply("a", Pass())
    game.apply("b", Defend(_card("9S")))
    assert game.table == (TableSlot(attack=_card("6S"), defense=_card("9S")),)
    assert game.discard_count == initial_discard

    events = game.apply("a", Pass())
    assert any(event.type == "bout_done" for event in events)
    assert not any(event.type == "draw" for event in game.event_log)
    assert game.table == ()
    assert game.discard_count == initial_discard + 2
    discard = {Card.from_code(code) for code in game.to_dict()["discard"]}
    assert _card("6S") in discard and _card("9S") in discard
    assert _codes(game.hand("a")) == ["8D", "9D"]
    assert _codes(game.hand("b")) == ["TS", "6D"]
    assert game.phase is Phase.ATTACK
    assert game.bout == 2
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    assert game.current_player == "b"
    assert game.finished_players == ()
    game.validate()


def test_defender_who_runs_out_after_success_leaves_and_game_continues() -> None:
    game = Game.from_setup(
        players=["a", "b", "c"],
        hands={"a": ["6S", "AH"], "b": ["8S"], "c": ["7H"]},
        attacker="a",
        defender="b",
    )
    game.apply("a", Attack(_card("6S")))
    assert game.thrower == "c"
    game.apply("c", Pass())
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    game.apply("b", Defend(_card("8S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert _codes(game.hand("b")) == []
    assert game.finished_players == ()
    game.apply("a", Pass())
    assert game.thrower == "c"
    game.apply("c", Pass())

    assert game.finished_players == ("b",)
    assert game.hand("b") == ()
    assert game.legal_actions("b") == ()
    assert game.view("b")["you_finished"] is True
    assert game.table == ()
    assert game.is_over is False
    assert game.bout == 2
    assert game.phase is Phase.ATTACK
    # Защищавшийся вышел, поэтому атакует следующий активный после него (c).
    assert game.attacker == "c"
    assert game.defender == "a"
    assert game.thrower == "c"
    assert _codes(game.hand("a")) == ["AH"]
    assert _codes(game.hand("c")) == ["7H"]
    assert {card.code for card in game.hand("c")} == {"7H"}
    game.validate()


def test_player_without_cards_mid_bout_is_not_finished_until_draw() -> None:
    game = _game2({"a": ["6S"], "b": ["7S", "8H", "9H"]}, deck=["TD", "JD", "QD"])
    initial_discard = game.discard_count
    game.apply("a", Attack(_card("6S")))
    assert _codes(game.hand("a")) == []
    assert "a" not in game.finished_players
    assert game.legal_actions("a") == (Pass(),)
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    game.apply("b", Defend(_card("7S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert _codes(game.hand("a")) == []
    assert game.legal_actions("a") == (Pass(),)
    game.apply("a", Pass())

    # Игрок без карт ещё не вышел: он добрал три карты из колоды.
    assert "a" not in game.finished_players
    assert "b" not in game.finished_players
    assert _codes(game.hand("a")) == ["TD", "JD", "QD"]
    assert _codes(game.hand("b")) == ["8H", "9H"]
    assert game.deck_count == 0
    assert game.discard_count == initial_discard + 2
    assert game.is_over is False
    assert game.bout == 2
    assert game.phase is Phase.ATTACK
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    game.validate()


def test_last_player_with_cards_becomes_fool_and_result() -> None:
    game = _finished_fool_game()
    assert game.phase is Phase.FINISHED
    assert game.is_over is True
    assert game.fool_id == "a"
    assert game.finished_players == ("b",)
    assert _codes(game.hand("a")) == ["7H"]
    assert game.hand("b") == ()
    assert game.attacker is None
    assert game.defender is None
    assert game.thrower is None
    assert game.current_player is None
    assert game.table == ()
    assert game.legal_actions("a") == ()
    with pytest.raises(IllegalActionError):
        game.apply("a", Attack(_card("7H")))
    with pytest.raises(IllegalActionError):
        game.apply("b", Pass())

    result = game.result()
    assert result == {
        "is_over": True,
        "fool": "a",
        "fool_name": "a",
        "is_draw": False,
        "winners": ["b"],
        "finished": ["b"],
        "players": [
            {"id": "a", "name": "a", "cards_left": 1, "finished": False},
            {"id": "b", "name": "b", "cards_left": 0, "finished": True},
        ],
        "revealed_hands": {"a": ["7H"]},
        "aborted": False,
        "reason": "finished",
    }
    game.validate()


def test_draw_when_attacker_and_defender_run_out_simultaneously() -> None:
    game = _finished_draw_game()
    assert game.phase is Phase.FINISHED
    assert game.is_over is True
    assert game.fool_id is None
    assert game.finished_players == ("a", "b")
    assert game.hand("a") == () and game.hand("b") == ()
    assert game.attacker is None and game.defender is None and game.thrower is None
    assert game.current_player is None
    assert game.table == ()
    assert game.discard_count == 36
    assert {card.code for card in _deck(game)} == set()
    result = game.result()
    assert result["is_over"] is True
    assert result["is_draw"] is True
    assert result["fool"] is None
    assert result["fool_name"] is None
    assert result["winners"] == []
    assert result["finished"] == ["a", "b"]
    assert result["revealed_hands"] == {}
    assert all(player["cards_left"] == 0 and player["finished"] for player in result["players"])
    game.validate()


def test_finished_game_rejects_all_actions_without_state_change() -> None:
    game = _finished_draw_game()
    before = game.to_dict()
    for player in game.players:
        assert game.legal_actions(player) == ()
        assert game.view(player)["legal_actions"] == []
        for action in (Pass(), Take(), SwapTrump()):
            with pytest.raises(IllegalActionError):
                game.apply(player, action)
    assert game.to_dict() == before
    assert game.seq == before["seq"]
    with pytest.raises(UnknownPlayerError):
        game.apply("zzz", Pass())
    game.validate()


# ---------------------------------------------------------------------------
# Перевод хода
# ---------------------------------------------------------------------------
def _transfer_position(
    hands: dict[str, list[str]],
    *,
    table: list[tuple[str, str | None]],
    players: tuple[str, ...] = ("a", "b"),
    attacker: str = "a",
    defender: str = "b",
    bout: int = 2,
    rules: RuleVariant | None = None,
) -> Game:
    return Game.from_setup(
        rules=rules if rules is not None else RuleVariant(transfer_enabled=True),
        players=list(players),
        hands=hands,
        attacker=attacker,
        defender=defender,
        phase=Phase.DEFENSE,
        bout=bout,
        table=table,
    )


def _transfer_three_hands() -> dict[str, list[str]]:
    return {
        "a": ["8D", "9D", "7C", "JD"],
        "b": ["6H", "6C", "TD"],
        "c": ["6D", "7D", "8C"],
    }


@pytest.mark.parametrize(
    ("rules", "bout"),
    [(RuleVariant(), 2), (RuleVariant(transfer_enabled=True), 1)],
    ids=["disabled", "first_bout"],
)
def test_transfer_unavailable_when_disabled_or_in_first_bout(rules: RuleVariant, bout: int) -> None:
    game = _transfer_position(
        {"a": ["8D", "10C"], "b": ["6H", "9D", "10D"]},
        table=[("6S", None)],
        bout=bout,
        rules=rules,
    )
    # 6H подошла бы по достоинству, у следующего игрока достаточно карт — но перевод запрещён.
    legal = game.legal_actions("b")
    assert not any(isinstance(action, Transfer) for action in legal)
    assert legal == (Take(),)
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6H")))
    game.validate()


def test_transfer_in_three_player_game_changes_roles_and_old_defender_can_throw() -> None:
    game = _transfer_position(_transfer_three_hands(), table=[("6S", None)], players=("a", "b", "c"))
    assert set(game.legal_actions("b")) == {Take(), Transfer(_card("6H")), Transfer(_card("6C"))}
    assert game.legal_actions("a") == ()
    assert game.legal_actions("c") == ()

    events = game.apply("b", Transfer(_card("6H")))
    assert events[0].type == "transfer"
    assert events[0].player == "b"
    assert events[0].data == {"card": "6H", "new_defender": "c"}
    assert _codes(game.hand("b")) == ["6C", "TD"]
    assert _codes(game.hand("a")) == ["7C", "8D", "9D", "JD"]
    assert _codes(game.hand("c")) == ["8C", "6D", "7D"]
    assert [slot.to_dict() for slot in game.table] == [
        {"attack": "6S", "defense": None},
        {"attack": "6H", "defense": None},
    ]
    assert game.phase is Phase.ATTACK
    assert game.attacker == "a"
    assert game.defender == "c"
    assert game.thrower == "a"
    assert game.current_player == "a"
    assert game.bout == 2
    assert _passed(game) == set()
    assert game.seq == 1
    assert game.legal_actions("a") == (Pass(),)
    assert game.legal_actions("b") == ()
    game.validate()

    # После паса основного атакующего бывший защищающийся (b) снова может подкинуть.
    game.apply("a", Pass())
    assert game.phase is Phase.ATTACK
    assert game.thrower == "b"
    assert set(game.legal_actions("b")) == {Attack(_card("6C")), Pass()}
    game.apply("b", Pass())

    assert game.phase is Phase.DEFENSE
    assert game.defender == "c"
    assert game.thrower is None
    assert game.current_player == "c"
    assert _passed(game) == set()
    # Новый защищающийся тоже может перевести ход (цепочка).
    assert set(game.legal_actions("c")) == {Take(), Transfer(_card("6D"))}
    game.validate()


def test_transfer_chain_in_three_player_game() -> None:
    game = _transfer_position(_transfer_three_hands(), table=[("6S", None)], players=("a", "b", "c"))
    game.apply("b", Transfer(_card("6H")))
    game.apply("a", Pass())
    game.apply("b", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "c"
    game.apply("c", Transfer(_card("6D")))

    assert [slot.attack.code for slot in game.table] == ["6S", "6H", "6D"]
    assert all(slot.defense is None for slot in game.table)
    assert _codes(game.hand("c")) == ["8C", "7D"]
    assert game.phase is Phase.ATTACK
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    assert game.bout == 2
    assert _passed(game) == set()
    assert set(game.legal_actions("b")) == {Attack(_card("6C")), Pass()}
    game.validate()

    game.apply("b", Pass())
    assert game.thrower == "c"
    assert game.legal_actions("c") == (Pass(),)
    game.apply("c", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "a"
    assert game.thrower is None
    assert _passed(game) == set()
    assert any(isinstance(action, Defend) for action in game.legal_actions("a"))

    game.apply("a", Take())
    assert game.table == ()
    assert len(game.hand("a")) == 7
    assert len(game.hand("b")) == 2
    assert len(game.hand("c")) == 2
    assert game.bout == 3
    assert game.phase is Phase.ATTACK
    assert game.attacker == "b"
    assert game.defender == "c"
    assert game.thrower == "b"
    assert game.is_over is False
    game.validate()


def test_transfer_in_two_player_game_swaps_roles() -> None:
    game = _transfer_position(
        {"a": ["8D", "9D", "7C", "JD"], "b": ["6H", "6C", "TD"]},
        table=[("6S", None)],
    )
    assert {action.card.code for action in game.legal_actions("b") if isinstance(action, Transfer)} == {
        "6H",
        "6C",
    }
    game.apply("b", Transfer(_card("6H")))

    assert [slot.attack.code for slot in game.table] == ["6S", "6H"]
    assert _codes(game.hand("b")) == ["6C", "TD"]
    assert game.phase is Phase.ATTACK
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    assert game.current_player == "b"
    assert game.bout == 2
    assert set(game.legal_actions("b")) == {Attack(_card("6C")), Pass()}
    assert game.legal_actions("a") == ()

    # Бывший защищающийся теперь атакующий: в фазе атаки переводить ход нельзя.
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6C")))
    game.apply("b", Attack(_card("6C")))
    assert [slot.attack.code for slot in game.table] == ["6S", "6H", "6C"]
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.legal_actions("b") == (Pass(),)
    game.apply("b", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "a"
    assert game.attacker == "b"
    assert (Defend(_card("7C"), target=_card("6C"))) in game.legal_actions("a")
    game.validate()


def test_transfer_forbidden_after_any_card_has_been_beaten() -> None:
    game = _transfer_position(
        {"a": ["8C", "9C", "JC"], "b": ["6D", "9D", "10D"]},
        table=[("6S", "7S"), ("6H", None)],
    )
    # Атаки одного ранга (6), но одна уже побита — перевод запрещён.
    assert game.legal_actions("b") == (Take(),)
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6D")))
    game.validate()


@pytest.mark.parametrize(
    ("c_cards", "transfer_allowed"),
    [(["7D"], False), (["7D", "8C"], True)],
    ids=["one_card", "two_cards"],
)
def test_transfer_requires_enough_cards_in_new_defenders_hand(c_cards: list[str], transfer_allowed: bool) -> None:
    game = _transfer_position(
        {"a": ["8D", "9D", "10D"], "b": ["6H", "10C"], "c": c_cards},
        table=[("6S", None)],
        players=("a", "b", "c"),
    )
    legal = game.legal_actions("b")
    assert any(isinstance(action, Transfer) for action in legal) is transfer_allowed
    if transfer_allowed:
        assert Transfer(_card("6H")) in legal
        game.apply("b", Transfer(_card("6H")))
        assert game.defender == "c"
        assert game.attacker == "a"
        game.validate()
    else:
        with pytest.raises(IllegalActionError):
            game.apply("b", Transfer(_card("6H")))
        game.validate()


@pytest.mark.parametrize(
    ("later_limit", "transfer_allowed"),
    [(2, False), (3, True)],
    ids=["limit_reached", "limit_boundary"],
)
def test_transfer_respects_table_limit(later_limit: int, transfer_allowed: bool) -> None:
    rules = RuleVariant(transfer_enabled=True, max_throw_in_later_bouts=later_limit)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["8C", "10C", "JC"], "b": ["6D", "9D"]},
        attacker="a",
        defender="b",
        phase="defense",
        bout=2,
        table=[("6S", None), ("6H", None)],
    )
    legal = game.legal_actions("b")
    assert any(isinstance(action, Transfer) for action in legal) is transfer_allowed
    if transfer_allowed:
        # Второй кон: лимит 3, на столе 2 карты — перевод даёт ровно 3.
        assert Transfer(_card("6D")) in legal
        game.apply("b", Transfer(_card("6D")))
        assert len(game.table) == 3
        assert game.defender == "a"
        assert game.thrower == "b"
        game.validate()
    else:
        with pytest.raises(IllegalActionError):
            game.apply("b", Transfer(_card("6D")))
        assert len(game.table) == 2
        game.validate()


def test_transfer_requires_all_attacks_of_same_rank() -> None:
    game = _transfer_position(
        {"a": ["8C", "9C", "10C"], "b": ["6D", "7D", "9D"]},
        table=[("6S", None), ("7H", None)],
    )
    # У b есть и 6D, и 7D, но атаки на столе разного достоинства.
    assert game.legal_actions("b") == (Take(),)
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6D")))
    game.validate()


def test_transfer_card_must_be_in_hand_and_match_table_rank() -> None:
    game = _transfer_position(_transfer_three_hands(), table=[("6S", None)], players=("a", "b", "c"))
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6D")))  # 6D есть только у c
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("TD")))  # ранг 10 отсутствует на столе
    assert game.table == (TableSlot(attack=_card("6S")),)
    assert _codes(game.hand("b")) == ["6C", "TD", "6H"]
    assert game.legal_actions("b") == (
        Take(),
        Transfer(_card("6C")),
        Transfer(_card("6H")),
    )
    game.validate()


def test_transfer_allowed_only_for_defender_in_defense_phase() -> None:
    game = _transfer_position(_transfer_three_hands(), table=[("6S", None)], players=("a", "b", "c"))
    for player, card in (("a", "8D"), ("c", "6D")):
        assert not any(isinstance(action, Transfer) for action in game.legal_actions(player))
        with pytest.raises(IllegalActionError):
            game.apply(player, Transfer(_card(card)))
    # b — законный защищающийся; после перевода фаза атаки, и b больше не защищающийся.
    game.apply("b", Transfer(_card("6H")))
    assert game.phase is Phase.ATTACK
    assert game.defender == "c"
    with pytest.raises(IllegalActionError):
        game.apply("b", Transfer(_card("6C")))
    game.validate()


# ---------------------------------------------------------------------------
# Обмен козыря
# ---------------------------------------------------------------------------
def _swap_base(
    *,
    rules: RuleVariant | None = None,
    players: tuple[str, ...] = ("a", "b", "c"),
    hands: dict[str, list[str]] | None = None,
    attacker: str = "a",
    defender: str = "b",
    deck: list[str] | None = None,
) -> Game:
    return Game.from_setup(
        rules=rules if rules is not None else RuleVariant(trump_swap_enabled=True),
        players=list(players),
        hands=hands
        if hands is not None
        else {
            "a": ["6S", "7S", "8S", "9S", "10S", "JS"],
            "b": ["6H", "8D"],
            "c": ["9D"],
        },
        attacker=attacker,
        defender=defender,
        deck=deck if deck is not None else ["10H", "JH"],
    )


def test_swap_trump_disabled_by_default() -> None:
    game = _swap_base(rules=RuleVariant())
    assert game.trump_suit is Suit.HEARTS
    assert game.trump_card == _card("JH")
    assert game.deck_count == 2
    for player in game.players:
        assert not any(isinstance(action, SwapTrump) for action in game.legal_actions(player))
    assert game.legal_actions("b") == ()
    with pytest.raises(IllegalActionError):
        game.apply("b", SwapTrump())
    assert game.seq == 0
    assert game.trump_swapped is False
    game.validate()


def test_swap_trump_by_lowest_holder_who_is_not_attacker() -> None:
    game = _swap_base()
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.trump_card == _card("JH")
    assert _codes(game.hand("b")) == ["8D", "6H"]
    # b — защищающийся, но именно он владелец младшего козыря 6H.
    assert game.legal_actions("b") == (SwapTrump(),)
    assert not any(isinstance(action, SwapTrump) for action in game.legal_actions("a"))
    assert game.legal_actions("c") == ()

    events = game.apply("b", SwapTrump())
    assert len(events) == 1
    assert events[0].type == "swap_trump"
    assert events[0].player == "b"
    assert events[0].data == {"gave": "6H", "received": "JH"}
    assert game.trump_swapped is True
    assert game.trump_suit is Suit.HEARTS
    assert game.trump_card == _card("6H")
    assert _deck(game) == [_card("TH"), _card("6H")]
    assert _codes(game.hand("b")) == ["8D", "JH"]
    assert _codes(game.hand("a")) == ["6S", "7S", "8S", "9S", "TS", "JS"]
    assert _codes(game.hand("c")) == ["9D"]
    assert game.deck_count == 2
    assert game.attacker == "a"
    assert game.defender == "b"
    assert game.thrower == "a"
    assert game.phase is Phase.ATTACK
    assert game.bout == 1
    assert game.table == ()
    assert game.seq == 1
    assert game.legal_actions("b") == ()
    game.validate()

    # Обмен доступен только один раз.
    with pytest.raises(IllegalActionError):
        game.apply("b", SwapTrump())
    # После первой атаки обмен тоже уже недоступен.
    assert Attack(_card("6S")) in game.legal_actions("a")
    game.apply("a", Attack(_card("6S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "c"
    assert game.table[0].attack == _card("6S")
    for player in game.players:
        assert not any(isinstance(action, SwapTrump) for action in game.legal_actions(player))
    with pytest.raises(IllegalActionError):
        game.apply("b", SwapTrump())
    game.validate()


def test_swap_trump_by_non_attacker_non_defender_third_player() -> None:
    game = _swap_base(attacker="c", defender="a")
    assert game.attacker == "c"
    assert game.defender == "a"
    assert game.legal_actions("b") == (SwapTrump(),)
    assert game.legal_actions("a") == ()
    game.apply("b", SwapTrump())
    assert game.attacker == "c"
    assert game.defender == "a"
    assert game.thrower == "c"
    assert game.phase is Phase.ATTACK
    assert game.trump_card == _card("6H")
    # Игра идёт обычным образом: атакующий c (у него 9D) может атаковать.
    assert Attack(_card("9D")) in game.legal_actions("c")
    game.apply("c", Attack(_card("9D")))
    assert game.defender == "a"
    assert game.table[0].attack == _card("9D")
    game.validate()


def test_only_lowest_trump_holder_can_swap() -> None:
    game = _swap_base(
        players=("a", "b"),
        hands={"a": ["8H", "6S", "7S"], "b": ["6H", "9D"]},
    )
    # У a есть козырь 8H, но младший козырь (6H) у b.
    assert game.legal_actions("b") == (SwapTrump(),)
    assert not any(isinstance(action, SwapTrump) for action in game.legal_actions("a"))
    with pytest.raises(IllegalActionError):
        game.apply("a", SwapTrump())
    assert game.trump_swapped is False
    assert _codes(game.hand("b")) == ["9D", "6H"]
    game.apply("b", SwapTrump())
    assert game.trump_card == _card("6H")
    assert _codes(game.hand("b")) == ["9D", "JH"]
    game.validate()


def test_swap_unavailable_when_lowest_trump_is_not_below_trump_card() -> None:
    game = _swap_base(
        players=("a", "b"),
        hands={"a": ["7H", "8S"], "b": ["9D", "10C"]},
        attacker="b",
        defender="a",
        deck=["JH", "6H"],
    )
    # Козырная карта колоды — 6H; младший козырь на руках — 7H (у a), он старше.
    assert game.trump_card == _card("6H")
    assert game.trump_suit is Suit.HEARTS
    assert game.legal_actions("a") == ()
    for player in game.players:
        assert not any(isinstance(action, SwapTrump) for action in game.legal_actions(player))
    with pytest.raises(IllegalActionError):
        game.apply("a", SwapTrump())
    assert game.trump_swapped is False
    game.validate()


def test_swap_unavailable_when_no_player_holds_a_trump() -> None:
    game = _swap_base(
        players=("a", "b"),
        hands={"a": ["9C", "7S"], "b": ["8S", "9S"]},
        attacker="a",
        defender="b",
        deck=["10D", "JH"],
    )
    assert game.trump_card == _card("JH")
    assert game.trump_suit is Suit.HEARTS
    assert {action.card.code for action in game.legal_actions("a") if isinstance(action, Attack)} == {
        "9C",
        "7S",
    }
    for player in game.players:
        assert not any(isinstance(action, SwapTrump) for action in game.legal_actions(player))
    with pytest.raises(IllegalActionError):
        game.apply("a", SwapTrump())
    assert game.trump_swapped is False
    game.validate()


def test_swap_unavailable_after_first_attack_when_attacker_holds_lowest_trump() -> None:
    game = _swap_base(
        players=("a", "b"),
        hands={
            "a": ["6H", "8S", "9D", "10C", "JS", "QC"],
            "b": ["7H", "7S", "10D", "JD", "QS", "KC"],
        },
        attacker="a",
        defender="b",
        deck=["8H", "9H"],
    )
    assert game.trump_card == _card("9H")
    initial = game.legal_actions("a")
    assert sum(isinstance(action, Attack) for action in initial) == 6
    assert SwapTrump() in initial
    game.apply("a", Attack(_card("8S")))
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert game.table[0].attack == _card("8S")
    assert game.legal_actions("a") == (Pass(),)
    for player in game.players:
        assert not any(isinstance(action, SwapTrump) for action in game.legal_actions(player))
    with pytest.raises(IllegalActionError):
        game.apply("a", SwapTrump())
    assert game.trump_swapped is False
    game.validate()


def test_swap_trump_with_52_card_deck() -> None:
    rules = RuleVariant(trump_swap_enabled=True, deck_size=52)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["2H", "3S"], "b": ["4D", "5C"]},
        attacker="b",
        defender="a",
        deck=["AS", "KS", "QS", "JS", "10H"],
    )
    assert game.trump_suit is Suit.HEARTS
    assert game.trump_card == _card("TH")
    assert game.deck_count == 5
    assert game.legal_actions("a") == (SwapTrump(),)
    assert not any(isinstance(action, SwapTrump) for action in game.legal_actions("b"))

    game.apply("a", SwapTrump())
    assert game.trump_swapped is True
    assert game.trump_card == _card("2H")
    assert _codes(game.hand("a")) == ["3S", "TH"]
    assert [card.code for card in _deck(game)] == ["AS", "KS", "QS", "JS", "2H"]
    assert game.deck_count == 5
    assert game.attacker == "b"
    assert game.defender == "a"
    assert game.thrower == "b"
    assert game.phase is Phase.ATTACK
    # Игра продолжается обычным образом; масть козыря осталась червовой.
    assert Attack(_card("4D")) in game.legal_actions("b")
    game.apply("b", Attack(_card("4D")))
    assert game.table[0].attack == _card("4D")
    game.validate()


def test_52_card_game_supports_ranks_two_to_five() -> None:
    rules = RuleVariant(deck_size=52)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["2S", "5S", "6S"], "b": ["3S", "4S", "7D"]},
        attacker="a",
        defender="b",
        trump_suit="H",
        trump_card="JH",
    )
    assert game.legal_actions("a") and all(isinstance(action, Attack) for action in game.legal_actions("a"))
    game.apply("a", Attack(_card("2S")))
    game.apply("a", Pass())
    defends = {
        (action.card.code, action.target.code) for action in game.legal_actions("b") if isinstance(action, Defend)
    }
    assert defends == {("3S", "2S"), ("4S", "2S")}
    game.apply("b", Defend(_card("3S")))
    assert game.phase is Phase.ATTACK
    assert game.table[0].defense == _card("3S")
    game.validate()


# ---------------------------------------------------------------------------
# Сериализация
# ---------------------------------------------------------------------------
def _roundtrip(game: Game) -> Game:
    data = json.loads(json.dumps(game.to_dict(), ensure_ascii=False))
    clone = Game.from_dict(data)
    clone.validate()
    assert clone.to_dict() == game.to_dict()
    return clone


def _valid_snapshot() -> dict[str, object]:
    return Game.new(RuleVariant(transfer_enabled=True), ["a", "b", "c"], seed=3).to_dict()


def test_snapshot_roundtrip_in_attack_phase_with_events() -> None:
    game = _game2({"a": ["6S", "6D", "9D", "JH"], "b": ["7S", "8S", "10D", "QH"]})
    events = game.apply("a", Attack(_card("6S")))
    assert events[0].data["throw_in"] is False
    events = game.apply("a", Attack(_card("6D")))
    assert events[0].data["throw_in"] is True
    assert game.phase is Phase.ATTACK
    assert game.thrower == "a"
    assert [slot.attack.code for slot in game.table] == ["6S", "6D"]
    assert game.seq == 2
    assert [event.type for event in game.event_log] == ["attack", "attack"]

    snapshot = copy.deepcopy(game.to_dict())
    clone = _roundtrip(game)
    assert clone.to_dict() == snapshot
    assert clone.phase is Phase.ATTACK
    assert clone.attacker == "a"
    assert clone.defender == "b"
    assert clone.thrower == "a"
    assert clone.bout == 1
    assert clone.seq == 2
    assert clone.table == game.table
    assert [event.to_dict() for event in clone.event_log] == [event.to_dict() for event in game.event_log]
    # Восстановленная партия продолжает игру так же, как исходная.
    game.apply("a", Pass())
    clone.apply("a", Pass())
    assert clone.to_dict() == game.to_dict()
    assert clone.phase is Phase.DEFENSE


def test_snapshot_roundtrip_in_partial_defense_phase() -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["10H"], "b": ["JD", "QC", "9D"]},
        attacker="a",
        defender="b",
        phase="defense",
        bout=2,
        table=[("6S", "8S"), ("7D", None)],
    )
    assert game.phase is Phase.DEFENSE
    assert game.thrower is None
    assert game.bout == 2
    assert [slot.to_dict() for slot in game.table] == [
        {"attack": "6S", "defense": "8S"},
        {"attack": "7D", "defense": None},
    ]
    clone = _roundtrip(game)
    assert clone.phase is Phase.DEFENSE
    assert clone.attacker == "a"
    assert clone.defender == "b"
    assert clone.thrower is None
    assert clone.bout == 2
    assert clone.table == game.table
    assert clone.seq == game.seq == 0
    game.apply("b", Defend(_card("9D")))
    clone.apply("b", Defend(_card("9D")))
    assert clone.to_dict() == game.to_dict()
    assert clone.phase is Phase.ATTACK


def test_snapshot_roundtrip_after_transfer() -> None:
    game = _transfer_position(_transfer_three_hands(), table=[("6S", None)], players=("a", "b", "c"))
    game.apply("b", Transfer(_card("6H")))
    clone = _roundtrip(game)
    assert clone.phase is Phase.ATTACK
    assert clone.attacker == "a"
    assert clone.defender == "c"
    assert clone.thrower == "a"
    assert clone.bout == 2
    assert [slot.attack.code for slot in clone.table] == ["6S", "6H"]
    assert clone.seq == 1
    assert clone.event_log[0].type == "transfer"
    assert clone.event_log[0].data["new_defender"] == "c"
    game.apply("a", Pass())
    clone.apply("a", Pass())
    assert clone.thrower == "b"
    assert clone.to_dict() == game.to_dict()


def test_snapshot_roundtrip_after_swap_trump() -> None:
    game = _swap_base()
    game.apply("b", SwapTrump())
    clone = _roundtrip(game)
    assert clone.trump_swapped is True
    assert clone.trump_card == _card("6H")
    assert clone.trump_suit is Suit.HEARTS
    assert clone.to_dict()["trump_swapped"] is True
    assert [card.code for card in _deck(clone)] == ["TH", "6H"]
    assert clone.hand("b") == game.hand("b")
    assert clone.legal_actions("a") == game.legal_actions("a")
    game.apply("a", Attack(_card("6S")))
    clone.apply("a", Attack(_card("6S")))
    assert clone.to_dict() == game.to_dict()


@pytest.mark.parametrize("factory", [_finished_fool_game, _finished_draw_game], ids=["fool", "draw"])
def test_snapshot_roundtrip_finished_game(factory: object) -> None:
    game = factory()  # type: ignore[operator]
    clone = _roundtrip(game)
    assert clone.phase is Phase.FINISHED
    assert clone.is_over is True
    assert clone.result() == game.result()
    assert clone.finished_players == game.finished_players
    assert clone.fool_id == game.fool_id
    assert clone.seq == game.seq
    assert [event.to_dict() for event in clone.event_log] == [event.to_dict() for event in game.event_log]
    assert clone.legal_actions(clone.players[0]) == ()
    game.validate()
    clone.validate()


def test_snapshot_preserves_explicit_seq_and_event_log() -> None:
    events = [
        GameEvent(seq=1, type="note", message="первое", player="a", data={"answer": 42}),
        GameEvent(seq=5, type="note", message="второе", data={"tags": ["x", "y"]}),
    ]
    game = _game2({"a": ["6S", "7H"], "b": ["8S", "9S"]}, event_log=events, seq=9)
    assert game.seq == 9
    clone = _roundtrip(game)
    assert clone.seq == 9
    assert [event.to_dict() for event in clone.event_log] == [event.to_dict() for event in events]
    assert clone.event_log[1].data == {"tags": ["x", "y"]}
    assert clone.seq == game.seq


def test_from_dict_defaults_missing_format_version_to_one() -> None:
    data = _valid_snapshot()
    data.pop("format_version")
    clone = Game.from_dict(data)  # type: ignore[arg-type]
    clone.validate()
    assert clone.to_dict()["format_version"] == 1
    assert clone.to_dict() == _valid_snapshot()


# ---------------------------------------------------------------------------
# Повреждённые снимки
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("data", [None, [], "snapshot", 5, True, ("a",)])
def test_from_dict_rejects_non_mapping(data: object) -> None:
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)  # type: ignore[arg-type]


@pytest.mark.parametrize("version", [0, 2, 99, "1", "2", None, 1.5])
def test_from_dict_rejects_unsupported_format_version(version: object) -> None:
    data = _valid_snapshot()
    data["format_version"] = version
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)  # type: ignore[arg-type]


_CORRUPT_SNAPSHOT_MUTATORS = [
    pytest.param(lambda d: d.update(players=[]), id="players_empty"),
    pytest.param(lambda d: d.update(players=["a"]), id="players_one"),
    pytest.param(lambda d: d.update(players=["a", "b", "b"]), id="players_duplicate"),
    pytest.param(lambda d: d.update(players="abc"), id="players_not_list"),
    pytest.param(lambda d: d.pop("players"), id="players_missing"),
    pytest.param(lambda d: d.pop("names"), id="names_missing"),
    pytest.param(lambda d: d["names"].pop("a"), id="names_incomplete"),
    pytest.param(lambda d: d["names"].update(a=5), id="names_bad_value"),
    pytest.param(lambda d: d.update(names=[]), id="names_not_mapping"),
    pytest.param(lambda d: d["hands"].pop("a"), id="hands_missing_player"),
    pytest.param(lambda d: d["hands"].update(zzz=[]), id="hands_extra_player"),
    pytest.param(lambda d: d.update(hands=[]), id="hands_not_mapping"),
    pytest.param(lambda d: d["hands"].update(a="6S"), id="hand_not_list"),
    pytest.param(lambda d: d["hands"].update(a=None), id="hand_none"),
    pytest.param(lambda d: d.update(deck={}), id="deck_not_list"),
    pytest.param(lambda d: d.update(discard="6S"), id="discard_not_list"),
    pytest.param(lambda d: d["deck"].pop(), id="deck_missing_card"),
    pytest.param(lambda d: d["hands"]["a"].pop(), id="hand_missing_card"),
    pytest.param(lambda d: d["hands"]["a"].__setitem__(0, d["hands"]["b"][0]), id="duplicate_card"),
    pytest.param(lambda d: d["hands"]["a"].__setitem__(0, "5H"), id="card_not_in_deck"),
    pytest.param(lambda d: d.update(phase="lobby"), id="phase_unknown"),
    pytest.param(lambda d: d.update(phase=None), id="phase_none"),
    pytest.param(lambda d: d.update(phase=5), id="phase_int"),
    pytest.param(lambda d: d.update(attacker="zzz"), id="attacker_unknown"),
    pytest.param(lambda d: d.update(defender="zzz"), id="defender_unknown"),
    pytest.param(lambda d: d.update(thrower="zzz"), id="thrower_unknown"),
    pytest.param(lambda d: d.update(attacker=5), id="attacker_int"),
    pytest.param(lambda d: d.update(defender=None), id="defender_none"),
    pytest.param(lambda d: d.update(thrower=None), id="thrower_none"),
    pytest.param(lambda d: d.update(thrower=d["defender"]), id="thrower_is_defender"),
    pytest.param(lambda d: d.update(passed=["zzz"]), id="passed_unknown"),
    pytest.param(lambda d: d.update(passed="a"), id="passed_not_list"),
    pytest.param(lambda d: d.update(passed=["a"]), id="passed_on_empty_table"),
    pytest.param(lambda d: d.update(finished=["zzz"]), id="finished_unknown"),
    pytest.param(lambda d: d.update(finished="a"), id="finished_not_list"),
    pytest.param(lambda d: d.update(finished=["a"]), id="finished_with_cards"),
    pytest.param(lambda d: d.update(bout=0), id="bout_zero"),
    pytest.param(lambda d: d.update(bout=True), id="bout_bool"),
    pytest.param(lambda d: d.update(bout="1"), id="bout_str"),
    pytest.param(lambda d: d.update(seq=-1), id="seq_negative"),
    pytest.param(lambda d: d.update(seq=True), id="seq_bool"),
    pytest.param(lambda d: d.update(seq="1"), id="seq_str"),
    pytest.param(lambda d: d.update(trump_swapped=1), id="trump_swapped_int"),
    pytest.param(lambda d: d.update(trump_swapped="false"), id="trump_swapped_str"),
    pytest.param(lambda d: d.update(events={}), id="events_not_list"),
    pytest.param(lambda d: d.update(events=[None]), id="events_none_entry"),
    pytest.param(lambda d: d.update(events=[{"seq": 1}]), id="events_bad_event"),
    pytest.param(
        lambda d: d.update(
            events=[
                {"seq": 2, "type": "x", "message": "первое"},
                {"seq": 2, "type": "y", "message": "второе"},
            ]
        ),
        id="events_non_increasing",
    ),
    pytest.param(lambda d: d.update(table="x"), id="table_not_list"),
    pytest.param(lambda d: d.update(table=[None]), id="table_none_entry"),
    pytest.param(lambda d: d.update(table=[{"defense": "6S"}]), id="table_missing_attack"),
    pytest.param(lambda d: d.update(table=[{"attack": "6S", "defense": "ZZ"}]), id="table_bad_defense"),
    pytest.param(lambda d: d.update(rules=[]), id="rules_not_mapping"),
    pytest.param(lambda d: d.update(rules={"deck_size": 40}), id="rules_bad_deck_size"),
    pytest.param(
        lambda d: d.update(trump_suit=("spades" if not d["deck"][-1].endswith("S") else "hearts")),
        id="trump_suit_wrong",
    ),
    pytest.param(lambda d: d.update(trump_suit=None), id="trump_suit_none"),
    pytest.param(lambda d: d.update(trump_card=d["hands"]["a"][0]), id="trump_card_wrong"),
    pytest.param(lambda d: d.update(trump_card=None), id="trump_card_none"),
]


@pytest.mark.parametrize("mutator", _CORRUPT_SNAPSHOT_MUTATORS)
def test_from_dict_rejects_corrupted_fields(mutator: object) -> None:
    data = _valid_snapshot()
    mutator(data)  # type: ignore[operator]
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)


def _mut_finished_holds_cards(data: dict[str, object]) -> None:
    card_code = data["discard"].pop()  # type: ignore[union-attr]
    data["hands"][data["finished"][0]].append(card_code)  # type: ignore[index]


def _mut_finished_has_table(data: dict[str, object]) -> None:
    card_code = data["discard"].pop()  # type: ignore[union-attr]
    data["table"] = [{"attack": card_code}]


def _mut_finished_has_deck(data: dict[str, object]) -> None:
    card_code = data["discard"].pop()  # type: ignore[union-attr]
    data["deck"].append(card_code)  # type: ignore[union-attr]
    card = Card.from_code(card_code)
    data["trump_card"] = card.code
    data["trump_suit"] = card.suit.value


@pytest.mark.parametrize(
    "mutator",
    [
        pytest.param(_mut_finished_holds_cards, id="holds_cards"),
        pytest.param(_mut_finished_has_table, id="has_table"),
        pytest.param(_mut_finished_has_deck, id="has_deck"),
        pytest.param(lambda d: d.update(attacker="a"), id="attacker_role"),
        pytest.param(lambda d: d.update(defender="b"), id="defender_role"),
        pytest.param(lambda d: d.update(thrower="a"), id="thrower_role"),
        pytest.param(lambda d: d.update(passed=["a"]), id="passed_not_empty"),
        pytest.param(lambda d: d["finished"].append("a"), id="finished_duplicate"),
        pytest.param(lambda d: d["finished"].remove("b"), id="finished_missing_player"),
    ],
)
def test_from_dict_rejects_corrupted_finished_snapshot(mutator: object) -> None:
    data = _finished_draw_game().to_dict()
    mutator(data)  # type: ignore[operator]
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)


def test_from_dict_rejects_table_exceeding_rules_limit() -> None:
    game = Game.from_setup(
        rules=RuleVariant(max_throw_in_first_bout=2, max_throw_in_later_bouts=3),
        players=["a", "b"],
        hands={"a": ["6S", "6D", "7S"], "b": ["8S", "9S", "10S"]},
        attacker="a",
        defender="b",
        phase="attack",
        bout=1,
        table=[("6H", None), ("9D", None)],
    )
    data = game.to_dict()
    assert len(data["table"]) == 2
    data["rules"]["max_throw_in_first_bout"] = 1
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)


@pytest.mark.parametrize(
    "mutator",
    [
        pytest.param(lambda d: d.update(trump_suit=None), id="suit_without_trump"),
        pytest.param(lambda d: d.update(trump_card=None), id="suit_without_card"),
        pytest.param(lambda d: d.update(trump_card="JS"), id="card_suit_mismatch"),
        pytest.param(lambda d: d.update(trump_suit="spades"), id="suit_mismatch"),
    ],
)
def test_from_dict_rejects_inconsistent_trump_without_deck(mutator: object) -> None:
    game = Game.from_setup(
        players=["a", "b"],
        hands={"a": ["JS", "7C"], "b": ["KS", "8D"]},
        attacker="a",
        defender="b",
        trump_suit="H",
        trump_card="JH",
    )
    data = game.to_dict()
    mutator(data)  # type: ignore[operator]
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)


def test_validation_should_reject_defense_that_does_not_beat_its_attack() -> None:
    with pytest.raises(InvalidStateError):
        game = Game.from_setup(
            players=["a", "b"],
            hands={"a": ["8D"], "b": ["9D"]},
            attacker="a",
            defender="b",
            phase="defense",
            table=[("8S", "7C"), ("6D", None)],
        )
        Game.from_dict(game.to_dict())


def test_validation_should_reject_more_unbeaten_attacks_than_defender_holds() -> None:
    with pytest.raises(InvalidStateError):
        game = Game.from_setup(
            players=["a", "b"],
            hands={"a": ["8D"], "b": ["9D"]},
            attacker="a",
            defender="b",
            phase="defense",
            table=[("6S", None), ("7S", None)],
        )
        Game.from_dict(game.to_dict())


@pytest.mark.parametrize("field", ["passed", "finished"])
def test_from_dict_should_report_invalid_state_for_null_entries(field: str) -> None:
    data = _valid_snapshot()
    data[field] = [None]
    with pytest.raises(InvalidStateError):
        Game.from_dict(data)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Неизменность состояния при ошибках
# ---------------------------------------------------------------------------
def _assert_illegal_without_change(game: Game, player: str, action: object) -> None:
    before = game.to_dict()
    before_seq = game.seq
    before_log = [event.to_dict() for event in game.event_log]
    with pytest.raises(IllegalActionError):
        game.apply(player, action)  # type: ignore[arg-type]
    assert game.seq == before_seq
    assert [event.to_dict() for event in game.event_log] == before_log
    assert game.to_dict() == before
    game.validate()


def test_failed_apply_does_not_change_state_in_attack_and_defense() -> None:
    game = _game2({"a": ["6S", "7H", "8D"], "b": ["9S", "10S", "9D"]})
    _assert_illegal_without_change(game, "a", Pass())
    _assert_illegal_without_change(game, "b", Attack(_card("9S")))
    _assert_illegal_without_change(game, "a", Attack(_card("AS")))
    _assert_illegal_without_change(game, "a", "not an action")
    _assert_illegal_without_change(game, "a", SwapTrump())
    assert game.seq == 0
    assert game.event_log == ()

    game.apply("a", Attack(_card("6S")))
    _assert_illegal_without_change(game, "b", Defend(_card("9S"), target=_card("6S")))
    _assert_illegal_without_change(game, "a", Attack(_card("7H")))
    _assert_illegal_without_change(game, "b", Pass())
    _assert_illegal_without_change(game, "a", Take())
    assert game.seq == 1
    assert len(game.event_log) == 1

    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    _assert_illegal_without_change(game, "a", Take())
    _assert_illegal_without_change(game, "a", Defend(_card("7H"), target=_card("6S")))
    _assert_illegal_without_change(game, "b", Pass())
    _assert_illegal_without_change(game, "b", Transfer(_card("9D")))
    _assert_illegal_without_change(game, "b", Defend(_card("7H"), target=_card("6S")))
    _assert_illegal_without_change(game, "b", Defend(_card("9D"), target=_card("6S")))
    _assert_illegal_without_change(game, "b", Defend(_card("9S"), target=_card("7H")))
    _assert_illegal_without_change(game, "b", Defend(_card("AS"), target=_card("6S")))
    _assert_illegal_without_change(game, "b", Attack(_card("9S")))
    assert game.table == (TableSlot(attack=_card("6S")),)
    assert game.seq == 2
    assert _codes(game.hand("b")) == ["9S", "TS", "9D"]
    game.validate()


def test_unknown_player_raises_and_does_not_mutate_state() -> None:
    game = _view_game()
    before = game.to_dict()
    with pytest.raises(UnknownPlayerError):
        game.apply("zzz", Pass())
    with pytest.raises(UnknownPlayerError):
        game.apply("zzz", Attack(_card("6S")))
    with pytest.raises(UnknownPlayerError):
        game.legal_actions("zzz")
    with pytest.raises(UnknownPlayerError):
        game.view("zzz")
    with pytest.raises(UnknownPlayerError):
        game.hand("zzz")
    with pytest.raises(UnknownPlayerError):
        game.name_of("zzz")
    assert game.to_dict() == before
    assert game.seq == 0
    game.validate()


# ---------------------------------------------------------------------------
# Случайные партии
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("case", range(25))
def test_random_legal_games_terminate_and_keep_invariants(case: int) -> None:
    count = 2 + case % 5
    deck_size = 36 if (case // 5) % 2 == 0 else 52
    rules = RuleVariant(
        transfer_enabled=bool((case // 10) % 2),
        trump_swap_enabled=bool(case % 2),
        deck_size=deck_size,
    )
    game = Game.new(rules, _players(count), seed=1000 + case)
    chooser = random.Random(case)
    steps = 0
    for step in range(5000):
        game.validate()
        if game.is_over:
            steps = step
            break
        candidates = [player for player in game.players if game.legal_actions(player)]
        assert candidates, f"case={case}, шаг {step}: нет допустимых действий"
        actor = chooser.choice(candidates)
        legal = game.legal_actions(actor)
        action = chooser.choice(legal)
        before_seq = game.seq
        events = game.apply(actor, action)
        assert events
        assert game.seq == before_seq + 1
    else:
        pytest.fail(f"case={case}: партия не завершилась за 5000 шагов")

    game.validate()
    assert game.is_over
    assert game.phase is Phase.FINISHED
    result = game.result()
    assert result["is_over"] is True
    assert result["fool"] == game.fool_id
    assert steps > 0
