"""Авторитетный TCP-сервер Durak LAN.

Сервер хранит лобби и партию, принимает решения о допуске игроков и
рассылает каждому участнику только его персональное представление партии
(``game.view(player_id)``).  Хозяин стола — такой же игрок, но без TCP-петли:
его входящие сообщения лежат в отдельной очереди (:meth:`DurakServer.drain_host_messages`),
а исходящие он передаёт через :meth:`DurakServer.handle_host_message`.

Каждое удалённое соединение обслуживается двумя daemon-потоками: reader
читает и разбирает входящий поток, writer отправляет сообщения из очереди
строго по порядку.  Всё состояние и постановка сообщений в очереди
выполняются под одним :class:`threading.RLock`, поэтому порядок рассылки
совпадает с порядком изменений состояния.
"""

from __future__ import annotations

import logging
import queue
import secrets
import socket
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Any

from ..config import (
    ANNOUNCE_INTERVAL,
    APP_VERSION,
    DEFAULT_TCP_PORT,
    DISCOVERY_PORT,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PROTOCOL_VERSION,
    TCP_PORT_ATTEMPTS,
    normalize_player_name,
    normalize_room_name,
    unique_player_name,
)
from ..engine.actions import ActionError, action_from_dict
from ..engine.game import Game, GameError
from ..engine.variants import RuleVariant, RuleVariantError
from .discovery import DiscoveryAnnouncer
from .protocol import (
    MessageReader,
    ProtocolError,
    encode_message,
    make_chat,
    make_error,
    make_game_over,
    make_game_state,
    make_joined,
    make_lobby_state,
    make_player_left,
    make_room_closed,
    make_start_game,
    sanitize_chat,
)

logger = logging.getLogger(__name__)

__all__ = ["DurakServer", "ClientConnection"]

_IO_TIMEOUT = 1.0
_STOP_GRACE = 0.3
_CLOSE_SENTINEL: Any = object()


def _new_game_seed() -> int:
    """Зерно раздачи новой партии (вынесено отдельно для тестов)."""
    return secrets.randbits(64)


