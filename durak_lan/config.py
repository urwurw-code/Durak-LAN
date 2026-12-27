"""Общие константы и пользовательские настройки приложения.

Модуль не импортирует Pygame: его используют и сетевой слой, и интерфейс.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .engine.variants import DEFAULT_RULES, RuleVariant

APP_NAME = "Durak LAN"
APP_TITLE = "Дурак LAN"
APP_VERSION = "1.0.0"
PROTOCOL_VERSION = 1

DISCOVERY_PORT = 54321
DEFAULT_TCP_PORT = 54322
TCP_PORT_ATTEMPTS = 9
ANNOUNCE_INTERVAL = 2.5
ANNOUNCE_TYPE = "durak_announce"
DEFAULT_BROADCAST_ADDRESS = "255.255.255.255"

MAX_MESSAGE_BYTES = 64 * 1024
MAX_CHAT_LENGTH = 300
MAX_NAME_LENGTH = 20
MIN_PLAYERS = 2
MAX_PLAYERS = 6
HAND_SIZE = 6

MIN_WINDOW_WIDTH = 1000
MIN_WINDOW_HEIGHT = 700
DEFAULT_WINDOW_WIDTH = 1180
DEFAULT_WINDOW_HEIGHT = 780

DEFAULT_THEME = "night"
SETTINGS_VERSION = 1

_NAME_FORBIDDEN_RE = re.compile(r"[^\w\s\-.]", flags=re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_player_name(raw: Any, default: str = "Игрок") -> str:
    """Нормализует имя игрока для интерфейса и сети.

    Убирает управляющие символы и запрещённые знаки, схлопывает пробелы и
    ограничивает длину. Пустое или нестроковое значение заменяется на
    ``default``. Допускаются буквы (включая кириллицу), цифры, пробел, ``_``,
    ``-`` и точка.
    """
    if not isinstance(raw, str):
        return default
    cleaned = "".join(ch for ch in raw if ch.isprintable())
    cleaned = _NAME_FORBIDDEN_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    cleaned = cleaned[:MAX_NAME_LENGTH].strip()
    return cleaned or default


def unique_player_name(name: str, existing: Iterable[str]) -> str:
    """Подбирает свободное имя, добавляя суффикс `` (2)``, `` (3)`` и т. д."""
    base = normalize_player_name(name)
    taken = set(existing)
    if base not in taken:
        return base
    for number in range(2, 1000):
        suffix = f" ({number})"
        candidate = base[: MAX_NAME_LENGTH - len(suffix)].rstrip() + suffix
        if candidate not in taken:
            return candidate
    return base[: MAX_NAME_LENGTH - 8] + f" ({len(taken) + 1})"


def normalize_room_name(raw: Any, default: str) -> str:
    """Нормализует название стола для UDP-анонса (до 32 символов)."""
    if not isinstance(raw, str):
        return default
    cleaned = "".join(ch for ch in raw if ch.isprintable())
    cleaned = _NAME_FORBIDDEN_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()[:32].strip()
    return cleaned or default


def _valid_port(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if 1024 <= value <= 65535 else default


def _valid_dimension(value: Any, default: int, minimum: int, maximum: int = 3840) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


@dataclass
class AppSettings:
    """Сохраняемые настройки пользователя (``settings.json``)."""

    player_name: str = "Игрок"
    theme: str = DEFAULT_THEME
    tcp_port: int = DEFAULT_TCP_PORT
    discovery_port: int = DISCOVERY_PORT
    last_host: str = "127.0.0.1"
    rules: RuleVariant = field(default_factory=lambda: DEFAULT_RULES)
    bots_count: int = 1
    animations: bool = True
    window_width: int = DEFAULT_WINDOW_WIDTH
    window_height: int = DEFAULT_WINDOW_HEIGHT
    window_x: int | None = None
    window_y: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-совместимое представление настроек."""
        return {
            "version": SETTINGS_VERSION,
            "player_name": self.player_name,
            "theme": self.theme,
            "tcp_port": self.tcp_port,
            "discovery_port": self.discovery_port,
            "last_host": self.last_host,
            "rules": self.rules.to_dict(),
            "bots_count": self.bots_count,
            "animations": self.animations,
            "window_width": self.window_width,
            "window_height": self.window_height,
            "window_x": self.window_x,
            "window_y": self.window_y,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "AppSettings":
        """Читает настройки с валидацией и значениями по умолчанию.

        Повреждённые или отсутствующие поля не приводят к исключению: вместо
        них подставляются безопасные значения. Это позволяет восстановить
        приложение после ручного редактирования файла.
        """
        defaults = cls()
        if not isinstance(data, Mapping):
            return defaults
        try:
            rules = RuleVariant.from_dict(data.get("rules"))
        except Exception:  # noqa: BLE001 - повреждённый файл не должен ронять запуск
            rules = RuleVariant()
        name = normalize_player_name(data.get("player_name"), defaults.player_name)
        theme = data.get("theme")
        if not isinstance(theme, str) or not theme.strip():
            theme = defaults.theme
        last_host = data.get("last_host")
        if not isinstance(last_host, str) or not last_host.strip():
            last_host = defaults.last_host
        bots = data.get("bots_count")
        if isinstance(bots, bool) or not isinstance(bots, int) or not 1 <= bots <= 5:
            bots = defaults.bots_count
        animations = data.get("animations")
        if not isinstance(animations, bool):
            animations = defaults.animations
        width = _valid_dimension(data.get("window_width"), defaults.window_width, MIN_WINDOW_WIDTH)
        height = _valid_dimension(data.get("window_height"), defaults.window_height, MIN_WINDOW_HEIGHT, 2160)
        window_x = data.get("window_x")
        window_y = data.get("window_y")
        if isinstance(window_x, bool) or not isinstance(window_x, int):
            window_x = None
        if isinstance(window_y, bool) or not isinstance(window_y, int):
            window_y = None
        return cls(
            player_name=name,
            theme=theme.strip(),
            tcp_port=_valid_port(data.get("tcp_port"), defaults.tcp_port),
            discovery_port=_valid_port(data.get("discovery_port"), defaults.discovery_port),
            last_host=last_host.strip()[:64],
            rules=rules,
            bots_count=bots,
            animations=animations,
            window_width=width,
            window_height=height,
            window_x=window_x,
            window_y=window_y,
        )
