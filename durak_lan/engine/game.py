"""Состояние партии в «Дурака» и автомат допустимых ходов.

Движок детерминирован после раздачи и не зависит от Pygame или сети.
Сервер (или локальный контроллер) вызывает :meth:`Game.apply`, а клиентам
отправляется только :meth:`Game.view` — без чужих рук и содержимого колоды.

Модель кона
-----------
1. Фаза ``attack``: атакующие по очереди кладут карты (первую — только
   основной атакующий) или пасуют. Когда все атакующие спасовали, наступает
   фаза ``defense``. После успешной защиты, если карты на столе остались,
   снова открывается фаза ``attack``: можно подкинуть ещё карты. Если все
   снова пасуют, кон закончен.
2. Фаза ``defense``: защищающийся бьёт карты по одной, может взять все карты
   или (в переводном варианте, не в первом кону и пока нет побитых карт)
   перевести ход.
3. В конце кона карты уходят в бито или забираются защищающимся, игроки
   добирают до шести карт (начиная с атакующего, защищающийся последним).
   Игроки без карт выходят; если остался один игрок с картами — он дурак.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence

from .actions import (
    Action,
    Attack,
    Defend,
    Pass,
    SwapTrump,
    Take,
    Transfer,
    action_to_dict,
)
from .cards import Card, Suit, build_deck
from .rules import beats, can_throw_in, can_transfer, table_ranks
from .variants import RuleVariant, RuleVariantError

__all__ = [
    "Game",
    "GameError",
    "GameEvent",
    "IllegalActionError",
    "InvalidStateError",
    "Phase",
    "TableSlot",
    "UnknownPlayerError",
]


class GameError(Exception):
    """Базовая ошибка движка."""


class UnknownPlayerError(GameError):
    """Игрок с указанным идентификатором не участвует в партии."""


class IllegalActionError(GameError):
    """Действие недопустимо в текущей позиции или передано не тем игроком."""


class InvalidStateError(GameError):
    """Некорректное или повреждённое состояние партии."""


class Phase(str, Enum):
    """Фаза кона."""

    ATTACK = "attack"
    DEFENSE = "defense"
    FINISHED = "finished"


@dataclass(frozen=True, slots=True)
class TableSlot:
    """Пара карт на столе: атакующая и (необязательно) побившая её."""

    attack: Card
    defense: Card | None = None

    @property
    def beaten(self) -> bool:
        """Побита ли эта атака."""
        return self.defense is not None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "attack": self.attack.code,
            "defense": self.defense.code if self.defense is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TableSlot":
        if not isinstance(data, Mapping) or "attack" not in data:
            raise InvalidStateError("Некорректная запись карты на столе.")
        try:
            attack = Card.from_code(data["attack"])
            raw_defense = data.get("defense")
            defense = Card.from_code(raw_defense) if raw_defense is not None else None
        except (TypeError, ValueError) as exc:
            raise InvalidStateError(f"Некорректная карта на столе: {exc}") from exc
        return cls(attack=attack, defense=defense)


@dataclass(frozen=True, slots=True)
class GameEvent:
    """Событие журнала партии (не содержит скрытых карт)."""

    seq: int
    type: str
    message: str
    player: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "type": self.type,
            "message": self.message,
            "player": self.player,
            "data": dict(self.data),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "GameEvent":
        if not isinstance(data, Mapping):
            raise InvalidStateError("Событие журнала должно быть объектом.")
        try:
            seq = data["seq"]
            if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
                raise ValueError("seq должен быть положительным целым")
            event_type = data["type"]
            message = data["message"]
            player = data.get("player")
            raw_data = data.get("data", {})
            if not isinstance(event_type, str) or not isinstance(message, str):
                raise ValueError("type и message должны быть строками")
            if player is not None and not isinstance(player, str):
                raise ValueError("player должен быть строкой или null")
            if not isinstance(raw_data, Mapping):
                raise ValueError("data должен быть объектом")
            return cls(
                seq=seq,
                type=event_type,
                message=message,
                player=player,
                data=dict(raw_data),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidStateError(f"Некорректное событие журнала: {exc}") from exc


def _coerce_card(value: Card | str, *, where: str = "карта") -> Card:
    if isinstance(value, Card):
        return value
    if isinstance(value, str):
        try:
            return Card.from_code(value)
        except ValueError as exc:
            raise InvalidStateError(f"{where}: {exc}") from exc
    raise InvalidStateError(f"{where}: ожидалась карта Card или её код.")


def _coerce_suit(value: Suit | str | None) -> Suit | None:
    if value is None:
        return None
    if isinstance(value, Suit):
        return value
    try:
        return Suit(value)
    except (TypeError, ValueError) as exc:
        try:
            return Suit.from_token(str(value))
        except ValueError:
            raise InvalidStateError(f"Неизвестная масть: {value!r}.") from exc


def _coerce_phase(value: Phase | str) -> Phase:
    if isinstance(value, Phase):
        return value
    try:
        return Phase(value)
    except (TypeError, ValueError) as exc:
        raise InvalidStateError(f"Неизвестная фаза партии: {value!r}.") from exc


class Game:
    """Авторитетное состояние одной партии «Дурака».

    Создавайте партию через :meth:`new` (новая раздача),
    :meth:`from_setup` (детерминированная позиция для тестов) или
    :meth:`from_dict` (загрузка сохранения). Публичные методы изменения:
    :meth:`apply`; для чтения — :meth:`legal_actions` и :meth:`view`.
    """

    def __init__(self) -> None:  # pragma: no cover - используются classmethod-ы
        raise TypeError("Создайте игру с помощью Game.new(), Game.from_setup() или Game.from_dict().")

    # ------------------------------------------------------------------
    # Создание партии
    # ------------------------------------------------------------------
    @classmethod
    def new(
        cls,
        rules: RuleVariant | None = None,
        players: Sequence[str] = (),
        names: Mapping[str, str] | None = None,
        *,
        seed: int | None = None,
        rng: random.Random | None = None,
    ) -> "Game":
        """Создаёт новую партию, раздаёт по шесть карт и определяет козырь.

        ``players`` — идентификаторы игроков в порядке рассадки (2–6).
        ``names`` — отображаемые имена. ``seed``/``rng`` делают раздачу
        воспроизводимой. Если после раздачи колода пуста (шесть игроков и
        36 карт), козыря нет и первый ход выбирается случайно.
        """
        rules = rules if rules is not None else RuleVariant()
        if not isinstance(rules, RuleVariant):
            raise TypeError("rules должен быть RuleVariant.")
        player_ids = cls._validate_players(players)
        if not 2 <= len(player_ids) <= 6:
            raise ValueError("В партии должно быть от 2 до 6 игроков.")
        display_names = cls._prepare_names(player_ids, names)
        generator = rng if rng is not None else random.Random(seed)

        cards = list(build_deck(rules.deck_size))
        generator.shuffle(cards)
        hands: list[list[Card]] = [[] for _ in player_ids]
        for _ in range(6):
            for seat in range(len(player_ids)):
                hands[seat].append(cards.pop(0))
        for hand in hands:
            hand.sort(key=Card.sort_key)
        deck = list(cards)

        if deck:
            trump_card: Card | None = deck[-1]
            trump_suit: Suit | None = trump_card.suit
        else:
            trump_card = None
            trump_suit = None

        attacker: int | None = None
        if trump_suit is not None:
            best_rank = 99
            for seat, hand in enumerate(hands):
                for card in hand:
                    if card.suit == trump_suit and card.rank < best_rank:
                        best_rank = card.rank
                        attacker = seat
        if attacker is None:
            attacker = generator.randrange(len(player_ids))
        defender = (attacker + 1) % len(player_ids)
        return cls._build(
            rules=rules,
            players=player_ids,
            names=display_names,
            hands=hands,
            deck=deck,
            discard=[],
            table=[],
            phase=Phase.ATTACK,
            attacker=attacker,
            defender=defender,
            thrower=attacker,
            passed=[],
            bout=1,
            trump_suit=trump_suit,
            trump_card=trump_card,
            trump_swapped=False,
            finished_order=[],
            events=[],
            seq=0,
        )

    @classmethod
    def from_setup(
        cls,
        *,
        rules: RuleVariant | None = None,
        players: Sequence[str],
        hands: Mapping[str, Sequence[Card | str]],
        attacker: str,
        defender: str,
        deck: Sequence[Card | str] = (),
        discard: Sequence[Card | str] = (),
        names: Mapping[str, str] | None = None,
        trump_suit: Suit | str | None = None,
        trump_card: Card | str | None = None,
        phase: Phase | str = Phase.ATTACK,
        thrower: str | None = None,
        passed: Sequence[str] = (),
        bout: int = 1,
        trump_swapped: bool = False,
        finished: Sequence[str] = (),
        table: Sequence[TableSlot | Mapping[str, Any] | tuple[Card | str, Card | str | None]] = (),
        event_log: Sequence[GameEvent] = (),
        seq: int = 0,
    ) -> "Game":
        """Создаёт детерминированную позицию (удобно для тестов и ботов).

        Недостающие до полной колоды карты автоматически помещаются в бито,
        поэтому можно описать только руки, колоду и стол. Колода задаётся
        сверху вниз; её последняя карта считается козырем, если козырь не
        указан явно. Если колода пуста, козырь можно задать парой
        ``trump_suit`` и ``trump_card``; без них партия будет без козырей.
        """
        rules = rules if rules is not None else RuleVariant()
        if not isinstance(rules, RuleVariant):
            raise InvalidStateError("rules должен быть RuleVariant.")
        player_ids = cls._validate_players(players, error_cls=InvalidStateError)
        if not 2 <= len(player_ids) <= 6:
            raise InvalidStateError("В партии должно быть от 2 до 6 игроков.")
        display_names = cls._prepare_names(player_ids, names)
        index = {pid: i for i, pid in enumerate(player_ids)}
        if not isinstance(hands, Mapping):
            raise InvalidStateError("hands должен быть словарём.")
        unknown = set(hands) - set(player_ids)
        if unknown:
            raise InvalidStateError(f"Неизвестные игроки в hands: {sorted(unknown)}.")

        lists: list[list[Card]] = []
        for pid in player_ids:
            raw_cards = hands.get(pid, ())
            lists.append([_coerce_card(c, where=f"рука {pid}") for c in raw_cards])
        deck_cards = [_coerce_card(c, where="колода") for c in deck]
        discard_cards = [_coerce_card(c, where="бито") for c in discard]
        table_slots: list[TableSlot] = []
        for raw_slot in table:
            if isinstance(raw_slot, TableSlot):
                table_slots.append(raw_slot)
            elif isinstance(raw_slot, Mapping):
                table_slots.append(TableSlot.from_dict(raw_slot))
            elif isinstance(raw_slot, (tuple, list)) and len(raw_slot) == 2:
                attack = _coerce_card(raw_slot[0], where="атака на столе")
                defense = None if raw_slot[1] is None else _coerce_card(raw_slot[1], where="защита на столе")
                table_slots.append(TableSlot(attack=attack, defense=defense))
            else:
                raise InvalidStateError("Некорректная запись карты на столе.")

        used = Counter(
            [card for hand in lists for card in hand]
            + deck_cards
            + discard_cards
            + [slot.attack for slot in table_slots]
            + [slot.defense for slot in table_slots if slot.defense is not None]
        )
        expected = build_deck(rules.deck_size)
        extra = [card for card, count in used.items() if count > 1 or card not in expected]
        if extra:
            raise InvalidStateError(f"Карты повторяются или не входят в колоду: {extra[:5]}.")
        missing = [card for card in expected if used.get(card, 0) == 0]
        discard_cards.extend(missing)
        used.update(missing)

        phase_value = _coerce_phase(phase)
        suit_value = _coerce_suit(trump_suit)
        card_value = None if trump_card is None else _coerce_card(trump_card, where="козырь")
        if deck_cards:
            bottom = deck_cards[-1]
            if suit_value is not None and suit_value != bottom.suit:
                raise InvalidStateError("Масть козыря не совпадает с нижней картой колоды.")
            if card_value is not None and card_value != bottom:
                raise InvalidStateError("Козырь не совпадает с нижней картой колоды.")
            suit_value = bottom.suit
            card_value = bottom
        else:
            if suit_value is None and card_value is not None:
                suit_value = card_value.suit
            if suit_value is None and card_value is None:
                pass
            elif suit_value is None or card_value is None:
                raise InvalidStateError("Для козыря нужно указать и масть, и карту.")
            elif card_value.suit != suit_value:
                raise InvalidStateError("Масть козыря не совпадает с картой козыря.")
            if suit_value is not None and card_value is not None:
                if card_value not in used:
                    raise InvalidStateError("Карта козыря отсутствует в колоде, руках или бито.")

        def seat_of(pid: Any, field_name: str) -> int | None:
            if pid is None:
                return None
            if not isinstance(pid, str) or pid not in index:
                raise InvalidStateError(f"{field_name}: неизвестный игрок {pid!r}.")
            return index[pid]

        attacker_seat = seat_of(attacker, "attacker")
        defender_seat = seat_of(defender, "defender")
        if attacker_seat is None or defender_seat is None:
            raise InvalidStateError("Для незавершённой партии нужны attacker и defender.")
        thrower_seat = seat_of(thrower, "thrower")
        if thrower_seat is None and phase_value is Phase.ATTACK:
            thrower_seat = attacker_seat
        finished_order: list[int] = []
        for pid in finished:
            seat = seat_of(pid, "finished")
            if seat is None:
                raise InvalidStateError("finished: игрок не может быть null.")
            if seat in finished_order:
                raise InvalidStateError("Игрок указан в finished дважды.")
            finished_order.append(seat)
        passed_seats = []
        for pid in passed:
            seat = seat_of(pid, "passed")
            if seat is None:
                raise InvalidStateError("passed: игрок не может быть null.")
            passed_seats.append(seat)
        try:
            events = [ev if isinstance(ev, GameEvent) else GameEvent.from_dict(ev) for ev in event_log]
        except TypeError as exc:
            raise InvalidStateError("event_log должен содержать GameEvent.") from exc
        if isinstance(bout, bool) or not isinstance(bout, int):
            raise InvalidStateError("bout должен быть целым числом.")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise InvalidStateError("seq должен быть неотрицательным целым.")
        if not isinstance(trump_swapped, bool):
            raise InvalidStateError("trump_swapped должен быть логическим значением.")
        return cls._build(
            rules=rules,
            players=player_ids,
            names=display_names,
            hands=lists,
            deck=deck_cards,
            discard=discard_cards,
            table=table_slots,
            phase=phase_value,
            attacker=attacker_seat,
            defender=defender_seat,
            thrower=thrower_seat,
            passed=passed_seats,
            bout=bout,
            trump_suit=suit_value,
            trump_card=card_value,
            trump_swapped=trump_swapped,
            finished_order=finished_order,
            events=events,
            seq=seq,
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Game":
        """Восстанавливает партию из полного снимка :meth:`to_dict`.

        Снимок содержит скрытые руки, поэтому он предназначен для сохранения
        на диске или передачи хосту, но не для отправки клиентам.
        """
        if not isinstance(data, Mapping):
            raise InvalidStateError("Снимок партии должен быть объектом JSON.")
        try:
            version = data.get("format_version", 1)
            if isinstance(version, bool) or version != 1:
                raise InvalidStateError(f"Неподдерживаемая версия снимка партии: {version!r}.")
            try:
                rules = RuleVariant.from_dict(data.get("rules"))
            except RuleVariantError as exc:
                raise InvalidStateError(f"Некорректные правила в снимке: {exc}") from exc
            players_raw = data["players"]
            if not isinstance(players_raw, (list, tuple)):
                raise InvalidStateError("players должен быть списком.")
            player_ids = cls._validate_players(players_raw, error_cls=InvalidStateError)
            if not 2 <= len(player_ids) <= 6:
                raise InvalidStateError("В партии должно быть от 2 до 6 игроков.")
            names_raw = data.get("names", {})
            if not isinstance(names_raw, Mapping):
                raise InvalidStateError("names должен быть объектом.")
            for pid in player_ids:
                if pid not in names_raw or not isinstance(names_raw[pid], str):
                    raise InvalidStateError(f"Нет имени игрока {pid!r}.")
            names = {pid: names_raw[pid] for pid in player_ids}
            hands_raw = data["hands"]
            if not isinstance(hands_raw, Mapping) or set(hands_raw) != set(player_ids):
                raise InvalidStateError("hands должен содержать карты каждого игрока.")
            hands = [[_coerce_card(c, where=f"рука {pid}") for c in hands_raw[pid]] for pid in player_ids]
            if not all(isinstance(hands_raw[pid], (list, tuple)) for pid in player_ids):
                raise InvalidStateError("Рука должна быть списком карт.")
            deck_raw = data.get("deck", [])
            discard_raw = data.get("discard", [])
            if not isinstance(deck_raw, (list, tuple)) or not isinstance(discard_raw, (list, tuple)):
                raise InvalidStateError("deck и discard должны быть списками.")
            deck = [_coerce_card(c, where="колода") for c in deck_raw]
            discard = [_coerce_card(c, where="бито") for c in discard_raw]
            table_raw = data.get("table", [])
            if not isinstance(table_raw, (list, tuple)):
                raise InvalidStateError("table должен быть списком.")
            table = [TableSlot.from_dict(slot) for slot in table_raw]
            phase = _coerce_phase(data.get("phase", "attack"))
            index = {pid: i for i, pid in enumerate(player_ids)}

            def seat_of(pid: Any, field_name: str) -> int | None:
                if pid is None:
                    return None
                if not isinstance(pid, str) or pid not in index:
                    raise InvalidStateError(f"{field_name}: неизвестный игрок {pid!r}.")
                return index[pid]

            attacker = seat_of(data.get("attacker"), "attacker")
            defender = seat_of(data.get("defender"), "defender")
            thrower = seat_of(data.get("thrower"), "thrower")
            passed_raw = data.get("passed", [])
            finished_raw = data.get("finished", [])
            if not isinstance(passed_raw, (list, tuple)) or not isinstance(finished_raw, (list, tuple)):
                raise InvalidStateError("passed и finished должны быть списками.")
            passed = []
            for pid in passed_raw:
                seat = seat_of(pid, "passed")
                if seat is None:
                    raise InvalidStateError("passed: игрок не может быть null.")
                passed.append(seat)
            finished_order = []
            for pid in finished_raw:
                seat = seat_of(pid, "finished")
                if seat is None:
                    raise InvalidStateError("finished: игрок не может быть null.")
                if seat in finished_order:
                    raise InvalidStateError("Игрок указан в finished дважды.")
                finished_order.append(seat)
            bout = data.get("bout", 1)
            seq = data.get("seq", 0)
            if isinstance(bout, bool) or not isinstance(bout, int):
                raise InvalidStateError("bout должен быть целым числом.")
            if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
                raise InvalidStateError("seq должен быть неотрицательным целым.")
            trump_swapped = data.get("trump_swapped", False)
            if not isinstance(trump_swapped, bool):
                raise InvalidStateError("trump_swapped должен быть логическим значением.")
            trump_suit = _coerce_suit(data.get("trump_suit"))
            raw_trump_card = data.get("trump_card")
            trump_card = None if raw_trump_card is None else _coerce_card(raw_trump_card, where="козырь")
            raw_events = data.get("events", [])
            if not isinstance(raw_events, (list, tuple)):
                raise InvalidStateError("events должен быть списком.")
            events = [GameEvent.from_dict(ev) for ev in raw_events]
        except InvalidStateError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidStateError(f"Повреждённый снимок партии: {exc}") from exc
        return cls._build(
            rules=rules,
            players=player_ids,
            names=names,
            hands=hands,
            deck=deck,
            discard=discard,
            table=table,
            phase=phase,
            attacker=attacker,
            defender=defender,
            thrower=thrower,
            passed=passed,
            bout=bout,
            trump_suit=trump_suit,
            trump_card=trump_card,
            trump_swapped=trump_swapped,
            finished_order=finished_order,
            events=events,
            seq=seq,
        )

    @staticmethod
    def _validate_players(
        players: Sequence[str],
        *,
        error_cls: type[Exception] = ValueError,
    ) -> tuple[str, ...]:
        if isinstance(players, (str, bytes)) or not isinstance(players, Sequence):
            raise error_cls("players должен быть последовательностью идентификаторов.")
        result: list[str] = []
        for pid in players:
            if not isinstance(pid, str) or not pid.strip():
                raise error_cls("Идентификатор игрока должен быть непустой строкой.")
            result.append(pid)
        if len(set(result)) != len(result):
            raise error_cls("Идентификаторы игроков должны быть уникальными.")
        return tuple(result)

    @staticmethod
    def _prepare_names(player_ids: Sequence[str], names: Mapping[str, str] | None) -> dict[str, str]:
        result: dict[str, str] = {}
        for pid in player_ids:
            raw = names.get(pid) if isinstance(names, Mapping) else None
            value = raw.strip() if isinstance(raw, str) else ""
            result[pid] = value or pid
        return result

    @classmethod
    def _build(
        cls,
        *,
        rules: RuleVariant,
        players: tuple[str, ...],
        names: dict[str, str],
        hands: list[list[Card]],
        deck: list[Card],
        discard: list[Card],
        table: list[TableSlot],
        phase: Phase,
        attacker: int | None,
        defender: int | None,
        thrower: int | None,
        passed: list[int],
        bout: int,
        trump_suit: Suit | None,
        trump_card: Card | None,
        trump_swapped: bool,
        finished_order: list[int],
        events: list[GameEvent],
        seq: int,
    ) -> "Game":
        game = object.__new__(cls)
        game._rules = rules
        game._players = tuple(players)
        game._index = {pid: i for i, pid in enumerate(players)}
        game._names = dict(names)
        game._hands = [sorted(list(hand), key=Card.sort_key) for hand in hands]
        game._deck = list(deck)
        game._discard = list(discard)
        game._table = list(table)
        game._phase = phase
        game._attacker = attacker
        game._defender = defender
        game._thrower = thrower
        game._passed = set(passed)
        game._bout = bout
        game._trump_suit = trump_suit
        game._trump_card = trump_card
        game._trump_swapped = trump_swapped
        game._finished_order = list(finished_order)
        game._finished = set(finished_order)
        game._events = list(events)
        game._event_seq = max((ev.seq for ev in events), default=0)
        game._seq = seq
        game._validate()
        return game

    # ------------------------------------------------------------------
    # Проверка инвариантов
    # ------------------------------------------------------------------
    def _validate(self) -> None:
        """Проверяет целостность состояния; при ошибке бросает InvalidStateError."""
        n = len(self._players)
        if not 2 <= n <= 6:
            raise InvalidStateError("В партии должно быть от 2 до 6 игроков.")
        if len(set(self._players)) != n:
            raise InvalidStateError("Идентификаторы игроков не уникальны.")
        if set(self._names) != set(self._players):
            raise InvalidStateError("Словарь имён не соответствует игрокам.")
        if not isinstance(self._rules, RuleVariant):
            raise InvalidStateError("Правила партии повреждены.")
        if len(self._hands) != n:
            raise InvalidStateError("Количество рук не совпадает с числом игроков.")
        if self._bout < 1:
            raise InvalidStateError("Номер кона должен быть не меньше 1.")

        expected = Counter(build_deck(self._rules.deck_size))
        actual_list: list[Card] = []
        for hand in self._hands:
            if any(not isinstance(card, Card) for card in hand):
                raise InvalidStateError("В руке обнаружен объект, не являющийся картой.")
            actual_list.extend(hand)
        actual_list.extend(self._deck)
        actual_list.extend(self._discard)
        for slot in self._table:
            if not isinstance(slot, TableSlot):
                raise InvalidStateError("Некорректная запись стола.")
            actual_list.append(slot.attack)
            if slot.defense is not None:
                actual_list.append(slot.defense)
        actual = Counter(actual_list)
        if actual != expected:
            missing = list((expected - actual).elements())[:5]
            extra = list((actual - expected).elements())[:5]
            raise InvalidStateError(f"Нарушен состав колоды: отсутствуют {missing}, лишние или повторяются {extra}.")

        if len(self._finished_order) != len(set(self._finished_order)):
            raise InvalidStateError("Список вышедших игроков содержит повторы.")
        if set(self._finished_order) != self._finished or any(not 0 <= i < n for i in self._finished):
            raise InvalidStateError("Список вышедших игроков несогласован.")
        for seat in self._finished:
            if self._hands[seat]:
                raise InvalidStateError("Вышедший игрок не может держать карты.")

        if self._deck:
            bottom = self._deck[-1]
            if self._trump_suit is not bottom.suit or self._trump_card != bottom:
                raise InvalidStateError("Козырь должен совпадать с нижней картой колоды.")
        elif self._trump_suit is None:
            if self._trump_card is not None:
                raise InvalidStateError("Карта козыря указана при отсутствии козырей.")
        else:
            if self._trump_card is None or self._trump_card.suit is not self._trump_suit:
                raise InvalidStateError("Карта козыря не соответствует масти козыря.")
            non_deck = (
                [card for hand in self._hands for card in hand]
                + self._discard
                + [card for slot in self._table for card in (slot.attack, slot.defense) if card is not None]
            )
            if not any(card == self._trump_card for card in non_deck):
                raise InvalidStateError("Карта козыря отсутствует среди карт партии.")

        if len(self._table) > self._rules.table_limit(self._bout):
            raise InvalidStateError("На столе больше карт, чем разрешает лимит кона.")
        if len(self._passed) != len(set(self._passed)):
            raise InvalidStateError("Список спасовавших содержит повторы.")
        previous_seq = 0
        for event in self._events:
            if event.seq <= previous_seq:
                raise InvalidStateError("Номера событий журнала должны возрастать.")
            previous_seq = event.seq
        if self._seq < 0:
            raise InvalidStateError("Номер состояния не может быть отрицательным.")

        for seat in self._active_indices():
            if not 0 <= seat < n or not isinstance(seat, int):
                raise InvalidStateError("Некорректный номер места игрока.")
        active = self._active_indices()

        if self._phase is Phase.FINISHED:
            if self._table:
                raise InvalidStateError("В завершённой партии стол должен быть пуст.")
            if self._deck:
                raise InvalidStateError("В завершённой партии колода должна быть пуста.")
            if self._attacker is not None or self._defender is not None or self._thrower is not None:
                raise InvalidStateError("В завершённой партии роли не определены.")
            if self._passed:
                raise InvalidStateError("В завершённой партии не может быть спасовавших.")
            if len(active) > 1:
                raise InvalidStateError("Партия не может быть окончена, пока играют два и более игрока.")
            if len(active) == 1 and not self._hands[active[0]]:
                raise InvalidStateError("Оставшийся игрок должен держать хотя бы одну карту.")
            return

        if len(active) < 2:
            raise InvalidStateError("Незавершённая партия требует как минимум двух активных игроков.")
        if self._attacker is None or self._defender is None:
            raise InvalidStateError("Для незавершённой партии не указаны атакующий или защищающийся.")
        if not 0 <= self._attacker < n or not 0 <= self._defender < n:
            raise InvalidStateError("Некорректное место атакующего или защищающегося.")
        if self._attacker == self._defender:
            raise InvalidStateError("Атакующий и защищающийся не могут совпадать.")
        if self._attacker in self._finished or self._defender in self._finished:
            raise InvalidStateError("Вышедший игрок не может участвовать в кону.")
        for slot in self._table:
            if slot.defense is not None and not beats(slot.defense, slot.attack, self._trump_suit):
                raise InvalidStateError(f"Защитная карта {slot.defense.label} не бьёт атаку {slot.attack.label}.")
        if self._unbeaten_count() > len(self._hands[self._defender]):
            raise InvalidStateError("Непобитых атак больше, чем карт в руке защищающегося.")

        def valid_non_defender(seat: int) -> bool:
            return isinstance(seat, int) and 0 <= seat < n and seat not in self._finished and seat != self._defender

        if self._phase is Phase.ATTACK:
            if self._thrower is None or not valid_non_defender(self._thrower):
                raise InvalidStateError("В фазе атаки не указан корректный подкидывающий.")
            if self._thrower in self._passed:
                raise InvalidStateError("Игрок не может одновременно пасовать и быть в очереди.")
            if any(not valid_non_defender(seat) for seat in self._passed):
                raise InvalidStateError("Спасовать может только активный незащищающийся игрок.")
            if not self._table and self._passed:
                raise InvalidStateError("До первой карты на столе пасовать нельзя.")
        elif self._phase is Phase.DEFENSE:
            if self._thrower is not None:
                raise InvalidStateError("В фазе защиты не должно быть очереди подкидывания.")
            if not self._table:
                raise InvalidStateError("Фаза защиты невозможна при пустом столе.")
            if all(slot.defense is not None for slot in self._table):
                raise InvalidStateError("Все карты уже побиты — должна идти фаза подкидывания.")
            if self._passed:
                raise InvalidStateError("В фазе защиты список спасовавших должен быть пуст.")
        else:  # pragma: no cover - Phase закрыт перечислением выше
            raise InvalidStateError(f"Неизвестная фаза: {self._phase!r}.")

    def validate(self) -> None:
        """Публичная проверка целостности состояния (бросает InvalidStateError)."""
        self._validate()

    # ------------------------------------------------------------------
    # Свойства только для чтения
    # ------------------------------------------------------------------
    @property
    def rules(self) -> RuleVariant:
        return self._rules

    @property
    def players(self) -> tuple[str, ...]:
        return self._players

    @property
    def names(self) -> dict[str, str]:
        return dict(self._names)

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def table(self) -> tuple[TableSlot, ...]:
        return tuple(self._table)

    @property
    def attacker(self) -> str | None:
        return None if self._attacker is None else self._players[self._attacker]

    @property
    def defender(self) -> str | None:
        return None if self._defender is None else self._players[self._defender]

    @property
    def thrower(self) -> str | None:
        return None if self._thrower is None else self._players[self._thrower]

    @property
    def current_player(self) -> str | None:
        """Игрок, который должен действовать прямо сейчас (если он один)."""
        if self._phase is Phase.ATTACK and self._thrower is not None:
            return self._players[self._thrower]
        if self._phase is Phase.DEFENSE and self._defender is not None:
            return self._players[self._defender]
        return None

    @property
    def bout(self) -> int:
        return self._bout

    @property
    def deck_count(self) -> int:
        return len(self._deck)

    @property
    def discard_count(self) -> int:
        return len(self._discard)

    @property
    def trump_suit(self) -> Suit | None:
        return self._trump_suit

    @property
    def trump_card(self) -> Card | None:
        return self._trump_card

    @property
    def trump_swapped(self) -> bool:
        return self._trump_swapped

    @property
    def is_over(self) -> bool:
        return self._phase is Phase.FINISHED

    @property
    def finished_players(self) -> tuple[str, ...]:
        """Игроки, вышедшие из игры, в порядке выхода."""
        return tuple(self._players[i] for i in self._finished_order)

    @property
    def fool_id(self) -> str | None:
        """Идентификатор дурака или ``None``, если партия не окончена/ничья."""
        if not self.is_over:
            return None
        active = self._active_indices()
        return self._players[active[0]] if len(active) == 1 else None

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def event_log(self) -> tuple[GameEvent, ...]:
        return tuple(self._events)

    def hand(self, player: str) -> tuple[Card, ...]:
        """Карты игрока (для серверной логики, тестов и сохранений)."""
        return tuple(self._hands[self._seat(player)])

    def name_of(self, player: str) -> str:
        """Отображаемое имя игрока."""
        return self._names[self._players[self._seat(player)]]

    # ------------------------------------------------------------------
    # Внутренние помощники
    # ------------------------------------------------------------------
    def _seat(self, player: str) -> int:
        if not isinstance(player, str) or player not in self._index:
            raise UnknownPlayerError(f"Игрок {player!r} не участвует в партии.")
        return self._index[player]

    def _active_indices(self) -> list[int]:
        return [i for i in range(len(self._players)) if i not in self._finished]

    def _next_active_after(self, seat: int) -> int:
        n = len(self._players)
        for step in range(1, n + 1):
            candidate = (seat + step) % n
            if candidate not in self._finished:
                return candidate
        raise InvalidStateError("В партии не осталось активных игроков.")

    def _eligible_thrower_indices(self) -> list[int]:
        if self._defender is None:
            return []
        return [i for i in self._active_indices() if i != self._defender]

    def _next_eligible_after(self, seat: int) -> int:
        """Следующий активный незащищающийся игрок по часовой стрелке."""
        if self._defender is None:
            raise InvalidStateError("Защищающийся не определён.")
        n = len(self._players)
        for step in range(1, n + 1):
            candidate = (seat + step) % n
            if candidate not in self._finished and candidate != self._defender:
                return candidate
        raise InvalidStateError("Нет игрока, который может подкидывать карты.")

    def _next_unpassed_after(self, seat: int) -> int | None:
        n = len(self._players)
        for step in range(1, n + 1):
            candidate = (seat + step) % n
            if candidate not in self._finished and candidate != self._defender and candidate not in self._passed:
                return candidate
        return None

    def _unbeaten_count(self) -> int:
        return sum(1 for slot in self._table if slot.defense is None)

    def _all_beaten(self) -> bool:
        return all(slot.defense is not None for slot in self._table)

    def _table_ranks(self) -> set[int]:
        return table_ranks(
            (slot.attack for slot in self._table),
            (slot.defense for slot in self._table),
        )

    def _lowest_trump_card_in_hand(self, seat: int) -> Card | None:
        if self._trump_suit is None:
            return None
        trumps = [card for card in self._hands[seat] if card.suit is self._trump_suit]
        return min(trumps, key=lambda card: card.rank) if trumps else None

    def _lowest_trump_holder(self) -> int | None:
        best_seat: int | None = None
        best_rank = 99
        for seat in self._active_indices():
            card = self._lowest_trump_card_in_hand(seat)
            if card is not None and card.rank < best_rank:
                best_rank = card.rank
                best_seat = seat
        return best_seat

    def _swap_legal_for(self, seat: int) -> bool:
        if not self._rules.trump_swap_enabled or self._trump_swapped:
            return False
        if self._bout != 1 or self._phase is not Phase.ATTACK:
            return False
        if self._table or self._passed or not self._deck:
            return False
        if self._trump_suit is None or self._trump_card is None:
            return False
        if seat in self._finished:
            return False
        if self._lowest_trump_holder() != seat:
            return False
        lowest = self._lowest_trump_card_in_hand(seat)
        return lowest is not None and lowest.rank < self._trump_card.rank

    def _transfer_legal_for(self, seat: int, card: Card) -> bool:
        if self._phase is not Phase.DEFENSE or seat != self._defender:
            return False
        if not self._table or self._defender is None:
            return False
        target = self._next_active_after(seat)
        attack_cards = [slot.attack for slot in self._table]
        beaten = sum(1 for slot in self._table if slot.defense is not None)
        return can_transfer(
            card,
            attack_cards,
            beaten_count=beaten,
            rules=self._rules,
            bout=self._bout,
            target_exists=target != seat,
            table_size=len(self._table),
            target_hand_size=len(self._hands[target]),
        )

    def _emit(
        self,
        event_type: str,
        message: str,
        *,
        player: str | None = None,
        **data: Any,
    ) -> None:
        self._event_seq += 1
        self._events.append(
            GameEvent(
                seq=self._event_seq,
                type=event_type,
                message=message,
                player=player,
                data=dict(data),
            )
        )

    # ------------------------------------------------------------------
    # Допустимые ходы
    # ------------------------------------------------------------------
    def legal_actions(self, player: str) -> tuple[Action, ...]:
        """Все допустимые действия игрока в текущей позиции.

        У вышедшего игрока или после окончания партии список пуст. Если
        игрок не участвует в партии, бросается :class:`UnknownPlayerError`.
        """
        seat = self._seat(player)
        if self.is_over:
            return ()

        result: list[Action] = []
        if self._swap_legal_for(seat):
            result.append(SwapTrump())

        hand = self._hands[seat]
        if self._phase is Phase.ATTACK and self._thrower == seat:
            if not self._table:
                result.extend(Attack(card) for card in hand)
                return tuple(result)
            ranks = self._table_ranks()
            unbeaten = self._unbeaten_count()
            defender_cards = len(self._hands[self._defender]) if self._defender is not None else 0
            limit = self._rules.table_limit(self._bout)
            for card in hand:
                if can_throw_in(
                    card,
                    ranks,
                    len(self._table),
                    unbeaten,
                    defender_cards,
                    limit,
                ):
                    result.append(Attack(card))
            result.append(Pass())
            return tuple(result)

        if self._phase is Phase.DEFENSE and self._defender == seat:
            for card in hand:
                for slot in self._table:
                    if slot.defense is None and beats(card, slot.attack, self._trump_suit):
                        result.append(Defend(card=card, target=slot.attack))
            if self._table:
                result.append(Take())
            for card in hand:
                if self._transfer_legal_for(seat, card):
                    result.append(Transfer(card=card))
            return tuple(result)

        return tuple(result)

    def _resolve_action(self, seat: int, action: Action) -> Action:
        """Для Defend без цели подставляет первую подходящую непобитую атаку."""
        if isinstance(action, Defend) and action.target is None:
            if action.card in self._hands[seat]:
                for slot in self._table:
                    if slot.defense is None and beats(action.card, slot.attack, self._trump_suit):
                        return Defend(card=action.card, target=slot.attack)
        return action

    def _illegal_reason(self, seat: int, action: Action) -> str:
        """Понятное объяснение, почему действие недоступно."""
        pid = self._players[seat]
        if seat in self._finished:
            return "Вы уже вышли из игры."
        hand = self._hands[seat]
        if isinstance(action, SwapTrump):
            if not self._rules.trump_swap_enabled:
                return "Обмен козыря выключен в настройках стола."
            if self._trump_swapped:
                return "Обмен козыря уже был сделан."
            if self._bout != 1 or self._table:
                return "Обменять козырь можно только до первого хода."
            if self._lowest_trump_holder() != seat:
                return "Обменять козырь может только владелец младшего козыря."
            return "Ваш козырь не младше козырной карты колоды — обмен невыгоден."
        if isinstance(action, Attack):
            if self._phase is not Phase.ATTACK:
                return "Сейчас атака невозможна: идёт защита."
            if self._thrower != seat:
                return "Сейчас подкидывает другой игрок."
            if action.card not in hand:
                return "Этой карты нет в вашей руке."
            if self._table:
                if len(self._table) >= self._rules.table_limit(self._bout):
                    return "Достигнут лимит карт на столе для этого кона."
                if action.card.rank not in self._table_ranks():
                    return "Подкинуть можно только карту достоинства, которое уже есть на столе."
                return "У защищающегося недостаточно карт, чтобы отбить ещё одну атаку."
            return "Эту карту сейчас нельзя положить в атаку."
        if isinstance(action, Defend):
            if self._phase is not Phase.DEFENSE or self._defender != seat:
                return "Сейчас вы не защищаетесь."
            if action.card not in hand:
                return "Этой карты нет в вашей руке."
            if action.target is None:
                return "Выберите атаку, которую хотите побить."
            slot = next(
                (s for s in self._table if s.attack == action.target and s.defense is None),
                None,
            )
            if slot is None:
                return "Эта атака уже побита или отсутствует на столе."
            return "Эта карта не может побить выбранную атаку."
        if isinstance(action, Transfer):
            if self._phase is not Phase.DEFENSE or self._defender != seat:
                return "Переводить ход может только защищающийся."
            if not self._rules.transfer_enabled:
                return "Перевод хода выключен в настройках стола."
            if self._bout <= 1:
                return "Первый кон переводить нельзя."
            if any(slot.defense is not None for slot in self._table):
                return "Переводить можно, только пока ни одна карта не побита."
            if action.card not in hand:
                return "Этой карты нет в вашей руке."
            if len(self._table) >= self._rules.table_limit(self._bout):
                return "Достигнут лимит карт на столе — перевести уже нельзя."
            return "Для перевода нужна карта того же достоинства, а у следующего игрока должно хватать карт."
        if isinstance(action, Take):
            if self._phase is not Phase.DEFENSE or self._defender != seat:
                return "Забирать карты может только защищающийся в свою фазу."
            if not self._table:
                return "На столе нет карт, которые можно забрать."
            return "Сейчас нельзя забрать карты."
        if isinstance(action, Pass):
            if self._phase is not Phase.ATTACK:
                return "Пасуйте только в свою фазу подкидывания."
            if self._thrower != seat:
                return "Сейчас очередь другого игрока."
            if not self._table:
                return "Сначала нужно положить первую карту атаки."
            return "Сейчас нельзя пасовать."
        return f"Действие {action!r} недоступно для игрока {pid}."

    # ------------------------------------------------------------------
    # Применение ходов
    # ------------------------------------------------------------------
    def apply(self, player: str, action: Action) -> tuple[GameEvent, ...]:
        """Проверяет и применяет действие, возвращая новые события журнала.

        При недопустимом действии состояние не изменяется и бросается
        :class:`IllegalActionError`. Игрок, которого нет в партии, приводит к
        :class:`UnknownPlayerError`.
        """
        seat = self._seat(player)
        if self.is_over:
            raise IllegalActionError("Партия уже окончена.")
        if not isinstance(action, Action):
            raise IllegalActionError("Ожидалось действие игрока.")
        if isinstance(action, SwapTrump):
            if not self._swap_legal_for(seat):
                raise IllegalActionError(self._illegal_reason(seat, action))
            start = len(self._events)
            self._seq += 1
            self._apply_swap_trump(seat)
            return tuple(self._events[start:])
        if isinstance(action, Defend):
            action = self._resolve_action(seat, action)
        legal = self.legal_actions(player)
        if action not in legal:
            raise IllegalActionError(self._illegal_reason(seat, action))

        start = len(self._events)
        self._seq += 1
        if isinstance(action, Attack):
            self._apply_attack(seat, action)
        elif isinstance(action, Defend):
            self._apply_defend(seat, action)
        elif isinstance(action, Transfer):
            self._apply_transfer(seat, action)
        elif isinstance(action, Take):
            self._apply_take(seat)
        elif isinstance(action, Pass):
            self._apply_pass(seat)
        else:  # pragma: no cover - все типы обработаны выше
            raise IllegalActionError(f"Неподдерживаемое действие: {action!r}.")
        return tuple(self._events[start:])

    def _apply_attack(self, seat: int, action: Attack) -> None:
        name = self._names[self._players[seat]]
        was_empty = not self._table
        self._hands[seat].remove(action.card)
        self._table.append(TableSlot(attack=action.card))
        if was_empty:
            message = f"{name} атакует: {action.card.label}."
        else:
            message = f"{name} подкидывает: {action.card.label}."
        self._emit(
            "attack",
            message,
            player=self._players[seat],
            card=action.card.code,
            throw_in=not was_empty,
        )
        self._passed.clear()
        self._thrower = self._next_eligible_after(seat)
        self._phase = Phase.ATTACK

    def _apply_pass(self, seat: int) -> None:
        name = self._names[self._players[seat]]
        self._emit("pass", f"{name} пасует.", player=self._players[seat])
        self._passed.add(seat)
        eligible = self._eligible_thrower_indices()
        if all(i in self._passed for i in eligible):
            self._passed.clear()
            if self._all_beaten():
                self._finish_bout(taker=None)
            else:
                self._phase = Phase.DEFENSE
                self._thrower = None
            return
        next_seat = self._next_unpassed_after(seat)
        if next_seat is None:  # pragma: no cover - защита от рассогласования
            raise InvalidStateError("Не найден следующий подкидывающий игрок.")
        self._thrower = next_seat
        self._phase = Phase.ATTACK

    def _apply_defend(self, seat: int, action: Defend) -> None:
        name = self._names[self._players[seat]]
        target_index = next(
            i for i, slot in enumerate(self._table) if slot.defense is None and slot.attack == action.target
        )
        slot = self._table[target_index]
        self._hands[seat].remove(action.card)
        self._table[target_index] = TableSlot(attack=slot.attack, defense=action.card)
        self._emit(
            "defend",
            f"{name} бьёт {slot.attack.label} картой {action.card.label}.",
            player=self._players[seat],
            card=action.card.code,
            target=slot.attack.code,
        )
        if self._all_beaten():
            self._phase = Phase.ATTACK
            self._passed.clear()
            self._thrower = self._attacker
        else:
            self._phase = Phase.DEFENSE
            self._thrower = None

    def _apply_transfer(self, seat: int, action: Transfer) -> None:
        name = self._names[self._players[seat]]
        new_defender = self._next_active_after(seat)
        new_name = self._names[self._players[new_defender]]
        self._hands[seat].remove(action.card)
        self._table.append(TableSlot(attack=action.card))
        self._emit(
            "transfer",
            f"{name} переводит ход картой {action.card.label} на {new_name}.",
            player=self._players[seat],
            card=action.card.code,
            new_defender=self._players[new_defender],
        )
        self._defender = new_defender
        self._attacker = self._next_active_after(new_defender)
        self._thrower = self._attacker
        self._passed.clear()
        self._phase = Phase.ATTACK

    def _apply_take(self, seat: int) -> None:
        name = self._names[self._players[seat]]
        cards = self._table_cards()
        self._emit(
            "take",
            f"{name} забирает карты со стола ({len(cards)} шт.).",
            player=self._players[seat],
            cards=[card.code for card in cards],
        )
        self._finish_bout(taker=seat)

    def _apply_swap_trump(self, seat: int) -> None:
        name = self._names[self._players[seat]]
        low_card = self._lowest_trump_card_in_hand(seat)
        if low_card is None or not self._deck:  # pragma: no cover - проверено legal
            raise InvalidStateError("Обмен козыря невозможен: нет подходящих карт.")
        high_card = self._deck[-1]
        self._hands[seat].remove(low_card)
        self._hands[seat].append(high_card)
        self._hands[seat].sort(key=Card.sort_key)
        self._deck[-1] = low_card
        self._trump_card = low_card
        self._trump_swapped = True
        self._emit(
            "swap_trump",
            f"{name} меняет младший козырь {low_card.label} на козырную {high_card.label}.",
            player=self._players[seat],
            gave=low_card.code,
            received=high_card.code,
        )

    def _table_cards(self) -> list[Card]:
        cards: list[Card] = []
        for slot in self._table:
            cards.append(slot.attack)
            if slot.defense is not None:
                cards.append(slot.defense)
        return cards

    def _finish_bout(self, *, taker: int | None) -> None:
        """Завершает кон: бито/взятие, добор, выход игроков, смена ролей."""
        if self._attacker is None or self._defender is None:
            raise InvalidStateError("Невозможно завершить кон без атакующего и защищающегося.")
        old_attacker = self._attacker
        old_defender = self._defender
        cards = self._table_cards()
        active_before = self._active_indices()

        if taker is None:
            self._discard.extend(cards)
            self._emit("bout_done", f"Кон отбит — {len(cards)} карт(ы) уходят в бито.", cards=len(cards))
        else:
            self._hands[taker].extend(cards)
            self._hands[taker].sort(key=Card.sort_key)

        self._table.clear()
        self._passed.clear()
        self._thrower = None

        # Добор: первым тянет атакующий, далее по часовой стрелке, защищающийся — последним.
        draw_order: list[int] = []
        n = len(self._players)
        for step in range(n):
            candidate = (old_attacker + step) % n
            if candidate in active_before and candidate != old_defender:
                draw_order.append(candidate)
        if old_defender in active_before:
            draw_order.append(old_defender)
        drawn = 0
        for seat in draw_order:
            while len(self._hands[seat]) < 6 and self._deck:
                self._hands[seat].append(self._deck.pop(0))
                drawn += 1
            self._hands[seat].sort(key=Card.sort_key)
        if drawn:
            self._emit(
                "draw",
                f"Игроки добирают карты из колоды. В колоде осталось {len(self._deck)}.",
                drawn=drawn,
                deck_count=len(self._deck),
            )

        # Все, у кого не осталось карт, выходят из игры.
        for seat in range(n):
            if seat not in self._finished and not self._hands[seat]:
                self._finished.add(seat)
                self._finished_order.append(seat)
                pid = self._players[seat]
                self._emit(
                    "finish",
                    f"{self._names[pid]} выходит из игры — карты закончились.",
                    player=pid,
                )

        active_after = self._active_indices()
        if len(active_after) <= 1:
            self._phase = Phase.FINISHED
            self._attacker = None
            self._defender = None
            self._thrower = None
            self._passed.clear()
            if active_after:
                fool = self._players[active_after[0]]
                self._emit(
                    "game_over",
                    f"{self._names[fool]} остаётся с картами и становится дураком!",
                    player=fool,
                    fool=fool,
                    is_draw=False,
                )
            else:
                self._emit(
                    "game_over",
                    "Ничья: все игроки вышли без карт.",
                    fool=None,
                    is_draw=True,
                )
            return

        if taker is not None:
            next_attacker = self._next_active_after(taker)
        elif old_defender not in self._finished:
            next_attacker = old_defender
        else:
            next_attacker = self._next_active_after(old_defender)
        next_defender = self._next_active_after(next_attacker)
        self._bout += 1
        self._attacker = next_attacker
        self._defender = next_defender
        self._phase = Phase.ATTACK
        self._thrower = next_attacker
        self._passed.clear()

    # ------------------------------------------------------------------
    # Сериализация и представления
    # ------------------------------------------------------------------
    def result(self) -> dict[str, Any]:
        """Итог оконченной партии; для незавершённой партии — пустой словарь."""
        if not self.is_over:
            return {}
        fool = self.fool_id
        players_view = [
            {
                "id": pid,
                "name": self._names[pid],
                "cards_left": len(self._hands[i]),
                "finished": i in self._finished,
            }
            for i, pid in enumerate(self._players)
        ]
        winners = [pid for pid in self._players if pid != fool] if fool is not None else []
        revealed_hands: dict[str, list[str]] = {}
        if fool is not None:
            revealed_hands[fool] = [card.code for card in self._hands[self._index[fool]]]
        return {
            "is_over": True,
            "fool": fool,
            "fool_name": self._names[fool] if fool is not None else None,
            "is_draw": fool is None,
            "winners": winners,
            "finished": [self._players[i] for i in self._finished_order],
            "players": players_view,
            "revealed_hands": revealed_hands,
            "aborted": False,
            "reason": "finished",
        }

    def view(self, player: str, *, event_limit: int = 80) -> dict[str, Any]:
        """Безопасное представление партии для конкретного игрока.

        Включает только его руку и допустимые для него действия; руки других
        игроков заменены количеством карт, колода — счётчиком. ``events``
        содержит последние ``event_limit`` событий журнала.
        """
        seat = self._seat(player)
        if isinstance(event_limit, bool) or not isinstance(event_limit, int) or event_limit < 0:
            raise ValueError("event_limit должен быть неотрицательным целым.")
        turn_index = (
            self._thrower if self._phase is Phase.ATTACK else (self._defender if self._phase is Phase.DEFENSE else None)
        )
        players_view: list[dict[str, Any]] = []
        for i, pid in enumerate(self._players):
            players_view.append(
                {
                    "id": pid,
                    "name": self._names[pid],
                    "seat": i,
                    "cards": len(self._hands[i]),
                    "finished": i in self._finished,
                    "is_attacker": i == self._attacker,
                    "is_defender": i == self._defender,
                    "is_thrower": i == self._thrower,
                    "is_you": i == seat,
                }
            )
        data: dict[str, Any] = {
            "you": player,
            "seq": self._seq,
            "rules": self._rules.to_dict(),
            "players": players_view,
            "phase": self._phase.value,
            "attacker": self.attacker,
            "defender": self.defender,
            "thrower": self.thrower,
            "turn": None if turn_index is None else self._players[turn_index],
            "table": [slot.to_dict() for slot in self._table],
            "deck_count": len(self._deck),
            "discard_count": len(self._discard),
            "trump": None if self._trump_card is None else self._trump_card.code,
            "trump_suit": None if self._trump_suit is None else self._trump_suit.value,
            "trump_swapped": self._trump_swapped,
            "bout": self._bout,
            "table_limit": self._rules.table_limit(self._bout),
            "passed": [self._players[i] for i in sorted(self._passed)],
            "hand": [card.code for card in self._hands[seat]],
            "finished": [self._players[i] for i in self._finished_order],
            "legal_actions": [action_to_dict(a) for a in self.legal_actions(player)],
            "events": [event.to_dict() for event in self._events[-event_limit:]] if event_limit else [],
            "is_over": self.is_over,
            "you_finished": seat in self._finished,
            "fool": self.fool_id,
            "is_draw": self.is_over and self.fool_id is None,
        }
        if self.is_over:
            data["result"] = self.result()
        return data

    def to_dict(self) -> dict[str, Any]:
        """Полный снимок партии, включая скрытые руки и колоду.

        Не отправляйте этот словарь клиентам: для сети используйте
        :meth:`view`. Снимок подходит для сохранения локальной партии.
        """
        return {
            "format_version": 1,
            "rules": self._rules.to_dict(),
            "players": list(self._players),
            "names": dict(self._names),
            "hands": {self._players[i]: [card.code for card in self._hands[i]] for i in range(len(self._players))},
            "deck": [card.code for card in self._deck],
            "discard": [card.code for card in self._discard],
            "table": [slot.to_dict() for slot in self._table],
            "phase": self._phase.value,
            "attacker": self.attacker,
            "defender": self.defender,
            "thrower": self.thrower,
            "passed": [self._players[i] for i in sorted(self._passed)],
            "bout": self._bout,
            "trump_suit": None if self._trump_suit is None else self._trump_suit.value,
            "trump_card": None if self._trump_card is None else self._trump_card.code,
            "trump_swapped": self._trump_swapped,
            "finished": [self._players[i] for i in self._finished_order],
            "events": [event.to_dict() for event in self._events],
            "seq": self._seq,
        }

    def __repr__(self) -> str:  # pragma: no cover - отладочное представление
        return (
            f"Game(players={self._players!r}, phase={self._phase.value!r}, bout={self._bout}, deck={len(self._deck)})"
        )
