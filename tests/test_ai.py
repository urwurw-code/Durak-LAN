"""Тесты простого бота и локальной партии «человек против ботов»."""

from __future__ import annotations

import copy
import json

import pytest

from durak_lan.ai.simple_bot import SimpleBot
from durak_lan.engine import (
    ActionError,
    Attack,
    Card,
    Defend,
    Game,
    GameEvent,
    InvalidStateError,
    Pass,
    Phase,
    RuleVariant,
    SwapTrump,
    Take,
    Transfer,
    UnknownPlayerError,
    action_to_dict,
)
from durak_lan.local_game import HUMAN_ID, SNAPSHOT_FORMAT, SNAPSHOT_VERSION, LocalGame


def _card(code: str) -> Card:
    return Card.from_code(code)


def _codes(cards: object) -> list[str]:
    return [card.code for card in cards]  # type: ignore[union-attr]


def _check_bot_choices(game: Game, bots: dict[str, SimpleBot]) -> None:
    """На каждой позиции бот либо возвращает легальное действие, либо None без действий."""
    for player in game.players:
        legal = game.legal_actions(player)
        action = bots[player].choose_action(game, player)
        if legal:
            assert action is not None, (player, legal)
            assert action in legal, (player, action, legal)
        else:
            assert action is None, (player, action)


def _play_bots_with_checks(count: int, rules: RuleVariant, seed: int, max_steps: int = 3000) -> Game:
    game = Game.new(rules, [f"p{index}" for index in range(count)], seed=seed)
    bots = {player: SimpleBot(player) for player in game.players}
    for step in range(max_steps):
        if game.is_over:
            return game
        game.validate()
        _check_bot_choices(game, bots)
        candidates = [player for player in game.players if game.legal_actions(player)]
        assert candidates, f"нет действий на шаге {step}"
        acted = False
        for player in candidates:
            action = bots[player].choose_action(game, player)
            if action is not None:
                assert action in game.legal_actions(player)
                game.apply(player, action)
                acted = True
                break
        assert acted, f"боты не сделали ход на шаге {step}"
    pytest.fail(f"боты не доиграли партию за {max_steps} шагов")


@pytest.mark.parametrize(
    ("count", "deck_size", "transfer", "swap", "seed"),
    [
        (2, 36, False, False, 1),
        (3, 36, True, False, 2),
        (4, 36, False, True, 3),
        (5, 36, True, True, 4),
        (6, 36, False, False, 5),
        (2, 52, True, True, 6),
        (4, 52, True, False, 7),
        (6, 52, False, True, 8),
    ],
)
def test_simple_bot_returns_only_legal_actions_in_full_games(
    count: int, deck_size: int, transfer: bool, swap: bool, seed: int
) -> None:
    rules = RuleVariant(transfer_enabled=transfer, trump_swap_enabled=swap, deck_size=deck_size)
    game = _play_bots_with_checks(count, rules, seed)
    assert game.is_over
    assert game.phase is Phase.FINISHED
    assert game.result()["is_over"] is True
    game.validate()


@pytest.mark.parametrize(("attacker", "defender"), [("a", "b"), ("b", "a")])
def test_simple_bot_prefers_swap_trump(attacker: str, defender: str) -> None:
    game = Game.from_setup(
        rules=RuleVariant(trump_swap_enabled=True),
        players=["a", "b"],
        hands={"a": ["6H", "8S"], "b": ["9D", "10D"]},
        attacker=attacker,
        defender=defender,
        deck=["10H", "JH"],
    )
    bot = SimpleBot()
    assert SwapTrump() in game.legal_actions("a")
    assert bot.choose_action(game, "a") == SwapTrump()
    game.apply("a", bot.choose_action(game, "a"))
    assert game.trump_swapped is True
    assert game.trump_card == _card("6H")
    assert game.attacker == attacker
    assert game.defender == defender
    game.validate()


