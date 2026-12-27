"""Виджеты и примитивы отрисовки для интерфейса Durak LAN.

Модуль построен в immediate-mode стиле: кнопки, поля ввода и чат только
рисуются и не подписываются на события. Экран сам хранит список
:class:`Button`, проверяет :meth:`Button.hit` / :func:`button_hover` и
передаёт события в :meth:`TextInput.handle_event` и
:meth:`ChatBox.handle_wheel`.

Модуль не обращается к сети и не использует внешние ассеты. Импорт не
требует инициализированного дисплея или шрифтового модуля — шрифты
загружаются лениво при создании :class:`FontBook`.

Публичный API перечислен в ``__all__``. Краткая карта:

* шрифты и текст: :class:`FontBook`, :func:`draw_text`, :func:`wrap_text`,
  :func:`fit_text`, :func:`format_card_name`, :func:`format_card_short`;
* примитивы: :func:`draw_panel`, :func:`draw_pill`, :func:`draw_progress_bar`;
* кнопки: :class:`Button`, :func:`button_hover`, :func:`draw_tooltip`;
* ввод и прокрутка: :class:`TextInput`, :class:`ScrollState`;
* чат: :class:`ChatBox`, :class:`ChatEntry`;
* карты: :const:`CARD_ASPECT`, :func:`draw_card`,
  :func:`draw_card_slot_outline`;
* утилиты: :func:`clamp`, :func:`lerp`, :func:`ease_out_cubic`.
"""

from __future__ import annotations

import contextlib
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import pygame

from durak_lan.engine.cards import Card, Suit

from .themes import RGB, RGBA, Theme, with_alpha

__all__ = [
    "CARD_ASPECT",
    "Button",
    "ChatBox",
    "ChatEntry",
    "FontBook",
    "ScrollState",
    "TextInput",
    "button_hover",
    "clamp",
    "clear_card_cache",
    "draw_card",
    "draw_card_slot_outline",
    "draw_panel",
    "draw_pill",
    "draw_progress_bar",
    "draw_text",
    "draw_tooltip",
    "ease_out_cubic",
    "fit_text",
    "format_card_name",
    "format_card_short",
    "lerp",
    "wrap_text",
]

#: Отношение ширины карты к её высоте (ширина / высота).
CARD_ASPECT = 0.70

#: Тёмный цвет текста на золотой заливке (кнопка ``gold``). Золото во всех
#: темах достаточно светлое, поэтому один и тот же тёмный оттенок читается.
_ON_GOLD_TEXT: RGB = (32, 24, 12)

#: Допустимые якоря для :func:`draw_text` и :func:`draw_pill`.
_ANCHOR_ALIASES: dict[str, str] = {
    "topleft": "topleft",
    "topright": "topright",
    "midtop": "midtop",
    "topmid": "midtop",
    "midleft": "midleft",
    "center": "center",
    "midright": "midright",
    "midbottom": "midbottom",
    "bottommid": "midbottom",
    "bottomleft": "bottomleft",
    "bottomright": "bottomright",
}


# ---------------------------------------------------------------------------
# Мелкие утилиты и работа с цветом
# ---------------------------------------------------------------------------


def clamp(value: float, low: float, high: float) -> float:
    """Ограничивает число диапазоном ``[low, high]``."""

    if value < low:
        return low
    if value > high:
        return high
    return value


def lerp(first: float, second: float, amount: float) -> float:
    """Линейная интерполяция: ``amount=0`` — ``first``, ``1`` — ``second``."""

    return first + (second - first) * amount


def ease_out_cubic(t: float) -> float:
    """Плавное замедление Cubic ease-out; вход ограничивается диапазоном 0..1."""

    value = clamp(float(t), 0.0, 1.0)
    return 1.0 - (1.0 - value) ** 3


def _mix_color(first: Sequence[int], second: Sequence[int], amount: float) -> RGB:
    """Смешивает два RGB-цвета (альфа-компоненты игнорируются)."""

    t = clamp(float(amount), 0.0, 1.0)
    return (
        round(first[0] + (second[0] - first[0]) * t),
        round(first[1] + (second[1] - first[1]) * t),
        round(first[2] + (second[2] - first[2]) * t),
    )


def _relative_luminance(color: Sequence[int]) -> float:
    """Относительная яркость цвета по WCAG 2.x (0 — чёрный, 1 — белый)."""

    def linear(channel: int) -> float:
        value = channel / 255.0
        if value <= 0.04045:
            return value / 12.92
        return ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(int(channel)) for channel in tuple(color)[:3])
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: Sequence[int], second: Sequence[int]) -> float:
    """Коэффициент контрастности двух цветов по WCAG (от 1 до 21)."""

    lighter = max(_relative_luminance(first), _relative_luminance(second))
    darker = min(_relative_luminance(first), _relative_luminance(second))
    return (lighter + 0.05) / (darker + 0.05)


def _normalize_color(color: Any) -> tuple[int, ...]:
    """Приводит цвет к кортежу int (RGB или RGBA); понимает имена pygame."""

    if isinstance(color, str):
        parsed = pygame.Color(color)
        return (parsed.r, parsed.g, parsed.b)
    try:
        channels = tuple(int(channel) for channel in tuple(color))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Некорректный цвет: {color!r}.") from exc
    if len(channels) not in (3, 4):
        raise ValueError("Цвет должен содержать три (RGB) или четыре (RGBA) компоненты.")
    return channels


def _resolve_color(color: Any, default: Sequence[int]) -> tuple[int, ...]:
    """Возвращает нормализованный цвет или ``default``, если цвет не задан."""

    if color is None:
        return tuple(int(channel) for channel in default)
    return _normalize_color(color)


