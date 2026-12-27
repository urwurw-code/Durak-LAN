"""UDP-обнаружение столов Durak LAN в локальной сети.

Хозяин стола периодически широковещательно шлёт небольшой JSON-анонс
(:class:`DiscoveryAnnouncer`), а клиенты слушают порт обнаружения и собирают
список найденных столов (:class:`DiscoveryListener`).  Оба класса работают в
собственных daemon-потоках и не требуют Pygame.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..config import (
    ANNOUNCE_INTERVAL,
    ANNOUNCE_TYPE,
    APP_VERSION,
    DEFAULT_BROADCAST_ADDRESS,
    DISCOVERY_PORT,
    MAX_PLAYERS,
)
from ..engine.variants import RuleVariant
from .protocol import ProtocolError, decode_message

logger = logging.getLogger(__name__)

__all__ = ["HostInfo", "DiscoveryAnnouncer", "DiscoveryListener", "get_local_ip"]

_ANNOUNCE_NAME_MAX = 64
_MAX_DATAGRAM = 65535
_RECV_TIMEOUT = 0.2
_UNSET: Any = object()


def get_local_ip() -> str:
    """Определяет локальный IPv4-адрес машины.

    Сначала используется UDP-трюк (``connect`` датаграммного сокета к
    ``8.8.8.8:80`` без отправки пакетов), затем разрешение имени хоста и, в
    крайнем случае, ``127.0.0.1``.
    """
    probe: socket.socket | None = None
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        candidate = probe.getsockname()[0]
        if isinstance(candidate, str) and candidate and candidate != "0.0.0.0":
            return candidate
    except OSError as exc:
        logger.debug("Не удалось определить локальный IP через UDP: %s", exc)
    finally:
        if probe is not None:
            try:
                probe.close()
            except OSError:
                pass
    try:
        candidate = socket.gethostbyname(socket.gethostname())
        if isinstance(candidate, str) and candidate and candidate != "0.0.0.0":
            return candidate
    except OSError as exc:
        logger.debug("Не удалось определить локальный IP по имени хоста: %s", exc)
    return "127.0.0.1"


@dataclass(frozen=True)
class HostInfo:
    """Найденный стол (последний полученный анонс)."""

    name: str
    ip: str
    tcp_port: int
    players: int
    max_players: int
    version: str
    rules: dict[str, Any]
    last_seen: float

    @property
    def key(self) -> tuple[str, int]:
        """Ключ записи в списке слушателя: ``(ip, tcp_port)``."""
        return (self.ip, self.tcp_port)


class DiscoveryAnnouncer:
    """Периодически рассылает UDP-анонс стола.

    Поток объявляет стол сразу после :meth:`start`, затем ждёт ``interval``
    секунд через :class:`threading.Event` (поэтому :meth:`stop` прерывает
    ожидание мгновенно).  Ошибки сети логируются и не роняют поток.
    """

    def __init__(
        self,
        *,
        name: str,
        tcp_port: int,
        discovery_port: int = DISCOVERY_PORT,
        version: str = APP_VERSION,
        players_provider: Callable[[], int] | None = None,
        interval: float = ANNOUNCE_INTERVAL,
        broadcast_addresses: Sequence[str] | None = None,
        max_players: int = MAX_PLAYERS,
        socket_factory: Callable[..., Any] = socket.socket,
        rules: RuleVariant | Mapping[str, Any] | None = None,
        rules_provider: Callable[[], Any] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._name = str(name)
        self._tcp_port = int(tcp_port)
        self._discovery_port = int(discovery_port)
        self._version = str(version)
        self._players_provider = players_provider
        try:
            self._interval = max(0.01, float(interval))
        except (TypeError, ValueError):
            self._interval = ANNOUNCE_INTERVAL
        self._broadcast_addresses: tuple[str, ...] = (
            tuple(broadcast_addresses) if broadcast_addresses else (DEFAULT_BROADCAST_ADDRESS,)
        )
        self._max_players = int(max_players)
        self._socket_factory = socket_factory
        self._rules = rules
        self._rules_provider = rules_provider
        self._sock: Any | None = None
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

    @property
    def running(self) -> bool:
        """Идёт ли фоновый поток рассылки."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def update(
        self,
        *,
        name: str | None = None,
        tcp_port: int | None = None,
        players_provider: Callable[[], int] | None = None,
        rules: Any = _UNSET,
        rules_provider: Any = _UNSET,
    ) -> None:
        """Потокобезопасно меняет поля анонса для следующих рассылок.

        ``rules``/``rules_provider`` — необязательное расширение: позволяют
        показывать в обнаружении текущие правила стола.
        """
        with self._lock:
            if name is not None:
                self._name = str(name)
            if tcp_port is not None:
                self._tcp_port = int(tcp_port)
            if players_provider is not None:
                self._players_provider = players_provider
            if rules is not _UNSET:
                self._rules = rules
            if rules_provider is not _UNSET:
                self._rules_provider = rules_provider

    def _payload(self) -> dict[str, Any]:
        """Собирает полезную нагрузку анонса (провайдеры вызываются без lock)."""
        with self._lock:
            name = self._name
            tcp_port = self._tcp_port
            version = self._version
            players_provider = self._players_provider
            max_players = self._max_players
            static_rules = self._rules
            rules_provider = self._rules_provider
        players = 0
        if players_provider is not None:
            try:
                players = max(0, int(players_provider()))
            except Exception:  # noqa: BLE001 - сбой провайдера не должен ронять анонс
                logger.exception("players_provider анонсера завершился с ошибкой.")
                players = 0
        rules_obj: Any = static_rules
        if rules_provider is not None:
            try:
                rules_obj = rules_provider()
            except Exception:  # noqa: BLE001
                logger.exception("rules_provider анонсера завершился с ошибкой.")
                rules_obj = static_rules
        payload: dict[str, Any] = {
            "type": ANNOUNCE_TYPE,
            "name": name,
            "tcp_port": tcp_port,
            "version": version,
            "players": players,
            "max_players": max_players,
        }
        if rules_obj is not None:
            try:
                payload["rules"] = rules_obj.to_dict() if isinstance(rules_obj, RuleVariant) else dict(rules_obj)
            except Exception:  # noqa: BLE001 - некорректные правила просто не анонсируем
                logger.warning("Не удалось сериализовать правила для анонса.")
        return payload

    def announce_once(self) -> None:
        """Отправляет один анонс на все адреса рассылки.

        Создаёт (или переиспользует) UDP-сокет с ``SO_BROADCAST``.  Любые
        сетевые ошибки логируются и не выбрасываются наружу.
        """
        try:
            payload = self._payload()
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось подготовить UDP-анонс стола.")
            return
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            logger.warning("UDP-анонс не сериализуется в JSON: %s", exc)
            return
        with self._lock:
            sock = self._sock
            if sock is None:
                created: Any | None = None
                try:
                    created = self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
                    created.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                except Exception as exc:  # noqa: BLE001 - сеть может быть недоступна
                    logger.warning("Не удалось открыть UDP-сокет для анонса: %s", exc)
                    if created is not None:
                        try:
                            created.close()
                        except Exception:  # noqa: BLE001
                            pass
                    return
                self._sock = created
                sock = created
            addresses = self._broadcast_addresses
            port = self._discovery_port
        with self._send_lock:
            for address in addresses:
                try:
                    sock.sendto(data, (address, port))
                except OSError as exc:
                    logger.debug("Не удалось отправить анонс на %s:%s: %s", address, port, exc)

    def start(self) -> None:
        """Запускает daemon-поток периодической рассылки (идемпотентно)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                name="durak-announcer",
                daemon=True,
            )
            self._stop_event = stop_event
            self._thread = thread
            thread.start()

    def _run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.announce_once()
            except Exception:  # noqa: BLE001 - поток не должен умирать
                logger.exception("Ошибка фонового UDP-анонса стола.")
            if stop_event.wait(self._interval):
                break

    def stop(self) -> None:
        """Останавливает поток и закрывает UDP-сокет (идемпотентно)."""
        with self._lock:
            stop_event = self._stop_event
            thread = self._thread
            sock = self._sock
            self._sock = None
            self._thread = None
            self._stop_event = None
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
            except Exception:  # noqa: BLE001 - нестандартный socket_factory
                logger.debug("Ошибка закрытия UDP-сокета анонсера.", exc_info=True)


class DiscoveryListener:
    """Слушает UDP-анонсы столов и хранит актуальный список найденных хостов."""

    def __init__(
        self,
        *,
        port: int = DISCOVERY_PORT,
        bind_address: str = "0.0.0.0",
        ttl: float = 8.0,
        on_change: Callable[[], None] | None = None,
        socket_factory: Callable[..., Any] = socket.socket,
    ) -> None:
        self._requested_port = int(port)
        self._bound_port: int | None = None
        self._bind_address = bind_address
        self._ttl = float(ttl)
        self._on_change = on_change
        self._socket_factory = socket_factory
        self._lock = threading.RLock()
        self._hosts: dict[tuple[str, int], HostInfo] = {}
        self._sock: Any | None = None
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

    @property
    def port(self) -> int:
        """Фактический порт после :meth:`start` (иначе — запрошенный)."""
        if self._bound_port is not None:
            return self._bound_port
        return self._requested_port

    @property
    def running(self) -> bool:
        """Запущен ли поток слушателя."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """Открывает UDP-сокет, выполняет bind и запускает daemon-поток.

        :raises OSError: если не удалось создать сокет или выполнить bind
            (сокет при этом закрывается).
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            sock = self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((self._bind_address, self._requested_port))
                sock.settimeout(_RECV_TIMEOUT)
            except Exception:
                try:
                    sock.close()
                except OSError:
                    pass
                raise
            try:
                self._bound_port = int(sock.getsockname()[1])
            except OSError:
                self._bound_port = self._requested_port
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(sock, stop_event),
                name="durak-discovery-listener",
                daemon=True,
            )
            self._sock = sock
            self._stop_event = stop_event
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._sock = None
                self._stop_event = None
                self._thread = None
                try:
                    sock.close()
                except OSError:
                    pass
                raise

    def _run(self, sock: Any, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                data, address = sock.recvfrom(_MAX_DATAGRAM)
            except socket.timeout:
                self._expire()
                continue
            except OSError as exc:
                if stop_event.is_set():
                    break
                logger.debug("Ошибка приёма UDP-анонса: %s", exc)
                stop_event.wait(0.05)
                self._expire()
                continue
            except Exception:  # noqa: BLE001 - поток не должен умирать
                logger.exception("Непредвиденная ошибка приёма UDP-анонса.")
                if stop_event.wait(0.05):
                    break
                continue
            try:
                self._handle_datagram(data, address)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка обработки UDP-анонса.")
            self._expire()

    def _expire(self) -> None:
        """Удаляет записи старше ttl и уведомляет об изменениях."""
        now = time.monotonic()
        with self._lock:
            changed = self._purge_expired_locked(now)
        if changed:
            self._notify_change()

    def _purge_expired_locked(self, now: float) -> bool:
        """Удаляет устаревшие записи; вызывать под ``self._lock``."""
        expired = [key for key, host in self._hosts.items() if now - host.last_seen > self._ttl]
        for key in expired:
            del self._hosts[key]
        return bool(expired)

    def _notify_change(self) -> None:
        callback = self._on_change
        if callback is None:
            return
        try:
            callback()
        except Exception:  # noqa: BLE001 - ошибка UI-колбэка не должна ронять поток
            logger.exception("Ошибка в on_change слушателя обнаружения.")

    def _handle_datagram(self, data: bytes, address: tuple[Any, ...]) -> None:
        """Проверяет датаграмму и обновляет запись хоста."""
        if len(data) > _MAX_DATAGRAM:
            return
        try:
            message = decode_message(data)
        except ProtocolError:
            logger.debug("Игнорирую некорректную UDP-датаграмму обнаружения.")
            return
        if message.get("type") != ANNOUNCE_TYPE:
            return
        name = message.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > _ANNOUNCE_NAME_MAX:
            return
        tcp_port = message.get("tcp_port")
        if isinstance(tcp_port, bool) or not isinstance(tcp_port, int) or not 1 <= tcp_port <= 65535:
            return
        players = message.get("players")
        if isinstance(players, bool) or not isinstance(players, int) or players < 0:
            return
        version = message.get("version")
        if not isinstance(version, str):
            return
        max_players_raw = message.get("max_players", 0)
        if isinstance(max_players_raw, bool) or not isinstance(max_players_raw, int) or max_players_raw < 0:
            max_players_raw = 0
        rules_raw = message.get("rules")
        rules: dict[str, Any] = dict(rules_raw) if isinstance(rules_raw, Mapping) else {}
        try:
            ip = str(address[0])
        except (IndexError, TypeError):
            return
        if not ip:
            return
        info = HostInfo(
            name=name,
            ip=ip,
            tcp_port=tcp_port,
            players=players,
            max_players=max_players_raw,
            version=version,
            rules=rules,
            last_seen=time.monotonic(),
        )
        key = (ip, tcp_port)
        with self._lock:
            old = self._hosts.get(key)
            changed = old is None or (
                old.name,
                old.players,
                old.max_players,
                old.version,
                old.rules,
            ) != (info.name, info.players, info.max_players, info.version, info.rules)
            self._hosts[key] = info
        if changed:
            self._notify_change()

    def hosts(self) -> list[HostInfo]:
        """Копия актуальных записей, отсортированная по имени, IP и порту.

        Устаревшие записи (старше ``ttl``) удаляются, о чём уведомляется
        ``on_change``.  Возвращаемые объекты неизменяемы; словарь ``rules``
        копируется.
        """
        now = time.monotonic()
        with self._lock:
            changed = self._purge_expired_locked(now)
            fresh = sorted(self._hosts.values(), key=lambda host: (host.name.lower(), host.ip, host.tcp_port))
            result = [dataclasses.replace(host, rules=dict(host.rules)) for host in fresh]
        if changed:
            self._notify_change()
        return result

    def clear(self) -> None:
        """Забывает все найденные столы (уведомляет ``on_change``, если что-то было)."""
        with self._lock:
            had_hosts = bool(self._hosts)
            self._hosts.clear()
        if had_hosts:
            self._notify_change()

    def stop(self) -> None:
        """Останавливает поток и закрывает сокет (идемпотентно, быстро)."""
        with self._lock:
            stop_event = self._stop_event
            thread = self._thread
            sock = self._sock
            self._stop_event = None
            self._thread = None
            self._sock = None
            self._bound_port = None
        if stop_event is not None:
            stop_event.set()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
            except Exception:  # noqa: BLE001
                logger.debug("Ошибка закрытия UDP-сокета слушателя.", exc_info=True)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