def test_simple_bot_attacks_with_cheapest_non_trump() -> None:
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["KH", "8S", "6D"], "b": ["7C", "9C"]},
        attacker="a",
        defender="b",
        deck=["10H", "JH"],
    )
    bot = SimpleBot()
    choice = bot.choose_action(game, "a")
    assert choice == Attack(_card("6D"))
    assert choice in game.legal_actions("a")
    game.apply("a", choice)
    assert game.table[0].attack == _card("6D")
    game.validate()


def _reach_two_player_defense(game: Game, attack_code: str) -> None:
    game.apply("a", Attack(_card(attack_code)))
    assert game.phase is Phase.ATTACK
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "b"


def test_simple_bot_does_not_beat_with_trump_when_plain_card_suffices() -> None:
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["6S", "8D"], "b": ["7S", "6H"]},
        attacker="a",
        defender="b",
        deck=["JH"],
    )
    _reach_two_player_defense(game, "6S")
    legal = game.legal_actions("b")
    assert len([action for action in legal if isinstance(action, Defend)]) == 2
    choice = SimpleBot().choose_action(game, "b")
    assert choice == Defend(_card("7S"), target=_card("6S"))
    assert choice.card.suit is not game.trump_suit
    game.apply("b", choice)
    game.validate()

    # Если без козыря не обойтись, бот использует младший подходящий козырь.
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["6S", "8D"], "b": ["6H", "7C"]},
        attacker="a",
        defender="b",
        deck=["JH"],
    )
    _reach_two_player_defense(game, "6S")
    choice = SimpleBot().choose_action(game, "b")
    assert choice == Defend(_card("6H"), target=_card("6S"))
    game.apply("b", choice)
    game.validate()


def test_simple_bot_takes_when_it_cannot_defend() -> None:
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["AS", "8D"], "b": ["6D", "7C"]},
        attacker="a",
        defender="b",
    )
    _reach_two_player_defense(game, "AS")
    assert game.legal_actions("b") == (Take(),)
    choice = SimpleBot().choose_action(game, "b")
    assert choice == Take()
    game.apply("b", choice)
    assert game.phase is Phase.ATTACK
    assert game.bout == 2
    assert game.attacker == "a"
    assert game.defender == "b"
    assert _codes(game.hand("b")) == ["AS", "7C", "6D"]
    assert game.is_over is False
    game.validate()


def test_simple_bot_passes_instead_of_throwing_trump_when_possible() -> None:
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["6H", "9D", "10D", "JD"], "b": ["8C", "9C"]},
        attacker="a",
        defender="b",
        phase="attack",
        table=[("6S", None)],
        trump_suit="H",
        trump_card="JH",
        bout=2,
    )
    assert set(game.legal_actions("a")) == {Attack(_card("6H")), Pass()}
    assert SimpleBot().choose_action(game, "a") == Pass()
    game.apply("a", Pass())
    assert game.phase is Phase.DEFENSE
    assert game.defender == "b"
    game.validate()


def test_simple_bot_uses_transfer_when_it_cannot_defend() -> None:
    rules = RuleVariant(transfer_enabled=True)
    game = Game.from_setup(
        rules=rules,
        players=["a", "b"],
        hands={"a": ["8D", "9D"], "b": ["6H", "10C"]},
        attacker="a",
        defender="b",
        phase="defense",
        bout=2,
        table=[("6S", None)],
    )
    assert set(game.legal_actions("b")) == {Take(), Transfer(_card("6H"))}
    choice = SimpleBot().choose_action(game, "b")
    assert choice == Transfer(_card("6H"))
    game.apply("b", choice)
    assert game.defender == "a"
    assert game.attacker == "b"
    game.validate()


def test_simple_bot_returns_none_without_legal_actions_and_rejects_unknown_player() -> None:
    game = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["6S", "7S"], "b": ["8S", "9S"]},
        attacker="a",
        defender="b",
    )
    bot = SimpleBot("Тест")
    assert bot.name == "Тест"
    assert game.legal_actions("b") == ()
    assert bot.choose_action(game, "b") is None
    assert bot.choose_action(game, "a") in game.legal_actions("a")
    with pytest.raises(UnknownPlayerError):
        bot.choose_action(game, "zzz")

    finished = Game.from_setup(
        rules=RuleVariant(),
        players=["a", "b"],
        hands={"a": ["6S"], "b": ["7S"]},
        attacker="a",
        defender="b",
    )
    finished.apply("a", Attack(_card("6S")))
    finished.apply("a", Pass())
    finished.apply("b", Defend(_card("7S")))
    finished.apply("a", Pass())
    assert finished.is_over
    assert bot.choose_action(finished, "a") is None
    assert bot.choose_action(finished, "b") is None