def _paint_rounded(
    surface: pygame.Surface,
    color: Any,
    rect: pygame.Rect | Sequence[int],
    *,
    radius: int = 0,
    width: int = 0,
) -> None:
    """Рисует скруглённый прямоугольник с корректным смешиванием альфа-канала.

    ``pygame.draw`` не смешивает полупрозрачный цвет с уже нарисованным
    пикселем (на обычной поверхности он становится непрозрачным, на
    SRCALPHA — заменяет альфу). Поэтому цвет с альфой меньше 255 рисуется
    на временном слое SRCALPHA и переносится ``blit``; непрозрачные цвета
    рисуются напрямую. ``width=0`` — заливка, ``width>0`` — рамка.
    """

    box = pygame.Rect(rect)
    if box.w <= 0 or box.h <= 0:
        return
    channels = _normalize_color(color)
    if len(channels) == 3:
        channels = (*channels, 255)
    red, green, blue, alpha = channels
    corner = max(0, min(int(radius), box.w // 2, box.h // 2))
    line_width = max(0, int(width))
    if alpha >= 255:
        pygame.draw.rect(surface, (red, green, blue), box, width=line_width, border_radius=corner)
        return
    if alpha <= 0:
        return
    layer = pygame.Surface((box.w, box.h), pygame.SRCALPHA)
    pygame.draw.rect(
        layer,
        (red, green, blue, alpha),
        (0, 0, box.w, box.h),
        width=line_width,
        border_radius=corner,
    )
    surface.blit(layer, box.topleft)


def _position_rect(rect: pygame.Rect, pos: Sequence[float], anchor: str) -> pygame.Rect:
    """Возвращает копию ``rect``, привязанную к точке ``pos`` заданным якорем."""

    attribute = _ANCHOR_ALIASES.get(anchor)
    if attribute is None:
        raise ValueError(f"Неизвестный якорь {anchor!r}; доступны: {', '.join(sorted(_ANCHOR_ALIASES))}.")
    result = rect.copy()
    try:
        x, y = round(pos[0]), round(pos[1])
    except (TypeError, ValueError, IndexError) as exc:
        raise ValueError("Позиция должна быть парой чисел (x, y).") from exc
    setattr(result, attribute, (x, y))
    return result


def _lru_put(cache: OrderedDict, key: Any, value: Any, limit: int) -> Any:
    """Кладёт значение в LRU-кэш и вытесняет самые старые записи."""

    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > limit:
        cache.popitem(last=False)
    return value


# ---------------------------------------------------------------------------
# Шрифты и текст
# ---------------------------------------------------------------------------

#: Основные шрифты в порядке предпочтения (все с кириллицей).
_MAIN_FONT_NAMES: tuple[str, ...] = (
    "Segoe UI",
    "Arial",
    "DejaVu Sans",
    "Liberation Sans",
    "Noto Sans",
    "Tahoma",
    "Verdana",
)

#: Шрифты для символов мастей в порядке предпочтения.
_SYMBOL_FONT_NAMES: tuple[str, ...] = (
    "Segoe UI Symbol",
    "DejaVu Sans",
    "Arial Unicode MS",
)

_SUIT_CHARS = "♠♣♦♥"
_RENDER_CACHE_LIMIT = 1024


class FontBook:
    """Подбор системных шрифтов с кириллицей и кэш отрендеренного текста.

    При создании ищет доступные шрифты через :func:`pygame.font.match_font`
    (Segoe UI, Arial, DejaVu Sans, Liberation Sans, Noto Sans, затем
    Tahoma/Verdana) и отдельный шрифт для символов мастей (Segoe UI Symbol,
    DejaVu Sans, Arial Unicode MS, затем основной). Если ничего не найдено,
    используется встроенный ``pygame.font.Font(None, size)``.

    Если у основного шрифта нет какого-то глифа (например, масти в подписи
    «Туз ♠»), текст автоматически собирается из нескольких шрифтов
    посимвольно; отсутствующий во всех шрифтах символ рисуется основным
    шрифтом (возможен «тофу»), но ошибки не возникает.
    """

    def __init__(self) -> None:
        """Инициализирует шрифтовой модуль и выбирает доступные гарнитуры."""

        try:
            pygame.font.init()
        except pygame.error:
            # Font(None, ...) ниже всё равно попытается загрузить встроенный шрифт.
            pass
        self._main_paths: tuple[str, ...] = self._collect_paths(_MAIN_FONT_NAMES, bold=False)
        bold_candidates = self._collect_paths(_MAIN_FONT_NAMES, bold=True)
        self._regular_path: str | None = self._main_paths[0] if self._main_paths else None
        self._bold_path: str | None = bold_candidates[0] if bold_candidates else None
        self._bold_is_fake = (
            self._bold_path is None
            or self._regular_path is None
            or self._bold_path.lower() == self._regular_path.lower()
        )

        symbol_paths = self._collect_paths(_SYMBOL_FONT_NAMES, bold=False)
        self._symbol_paths: tuple[str, ...] = symbol_paths
        self._symbol_path: str | None = None
        for path in symbol_paths:
            probe = self._load_font(path, 24, bold=False, fake_bold=False)
            if self._covers(probe, _SUIT_CHARS):
                self._symbol_path = path
                break
        if self._symbol_path is None:
            self._symbol_path = symbol_paths[0] if symbol_paths else self._regular_path

        self._alt_paths: tuple[str, ...] = tuple(
            dict.fromkeys(path for path in (*self._main_paths, *self._symbol_paths, self._regular_path) if path)
        )
        self._font_cache: dict[tuple[int, bool, bool], pygame.font.Font] = {}
        self._fallback_cache: dict[tuple[int, bool, bool], tuple[pygame.font.Font, ...]] = {}
        self._render_cache: OrderedDict[tuple[Any, ...], pygame.Surface] = OrderedDict()

    @staticmethod
    def _collect_paths(names: Sequence[str], *, bold: bool) -> tuple[str, ...]:
        """Собирает уникальные существующие пути шрифтов для списка имён."""

        paths: list[str] = []
        seen: set[str] = set()
        for name in names:
            try:
                path = pygame.font.match_font(name, bold=bold)
            except (pygame.error, OSError, TypeError):
                path = None
            if not path:
                continue
            lowered = path.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            paths.append(path)
        return tuple(paths)

    @staticmethod
    def _load_font(path: str | None, size: int, *, bold: bool, fake_bold: bool) -> pygame.font.Font:
        """Загружает шрифт из файла; при ошибке откатывается на встроенный."""

        font: pygame.font.Font | None = None
        if path:
            try:
                font = pygame.font.Font(path, size)
            except (OSError, pygame.error):
                font = None
        if font is None:
            font = pygame.font.Font(None, size)
            fake_bold = bold
        if fake_bold:
            font.set_bold(True)
        return font

    @staticmethod
    def _covers(font: pygame.font.Font, text: str) -> bool:
        """Есть ли в шрифте глифы для всех символов строки."""

        if not text:
            return True
        try:
            metrics = font.metrics(text)
        except (pygame.error, UnicodeError):
            return False
        return all(metric is not None for metric in metrics)

    def _make_primary(self, size: int, bold: bool, symbols: bool) -> pygame.font.Font:
        """Создаёт основной шрифт для комбинации размера/начертания."""

        if symbols:
            path = self._symbol_path
            return self._load_font(path, size, bold=bold, fake_bold=bold)
        if bold and self._bold_path is not None and not self._bold_is_fake:
            return self._load_font(self._bold_path, size, bold=True, fake_bold=False)
        return self._load_font(self._regular_path, size, bold=bold, fake_bold=bold)

    def get(self, size: int, bold: bool = False, symbols: bool = False) -> pygame.font.Font:
        """Возвращает (кэшированный) шрифт заданного размера и начертания.

        :param size: размер шрифта в пикселях (минимум 1).
        :param bold: полужирное начертание (при отсутствии файла — синтетическое).
        :param symbols: использовать шрифт для символов мастей.
        """

        pixel_size = max(1, int(size))
        key = (pixel_size, bool(bold), bool(symbols))
        font = self._font_cache.get(key)
        if font is None:
            font = self._make_primary(pixel_size, bool(bold), bool(symbols))
            self._font_cache[key] = font
        return font

    def _fallback_fonts(self, size: int, bold: bool, symbols: bool) -> tuple[pygame.font.Font, ...]:
        """Основной шрифт и запасные шрифты для посимвольной подстановки."""

        key = (max(1, int(size)), bool(bold), bool(symbols))
        fonts = self._fallback_cache.get(key)
        if fonts is not None:
            return fonts
        primary = self.get(*key)
        result: list[pygame.font.Font] = [primary]
        primary_path = (
            self._symbol_path
            if symbols
            else (self._bold_path if bold and not self._bold_is_fake else self._regular_path)
        ) or ""
        ordered_paths: list[str] = []
        if symbols:
            ordered_paths.extend(self._symbol_paths)
            ordered_paths.extend(self._main_paths)
        else:
            ordered_paths.extend(self._main_paths)
            ordered_paths.extend(self._symbol_paths)
        seen = {primary_path.lower()}
        for path in ordered_paths:
            lowered = path.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            result.append(self._load_font(path, key[0], bold=bold, fake_bold=bold))
        fonts = tuple(result)
        self._fallback_cache[key] = fonts
        return fonts

    def _text_runs(self, text: str, size: int, bold: bool, symbols: bool) -> list[tuple[pygame.font.Font, str]]:
        """Разбивает строку на группы символов, рисуемые одним шрифтом."""

        fonts = self._fallback_fonts(size, bold, symbols)
        runs: list[tuple[pygame.font.Font, str]] = []
        for character in text:
            chosen = fonts[0]
            for candidate in fonts:
                if self._covers(candidate, character):
                    chosen = candidate
                    break
            if runs and runs[-1][0] is chosen:
                runs[-1] = (chosen, runs[-1][1] + character)
            else:
                runs.append((chosen, character))
        return runs

    def render(
        self,
        text: str,
        size: int,
        color: Any,
        bold: bool = False,
        symbols: bool = False,
    ) -> pygame.Surface:
        """Рисует строку и возвращает поверхность (кэшируется, не изменяйте её).

        Цвет нормализуется в кортеж RGB; принимаются кортежи, списки,
        ``pygame.Color`` и имена цветов. Результат кэшируется по
        ``(текст, размер, цвет, bold, symbols)``; кэш ограничен 1024 записями.
        """

        key_text = str(text)
        pixel_size = max(1, int(size))
        rgb = tuple(int(channel) for channel in _normalize_color(color)[:3])
        key = (key_text, pixel_size, rgb, bool(bold), bool(symbols))
        cached = self._render_cache.get(key)
        if cached is not None:
            self._render_cache.move_to_end(key)
            return cached

        primary = self.get(pixel_size, bool(bold), bool(symbols))
        if self._covers(primary, key_text):
            rendered = primary.render(key_text, True, rgb)
        else:
            runs = self._text_runs(key_text, pixel_size, bool(bold), bool(symbols))
            ascent = max(font.get_ascent() for font, _ in runs) if runs else primary.get_ascent()
            descent = max(font.get_descent() for font, _ in runs) if runs else primary.get_descent()
            parts = [(font.render(run, True, rgb), font) for font, run in runs]
            width = max(1, sum(part.get_width() for part, _ in parts))
            height = max(1, ascent + descent)
            rendered = pygame.Surface((width, height), pygame.SRCALPHA)
            x = 0
            for part, font in parts:
                rendered.blit(part, (x, ascent - font.get_ascent()))
                x += part.get_width()
        return _lru_put(self._render_cache, key, rendered, _RENDER_CACHE_LIMIT)

    def measure(
        self,
        text: str,
        size: int,
        bold: bool = False,
        symbols: bool = False,
    ) -> tuple[int, int]:
        """Возвращает ширину и высоту строки в пикселях (без отрисовки)."""

        pixel_size = max(1, int(size))
        primary = self.get(pixel_size, bool(bold), bool(symbols))
        if self._covers(primary, text):
            width, height = primary.size(text)
            return int(width), int(height)
        runs = self._text_runs(text, pixel_size, bool(bold), bool(symbols))
        if not runs:
            return 0, primary.get_height()
        width = sum(font.size(run)[0] for font, run in runs)
        height = max(font.get_ascent() for font, _ in runs) + max(font.get_descent() for font, _ in runs)
        return int(width), int(height)


def draw_text(
    surface: pygame.Surface,
    fonts: FontBook,
    text: str,
    pos: Sequence[float],
    size: int,
    color: Any,
    *,
    bold: bool = False,
    anchor: str = "topleft",
    symbols: bool = False,
) -> pygame.Rect:
    """Рисует строку и возвращает прямоугольник, в котором она оказалась.

    Поддерживаемые якоря: ``topleft``, ``midtop``, ``center``, ``midleft``,
    ``midright``, ``bottomleft``, ``bottomright``, ``bottommid`` (а также
    ``topright``, ``midbottom``). ``pos`` — точка привязки ``(x, y)``.
    """

    rendered = fonts.render(text, size, color, bold, symbols)
    rect = _position_rect(rendered.get_rect(), pos, anchor)
    surface.blit(rendered, rect)
    return rect


def wrap_text(
    text: str,
    fonts: FontBook,
    size: int,
    max_width: int,
    bold: bool = False,
) -> list[str]:
    """Переносит текст по словам под ширину ``max_width``.

    Длинные слова (шире строки) разбиваются по символам. Явные переводы
    строк сохраняются, пустые абзацы дают пустую строку. Пустой текст
    возвращает ``[]``. Гарантируется прогресс: даже если один символ шире
    ``max_width``, он попадёт в отдельную строку.
    """

    if not text:
        return []
    width = max(1, int(max_width))

    def text_width(value: str) -> int:
        return fonts.measure(value, size, bold)[0]

    lines: list[str] = []
    normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
    for paragraph in normalized.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if text_width(candidate) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if text_width(word) <= width:
                current = word
                continue
            chunk = ""
            for character in word:
                if chunk and text_width(chunk + character) > width:
                    lines.append(chunk)
                    chunk = character
                else:
                    chunk += character
            current = chunk
        if current:
            lines.append(current)
    return lines


def fit_text(
    fonts: FontBook,
    text: str,
    size: int,
    max_width: int,
    bold: bool = False,
) -> str:
    """Обрезает строку до ``max_width``, добавляя «…», если она не влезает.

    Если не влезает даже одно многоточие, возвращается пустая строка, чтобы
    результат всегда помещался в отведённую ширину.
    """

    if not text:
        return ""
    if fonts.measure(text, size, bold)[0] <= max_width:
        return text
    ellipsis = "…"
    if fonts.measure(ellipsis, size, bold)[0] > max_width:
        return ""
    low, high = 0, len(text)
    best = ellipsis
    while low <= high:
        middle = (low + high) // 2
        candidate = text[:middle].rstrip() + ellipsis
        if fonts.measure(candidate, size, bold)[0] <= max_width:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


# ---------------------------------------------------------------------------
# Карта -> русские подписи
# ---------------------------------------------------------------------------

_RANK_SHORT_RU: dict[int, str] = {
    11: "В",
    12: "Д",
    13: "К",
    14: "Т",
}

_RANK_NAME_RU: dict[int, str] = {
    2: "Двойка",
    3: "Тройка",
    4: "Четвёрка",
    5: "Пятёрка",
    11: "Валет",
    12: "Дама",
    13: "Король",
    14: "Туз",
}


@dataclass(frozen=True, slots=True)
class _CardInfo:
    """Нормализованное представление карты: достоинство 2..14 и масть."""

    rank: int
    suit: Suit


def _parse_card(card: Card | str | Any) -> _CardInfo:
    """Приводит ``Card``, строковый код или совместимый объект к ``_CardInfo``.

    :raises ValueError: если карта не распознана.
    """

    if isinstance(card, Card):
        return _CardInfo(card.rank, card.suit)
    if isinstance(card, str):
        try:
            parsed = Card.from_code(card)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Некорректный код карты: {card!r}.") from exc
        return _CardInfo(parsed.rank, parsed.suit)
    rank = getattr(card, "rank", None)
    suit = getattr(card, "suit", None)
    if rank is not None and suit is not None:
        try:
            parsed = Card(rank=int(rank), suit=suit)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Некорректная карта: {card!r}.") from exc
        return _CardInfo(parsed.rank, parsed.suit)
    raise ValueError(f"Не удалось распознать карту: {card!r}.")


def _rank_short(rank: int) -> str:
    """Короткое русское обозначение достоинства: 6..10, В, Д, К, Т."""

    return _RANK_SHORT_RU.get(rank, str(rank))


def _rank_name(rank: int) -> str:
    """Именительное название достоинства: «Туз», «Дама», «10»."""

    return _RANK_NAME_RU.get(rank, str(rank))


def format_card_name(card: Card | str) -> str:
    """Полное имя карты: ``"Туз ♠"``, ``"10 ♥"``, ``"Дама ♦"``, ``"Двойка ♣"``.

    Принимает :class:`Card` или строковый код (``"AS"``, ``"10H"``, ``"TH"``).
    :raises ValueError: если карта не распознана.
    """

    info = _parse_card(card)
    return f"{_rank_name(info.rank)} {info.suit.symbol}"


def format_card_short(card: Card | str) -> str:
    """Короткая подпись карты: ``"Т♠"``, ``"10♥"``, ``"В♣"``, ``"Д♦"``, ``"К♥"``.

    Принимает :class:`Card` или строковый код. :raises ValueError: если
    карта не распознана.
    """

    info = _parse_card(card)
    return f"{_rank_short(info.rank)}{info.suit.symbol}"


# ---------------------------------------------------------------------------
# Тени и базовые примитивы
# ---------------------------------------------------------------------------

_SHADOW_CACHE: OrderedDict[tuple[Any, ...], pygame.Surface] = OrderedDict()
_SHADOW_CACHE_LIMIT = 160
_SHADOW_DOWNSCALE = 3


def _shadow_surface(
    width: int,
    height: int,
    radius: int,
    color: RGB,
    max_alpha: int,
    spread: int,
    offset_y: int,
) -> pygame.Surface:
    """Строит мягкую тень: рисует малое пятно и растягивает с размытием."""

    key = (width, height, radius, tuple(color), max_alpha, spread, offset_y)
    cached = _SHADOW_CACHE.get(key)
    if cached is not None:
        _SHADOW_CACHE.move_to_end(key)
        return cached
    outer_width = width + 2 * spread
    outer_height = height + 2 * spread
    factor = _SHADOW_DOWNSCALE
    small_width = max(4, (outer_width + factor - 1) // factor)
    small_height = max(4, (outer_height + factor - 1) // factor)
    small = pygame.Surface((small_width, small_height), pygame.SRCALPHA)
    small_rect = pygame.Rect(
        round(spread / factor),
        round((spread + offset_y) / factor),
        max(1, round(width / factor)),
        max(1, round(height / factor)),
    )
    small_rect.right = min(small_width, small_rect.right)
    small_rect.bottom = min(small_height, small_rect.bottom)
    if small_rect.w > 0 and small_rect.h > 0:
        pygame.draw.rect(
            small,
            (*color, max(0, min(255, int(max_alpha)))),
            small_rect,
            border_radius=max(1, round(radius / factor)),
        )
    result = pygame.transform.smoothscale(small, (outer_width, outer_height))
    return _lru_put(_SHADOW_CACHE, key, result, _SHADOW_CACHE_LIMIT)


def _blit_shadow(
    surface: pygame.Surface,
    rect: pygame.Rect,
    radius: int,
    theme: Theme,
    *,
    strength: float = 1.0,
    spread: int = 10,
    offset_y: int = 4,
) -> None:
    """Рисует мягкую тень под прямоугольником ``rect`` (кэшируется)."""

    if rect.w <= 0 or rect.h <= 0:
        return
    base_alpha = 92 if theme.is_dark else 58
    max_alpha = max(0, min(220, round(base_alpha * strength)))
    if max_alpha <= 0:
        return
    shadow = _shadow_surface(rect.w, rect.h, max(0, radius), theme.shadow, max_alpha, max(1, spread), offset_y)
    surface.blit(shadow, (rect.x - spread, rect.y - spread))


def draw_panel(
    surface: pygame.Surface,
    rect: pygame.Rect | Sequence[int],
    theme: Theme,
    *,
    radius: int = 18,
    fill: Any = None,
    border: Any = None,
    border_width: int = 1,
    shadow: bool = True,
) -> None:
    """Рисует скруглённую панель с мягкой тенью, заливкой и рамкой.

    :param rect: ``pygame.Rect`` или кортеж ``(x, y, w, h)``.
    :param radius: радиус скругления (автоматически ограничивается половиной
        меньшей стороны).
    :param fill: цвет заливки (RGB/RGBA или имя); по умолчанию ``theme.panel``.
    :param border: цвет рамки; по умолчанию ``theme.panel_border``. Чтобы
        убрать рамку, передайте ``border_width=0``.
    :param shadow: рисовать ли мягкую тень (кэшируется по размеру).
    """

    box = pygame.Rect(rect)
    if box.w <= 0 or box.h <= 0:
        return
    cr = max(0, min(int(radius), box.w // 2, box.h // 2))
    fill_color = _resolve_color(fill, theme.panel)
    line_color = _resolve_color(border, theme.panel_border) if border_width > 0 else None
    if shadow:
        _blit_shadow(surface, box, cr, theme, strength=1.0, spread=10, offset_y=4)
    _paint_rounded(surface, fill_color, box, radius=cr)
    if line_color is not None and border_width > 0:
        width = max(1, min(int(border_width), max(1, min(box.w, box.h) // 2)))
        _paint_rounded(surface, line_color, box, radius=cr, width=width)


def draw_pill(
    surface: pygame.Surface,
    fonts: FontBook,
    text: str,
    pos: Sequence[float],
    theme: Theme,
    *,
    fg: Any = None,
    bg: Any = None,
    border: Any = None,
    size: int = 13,
    pad_x: int = 10,
    pad_y: int = 5,
    anchor: str = "topleft",
    bold: bool = False,
) -> pygame.Rect:
    """Рисует компактный «чип» с текстом и возвращает его прямоугольник.

    Цвета по умолчанию: текст ``theme.text``, фон ``theme.chip_bg``, рамка
    ``theme.chip_border``. Чтобы отключить рамку, передайте ``border=False``.
    ``anchor`` — один из якорей :func:`draw_text`, ``pos`` — точка привязки.
    """

    text_width, text_height = fonts.measure(text, size, bold)
    px = max(0, int(pad_x))
    py = max(0, int(pad_y))
    box = pygame.Rect(0, 0, int(text_width) + 2 * px, int(text_height) + 2 * py)
    box = _position_rect(box, pos, anchor)
    radius = box.h // 2
    fill_color = _resolve_color(bg, theme.chip_bg)
    _paint_rounded(surface, fill_color, box, radius=radius)
    if border is not False:
        line_color = _resolve_color(border, theme.chip_border)
        _paint_rounded(surface, line_color, box, radius=radius, width=1)
    draw_text(
        surface,
        fonts,
        text,
        box.center,
        size,
        _resolve_color(fg, theme.text),
        bold=bold,
        anchor="center",
    )
    return box


def draw_progress_bar(
    surface: pygame.Surface,
    rect: pygame.Rect | Sequence[int],
    fraction: float,
    theme: Theme,
    *,
    fill: Any = None,
    bg: Any = None,
    radius: int | None = None,
) -> None:
    """Рисует горизонтальную полосу прогресса ``fraction`` (0..1).

    Цвета по умолчанию: дорожка ``theme.panel_alt``, заполнение ``theme.accent``.
    Дробь вне диапазона или нечисловое значение безопасно ограничивается.
    """

    box = pygame.Rect(rect)
    if box.w <= 0 or box.h <= 0:
        return
    try:
        amount = float(fraction)
    except (TypeError, ValueError):
        amount = 0.0
    if not math.isfinite(amount):
        amount = 0.0
    amount = clamp(amount, 0.0, 1.0)
    cr = box.h // 2 if radius is None else int(radius)
    cr = max(0, min(cr, box.h // 2, box.w // 2))
    _paint_rounded(surface, _resolve_color(bg, theme.panel_alt), box, radius=cr)
    filled_width = round(box.w * amount)
    if filled_width > 0:
        filled = pygame.Rect(box.x, box.y, filled_width, box.h)
        inner_radius = min(cr, filled.width // 2, filled.height // 2)
        _paint_rounded(surface, _resolve_color(fill, theme.accent), filled, radius=inner_radius)


# ---------------------------------------------------------------------------
# Векторные иконки (без внешних ассетов)
# ---------------------------------------------------------------------------

_ICON_CACHE: OrderedDict[tuple[str, int], pygame.Surface] = OrderedDict()
_ICON_CACHE_LIMIT = 160
_ICON_SUPERSAMPLE = 3
#: Зарезервированная белая маска; тонируется умножением на цвет.
_WHITE: RGBA = (255, 255, 255, 255)

_IconDrawer = Callable[[pygame.Surface, RGBA, int], None]


def _pt(n: float, fx: float, fy: float) -> tuple[int, int]:
    """Точка в долях от размера иконки ``n``."""

    return round(n * fx), round(n * fy)


def _stroke(
    surface: pygame.Surface,
    color: RGBA,
    points: Sequence[tuple[float, float]],
    width: float,
) -> None:
    """Ломаная с круглыми концами и стыками (координаты уже в пикселях)."""

    line_width = max(1, round(width))
    if len(points) > 1:
        pygame.draw.lines(surface, color, False, points, line_width)
    radius = max(1, line_width // 2)
    for x, y in points:
        pygame.draw.circle(surface, color, (round(x), round(y)), radius)


def _icon_play(surface: pygame.Surface, color: RGBA, n: int) -> None:
    pygame.draw.polygon(surface, color, [_pt(n, 0.30, 0.18), _pt(n, 0.82, 0.50), _pt(n, 0.30, 0.82)])


def _icon_plus(surface: pygame.Surface, color: RGBA, n: int) -> None:
    thickness = max(2, round(n * 0.14))
    half = round(n * 0.28)
    center = n // 2
    pygame.draw.rect(
        surface,
        color,
        (center - half, center - thickness // 2, 2 * half, thickness),
        border_radius=thickness // 2,
    )
    pygame.draw.rect(
        surface,
        color,
        (center - thickness // 2, center - half, thickness, 2 * half),
        border_radius=thickness // 2,
    )


def _icon_minus(surface: pygame.Surface, color: RGBA, n: int) -> None:
    thickness = max(2, round(n * 0.14))
    half = round(n * 0.28)
    center = n // 2
    pygame.draw.rect(
        surface,
        color,
        (center - half, center - thickness // 2, 2 * half, thickness),
        border_radius=thickness // 2,
    )


def _icon_chat(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.095))
    bubble = pygame.Rect(*_pt(n, 0.13, 0.17), *_pt(n, 0.74, 0.52))
    pygame.draw.rect(surface, color, bubble, width=line_width, border_radius=int(n * 0.14))
    pygame.draw.polygon(surface, color, [_pt(n, 0.29, 0.66), _pt(n, 0.29, 0.88), _pt(n, 0.51, 0.69)])
    for fx in (0.35, 0.50, 0.65):
        pygame.draw.circle(surface, color, _pt(n, fx, 0.43), max(1, round(n * 0.043)))


def _icon_save(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.095))
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.14), round(n * 0.14), round(n * 0.72), round(n * 0.72)),
        width=line_width,
        border_radius=int(n * 0.08),
    )
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.35), round(n * 0.16), round(n * 0.30), round(n * 0.18)),
        border_radius=int(n * 0.02),
    )
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.31), round(n * 0.52), round(n * 0.38), round(n * 0.26)),
        width=max(1, round(line_width * 0.8)),
        border_radius=int(n * 0.025),
    )


def _icon_exit(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.10))
    _stroke(
        surface,
        color,
        [_pt(n, 0.38, 0.19), _pt(n, 0.20, 0.19), _pt(n, 0.20, 0.81), _pt(n, 0.38, 0.81)],
        line_width,
    )
    _stroke(surface, color, [_pt(n, 0.38, 0.50), _pt(n, 0.83, 0.50)], line_width)
    pygame.draw.polygon(surface, color, [_pt(n, 0.88, 0.50), _pt(n, 0.64, 0.31), _pt(n, 0.64, 0.69)])


def _icon_check(surface: pygame.Surface, color: RGBA, n: int) -> None:
    _stroke(
        surface,
        color,
        [_pt(n, 0.17, 0.53), _pt(n, 0.40, 0.76), _pt(n, 0.84, 0.25)],
        n * 0.14,
    )


def _icon_close(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.12))
    _stroke(surface, color, [_pt(n, 0.22, 0.22), _pt(n, 0.78, 0.78)], line_width)
    _stroke(surface, color, [_pt(n, 0.78, 0.22), _pt(n, 0.22, 0.78)], line_width)


def _icon_settings(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.085))
    center = _pt(n, 0.5, 0.5)
    for index in range(8):
        angle = index * math.pi / 4.0
        unit = (math.cos(angle), math.sin(angle))
        start = (center[0] + unit[0] * n * 0.30, center[1] + unit[1] * n * 0.30)
        end = (center[0] + unit[0] * n * 0.43, center[1] + unit[1] * n * 0.43)
        _stroke(surface, color, [start, end], n * 0.13)
    pygame.draw.circle(surface, color, center, round(n * 0.29), line_width)
    pygame.draw.circle(surface, color, center, max(1, round(n * 0.085)))


def _icon_copy(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.09))
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.18), round(n * 0.14), round(n * 0.48), round(n * 0.56)),
        width=line_width,
        border_radius=int(n * 0.07),
    )
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.35), round(n * 0.31), round(n * 0.48), round(n * 0.56)),
        width=line_width,
        border_radius=int(n * 0.07),
    )


