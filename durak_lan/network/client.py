"""TCP-клиент и встроенная хост-сессия Durak LAN.

:class:`DurakClient` — гость за столом: подключается к серверу, выполняет
рукопожатие ``join → joined``, затем читает сообщения в daemon-потоке и
складывает их в неблокирующую очередь (:meth:`DurakClient.poll`).

:class:`HostSession` — удобная обёртка для хозяина стола: создаёт
:class:`~durak_lan.network.server.DurakServer`, но общается с ним напрямую,
без TCP-петли на localhost.  Набор методов-repeaters намеренно повторяет
клиентский API, чтобы UI мог работать с гостем и хозяином единообразно.
"""

from __future__ import annotations

import logging
import queue
import select
import socket
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any

from ..config import (
    ANNOUNCE_INTERVAL,
    APP_VERSION,
    DEFAULT_TCP_PORT,
    DISCOVERY_PORT,
    TCP_PORT_ATTEMPTS,
    normalize_player_name,
    normalize_room_name,
)
from ..engine.actions import Action, action_to_dict
from ..engine.variants import RuleVariant
from .discovery import get_local_ip
from .protocol import (
    MessageReader,
    ProtocolError,
    encode_message,
    make_join,
)
from .server import DurakServer

logger = logging.getLogger(__name__)

__all__ = ["DurakClient", "HostSession"]

_DISCONNECTED_MESSAGE = "Соединение с хостом потеряно."


