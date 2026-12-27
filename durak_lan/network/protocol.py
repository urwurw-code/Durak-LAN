r"""Проводной протокол Durak LAN.

Транспорт — TCP-поток из JSON-сообщений: одно сообщение — один JSON-объект,
завершённый переводом строки ``\n`` (UTF-8, без ASCII-экранирования).
Ограничение размера одной строки — :data:`MAX_MESSAGE_BYTES` байт.

Таблица сообщений
-----------------

Клиент → сервер
~~~~~~~~~~~~~~~

========================  ==========================================================
``type``                  Поля
========================  ==========================================================
``join``                  ``name`` (str), ``version`` (str), ``protocol`` (int)
``ready``                 ``ready`` (bool)
``set_rules``             ``rules`` (объект правил ; только хозяин, только лобби)
``start_game``            — (только хозяин, только лобби)
``action``                ``action`` (объект действия ; только в фазе ``playing``)
``chat``                  ``text`` (str ; очищается на сервере)
``back_to_lobby``         — (только хозяин, только фаза ``finished``)
``ping``                  ``t`` (любое JSON-значение ; возвращается в ``pong``)
``leave``                 — (сервер инициирует отключение)
========================  ==========================================================

Сервер → клиент
~~~~~~~~~~~~~~~

========================  ==========================================================
``type``                  Поля
========================  ==========================================================
``joined``                ``player_id``, ``name``, ``version``
``lobby_state``           ``you``, ``players`` (список объектов
                          ``id, name, seat, ready, is_host, connected``),
                          ``rules``, ``host_id``, ``room_name``, ``phase``,
                          ``can_start``, ``min_players``, ``max_players``,
                          ``your_ready``
``start_game``            ``your_id``, ``hand`` (коды карт), ``players`` (список
                          ``id, name, seat``), ``rules``
``game_state``            ``state`` (результат ``game.view(player_id)``)
``game_over``             ``result`` (результат ``game.result()`` либо
                          прерванная партия с ``aborted=True``)
``chat``                  ``from`` (id или ``None``), ``name``, ``text``,
                          ``system``, ``timestamp`` (UTC ISO)
``error``                 ``code``, ``message``, ``fatal`` (bool)
``player_left``           ``player_id``, ``name``
``room_closed``           ``reason``, ``message``
``pong``                  ``t`` (эхо поля ``t`` из ``ping``)
========================  ==========================================================

Сообщения, не начинающиеся с ``join``, до входа отклоняются ошибкой
``not_joined`` (кроме ``ping``).  После ошибки с ``fatal=true`` сервер
закрывает соединение, успев отправить сообщение.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ..config import (
    APP_VERSION,
    MAX_CHAT_LENGTH,
    MAX_MESSAGE_BYTES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PROTOCOL_VERSION,
)
from ..engine.variants import RuleVariant
from ..storage import now_iso

logger = logging.getLogger(__name__)

__all__ = [
    "ProtocolError",
    "encode_message",
    "decode_message",
    "MessageReader",
    "make_join",
    "make_joined",
    "make_lobby_state",
    "make_start_game",
    "make_game_state",
    "make_game_over",
    "make_chat",
    "make_error",
    "make_player_left",
    "make_room_closed",
    "sanitize_chat",
]


class ProtocolError(ValueError):
    """Нарушение проводного протокола (некорректный JSON, размер, тип)."""


def _check_type(message: Mapping[str, Any]) -> str:
    msg_type = message.get("type")
    if not isinstance(msg_type, str) or not msg_type.strip():
        raise ProtocolError("Сообщение должно содержать непустое строковое поле 'type'.")
    return msg_type


def encode_message(message: Mapping[str, Any]) -> bytes:
    """Кодирует сообщение в одну UTF-8 JSON-строку с ``\n`` в конце.

    :raises ProtocolError: если передан не Mapping, нет строкового ``type``,
        сообщение не сериализуется в JSON или превышает лимит размера.
    """
    if not isinstance(message, Mapping):
        raise ProtocolError("Сообщение должно быть словарём (JSON-объектом).")
    _check_type(message)
    try:
        text = json.dumps(
            dict(message),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Сообщение не сериализуется в JSON: {exc}") from exc
    data = text.encode("utf-8") + b"\n"
    if len(data) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"Сообщение слишком длинное: {len(data)} байт при лимите {MAX_MESSAGE_BYTES}.")
    return data


def decode_message(line: bytes | str) -> dict[str, Any]:
    """Разбирает одно сообщение (без завершающего перевода строки).

    Ведущие и хвостовые пробелы/переводы строк игнорируются.  Пустая строка,
    некорректный UTF-8/JSON, не-объект или отсутствие строкового ``type``
    приводят к :class:`ProtocolError`.
    """
    if isinstance(line, (bytes, bytearray, memoryview)):
        raw = bytes(line)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("Сообщение не является корректным UTF-8.") from exc
    elif isinstance(line, str):
        text = line
        raw = None
    else:
        raise ProtocolError("Ожидалась строка или байты сообщения.")
    stripped = text.strip()
    if not stripped:
        raise ProtocolError("Пустое сообщение.")
    if raw is not None:
        if len(raw) > MAX_MESSAGE_BYTES + 4:
            raise ProtocolError("Сообщение превышает допустимый размер.")
    elif len(stripped.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ProtocolError("Сообщение превышает допустимый размер.")
    try:
        data = json.loads(stripped)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ProtocolError(f"Некорректный JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtocolError("Сообщение должно быть JSON-объектом.")
    _check_type(data)
    return data


class MessageReader:
    """Инкрементальный разбор потока сообщений, разделённых ``\\n``.

    После :class:`ProtocolError` буфер очищается, поэтому объект можно снова
    использовать для следующего (уже корректного) потока.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    @property
    def pending(self) -> int:
        """Число байт, ожидающих завершения строки."""
        return len(self._buffer)

    def reset(self) -> None:
        """Очищает буфер недополученных данных."""
        self._buffer.clear()

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        """Добавляет байты в буфер и возвращает все полностью полученные сообщения.

        :raises ProtocolError: при слишком длинной строке/буфере, ошибке UTF-8
            или разборе строки.  Буфер при этом очищается.
        """
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ProtocolError("В reader можно передавать только bytes.")
        if data:
            self._buffer.extend(data)
        messages: list[dict[str, Any]] = []
        try:
            while True:
                index = self._buffer.find(b"\n")
                if index < 0:
                    break
                raw = bytes(self._buffer[:index])
                del self._buffer[: index + 1]
                if len(raw) > MAX_MESSAGE_BYTES:
                    raise ProtocolError(f"Сообщение слишком длинное: {len(raw)} байт при лимите {MAX_MESSAGE_BYTES}.")
                messages.append(decode_message(raw))
            if len(self._buffer) > MAX_MESSAGE_BYTES:
                raise ProtocolError(
                    f"Незавершённое сообщение слишком длинное: {len(self._buffer)} байт при лимите {MAX_MESSAGE_BYTES}."
                )
        except Exception:
            self._buffer.clear()
            raise
        return messages