def _icon_send(surface: pygame.Surface, color: RGBA, n: int) -> None:
    pygame.draw.polygon(
        surface,
        color,
        [
            _pt(n, 0.11, 0.47),
            _pt(n, 0.89, 0.15),
            _pt(n, 0.63, 0.87),
            _pt(n, 0.47, 0.57),
        ],
    )


def _icon_user(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.10))
    pygame.draw.circle(surface, color, _pt(n, 0.5, 0.31), round(n * 0.16))
    arc_rect = pygame.Rect(round(n * 0.18), round(n * 0.50), round(n * 0.64), round(n * 0.58))
    pygame.draw.arc(surface, color, arc_rect, 0.0, math.pi, line_width)


def _icon_users(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.085))
    pygame.draw.circle(surface, color, _pt(n, 0.36, 0.33), round(n * 0.125))
    pygame.draw.arc(
        surface,
        color,
        pygame.Rect(round(n * 0.08), round(n * 0.50), round(n * 0.56), round(n * 0.48)),
        0.0,
        math.pi,
        line_width,
    )
    pygame.draw.circle(surface, color, _pt(n, 0.70, 0.37), round(n * 0.10))
    pygame.draw.arc(
        surface,
        color,
        pygame.Rect(round(n * 0.50), round(n * 0.52), round(n * 0.44), round(n * 0.42)),
        0.0,
        math.pi,
        line_width,
    )


def _speaker_polygon(color: RGBA, n: int) -> list[tuple[int, int]]:
    return [
        _pt(n, 0.12, 0.40),
        _pt(n, 0.29, 0.40),
        _pt(n, 0.48, 0.23),
        _pt(n, 0.48, 0.77),
        _pt(n, 0.29, 0.60),
        _pt(n, 0.12, 0.60),
    ]


def _icon_volume(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.085))
    pygame.draw.polygon(surface, color, _speaker_polygon(color, n))
    pygame.draw.arc(
        surface,
        color,
        pygame.Rect(round(n * 0.36), round(n * 0.34), round(n * 0.30), round(n * 0.32)),
        -0.95,
        0.95,
        line_width,
    )
    pygame.draw.arc(
        surface,
        color,
        pygame.Rect(round(n * 0.38), round(n * 0.22), round(n * 0.48), round(n * 0.56)),
        -0.95,
        0.95,
        line_width,
    )


def _icon_mute(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.10))
    pygame.draw.polygon(surface, color, _speaker_polygon(color, n))
    _stroke(surface, color, [_pt(n, 0.64, 0.36), _pt(n, 0.88, 0.64)], line_width)
    _stroke(surface, color, [_pt(n, 0.88, 0.36), _pt(n, 0.64, 0.64)], line_width)


def _icon_info(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.09))
    pygame.draw.circle(surface, color, _pt(n, 0.5, 0.5), round(n * 0.38), line_width)
    pygame.draw.circle(surface, color, _pt(n, 0.5, 0.31), max(1, round(n * 0.055)))
    _stroke(surface, color, [_pt(n, 0.5, 0.44), _pt(n, 0.5, 0.70)], line_width)


def _icon_warning(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.09))
    pygame.draw.polygon(surface, color, [_pt(n, 0.5, 0.13), _pt(n, 0.91, 0.85), _pt(n, 0.09, 0.85)], line_width)
    _stroke(surface, color, [_pt(n, 0.5, 0.37), _pt(n, 0.5, 0.60)], line_width * 1.1)
    pygame.draw.circle(surface, color, _pt(n, 0.5, 0.72), max(1, round(n * 0.052)))


def _icon_star(surface: pygame.Surface, color: RGBA, n: int) -> None:
    outer = n * 0.42
    inner = n * 0.18
    center = n * 0.5
    points: list[tuple[int, int]] = []
    for index in range(10):
        radius = outer if index % 2 == 0 else inner
        angle = -math.pi / 2.0 + index * math.pi / 5.0
        points.append((round(center + math.cos(angle) * radius), round(center + math.sin(angle) * radius)))
    pygame.draw.polygon(surface, color, points)


def _icon_crown(surface: pygame.Surface, color: RGBA, n: int) -> None:
    pygame.draw.polygon(
        surface,
        color,
        [
            _pt(n, 0.13, 0.74),
            _pt(n, 0.09, 0.30),
            _pt(n, 0.32, 0.51),
            _pt(n, 0.5, 0.18),
            _pt(n, 0.68, 0.51),
            _pt(n, 0.91, 0.30),
            _pt(n, 0.87, 0.74),
        ],
    )
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.15), round(n * 0.78), round(n * 0.70), round(n * 0.09)),
        border_radius=int(n * 0.04),
    )


def _icon_edit(surface: pygame.Surface, color: RGBA, n: int) -> None:
    _stroke(surface, color, [_pt(n, 0.30, 0.70), _pt(n, 0.73, 0.27)], n * 0.17)
    pygame.draw.polygon(surface, color, [_pt(n, 0.13, 0.87), _pt(n, 0.18, 0.65), _pt(n, 0.35, 0.82)])


def _icon_trash(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.09))
    _stroke(surface, color, [_pt(n, 0.15, 0.28), _pt(n, 0.85, 0.28)], line_width)
    _stroke(
        surface,
        color,
        [_pt(n, 0.38, 0.28), _pt(n, 0.38, 0.15), _pt(n, 0.62, 0.15), _pt(n, 0.62, 0.28)],
        line_width,
    )
    pygame.draw.rect(
        surface,
        color,
        (round(n * 0.24), round(n * 0.35), round(n * 0.52), round(n * 0.52)),
        width=line_width,
        border_radius=int(n * 0.07),
    )
    _stroke(surface, color, [_pt(n, 0.42, 0.48), _pt(n, 0.42, 0.72)], line_width * 0.8)
    _stroke(surface, color, [_pt(n, 0.58, 0.48), _pt(n, 0.58, 0.72)], line_width * 0.8)


def _icon_search(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.10))
    pygame.draw.circle(surface, color, _pt(n, 0.43, 0.43), round(n * 0.26), line_width)
    _stroke(surface, color, [_pt(n, 0.63, 0.63), _pt(n, 0.86, 0.86)], line_width * 1.15)


def _icon_wifi(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.09))
    center = _pt(n, 0.5, 0.78)
    for radius_fraction in (0.18, 0.34, 0.50):
        radius = round(n * radius_fraction)
        rect = pygame.Rect(center[0] - radius, center[1] - radius, 2 * radius, 2 * radius)
        pygame.draw.arc(surface, color, rect, math.radians(40), math.radians(140), line_width)
    pygame.draw.circle(surface, color, center, max(1, round(n * 0.06)))


def _icon_arrow_left(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.11))
    _stroke(surface, color, [_pt(n, 0.80, 0.50), _pt(n, 0.22, 0.50)], line_width)
    _stroke(surface, color, [_pt(n, 0.44, 0.28), _pt(n, 0.22, 0.50), _pt(n, 0.44, 0.72)], line_width)


def _icon_arrow_right(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.11))
    _stroke(surface, color, [_pt(n, 0.20, 0.50), _pt(n, 0.78, 0.50)], line_width)
    _stroke(surface, color, [_pt(n, 0.56, 0.28), _pt(n, 0.78, 0.50), _pt(n, 0.56, 0.72)], line_width)


def _icon_refresh(surface: pygame.Surface, color: RGBA, n: int) -> None:
    line_width = max(2, round(n * 0.105))
    margin = round(n * 0.17)
    rect = pygame.Rect(margin, margin, n - 2 * margin, n - 2 * margin)
    start_angle = math.radians(35.0)
    end_angle = math.radians(325.0)
    pygame.draw.arc(surface, color, rect, start_angle, end_angle, line_width)
    radius = (n - 2 * margin) / 2.0
    cx = cy = n / 2.0
    tip_x = cx + math.cos(end_angle) * radius
    tip_y = cy - math.sin(end_angle) * radius
    direction = (-math.sin(end_angle), -math.cos(end_angle))
    perpendicular = (-direction[1], direction[0])
    head_length = n * 0.17
    head_half = n * 0.135
    base_x = tip_x - direction[0] * head_length * 0.25
    base_y = tip_y - direction[1] * head_length * 0.25
    point = (tip_x + direction[0] * head_length, tip_y + direction[1] * head_length)
    left = (base_x + perpendicular[0] * head_half, base_y + perpendicular[1] * head_half)
    right = (base_x - perpendicular[0] * head_half, base_y - perpendicular[1] * head_half)
    pygame.draw.polygon(surface, color, [point, left, right])