class _ClientConnection:
    """Одно TCP-соединение с удалённым клиентом.

    Поля ``player_id`` (назначается после ``join``), ``reader``, ``writer``,
    ``_outbox`` доступны серверу напрямую.  ``disconnect_handled`` защищает от
    повторной обработки отключения (reader и writer могут заметить обрыв
    одновременно).
    """

    def __init__(
        self,
        server: "DurakServer",
        sock: socket.socket,
        address: tuple[str, int],
    ) -> None:
        self.server = server
        self.sock = sock
        self.address = address
        self.player_id: str | None = None
        self.disconnect_handled = False
        self._outbox: queue.Queue[Any] = queue.Queue()
        self._state_lock = threading.Lock()
        self._closed = threading.Event()
        self._closing = threading.Event()
        self._eof_queued = False
        host, port = address[0], address[1]
        self.reader = threading.Thread(
            target=self._read_loop,
            name=f"durak-reader-{host}:{port}",
            daemon=True,
        )
        self.writer = threading.Thread(
            target=self._write_loop,
            name=f"durak-writer-{host}:{port}",
            daemon=True,
        )

    # -- состояние ---------------------------------------------------------
    @property
    def closed(self) -> bool:
        """Сокет уже закрыт."""
        return self._closed.is_set()

    @property
    def closing(self) -> bool:
        """Запрошено плавное закрытие (новые сообщения больше не принимаются)."""
        return self._closing.is_set()

    def enqueue(self, message: Mapping[str, Any]) -> bool:
        """Ставит сообщение в очередь writer-потока.

        Возвращает ``False``, если соединение уже закрывается/закрыто.
        """
        with self._state_lock:
            if self._closed.is_set() or self._closing.is_set():
                return False
            self._outbox.put(dict(message))
            return True

    def start(self) -> None:
        """Запускает reader- и writer-потоки."""
        self.reader.start()
        self.writer.start()

    def close(self, graceful: bool = True) -> None:
        """Закрывает соединение.

        ``graceful=True`` — дописать в очередь сентинел: writer отправит все
        ранее поставленные сообщения и затем закроет сокет.  ``graceful=False``
        — закрыть сокет немедленно.  Оба варианта идемпотентны.
        """
        if not graceful:
            self._hard_close()
            return
        with self._state_lock:
            if self._closed.is_set() or self._eof_queued:
                return
            self._eof_queued = True
            self._closing.set()
            self._outbox.put(_CLOSE_SENTINEL)

    def _hard_close(self) -> None:
        """Немедленно закрывает сокет и будит оба потока."""
        with self._state_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._closing.set()
            sock = self.sock
            self._outbox.put(_CLOSE_SENTINEL)
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _queue_error(self, code: str, message: str, *, fatal: bool = False) -> None:
        self.enqueue(make_error(code, message, fatal=fatal))
        if fatal:
            self.close(graceful=True)

    # -- writer ------------------------------------------------------------
    def _write_loop(self) -> None:
        try:
            while True:
                message = self._outbox.get()
                if message is _CLOSE_SENTINEL:
                    break
                try:
                    data = encode_message(message)
                except Exception:  # noqa: BLE001 - одно плохое сообщение не рвёт соединение
                    logger.exception("Не удалось закодировать сообщение для %s; пропущено.", self.address)
                    continue
                try:
                    self.sock.sendall(data)
                except Exception as exc:  # noqa: BLE001 - OSError/таймаут → отключение
                    logger.debug("Отправка клиенту %s не удалась: %s", self.address, exc)
                    break
        except Exception:  # noqa: BLE001 - поток не должен умирать молча
            logger.exception("Непредвиденная ошибка writer-потока %s.", self.address)
        finally:
            self._hard_close()
            self.server._handle_connection_lost(self)

    # -- reader ------------------------------------------------------------
    def _read_loop(self) -> None:
        reader = MessageReader()
        try:
            while not self._closing.is_set() and not self._closed.is_set():
                try:
                    data = self.sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                except Exception:  # noqa: BLE001
                    logger.exception("Непредвиденная ошибка чтения от %s.", self.address)
                    break
                if not data:
                    break
                try:
                    messages = reader.feed(data)
                except ProtocolError as exc:
                    logger.warning("Клиент %s нарушил протокол: %s", self.address, exc)
                    self._queue_error("bad_message", "Некорректные данные протокола.", fatal=True)
                    return
                for message in messages:
                    if self._closing.is_set() or self._closed.is_set():
                        break
                    try:
                        self.server._handle_message(self, message)
                    except Exception:  # noqa: BLE001
                        logger.exception("Ошибка обработки сообщения от %s.", self.address)
                        self._queue_error("internal_error", "Внутренняя ошибка сервера.", fatal=False)
        except Exception:  # noqa: BLE001
            logger.exception("Непредвиденная ошибка reader-потока %s.", self.address)
        finally:
            # При плавном закрытии обработку отключения выполнит writer после
            # отправки очереди.  При обрыве/EOF — reader.
            if not self._closing.is_set():
                self.server._handle_connection_lost(self)


# Псевдоним для удобства тестов и отладки.
ClientConnection = _ClientConnection