# ---------------------------------------------------------------------------
# LocalGame
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("opponents", [1, 2, 3, 4, 5])
def test_local_game_creates_human_and_expected_number_of_bots(opponents: int) -> None:
    local = LocalGame(RuleVariant(), "  Алиса  ", opponents, seed=10 + opponents)
    assert HUMAN_ID == "you"
    assert local.human_id == HUMAN_ID
    assert local.opponents == opponents
    assert local.human_name == "Алиса"
    expected_players = ("you",) + tuple(f"bot-{index}" for index in range(1, opponents + 1))
    assert local.game.players == expected_players
    for index in range(1, opponents + 1):
        assert local.game.names[f"bot-{index}"] == f"Бот {index}"
    view = local.view()
    assert view["you"] == HUMAN_ID
    assert len(view["hand"]) == 6
    assert view["hand"] == _codes(local.game.hand(HUMAN_ID))
    assert local.legal_actions() == local.game.legal_actions(HUMAN_ID)
    assert local.is_over is False


def test_local_game_default_constructor_has_one_bot() -> None:
    local = LocalGame()
    assert local.opponents == 1
    assert local.human_name == "Игрок"
    assert local.game.players == ("you", "bot-1")
    assert local.game.rules == RuleVariant()


@pytest.mark.parametrize("opponents", [0, 6, -1, 7, True, False, "1", 1.0, None])
def test_local_game_rejects_invalid_opponent_count(opponents: object) -> None:
    with pytest.raises(ValueError):
        LocalGame(RuleVariant(), "Игрок", opponents)  # type: ignore[arg-type]


def test_local_game_view_shows_only_human_hand() -> None:
    local = LocalGame(RuleVariant(), "Алиса", 3, seed=4)
    view = local.view()
    assert view["you"] == HUMAN_ID
    assert view["hand"] == _codes(local.game.hand(HUMAN_ID))
    assert view["legal_actions"] == [action_to_dict(action) for action in local.legal_actions()]
    assert local.legal_actions() == local.game.legal_actions(HUMAN_ID)
    assert view["players"][0]["id"] == HUMAN_ID
    assert view["players"][0]["is_you"] is True
    assert all(entry["is_you"] is False for entry in view["players"][1:])
    assert all("hand" not in entry for entry in view["players"])

    serialized = json.dumps(view, ensure_ascii=False)
    hidden = [card for player in local.game.players if player != HUMAN_ID for card in local.game.hand(player)]
    hidden += [Card.from_code(code) for code in local.game.to_dict()["deck"][:-1]]
    for card in hidden:
        assert card.code not in serialized, card.code
    assert view["trump"] == local.game.trump_card.code


def test_local_game_play_until_human_stops_at_human_or_end() -> None:
    human_turns = 0
    finished_games = 0
    for seed in range(12):
        local = LocalGame(RuleVariant(), "Игрок", opponents=2, seed=seed)
        events = local.play_until_human()
        assert isinstance(events, tuple)
        assert all(isinstance(event, GameEvent) for event in events)
        local.game.validate()
        if local.is_over:
            finished_games += 1
            assert local.next_bot_action() is None
            assert local.legal_actions() == ()
            assert local.step_bot() is None
        else:
            human_turns += 1
            assert local.next_bot_action() is None
            assert local.legal_actions()
            seq_before = local.game.seq
            assert local.play_until_human() == ()
            assert local.game.seq == seq_before
            assert local.step_bot() is None
            assert local.game.seq == seq_before
    assert human_turns + finished_games == 12
    assert human_turns > 0