# ---------------------------------------------------------------------------
# Конструкторы сообщений
# ---------------------------------------------------------------------------


def _rules_to_dict(rules: RuleVariant | Mapping[str, Any]) -> dict[str, Any]:
    """Приводит правила к JSON-словарю, не изменяя исходный объект."""
    if isinstance(rules, RuleVariant):
        return rules.to_dict()
    if isinstance(rules, Mapping):
        return dict(rules)
    try:
        return dict(rules)
    except (TypeError, ValueError) as exc:
        raise TypeError("rules должен быть RuleVariant или словарём.") from exc


def _card_code(card: Any) -> str:
    """Код карты из строки или объекта Card (у которого есть ``.code``)."""
    if isinstance(card, str):
        return card
    code = getattr(card, "code", None)
    if isinstance(code, str):
        return code
    raise TypeError("Карта должна быть строковым кодом или объектом Card.")


def make_join(name: str, version: str = APP_VERSION) -> dict[str, Any]:
    """Запрос на вход за стол."""
    return {"type": "join", "name": name, "version": version, "protocol": PROTOCOL_VERSION}


def make_joined(player_id: str, name: str, version: str = APP_VERSION) -> dict[str, Any]:
    """Подтверждение входа с назначенным идентификатором игрока."""
    return {"type": "joined", "player_id": player_id, "name": name, "version": version}