class DurakServer:
    """Авторитетный сервер одного стола Durak LAN.

    :param host_name: имя хозяина (нормализуется).
    :param room_name: название стола (по умолчанию ``«Стол <имя>»``, ≤ 32 символов).
    :param port: желаемый TCP-порт; ``0`` — эфемерный порт ОС.
    :param bind_retries: сколько подряд портов (``port``, ``port+1``, …) пробовать.
    :param announce: рассылать ли UDP-анонсы обнаружения.
    """

    def __init__(
        self,
        *,
        host_name: str = "Хозяин",
        room_name: str | None = None,
        port: int = DEFAULT_TCP_PORT,
        bind_retries: int = TCP_PORT_ATTEMPTS,
        discovery_port: int = DISCOVERY_PORT,
        announce: bool = True,
        announce_interval: float = ANNOUNCE_INTERVAL,
        app_version: str = APP_VERSION,
        broadcast_addresses: Sequence[str] | None = None,
        host_address: str = "0.0.0.0",
        max_players: int = MAX_PLAYERS,
    ) -> None:
        self._lock = threading.RLock()
        normalized_host = normalize_player_name(host_name)
        default_room = f"Стол {normalized_host}"
        self.room_name = normalize_room_name(room_name if room_name is not None else default_room, default_room)
        self.version = app_version
        self.phase = "lobby"
        self._host_name = normalized_host
        self._requested_port = int(port)
        self._port = self._requested_port
        try:
            self._bind_retries = max(1, int(bind_retries))
        except (TypeError, ValueError):
            self._bind_retries = 1
        self._discovery_port = discovery_port
        self._announce = bool(announce)
        self._announce_interval = announce_interval
        self._broadcast_addresses = broadcast_addresses
        self._host_address = host_address
        try:
            max_players_int = int(max_players)
        except (TypeError, ValueError):
            max_players_int = MAX_PLAYERS
        self.max_players = max(MIN_PLAYERS, min(MAX_PLAYERS, max_players_int))

        self._rules = RuleVariant()
        self._game: Game | None = None
        self._host_inbox: list[dict[str, Any]] = []
        self._players: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._connections: set[_ClientConnection] = set()
        self._accept_socket: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._announcer: DiscoveryAnnouncer | None = None
        self._running = False
        self._started = False
        self._ever_started = False
        self._stopping = False
        self._stop_done = threading.Event()

        self.host_id = "host-" + secrets.token_hex(4)
        self._players[self.host_id] = {
            "id": self.host_id,
            "name": normalized_host,
            "seat": 0,
            "ready": True,
            "is_host": True,
            "connected": True,
            "conn": None,
        }

    # ------------------------------------------------------------------
    # Публичные свойства
    # ------------------------------------------------------------------
    @property
    def port(self) -> int:
        """Фактический TCP-порт после :meth:`start` (до запуска — запрошенный)."""
        with self._lock:
            return self._port

    @property
    def started(self) -> bool:
        """Сервер успешно запущен и ещё не остановлен."""
        with self._lock:
            return self._started

    @property
    def running(self) -> bool:
        """Сервер принимает соединения (``False`` с начала :meth:`stop`)."""
        with self._lock:
            return self._running

    @property
    def connected_players(self) -> list[dict[str, Any]]:
        """Публичные записи подключённых игроков (включая хозяина), по местам."""
        with self._lock:
            return [self._public_player(p) for p in self._connected_roster_locked()]

    @property
    def player_count(self) -> int:
        """Число подключённых игроков, включая хозяина."""
        with self._lock:
            return self._connected_count_locked()

    # ------------------------------------------------------------------
    # Вспомогательные методы (вызывать под self._lock)
    # ------------------------------------------------------------------
    @staticmethod
    def _public_player(player: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": player["id"],
            "name": player["name"],
            "seat": player["seat"],
            "ready": player["ready"],
            "is_host": player["is_host"],
            "connected": player["connected"],
        }

    def _connected_count_locked(self) -> int:
        return sum(1 for p in self._players.values() if p["connected"])

    def _connected_roster_locked(self) -> list[dict[str, Any]]:
        roster = [p for p in self._players.values() if p["connected"]]
        roster.sort(key=lambda p: (p["seat"], p["id"]))
        return roster

    def _resync_seats_locked(self) -> None:
        """Перенумеровывает места по порядку в лобби (хозяин всегда 0)."""
        for index, player in enumerate(self._players.values()):
            player["seat"] = index

    def _next_guest_id_locked(self) -> str:
        while True:
            candidate = secrets.token_hex(4)
            if candidate not in self._players:
                return candidate

    def _can_start_locked(self) -> bool:
        if self.phase != "lobby":
            return False
        roster = self._connected_roster_locked()
        if not MIN_PLAYERS <= len(roster) <= self.max_players:
            return False
        return all(p["is_host"] or p["ready"] for p in roster)

    def _lobby_state_for_locked(self, player_id: str) -> dict[str, Any]:
        return make_lobby_state(
            [self._public_player(p) for p in self._players.values()],
            self._rules,
            self.host_id,
            player_id,
            room_name=self.room_name,
            can_start=self._can_start_locked(),
            phase=self.phase,
            min_players=MIN_PLAYERS,
            max_players=self.max_players,
        )

    def _deliver_locked(self, player: Mapping[str, Any], message: Mapping[str, Any]) -> None:
        """Отправляет сообщение игроку: хосту — в inbox, остальным — в очередь."""
        conn = player.get("conn")
        if conn is None:
            self._host_inbox.append(message if isinstance(message, dict) else dict(message))
        else:
            conn.enqueue(message)

    def _deliver_to_conn_locked(self, conn: _ClientConnection | None, message: Mapping[str, Any]) -> None:
        """Отправляет сообщение отправителю запроса (``None`` — хозяин)."""
        if conn is None:
            self._host_inbox.append(message if isinstance(message, dict) else dict(message))
        else:
            conn.enqueue(message)

    def _error_locked(
        self,
        conn: _ClientConnection | None,
        code: str,
        message: str,
        *,
        fatal: bool = False,
    ) -> None:
        """Отправляет ``error`` отправителю; при ``fatal`` инициирует закрытие."""
        self._deliver_to_conn_locked(conn, make_error(code, message, fatal=fatal))
        if fatal and conn is not None:
            conn.close(graceful=True)

    def _broadcast_lobby_locked(self) -> None:
        for player in self._players.values():
            if player["connected"]:
                self._deliver_locked(player, self._lobby_state_for_locked(player["id"]))

    def _announced_player_count(self) -> int:
        with self._lock:
            return self._connected_count_locked()

    def _announced_rules(self) -> dict[str, Any]:
        with self._lock:
            return self._rules.to_dict()

    # ------------------------------------------------------------------
    # Запуск и остановка
    # ------------------------------------------------------------------
    def _bind_listener(self) -> tuple[socket.socket, int]:
        """Создаёт слушающий TCP-сокет, перебирая порты при конфликте."""
        requested = self._requested_port
        if requested == 0:
            candidates = [0]
        else:
            candidates = [
                candidate for candidate in range(requested, requested + self._bind_retries) if 1 <= candidate <= 65535
            ]
            if not candidates:
                candidates = [requested]
        last_error: OSError | None = None
        for candidate in candidates:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    # На Windows SO_REUSEADDR позволяет занять уже используемый
                    # порт; эксклюзивный режим нужен, чтобы конфликт был виден.
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((self._host_address, candidate))
                sock.listen(16)
                sock.settimeout(0.2)
                actual = int(sock.getsockname()[1])
                return sock, actual
            except OSError as exc:
                last_error = exc
                try:
                    sock.close()
                except OSError:
                    pass
                logger.info("TCP-порт %s недоступен: %s", candidate, exc)
        if len(candidates) > 1:
            ports_text = f"{candidates[0]}…{candidates[-1]}"
        else:
            ports_text = str(candidates[0])
        message = f"Не удалось открыть TCP-порт для стола (попытки: {ports_text})."
        if last_error is not None:
            raise OSError(f"{message} {last_error}") from last_error
        raise OSError(message)

    def start(self) -> None:
        """Занимает TCP-порт, запускает accept-поток и UDP-анонсер.

        Начальное ``lobby_state`` для хозяина сразу помещается в его inbox.
        :raises OSError: если не удалось занять ни один из портов.
        :raises RuntimeError: при попытке перезапустить остановленный сервер.
        """
        with self._lock:
            if self._running:
                return
            if self._stopping or self._ever_started:
                raise RuntimeError("Сервер уже был запущен и остановлен; создайте новый экземпляр.")
        sock, actual_port = self._bind_listener()
        with self._lock:
            self._accept_socket = sock
            self._port = actual_port
            self._accept_thread = threading.Thread(
                target=self._accept_loop, args=(sock,), name="durak-accept", daemon=True
            )
            try:
                self._accept_thread.start()
            except Exception:
                self._accept_thread = None
                self._accept_socket = None
                try:
                    sock.close()
                except OSError:
                    pass
                raise
            self._running = True
            self._started = True
            self._ever_started = True
            if self._announce:
                announcer: DiscoveryAnnouncer | None = None
                try:
                    announcer = DiscoveryAnnouncer(
                        name=self.room_name,
                        tcp_port=actual_port,
                        discovery_port=self._discovery_port,
                        version=self.version,
                        players_provider=self._announced_player_count,
                        interval=self._announce_interval,
                        broadcast_addresses=self._broadcast_addresses,
                        max_players=self.max_players,
                        rules_provider=self._announced_rules,
                    )
                    announcer.start()
                    self._announcer = announcer
                except Exception:  # noqa: BLE001 - обнаружение необязательно
                    logger.exception("Не удалось запустить UDP-анонсер стола.")
                    if announcer is not None:
                        try:
                            announcer.stop()
                        except Exception:  # noqa: BLE001
                            pass
            self._host_inbox.append(self._lobby_state_for_locked(self.host_id))
        logger.info("Стол «%s» открыт на %s:%s.", self.room_name, self._host_address, actual_port)

    def stop(
        self,
        reason: str = "host_closed",
        message: str = "Хозяин закрыл стол.",
    ) -> None:
        """Останавливает сервер (идемпотентно).

        Всем удалённым клиентам и хозяину отправляется ``room_closed``;
        writer-потокам даётся короткая пауза (~0.3 с) на отправку очереди,
        затем сокеты и потоки закрываются.  Игровая логика отключения при этом
        не запускается.
        """
        with self._lock:
            if self._stopping:
                already = True
                conns: list[_ClientConnection] = []
                announcer: DiscoveryAnnouncer | None = None
                accept_socket: socket.socket | None = None
                accept_thread: threading.Thread | None = None
            else:
                already = False
                self._stopping = True
                self._running = False
                conns = list(self._connections)
                for conn in conns:
                    conn.enqueue(make_room_closed(reason, message))
                for conn in conns:
                    conn.close(graceful=True)
                announcer = self._announcer
                accept_socket = self._accept_socket
                accept_thread = self._accept_thread
                self._host_inbox.append(make_room_closed(reason, message))
        if already:
            if threading.current_thread() is not getattr(self, "_stop_owner", None):
                self._stop_done.wait(timeout=3.0)
            return
        self._stop_owner = threading.current_thread()
        try:
            if announcer is not None:
                try:
                    announcer.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("Ошибка остановки UDP-анонсера.")
            if accept_socket is not None:
                try:
                    accept_socket.close()
                except OSError:
                    pass
            # Даём writer-потокам отправить room_closed и остаток очереди.
            deadline = time.monotonic() + _STOP_GRACE
            current = threading.current_thread()
            for conn in conns:
                if conn.writer is current:
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                conn.writer.join(timeout=remaining)
            for conn in conns:
                try:
                    conn.close(graceful=False)
                except Exception:  # noqa: BLE001
                    logger.exception("Ошибка закрытия соединения %s.", conn.address)
            if accept_thread is not None and accept_thread is not current:
                accept_thread.join(timeout=0.5)
            for conn in conns:
                for thread in (conn.reader, conn.writer):
                    if thread is current:
                        continue
                    thread.join(timeout=0.1)
        finally:
            with self._lock:
                self._started = False
                self._announcer = None
                self._accept_thread = None
                self._connections.clear()
            self._stop_done.set()
        logger.info("Стол «%s» закрыт (%s).", self.room_name, reason)

    # ------------------------------------------------------------------
    # Приём соединений
    # ------------------------------------------------------------------
    def _accept_loop(self, sock: socket.socket) -> None:
        while True:
            with self._lock:
                if self._stopping or not self._running:
                    return
            try:
                client, address = sock.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                with self._lock:
                    if self._stopping or not self._running:
                        return
                logger.debug("Ошибка accept: %s", exc)
                time.sleep(0.05)
                continue
            except Exception:  # noqa: BLE001
                logger.exception("Непредвиденная ошибка accept-потока.")
                with self._lock:
                    if self._stopping or not self._running:
                        return
                time.sleep(0.05)
                continue
            try:
                self._setup_connection(client, address)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось подготовить соединение с %s.", address)
                try:
                    client.close()
                except OSError:
                    pass

    def _setup_connection(self, client: socket.socket, address: Any) -> None:
        try:
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            client.settimeout(_IO_TIMEOUT)
        except OSError:
            pass
        addr = (str(address[0]), int(address[1]))
        conn = _ClientConnection(self, client, addr)
        with self._lock:
            if self._stopping or not self._running:
                allowed = False
            else:
                self._connections.add(conn)
                allowed = True
        if not allowed:
            try:
                client.close()
            except OSError:
                pass
            return
        try:
            conn.start()
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось запустить потоки соединения %s.", addr)
            self._handle_connection_lost(conn)

    # ------------------------------------------------------------------
    # Входящие сообщения
    # ------------------------------------------------------------------
    def _handle_message(self, conn: _ClientConnection, message: Mapping[str, Any]) -> None:
        """Обрабатывает сообщение удалённого клиента (вызывается reader-потоком)."""
        with self._lock:
            if self._stopping:
                return
            try:
                self._dispatch(conn, message)
            except Exception:  # noqa: BLE001 - сервер не должен падать
                logger.exception("Ошибка обработки сообщения от %s.", conn.address)
                self._error_locked(
                    conn,
                    "internal_error",
                    "Внутренняя ошибка сервера при обработке сообщения.",
                    fatal=False,
                )

    def handle_host_message(self, message: Mapping[str, Any]) -> None:
        """Синхронно обрабатывает сообщение, отправленное хост-игроком.

        Эквивалент входящего TCP-сообщения, но без сети.  Никогда не
        выбрасывает исключений: ошибки возвращаются хосту как ``error``.
        """
        try:
            with self._lock:
                if self._stopping:
                    return
                if not isinstance(message, Mapping):
                    self._host_inbox.append(make_error("bad_message", "Сообщение хоста должно быть словарём."))
                    return
                try:
                    self._dispatch(None, message)
                except Exception:  # noqa: BLE001
                    logger.exception("Ошибка обработки сообщения хоста.")
                    self._host_inbox.append(
                        make_error(
                            "internal_error",
                            "Внутренняя ошибка сервера при обработке сообщения.",
                        )
                    )
        except Exception:  # noqa: BLE001 - последний рубеж
            logger.exception("Критическая ошибка handle_host_message.")

    def _dispatch(self, conn: _ClientConnection | None, message: Mapping[str, Any]) -> None:
        """Маршрутизирует сообщение; ``conn=None`` означает хост-игрока."""
        msg_type = message.get("type")
        if not isinstance(msg_type, str) or not msg_type.strip():
            self._error_locked(conn, "bad_message", "Не указан тип сообщения.")
            return
        if msg_type == "ping":
            self._deliver_to_conn_locked(conn, {"type": "pong", "t": message.get("t")})
            return
        if msg_type == "join":
            self._on_join_locked(conn, message)
            return
        if conn is None:
            pid: str | None = self.host_id
            player: dict[str, Any] | None = self._players.get(pid)
        else:
            pid = conn.player_id
            if pid is None:
                self._error_locked(conn, "not_joined", "Сначала выполните вход (join).", fatal=True)
                return
            player = self._players.get(pid)
        if pid is None or player is None or (conn is not None and player.get("conn") is not conn):
            self._error_locked(conn, "not_joined", "Сначала выполните вход (join).", fatal=conn is not None)
            return
        if msg_type == "ready":
            self._on_ready_locked(conn, pid, player, message)
        elif msg_type == "set_rules":
            self._on_set_rules_locked(conn, pid, message)
        elif msg_type == "start_game":
            self._on_start_game_locked(conn, pid)
        elif msg_type == "action":
            self._on_action_locked(conn, pid, message)
        elif msg_type == "chat":
            self._on_chat_locked(conn, pid, player, message)
        elif msg_type == "back_to_lobby":
            self._on_back_to_lobby_locked(conn, pid)
        elif msg_type == "leave":
            if conn is not None:
                conn.close(graceful=True)
        else:
            self._error_locked(conn, "unknown_message", f"Неизвестный тип сообщения: {msg_type!r}.")

    # -- обработчики конкретных сообщений ----------------------------------
    def _on_join_locked(self, conn: _ClientConnection | None, message: Mapping[str, Any]) -> None:
        if conn is None:
            self._host_inbox.append(make_error("already_joined", "Хозяин уже за столом."))
            return
        if conn.player_id is not None:
            self._error_locked(conn, "already_joined", "Вы уже подключились к столу.")
            return
        if self.phase != "lobby":
            self._error_locked(
                conn,
                "game_in_progress",
                "Партия уже идёт или только что закончилась. Дождитесь возврата в лобби.",
                fatal=True,
            )
            return
        if self._connected_count_locked() >= self.max_players:
            self._error_locked(conn, "room_full", "Стол заполнен.", fatal=True)
            return
        raw_name = message.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            self._error_locked(conn, "bad_message", "Некорректное имя игрока.", fatal=True)
            return
        protocol = message.get("protocol")
        if protocol is not None and (isinstance(protocol, bool) or protocol != PROTOCOL_VERSION):
            self._error_locked(
                conn,
                "version_mismatch",
                f"Несовместимая версия протокола: {protocol!r} (нужна {PROTOCOL_VERSION}).",
                fatal=True,
            )
            return
        base_name = normalize_player_name(raw_name)
        name = unique_player_name(base_name, [p["name"] for p in self._players.values()])
        player_id = self._next_guest_id_locked()
        conn.player_id = player_id
        player = {
            "id": player_id,
            "name": name,
            "seat": len(self._players),
            "ready": False,
            "is_host": False,
            "connected": True,
            "conn": conn,
        }
        self._players[player_id] = player
        self._resync_seats_locked()
        conn.enqueue(make_joined(player_id, name, self.version))
        conn.enqueue(self._lobby_state_for_locked(player_id))
        for other in list(self._players.values()):
            if other["id"] == player_id or not other["connected"]:
                continue
            self._deliver_locked(other, self._lobby_state_for_locked(other["id"]))
        logger.info("К столу «%s» присоединился игрок %s (%s).", self.room_name, name, player_id)

    def _on_ready_locked(
        self,
        conn: _ClientConnection | None,
        pid: str,
        player: dict[str, Any],
        message: Mapping[str, Any],
    ) -> None:
        if player["is_host"]:
            # Хозяин всегда готов; его ready игнорируется.
            return
        if self.phase != "lobby":
            self._error_locked(conn, "not_in_lobby", "Менять готовность можно только в лобби.")
            return
        ready = message.get("ready")
        if not isinstance(ready, bool):
            self._error_locked(conn, "bad_message", "Поле ready должно быть логическим значением.")
            return
        player["ready"] = ready
        self._broadcast_lobby_locked()

    def _on_set_rules_locked(self, conn: _ClientConnection | None, pid: str, message: Mapping[str, Any]) -> None:
        if pid != self.host_id:
            self._error_locked(conn, "forbidden", "Менять правила может только хозяин стола.")
            return
        if self.phase != "lobby":
            self._error_locked(conn, "not_in_lobby", "Правила можно менять только в лобби.")
            return
        try:
            rules = RuleVariant.from_dict(message.get("rules"))
        except (RuleVariantError, ValueError, TypeError) as exc:
            self._error_locked(conn, "invalid_rules", f"Некорректные правила: {exc}")
            return
        self._rules = rules
        self._broadcast_lobby_locked()

    def _on_start_game_locked(self, conn: _ClientConnection | None, pid: str) -> None:
        if pid != self.host_id:
            self._error_locked(conn, "forbidden", "Начать игру может только хозяин стола.")
            return
        if self.phase != "lobby":
            self._error_locked(conn, "cannot_start", "Сейчас нельзя начать игру: партия уже идёт или окончена.")
            return
        roster = self._connected_roster_locked()
        if len(roster) < MIN_PLAYERS:
            self._error_locked(
                conn,
                "cannot_start",
                f"Для игры нужно минимум {MIN_PLAYERS} игрока. Сейчас за столом {len(roster)}.",
            )
            return
        if len(roster) > self.max_players:
            self._error_locked(
                conn,
                "cannot_start",
                f"За столом слишком много игроков (максимум {self.max_players}).",
            )
            return
        not_ready = [p["name"] for p in roster if not p["is_host"] and not p["ready"]]
        if not_ready:
            self._error_locked(
                conn,
                "cannot_start",
                "Не все игроки готовы: " + ", ".join(not_ready) + ".",
            )
            return
        player_ids = [p["id"] for p in roster]
        names = {p["id"]: p["name"] for p in roster}
        try:
            game = Game.new(self._rules, player_ids, names, seed=_new_game_seed())
        except Exception as exc:  # noqa: BLE001 - движок не должен ронять сервер
            logger.exception("Не удалось создать партию.")
            self._error_locked(conn, "cannot_start", f"Не удалось начать игру: {exc}")
            return
        self._game = game
        self.phase = "playing"
        start_players = [{"id": p["id"], "name": p["name"], "seat": index} for index, p in enumerate(roster)]
        for p in roster:
            hand = [card.code for card in game.hand(p["id"])]
            self._deliver_locked(p, make_start_game(p["id"], hand, start_players, game.rules))
            self._deliver_locked(p, make_game_state(game.view(p["id"])))
        logger.info("Партия за столом «%s» началась: %d игроков.", self.room_name, len(roster))

    def _on_action_locked(self, conn: _ClientConnection | None, pid: str, message: Mapping[str, Any]) -> None:
        game = self._game
        if self.phase != "playing" or game is None or pid not in game.players:
            self._error_locked(conn, "not_in_game", "Партия не идёт или вы в ней не участвуете.")
            return
        try:
            action = action_from_dict(message.get("action"))
        except (ActionError, ValueError, TypeError) as exc:
            self._error_locked(conn, "invalid_action", f"Некорректное действие: {exc}")
            return
        try:
            game.apply(pid, action)
        except GameError as exc:
            self._error_locked(conn, "illegal_action", str(exc))
            return
        participants = [p for p in self._players.values() if p["connected"] and p["id"] in game.players]
        for p in participants:
            self._deliver_locked(p, make_game_state(game.view(p["id"])))
        if game.is_over:
            self.phase = "finished"
            result = game.result()
            for p in participants:
                self._deliver_locked(p, make_game_over(result))
            logger.info("Партия за столом «%s» окончена.", self.room_name)

    def _on_chat_locked(
        self,
        conn: _ClientConnection | None,
        pid: str,
        player: Mapping[str, Any],
        message: Mapping[str, Any],
    ) -> None:
        text = sanitize_chat(message.get("text"))
        if text is None:
            self._error_locked(conn, "empty_chat", "Сообщение пустое или не содержит допустимых символов.")
            return
        chat = make_chat(pid, player["name"], text)
        for other in self._players.values():
            if other["connected"]:
                self._deliver_locked(other, chat)

    def _on_back_to_lobby_locked(self, conn: _ClientConnection | None, pid: str) -> None:
        if pid != self.host_id:
            self._error_locked(conn, "forbidden", "Вернуть стол в лобби может только хозяин.")
            return
        if self.phase != "finished":
            self._error_locked(
                conn,
                "cannot_return_to_lobby",
                "Вернуться в лобби можно только после окончания партии.",
            )
            return
        self._game = None
        self.phase = "lobby"
        for player_id in [
            key
            for key, player in self._players.items()
            if not player["connected"] or (not player["is_host"] and player["conn"] is None)
        ]:
            del self._players[player_id]
        for player in self._players.values():
            player["ready"] = True if player["is_host"] else False
        self._resync_seats_locked()
        self._broadcast_lobby_locked()

    # ------------------------------------------------------------------
    # Отключение удалённого клиента
    # ------------------------------------------------------------------
    def _abort_game_locked(self, disconnected_name: str) -> None:
        """Формирует прерванный результат партии и рассылает его оставшимся."""
        game = self._game
        if game is None:
            return
        message = f"Игрок {disconnected_name} отключился. Партия прервана."
        players_view: list[dict[str, Any]] = []
        for gpid in game.players:
            try:
                cards_left = len(game.hand(gpid)) if gpid in game.players else 0
            except Exception:  # noqa: BLE001
                cards_left = 0
            players_view.append({"id": gpid, "name": game.names.get(gpid, gpid), "cards_left": cards_left})
        aborted_result = {
            "is_over": True,
            "fool": None,
            "fool_name": None,
            "is_draw": False,
            "winners": [],
            "finished": [],
            "players": players_view,
            "revealed_hands": {},
            "aborted": True,
            "reason": "player_disconnected",
            "message": message,
        }
        self.phase = "finished"
        chat = make_chat(None, "Система", message, system=True)
        for player in self._players.values():
            if not player["connected"]:
                continue
            self._deliver_locked(player, chat)
            self._deliver_locked(player, make_game_over(aborted_result))

    def _handle_connection_lost(self, conn: _ClientConnection) -> None:
        """Обрабатывает обрыв соединения (идемпотентно для reader/writer/stop)."""
        try:
            with self._lock:
                if conn.disconnect_handled:
                    return
                conn.disconnect_handled = True
                self._connections.discard(conn)
                if self._stopping:
                    return
                pid = conn.player_id
                player = self._players.get(pid) if pid is not None else None
                if player is None or player.get("conn") is not conn:
                    return
                name = player["name"]
                del self._players[pid]
                if self.phase == "lobby":
                    self._resync_seats_locked()
                    self._broadcast_lobby_locked()
                elif self.phase == "playing":
                    self._abort_game_locked(name)
                elif self.phase == "finished":
                    for other in self._players.values():
                        if other["connected"]:
                            self._deliver_locked(other, make_player_left(pid, name))
                logger.info("Игрок %s (%s) отключился (фаза %s).", name, pid, self.phase)
        finally:
            conn.close(graceful=False)

    # ------------------------------------------------------------------
    # Очередь хоста
    # ------------------------------------------------------------------
    def drain_host_messages(self) -> list[dict[str, Any]]:
        """Забирает и очищает накопленные сообщения для хозяина стола."""
        with self._lock:
            messages = self._host_inbox
            self._host_inbox = []
            return messages

    def lobby_players(self) -> list[dict[str, Any]]:
        """Публичные записи всех игроков в порядке рассадки (копия)."""
        with self._lock:
            ordered = sorted(self._players.values(), key=lambda p: (p["seat"], p["id"]))
            return [self._public_player(p) for p in ordered]
