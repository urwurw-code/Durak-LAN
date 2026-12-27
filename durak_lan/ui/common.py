"""Небольшие общие помощники экранов."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import pygame

__all__ = ["Hotspot", "clamp_int"]


@dataclass(slots=True)
class Hotspot:
    """Прямоугольная кликабельная область с действием (для самодельных контролов)."""

    rect: pygame.Rect
    action: str
    data: Any = None
    enabled: bool = True
    tooltip: str | None = None

    def hit(self, pos: tuple[int, int] | Sequence[int]) -> bool:
        return self.enabled and self.rect.collidepoint(pos)


def clamp_int(value: int, low: int, high: int) -> int:
    """Ограничивает целое число диапазоном ``[low, high]``."""
    return max(low, min(high, value))
