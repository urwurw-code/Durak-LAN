"""Неизменяемые настройки вариантов правил «Дурака»."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, ClassVar, Mapping

__all__ = ["RuleVariant", "DEFAULT_RULES", "RuleVariantError"]


class RuleVariantError(ValueError):
    """Некорректные настройки варианта правил."""


@dataclass(frozen=True, slots=True)
class RuleVariant:
    """Настройки одного варианта правил.

    Объект неизменяем: для получения изменённой копии используйте
    :meth:`replace` или :func:`dataclasses.replace`.

    Поля:
        transfer_enabled: включает переводной дурак. Перевод разрешён
            только начиная со второго кона и пока на столе нет побитых карт.
        max_throw_in_first_bout: максимум карт на столе в первом кону
            (включая побитые). По умолчанию 5.
        max_throw_in_later_bouts: максимум карт на столе в последующих конах.
            По умолчанию 6.
        trump_swap_enabled: разрешить обмен младшего козыря на козырь из
            колоды до первого хода.
        deck_size: размер колоды — 36 или 52 карты.
    """

    transfer_enabled: bool = False
    max_throw_in_first_bout: int = 5
    max_throw_in_later_bouts: int = 6
    trump_swap_enabled: bool = False
    deck_size: int = 36

    MIN_THROW_LIMIT: ClassVar[int] = 1
    MAX_THROW_LIMIT: ClassVar[int] = 12

    def __post_init__(self) -> None:
        for name in ("transfer_enabled", "trump_swap_enabled"):
            if not isinstance(getattr(self, name), bool):
                raise RuleVariantError(f"Поле {name} должно быть логическим значением.")
        if isinstance(self.deck_size, bool) or not isinstance(self.deck_size, int) or self.deck_size not in (36, 52):
            raise RuleVariantError("deck_size должен быть равен 36 или 52.")
        for name in ("max_throw_in_first_bout", "max_throw_in_later_bouts"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise RuleVariantError(f"Поле {name} должно быть целым числом.")
            if not self.MIN_THROW_LIMIT <= value <= self.MAX_THROW_LIMIT:
                raise RuleVariantError(
                    f"Поле {name} должно быть в диапазоне {self.MIN_THROW_LIMIT}…{self.MAX_THROW_LIMIT}."
                )

    def replace(self, **changes: Any) -> "RuleVariant":
        """Возвращает новую настройку с изменёнными полями."""
        return replace(self, **changes)

    def to_dict(self) -> dict[str, Any]:
        """JSON-совместимое представление."""
        return {
            "transfer_enabled": self.transfer_enabled,
            "max_throw_in_first_bout": self.max_throw_in_first_bout,
            "max_throw_in_later_bouts": self.max_throw_in_later_bouts,
            "trump_swap_enabled": self.trump_swap_enabled,
            "deck_size": self.deck_size,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "RuleVariant":
        """Создаёт настройки из словаря; отсутствующие поля — по умолчанию.

        Неизвестные ключи игнорируются, чтобы старые клиенты могли
        подключаться к более новым серверам. Некорректные значения
        отклоняются с :class:`RuleVariantError`.
        """
        if data is None:
            return cls()
        if not isinstance(data, Mapping):
            raise RuleVariantError("Настройки правил должны быть объектом JSON.")
        known = {
            "transfer_enabled",
            "max_throw_in_first_bout",
            "max_throw_in_later_bouts",
            "trump_swap_enabled",
            "deck_size",
        }
        filtered = {key: data[key] for key in known if key in data}
        try:
            return cls(**filtered)
        except (TypeError, ValueError) as exc:
            raise RuleVariantError(f"Некорректные настройки правил: {exc}") from exc

    @classmethod
    def standard(cls) -> "RuleVariant":
        """Подкидной дурак с настройками по умолчанию."""
        return cls()

    @classmethod
    def transfer(cls, **overrides: Any) -> "RuleVariant":
        """Переводной дурак (остальные настройки можно переопределить)."""
        return cls(transfer_enabled=True, **overrides)

    @property
    def title(self) -> str:
        """Короткое название варианта для интерфейса."""
        parts = ["Переводной" if self.transfer_enabled else "Подкидной"]
        if self.trump_swap_enabled:
            parts.append("обмен козыря")
        return " · ".join(parts)

    def table_limit(self, bout: int) -> int:
        """Максимум карт на столе для кона с номером ``bout`` (с 1)."""
        if bout < 1:
            raise ValueError("Номер кона начинается с 1.")
        if bout == 1:
            return self.max_throw_in_first_bout
        return self.max_throw_in_later_bouts

    def __str__(self) -> str:
        return (
            f"RuleVariant(transfer={self.transfer_enabled}, "
            f"first={self.max_throw_in_first_bout}, "
            f"later={self.max_throw_in_later_bouts}, "
            f"trump_swap={self.trump_swap_enabled}, deck={self.deck_size})"
        )


DEFAULT_RULES = RuleVariant()