def test_local_game_step_bot_makes_one_legal_bot_move() -> None:
    local = None
    for seed in range(50):
        candidate = LocalGame(RuleVariant(), "Игрок", opponents=2, seed=seed)
        if candidate.next_bot_action() is not None:
            local = candidate
            break
    assert local is not None, "не найден seed, где первым ходит бот"
    local.game.validate()
    move = local.next_bot_action()
    assert move is not None
    bot_id, action = move
    assert bot_id != HUMAN_ID
    assert bot_id in local.game.players
    assert action in local.game.legal_actions(bot_id)
    seq_before = local.game.seq
    events = local.step_bot()
    assert events is not None
    assert len(events) >= 1
    assert all(isinstance(event, GameEvent) for event in events)
    assert local.game.seq == seq_before + 1
    local.game.validate()

    local.play_until_human()
    if not local.is_over:
        assert local.next_bot_action() is None
        assert local.step_bot() is None
        assert local.legal_actions()


def _finish_with_human_bot(local: LocalGame, max_human_moves: int = 3000) -> int:
    bot = SimpleBot()
    moves = 0
    while not local.is_over:
        local.play_until_human()
        if local.is_over:
            break
        legal = local.legal_actions()
        assert legal, "человеку нечего делать в незавершённой партии"
        action = bot.choose_action(local.game, HUMAN_ID)
        assert action is not None
        assert action in legal
        local.apply_human(action)
        moves += 1
        assert moves < max_human_moves, "партия не завершилась за отведённое число ходов"
    local.game.validate()
    assert local.is_over
    return moves


def test_local_game_snapshot_roundtrip_and_continuation() -> None:
    local = LocalGame(RuleVariant(transfer_enabled=True, trump_swap_enabled=True), "Алиса", 2, seed=5)
    local.play_until_human()
    assert not local.is_over
    action = SimpleBot().choose_action(local.game, HUMAN_ID)
    assert action is not None and action in local.legal_actions()
    local.apply_human(action)
    assert not local.is_over

    snapshot = local.snapshot()
    assert snapshot["format"] == SNAPSHOT_FORMAT
    assert snapshot["format_version"] == SNAPSHOT_VERSION
    assert snapshot["human_id"] == HUMAN_ID
    assert snapshot["opponents"] == local.opponents
    assert isinstance(snapshot["saved_at"], str) and snapshot["saved_at"]
    assert snapshot["game"] == local.game.to_dict()

    restored = LocalGame.from_snapshot(json.loads(json.dumps(snapshot)))
    assert restored.human_id == HUMAN_ID
    assert restored.opponents == local.opponents
    assert restored.game.to_dict() == local.game.to_dict()
    assert restored.view() == local.view()
    assert restored.snapshot()["game"] == snapshot["game"]

    _finish_with_human_bot(local)
    _finish_with_human_bot(restored)
    assert local.is_over and restored.is_over
    assert restored.game.to_dict() == local.game.to_dict()
    assert restored.view() == local.view()
    assert restored.view()["result"] == local.view()["result"]


def test_local_game_apply_human_accepts_action_or_dict_and_rejects_invalid() -> None:
    local = LocalGame(RuleVariant(), "Игрок", 1, seed=7)
    local.play_until_human()
    assert not local.is_over
    legal = local.legal_actions()
    assert legal
    seq_before = local.game.seq
    events = local.apply_human(action_to_dict(legal[0]))
    assert events
    assert local.game.seq == seq_before + 1
    local.game.validate()

    local.play_until_human()
    assert not local.is_over
    legal = local.legal_actions()
    assert legal
    seq_before = local.game.seq
    events = local.apply_human(legal[0])
    assert events
    assert local.game.seq == seq_before + 1

    with pytest.raises(InvalidStateError):
        local.apply_human("not an action")  # type: ignore[arg-type]
    with pytest.raises(ActionError):
        local.apply_human({"type": "bogus"})
    with pytest.raises(ActionError):
        local.apply_human({"type": "attack"})


