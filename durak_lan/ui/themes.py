"""Темы оформления и рисование фона для интерфейса Durak LAN.

Модуль не требует инициализированного дисплея: темы можно создавать и
читать без Pygame, а :func:`draw_background` рисует только на переданной
поверхности. Внешние изображения и шрифты не используются.

Публичный API:

* :class:`Theme` — неизменяемый набор цветов темы;
* ``THEMES``, ``THEME_ORDER``, ``THEME_SHORT_TITLES``, ``DEFAULT_THEME_KEY``;
* :func:`get_theme` — безопасное получение темы по ключу;
* :func:`with_alpha` — добавить альфа-канал к RGB-цвету;
* :func:`draw_background` — градиент, виньетка и деликатный узор из мастей.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import pygame

__all__ = [
    "DEFAULT_THEME_KEY",
    "RGB",
    "RGBA",
    "THEMES",
    "THEME_ORDER",
    "THEME_SHORT_TITLES",
    "Theme",
    "clear_background_cache",
    "draw_background",
    "get_theme",
    "with_alpha",
]

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]

#: Имена всех цветовых полей :class:`Theme` (в порядке объявления).
_COLOR_FIELD_NAMES: tuple[str, ...] = (
    "bg",
    "bg_deep",
    "panel",
    "panel_alt",
    "panel_border",
    "text",
    "text_muted",
    "text_faint",
    "accent",
    "accent_hover",
    "accent_text",
    "gold",
    "danger",
    "danger_hover",
    "danger_text",
    "success",
    "warning",
    "input_bg",
    "input_border",
    "input_focus",
    "overlay",
    "table_felt",
    "table_felt_dark",
    "table_edge",
    "table_line",
    "glow",
    "card_face",
    "card_face_alt",
    "card_border",
    "card_red",
    "card_black",
    "card_back",
    "card_back_alt",
    "card_back_line",
    "chip_bg",
    "chip_border",
    "shadow",
    "shadow_soft",
    "scrollbar",
    "scrollbar_hover",
)


def _alpha_byte(alpha: float) -> int:
    """Переводит альфу в байт 0..255.

    Дробное значение в диапазоне ``0.0..1.0`` трактуется как доля
    непрозрачности, всё остальное — как значение шкалы 0..255. Результат
    всегда ограничивается диапазоном.
    """

    value = float(alpha)
    if isinstance(alpha, float) and 0.0 <= value <= 1.0:
        value *= 255.0
    return max(0, min(255, round(value)))


def with_alpha(color: Sequence[int], alpha: float) -> RGBA:
    """Возвращает цвет ``(r, g, b)`` с добавленным альфа-каналом.

    :param color: RGB-кортеж (или pygame.Color, или любой срез из трёх чисел).
    :param alpha: 0..255; дробь ``0.0..1.0`` дополнительно трактуется как
        доля непрозрачности. Выходящие за диапазон значения ограничиваются.
    :raises ValueError: если в цвете меньше трёх компонент.
    """

    channels = tuple(int(channel) for channel in tuple(color)[:3])
    if len(channels) != 3:
        raise ValueError("Цвет должен содержать три компоненты RGB.")
    red, green, blue = channels
    return (red, green, blue, _alpha_byte(alpha))


@dataclass(frozen=True, slots=True)
class Theme:
    """Неизменяемый набор цветов одного оформления интерфейса.

    Все цветовые поля — кортежи RGB из трёх целых чисел 0..255. Экземпляр
    заморожен (``frozen=True``), поэтому его можно безопасно использовать
    как ключ кэша и передавать между потоками/экранами. Для получения
    полупрозрачного варианта цвета используйте :meth:`rgba` или
    :func:`with_alpha`.
    """

    key: str
    title: str
    is_dark: bool
    bg: RGB
    bg_deep: RGB
    panel: RGB
    panel_alt: RGB
    panel_border: RGB
    text: RGB
    text_muted: RGB
    text_faint: RGB
    accent: RGB
    accent_hover: RGB
    accent_text: RGB
    gold: RGB
    danger: RGB
    danger_hover: RGB
    danger_text: RGB
    success: RGB
    warning: RGB
    input_bg: RGB
    input_border: RGB
    input_focus: RGB
    overlay: RGB
    table_felt: RGB
    table_felt_dark: RGB
    table_edge: RGB
    table_line: RGB
    glow: RGB
    card_face: RGB
    card_face_alt: RGB
    card_border: RGB
    card_red: RGB
    card_black: RGB
    card_back: RGB
    card_back_alt: RGB
    card_back_line: RGB
    chip_bg: RGB
    chip_border: RGB
    shadow: RGB
    shadow_soft: RGB
    scrollbar: RGB
    scrollbar_hover: RGB

    def __post_init__(self) -> None:
        """Проверяет и нормализует цвета (списки превращаются в кортежи)."""

        if not isinstance(self.key, str) or not self.key:
            raise ValueError("Ключ темы должен быть непустой строкой.")
        if not isinstance(self.title, str):
            raise TypeError("Название темы должно быть строкой.")
        if not isinstance(self.is_dark, bool):
            raise TypeError("Признак is_dark должен быть bool.")
        for name in _COLOR_FIELD_NAMES:
            value = getattr(self, name)
            try:
                items = tuple(value)
            except TypeError as exc:
                raise TypeError(f"Цвет темы {name!r} должен быть последовательностью.") from exc
            if len(items) != 3:
                raise ValueError(f"Цвет темы {name!r} должен содержать три компоненты RGB.")
            normalized: list[int] = []
            for channel in items:
                if isinstance(channel, bool) or not isinstance(channel, int):
                    raise TypeError(f"Компонента цвета {name!r} должна быть целым числом.")
                if not 0 <= channel <= 255:
                    raise ValueError(f"Компонента цвета {name!r} вне диапазона 0..255.")
                normalized.append(channel)
            object.__setattr__(self, name, tuple(normalized))

    def rgba(self, name: str, alpha: float = 255) -> RGBA:
        """Возвращает цветовое поле темы с заданной прозрачностью.

        :param name: имя цветового поля, например ``"accent"`` или ``"panel"``.
        :param alpha: 0..255 (или дробь 0.0..1.0 как доля непрозрачности).
        :raises ValueError: если поле не является цветом темы.
        """

        if name not in _COLOR_FIELD_NAMES:
            raise ValueError(f"У темы нет цветового поля {name!r}.")
        return with_alpha(getattr(self, name), alpha)


THEMES: dict[str, Theme] = {
    "night": Theme(
        key="night",
        title="Синий графит",
        is_dark=True,
        bg=(13, 18, 30),
        bg_deep=(7, 11, 20),
        panel=(24, 32, 48),
        panel_alt=(34, 44, 66),
        panel_border=(58, 73, 102),
        text=(238, 242, 250),
        text_muted=(170, 184, 207),
        text_faint=(118, 134, 160),
        accent=(234, 184, 96),
        accent_hover=(247, 205, 124),
        accent_text=(28, 22, 10),
        gold=(241, 198, 108),
        danger=(186, 58, 72),
        danger_hover=(198, 64, 78),
        danger_text=(255, 246, 240),
        success=(88, 198, 144),
        warning=(240, 192, 92),
        input_bg=(15, 21, 35),
        input_border=(63, 80, 110),
        input_focus=(234, 184, 96),
        overlay=(4, 7, 13),
        table_felt=(26, 88, 72),
        table_felt_dark=(15, 56, 46),
        table_edge=(78, 48, 27),
        table_line=(96, 142, 122),
        glow=(252, 214, 134),
        card_face=(250, 246, 236),
        card_face_alt=(240, 234, 220),
        card_border=(206, 197, 178),
        card_red=(196, 44, 52),
        card_black=(30, 34, 44),
        card_back=(38, 66, 128),
        card_back_alt=(27, 47, 98),
        card_back_line=(214, 180, 106),
        chip_bg=(38, 50, 74),
        chip_border=(70, 88, 120),
        shadow=(0, 0, 0),
        shadow_soft=(3, 6, 12),
        scrollbar=(70, 86, 114),
        scrollbar_hover=(106, 126, 158),
    ),
    "light": Theme(
        key="light",
        title="Бумага и изумруд",
        is_dark=False,
        bg=(242, 237, 224),
        bg_deep=(226, 218, 199),
        panel=(252, 249, 242),
        panel_alt=(239, 233, 219),
        panel_border=(200, 190, 170),
        text=(34, 42, 44),
        text_muted=(80, 92, 92),
        text_faint=(121, 130, 125),
        accent=(17, 116, 98),
        accent_hover=(12, 96, 82),
        accent_text=(250, 250, 244),
        gold=(196, 146, 48),
        danger=(178, 48, 52),
        danger_hover=(154, 36, 42),
        danger_text=(255, 248, 242),
        success=(24, 124, 84),
        warning=(150, 96, 10),
        input_bg=(255, 253, 248),
        input_border=(194, 183, 162),
        input_focus=(17, 116, 98),
        overlay=(28, 32, 30),
        table_felt=(14, 54, 43),
        table_felt_dark=(10, 40, 32),
        table_edge=(124, 86, 52),
        table_line=(128, 172, 150),
        glow=(244, 206, 120),
        card_face=(255, 252, 246),
        card_face_alt=(245, 239, 226),
        card_border=(198, 188, 170),
        card_red=(194, 40, 48),
        card_black=(34, 38, 46),
        card_back=(28, 108, 98),
        card_back_alt=(18, 78, 72),
        card_back_line=(232, 206, 140),
        chip_bg=(233, 227, 212),
        chip_border=(196, 186, 164),
        shadow=(66, 54, 38),
        shadow_soft=(84, 72, 52),
        scrollbar=(176, 166, 145),
        scrollbar_hover=(138, 128, 108),
    ),
    "forest": Theme(
        key="forest",
        title="Изумрудный лес",
        is_dark=True,
        bg=(9, 26, 22),
        bg_deep=(4, 16, 13),
        panel=(15, 42, 34),
        panel_alt=(23, 58, 47),
        panel_border=(47, 92, 75),
        text=(237, 239, 220),
        text_muted=(166, 187, 163),
        text_faint=(109, 135, 116),
        accent=(228, 188, 100),
        accent_hover=(244, 210, 128),
        accent_text=(24, 30, 18),
        gold=(236, 198, 110),
        danger=(172, 58, 54),
        danger_hover=(184, 68, 62),
        danger_text=(250, 242, 228),
        success=(118, 196, 124),
        warning=(234, 180, 82),
        input_bg=(9, 32, 25),
        input_border=(52, 95, 77),
        input_focus=(228, 188, 100),
        overlay=(2, 10, 8),
        table_felt=(20, 92, 66),
        table_felt_dark=(9, 54, 39),
        table_edge=(80, 50, 27),
        table_line=(96, 146, 120),
        glow=(252, 220, 146),
        card_face=(250, 246, 233),
        card_face_alt=(240, 233, 215),
        card_border=(200, 190, 166),
        card_red=(188, 42, 46),
        card_black=(24, 32, 30),
        card_back=(22, 86, 64),
        card_back_alt=(12, 56, 42),
        card_back_line=(226, 192, 112),
        chip_bg=(26, 62, 50),
        chip_border=(58, 104, 82),
        shadow=(0, 0, 0),
        shadow_soft=(1, 10, 7),
        scrollbar=(56, 98, 78),
        scrollbar_hover=(96, 138, 108),
    ),
    "ruby": Theme(
        key="ruby",
        title="Рубиновый клуб",
        is_dark=True,
        bg=(30, 11, 20),
        bg_deep=(17, 5, 11),
        panel=(49, 19, 29),
        panel_alt=(64, 26, 38),
        panel_border=(108, 50, 62),
        text=(248, 238, 224),
        text_muted=(208, 174, 166),
        text_faint=(152, 113, 114),
        accent=(236, 205, 160),
        accent_hover=(250, 224, 186),
        accent_text=(52, 22, 20),
        gold=(225, 176, 96),
        danger=(188, 48, 64),
        danger_hover=(202, 60, 76),
        danger_text=(255, 246, 236),
        success=(132, 196, 140),
        warning=(234, 184, 96),
        input_bg=(38, 14, 23),
        input_border=(112, 54, 66),
        input_focus=(236, 205, 160),
        overlay=(10, 2, 7),
        table_felt=(86, 27, 41),
        table_felt_dark=(54, 13, 25),
        table_edge=(58, 34, 20),
        table_line=(146, 84, 92),
        glow=(255, 214, 148),
        card_face=(252, 245, 232),
        card_face_alt=(242, 231, 212),
        card_border=(202, 183, 160),
        card_red=(184, 34, 46),
        card_black=(32, 26, 30),
        card_back=(112, 34, 52),
        card_back_alt=(78, 20, 36),
        card_back_line=(230, 190, 122),
        chip_bg=(66, 28, 40),
        chip_border=(112, 56, 68),
        shadow=(0, 0, 0),
        shadow_soft=(12, 2, 7),
        scrollbar=(106, 58, 70),
        scrollbar_hover=(146, 90, 100),
    ),
}

#: Ключи тем в порядке, удобном для переключателя в интерфейсе.
THEME_ORDER: tuple[str, ...] = tuple(THEMES)

#: Тема по умолчанию.
DEFAULT_THEME_KEY = "night"

#: Короткие русские подписи для свотчей и компактных переключателей.
THEME_SHORT_TITLES: dict[str, str] = {
    "night": "Ночь",
    "light": "Свет",
    "forest": "Лес",
    "ruby": "Рубин",
}


def get_theme(key: str | None) -> Theme:
    """Возвращает тему по ключу; неизвестный ключ или ``None`` — тема ``night``."""

    theme = THEMES.get(key) if isinstance(key, str) else None
    if theme is None:
        theme = THEMES[DEFAULT_THEME_KEY]
    return theme


# ---------------------------------------------------------------------------
# Фон
# ---------------------------------------------------------------------------

_BACKGROUND_CACHE: OrderedDict[tuple[object, ...], pygame.Surface] = OrderedDict()
_BACKGROUND_CACHE_LIMIT = 4


def clear_background_cache() -> None:
    """Очищает кэш фонов (полезно после смены разрешения или в тестах)."""

    _BACKGROUND_CACHE.clear()


def _mix(first: RGB, second: RGB, amount: float) -> RGB:
    """Линейно смешивает два RGB-цвета: ``amount=0`` — первый, ``1`` — второй."""

    t = max(0.0, min(1.0, float(amount)))
    return (
        round(first[0] + (second[0] - first[0]) * t),
        round(first[1] + (second[1] - first[1]) * t),
        round(first[2] + (second[2] - first[2]) * t),
    )


def _draw_heart(layer: pygame.Surface, color: RGBA, cx: float, cy: float, size: float) -> None:
    """Рисует силуэт червы из двух кругов и пятиугольного острия."""

    radius = max(1, int(size * 0.29))
    pygame.draw.circle(layer, color, (int(cx - size * 0.24), int(cy - size * 0.16)), radius)
    pygame.draw.circle(layer, color, (int(cx + size * 0.24), int(cy - size * 0.16)), radius)
    pygame.draw.polygon(
        layer,
        color,
        [
            (cx - size * 0.50, cy - size * 0.02),
            (cx + size * 0.50, cy - size * 0.02),
            (cx + size * 0.30, cy + size * 0.26),
            (cx, cy + size * 0.58),
            (cx - size * 0.30, cy + size * 0.26),
        ],
    )


def _draw_diamond(layer: pygame.Surface, color: RGBA, cx: float, cy: float, size: float) -> None:
    """Рисует силуэт бубны."""

    pygame.draw.polygon(
        layer,
        color,
        [
            (cx, cy - size * 0.60),
            (cx + size * 0.46, cy),
            (cx, cy + size * 0.60),
            (cx - size * 0.46, cy),
        ],
    )


def _draw_spade(layer: pygame.Surface, color: RGBA, cx: float, cy: float, size: float) -> None:
    """Рисует силуэт пики."""

    radius = max(1, int(size * 0.28))
    pygame.draw.polygon(
        layer,
        color,
        [
            (cx, cy - size * 0.62),
            (cx - size * 0.50, cy + size * 0.20),
            (cx + size * 0.50, cy + size * 0.20),
        ],
    )
    pygame.draw.circle(layer, color, (int(cx - size * 0.25), int(cy + size * 0.06)), radius)
    pygame.draw.circle(layer, color, (int(cx + size * 0.25), int(cy + size * 0.06)), radius)
    pygame.draw.polygon(
        layer,
        color,
        [
            (cx, cy + size * 0.14),
            (cx + size * 0.16, cy + size * 0.58),
            (cx - size * 0.16, cy + size * 0.58),
        ],
    )


def _draw_club(layer: pygame.Surface, color: RGBA, cx: float, cy: float, size: float) -> None:
    """Рисует силуэт трефы."""

    radius = max(1, int(size * 0.23))
    pygame.draw.circle(layer, color, (int(cx), int(cy - size * 0.28)), radius)
    pygame.draw.circle(layer, color, (int(cx - size * 0.28), int(cy + size * 0.04)), radius)
    pygame.draw.circle(layer, color, (int(cx + size * 0.28), int(cy + size * 0.04)), radius)
    pygame.draw.polygon(
        layer,
        color,
        [
            (cx, cy + size * 0.02),
            (cx + size * 0.14, cy + size * 0.56),
            (cx - size * 0.14, cy + size * 0.56),
        ],
    )


def _build_background(size: tuple[int, int], theme: Theme) -> pygame.Surface:
    """Создаёт (один раз) фоновое изображение для размера и палитры."""

    width, height = size
    minimum = max(1, min(width, height))

    # 1. Вертикальный градиент: чуть высветленный верх -> глубокий низ.
    top = _mix(theme.bg, (255, 255, 255), 0.035 if theme.is_dark else 0.35)
    bottom = theme.bg_deep
    strip = pygame.Surface((1, 64))
    for row in range(64):
        pygame.draw.line(strip, _mix(top, bottom, row / 63.0), (0, row), (0, row))
    background = pygame.transform.smoothscale(strip, (width, height))

    # 2. Мягкая виньетка: считаем в маленьком буфере и растягиваем.
    vw, vh = 64, 36
    vignette = pygame.Surface((vw, vh), pygame.SRCALPHA)
    maximum_alpha = 100 if theme.is_dark else 38
    for y in range(vh):
        dy = (y + 0.5) / vh - 0.5
        for x in range(vw):
            dx = (x + 0.5) / vw - 0.5
            radius = math.sqrt(dx * dx + dy * dy) / 0.70710678
            t = max(0.0, min(1.0, (radius - 0.50) / 0.50))
            alpha = round(maximum_alpha * t * t * (3.0 - 2.0 * t))
            if alpha > 0:
                vignette.set_at((x, y), (*theme.shadow, alpha))
    background.blit(pygame.transform.smoothscale(vignette, (width, height)), (0, 0))

    # 3. Деликатный узор: диагональная сетка, кольца и крупные масти.
    decor = pygame.Surface((width, height), pygame.SRCALPHA)
    lattice_color = with_alpha(theme.accent, 9 if theme.is_dark else 7)
    step = max(48, min(140, int(minimum * 0.11)))
    for x in range(-height, width + step, step):
        pygame.draw.line(decor, lattice_color, (x, height), (x + height, 0), 1)

    ring_color = with_alpha(theme.accent, 20 if theme.is_dark else 16)
    ring_width = max(1, minimum // 420)
    pygame.draw.circle(
        decor,
        ring_color,
        (int(width * 0.92), int(height * 0.10)),
        int(minimum * 0.42),
        ring_width,
    )
    pygame.draw.circle(
        decor,
        ring_color,
        (int(width * 0.92), int(height * 0.10)),
        int(minimum * 0.29),
        ring_width,
    )
    pygame.draw.circle(
        decor,
        ring_color,
        (int(width * 0.04), int(height * 0.96)),
        int(minimum * 0.34),
        ring_width,
    )

    suit_color = with_alpha(theme.accent, 22 if theme.is_dark else 13)
    _draw_spade(decor, suit_color, width * 0.88, height * 0.20, minimum * 0.40)
    _draw_diamond(decor, suit_color, width * 0.77, height * 0.74, minimum * 0.22)
    _draw_club(decor, suit_color, width * 0.94, height * 0.88, minimum * 0.28)
    _draw_heart(decor, suit_color, width * 0.07, height * 0.92, minimum * 0.34)

    background.blit(decor, (0, 0))
    return background


def draw_background(surface: pygame.Surface, theme: Theme) -> None:
    """Рисует фон во весь экран: градиент, виньетку и узор из карточных мастей.

    Изображение строится один раз для пары «размер поверхности + палитра»
    и кэшируется (до четырёх вариантов), поэтому повторные вызовы — это
    один ``blit``. Внешние ассеты и шрифты не нужны; узор намеренно
    полупрозрачный (около 5–9% непрозрачности), чтобы не мешать тексту.

    :param surface: любая поверхность Pygame (обычно экран).
    :param theme: тема, задающая палитру фона.
    """

    width, height = surface.get_size()
    if width <= 0 or height <= 0:
        return
    key: tuple[object, ...] = (
        width,
        height,
        theme.bg,
        theme.bg_deep,
        theme.accent,
        theme.shadow,
        theme.is_dark,
    )
    cached = _BACKGROUND_CACHE.get(key)
    if cached is None:
        cached = _build_background((width, height), theme)
        _BACKGROUND_CACHE[key] = cached
        while len(_BACKGROUND_CACHE) > _BACKGROUND_CACHE_LIMIT:
            _BACKGROUND_CACHE.popitem(last=False)
    else:
        _BACKGROUND_CACHE.move_to_end(key)
    surface.blit(cached, (0, 0))