def make_lobby_state(
    players: Sequence[Mapping[str, Any]],
    rules: RuleVariant | Mapping[str, Any],
    host_id: str,
    you: str,
    *,
    room_name: str,
    can_start: bool,
    phase: str = "lobby",
    min_players: int = MIN_PLAYERS,
    max_players: int = MAX_PLAYERS,
) -> dict[str, Any]:
    """Состояние лобби, персонализированное для игрока ``you``.

    ``players`` — последовательность словарей с ключами
    ``id, name, seat, ready, is_host, connected``; лишние ключи отбрасываются.
    ``your_ready`` — готовность игрока ``you`` (``False``, если его нет в списке).
    """
    cleaned: list[dict[str, Any]] = []
    your_ready = False
    for raw in players:
        entry = {
            "id": raw.get("id"),
            "name": raw.get("name"),
            "seat": raw.get("seat"),
            "ready": bool(raw.get("ready", False)),
            "is_host": bool(raw.get("is_host", False)),
            "connected": bool(raw.get("connected", False)),
        }
        if entry["id"] == you:
            your_ready = entry["ready"]
        cleaned.append(entry)
    return {
        "type": "lobby_state",
        "you": you,
        "players": cleaned,
        "rules": _rules_to_dict(rules),
        "host_id": host_id,
        "room_name": room_name,
        "phase": phase,
        "can_start": bool(can_start),
        "min_players": min_players,
        "max_players": max_players,
        "your_ready": your_ready,
    }


def make_start_game(
    player_id: str,
    hand_cards: Iterable[Any],
    players: Sequence[Mapping[str, Any]],
    rules: RuleVariant | Mapping[str, Any],
) -> dict[str, Any]:
    """Начало партии: личная рука игрока, порядок мест и правила."""
    return {
        "type": "start_game",
        "your_id": player_id,
        "hand": [_card_code(card) for card in hand_cards],
        "players": [{"id": raw.get("id"), "name": raw.get("name"), "seat": raw.get("seat")} for raw in players],
        "rules": _rules_to_dict(rules),
    }


def make_game_state(view: Mapping[str, Any]) -> dict[str, Any]:
    """Персональное представление партии (``game.view(player_id)``)."""
    return {"type": "game_state", "state": dict(view)}


def make_game_over(result: Mapping[str, Any]) -> dict[str, Any]:
    """Итог партии (``game.result()`` или прерванная партия)."""
    return {"type": "game_over", "result": dict(result)}


def make_chat(
    from_id: str | None,
    name: str,
    text: str,
    *,
    system: bool = False,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Сообщение чата; ``from_id=None`` — системное сообщение."""
    return {
        "type": "chat",
        "from": from_id,
        "name": name,
        "text": text,
        "system": system,
        "timestamp": timestamp or now_iso(),
    }


def make_error(code: str, message: str, *, fatal: bool = False) -> dict[str, Any]:
    """Ошибка обработки запроса; ``fatal=True`` — соединение будет закрыто."""
    return {"type": "error", "code": code, "message": message, "fatal": fatal}


def make_player_left(player_id: str, name: str) -> dict[str, Any]:
    """Игрок покинул стол (рассылается в фазе ``finished``)."""
    return {"type": "player_left", "player_id": player_id, "name": name}


def make_room_closed(reason: str, message: str) -> dict[str, Any]:
    """Стол закрыт хозяином или по другой причине."""
    return {"type": "room_closed", "reason": reason, "message": message}


def sanitize_chat(text: Any, *, max_length: int = MAX_CHAT_LENGTH) -> str | None:
    """Очищает текст чата.

    Нестроковые значения и текст без печатаемых символов дают ``None``.
    Переводы строк и табуляция превращаются в пробел, прочие управляющие и
    непечатаемые символы удаляются, пробелы схлопываются, результат
    обрезается до ``max_length`` символов.
    """
    if not isinstance(text, str):
        return None
    if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length <= 0:
        return None
    chars: list[str] = []
    for char in text:
        if char in "\r\n\t\v\f\u0085\u2028\u2029":
            chars.append(" ")
        elif char.isprintable():
            chars.append(char)
    cleaned = " ".join("".join(chars).split())
    if not cleaned:
        return None
    cleaned = cleaned[:max_length].strip()
    return cleaned or None