@pytest.mark.parametrize(
    ("opponents", "rules", "seed"),
    [
        (1, RuleVariant(), 1),
        (2, RuleVariant(transfer_enabled=True, trump_swap_enabled=True), 2),
        (3, RuleVariant(deck_size=52), 3),
        (4, RuleVariant(transfer_enabled=True), 4),
        (5, RuleVariant(deck_size=52, trump_swap_enabled=True, transfer_enabled=True), 5),
    ],
)
def test_local_game_with_human_using_simple_bot_strategy_finishes(
    opponents: int, rules: RuleVariant, seed: int
) -> None:
    local = LocalGame(rules, "Игрок", opponents, seed=seed)
    moves = _finish_with_human_bot(local)
    assert moves > 0
    view = local.view()
    assert view["is_over"] is True
    assert view["result"]["is_over"] is True
    assert view["you"] == HUMAN_ID
    assert view["legal_actions"] == []
    assert local.legal_actions() == ()
    assert local.next_bot_action() is None
    assert local.step_bot() is None
    local.game.validate()


def _fresh_local_snapshot() -> dict[str, object]:
    return LocalGame(RuleVariant(), "Игрок", 2, seed=3).snapshot()


_LOCAL_SNAPSHOT_MUTATORS = [
    pytest.param(lambda s: s.update(format="other"), id="format"),
    pytest.param(lambda s: s.update(format_version=2), id="version_2"),
    pytest.param(lambda s: s.update(format_version=None), id="version_none"),
    pytest.param(lambda s: s.update(format_version="1"), id="version_str"),
    pytest.param(lambda s: s.update(human_id="bot-1"), id="human_id"),
    pytest.param(lambda s: s.update(human_id=None), id="human_id_none"),
    pytest.param(lambda s: s.pop("game"), id="game_missing"),
    pytest.param(lambda s: s.update(game=None), id="game_none"),
    pytest.param(lambda s: s.update(game=[]), id="game_not_mapping"),
    pytest.param(lambda s: s["game"].update(format_version=9), id="game_version"),
    pytest.param(lambda s: s["game"].update(phase="lobby"), id="game_phase"),
    pytest.param(lambda s: s["game"].update(attacker="zzz"), id="game_attacker"),
    pytest.param(lambda s: s.update(opponents=0), id="opponents_zero"),
    pytest.param(lambda s: s.update(opponents=6), id="opponents_six"),
    pytest.param(lambda s: s.update(opponents="2"), id="opponents_str"),
    pytest.param(lambda s: s.update(opponents=True), id="opponents_bool"),
    pytest.param(lambda s: s.update(opponents=1), id="opponents_mismatch"),
    pytest.param(lambda s: s["game"]["hands"]["bot-1"].pop(), id="game_missing_card"),
    pytest.param(lambda s: s["game"].update(players=["you", "bot-1"]), id="game_players"),
    pytest.param(lambda s: s["game"]["names"].pop("you"), id="game_names"),
    pytest.param(lambda s: s["game"]["rules"].update(deck_size=40), id="game_rules"),
]


@pytest.mark.parametrize("mutator", _LOCAL_SNAPSHOT_MUTATORS)
def test_local_game_from_snapshot_rejects_corrupted_snapshot(mutator: object) -> None:
    data = copy.deepcopy(_fresh_local_snapshot())
    mutator(data)  # type: ignore[operator]
    with pytest.raises(InvalidStateError):
        LocalGame.from_snapshot(data)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [None, [], "snapshot", 5, True])
def test_local_game_from_snapshot_rejects_non_mapping(value: object) -> None:
    with pytest.raises(InvalidStateError):
        LocalGame.from_snapshot(value)  # type: ignore[arg-type]


def test_local_game_from_snapshot_rejects_empty_mapping() -> None:
    with pytest.raises(InvalidStateError):
        LocalGame.from_snapshot({})


def test_local_game_from_snapshot_should_wrap_null_player_list_entries() -> None:
    data = copy.deepcopy(_fresh_local_snapshot())
    data["game"]["passed"] = [None]  # type: ignore[index]
    with pytest.raises(InvalidStateError):
        LocalGame.from_snapshot(data)  # type: ignore[arg-type]
