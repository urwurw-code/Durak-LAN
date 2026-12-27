"""Сетевой слой Durak LAN: протокол, обнаружение, сервер, клиент и хост-сессия.

Пакет не зависит от Pygame.  Для UI предназначены прежде всего
:class:`HostSession` (хозяин стола без TCP-петли) и :class:`DurakClient`
(гость), а также :class:`DiscoveryListener` для автопоиска столов.
"""

from __future__ import annotations

from .client import DurakClient, HostSession
from .discovery import DiscoveryAnnouncer, DiscoveryListener, HostInfo, get_local_ip
from .protocol import (
    MessageReader,
    ProtocolError,
    decode_message,
    encode_message,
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
from .server import ClientConnection, DurakServer

__all__ = [
    "ClientConnection",
    "DiscoveryAnnouncer",
    "DiscoveryListener",
    "DurakClient",
    "DurakServer",
    "HostInfo",
    "HostSession",
    "MessageReader",
    "ProtocolError",
    "decode_message",
    "encode_message",
    "get_local_ip",
    "make_chat",
    "make_error",
    "make_game_over",
    "make_game_state",
    "make_join",
    "make_joined",
    "make_lobby_state",
    "make_player_left",
    "make_room_closed",
    "make_start_game",
    "sanitize_chat",
]