def _icon_generic(surface: pygame.Surface, color: RGBA, n: int) -> None:
    """Нейтральный ромбик для неизвестных длинных имён иконок."""

    line_width = max(2, round(n * 0.095))
    pygame.draw.polygon(
        surface,
        color,
        [_pt(n, 0.5, 0.14), _pt(n, 0.86, 0.5), _pt(n, 0.5, 0.86), _pt(n, 0.14, 0.5)],
        line_width,
    )


_ICON_DRAWERS: dict[str, _IconDrawer] = {
    "refresh": _icon_refresh,
    "play": _icon_play,
    "plus": _icon_plus,
    "minus": _icon_minus,
    "chat": _icon_chat,
    "save": _icon_save,
    "exit": _icon_exit,
    "check": _icon_check,
    "close": _icon_close,
    "settings": _icon_settings,
    "copy": _icon_copy,
    "send": _icon_send,
    "user": _icon_user,
    "users": _icon_users,
    "volume": _icon_volume,
    "mute": _icon_mute,
    "info": _icon_info,
    "warning": _icon_warning,
    "star": _icon_star,
    "crown": _icon_crown,
    "edit": _icon_edit,
    "trash": _icon_trash,
    "search": _icon_search,
    "wifi": _icon_wifi,
    "arrow_left": _icon_arrow_left,
    "arrow_right": _icon_arrow_right,
}

_ICON_ALIASES: dict[str, str] = {
    "add": "plus",
    "remove": "minus",
    "delete": "trash",
    "tick": "check",
    "done": "check",
    "ok": "check",
    "x": "close",
    "cancel": "close",
    "gear": "settings",
    "cog": "settings",
    "logout": "exit",
    "login": "exit",
    "signout": "exit",
    "download": "save",
    "disk": "save",
    "message": "chat",
    "messages": "chat",
    "comment": "chat",
    "comments": "chat",
    "speaker": "volume",
    "sound": "volume",
    "muted": "mute",
    "about": "info",
    "information": "info",
    "alert": "warning",
    "pencil": "edit",
    "bin": "trash",
    "zoom": "search",
    "person": "user",
    "profile": "user",
    "back": "arrow_left",
    "left": "arrow_left",
    "forward": "arrow_right",
    "right": "arrow_right",
    "reload": "refresh",
}


