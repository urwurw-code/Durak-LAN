"""Тесты сетевого слоя Durak LAN.

Только loopback и эфемерные порты; все ожидания ограничены дедлайном;
все сокеты, серверы, клиенты и потоки закрываются в fixture/finally.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from typing import Any

import pytest

from durak_lan.config import (
    ANNOUNCE_INTERVAL,
    APP_VERSION,
    MAX_CHAT_LENGTH,
    MAX_MESSAGE_BYTES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PROTOCOL_VERSION,
)
from durak_lan.engine.cards import Card
from durak_lan.engine.variants import RuleVariant
from durak_lan.network import (
    DiscoveryAnnouncer,
    DiscoveryListener,
    DurakClient,
    DurakServer,
    HostInfo,
    HostSession,
    MessageReader,
    ProtocolError,
    decode_message,
    encode_message,
    get_local_ip,
    make_chat,
    make_error,
    make_game_over,
    make_game_state,
    make_join,
    make_joined,
    make_lobby_state,
    make_player_left,
    make_room_closed,
    make_start_game,
    sanitize_chat,
)
from durak_lan.network import server as server_module

pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")

# Детерминированная раздача для полной партии: жадная политика на случайных
# раздачах иногда зацикливается (игроки по кругу забирают карты), поэтому
# тест фиксирует зерно, на котором партия из трёх игроков завершается за
# разумное число действий и задействует все шесть видов действий.
FULL_GAME_SEED = 15


# ---------------------------------------------------------------------------
# Общие помощники
# ---------------------------------------------------------------------------


def wait_for(
    predicate: Callable[[], Any],
    *,
    timeout: float = 5.0,
    interval: float = 0.01,
    message: str = "Условие не выполнилось вовремя",
) -> Any:
    """Ждёт, пока ``predicate()`` не станет истинным; иначе AssertionError."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"{message} (ждали {timeout} с)")
        time.sleep(interval)


def free_tcp_port() -> int:
    """Свободный TCP-порт на loopback."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def free_udp_port() -> int:
    """Свободный UDP-порт на loopback."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
    finally:
        probe.close()


def find_two_free_tcp_ports() -> tuple[int, int]:
    """Ищет пару соседних свободных TCP-портов ``p`` и ``p + 1``."""
    for _ in range(100):
        first = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            first.bind(("127.0.0.1", 0))
            port = int(first.getsockname()[1])
        finally:
            first.close()
        if port >= 65534:
            continue
        second = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            second.bind(("127.0.0.1", port + 1))
        except OSError:
            continue
        finally:
            second.close()
        return port, port + 1
    raise RuntimeError("Не удалось найти два соседних свободных TCP-порта.")