class DurakClient:
    """TCP-клиент (гостевой игрок) Durak LAN.

    Один экземпляр обслуживает одно подключение: :meth:`connect` можно
    вызвать только один раз.  Входящие сообщения забираются через
    :meth:`poll`.
    """

    def __init__(self, *, connect_timeout: float = 5.0) -> None:
        self.connect_timeout = float(connect_timeout)
        self._state_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._sock: socket.socket | None = None
        self._reader = MessageReader()
        self._reader_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._connect_used = False
        self._closed = False
        self._connected = False
        self._disconnect_reported = False
        self.player_id: str | None = None
        self.name: str | None = None
        self.host: str | None = None
        self.port: int | None = None

    # ------------------------------------------------------------------
    # Состояние
    # ------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        """Есть ли живое соединение с подтверждённым входом."""
        return self._connected and not self._closed

    # ------------------------------------------------------------------
    # Подключение
    # ------------------------------------------------------------------
    @staticmethod
    def _connection_error_text(host: str, port: int, exc: BaseException, timeout: float) -> str:
        if isinstance(exc, (socket.timeout, TimeoutError)):
            return f"Не удалось подключиться к {host}:{port}: истекло время ожидания ({timeout:g} с)."
        if isinstance(exc, ConnectionRefusedError):
            return f"Не удалось подключиться к {host}:{port}: соединение отклонено (хост не запущен?)."
        return f"Не удалось подключиться к {host}:{port}: {exc}"

    def _cleanup_failed_socket(self, sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
        with self._state_lock:
            self._connected = False
            if self._sock is sock:
                self._sock = None

    def connect(
        self,
        host: str,
        port: int,
        name: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Подключается к столу и выполняет рукопожатие.

        Возвращает сообщение ``joined``.  Сообщения, пришедшие в одном TCP-буфере
        после ``joined`` (обычно ``lobby_state``), попадают в очередь событий в
        исходном порядке.

        :raises RuntimeError: при повторном вызове ``connect`` или на закрытом клиенте.
        :raises ConnectionError: если хост отклонил вход, соединение оборвалось
            или истекло время ожидания.
        """
        with self._state_lock:
            if self._connect_used:
                raise RuntimeError("Метод connect() уже вызывался; создайте новый DurakClient.")
            if self._closed:
                raise RuntimeError("Клиент уже закрыт.")
            self._connect_used = True
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Имя игрока должно быть непустой строкой.")
        try:
            port_int = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("port должен быть целым числом.") from exc
        effective = self.connect_timeout if timeout is None else float(timeout)
        try:
            sock = socket.create_connection((host, port_int), timeout=effective)
        except OSError as exc:
            raise ConnectionError(self._connection_error_text(host, port_int, exc, effective)) from exc
        joined: dict[str, Any] | None = None
        trailing: list[dict[str, Any]] = []
        try:
            with self._state_lock:
                self._sock = sock
                self.host = host
                self.port = port_int
            sock.settimeout(effective)
            try:
                sock.sendall(encode_message(make_join(name, APP_VERSION)))
            except OSError as exc:
                raise ConnectionError(f"Не удалось отправить данные для входа: {exc}") from exc
            reader = MessageReader()
            deadline = time.monotonic() + effective
            while joined is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectionError(f"Не удалось войти за стол: истекло время ожидания ({effective:g} с).")
                sock.settimeout(remaining)
                try:
                    chunk = sock.recv(4096)
                except (socket.timeout, TimeoutError) as exc:
                    raise ConnectionError(
                        f"Не удалось войти за стол: истекло время ожидания ({effective:g} с)."
                    ) from exc
                except OSError as exc:
                    raise ConnectionError(f"Соединение с хостом прервано: {exc}") from exc
                if not chunk:
                    raise ConnectionError("Хост закрыл соединение до подтверждения входа.")
                try:
                    messages = reader.feed(chunk)
                except ProtocolError as exc:
                    raise ConnectionError(f"Хост прислал некорректные данные: {exc}") from exc
                for index, message in enumerate(messages):
                    msg_type = message.get("type")
                    if msg_type == "joined":
                        joined = message
                        trailing = messages[index + 1 :]
                        break
                    if msg_type == "error":
                        reason = message.get("message") or message.get("code") or "неизвестная ошибка"
                        raise ConnectionError(f"Хост отклонил подключение: {reason}")
                    # Прочие сообщения до joined не ожидаются и игнорируются.
            pid = joined.get("player_id")
            if not isinstance(pid, str) or not pid:
                raise ConnectionError("Хост прислал некорректное подтверждение входа (нет player_id).")
            joined_name = joined.get("name")
            if not isinstance(joined_name, str) or not joined_name:
                joined_name = name
        except BaseException:
            self._cleanup_failed_socket(sock)
            raise
        sock.settimeout(None)  # reader использует select; sendall — блокирующий
        with self._state_lock:
            self.player_id = pid
            self.name = joined_name
            self._reader = reader
            self._connected = True
            self._disconnect_reported = False
            for message in trailing:
                self._events.put(message)
            thread = threading.Thread(target=self._read_loop, name="durak-client-reader", daemon=True)
            self._reader_thread = thread
        thread.start()
        return joined

    # ------------------------------------------------------------------
    # Поток чтения
    # ------------------------------------------------------------------
    def _read_loop(self) -> None:
        sock = self._sock
        reader = self._reader
        if sock is None:
            return
        try:
            while not self._stop_event.is_set():
                try:
                    readable, _, _ = select.select([sock], [], [], 0.2)
                except (OSError, ValueError):
                    break
                if not readable:
                    continue
                try:
                    chunk = sock.recv(4096)
                except (BlockingIOError, InterruptedError, socket.timeout):
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                try:
                    messages = reader.feed(chunk)
                except ProtocolError as exc:
                    logger.warning("Хост прислал некорректные данные: %s", exc)
                    break
                for message in messages:
                    self._events.put(message)
        except Exception:  # noqa: BLE001 - поток не должен умирать молча
            logger.exception("Непредвиденная ошибка потока чтения клиента.")
        finally:
            self._mark_disconnected()

    def _mark_disconnected(self) -> None:
        """Помечает соединение потерянным и кладёт синтетическое ``disconnected``."""
        with self._state_lock:
            self._connected = False
            sock = self._sock
            self._sock = None
            notify = not self._closed and not self._disconnect_reported
            if notify:
                self._disconnect_reported = True
        self._stop_event.set()
        if sock is not None:
            self._close_socket(sock)
        if notify:
            self._events.put({"type": "disconnected", "message": _DISCONNECTED_MESSAGE})

    @staticmethod
    def _close_socket(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Отправка
    # ------------------------------------------------------------------
    def send(self, message: Mapping[str, Any]) -> None:
        """Кодирует и отправляет сообщение серверу.

        :raises ProtocolError: если сообщение не сериализуется по протоколу.
        :raises ConnectionError: если соединение закрыто/потеряно или отправка
            не удалась.
        """
        with self._send_lock:
            if self._closed:
                raise ConnectionError("Соединение закрыто.")
            sock = self._sock
            if sock is None or not self._connected:
                raise ConnectionError("Нет соединения с хостом.")
            payload = encode_message(message)
            try:
                sock.sendall(payload)
            except OSError as exc:
                logger.debug("Отправка на сервер не удалась: %s", exc)
                self._mark_disconnected()
                raise ConnectionError(f"Не удалось отправить сообщение: {exc}") from exc

    def send_action(self, action: Mapping[str, Any] | Action) -> None:
        """Отправляет действие игрока (объект ``Action`` или его словарь)."""
        if isinstance(action, Action):
            data: Mapping[str, Any] = action_to_dict(action)
        elif isinstance(action, Mapping):
            data = dict(action)
        else:
            raise TypeError("action должен быть Action или словарём.")
        self.send({"type": "action", "action": data})

    def send_chat(self, text: str) -> None:
        """Отправляет сообщение чата (санитизация выполняется сервером)."""
        self.send({"type": "chat", "text": text})

    def send_ready(self, ready: bool) -> None:
        """Сообщает серверу о готовности игрока."""
        self.send({"type": "ready", "ready": bool(ready)})

    def leave(self) -> None:
        """Просит сервер отпустить игрока и закрывает соединение (идемпотентно)."""
        with self._send_lock:
            if self._closed:
                return
            sock = self._sock
            try:
                if sock is not None and self._connected:
                    sock.sendall(encode_message({"type": "leave"}))
            except (OSError, ValueError):
                pass
        self.close()

    def close(self) -> None:
        """Закрывает соединение (идемпотентно).  ``disconnected`` не создаётся."""
        with self._state_lock:
            self._closed = True
            self._connected = False
            sock = self._sock
            self._sock = None
            thread = self._reader_thread
        self._stop_event.set()
        if sock is not None:
            self._close_socket(sock)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    def poll(self) -> list[dict[str, Any]]:
        """Неблокирующе забирает все накопленные сообщения в порядке поступления."""
        messages: list[dict[str, Any]] = []
        while True:
            try:
                messages.append(self._events.get_nowait())
            except queue.Empty:
                return messages


class HostSession:
    """Хост-игрок без TCP-петли: обёртка над :class:`DurakServer` для UI.

    После :meth:`start` в очереди хоста лежит начальное ``lobby_state``
    (``you == player_id``).  Методы-отправители повторяют клиентский API.
    """

    def __init__(
        self,
        host_name: str = "Хозяин",
        *,
        room_name: str | None = None,
        tcp_port: int = DEFAULT_TCP_PORT,
        port_retries: int = TCP_PORT_ATTEMPTS,
        discovery_port: int = DISCOVERY_PORT,
        announce: bool = True,
        announce_interval: float = ANNOUNCE_INTERVAL,
        app_version: str = APP_VERSION,
        broadcast_addresses: Sequence[str] | None = None,
        host_address: str = "0.0.0.0",
    ) -> None:
        self._lock = threading.RLock()
        self._server: DurakServer | None = None
        self._host_name = host_name
        self._room_name_arg = room_name
        self._requested_tcp_port = tcp_port
        self._port_retries = port_retries
        self._discovery_port = discovery_port
        self._announce = announce
        self._announce_interval = announce_interval
        self._app_version = app_version
        self._broadcast_addresses = broadcast_addresses
        self._host_address = host_address
        self._closed = False
        self._ever_started = False
        self.host_address = host_address
        self.name = normalize_player_name(host_name)
        default_room = f"Стол {self.name}"
        self.room_name = normalize_room_name(room_name if room_name is not None else default_room, default_room)

    # ------------------------------------------------------------------
    # Свойства
    # ------------------------------------------------------------------
    @property
    def server(self) -> DurakServer | None:
        """Внутренний сервер (``None`` до :meth:`start`)."""
        return self._server

    @property
    def player_id(self) -> str | None:
        """Идентификатор хост-игрока (``None`` до запуска)."""
        server = self._server
        return server.host_id if server is not None else None

    @property
    def tcp_port(self) -> int:
        """Фактический TCP-порт после запуска (до запуска — запрошенный)."""
        server = self._server
        return server.port if server is not None else int(self._requested_tcp_port)

    @property
    def port(self) -> int:
        """Псевдоним :attr:`tcp_port`."""
        return self.tcp_port

    @property
    def local_ip(self) -> str:
        """Локальный IPv4-адрес машины (для сообщения гостям)."""
        return get_local_ip()

    @property
    def host(self) -> str:
        """Адрес, по которому гостям следует подключаться (== :attr:`local_ip`)."""
        return self.local_ip

    @property
    def connected(self) -> bool:
        """Запущен ли стол в данный момент."""
        server = self._server
        return bool(server is not None and server.running)

    # ------------------------------------------------------------------
    # Жизненный цикл
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Создаёт и запускает сервер стола.

        :raises OSError: если не удалось занять TCP-порт (или запуск не удался
            по другой причине).
        :raises RuntimeError: при попытке перезапустить закрытую сессию.
        """
        with self._lock:
            if self._server is not None and self._server.running:
                return
            if self._closed or self._ever_started:
                raise RuntimeError("Сессию хоста нельзя перезапустить после закрытия; создайте новую.")
            server = DurakServer(
                host_name=self._host_name,
                room_name=self._room_name_arg,
                port=self._requested_tcp_port,
                bind_retries=self._port_retries,
                discovery_port=self._discovery_port,
                announce=self._announce,
                announce_interval=self._announce_interval,
                app_version=self._app_version,
                broadcast_addresses=self._broadcast_addresses,
                host_address=self._host_address,
            )
            try:
                server.start()
            except Exception as exc:  # noqa: BLE001 - UI ожидает OSError
                logger.exception("Не удалось запустить стол хоста.")
                try:
                    server.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("Не удалось корректно остановить сервер после ошибки запуска.")
                if isinstance(exc, OSError):
                    raise
                raise OSError(f"Не удалось запустить стол: {exc}") from exc
            self._server = server
            self._ever_started = True
            self.room_name = server.room_name
            self.name = normalize_player_name(self._host_name)

    def close(self) -> None:
        """Закрывает стол (идемпотентно); гостям уходит ``room_closed``."""
        with self._lock:
            self._closed = True
            server = self._server
        if server is not None:
            try:
                server.stop("host_closed", "Хозяин закрыл стол.")
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка остановки сервера стола.")

    # ------------------------------------------------------------------
    # Отправка (эквивалент клиентского API)
    # ------------------------------------------------------------------
    def _require_server(self) -> DurakServer:
        server = self._server
        if server is None or not server.running or self._closed:
            raise ConnectionError("Стол хоста не запущен или уже закрыт.")
        return server

    def send(self, message: Mapping[str, Any]) -> None:
        """Обрабатывает сообщение хост-игрока так же, как входящее TCP-сообщение."""
        self._require_server().handle_host_message(message)

    def send_action(self, action: Mapping[str, Any] | Action) -> None:
        """Отправляет действие хост-игрока (объект ``Action`` или словарь)."""
        if isinstance(action, Action):
            data: Mapping[str, Any] = action_to_dict(action)
        elif isinstance(action, Mapping):
            data = dict(action)
        else:
            raise TypeError("action должен быть Action или словарём.")
        self.send({"type": "action", "action": data})

    def send_chat(self, text: str) -> None:
        """Отправляет сообщение чата от имени хозяина."""
        self.send({"type": "chat", "text": text})

    def send_ready(self, ready: bool) -> None:
        """Отправляет ``ready``; сервер игнорирует готовность хозяина (он всегда готов)."""
        self.send({"type": "ready", "ready": bool(ready)})

    def send_rules(self, rules: RuleVariant | Mapping[str, Any]) -> None:
        """Меняет правила стола (только в лобби)."""
        if isinstance(rules, RuleVariant):
            data: dict[str, Any] = rules.to_dict()
        elif isinstance(rules, Mapping):
            data = dict(rules)
        else:
            raise TypeError("rules должен быть RuleVariant или словарём.")
        self.send({"type": "set_rules", "rules": data})

    def start_game(self) -> None:
        """Просит сервер начать партию (нужно ≥2 игроков и готовность гостей)."""
        self.send({"type": "start_game"})

    def back_to_lobby(self) -> None:
        """Возвращает стол в лобби после оконченной партии."""
        self.send({"type": "back_to_lobby"})

    def poll(self) -> list[dict[str, Any]]:
        """Неблокирующе забирает накопленные сообщения для хозяина."""
        server = self._server
        if server is None:
            return []
        return server.drain_host_messages()