def _icon_mask(name: str, size: int) -> pygame.Surface | None:
    """Возвращает белую маску иконки или ``None`` для короткого текстового значка."""

    pixel_size = max(8, int(size))
    normalized = str(name).strip().lower()
    if not normalized:
        return None
    key = (normalized, pixel_size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        _ICON_CACHE.move_to_end(key)
        return cached
    drawer = _ICON_DRAWERS.get(normalized)
    if drawer is None:
        drawer = _ICON_DRAWERS.get(_ICON_ALIASES.get(normalized, ""))
    if drawer is None:
        if len(normalized) <= 2:
            return None
        drawer = _icon_generic
    canvas_size = pixel_size * _ICON_SUPERSAMPLE
    canvas = pygame.Surface((canvas_size, canvas_size), pygame.SRCALPHA)
    drawer(canvas, _WHITE, canvas_size)
    mask = pygame.transform.smoothscale(canvas, (pixel_size, pixel_size))
    return _lru_put(_ICON_CACHE, key, mask, _ICON_CACHE_LIMIT)


def _blit_icon(
    surface: pygame.Surface,
    name: str,
    center: tuple[float, float],
    size: int,
    color: Any,
    fonts: FontBook,
) -> None:
    """Рисует иконку (векторную или короткий текстовый символ) по центру."""

    if not name:
        return
    center_point = (round(center[0]), round(center[1]))
    mask = _icon_mask(name, size)
    rgb = tuple(int(channel) for channel in tuple(color)[:3])
    if mask is None:
        glyph = str(name).strip()[:2]
        if not glyph:
            return
        rendered = fonts.render(glyph, max(8, round(size * 0.92)), rgb, symbols=True)
        surface.blit(rendered, rendered.get_rect(center=center_point))
        return
    tinted = mask.copy()
    tinted.fill((*rgb, 255), special_flags=pygame.BLEND_RGBA_MULT)
    surface.blit(tinted, tinted.get_rect(center=center_point))


# ---------------------------------------------------------------------------
# Кнопка (immediate-mode)
# ---------------------------------------------------------------------------

_BUTTON_STYLES = frozenset({"primary", "secondary", "ghost", "danger", "gold", "chip", "tab"})


@dataclass
class Button:
    """Описание кнопки для immediate-mode отрисовки.

    Кнопка ничего не обрабатывает и не вызывает callback: экран сам хранит
    список кнопок, находит наведённую через :func:`button_hover`, проверяет
    :meth:`hit` по клику и реагирует на ``action``/``data``.

    :param rect: прямоугольник кнопки (``pygame.Rect`` или кортеж).
    :param label: подпись; может быть пустой, если задана только иконка.
    :param action: строковый идентификатор действия для экрана.
    :param data: произвольные данные действия.
    :param style: ``primary``, ``secondary``, ``ghost``, ``danger``, ``gold``,
        ``chip`` или ``tab``; неизвестный стиль рисуется как ``secondary``.
    :param enabled: для выключенной кнопки ``hit`` всегда ``False``.
    :param tooltip: текст всплывающей подсказки (рисует экран).
    :param font_size: желаемый размер шрифта; на низких кнопках ужимается.
    :param selected: выбранное состояние для ``chip``/``tab`` (заливка accent).
    :param icon: имя векторной иконки (``refresh``, ``play``, ``plus``,
        ``minus``, ``chat``, ``save``, ``exit``, ``check`` и др.); неизвестное
        короткое имя рисуется как текст, длинное — нейтральным ромбиком.
    """

    rect: pygame.Rect
    label: str
    action: str = ""
    data: object = None
    style: str = "secondary"
    enabled: bool = True
    tooltip: str | None = None
    font_size: int = 17
    selected: bool = False
    icon: str = ""

    def __post_init__(self) -> None:
        """Позволяет передать ``rect`` обычным кортежем."""

        if not isinstance(self.rect, pygame.Rect):
            self.rect = pygame.Rect(self.rect)

    def hit(self, pos: Sequence[float] | None) -> bool:
        """Попадает ли точка в кнопку; для ``enabled=False`` всегда ``False``."""

        if not self.enabled or pos is None:
            return False
        try:
            return bool(self.rect.collidepoint(pos))
        except (TypeError, ValueError):
            return False

    def _normalized_style(self) -> str:
        """Стиль в нижнем регистре или ``secondary`` для неизвестного."""

        style = self.style.strip().lower() if isinstance(self.style, str) else ""
        return style if style in _BUTTON_STYLES else "secondary"

    @staticmethod
    def _radius(style: str, box: pygame.Rect) -> int:
        """Радиус скругления для стиля кнопки."""

        half = max(0, box.h // 2)
        if style == "chip":
            return half
        if style == "ghost":
            return min(10, half)
        return min(12, half)

    def draw(
        self,
        surface: pygame.Surface,
        theme: Theme,
        fonts: FontBook,
        *,
        hovered: bool = False,
        mouse_pos: Sequence[float] | None = None,
    ) -> None:
        """Рисует кнопку. Наведение можно передать флагом или позицией мыши."""

        box = pygame.Rect(self.rect)
        if box.w <= 0 or box.h <= 0:
            return
        style = self._normalized_style()
        radius = self._radius(style, box)
        hover = False
        if self.enabled:
            hover = bool(hovered)
            if not hover and mouse_pos is not None:
                try:
                    hover = bool(box.collidepoint(mouse_pos))
                except (TypeError, ValueError):
                    hover = False
        selected = bool(self.selected) and style in {"chip", "tab"}

        fill: tuple[int, ...] | None
        border_color: tuple[int, ...] | None = None
        text_color: tuple[int, ...] = theme.text
        use_shadow = False
        shadow_strength = 0.8

        if not self.enabled:
            if style == "primary":
                fill = _mix_color(theme.accent, theme.panel, 0.62 if theme.is_dark else 0.68)
            elif style == "danger":
                fill = _mix_color(theme.danger, theme.panel, 0.62 if theme.is_dark else 0.68)
            elif style == "gold":
                fill = _mix_color(theme.gold, theme.panel, 0.60 if theme.is_dark else 0.68)
            elif style == "ghost":
                fill = None
            elif style == "tab":
                fill = _mix_color(theme.panel, theme.panel_alt, 0.40)
                border_color = _mix_color(theme.panel_border, theme.panel, 0.35)
            elif style == "chip":
                fill = _mix_color(theme.chip_bg, theme.panel, 0.25)
                border_color = _mix_color(theme.chip_border, theme.panel, 0.35)
            else:
                fill = _mix_color(theme.panel_alt, theme.panel, 0.35)
                border_color = _mix_color(theme.panel_border, theme.panel, 0.35)
            text_color = theme.text_faint
        elif style == "primary":
            fill = theme.accent_hover if hover else theme.accent
            text_color = theme.accent_text
            use_shadow = True
            shadow_strength = 0.95 if hover else 0.75
        elif style == "secondary":
            fill = _mix_color(theme.panel_alt, theme.accent, 0.14) if hover else theme.panel_alt
            border_color = _mix_color(theme.panel_border, theme.accent, 0.55) if hover else theme.panel_border
            text_color = theme.text
            use_shadow = hover
            shadow_strength = 0.42
        elif style == "ghost":
            fill = with_alpha(theme.panel_alt, 225) if hover else None
            text_color = theme.text if hover else theme.text_muted
        elif style == "danger":
            fill = theme.danger_hover if hover else theme.danger
            text_color = theme.danger_text
            use_shadow = True
            shadow_strength = 0.95 if hover else 0.75
        elif style == "gold":
            fill = _mix_color(theme.gold, (255, 255, 255), 0.14) if hover else theme.gold
            text_color = _ON_GOLD_TEXT
            use_shadow = True
            shadow_strength = 0.95 if hover else 0.75
        elif style == "chip":
            if selected:
                fill = theme.accent_hover if hover else theme.accent
                text_color = theme.accent_text
            else:
                fill = _mix_color(theme.chip_bg, theme.accent, 0.18) if hover else theme.chip_bg
                border_color = _mix_color(theme.chip_border, theme.accent, 0.60) if hover else theme.chip_border
                text_color = theme.text
        else:  # tab
            if selected:
                fill = theme.accent_hover if hover else theme.accent
                text_color = theme.accent_text
            else:
                fill = theme.panel_alt if hover else theme.panel
                border_color = _mix_color(theme.panel_border, theme.accent, 0.55) if hover else theme.panel_border
                text_color = theme.text if hover else theme.text_muted

        if use_shadow:
            _blit_shadow(surface, box, radius, theme, strength=shadow_strength, spread=6, offset_y=3)
        if fill is not None:
            _paint_rounded(surface, fill, box, radius=radius)
        if border_color is not None:
            _paint_rounded(surface, border_color, box, radius=radius, width=1)

        # Содержимое: иконка + подпись, отцентрированные по ширине и высоте.
        try:
            requested_size = int(self.font_size)
        except (TypeError, ValueError):
            requested_size = 17
        font_size = max(8, min(requested_size, max(8, box.h - 8)))
        bold = style in {"primary", "danger", "gold", "chip", "tab"}
        icon_name = str(self.icon) if self.icon else ""
        icon_size = 0
        if icon_name:
            icon_size = max(10, min(22 if style not in {"chip", "tab"} else 18, box.h - 8))
            icon_size = min(icon_size, max(8, box.w - 8))
        pad_x = max(5, min(18, round(box.h * 0.30)))
        gap = 6 if icon_name else 0
        available = box.w - 2 * pad_x - icon_size - gap
        label_text = ""
        if self.label and available > 0:
            label_text = fit_text(fonts, str(self.label), font_size, available, bold=bold)
        label_width, _label_height = fonts.measure(label_text, font_size, bold) if label_text else (0, 0)
        if not label_text:
            gap = 0
        content_width = icon_size + (gap if label_text else 0) + label_width
        start_x = box.x + (box.w - content_width) // 2
        if icon_name and icon_size > 0:
            _blit_icon(
                surface,
                icon_name,
                (start_x + icon_size / 2.0, box.centery),
                icon_size,
                text_color,
                fonts,
            )
            start_x += icon_size + gap
        if label_text:
            rendered = fonts.render(label_text, font_size, text_color, bold)
            surface.blit(
                rendered,
                rendered.get_rect(midleft=(start_x, box.centery)),
            )


def button_hover(buttons: list[Button], pos: Sequence[float] | None) -> Button | None:
    """Возвращает верхнюю включённую кнопку под курсором (перебор с конца)."""

    if pos is None:
        return None
    for button in reversed(buttons):
        if button.hit(pos):
            return button
    return None


def draw_tooltip(
    surface: pygame.Surface,
    fonts: FontBook,
    text: str,
    pos: Sequence[float],
    theme: Theme,
    *,
    max_width: int = 360,
) -> pygame.Rect:
    """Рисует всплывающую подсказку возле курсора и возвращает её прямоугольник.

    Текст переносится по словам; подсказка смещается, чтобы не выходить за
    границы поверхности, и при нехватке места показывается выше/левее
    курсора. Для пустого текста возвращается прямоугольник нулевого размера.
    """

    screen_width, screen_height = surface.get_size()
    try:
        pointer_x, pointer_y = round(pos[0]), round(pos[1])
    except (TypeError, ValueError, IndexError):
        pointer_x, pointer_y = 0, 0
    if not text:
        return pygame.Rect(pointer_x, pointer_y, 0, 0)
    font_size = 14
    pad_x, pad_y = 12, 8
    line_gap = 3
    margin = 4
    max_box_width = max(24, screen_width - 2 * margin)
    available_width = max(24, min(int(max_width), max_box_width, 800))
    wrap_width = max(8, available_width - 2 * pad_x)
    lines = wrap_text(text, fonts, font_size, wrap_width) or [""]
    line_height = fonts.measure("Ай", font_size)[1] + line_gap
    # На очень маленьком экране ограничиваем число строк, чтобы подсказка
    # поместилась по высоте; последняя видимая строка получает многоточие.
    max_box_height = max(1, screen_height - 2 * margin)
    max_lines = max(1, (max_box_height - 2 * pad_y + line_gap) // max(1, line_height))
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        if lines:
            lines[-1] = fit_text(fonts, lines[-1].rstrip() + " …", font_size, wrap_width)
    text_width = max(fonts.measure(line, font_size)[0] for line in lines)
    box_width = max(1, min(available_width, text_width + 2 * pad_x, max_box_width))
    box_height = min(len(lines) * line_height - line_gap + 2 * pad_y, max_box_height)
    box = pygame.Rect(0, 0, box_width, box_height)

    box.topleft = (pointer_x + 16, pointer_y + 18)
    box.right = min(box.right, screen_width - margin)
    box.bottom = min(box.bottom, screen_height - margin)
    box.left = max(box.left, margin)
    box.top = max(box.top, margin)

    draw_panel(
        surface,
        box,
        theme,
        radius=10,
        fill=theme.panel_alt,
        border=theme.panel_border,
        shadow=True,
    )
    for index, line in enumerate(lines):
        draw_text(
            surface,
            fonts,
            line,
            (box.x + pad_x, box.y + pad_y + index * line_height),
            font_size,
            theme.text,
        )
    return box


# ---------------------------------------------------------------------------
# Буфер обмена и колесо мыши
# ---------------------------------------------------------------------------


def _clipboard_text() -> str:
    """Читает текст из системного буфера через ``pygame.scrap`` (может не быть)."""

    with contextlib.suppress(Exception):
        # Буфер обмена необязателен: без дисплея/поддержки он бывает недоступен.
        pygame.scrap.init()
    getter = getattr(pygame.scrap, "get_text", None)
    if callable(getter):
        with contextlib.suppress(Exception):
            value = getter()
            if isinstance(value, str) and value:
                return value
    try:
        raw = pygame.scrap.get(pygame.SCRAP_TEXT)
    except Exception:  # noqa: BLE001 - без дисплея/буфера обмена просто ничего не вставляем
        return ""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.replace("\x00", "")
    try:
        raw_bytes = bytes(raw)
    except (TypeError, ValueError):
        return ""
    stripped = raw_bytes.rstrip(b"\x00")
    try:
        decoded = stripped.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw_bytes.decode("utf-16-le", errors="ignore")
    else:
        if "\x00" in decoded:
            decoded = raw_bytes.decode("utf-16-le", errors="ignore")
    return decoded.replace("\x00", "")


def _wheel_delta_lines(event: pygame.event.Event) -> float | None:
    """Возвращает дельту прокрутки в «строках» вниз или ``None``.

    Положительное значение означает прокрутку содержимого вниз (к более
    новым сообщениям). Современное ``MOUSEWHEEL`` и устаревшие кнопки 4/5
    поддерживаются одинаково.
    """

    event_type = getattr(event, "type", None)
    if event_type == pygame.MOUSEWHEEL:
        precise = getattr(event, "precise_y", 0.0) or 0.0
        try:
            delta = float(precise) if precise else float(event.y)
        except (TypeError, ValueError, AttributeError):
            return None
        if delta == 0.0:
            return None
        return -delta
    if event_type == pygame.MOUSEBUTTONDOWN and getattr(event, "button", None) in (4, 5):
        return -1.0 if event.button == 4 else 1.0
    return None


def _wheel_pointer(event: pygame.event.Event) -> tuple[int, int] | None:
    """Позиция курсора для события колеса (у MOUSEWHEEL её нет)."""

    event_type = getattr(event, "type", None)
    if event_type == pygame.MOUSEBUTTONDOWN:
        pos = getattr(event, "pos", None)
        if pos is not None:
            try:
                return int(pos[0]), int(pos[1])
            except (TypeError, ValueError, IndexError):
                return None
    try:
        pos = pygame.mouse.get_pos()
        return int(pos[0]), int(pos[1])
    except Exception:  # noqa: BLE001 - без инициализированного видео курсор неизвестен
        return None


# ---------------------------------------------------------------------------
# Поле ввода
# ---------------------------------------------------------------------------

TextCallback = Callable[[str], None]
_CURSOR_BLINK_PERIOD = 0.53


class TextInput:
    """Однострочное поле ввода с курсором, прокруткой и колбэками.

    Поле не является подписчиком событий: экран вызывает
    :meth:`handle_event` для каждого события, пока поле активно, и
    :meth:`draw` при отрисовке. ``on_change(text)`` и ``on_submit(text)``
    получают текущий текст одним аргументом.

    Печатные символы добавляются только из событий ``pygame.TEXTINPUT``
    (поэтому экран должен включить ``pygame.key.start_text_input()``);
    ``KEYDOWN`` используется лишь для управления (Backspace, стрелки, Enter,
    Ctrl+V/Ctrl+U), при этом печатные ``KEYDOWN`` всё равно потребляются,
    чтобы буквы не срабатывали как горячие клавиши.
    """

    def __init__(
        self,
        text: str = "",
        placeholder: str = "",
        max_length: int = 30,
        *,
        numeric: bool = False,
        on_change: TextCallback | None = None,
        on_submit: TextCallback | None = None,
    ) -> None:
        """Создаёт поле; начальный текст фильтруется, колбэк не вызывается."""

        self.placeholder = str(placeholder)
        self.max_length = max(0, int(max_length))
        self.numeric = bool(numeric)
        self.on_change = on_change
        self.on_submit = on_submit
        self.rect = pygame.Rect(0, 0, 0, 0)
        self.active = False
        self.cursor = 0
        self.text = self._sanitize("" if text is None else str(text))[: self.max_length]
        self.cursor = len(self.text)
        self._scroll = 0.0

    def _sanitize(self, raw: str) -> str:
        """Убирает переводы строк/табуляцию и (для numeric) всё, кроме цифр."""

        if self.numeric:
            return "".join(character for character in raw if "0" <= character <= "9")
        return "".join(
            character
            for character in raw
            if character not in "\n\r\t" and ord(character) >= 32 and ord(character) != 127
        )

    def _notify_change(self) -> None:
        """Вызывает ``on_change`` с текущим текстом, если он задан."""

        if callable(self.on_change):
            self.on_change(self.text)

    def _notify_submit(self) -> None:
        """Вызывает ``on_submit`` с текущим текстом, если он задан."""

        if callable(self.on_submit):
            self.on_submit(self.text)

    def set_text(self, text: str) -> None:
        """Заменяет текст (с фильтрацией и обрезкой), курсор — в конец.

        ``on_change`` вызывается только если итоговый текст изменился.
        """

        new_text = self._sanitize("" if text is None else str(text))[: self.max_length]
        changed = new_text != self.text
        self.text = new_text
        self.cursor = len(new_text)
        self._scroll = 0.0
        if changed:
            self._notify_change()

    def _insert(self, raw: str) -> bool:
        """Вставляет отфильтрованный фрагмент в позицию курсора."""

        clean = self._sanitize(raw)
        room = self.max_length - len(self.text)
        if not clean or room <= 0:
            return False
        piece = clean[:room]
        position = max(0, min(len(self.text), int(self.cursor)))
        self.text = self.text[:position] + piece + self.text[position:]
        self.cursor = position + len(piece)
        self._notify_change()
        return True

    def _backspace(self) -> None:
        """Удаляет символ слева от курсора."""

        position = max(0, min(len(self.text), int(self.cursor)))
        if position == 0:
            return
        self.text = self.text[: position - 1] + self.text[position:]
        self.cursor = position - 1
        self._notify_change()

    def _delete_forward(self) -> None:
        """Удаляет символ справа от курсора."""

        position = max(0, min(len(self.text), int(self.cursor)))
        if position >= len(self.text):
            return
        self.text = self.text[:position] + self.text[position + 1 :]
        self.cursor = position
        self._notify_change()

    def _clear(self) -> None:
        """Очищает текст (Ctrl+U), уведомляя ``on_change`` при изменении."""

        changed = bool(self.text)
        self.text = ""
        self.cursor = 0
        self._scroll = 0.0
        if changed:
            self._notify_change()

    def handle_event(self, event: pygame.event.Event) -> bool:
        """Обрабатывает клавиатурное событие активного поля.

        Возвращает ``True``, если событие потреблено. ``Escape`` и ``Tab``
        всегда возвращают ``False``, чтобы экран мог снять фокус/переключить
        поле. Для неактивного поля всегда ``False``.

        Поддерживаются: ``TEXTINPUT`` (единственный источник печатных
        символов), Backspace, Delete, Left/Right, Home/End, Enter и Keypad
        Enter, Ctrl+V (через ``pygame.scrap``), Ctrl+U (очистка). Ctrl+A
        потребляется, но выделение не реализовано.
        """

        if not self.active:
            return False
        event_type = getattr(event, "type", None)
        if event_type == pygame.TEXTINPUT:
            self._insert(getattr(event, "text", "") or "")
            return True
        if event_type != pygame.KEYDOWN:
            return False
        key = getattr(event, "key", None)
        if key in (pygame.K_ESCAPE, pygame.K_TAB):
            return False
        modifiers = int(getattr(event, "mod", 0) or 0)
        ctrl = bool(modifiers & pygame.KMOD_CTRL)
        if ctrl and key == pygame.K_v:
            pasted = _clipboard_text()
            if pasted:
                self._insert(pasted)
            return True
        if ctrl and key == pygame.K_u:
            self._clear()
            return True
        if ctrl and key == pygame.K_a:
            return True
        if key == pygame.K_BACKSPACE:
            self._backspace()
            return True
        if key == pygame.K_DELETE:
            self._delete_forward()
            return True
        if key == pygame.K_LEFT:
            self.cursor = max(0, int(self.cursor) - 1)
            return True
        if key == pygame.K_RIGHT:
            self.cursor = min(len(self.text), int(self.cursor) + 1)
            return True
        if key == pygame.K_HOME:
            self.cursor = 0
            return True
        if key == pygame.K_END:
            self.cursor = len(self.text)
            return True
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self._notify_submit()
            return True
        # Печатные KEYDOWN (их символ придёт отдельным TEXTINPUT) и
        # Ctrl-сочетания потребляем, чтобы они не сработали как горячие клавиши.
        unicode_text = getattr(event, "unicode", "") or ""
        return ctrl or (bool(unicode_text) and unicode_text.isprintable())

    @staticmethod
    def _cursor_blink_on() -> bool:
        """Мигание курсора: примерно 0.53 с видим, 0.53 с скрыт."""

        return int(time.monotonic() / _CURSOR_BLINK_PERIOD) % 2 == 0

    def draw(
        self,
        surface: pygame.Surface,
        theme: Theme,
        fonts: FontBook,
        rect: pygame.Rect | Sequence[int],
        *,
        active: bool | None = None,
        font_size: int = 18,
        placeholder: str | None = None,
    ) -> pygame.Rect:
        """Рисует поле в ``rect``, обновляет ``self.rect`` и возвращает его.

        Текст прокручивается по горизонтали, чтобы курсор оставался видимым;
        курсор мигает по монотонным часам. ``placeholder`` перекрывает
        ``self.placeholder`` только на время этого вызова.
        """

        box = pygame.Rect(rect)
        self.rect = box.copy()
        if active is not None:
            self.active = bool(active)
        if box.w <= 0 or box.h <= 0:
            return self.rect
        radius = max(0, min(12, box.h // 2, box.w // 2))
        radius = min(radius, 12)
        if self.active:
            halo = box.inflate(6, 6)
            _paint_rounded(
                surface,
                theme.rgba("input_focus", 46),
                halo,
                radius=min(radius + 3, max(0, min(halo.w, halo.h) // 2)),
                width=2,
            )
        _paint_rounded(surface, theme.input_bg, box, radius=radius)
        border_color = theme.input_focus if self.active else theme.input_border
        _paint_rounded(
            surface,
            border_color,
            box,
            radius=radius,
            width=2 if self.active else 1,
        )

        try:
            pixel_size = max(8, int(font_size))
        except (TypeError, ValueError):
            pixel_size = 18
        pad_x = max(6, min(14, round(box.h * 0.28)))
        text_rect = pygame.Rect(box.x + pad_x, box.y + 3, box.w - 2 * pad_x, box.h - 6)
        if text_rect.w <= 0 or text_rect.h <= 0:
            return self.rect

        cursor = max(0, min(len(self.text), int(self.cursor)))
        self.cursor = cursor
        cursor_pixel = 0
        offset = 0.0
        if self.text:
            display = self.text
            text_color: Any = theme.text
            total_width = fonts.measure(display, pixel_size)[0]
            cursor_pixel = fonts.measure(display[:cursor], pixel_size)[0]
            maximum_scroll = max(0, total_width - text_rect.w)
            scroll = self._scroll
            if cursor_pixel - scroll > text_rect.w - 2:
                scroll = cursor_pixel - text_rect.w + 2
            elif cursor_pixel - scroll < 0:
                scroll = float(cursor_pixel)
            self._scroll = clamp(scroll, 0.0, float(maximum_scroll))
            offset = self._scroll
        else:
            shown_placeholder = self.placeholder if placeholder is None else str(placeholder)
            display = shown_placeholder
            text_color = theme.text_faint

        previous_clip = surface.get_clip()
        clip = text_rect.clip(previous_clip)
        if clip.w <= 0 or clip.h <= 0:
            return self.rect
        surface.set_clip(clip)
        try:
            if display:
                rendered = fonts.render(display, pixel_size, text_color)
                position = rendered.get_rect(midleft=(round(text_rect.x - offset), text_rect.centery))
                surface.blit(rendered, position)
            if self.active and self._cursor_blink_on():
                cursor_height = min(text_rect.h, max(9, fonts.measure("Ай", pixel_size)[1] + 2))
                cursor_x = round(text_rect.x + cursor_pixel - offset)
                cursor_rect = pygame.Rect(
                    cursor_x,
                    text_rect.centery - cursor_height // 2,
                    2,
                    cursor_height,
                )
                pygame.draw.rect(surface, theme.input_focus, cursor_rect)
        finally:
            surface.set_clip(previous_clip)
        return self.rect


# ---------------------------------------------------------------------------
# Прокрутка
# ---------------------------------------------------------------------------


class ScrollState:
    """Состояние вертикальной прокрутки списка/чата.

    ``offset`` — сдвиг содержимого в пикселях от верха (0 — начало).
    ``set_content`` пересчитывает пределы и при ``stick_bottom=True``
    прижимает вид к концу. ``scroll(delta_lines)`` положительное значение
    означает прокрутку вниз, отрицательное — вверх.
    """

    def __init__(self, offset: float = 0.0) -> None:
        self.offset: float = max(0.0, float(offset))
        self.content_height: float = 0.0
        self.viewport_height: float = 0.0

    @property
    def max_offset(self) -> float:
        """Максимально допустимый сдвиг (0, если содержимое помещается)."""

        return max(0.0, float(self.content_height) - float(self.viewport_height))

    def set_content(self, content_h: float, viewport_h: float, *, stick_bottom: bool = False) -> None:
        """Задаёт высоты содержимого и окна; при необходимости прокручивает вниз.

        Без ``stick_bottom`` текущий сдвиг сохраняется, но ограничивается
        новым максимумом (например, когда пользователь читает старые
        сообщения, а внизу добавляются новые).
        """

        self.content_height = max(0.0, float(content_h))
        self.viewport_height = max(0.0, float(viewport_h))
        if stick_bottom:
            self.offset = self.max_offset
        else:
            self.offset = clamp(float(self.offset), 0.0, self.max_offset)

    def scroll(self, delta_lines: float, *, line_height: float = 42.0) -> bool:
        """Прокручивает на ``delta_lines`` строк (пикселей — ``line_height``).

        Положительное значение — вниз. Возвращает ``True``, если сдвиг
        действительно изменился.
        """

        previous = self.offset
        try:
            delta_pixels = float(delta_lines) * float(line_height)
        except (TypeError, ValueError):
            return False
        self.offset = clamp(previous + delta_pixels, 0.0, self.max_offset)
        return self.offset != previous

    def handle_wheel(
        self,
        event: pygame.event.Event,
        rect: pygame.Rect | Sequence[int],
        *,
        line: int = 42,
    ) -> bool:
        """Обрабатывает колесо мыши, если курсор находится над ``rect``.

        Возвращает ``True``, если событие колеса относилось к области и
        потреблено (даже если прокрутка уже на границе). Направление:
        колесо вверх прокручивает содержимое вверх.
        """

        delta_lines = _wheel_delta_lines(event)
        if delta_lines is None or delta_lines == 0.0:
            return False
        pointer = _wheel_pointer(event)
        if pointer is None or not pygame.Rect(rect).collidepoint(pointer):
            return False
        self.scroll(delta_lines, line_height=float(line))
        return True

    def thumb_rect(self, track_rect: pygame.Rect | Sequence[int]) -> pygame.Rect | None:
        """Прямоугольник ползунка на дорожке ``track_rect`` или ``None``.

        ``None`` возвращается, когда прокручивать нечего (содержимое
        помещается) или дорожка/окно вырождены. Ползунок имеет минимальную
        высоту и не выходит за границы дорожки.
        """

        track = pygame.Rect(track_rect)
        if track.w <= 0 or track.h <= 0 or self.viewport_height <= 0.0 or self.content_height <= self.viewport_height:
            return None
        ratio = clamp(self.viewport_height / self.content_height, 0.0, 1.0)
        minimum_height = min(track.h, max(18, track.w * 3))
        thumb_height = round(max(minimum_height, track.h * ratio))
        thumb_height = max(1, min(track.h, thumb_height))
        travel = track.h - thumb_height
        if self.max_offset > 0.0:
            position = clamp(self.offset / self.max_offset, 0.0, 1.0)
        else:
            position = 0.0
        top = track.y + round(travel * position)
        return pygame.Rect(track.x, top, track.w, thumb_height)

    def draw_scrollbar(
        self,
        surface: pygame.Surface,
        track_rect: pygame.Rect | Sequence[int],
        theme: Theme,
        *,
        hovered: bool = False,
    ) -> pygame.Rect | None:
        """Рисует тонкую дорожку и ползунок; возвращает прямоугольник ползунка.

        Если прокручивать нечего, ничего не рисует и возвращает ``None``.
        """

        track = pygame.Rect(track_rect)
        thumb = self.thumb_rect(track)
        if thumb is None:
            return None
        radius = max(1, min(track.w, track.h) // 2)
        _paint_rounded(surface, theme.rgba("panel_border", 70), track, radius=radius)
        thumb_radius = max(1, min(thumb.w, thumb.h) // 2)
        color = theme.scrollbar_hover if hovered else theme.scrollbar
        _paint_rounded(surface, color, thumb, radius=thumb_radius)
        return thumb


# ---------------------------------------------------------------------------
# Чат
# ---------------------------------------------------------------------------

_CHAT_INPUT_HEIGHT = 38
_CHAT_GUTTER = 12
_CHAT_BLOCK_GAP = 8
_CHAT_CONTENT_PAD = 8
_CHAT_BUBBLE_PAD_X = 9
_CHAT_BUBBLE_PAD_Y = 6
_CHAT_HEADER_GAP = 3
_CHAT_LINE_GAP = 2
_CHAT_TS_GAP = 6


@dataclass
class ChatEntry:
    """Одно сообщение чата.

    :param name: имя отправителя (для системных сообщений — например «Система»).
    :param text: текст сообщения.
    :param system: системное уведомление (рисуется приглушённо, по центру).
    :param own: сообщение текущего игрока (акцентный пузырь справа).
    :param timestamp: необязательная строка времени, например ``"12:40"``.
    """

    name: str
    text: str
    system: bool = False
    own: bool = False
    timestamp: str | None = None


@dataclass(slots=True)
class _ChatBlock:
    """Результат разметки одного сообщения (не зависит от темы)."""

    system: bool
    own: bool
    lines: list[str]
    line_widths: list[int]
    name: str
    name_width: int
    timestamp: str
    timestamp_width: int
    header_height: int
    header_width: int
    line_height: int
    font_size: int
    name_size: int
    timestamp_size: int
    bubble_width: int
    height: int


def _coerce_chat_entry(entry: Any) -> ChatEntry | None:
    """Преобразует запись из ``ChatEntry``/словаря/кортежа/объекта."""

    if isinstance(entry, ChatEntry):
        return entry
    if isinstance(entry, dict):
        name = entry.get("name")
        text = entry.get("text")
        if name is None or text is None:
            return None
        return ChatEntry(
            name=str(name),
            text=str(text),
            system=bool(entry.get("system", False)),
            own=bool(entry.get("own", False)),
            timestamp=entry.get("timestamp"),
        )
    if isinstance(entry, (tuple, list)):
        if len(entry) < 2:
            return None
        values = list(entry) + [None] * (5 - len(entry))
        return ChatEntry(
            name=str(values[0]),
            text=str(values[1]),
            system=bool(values[2]) if values[2] is not None else False,
            own=bool(values[3]) if values[3] is not None else False,
            timestamp=values[4],
        )
    name = getattr(entry, "name", None)
    text = getattr(entry, "text", None)
    if name is None or text is None:
        return None
    return ChatEntry(
        name=str(name),
        text=str(text),
        system=bool(getattr(entry, "system", False)),
        own=bool(getattr(entry, "own", False)),
        timestamp=getattr(entry, "timestamp", None),
    )


def _build_chat_blocks(
    fonts: FontBook,
    font_size: int,
    text_width: int,
    entries: Sequence[ChatEntry],
) -> list[_ChatBlock]:
    """Размечает сообщения: переносит текст и считает размеры пузырей."""

    blocks: list[_ChatBlock] = []
    name_size = font_size
    timestamp_size = max(10, font_size - 3)
    line_height = fonts.measure("Ай", font_size)[1] + _CHAT_LINE_GAP
    name_unit_height = fonts.measure("Ай", name_size, True)[1]
    timestamp_unit_height = fonts.measure("Ай", timestamp_size)[1]

    for entry in entries:
        if entry.system:
            display = str(entry.text or "")
            sender = str(entry.name or "").strip()
            if sender:
                display = f"{sender}: {display}" if display else sender
            if entry.timestamp:
                display = f"{display}  ·  {entry.timestamp}" if display else str(entry.timestamp)
            wrap_width = max(12, text_width - 16)
            lines = wrap_text(display, fonts, font_size, wrap_width) if display else []
            line_widths = [fonts.measure(line, font_size)[0] for line in lines]
            body_height = len(lines) * line_height - (_CHAT_LINE_GAP if lines else 0)
            blocks.append(
                _ChatBlock(
                    system=True,
                    own=False,
                    lines=lines,
                    line_widths=line_widths,
                    name="",
                    name_width=0,
                    timestamp="",
                    timestamp_width=0,
                    header_height=0,
                    header_width=0,
                    line_height=line_height,
                    font_size=font_size,
                    name_size=name_size,
                    timestamp_size=timestamp_size,
                    bubble_width=0,
                    height=max(0, body_height),
                )
            )
            continue

        max_bubble = max(44, min(text_width, int(text_width * 0.86)))
        wrap_width = max(16, max_bubble - 2 * _CHAT_BUBBLE_PAD_X)
        sender = str(entry.name or "").strip()
        timestamp = str(entry.timestamp or "").strip()
        name_text = fit_text(fonts, sender, name_size, wrap_width, bold=True) if sender else ""
        name_width = fonts.measure(name_text, name_size, True)[0] if name_text else 0
        timestamp_text = ""
        if timestamp:
            budget = wrap_width - name_width - (_CHAT_TS_GAP if name_width else 0)
            if budget >= 8:
                timestamp_text = fit_text(fonts, timestamp, timestamp_size, budget)
        timestamp_width = fonts.measure(timestamp_text, timestamp_size)[0] if timestamp_text else 0
        header_width = name_width + (_CHAT_TS_GAP if name_text and timestamp_text else 0) + timestamp_width
        header_height = 0
        if name_text:
            header_height = max(header_height, name_unit_height)
        if timestamp_text:
            header_height = max(header_height, timestamp_unit_height)
        lines = wrap_text(str(entry.text or ""), fonts, font_size, wrap_width)
        line_widths = [fonts.measure(line, font_size)[0] for line in lines]
        widest = max([header_width, *line_widths, 0])
        bubble_width = max(2 * _CHAT_BUBBLE_PAD_X, min(text_width, widest + 2 * _CHAT_BUBBLE_PAD_X))
        gap = _CHAT_HEADER_GAP if (header_height > 0 and lines) else 0
        body_height = len(lines) * line_height - (_CHAT_LINE_GAP if lines else 0)
        height = 2 * _CHAT_BUBBLE_PAD_Y + header_height + gap + max(0, body_height)
        blocks.append(
            _ChatBlock(
                system=False,
                own=bool(entry.own),
                lines=lines,
                line_widths=line_widths,
                name=name_text,
                name_width=name_width,
                timestamp=timestamp_text,
                timestamp_width=timestamp_width,
                header_height=header_height,
                header_width=header_width,
                line_height=line_height,
                font_size=font_size,
                name_size=name_size,
                timestamp_size=timestamp_size,
                bubble_width=bubble_width,
                height=height,
            )
        )
    return blocks


def _chat_pad(rect: pygame.Rect) -> int:
    """Внутренний отступ панели чата."""

    return round(clamp(rect.w * 0.04, 10.0, 18.0))


class ChatBox:
    """Чат-панель: история сообщений, прокрутка и необязательное поле ввода.

    :class:`ChatBox` только рисует и хранит сообщения; поле ввода
    (передаваемый :class:`TextInput`) рисуется через его собственный
    :meth:`TextInput.draw`, а клавиатурные события экран передаёт полю сам.
    Колесо мыши можно передавать в :meth:`handle_wheel`.

    Поведение прокрутки: пока пользователь внизу, новые сообщения
    удерживают вид внизу; если он прокрутил вверх, добавление сообщений не
    сдвигает историю, пока он не вернётся вниз.
    """

    def __init__(self, max_messages: int = 200) -> None:
        """Создаёт пустой чат; ``max_messages`` — предел хранимых сообщений."""

        self.max_messages = max(1, int(max_messages))
        self.messages: list[ChatEntry] = []
        self.scroll = ScrollState()
        self._follow_tail = True
        self._version = 0
        self._layout_key: tuple[Any, ...] | None = None
        self._layout: list[_ChatBlock] = []
        self._last_box: pygame.Rect | None = None
        self._last_messages: pygame.Rect | None = None
        self._last_input: pygame.Rect | None = None
        self._last_had_input = False

    # -- данные ------------------------------------------------------------

    def _is_following(self) -> bool:
        """Следует ли вид за нижним краем (пользователь «внизу»)."""

        return self._follow_tail or self.scroll.offset >= self.scroll.max_offset - 0.5

    def _trim(self) -> None:
        """Оставляет только последние ``max_messages`` сообщений."""

        overflow = len(self.messages) - self.max_messages
        if overflow > 0:
            del self.messages[:overflow]

    def _invalidate(self) -> None:
        """Сбрасывает кэш разметки после изменения списка сообщений."""

        self._version += 1
        self._layout_key = None

    def add(
        self,
        name: str,
        text: str,
        *,
        system: bool = False,
        own: bool = False,
        timestamp: str | None = None,
    ) -> None:
        """Добавляет сообщение и обрезает историю до ``max_messages``.

        ``timestamp`` сохраняется как передан (``None`` остаётся ``None``).
        """

        following = self._is_following()
        self.messages.append(
            ChatEntry(
                name=str(name),
                text=str(text),
                system=bool(system),
                own=bool(own),
                timestamp=timestamp,
            )
        )
        self._trim()
        self._invalidate()
        self._follow_tail = following

    def clear(self) -> None:
        """Удаляет всю историю и сбрасывает прокрутку."""

        self.messages.clear()
        self._invalidate()
        self._follow_tail = True
        self.scroll.set_content(0.0, self.scroll.viewport_height, stick_bottom=True)
        self.scroll.offset = 0.0

    def set_messages(self, entries: Iterable[Any]) -> None:
        """Заменяет историю списком ``ChatEntry`` (или совместимых записей).

        Принимаются :class:`ChatEntry`, словари с ключами ``name``/``text``,
        кортежи ``(name, text, system, own, timestamp)`` и объекты с
        атрибутами ``name``/``text``. После замены вид прижимается к концу.
        """

        converted: list[ChatEntry] = []
        for entry in entries:
            item = _coerce_chat_entry(entry)
            if item is not None:
                converted.append(item)
        if len(converted) > self.max_messages:
            converted = converted[-self.max_messages :]
        self.messages = converted
        self._invalidate()
        self._follow_tail = True
        # Пока разметка не пересчитана, считаем содержимое равным окну:
        # так колесо до первой отрисовки не использует устаревшие пределы.
        self.scroll.content_height = self.scroll.viewport_height
        self.scroll.offset = 0.0

    def scroll_to_bottom(self) -> None:
        """Прокручивает историю к последнему сообщению и возобновляет следование."""

        self._follow_tail = True
        self.scroll.offset = self.scroll.max_offset

    # -- разметка и отрисовка ---------------------------------------------

    def _ensure_layout(self, fonts: FontBook, font_size: int, text_width: int) -> list[_ChatBlock]:
        """Возвращает (и при необходимости пересчитывает) разметку сообщений."""

        key = (fonts, font_size, text_width, self._version)
        if key != self._layout_key or len(self._layout) != len(self.messages):
            self._layout = _build_chat_blocks(fonts, font_size, text_width, self.messages)
            self._layout_key = key
        return self._layout

    def _remember_geometry(
        self,
        box: pygame.Rect,
        messages_rect: pygame.Rect,
        input_rect: pygame.Rect | None,
        input_widget: TextInput | None,
    ) -> None:
        """Запоминает области последней отрисовки для :meth:`handle_wheel`."""

        self._last_box = box.copy()
        self._last_messages = messages_rect.copy()
        self._last_input = input_rect.copy() if input_rect is not None else None
        self._last_had_input = input_widget is not None

    @staticmethod
    def _draw_empty_text(
        surface: pygame.Surface,
        fonts: FontBook,
        area: pygame.Rect,
        text_width: int,
        text: str,
        font_size: int,
        theme: Theme,
    ) -> None:
        """Рисует заглушку пустого чата по центру области сообщений."""

        lines = wrap_text(str(text), fonts, font_size, max(20, text_width - 16))
        if not lines:
            return
        line_height = fonts.measure("Ай", font_size)[1] + _CHAT_LINE_GAP
        total_height = len(lines) * line_height - _CHAT_LINE_GAP
        top = area.y + max(0, (area.h - total_height) // 2)
        center_x = area.x + text_width // 2
        for index, line in enumerate(lines):
            if line:
                draw_text(
                    surface,
                    fonts,
                    line,
                    (center_x, top + index * line_height),
                    font_size,
                    theme.text_muted,
                    anchor="midtop",
                )

    @staticmethod
    def _other_name_color(theme: Theme) -> tuple[int, ...]:
        """Цвет имени собеседника: золото, а на светлой теме — акцент."""

        if _contrast(theme.gold, theme.panel_alt) >= 4.0:
            return theme.gold
        return theme.accent

    def _draw_block(
        self,
        surface: pygame.Surface,
        theme: Theme,
        fonts: FontBook,
        block: _ChatBlock,
        top: int,
        area: pygame.Rect,
        text_width: int,
    ) -> None:
        """Рисует одно размеченное сообщение (системное или пузырь)."""

        if block.system:
            center_x = area.x + text_width // 2
            for index, line in enumerate(block.lines):
                if line:
                    draw_text(
                        surface,
                        fonts,
                        line,
                        (center_x, top + index * block.line_height),
                        block.font_size,
                        theme.text_muted,
                        anchor="midtop",
                    )
            return

        if block.own:
            bubble_fill: Any = theme.rgba("accent", 42 if theme.is_dark else 30)
            bubble_border: Any = theme.rgba("accent", 95 if theme.is_dark else 80)
            name_color: Sequence[int] = theme.accent
            bubble_x = area.x + text_width - block.bubble_width
        else:
            bubble_fill = theme.panel_alt
            bubble_border = theme.rgba("panel_border", 190)
            name_color = self._other_name_color(theme)
            bubble_x = area.x

        bubble = pygame.Rect(bubble_x, top, block.bubble_width, block.height)
        draw_panel(
            surface,
            bubble,
            theme,
            radius=min(12, bubble.w // 2, bubble.h // 2),
            fill=bubble_fill,
            border=bubble_border,
            border_width=1,
            shadow=False,
        )
        inner_x = bubble.x + _CHAT_BUBBLE_PAD_X
        text_y = bubble.y + _CHAT_BUBBLE_PAD_Y
        if block.header_height > 0:
            middle_y = text_y + block.header_height // 2
            if block.name:
                draw_text(
                    surface,
                    fonts,
                    block.name,
                    (inner_x, middle_y),
                    block.name_size,
                    name_color,
                    bold=True,
                    anchor="midleft",
                )
            if block.timestamp:
                timestamp_x = inner_x + block.name_width + (_CHAT_TS_GAP if block.name else 0)
                draw_text(
                    surface,
                    fonts,
                    block.timestamp,
                    (timestamp_x, middle_y),
                    block.timestamp_size,
                    theme.text_muted,
                    anchor="midleft",
                )
            if block.lines:
                text_y += block.header_height + _CHAT_HEADER_GAP
            else:
                text_y += block.header_height
        for index, line in enumerate(block.lines):
            if line:
                draw_text(
                    surface,
                    fonts,
                    line,
                    (inner_x, text_y + index * block.line_height),
                    block.font_size,
                    theme.text,
                )

    def draw(
        self,
        surface: pygame.Surface,
        theme: Theme,
        fonts: FontBook,
        rect: pygame.Rect | Sequence[int],
        *,
        title: str = "Чат",
        input_widget: TextInput | None = None,
        hint: str | None = None,
        empty_text: str = "Сообщений пока нет",
        font_size: int = 15,
    ) -> pygame.Rect | None:
        """Рисует чат в ``rect`` и возвращает прямоугольник поля ввода или ``None``.

        Сверху рисуются заголовок и (если задан) ``hint``, ниже — история
        сообщений с пузырями (свои — справа с акцентной подсветкой,
        собеседника — слева, системные — приглушённо по центру). Если
        передан ``input_widget``, внизу резервируется строка под него и поле
        рисуется через :meth:`TextInput.draw`; его прямоугольник и
        возвращается. При переполнении справа появляется тонкий скроллбар.
        """

        box = pygame.Rect(rect)
        if box.w <= 0 or box.h <= 0:
            return None
        try:
            fsize = max(10, int(font_size))
        except (TypeError, ValueError):
            fsize = 15
        draw_panel(surface, box, theme, radius=min(18, box.w // 2, box.h // 2), shadow=True)
        pad = _chat_pad(box)
        inner_x = box.x + pad
        inner_w = max(0, box.w - 2 * pad)
        inner_right = inner_x + inner_w
        title_text = str(title) if title else ""
        title_size = fsize + 2
        y = box.y + pad - 2
        if title_text and inner_w > 14:
            shown_title = fit_text(fonts, title_text, title_size, max(8, inner_w - 12), bold=True)
            title_height = fonts.measure("Ай", title_size, True)[1]
            bar_height = max(6, title_height - 6)
            pygame.draw.rect(
                surface,
                theme.accent,
                (inner_x, y + (title_height - bar_height) // 2, 3, bar_height),
                border_radius=2,
            )
            draw_text(
                surface,
                fonts,
                shown_title,
                (inner_x + 10, y),
                title_size,
                theme.text,
                bold=True,
            )
            y += title_height + 5
            _paint_rounded(
                surface,
                theme.rgba("panel_border", 150),
                pygame.Rect(inner_x, y, max(0, inner_right - inner_x), 1),
            )
            y += 6
        elif title_text:
            y += 4
        if hint and inner_w > 20:
            hint_size = max(10, fsize - 2)
            hint_lines = wrap_text(str(hint), fonts, hint_size, inner_w)
            hint_line_height = fonts.measure("Ай", hint_size)[1] + 2
            for index, line in enumerate(hint_lines):
                if line:
                    draw_text(
                        surface,
                        fonts,
                        line,
                        (inner_x, y + index * hint_line_height),
                        hint_size,
                        theme.text_muted,
                    )
            if hint_lines:
                y += len(hint_lines) * hint_line_height + 2
        area_top = y + 3
        bottom = box.bottom - pad

        input_rect: pygame.Rect | None = None
        if input_widget is not None and inner_w > 8:
            available_height = max(8, bottom - area_top)
            desired_height = _CHAT_INPUT_HEIGHT if box.h >= 220 else 30
            input_height = min(desired_height, available_height)
            input_box = pygame.Rect(inner_x, bottom - input_height, inner_w, input_height)
            drawn = input_widget.draw(surface, theme, fonts, input_box, font_size=max(12, fsize))
            input_rect = drawn if isinstance(drawn, pygame.Rect) else input_box
            if input_rect.w <= 0 or input_rect.h <= 0:
                input_rect = input_box
            bottom = input_rect.y - 6

        area = pygame.Rect(inner_x, area_top, inner_w, max(0, bottom - area_top))
        text_width = max(0, area.w - _CHAT_GUTTER)
        count = len(self.messages)
        if count == 0:
            if area.h > 0 and text_width > 0 and empty_text:
                self._draw_empty_text(surface, fonts, area, text_width, empty_text, fsize, theme)
            self.scroll.set_content(0.0, float(max(0, area.h)), stick_bottom=True)
            self.scroll.offset = 0.0
            self._follow_tail = True
            self._remember_geometry(box, area, input_rect, input_widget)
            return input_rect
        if area.h <= 0 or text_width < 24:
            # Слишком тесно для истории: ничего не рисуем, но состояние
            # прокрутки сохраняем до следующего полноценного кадра.
            self._remember_geometry(box, area, input_rect, input_widget)
            return input_rect

        blocks = self._ensure_layout(fonts, fsize, text_width)
        total_height = (
            _CHAT_CONTENT_PAD * 2 + sum(block.height for block in blocks) + _CHAT_BLOCK_GAP * max(0, len(blocks) - 1)
        )
        self.scroll.set_content(total_height, float(area.h), stick_bottom=self._follow_tail)
        self._follow_tail = self.scroll.offset >= self.scroll.max_offset - 0.5
        offset = self.scroll.offset

        previous_clip = surface.get_clip()
        clip = area.clip(previous_clip)
        block_top = area.y + _CHAT_CONTENT_PAD - offset
        if clip.w > 0 and clip.h > 0:
            surface.set_clip(clip)
            try:
                for block in blocks:
                    block_bottom = block_top + block.height
                    if block_bottom >= area.y - 2 and block_top <= area.bottom + 2:
                        self._draw_block(surface, theme, fonts, block, round(block_top), area, text_width)
                    block_top = block_bottom + _CHAT_BLOCK_GAP
            finally:
                surface.set_clip(previous_clip)

        if self.scroll.max_offset > 0.5:
            track = pygame.Rect(area.right - 6, area.y + 2, 6, max(1, area.h - 4))
            self.scroll.draw_scrollbar(surface, track, theme)
        self._remember_geometry(box, area, input_rect, input_widget)
        return input_rect

    # -- прокрутка --------------------------------------------------------

    def _messages_region(self, rect: pygame.Rect, input_widget: TextInput | None) -> pygame.Rect | None:
        """Область истории для колеса: из последней отрисовки или примерная."""

        has_input = input_widget is not None
        if (
            self._last_box is not None
            and self._last_messages is not None
            and rect == self._last_box
            and has_input == self._last_had_input
        ):
            return self._last_messages.copy()
        pad = _chat_pad(rect)
        top = rect.y + pad + 46
        bottom = rect.bottom - pad
        if input_widget is not None:
            widget_rect = getattr(input_widget, "rect", None)
            if isinstance(widget_rect, pygame.Rect) and widget_rect.h > 0 and rect.contains(widget_rect.center):
                bottom = min(bottom, widget_rect.top - 6)
        width = max(0, rect.w - 2 * pad)
        return pygame.Rect(rect.x + pad, top, width, max(0, bottom - top))

    def handle_wheel(
        self,
        event: pygame.event.Event,
        rect: pygame.Rect | Sequence[int],
        *,
        input_widget: TextInput | None = None,
    ) -> bool:
        """Прокручивает историю, если курсор над областью сообщений.

        ``rect`` — прямоугольник панели чата (тот же, что передавался в
        :meth:`draw`). Область поля ввода исключается. Возвращает ``True``,
        если событие колеса относилось к истории и было потреблено.
        """

        delta_lines = _wheel_delta_lines(event)
        if delta_lines is None or delta_lines == 0.0:
            return False
        pointer = _wheel_pointer(event)
        if pointer is None:
            return False
        box = pygame.Rect(rect)
        region = self._messages_region(box, input_widget)
        if region is None or region.w <= 0 or region.h <= 0:
            return False
        if not region.collidepoint(pointer):
            return False
        self.scroll.scroll(delta_lines, line_height=42.0)
        self._follow_tail = self.scroll.offset >= self.scroll.max_offset - 0.5
        return True


# ---------------------------------------------------------------------------
# Карты
# ---------------------------------------------------------------------------

_CARD_CACHE: OrderedDict[tuple[Any, ...], pygame.Surface] = OrderedDict()
_CARD_CACHE_LIMIT = 160


def clear_card_cache() -> None:
    """Очищает кэш отрисованных лиц и рубашек карт (например, при смене размера)."""

    _CARD_CACHE.clear()


def _card_scale(width: int, height: int) -> int:
    """Множитель суперсэмплинга для карты данного размера."""

    area = max(1, width) * max(1, height)
    if area <= 14000:
        return 3
    if area <= 65000:
        return 2
    return 1


def _fit_font_size(
    fonts: FontBook,
    text: str,
    size: int,
    max_width: float,
    max_height: float | None = None,
    *,
    bold: bool = False,
    symbols: bool = False,
    minimum: int = 6,
) -> int:
    """Уменьшает размер шрифта, пока строка не впишется в ограничения."""

    floor = max(1, int(minimum))
    current = max(floor, int(size))
    while current > floor:
        measured_width, measured_height = fonts.measure(text, current, bold, symbols)
        fits_width = measured_width <= max_width
        fits_height = max_height is None or measured_height <= max_height
        if fits_width and fits_height:
            break
        current -= 1
    return current


def _rounded_gradient(
    width: int,
    height: int,
    radius: int,
    top: Sequence[int],
    bottom: Sequence[int],
) -> pygame.Surface:
    """Возвращает поверхность с вертикальным градиентом и скруглёнными углами."""

    strip = pygame.Surface((1, 64))
    for row in range(64):
        pygame.draw.line(strip, _mix_color(top, bottom, row / 63.0), (0, row), (0, row))
    gradient = pygame.Surface((width, height), pygame.SRCALPHA)
    gradient.blit(pygame.transform.smoothscale(strip, (width, height)), (0, 0))
    mask = pygame.Surface((width, height), pygame.SRCALPHA)
    pygame.draw.rect(
        mask,
        (255, 255, 255, 255),
        (0, 0, width, height),
        border_radius=max(0, min(radius, width // 2, height // 2)),
    )
    gradient.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    return gradient


def _build_face(
    fonts: FontBook,
    theme: Theme,
    info: _CardInfo,
    width: int,
    height: int,
) -> pygame.Surface:
    """Рисует лицевую сторону карты при увеличенном масштабе и уменьшает её."""

    scale = _card_scale(width, height)
    W, H = width * scale, height * scale
    radius = max(1, min(W // 2, H // 2, round(min(width, height) * 0.085) * scale))
    canvas = _rounded_gradient(W, H, radius, theme.card_face, theme.card_face_alt)
    color = theme.card_red if info.suit.is_red else theme.card_black
    symbol = info.suit.symbol
    minimum = max(4, 2 * scale)
    rank_text = _rank_short(info.rank)

    # Угловой индекс: достоинство + масть; вторая копия повёрнута на 180°.
    rank_size = _fit_font_size(fonts, rank_text, max(minimum, int(H * 0.205)), W * 0.32, bold=True, minimum=minimum)
    rank_surface = fonts.render(rank_text, rank_size, color, bold=True)
    corner_suit_size = _fit_font_size(
        fonts, symbol, max(minimum, int(H * 0.17)), W * 0.28, symbols=True, minimum=minimum
    )
    corner_suit_surface = fonts.render(symbol, corner_suit_size, color, symbols=True)
    corner_gap = max(1, round(H * 0.004))
    group_width = max(1, max(rank_surface.get_width(), corner_suit_surface.get_width()))
    group_height = rank_surface.get_height() + corner_gap + corner_suit_surface.get_height()
    group = pygame.Surface((group_width, group_height), pygame.SRCALPHA)
    group.blit(rank_surface, ((group_width - rank_surface.get_width()) // 2, 0))
    group.blit(
        corner_suit_surface,
        (
            (group_width - corner_suit_surface.get_width()) // 2,
            rank_surface.get_height() + corner_gap,
        ),
    )
    left = round(W * 0.062)
    top = round(H * 0.038)
    canvas.blit(group, (left, top))
    rotated = pygame.transform.rotate(group, 180)
    canvas.blit(
        rotated,
        (
            W - left - rotated.get_width(),
            H - top - rotated.get_height(),
        ),
    )

    # Центральный рисунок.
    if info.rank in (11, 12, 13):
        letter = _rank_short(info.rank)
        letter_size = _fit_font_size(
            fonts,
            letter,
            max(minimum, int(H * 0.32)),
            W * 0.56,
            H * 0.40,
            bold=True,
            minimum=minimum,
        )
        letter_surface = fonts.render(letter, letter_size, color, bold=True)
        canvas.blit(letter_surface, letter_surface.get_rect(center=(W // 2, int(H * 0.415))))
        center_suit_size = _fit_font_size(
            fonts,
            symbol,
            max(minimum, int(H * 0.155)),
            W * 0.36,
            symbols=True,
            minimum=minimum,
        )
        center_suit = fonts.render(symbol, center_suit_size, color, symbols=True)
        suit_center_y = int(H * 0.675)
        canvas.blit(center_suit, center_suit.get_rect(center=(W // 2, suit_center_y)))
        ornament_length = round(W * 0.11)
        ornament_gap = center_suit.get_width() // 2 + round(W * 0.045)
        ornament_width = max(1, scale)
        left_end = W // 2 - ornament_gap
        right_start = W // 2 + ornament_gap
        if ornament_length >= 2 * scale and left_end - ornament_length > left * 2:
            pygame.draw.line(
                canvas,
                theme.card_border,
                (left_end - ornament_length, suit_center_y),
                (left_end, suit_center_y),
                ornament_width,
            )
            pygame.draw.line(
                canvas,
                theme.card_border,
                (right_start, suit_center_y),
                (right_start + ornament_length, suit_center_y),
                ornament_width,
            )
    else:
        center_size = _fit_font_size(
            fonts,
            symbol,
            max(minimum, int(H * 0.45)),
            W * 0.62,
            H * 0.54,
            symbols=True,
            minimum=minimum,
        )
        center_surface = fonts.render(symbol, center_size, color, symbols=True)
        canvas.blit(center_surface, center_surface.get_rect(center=(W // 2, int(H * 0.50))))

    border_width = max(1, round(min(width, height) * 0.012) * scale)
    border_width = min(border_width, max(1, min(W, H) // 4))
    pygame.draw.rect(
        canvas,
        (*theme.card_border, 255),
        (0, 0, W, H),
        width=border_width,
        border_radius=radius,
    )
    return pygame.transform.smoothscale(canvas, (width, height))


def _build_back(
    fonts: FontBook,
    theme: Theme,
    width: int,
    height: int,
) -> pygame.Surface:
    """Рисует рубашку карты: градиент, ромбическая сетка, эмблема и рамки."""

    scale = _card_scale(width, height)
    W, H = width * scale, height * scale
    radius = max(1, min(W // 2, H // 2, round(min(width, height) * 0.085) * scale))
    canvas = _rounded_gradient(W, H, radius, theme.card_back, theme.card_back_alt)
    min_side = min(W, H)
    line_width = max(1, round(min(width, height) * 0.012) * scale)

    # Ромбическая сетка внутри скруглённой внутренней области.
    inset = max(scale, round(min_side * 0.075))
    inner = pygame.Rect(inset, inset, max(1, W - 2 * inset), max(1, H - 2 * inset))
    inner_radius = max(1, radius - round(inset * 0.55))
    step = max(4 * scale, round(min_side * 0.105))
    pattern = pygame.Surface((W, H), pygame.SRCALPHA)
    lattice_color = with_alpha(theme.card_back_line, 50)
    lattice_width = max(1, scale)
    for offset in range(-H, W + step, step):
        pygame.draw.line(pattern, lattice_color, (offset, H), (offset + H, 0), lattice_width)
        pygame.draw.line(pattern, lattice_color, (offset, 0), (offset + H, H), lattice_width)
    mask = pygame.Surface((W, H), pygame.SRCALPHA)
    pygame.draw.rect(mask, (255, 255, 255, 255), inner, border_radius=inner_radius)
    pattern.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    canvas.blit(pattern, (0, 0))

    # Центральная эмблема-ромб с пикой.
    center_x, center_y = W // 2, H // 2
    half = round(min_side * 0.19)
    half = max(3 * scale, half)
    outer = [
        (center_x, center_y - half),
        (center_x + half, center_y),
        (center_x, center_y + half),
        (center_x - half, center_y),
    ]
    pygame.draw.polygon(canvas, (*theme.card_back_alt, 255), outer)
    pygame.draw.polygon(canvas, (*theme.card_back_line, 255), outer, max(1, line_width))
    inner_half = round(half * 0.80)
    inner_color = _mix_color(theme.card_back_line, theme.card_back_alt, 0.50)
    pygame.draw.polygon(
        canvas,
        inner_color,
        [
            (center_x, center_y - inner_half),
            (center_x + inner_half, center_y),
            (center_x, center_y + inner_half),
            (center_x - inner_half, center_y),
        ],
        max(1, round(scale * 0.7)),
    )
    symbol_size = _fit_font_size(
        fonts,
        "♠",
        max(5, int(half * 1.30)),
        half * 1.00,
        symbols=True,
        minimum=max(4, 2 * scale),
    )
    symbol_surface = fonts.render("♠", symbol_size, theme.card_back_line, symbols=True)
    canvas.blit(
        symbol_surface,
        symbol_surface.get_rect(center=(center_x, center_y - int(half * 0.03))),
    )

    # Маленькие ромбики-акценты по углам внутренней области.
    corner_half = max(scale + 1, round(min_side * 0.022))
    corner_offset = max(corner_half + scale, round(inset * 0.42))
    for corner_x, corner_y in (
        (inner.x + corner_offset, inner.y + corner_offset),
        (inner.right - corner_offset, inner.y + corner_offset),
        (inner.x + corner_offset, inner.bottom - corner_offset),
        (inner.right - corner_offset, inner.bottom - corner_offset),
    ):
        pygame.draw.polygon(
            canvas,
            (*theme.card_back_line, 255),
            [
                (corner_x, corner_y - corner_half),
                (corner_x + corner_half, corner_y),
                (corner_x, corner_y + corner_half),
                (corner_x - corner_half, corner_y),
            ],
        )

    # Рамки: внешняя декоративная, внутренняя тонкая и общий контур.
    frame_inset = max(scale, round(min_side * 0.035))
    frame = pygame.Rect(frame_inset, frame_inset, max(1, W - 2 * frame_inset), max(1, H - 2 * frame_inset))
    frame_radius = max(1, radius - round(frame_inset * 0.55))
    pygame.draw.rect(
        canvas,
        (*theme.card_back_line, 255),
        frame,
        width=max(1, line_width),
        border_radius=frame_radius,
    )
    pygame.draw.rect(
        canvas,
        inner_color,
        inner,
        width=max(1, round(scale * 0.8)),
        border_radius=inner_radius,
    )
    pygame.draw.rect(
        canvas,
        (*theme.card_back_line, 255),
        (0, 0, W, H),
        width=line_width,
        border_radius=radius,
    )
    return pygame.transform.smoothscale(canvas, (width, height))


def _face_surface(fonts: FontBook, theme: Theme, info: _CardInfo, width: int, height: int) -> pygame.Surface:
    """Возвращает кэшированное изображение лица карты."""

    key: tuple[Any, ...] = ("face", fonts, theme, info.rank, info.suit, width, height)
    cached = _CARD_CACHE.get(key)
    if cached is not None:
        _CARD_CACHE.move_to_end(key)
        return cached
    surface = _build_face(fonts, theme, info, width, height)
    return _lru_put(_CARD_CACHE, key, surface, _CARD_CACHE_LIMIT)


def _back_surface(fonts: FontBook, theme: Theme, width: int, height: int) -> pygame.Surface:
    """Возвращает кэшированное изображение рубашки карты."""

    key: tuple[Any, ...] = ("back", fonts, theme, width, height)
    cached = _CARD_CACHE.get(key)
    if cached is not None:
        _CARD_CACHE.move_to_end(key)
        return cached
    surface = _build_back(fonts, theme, width, height)
    return _lru_put(_CARD_CACHE, key, surface, _CARD_CACHE_LIMIT)


def draw_card(
    surface: pygame.Surface,
    fonts: FontBook,
    theme: Theme,
    rect: pygame.Rect | Sequence[int],
    card: Card | str | None,
    *,
    face_up: bool = True,
    selected: bool = False,
    highlighted: bool = False,
    hovered: bool = False,
    dimmed: bool = False,
    shadow: bool = True,
) -> None:
    """Рисует игральную карту в прямоугольнике ``rect``.

    :param card: :class:`Card`, строковый код (``"AS"``, ``"10H"``, ``"TH"``)
        или ``None``. Если ``face_up=False`` (или карта не распознана/``None``),
        рисуется рубашка.
    :param selected: акцентная рамка и мягкое свечение (карта уже приподнята
        экраном; сама функция прямоугольник не сдвигает).
    :param highlighted: яркая золотисто-акцентная рамка (например, карта,
        которой можно ходить).
    :param hovered: более яркая рамка и чуть более выраженная тень.
    :param dimmed: затемнение полупрозрачным оверлеем.
    :param shadow: рисовать ли мягкую тень.

    Изображения лиц/рубашек кэшируются по теме, размеру, карте и шрифтам
    (LRU до 160 записей); состояния (рамки, затемнение, тень) накладываются
    каждый раз заново, поэтому кэш не растёт от анимаций.
    """

    box = pygame.Rect(rect)
    if box.w <= 0 or box.h <= 0:
        return
    info: _CardInfo | None = None
    if face_up and card is not None:
        try:
            info = _parse_card(card)
        except ValueError:
            info = None
    radius = max(1, min(box.w // 2, box.h // 2, round(min(box.w, box.h) * 0.085)))

    if shadow:
        strength = 1.0 if (hovered or selected or highlighted) else 0.82
        _blit_shadow(surface, box, radius, theme, strength=strength, spread=6, offset_y=3)

    if selected:
        glow_color = theme.accent
        outer_glow = box.inflate(16, 16)
        _paint_rounded(
            surface,
            with_alpha(glow_color, 26),
            outer_glow,
            radius=min(radius + 8, outer_glow.w // 2, outer_glow.h // 2),
        )
        inner_glow = box.inflate(8, 8)
        _paint_rounded(
            surface,
            with_alpha(glow_color, 50),
            inner_glow,
            radius=min(radius + 4, inner_glow.w // 2, inner_glow.h // 2),
        )
    elif highlighted:
        highlight_glow = box.inflate(10, 10)
        _paint_rounded(
            surface,
            with_alpha(theme.glow, 46),
            highlight_glow,
            radius=min(radius + 5, highlight_glow.w // 2, highlight_glow.h // 2),
        )

    if info is not None:
        base = _face_surface(fonts, theme, info, box.w, box.h)
    else:
        base = _back_surface(fonts, theme, box.w, box.h)
    surface.blit(base, box.topleft)

    if dimmed:
        _paint_rounded(surface, with_alpha(theme.overlay, 158), box, radius=radius)

    edge_width = 3 if min(box.w, box.h) >= 46 else 2
    if selected:
        inner = box.inflate(-2, -2)
        pygame.draw.rect(
            surface,
            theme.accent,
            inner,
            width=edge_width,
            border_radius=max(1, min(radius - 1, inner.w // 2, inner.h // 2)),
        )
    elif highlighted:
        inner = box.inflate(-1, -1)
        pygame.draw.rect(
            surface,
            theme.glow,
            inner,
            width=edge_width,
            border_radius=max(1, min(radius, inner.w // 2, inner.h // 2)),
        )
    elif hovered:
        inner = box.inflate(-1, -1)
        base_border = theme.card_border if info is not None else theme.card_back_line
        hover_color = _mix_color(base_border, theme.accent, 0.50)
        pygame.draw.rect(
            surface,
            hover_color,
            inner,
            width=max(1, edge_width - 1),
            border_radius=max(1, min(radius, inner.w // 2, inner.h // 2)),
        )


def draw_card_slot_outline(
    surface: pygame.Surface,
    rect: pygame.Rect | Sequence[int],
    theme: Theme,
    *,
    kind: str = "empty",
) -> None:
    """Рисует контур слота под карту (место в раскладе, цель для клика).

    ``kind``: ``"empty"`` — приглушённый слот с плюсом; ``"target"`` /
    ``"valid"`` / ``"active"`` / ``"drop"`` — акцентная рамка; ``"invalid"`` /
    ``"blocked"`` / ``"attack"`` — красноватая рамка. Неизвестные значения
    рисуются как ``empty``.
    """

    box = pygame.Rect(rect)
    if box.w <= 0 or box.h <= 0:
        return
    key = str(kind).strip().lower() if isinstance(kind, str) else "empty"
    accent_kinds = {"target", "valid", "active", "drop"}
    danger_kinds = {"invalid", "blocked", "attack"}
    if key in accent_kinds:
        color: tuple[int, ...] = theme.accent
        fill: Any = theme.rgba("accent", 22)
    elif key in danger_kinds:
        color = theme.danger
        fill = theme.rgba("danger", 22)
    else:
        key = "empty"
        color = theme.glow
        fill = theme.rgba("glow", 18)
    radius = max(2, round(min(box.w, box.h) * 0.085))
    _paint_rounded(surface, fill, box, radius=radius)
    _paint_rounded(
        surface,
        color,
        box,
        radius=radius,
        width=2 if min(box.w, box.h) >= 46 else 1,
    )
    if key == "empty":
        arm = max(4, round(min(box.w, box.h) * 0.10))
        thickness = 2 if min(box.w, box.h) >= 46 else 1
        center_x, center_y = box.center
        horizontal = pygame.Rect(center_x - arm, center_y - thickness // 2, 2 * arm, thickness)
        vertical = pygame.Rect(center_x - thickness // 2, center_y - arm, thickness, 2 * arm)
        _paint_rounded(surface, with_alpha(color, 190), horizontal, radius=thickness // 2)
        _paint_rounded(surface, with_alpha(color, 190), vertical, radius=thickness // 2)