def iter_strings(value: Any) -> Iterator[str]:
    """Все строковые значения внутри JSON-подобной структуры."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_strings(item)


class Peer:
    """Клиент + накопленные события (удобно для ожиданий в тестах)."""

    def __init__(self, client: DurakClient, joined: Mapping[str, Any]) -> None:
        self.client = client
        self.joined = dict(joined)
        self.events: list[dict[str, Any]] = []

    @property
    def player_id(self) -> str:
        pid = self.client.player_id
        assert isinstance(pid, str)
        return pid

    def pump(self) -> list[dict[str, Any]]:
        new = self.client.poll()
        self.events.extend(new)
        return new

    def wait(
        self,
        predicate: Callable[[list[dict[str, Any]]], Any],
        *,
        timeout: float = 5.0,
        message: str | None = None,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            self.pump()
            if predicate(self.events):
                return self.events
            if time.monotonic() >= deadline:
                types = [m.get("type") for m in self.events]
                errors = [m for m in self.events if m.get("type") == "error"]
                raise AssertionError(
                    message
                    or f"Клиент {self.client.name} не дождался события за {timeout} с; типы: {types}; ошибки: {errors}"
                )
            time.sleep(0.01)

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        return [m for m in self.events if m.get("type") == msg_type]

    def last(self, msg_type: str) -> dict[str, Any]:
        messages = self.of_type(msg_type)
        assert messages, f"У клиента {self.client.name} нет сообщений {msg_type}"
        return messages[-1]

    def clear(self) -> None:
        self.events.clear()


class Lan:
    """Хозяин + гости с общим набором событий и гарантированным закрытием."""

    def __init__(self) -> None:
        self.host: HostSession | None = None
        self.host_events: list[dict[str, Any]] = []
        self.peers: list[Peer] = []
        self._clients: list[DurakClient] = []

    # -- запуск -------------------------------------------------------------
    def start_host(self, **kwargs: Any) -> HostSession:
        kwargs.setdefault("announce", False)
        kwargs.setdefault("tcp_port", 0)
        self.host = HostSession(**kwargs)
        self.host.start()
        return self.host

    def connect(self, name: str, *, timeout: float = 4.0) -> Peer:
        assert self.host is not None
        client = DurakClient(connect_timeout=timeout)
        self._clients.append(client)
        joined = client.connect("127.0.0.1", self.host.tcp_port, name, timeout=timeout)
        peer = Peer(client, joined)
        self.peers.append(peer)
        return peer

    def add_client(self, client: DurakClient) -> DurakClient:
        self._clients.append(client)
        return client

    # -- события хоста -------------------------------------------------------
    def host_pump(self) -> list[dict[str, Any]]:
        if self.host is None:
            return []
        new = self.host.poll()
        self.host_events.extend(new)
        return new

    def host_wait(
        self,
        predicate: Callable[[list[dict[str, Any]]], Any],
        *,
        timeout: float = 5.0,
        message: str | None = None,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            self.host_pump()
            if predicate(self.host_events):
                return self.host_events
            if time.monotonic() >= deadline:
                types = [m.get("type") for m in self.host_events]
                errors = [m for m in self.host_events if m.get("type") == "error"]
                raise AssertionError(
                    message or f"Хост не дождался события за {timeout} с; типы: {types}; ошибки: {errors}"
                )
            time.sleep(0.01)

    def host_last(self, msg_type: str) -> dict[str, Any]:
        messages = [m for m in self.host_events if m.get("type") == msg_type]
        assert messages, f"У хоста нет сообщений {msg_type}"
        return messages[-1]

    def host_lobby_state(self) -> dict[str, Any]:
        return self.host_last("lobby_state")

    def pump_all(self) -> None:
        for peer in self.peers:
            peer.pump()
        self.host_pump()

    def reset_events(self) -> None:
        self.pump_all()
        self.host_events.clear()
        for peer in self.peers:
            peer.clear()

    # -- закрытие ------------------------------------------------------------
    def close(self) -> None:
        for client in reversed(self._clients):
            try:
                client.close()
            except Exception:  # noqa: BLE001 - best effort при уборке
                pass
        self._clients.clear()
        if self.host is not None:
            try:
                self.host.close()
            except Exception:  # noqa: BLE001
                pass


@pytest.fixture
def lan() -> Iterator[Lan]:
    ctx = Lan()
    try:
        yield ctx
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# protocol.py
# ---------------------------------------------------------------------------


def test_encode_decode_roundtrip_and_wire_format() -> None:
    message = {
        "type": "chat",
        "from": None,
        "name": "Алиса",
        "text": "Привет, мир! ♠",
        "system": False,
        "timestamp": "2026-01-01T00:00:00+00:00",
    }
    data = encode_message(message)
    assert isinstance(data, bytes)
    assert data.endswith(b"\n")
    assert data.count(b"\n") == 1
    assert "Алиса".encode() in data  # ensure_ascii=False
    # Компактные разделители: ни пробелов после ':' и ',', ни лишних переводов строк.
    assert encode_message({"type": "ping", "t": 1}) == b'{"type":"ping","t":1}\n'
    assert decode_message(data) == message
    assert decode_message(data.decode("utf-8")) == message
    assert decode_message(b"  " + data + b"  \r\n") == message


@pytest.mark.parametrize(
    "bad",
    [None, [], "text", 42, {}, {"type": ""}, {"type": "   "}, {"type": 5}, {"no_type": 1}],
)
def test_encode_rejects_invalid_messages(bad: Any) -> None:
    with pytest.raises(ProtocolError):
        encode_message(bad)


def test_encode_rejects_oversized_and_non_serializable() -> None:
    with pytest.raises(ProtocolError):
        encode_message({"type": "chat", "text": "x" * MAX_MESSAGE_BYTES})
    with pytest.raises(ProtocolError):
        encode_message({"type": "x", "bad": {1, 2}})
    with pytest.raises(ProtocolError):
        encode_message({"type": "x", "bad": float("nan")})
    # Точная граница: ровно MAX_MESSAGE_BYTES байт (включая \n) допустимо.
    overhead = len(encode_message({"type": "ping", "t": ""}))
    exactly = {"type": "ping", "t": "x" * (MAX_MESSAGE_BYTES - overhead)}
    data = encode_message(exactly)
    assert len(data) == MAX_MESSAGE_BYTES
    assert decode_message(data) == exactly
    with pytest.raises(ProtocolError):
        encode_message({"type": "ping", "t": "x" * (MAX_MESSAGE_BYTES - overhead + 1)})


@pytest.mark.parametrize(
    "line",
    [
        b"",
        "   ",
        "\n\t ",
        b"not json",
        b"[1,2,3]",
        b'"string"',
        b"123",
        b"null",
        b'{"no_type": 1}',
        b'{"type": 5}',
        b'{"type": ""}',
        b'{"type": "chat", "x": }',
        b"\xff\xfe",
        '{"type": "chat"} хвост',
        None,
        123,
    ],
)
def test_decode_rejects_bad_input(line: Any) -> None:
    with pytest.raises(ProtocolError):
        decode_message(line)


def test_reader_multiple_messages_fragmented_with_split_utf8() -> None:
    first = {"type": "chat", "text": "Привет"}
    second = {"type": "ping", "t": 1}
    third = {"type": "pong", "t": None}
    stream = encode_message(first) + encode_message(second) + encode_message(third)
    reader = MessageReader()
    collected: list[dict[str, Any]] = []
    # По одному байту: многобайтовые UTF-8-символы гарантированно режутся.
    for byte in stream:
        collected.extend(reader.feed(bytes([byte])))
    assert collected == [first, second, third]
    assert reader.pending == 0

    reader = MessageReader()
    assert reader.feed(encode_message(first) + encode_message(second)) == [first, second]
    data = encode_message(third)
    assert reader.feed(data[:5]) == []
    assert reader.pending == 5
    assert reader.feed(data[5:]) == [third]
    assert reader.pending == 0


def test_reader_reset_discards_partial_line() -> None:
    reader = MessageReader()
    assert reader.feed(b'{"type":"ping"') == []
    assert reader.pending > 0
    reader.reset()
    assert reader.pending == 0
    assert reader.feed(b'{"type":"ping","t":1}\n') == [{"type": "ping", "t": 1}]


@pytest.mark.parametrize(
    "bad_chunk",
    [b"not json\n", b"[1,2]\n", b"\n", b"   \r\n", b'{"x":1}\n', b"\xff\xfe\n"],
)
def test_reader_protocol_error_clears_buffer_and_recovers(bad_chunk: bytes) -> None:
    reader = MessageReader()
    assert reader.feed(b'{"type":"ping"') == []  # незавершённый хвост в буфере
    with pytest.raises(ProtocolError):
        reader.feed(bad_chunk)
    assert reader.pending == 0
    assert reader.feed(b'{"type":"ping","t":1}\n') == [{"type": "ping", "t": 1}]


def test_reader_error_in_same_chunk_discards_preceding_valid_messages() -> None:
    reader = MessageReader()
    with pytest.raises(ProtocolError):
        reader.feed(encode_message({"type": "ping", "t": 1}) + b"garbage\n")
    assert reader.pending == 0
    assert reader.feed(b'{"type":"ping","t":2}\n') == [{"type": "ping", "t": 2}]


def test_reader_oversized_line_and_buffer() -> None:
    reader = MessageReader()
    with pytest.raises(ProtocolError):
        reader.feed(b"x" * (MAX_MESSAGE_BYTES + 10))
    assert reader.pending == 0
    assert reader.feed(b'{"type":"ping","t":1}\n') == [{"type": "ping", "t": 1}]
    with pytest.raises(ProtocolError):
        reader.feed(b"x" * (MAX_MESSAGE_BYTES + 10) + b"\n")
    assert reader.pending == 0
    assert reader.feed(b'{"type":"ping","t":1}\n') == [{"type": "ping", "t": 1}]


def test_sanitize_chat() -> None:
    assert sanitize_chat("  Привет,\n\tмир!  ") == "Привет, мир!"
    assert sanitize_chat("а\r\nб") == "а б"
    assert sanitize_chat("a\x00b\x07c") == "abc"
    assert sanitize_chat("a\u200bb") == "ab"
    assert sanitize_chat("") is None
    assert sanitize_chat("   \n\t  ") is None
    assert sanitize_chat("\x00\x01\x02") is None
    assert sanitize_chat(None) is None
    assert sanitize_chat(123) is None
    assert sanitize_chat(["текст"]) is None
    assert sanitize_chat("абвгд", max_length=3) == "абв"
    assert sanitize_chat("абвгд", max_length=0) is None
    assert sanitize_chat("a" * 1000) == "a" * MAX_CHAT_LENGTH
    assert sanitize_chat("  x   y ") == "x y"
    assert sanitize_chat("emoji 😀 ok") == "emoji 😀 ok"
    cleaned = sanitize_chat("строка\nвторая")
    assert cleaned == "строка вторая" and "\n" not in cleaned


def test_basic_builders_have_exact_shapes() -> None:
    assert make_join("Алиса") == {
        "type": "join",
        "name": "Алиса",
        "version": APP_VERSION,
        "protocol": PROTOCOL_VERSION,
    }
    assert make_join("A", "9.9") == {
        "type": "join",
        "name": "A",
        "version": "9.9",
        "protocol": PROTOCOL_VERSION,
    }
    assert make_joined("pid-1", "Алиса") == {
        "type": "joined",
        "player_id": "pid-1",
        "name": "Алиса",
        "version": APP_VERSION,
    }
    assert make_joined("pid-1", "Алиса", "2.0")["version"] == "2.0"
    assert make_error("code", "сообщение") == {
        "type": "error",
        "code": "code",
        "message": "сообщение",
        "fatal": False,
    }
    assert make_error("code", "сообщение", fatal=True)["fatal"] is True
    assert make_player_left("pid-1", "Алиса") == {
        "type": "player_left",
        "player_id": "pid-1",
        "name": "Алиса",
    }
    assert make_room_closed("host_closed", "Стол закрыт") == {
        "type": "room_closed",
        "reason": "host_closed",
        "message": "Стол закрыт",
    }
    view = {"you": "pid-1", "seq": 3}
    assert make_game_state(view) == {"type": "game_state", "state": view}
    view["seq"] = 99  # словарь состояния — копия верхнего уровня
    assert make_game_state({"a": 1})["state"] == {"a": 1}
    result = {"is_over": True, "fool": None}
    game_over = make_game_over(result)
    assert game_over == {"type": "game_over", "result": result}
    assert game_over["result"] is not result


def test_chat_builder_and_timestamp() -> None:
    chat = make_chat("pid-1", "Алиса", "Привет")
    assert chat["type"] == "chat"
    assert chat["from"] == "pid-1"
    assert chat["name"] == "Алиса"
    assert chat["text"] == "Привет"
    assert chat["system"] is False
    assert isinstance(chat["timestamp"], str) and chat["timestamp"]
    parsed = datetime.fromisoformat(chat["timestamp"])
    assert parsed.tzinfo is not None
    system = make_chat(None, "Система", "Игрок вышел", system=True, timestamp="T-1")
    assert system == {
        "type": "chat",
        "from": None,
        "name": "Система",
        "text": "Игрок вышел",
        "system": True,
        "timestamp": "T-1",
    }


PLAYERS = [
    {
        "id": "h",
        "name": "Хозяин",
        "seat": 0,
        "ready": True,
        "is_host": True,
        "connected": True,
        "conn": object(),
    },
    {
        "id": "a",
        "name": "Алиса",
        "seat": 1,
        "ready": False,
        "is_host": False,
        "connected": True,
        "conn": object(),
        "extra": "drop-me",
    },
]


def test_make_lobby_state_shapes_and_personalization() -> None:
    rules = RuleVariant(transfer_enabled=True, deck_size=52)
    message = make_lobby_state(PLAYERS, rules, "h", "a", room_name="Стол", can_start=False)
    assert message["type"] == "lobby_state"
    assert message["you"] == "a" and message["host_id"] == "h"
    assert message["rules"] == rules.to_dict()
    assert message["room_name"] == "Стол" and message["phase"] == "lobby"
    assert message["can_start"] is False
    assert message["min_players"] == MIN_PLAYERS and message["max_players"] == MAX_PLAYERS
    assert message["your_ready"] is False
    assert message["players"] == [
        {
            "id": "h",
            "name": "Хозяин",
            "seat": 0,
            "ready": True,
            "is_host": True,
            "connected": True,
        },
        {
            "id": "a",
            "name": "Алиса",
            "seat": 1,
            "ready": False,
            "is_host": False,
            "connected": True,
        },
    ]
    as_host = make_lobby_state(PLAYERS, rules.to_dict(), "h", "h", room_name="Стол", can_start=True)
    assert as_host["your_ready"] is True and as_host["can_start"] is True
    unknown = make_lobby_state(
        PLAYERS, rules.to_dict(), "h", "nobody", room_name="Стол", can_start=True, phase="finished"
    )
    assert unknown["your_ready"] is False and unknown["phase"] == "finished"
    assert PLAYERS[1]["extra"] == "drop-me"  # исходные словари не изменены


def test_make_start_game_shapes() -> None:
    players = [
        {"id": "a", "name": "Алиса", "seat": 1, "ready": True, "extra": 1},
        {"id": "h", "name": "Хозяин", "seat": 0},
    ]
    rules = RuleVariant(transfer_enabled=True)
    message = make_start_game("a", ["6S", Card.from_code("TH")], players, rules)
    assert set(message) == {"type", "your_id", "hand", "players", "rules"}
    assert message["type"] == "start_game" and message["your_id"] == "a"
    assert message["hand"] == ["6S", "TH"]
    assert message["players"] == [
        {"id": "a", "name": "Алиса", "seat": 1},
        {"id": "h", "name": "Хозяин", "seat": 0},
    ]
    assert message["rules"] == rules.to_dict()
    assert make_start_game("a", [], players, rules.to_dict())["rules"] == rules.to_dict()


def test_every_builder_message_roundtrips_through_wire() -> None:
    rules = RuleVariant(transfer_enabled=True)
    messages = [
        make_join("Алиса"),
        make_joined("p", "Алиса"),
        make_lobby_state(PLAYERS, rules, "h", "a", room_name="Стол", can_start=False),
        make_start_game("a", ["6S"], PLAYERS, rules),
        make_game_state({"you": "a", "hand": ["6S"], "seq": 0}),
        make_game_over({"is_over": True, "aborted": False}),
        make_chat("p", "Алиса", "Привет"),
        make_chat(None, "Система", "т", system=True),
        make_error("bad", "плохо", fatal=True),
        make_player_left("p", "Алиса"),
        make_room_closed("host_closed", "закрыто"),
    ]
    for message in messages:
        assert decode_message(encode_message(message)) == message


def test_get_local_ip_returns_ipv4_string() -> None:
    ip = get_local_ip()
    assert isinstance(ip, str) and ip
    assert ipaddress.ip_address(ip).version == 4


# ---------------------------------------------------------------------------
# discovery.py
# ---------------------------------------------------------------------------


def test_discovery_announcer_listener_loopback_roundtrip() -> None:
    port = free_udp_port()
    changes: list[float] = []
    ttl = 0.6
    rules = RuleVariant(transfer_enabled=True)
    listener = DiscoveryListener(
        port=port,
        bind_address="127.0.0.1",
        ttl=ttl,
        on_change=lambda: changes.append(time.monotonic()),
    )
    announcer = DiscoveryAnnouncer(
        name="Стол тест",
        tcp_port=5555,
        discovery_port=port,
        players_provider=lambda: 2,
        interval=0.1,
        broadcast_addresses=["127.0.0.1"],
        max_players=4,
        rules=rules,
    )
    try:
        listener.start()
        assert listener.running and listener.port == port
        announcer.start()
        hosts = wait_for(
            lambda: listener.hosts() or None,
            timeout=5.0,
            message="Слушатель не увидел UDP-анонс",
        )
        assert isinstance(hosts, list) and len(hosts) == 1
        host = hosts[0]
        assert isinstance(host, HostInfo)
        assert host.name == "Стол тест"
        assert host.ip == "127.0.0.1"
        assert host.tcp_port == 5555
        assert host.players == 2
        assert host.max_players == 4
        assert host.version == APP_VERSION
        assert host.rules == rules.to_dict()
        assert isinstance(host.last_seen, float)
        assert host.last_seen <= time.monotonic()
        assert host.key == ("127.0.0.1", 5555)
        wait_for(lambda: len(changes) >= 1, timeout=2.0, message="on_change не вызван при появлении хоста")

        # update() меняет имя, порт и число игроков
        announcer.update(name="Новый стол", tcp_port=5556, players_provider=lambda: 3)
        wait_for(
            lambda: any(h.name == "Новый стол" and h.tcp_port == 5556 and h.players == 3 for h in listener.hosts()),
            timeout=5.0,
            message="update() не отразился в следующих анонсах",
        )
        # hosts() возвращает копию списка и копию rules
        copy = listener.hosts()
        copy.clear()
        assert listener.hosts(), "очистка возвращённого списка не должна менять слушатель"
        fresh = listener.hosts()
        fresh[0].rules["injected"] = True
        assert all("injected" not in h.rules for h in listener.hosts())

        listener.clear()
        assert listener.hosts() == []
        wait_for(
            lambda: len(listener.hosts()) >= 1,
            timeout=5.0,
            message="после clear() новые анонсы не появились",
        )

        # stop() прерывает рассылку; через ttl запись исчезает
        changes_before_expiry = len(changes)
        announcer.stop()
        announcer.stop()  # идемпотентно
        wait_for(
            lambda: listener.hosts() == [],
            timeout=ttl + 4.0,
            message="запись не истекла после ttl",
        )
        assert len(changes) > changes_before_expiry, "on_change не вызван при истечении ttl"
        time.sleep(0.25)
        assert listener.hosts() == [], "после stop() анонсер не должен ничего присылать"
    finally:
        announcer.stop()
        listener.stop()


def test_discovery_stop_latency() -> None:
    port = free_udp_port()
    listener = DiscoveryListener(port=port, bind_address="127.0.0.1", ttl=1.0)
    announcer = DiscoveryAnnouncer(
        name="Стол",
        tcp_port=5555,
        discovery_port=port,
        interval=ANNOUNCE_INTERVAL,
        broadcast_addresses=["127.0.0.1"],
    )
    try:
        listener.start()
        announcer.start()
        time.sleep(0.1)
        started = time.monotonic()
        listener.stop()
        listener_elapsed = time.monotonic() - started
        started = time.monotonic()
        announcer.stop()
        announcer_elapsed = time.monotonic() - started
        assert listener_elapsed < 0.5, f"stop() слушателя занял {listener_elapsed:.3f} с"
        assert announcer_elapsed < 0.5, f"stop() анонсера занял {announcer_elapsed:.3f} с"
        assert not listener.running and not announcer.running
    finally:
        announcer.stop()
        listener.stop()


def _send_udp(sock: socket.socket, port: int, payload: Mapping[str, Any] | bytes) -> None:
    if isinstance(payload, (bytes, bytearray)):
        data = bytes(payload)
    else:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sock.sendto(data, ("127.0.0.1", port))


def test_listener_validates_sorts_updates_expires_and_clears() -> None:
    port = free_udp_port()
    changes: list[int] = []
    listener = DiscoveryListener(
        port=port,
        bind_address="127.0.0.1",
        ttl=0.5,
        on_change=lambda: changes.append(len(changes)),
    )
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    base: dict[str, Any] = {
        "type": "durak_announce",
        "name": "Стол",
        "tcp_port": 5000,
        "version": APP_VERSION,
        "players": 1,
        "max_players": 6,
    }
    try:
        listener.start()
        invalid: list[Any] = [
            {**base, "type": "other"},
            {**base, "name": ""},
            {**base, "name": "   "},
            {**base, "name": "x" * 65},
            {**base, "tcp_port": 0},
            {**base, "tcp_port": 65536},
            {**base, "tcp_port": "5000"},
            {**base, "tcp_port": True},
            {**base, "players": -1},
            {**base, "players": "1"},
            {**base, "players": True},
            {**base, "version": 1},
            {**base, "version": None},
            b"not json at all",
            b"\xff\xfe",
            b"[]",
            b'{"type":"durak_announce"}',
        ]
        for payload in invalid:
            _send_udp(sender, port, payload)
        time.sleep(0.35)
        assert listener.hosts() == [], "невалидные анонсы не должны попадать в список"
        assert changes == [], "on_change не должен вызываться для отклонённых датаграмм"

        # Граничное допустимое имя (64 символа) и необязательные поля.
        longest = {**base, "name": "Я" * 64, "tcp_port": 5010}
        _send_udp(sender, port, longest)
        wait_for(lambda: len(listener.hosts()) == 1, timeout=3.0, message="анонс с именем в 64 символа отклонён")

        _send_udp(sender, port, base)
        beta = {**base, "name": "beta", "tcp_port": 5001, "players": 2}
        alpha = {**base, "name": "Alpha", "tcp_port": 5002}
        _send_udp(sender, port, beta)
        _send_udp(sender, port, alpha)
        hosts = wait_for(
            lambda: listener.hosts() if len(listener.hosts()) == 4 else None,
            timeout=3.0,
            message="валидные анонсы не дошли",
        )
        assert [h.name for h in hosts] == ["Alpha", "beta", "Стол", "Я" * 64]
        assert [h.tcp_port for h in hosts] == [5002, 5001, 5000, 5010]
        assert all(h.ip == "127.0.0.1" for h in hosts)

        # Обновление того же ключа (ip, tcp_port) не плодит дублей.
        changes_before_update = len(changes)
        _send_udp(sender, port, {**beta, "players": 4, "max_players": 5})
        wait_for(
            lambda: any(h.tcp_port == 5001 and h.players == 4 and h.max_players == 5 for h in listener.hosts()),
            timeout=3.0,
            message="обновление существующей записи не применилось",
        )
        assert len(listener.hosts()) == 4
        assert len(changes) > changes_before_update, "on_change не вызван при изменении полей хоста"

        # clear() забывает всех
        listener.clear()
        assert listener.hosts() == []
        listener.clear()  # повторно — безопасно

        # Истечение по ttl: после последнего анонса записи исчезают.
        _send_udp(sender, port, base)
        wait_for(lambda: len(listener.hosts()) == 1, timeout=3.0)
        changes_before_expiry = len(changes)
        wait_for(
            lambda: listener.hosts() == [],
            timeout=0.5 + 3.0,
            message="записи не истекли по ttl",
        )
        assert len(changes) > changes_before_expiry, "on_change не вызван при истечении записей"
    finally:
        listener.stop()
        listener.stop()  # идемпотентно
        sender.close()


def test_listener_bind_failure_releases_socket_and_raises() -> None:
    created: list[socket.socket] = []

    def factory(*args: Any, **kwargs: Any) -> socket.socket:
        sock = socket.socket(*args, **kwargs)
        created.append(sock)
        return sock

    listener = DiscoveryListener(
        port=free_udp_port(),
        bind_address="203.0.113.1",  # TEST-NET-3: локальный bind невозможен
        ttl=1.0,
        socket_factory=factory,
    )
    try:
        with pytest.raises(OSError):
            listener.start()
        assert created, "фабрика сокетов должна была быть вызвана"
        assert all(sock.fileno() == -1 for sock in created), "сокет после ошибки bind не закрыт"
        assert listener.running is False
    finally:
        listener.stop()


def test_announcer_survives_send_and_socket_errors() -> None:
    attempts = {"created": 0, "closed": 0, "sent": 0}

    class BrokenSocket:
        def setsockopt(self, *args: Any) -> None:
            return None

        def sendto(self, data: bytes, address: Any) -> None:
            attempts["sent"] += 1
            raise OSError("сеть недоступна")

        def close(self) -> None:
            attempts["closed"] += 1

    def factory(*args: Any) -> BrokenSocket:
        attempts["created"] += 1
        return BrokenSocket()

    announcer = DiscoveryAnnouncer(
        name="Стол",
        tcp_port=5555,
        discovery_port=5556,
        interval=0.03,
        broadcast_addresses=["127.0.0.1", "127.0.0.2"],
        socket_factory=factory,
    )
    try:
        announcer.announce_once()  # не должно бросить
        assert attempts["created"] == 1 and attempts["sent"] == 2
        announcer.start()
        wait_for(lambda: attempts["sent"] >= 8, timeout=3.0, message="поток анонсера остановился после ошибок sendto")
        announcer.stop()
        assert attempts["closed"] == 1, "stop() должен закрыть UDP-сокет"
        sent_after_stop = attempts["sent"]
        time.sleep(0.25)
        assert attempts["sent"] == sent_after_stop, "после stop() рассылка продолжается"
    finally:
        announcer.stop()

    # Фабрика сокета падает — announce_once и поток не должны падать.
    fail_calls = {"n": 0}

    def failing_factory(*args: Any) -> Any:
        fail_calls["n"] += 1
        raise OSError("нет сети")

    failing = DiscoveryAnnouncer(
        name="Стол",
        tcp_port=5555,
        discovery_port=5556,
        interval=0.03,
        socket_factory=failing_factory,
    )
    try:
        failing.announce_once()  # не должно бросить
        failing.start()
        wait_for(lambda: fail_calls["n"] >= 3, timeout=3.0, message="поток не пережил ошибку создания сокета")
        failing.stop()
    finally:
        failing.stop()


def test_server_announce_is_discovered_with_players_and_rules() -> None:
    """Связка HostSession → DiscoveryAnnouncer → DiscoveryListener."""
    port = free_udp_port()
    listener = DiscoveryListener(port=port, bind_address="127.0.0.1", ttl=2.0)
    host = HostSession(
        "Хозяин",
        room_name="Стол с анонсом",
        tcp_port=0,
        announce=True,
        announce_interval=0.1,
        discovery_port=port,
        broadcast_addresses=["127.0.0.1"],
        host_address="127.0.0.1",
    )
    client: DurakClient | None = None
    try:
        listener.start()
        host.start()
        rules = RuleVariant(transfer_enabled=True)
        host.send_rules(rules)
        info = wait_for(
            lambda: next((h for h in listener.hosts() if h.tcp_port == host.tcp_port), None),
            timeout=5.0,
            message="обнаружение не увидело стол, открытый HostSession",
        )
        assert info.name == "Стол с анонсом" and info.ip == "127.0.0.1"
        assert info.tcp_port == host.tcp_port == host.port
        assert info.players == 1 and info.max_players == MAX_PLAYERS
        assert info.version == APP_VERSION
        wait_for(
            lambda: next(
                (h for h in listener.hosts() if h.tcp_port == host.tcp_port and h.rules == rules.to_dict()),
                None,
            ),
            timeout=5.0,
            message="текущие правила стола не попали в UDP-анонс",
        )
        client = DurakClient(connect_timeout=2.0)
        client.connect("127.0.0.1", host.tcp_port, "Гость", timeout=2.0)
        wait_for(
            lambda: next(
                (h for h in listener.hosts() if h.tcp_port == host.tcp_port and h.players == 2),
                None,
            ),
            timeout=5.0,
            message="число игроков в UDP-анонсе не обновилось после входа гостя",
        )
        host.close()
        # После закрытия стола новые анонсы не приходят и запись истекает по ttl.
        wait_for(
            lambda: all(h.tcp_port != host.tcp_port for h in listener.hosts()),
            timeout=2.0 + 4.0,
            message="анонс закрытого стола не истёк по ttl",
        )
    finally:
        if client is not None:
            client.close()
        host.close()
        listener.stop()


# ---------------------------------------------------------------------------
# client.py: ошибки подключения и рукопожатия
# ---------------------------------------------------------------------------


def test_client_connect_refused_is_connection_error_and_connect_is_single_use() -> None:
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = int(blocker.getsockname()[1])
    client = DurakClient(connect_timeout=1.0)
    try:
        # Никто не вызывает accept, но очередь listen уже принимает соединения;
        # поэтому занимаем порт «молчащим» сервером лишь для проверки таймаута,
        # а для отказа используем заведомо свободный порт.
        silent = blocker
        other_port = free_tcp_port()
        with pytest.raises(ConnectionError) as excinfo:
            client.connect("127.0.0.1", other_port, "Гость", timeout=1.0)
        text = str(excinfo.value)
        assert "127.0.0.1" in text and str(other_port) in text
        assert client.connected is False and client.player_id is None
        with pytest.raises(ConnectionError):
            client.send({"type": "ping", "t": 1})
        with pytest.raises(RuntimeError):
            client.connect("127.0.0.1", port, "Гость", timeout=0.5)
        client.close()
        client.close()
    finally:
        silent.close()


def test_client_handshake_timeout_against_silent_server() -> None:
    silent = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    port = int(silent.getsockname()[1])
    client = DurakClient(connect_timeout=0.3)
    try:
        started = time.monotonic()
        with pytest.raises((ConnectionError, TimeoutError)) as excinfo:
            client.connect("127.0.0.1", port, "Гость")
        elapsed = time.monotonic() - started
        assert 0.2 <= elapsed < 3.0, f"таймаут рукопожатия не сработал вовремя: {elapsed:.2f} с"
        text = str(excinfo.value).lower()
        assert "ожидан" in text or "время" in text
        assert client.connected is False and client.player_id is None
        client.close()
        assert client.poll() == [], "close() не должен порождать synthetic disconnected"
    finally:
        silent.close()


def test_host_session_convenience_and_lifecycle() -> None:
    session = HostSession("  Иван  ", room_name=None, tcp_port=0, announce=False)
    assert session.connected is False
    assert session.player_id is None
    assert session.poll() == []
    assert session.tcp_port == 0 and session.port == 0
    assert session.name == "Иван" and session.room_name == "Стол Иван"
    assert session.server is None
    with pytest.raises(ConnectionError):
        session.send({"type": "ping", "t": 1})
    with pytest.raises(ConnectionError):
        session.start_game()
    session.start()
    session.start()  # идемпотентно
    try:
        assert session.connected is True
        assert session.player_id is not None and session.player_id.startswith("host-")
        assert session.tcp_port == session.port and session.tcp_port > 0
        assert isinstance(session.local_ip, str) and session.local_ip
        assert session.host == session.local_ip
        assert session.room_name == "Стол Иван"
        initial = session.poll()
        assert len(initial) == 1
        assert initial[0]["type"] == "lobby_state" and initial[0]["you"] == session.player_id
        assert session.poll() == []
        assert session.server is not None and session.server.running

        # ready хозяина игнорируется (он всегда готов), ответа нет.
        session.send_ready(True)
        session.send_ready(False)
        session.send_chat("  Привет,\n стол!  ")
        session.send({"type": "ping", "t": "abc"})
        session.send({"type": "definitely_unknown"})
        session.send({"type": "set_rules", "rules": {"deck_size": 52, "transfer_enabled": True}})
        session.send_rules({"deck_size": 52, "transfer_enabled": True})  # Mapping
        session.send({"type": "chat", "text": 123})
        messages = session.poll()
        assert [m["type"] for m in messages] == [
            "chat",
            "pong",
            "error",
            "lobby_state",
            "lobby_state",
            "error",
        ]
        chat, pong, unknown, lobby1, lobby2, empty_chat = messages
        assert chat["from"] == session.player_id and chat["name"] == "Иван"
        assert chat["text"] == "Привет, стол!" and chat["system"] is False
        assert pong == {"type": "pong", "t": "abc"}
        assert unknown["code"] == "unknown_message" and unknown["fatal"] is False
        expected_rules = RuleVariant(deck_size=52, transfer_enabled=True).to_dict()
        assert lobby1["rules"] == expected_rules and lobby2["rules"] == expected_rules
        assert lobby1["your_ready"] is True and lobby1["can_start"] is False
        assert empty_chat["code"] == "empty_chat"
        assert session.poll() == []

        # Некорректные сообщения хозяина не бросают исключений, а возвращаются error.
        session.send({"type": "start_game"})  # одному нельзя
        session.send({"type": "back_to_lobby"})  # партия не окончена
        session.send({"type": "action", "action": {"type": "pass"}})  # не в партии
        session.send({"type": "join", "name": "Кто-то"})  # хозяин уже за столом
        messages = session.poll()
        assert [m["type"] for m in messages] == ["error", "error", "error", "error"]
        assert [m["code"] for m in messages] == [
            "cannot_start",
            "cannot_return_to_lobby",
            "not_in_game",
            "already_joined",
        ]
        assert all(m["fatal"] is False for m in messages)
        assert session.connected is True
    finally:
        session.close()
    session.close()  # идемпотентно
    assert session.connected is False
    assert session.poll() == [{"type": "room_closed", "reason": "host_closed", "message": "Хозяин закрыл стол."}]
    assert session.poll() == []
    with pytest.raises(ConnectionError):
        session.send({"type": "ping", "t": 1})
    with pytest.raises(RuntimeError):
        session.start()


# ---------------------------------------------------------------------------
# server.py напрямую: порты, лимит игроков, устойчивость
# ---------------------------------------------------------------------------


def test_server_port_retry_ephemeral_inbox_and_restart_refusal() -> None:
    port, next_port = find_two_free_tcp_ports()
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", port))
    blocker.listen(1)
    servers: list[DurakServer] = []
    try:
        server = DurakServer(host_name="Хозяин", port=port, bind_retries=2, announce=False, host_address="127.0.0.1")
        servers.append(server)
        assert server.port == port and server.running is False and server.started is False
        assert server.phase == "lobby" and server.version == APP_VERSION
        assert server.room_name == "Стол Хозяин"
        assert server.host_id.startswith("host-")
        server.start()
        assert server.port == next_port, "при конфликте порт должен сдвигаться на следующий"
        assert server.running and server.started
        # Начальное lobby_state уже лежит в inbox хоста.
        initial = server.drain_host_messages()
        assert len(initial) == 1
        lobby = initial[0]
        assert lobby["type"] == "lobby_state" and lobby["you"] == server.host_id
        assert lobby["players"] == [
            {
                "id": server.host_id,
                "name": "Хозяин",
                "seat": 0,
                "ready": True,
                "is_host": True,
                "connected": True,
            }
        ]
        assert lobby["your_ready"] is True and lobby["can_start"] is False
        assert server.drain_host_messages() == []
        assert server.player_count == 1 and len(server.connected_players) == 1

        # Исчерпание попыток: bind_retries=1 и занятый порт → OSError.
        exhausted = DurakServer(port=port, bind_retries=1, announce=False, host_address="127.0.0.1")
        servers.append(exhausted)
        with pytest.raises(OSError):
            exhausted.start()
        assert exhausted.running is False and exhausted.started is False

        # port=0 → эфемерный порт, выбранный ОС.
        ephemeral = DurakServer(port=0, announce=False, host_address="127.0.0.1")
        servers.append(ephemeral)
        ephemeral.start()
        assert ephemeral.port > 0 and ephemeral.port not in (port, next_port)

        server.stop()
        server.stop()  # идемпотентно
        assert server.running is False and server.started is False
        assert server.drain_host_messages()[-1]["type"] == "room_closed"
        with pytest.raises(RuntimeError):
            server.start()
    finally:
        blocker.close()
        for item in servers:
            try:
                item.stop()
            except Exception:  # noqa: BLE001
                pass


def _recv_until(
    sock: socket.socket,
    predicate: Callable[[list[dict[str, Any]]], bool],
    *,
    timeout: float = 3.0,
) -> list[dict[str, Any]]:
    """Читает сообщения из сырого сокета, пока predicate не станет истинным."""
    reader = MessageReader()
    messages: list[dict[str, Any]] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        try:
            chunk = sock.recv(4096)
        except (socket.timeout, TimeoutError):
            continue
        except OSError:
            break
        if not chunk:
            break
        messages.extend(reader.feed(chunk))
        if predicate(messages):
            break
    return messages


def _recv_eof(sock: socket.socket, *, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        try:
            chunk = sock.recv(4096)
        except (socket.timeout, TimeoutError):
            return False
        except OSError:
            return True
        if not chunk:
            return True
    return False


def test_server_rejects_unjoined_and_garbage_but_stays_alive() -> None:
    server = DurakServer(port=0, announce=False, host_address="127.0.0.1")
    server.start()
    normal: DurakClient | None = None
    try:
        # 1) Сообщение до join → error not_joined (fatal) и закрытие.
        raw = socket.create_connection(("127.0.0.1", server.port), timeout=2.0)
        try:
            raw.sendall(encode_message({"type": "chat", "text": "привет"}))
            messages = _recv_until(raw, lambda ms: any(m.get("type") == "error" for m in ms))
            error = next(m for m in messages if m.get("type") == "error")
            assert error["code"] == "not_joined" and error["fatal"] is True
            assert error["message"]
            assert _recv_eof(raw), "после fatal-ошибки сервер должен закрыть соединение"
        finally:
            raw.close()

        # 2) Мусор вместо JSON → error bad_message (fatal), сервер жив.
        raw2 = socket.create_connection(("127.0.0.1", server.port), timeout=2.0)
        try:
            raw2.sendall(b"{this is not json}\n")
            messages2 = _recv_until(raw2, lambda ms: any(m.get("type") == "error" for m in ms))
            error2 = next(m for m in messages2 if m.get("type") == "error")
            assert error2["code"] == "bad_message" and error2["fatal"] is True
            assert _recv_eof(raw2)
        finally:
            raw2.close()

        # 3) Слишком большое сообщение без перевода строки → bad_message, сервер жив.
        raw3 = socket.create_connection(("127.0.0.1", server.port), timeout=2.0)
        try:
            raw3.sendall(b"x" * (MAX_MESSAGE_BYTES + 16))
            messages3 = _recv_until(raw3, lambda ms: any(m.get("type") == "error" for m in ms))
            assert any(m.get("type") == "error" and m.get("code") == "bad_message" for m in messages3)
        finally:
            raw3.close()

        # 4) После всего этого обычный клиент подключается и работает.
        normal = DurakClient(connect_timeout=3.0)
        joined = normal.connect("127.0.0.1", server.port, "Нормальный", timeout=3.0)
        assert joined["name"] == "Нормальный" and normal.player_id == joined["player_id"]
        assert normal.connected
        normal.send_chat("всё хорошо")
        collected: list[dict[str, Any]] = []
        deadline = time.monotonic() + 3.0
        while not any(m.get("type") == "chat" for m in collected) and time.monotonic() < deadline:
            collected.extend(normal.poll())
            time.sleep(0.01)
        assert any(m.get("type") == "chat" and m.get("text") == "всё хорошо" for m in collected)
        assert server.running
    finally:
        if normal is not None:
            normal.close()
        server.stop()


class _DirectGame:
    """Небольшая обвязка для DurakServer без HostSession."""

    def __init__(self, server: DurakServer) -> None:
        self.server = server
        self.host_events: list[dict[str, Any]] = []
        self.clients: list[tuple[DurakClient, list[dict[str, Any]]]] = []

    def pump_host(self) -> list[dict[str, Any]]:
        self.host_events.extend(self.server.drain_host_messages())
        return self.host_events

    def host_wait(
        self, predicate: Callable[[list[dict[str, Any]]], Any], *, timeout: float = 5.0
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            self.pump_host()
            if predicate(self.host_events):
                return self.host_events
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Хост (DurakServer) не дождался события; типы: {[m.get('type') for m in self.host_events]}"
                )
            time.sleep(0.01)

    def connect(self, name: str, *, timeout: float = 3.0) -> tuple[DurakClient, list[dict[str, Any]], dict[str, Any]]:
        client = DurakClient(connect_timeout=timeout)
        joined = client.connect("127.0.0.1", self.server.port, name, timeout=timeout)
        events: list[dict[str, Any]] = []
        self.clients.append((client, events))
        return client, events, joined

    def client_wait(
        self,
        client: DurakClient,
        events: list[dict[str, Any]],
        predicate: Callable[[list[dict[str, Any]]], Any],
        *,
        timeout: float = 5.0,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while True:
            events.extend(client.poll())
            if predicate(events):
                return events
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Клиент {client.name} не дождался события; типы: {[m.get('type') for m in events]}"
                )
            time.sleep(0.01)

    def close(self) -> None:
        for client, _events in reversed(self.clients):
            client.close()
        for client, _events in self.clients:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def test_direct_server_room_full_and_join_during_game_rejected() -> None:
    server = DurakServer(host_name="Хозяин", port=0, announce=False, host_address="127.0.0.1", max_players=2)
    server.start()
    game = _DirectGame(server)
    stray: list[DurakClient] = []
    try:
        first, first_events, joined = game.connect("Первый")
        assert joined["name"] == "Первый"
        game.host_wait(lambda ev: any(m.get("type") == "lobby_state" and len(m["players"]) == 2 for m in ev))
        game.client_wait(
            first,
            first_events,
            lambda ev: any(m.get("type") == "lobby_state" and m.get("you") == first.player_id for m in ev),
        )

        # Стол заполнен (max_players=2: хозяин + Первый).
        full = DurakClient(connect_timeout=2.0)
        stray.append(full)
        with pytest.raises(ConnectionError) as excinfo:
            full.connect("127.0.0.1", server.port, "Лишний", timeout=2.0)
        assert "заполнен" in str(excinfo.value).lower()
        assert server.running and server.player_count == 2

        # Первый готов → старт.
        first.send_ready(True)
        game.host_wait(lambda ev: any(m.get("type") == "lobby_state" and m.get("can_start") for m in ev))
        server.handle_host_message({"type": "start_game"})
        game.host_wait(lambda ev: any(m.get("type") == "game_state" for m in ev))
        game.client_wait(first, first_events, lambda ev: any(m.get("type") == "game_state" for m in ev))
        assert server.phase == "playing"

        # Во время партии новый гость получает game_in_progress (fatal).
        late = DurakClient(connect_timeout=2.0)
        stray.append(late)
        with pytest.raises(ConnectionError) as excinfo2:
            late.connect("127.0.0.1", server.port, "Опоздавший", timeout=2.0)
        assert "идёт" in str(excinfo2.value)
        assert server.running and first.connected
        # Первый всё ещё может играть: некорректное действие → invalid_action, не разрыв.
        first_events.clear()
        first.send_action({"type": "definitely-not-an-action"})
        game.client_wait(first, first_events, lambda ev: any(m.get("type") == "error" for m in ev))
        errors = [m for m in first_events if m.get("type") == "error"]
        assert errors[-1]["code"] == "invalid_action" and errors[-1]["fatal"] is False
        assert first.connected
    finally:
        for client in stray:
            client.close()
        game.close()
        server.stop()


# ---------------------------------------------------------------------------
# Интеграция: лобби, приватность, чат, ошибки (без полной партии)
# ---------------------------------------------------------------------------


def test_lobby_flow_rules_chat_privacy_and_errors(lan: Lan) -> None:
    host = lan.start_host(host_name="Хозяин", room_name="Тестовый стол")
    assert host.connected
    assert host.player_id is not None and host.player_id.startswith("host-")
    assert host.tcp_port > 0 and host.port == host.tcp_port
    assert host.name == "Хозяин" and host.room_name == "Тестовый стол"
    assert isinstance(host.local_ip, str) and host.local_ip

    # Начальное lobby_state хоста уже в очереди после start().
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" for m in ev))
    init = lan.host_last("lobby_state")
    assert init["you"] == host.player_id and init["host_id"] == host.player_id
    assert init["players"] == [
        {
            "id": host.player_id,
            "name": "Хозяин",
            "seat": 0,
            "ready": True,
            "is_host": True,
            "connected": True,
        }
    ]
    assert init["rules"] == RuleVariant().to_dict()
    assert init["phase"] == "lobby" and init["can_start"] is False
    assert init["min_players"] == MIN_PLAYERS and init["max_players"] == MAX_PLAYERS
    assert init["your_ready"] is True
    assert init["room_name"] == "Тестовый стол"

    alice = lan.connect("Алиса")
    assert alice.joined["type"] == "joined"
    assert alice.joined["player_id"] == alice.player_id
    assert alice.joined["name"] == "Алиса" and alice.joined["version"] == APP_VERSION
    assert alice.client.connected and alice.client.name == "Алиса"
    alice.wait(lambda ev: any(m["type"] == "lobby_state" and m["you"] == alice.player_id for m in ev))
    lobby_a = alice.last("lobby_state")
    assert [p["name"] for p in lobby_a["players"]] == ["Хозяин", "Алиса"]
    assert [p["seat"] for p in lobby_a["players"]] == [0, 1]
    assert lobby_a["players"][1] == {
        "id": alice.player_id,
        "name": "Алиса",
        "seat": 1,
        "ready": False,
        "is_host": False,
        "connected": True,
    }
    assert lobby_a["your_ready"] is False and lobby_a["can_start"] is False
    assert lobby_a["you"] == alice.player_id and lobby_a["host_id"] == host.player_id

    # Повторный connect() запрещён.
    with pytest.raises(RuntimeError):
        alice.client.connect("127.0.0.1", host.tcp_port, "Алиса-2", timeout=1.0)

    # Одинаковое имя → суффикс " (2)".
    bob = lan.connect("Алиса")
    assert bob.joined["name"] == "Алиса (2)"
    assert bob.player_id != alice.player_id
    alice.wait(lambda ev: any(m["type"] == "lobby_state" and len(m["players"]) == 3 for m in ev))
    lobby3 = alice.last("lobby_state")
    assert [p["name"] for p in lobby3["players"]] == ["Хозяин", "Алиса", "Алиса (2)"]
    assert [p["seat"] for p in lobby3["players"]] == [0, 1, 2]
    assert lobby3["you"] == alice.player_id
    bob.wait(lambda ev: any(m["type"] == "lobby_state" and m["you"] == bob.player_id for m in ev))
    lobby_b = bob.last("lobby_state")
    assert lobby_b["you"] == bob.player_id and lobby_b["your_ready"] is False
    assert lobby_b["can_start"] is False and lobby_b["players"] == lobby3["players"]
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and len(m["players"]) == 3 for m in ev))
    assert lan.host_last("lobby_state")["players"] == lobby3["players"]
    assert host.server is not None
    assert host.server.player_count == 3 and host.server.phase == "lobby"
    assert [p["name"] for p in host.server.lobby_players()] == ["Хозяин", "Алиса", "Алиса (2)"]
    assert len(host.server.connected_players) == 3

    # Действие до старта партии → not_in_game (не фатально).
    alice.clear()
    alice.client.send_action({"type": "pass"})
    alice.wait(lambda ev: any(m["type"] == "error" for m in ev))
    error = alice.last("error")
    assert error["code"] == "not_in_game" and error["fatal"] is False

    # Нельзя стартовать, пока гости не готовы → cannot_start только хосту.
    lan.reset_events()
    host.start_game()
    lan.host_wait(lambda ev: any(m["type"] == "error" for m in ev))
    error = lan.host_last("error")
    assert error["code"] == "cannot_start" and "готов" in error["message"].lower()
    time.sleep(0.1)
    lan.pump_all()
    assert not alice.of_type("start_game") and not bob.of_type("start_game")
    assert not alice.of_type("game_state") and not bob.of_type("game_state")

    # Гость не может менять правила.
    new_rules = RuleVariant(
        transfer_enabled=True,
        max_throw_in_first_bout=4,
        max_throw_in_later_bouts=5,
        trump_swap_enabled=True,
        deck_size=36,
    )
    lan.reset_events()
    alice.client.send({"type": "set_rules", "rules": new_rules.to_dict()})
    alice.wait(lambda ev: any(m["type"] == "error" for m in ev))
    error = alice.last("error")
    assert error["code"] == "forbidden" and error["fatal"] is False
    # Правила не изменились: следующее состояние (после ready) показывает старые.
    alice.client.send_ready(True)
    alice.wait(lambda ev: any(m["type"] == "lobby_state" and m["your_ready"] is True for m in ev))
    assert alice.last("lobby_state")["rules"] == RuleVariant().to_dict()
    assert alice.last("lobby_state")["can_start"] is False
    bob.wait(
        lambda ev: any(
            m["type"] == "lobby_state" and m["your_ready"] is False and m["players"][1]["ready"] is True for m in ev
        )
    )
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["players"][1]["ready"] is True for m in ev))
    assert lan.host_last("lobby_state")["can_start"] is False

    # Хозяин меняет правила → персонализированный lobby_state всем.
    lan.reset_events()
    host.send_rules(new_rules)
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "lobby_state" and m["rules"] == new_rules.to_dict() for m in ev))
        state = peer.last("lobby_state")
        assert state["rules"] == new_rules.to_dict() and state["can_start"] is False
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["rules"] == new_rules.to_dict() for m in ev))
    assert lan.host_last("lobby_state")["rules"] == new_rules.to_dict()
    # host.send_rules принимает и словарь.
    lan.reset_events()
    host.send_rules(new_rules.to_dict())
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" for m in ev))
    # Невалидные правила → invalid_rules, состояние остаётся прежним.
    lan.reset_events()
    host.send({"type": "set_rules", "rules": {"deck_size": 99}})
    lan.host_wait(lambda ev: any(m["type"] == "error" for m in ev))
    assert lan.host_last("error")["code"] == "invalid_rules"
    assert host.server is not None and host.server.phase == "lobby"

    # Боб готов → can_start=True у всех, у каждого свой you/your_ready.
    bob.client.send_ready(True)
    for peer in (alice, bob):
        peer.wait(
            lambda ev: any(
                m["type"] == "lobby_state" and m["can_start"] is True and m["your_ready"] is True for m in ev
            )
        )
        state = peer.last("lobby_state")
        assert state["phase"] == "lobby" and len(state["players"]) == 3
        assert all(p["ready"] for p in state["players"])
        assert state["you"] == peer.player_id
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))
    assert lan.host_last("lobby_state")["your_ready"] is True

    # Чат: санитизация, автор берётся с сервера, доходит всем (включая хоста).
    lan.reset_events()
    alice.client.send_chat("  Привет,\n всем!  ")
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "chat" for m in ev))
        chat = peer.last("chat")
        assert chat["from"] == alice.player_id and chat["name"] == "Алиса"
        assert chat["text"] == "Привет, всем!" and chat["system"] is False
        assert isinstance(chat["timestamp"], str) and chat["timestamp"]
    lan.host_wait(lambda ev: any(m["type"] == "chat" for m in ev))
    assert lan.host_last("chat")["text"] == "Привет, всем!"
    # Пустой чат → empty_chat.
    alice.clear()
    alice.client.send_chat("  \n\t ")
    alice.wait(lambda ev: any(m["type"] == "error" for m in ev))
    assert alice.last("error")["code"] == "empty_chat"
    # Неизвестный тип → unknown_message, соединение остаётся живым.
    alice.clear()
    alice.client.send({"type": "definitely_unknown"})
    alice.wait(lambda ev: any(m["type"] == "error" for m in ev))
    error = alice.last("error")
    assert error["code"] == "unknown_message" and error["fatal"] is False
    assert alice.client.connected

    # Старт партии.
    lan.reset_events()
    host.start_game()
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    pids = [host.player_id, alice.player_id, bob.player_id]
    names = ["Хозяин", "Алиса", "Алиса (2)"]
    journals: dict[str, list[dict[str, Any]]] = {
        host.player_id: lan.host_events,
        alice.player_id: alice.events,
        bob.player_id: bob.events,
    }
    starts: dict[str, dict[str, Any]] = {}
    states: dict[str, dict[str, Any]] = {}
    for pid in pids:
        events = journals[pid]
        types = [m["type"] for m in events if m["type"] in ("start_game", "game_state")]
        assert types[:2] == ["start_game", "game_state"], f"{pid}: неверный порядок {types}"
        assert types.count("start_game") == 1
        starts[pid] = next(m for m in events if m["type"] == "start_game")
        states[pid] = next(m for m in events if m["type"] == "game_state")["state"]
    for index, pid in enumerate(pids):
        game_start = starts[pid]
        state = states[pid]
        assert game_start["your_id"] == pid and state["you"] == pid
        assert game_start["hand"] == state["hand"] and len(state["hand"]) == 6
        assert state["seq"] == 0 and state["phase"] in ("attack", "defense")
        assert state["deck_count"] == 36 - 18
        assert game_start["rules"] == new_rules.to_dict()
        assert state["rules"] == new_rules.to_dict()
        assert game_start["players"] == [{"id": pids[i], "name": names[i], "seat": i} for i in range(3)]
        assert set(game_start) == {"type", "your_id", "hand", "players", "rules"}
        assert "hands" not in state and "deck" not in state
        assert "hands" not in game_start and "deck" not in game_start
        assert isinstance(state["legal_actions"], list)
    # Руки разные, попарно не пересекаются, ничей чужой код не утёк в представление.
    hands = {pid: set(starts[pid]["hand"]) for pid in pids}
    assert sum(len(h) for h in hands.values()) == 18
    assert len(set().union(*hands.values())) == 18
    for pid in pids:
        values = set(iter_strings(states[pid]))
        for other in pids:
            if other == pid:
                continue
            leaked = hands[other] & values
            assert not leaked, f"в персональном представлении {pid} найдены чужие карты {leaked}"

    # invalid_action (неразбираемое действие) — только отправителю, без рассылки.
    lan.reset_events()
    alice.client.send_action({"type": "fly-to-the-moon"})
    alice.wait(lambda ev: any(m["type"] == "error" for m in ev))
    error = alice.last("error")
    assert error["code"] == "invalid_action" and error["fatal"] is False
    time.sleep(0.1)
    lan.pump_all()
    for peer in (alice, bob):
        assert not peer.of_type("game_state") and not peer.of_type("game_over")
    assert not lan.host_events, "invalid_action не должен ничего рассылать остальным"

    # illegal_action: Pass от игрока, который сейчас не ходит.
    turn_pid = states[pids[0]]["turn"]
    assert turn_pid in pids
    offender_pid = next(pid for pid in pids if pid != turn_pid)
    lan.reset_events()
    if offender_pid == host.player_id:
        host.send_action({"type": "pass"})
        lan.host_wait(lambda ev: any(m["type"] == "error" for m in ev))
        error = lan.host_last("error")
    else:
        offender = alice if offender_pid == alice.player_id else bob
        offender.client.send_action({"type": "pass"})
        offender.wait(lambda ev: any(m["type"] == "error" for m in ev))
        error = offender.last("error")
    assert error["code"] == "illegal_action" and error["fatal"] is False
    assert isinstance(error["message"], str) and error["message"]
    time.sleep(0.1)
    lan.pump_all()
    for pid in pids:
        if pid == offender_pid:
            continue
        events = journals[pid]
        assert not [m for m in events if m["type"] in ("game_state", "game_over")], (
            "нелегальный ход не должен менять состояние или рассылаться другим"
        )
    # состояние не изменилось: у отправителя по-прежнему можно запросить ход
    assert alice.client.connected and bob.client.connected
    assert host.server is not None and host.server.phase == "playing"


# ---------------------------------------------------------------------------
# Полная партия по сети + возврат в лобби + выход + закрытие стола
# ---------------------------------------------------------------------------

ACTION_PRIORITY = ("swap_trump", "defend", "transfer", "attack", "take", "pass")


def pick_action(legal_actions: list[dict[str, Any]]) -> dict[str, Any]:
    """Простая жадная политика: SwapTrump → Defend → Transfer → Attack → Take → Pass."""
    by_type: dict[str, list[dict[str, Any]]] = {}
    for action in legal_actions:
        by_type.setdefault(action["type"], []).append(action)
    for kind in ACTION_PRIORITY:
        if kind in by_type:
            return by_type[kind][0]
    return legal_actions[0]


def collect_game_states(lan: Lan, pids: list[str]) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for peer in lan.peers:
        for message in peer.events:
            if message["type"] == "game_state":
                states[message["state"]["you"]] = message["state"]
    for message in lan.host_events:
        if message["type"] == "game_state":
            states[message["state"]["you"]] = message["state"]
    return states


def wait_for_game_states(lan: Lan, pids: list[str], min_seq: int, *, timeout: float = 6.0) -> dict[str, dict[str, Any]]:
    """Ждёт, пока у всех участников появится состояние с seq >= min_seq."""
    deadline = time.monotonic() + timeout
    while True:
        lan.pump_all()
        states = collect_game_states(lan, pids)
        if all(pid in states and states[pid]["seq"] >= min_seq for pid in pids):
            seqs = {states[pid]["seq"] for pid in pids}
            if len(seqs) == 1:
                return states
        if time.monotonic() >= deadline:
            progress = {pid: states.get(pid, {}).get("seq") for pid in pids}
            raise AssertionError(f"Не дождались game_state seq>={min_seq} у всех участников; seq: {progress}")
        time.sleep(0.005)


def test_full_game_over_network_then_lobby_leave_and_room_closed(lan: Lan, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_module, "_new_game_seed", lambda: FULL_GAME_SEED)
    host = lan.start_host(host_name="Хозяин", room_name="Игровой стол")
    alice = lan.connect("Алиса")
    bob = lan.connect("Боря")
    pids = [host.player_id, alice.player_id, bob.player_id]
    names = ["Хозяин", "Алиса", "Боря"]

    # Нестандартные правила: задействуют SwapTrump и Transfer в политике.
    rules = RuleVariant(transfer_enabled=True, trump_swap_enabled=True)
    host.send_rules(rules)
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "lobby_state" and m["rules"] == rules.to_dict() for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["rules"] == rules.to_dict() for m in ev))
    alice.client.send_ready(True)
    bob.client.send_ready(True)
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] and m["your_ready"] for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))
    assert host.server is not None and host.server.phase == "lobby"

    lan.reset_events()
    host.start_game()
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    states = wait_for_game_states(lan, pids, 0)

    # У каждого — своя рука из start_game, данные не пересекаются.
    for pid in pids:
        events = lan.host_events if pid == host.player_id else (alice.events if pid == alice.player_id else bob.events)
        start = next(m for m in events if m["type"] == "start_game")
        assert start["your_id"] == pid and start["hand"] == states[pid]["hand"]
        assert start["rules"] == rules.to_dict()
        assert [p["id"] for p in start["players"]] == pids

    senders: dict[str, Callable[[dict[str, Any]], None]] = {
        host.player_id: host.send_action,
        alice.player_id: alice.client.send_action,
        bob.player_id: bob.client.send_action,
    }
    iterations = 0
    max_iterations = 1000
    saw_kinds: set[str] = set()
    while not states[pids[0]]["is_over"]:
        iterations += 1
        assert iterations <= max_iterations, f"Партия не завершилась за {max_iterations} действий"
        seqs = {states[pid]["seq"] for pid in pids}
        assert len(seqs) == 1, f"Рассинхрон seq между игроками: {seqs}"
        seq = seqs.pop()
        for pid in pids:
            assert states[pid]["you"] == pid
            assert states[pid]["seq"] == seq
        turn_pid = states[pids[0]]["turn"]
        assert turn_pid in senders, f"Неизвестный игрок за ходом: {turn_pid!r}"
        legal = states[turn_pid]["legal_actions"]
        assert legal, f"Нет допустимых действий при seq={seq}, фазе={states[turn_pid]['phase']}"
        action = pick_action(legal)
        saw_kinds.add(action["type"])
        senders[turn_pid](action)
        states = wait_for_game_states(lan, pids, seq + 1)

    assert iterations > 0
    final_seq = states[pids[0]]["seq"]
    for pid in pids:
        assert states[pid]["is_over"] is True and states[pid]["seq"] == final_seq

    # game_over приходит после финального game_state каждому участнику.
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "game_over" for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "game_over" for m in ev))
    result = alice.last("game_over")["result"]
    assert bob.last("game_over")["result"] == result
    assert lan.host_last("game_over")["result"] == result
    assert result["is_over"] is True and result["aborted"] is False
    assert result["reason"] == "finished"
    assert [p["id"] for p in result["players"]] == pids
    assert [p["name"] for p in result["players"]] == names
    assert result["fool"] in pids or (result["fool"] is None and result["is_draw"] is True)
    if result["fool"] is not None:
        assert result["fool_name"] == names[pids.index(result["fool"])]
        assert set(result["winners"]) == set(pids) - {result["fool"]}
        assert list(result["revealed_hands"]) == [result["fool"]]
    assert isinstance(result["finished"], list)
    for pid in pids:
        events = lan.host_events if pid == host.player_id else (alice.events if pid == alice.player_id else bob.events)
        game_state_indexes = [i for i, m in enumerate(events) if m["type"] == "game_state"]
        game_over_indexes = [i for i, m in enumerate(events) if m["type"] == "game_over"]
        assert game_over_indexes[-1] > game_state_indexes[-1], "game_over должен идти после финального game_state"
        assert events[game_state_indexes[-1]]["state"]["is_over"] is True
        assert events[game_state_indexes[-1]]["state"]["seq"] == final_seq
    assert host.server is not None and host.server.phase == "finished"
    assert saw_kinds == {"swap_trump", "defend", "transfer", "attack", "take", "pass"}, (
        f"политика на зерне {FULL_GAME_SEED} должна была задействовать все виды действий: {saw_kinds}"
    )
    assert iterations <= 400, f"партия на зерне {FULL_GAME_SEED} неожиданно длинная: {iterations}"

    # back_to_lobby: все получают lobby_state с phase="lobby", готовность сброшена.
    for peer in (alice, bob):
        peer.clear()
    lan.host_events.clear()
    host.back_to_lobby()
    for peer in (alice, bob):
        peer.wait(lambda ev: any(m["type"] == "lobby_state" and m["phase"] == "lobby" for m in ev))
        lobby = peer.last("lobby_state")
        assert lobby["you"] == peer.player_id
        assert [p["id"] for p in lobby["players"]] == pids
        assert [p["name"] for p in lobby["players"]] == names
        assert [p["seat"] for p in lobby["players"]] == [0, 1, 2]
        assert [p["ready"] for p in lobby["players"]] == [True, False, False]
        assert [p["is_host"] for p in lobby["players"]] == [True, False, False]
        assert all(p["connected"] for p in lobby["players"])
        assert lobby["can_start"] is False and lobby["your_ready"] is False
        assert lobby["rules"] == rules.to_dict()
        assert lobby["room_name"] == "Игровой стол"
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["phase"] == "lobby" for m in ev))
    lobby_h = lan.host_last("lobby_state")
    assert lobby_h["you"] == host.player_id and lobby_h["your_ready"] is True and lobby_h["can_start"] is False
    assert lobby_h["players"][0]["is_host"] is True
    assert host.server.phase == "lobby"
    assert host.server.player_count == 3

    # Гость выходит из лобби (leave) → остальным приходит lobby_state без него.
    alice.clear()
    alice.client.leave()
    alice.client.leave()  # идемпотентно
    assert alice.client.connected is False
    bob.wait(lambda ev: any(m["type"] == "lobby_state" and len(m["players"]) == 2 for m in ev))
    lobby_2 = bob.last("lobby_state")
    assert [p["id"] for p in lobby_2["players"]] == [host.player_id, bob.player_id]
    assert [p["name"] for p in lobby_2["players"]] == ["Хозяин", "Боря"]
    assert [p["seat"] for p in lobby_2["players"]] == [0, 1]
    assert lobby_2["can_start"] is False and lobby_2["your_ready"] is False
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and len(m["players"]) == 2 for m in ev))
    assert [p["id"] for p in lan.host_last("lobby_state")["players"]] == [host.player_id, bob.player_id]
    assert host.server.player_count == 2
    # leave()/close() не генерируют synthetic disconnected.
    time.sleep(0.15)
    assert not [m for m in alice.pump() if m["type"] == "disconnected"]
    assert alice.pump() == []

    # Оставшийся гость готов → can_start=True; хозяин закрывает стол.
    bob.clear()
    bob.client.send_ready(True)
    bob.wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] and m["your_ready"] for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))
    lan.host_events.clear()
    bob.clear()
    host.close()
    host.close()  # идемпотентно
    assert host.connected is False
    bob.wait(lambda ev: any(m["type"] == "room_closed" for m in ev))
    closed = bob.last("room_closed")
    assert closed == {"type": "room_closed", "reason": "host_closed", "message": "Хозяин закрыл стол."}
    # Вслед за room_closed приходит synthetic disconnected ровно один раз.
    bob.wait(lambda ev: any(m["type"] == "disconnected" for m in ev))
    types = [m["type"] for m in bob.events]
    assert types.index("room_closed") < types.index("disconnected")
    assert types.count("disconnected") == 1
    assert bob.client.connected is False
    disconnected = bob.last("disconnected")
    assert disconnected["type"] == "disconnected" and isinstance(disconnected["message"], str)
    assert disconnected["message"]
    assert "Соединение" in disconnected["message"]
    # После обрыва send поднимает ConnectionError.
    with pytest.raises(ConnectionError):
        bob.client.send({"type": "ping", "t": 1})
    # close() после обрыва ничего нового не добавляет.
    bob.pump()
    bob.client.close()
    assert bob.pump() == []
    # Хост получил room_closed в inbox; повторный poll пуст.
    host.poll()  # могли остаться сообщения от lobby_state
    host_events = host.poll()
    assert host_events == [] or all(m["type"] in ("room_closed", "lobby_state") for m in host_events)
    time.sleep(0.05)
    assert all(m["type"] != "disconnected" for m in host.poll())


# ---------------------------------------------------------------------------
# Отключение во время партии
# ---------------------------------------------------------------------------


def test_disconnect_during_game_aborts_then_host_can_restart(lan: Lan) -> None:
    host = lan.start_host(host_name="Хозяин")
    anna = lan.connect("Аня")
    boris = lan.connect("Боря")
    pids = [host.player_id, anna.player_id, boris.player_id]
    names = ["Хозяин", "Аня", "Боря"]
    anna.client.send_ready(True)
    boris.client.send_ready(True)
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))
    for peer in (anna, boris):
        peer.wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))

    lan.reset_events()
    host.start_game()
    for peer in (anna, boris):
        peer.wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "game_state" for m in ev))
    states = wait_for_game_states(lan, pids, 0)

    # Один ход, чтобы партия гарантированно шла (seq=1).
    senders: dict[str, Callable[[dict[str, Any]], None]] = {
        host.player_id: host.send_action,
        anna.player_id: anna.client.send_action,
        boris.player_id: boris.client.send_action,
    }
    turn_pid = states[pids[0]]["turn"]
    assert turn_pid in senders
    senders[turn_pid](pick_action(states[turn_pid]["legal_actions"]))
    states = wait_for_game_states(lan, pids, 1)
    assert not states[pids[0]]["is_over"]
    cards_before = {p["id"]: p["cards"] for p in states[host.player_id]["players"]}
    assert set(cards_before) == set(pids)

    # Аня закрывает соединение посреди партии.
    anna.client.close()
    assert anna.client.connected is False
    boris.wait(lambda ev: any(m["type"] == "game_over" for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "game_over" for m in ev))
    result = boris.last("game_over")["result"]
    assert lan.host_last("game_over")["result"] == result
    assert result["is_over"] is True and result["aborted"] is True
    assert result["reason"] == "player_disconnected"
    assert result["fool"] is None and result["fool_name"] is None
    assert result["is_draw"] is False and result["winners"] == []
    assert result["finished"] == [] and result["revealed_hands"] == {}
    assert result["message"] == "Игрок Аня отключился. Партия прервана."
    assert [p["id"] for p in result["players"]] == pids
    assert [p["name"] for p in result["players"]] == names
    assert [p["cards_left"] for p in result["players"]] == [cards_before[pid] for pid in pids]
    assert all(set(p) == {"id", "name", "cards_left"} for p in result["players"])
    assert host.server is not None and host.server.phase == "finished"
    assert host.server.player_count == 2
    assert [p["id"] for p in host.server.lobby_players()] == [host.player_id, boris.player_id]

    # Системный чат идёт перед game_over; новых game_state после него нет.
    for events in (boris.events, lan.host_events):
        system_chats = [i for i, m in enumerate(events) if m["type"] == "chat" and m.get("system")]
        game_over_index = max(i for i, m in enumerate(events) if m["type"] == "game_over")
        assert system_chats, "не разослан системный чат об отключении"
        assert system_chats[-1] < game_over_index
        chat = events[system_chats[-1]]
        assert chat["from"] is None and chat["name"] == "Система"
        assert chat["text"] == result["message"]
        assert not [m for m in events[game_over_index + 1 :] if m["type"] == "game_state"]
    assert anna.events == [] or not any(m["type"] == "disconnected" for m in anna.pump())

    # Сервер жив: чат от Бори доходит до хоста; ходы больше не принимаются.
    boris.clear()
    boris.client.send_chat("Я ещё здесь")
    boris.wait(lambda ev: any(m["type"] == "chat" and not m.get("system") for m in ev))
    assert boris.last("chat")["text"] == "Я ещё здесь"
    lan.host_wait(lambda ev: any(m["type"] == "chat" and not m.get("system") for m in ev))
    assert lan.host_last("chat")["from"] == boris.player_id
    boris.clear()
    boris.client.send_action({"type": "pass"})
    boris.wait(lambda ev: any(m["type"] == "error" for m in ev))
    assert boris.last("error")["code"] == "not_in_game"

    # Хозяин возвращает лобби: Ани нет, готовность сброшена.
    lan.reset_events()
    host.back_to_lobby()
    boris.wait(lambda ev: any(m["type"] == "lobby_state" and m["phase"] == "lobby" for m in ev))
    lobby_b = boris.last("lobby_state")
    assert [p["id"] for p in lobby_b["players"]] == [host.player_id, boris.player_id]
    assert [p["name"] for p in lobby_b["players"]] == ["Хозяин", "Боря"]
    assert [p["seat"] for p in lobby_b["players"]] == [0, 1]
    assert [p["ready"] for p in lobby_b["players"]] == [True, False]
    assert lobby_b["can_start"] is False and lobby_b["your_ready"] is False
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["phase"] == "lobby" for m in ev))
    assert [p["id"] for p in lan.host_last("lobby_state")["players"]] == [host.player_id, boris.player_id]

    # Боря готов → can_start=True; хозяин начинает новую партию уже вдвоём.
    boris.clear()
    boris.client.send_ready(True)
    boris.wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] and m["your_ready"] for m in ev))
    lan.host_wait(lambda ev: any(m["type"] == "lobby_state" and m["can_start"] for m in ev))
    lan.reset_events()
    host.start_game()
    second = wait_for_game_states(lan, [host.player_id, boris.player_id], 0)
    assert set(second) == {host.player_id, boris.player_id}
    boris.wait(lambda ev: any(m["type"] == "start_game" for m in ev))
    start = boris.last("start_game")
    assert [p["id"] for p in start["players"]] == [host.player_id, boris.player_id]
    assert [p["seat"] for p in start["players"]] == [0, 1]
    assert len(start["hand"]) == 6 and start["hand"] == second[boris.player_id]["hand"]
    assert host.server.phase == "playing"
