"""Пользовательский интерфейс Durak LAN: темы, виджеты и примитивы отрисовки.

Пакет не инициализирует дисплей и не запускает игровой цикл. Удобные точки
входа::

    from durak_lan.ui import Button, FontBook, Theme, get_theme, draw_card
    from durak_lan.ui.themes import THEMES, THEME_ORDER, draw_background

Подмодули:

* :mod:`durak_lan.ui.themes` — палитры ``night``, ``light``, ``forest``,
  ``ruby``, функция :func:`~durak_lan.ui.themes.draw_background`;
* :mod:`durak_lan.ui.widgets` — шрифты, кнопки, поля ввода, чат, карты,
  прокрутка и вспомогательные утилиты.
"""

from __future__ import annotations

from .themes import (
    DEFAULT_THEME_KEY,
    RGB,
    RGBA,
    THEME_ORDER,
    THEME_SHORT_TITLES,
    THEMES,
    Theme,
    clear_background_cache,
    draw_background,
    get_theme,
    with_alpha,
)
from .widgets import (
    CARD_ASPECT,
    Button,
    ChatBox,
    ChatEntry,
    FontBook,
    ScrollState,
    TextInput,
    button_hover,
    clamp,
    clear_card_cache,
    draw_card,
    draw_card_slot_outline,
    draw_panel,
    draw_pill,
    draw_progress_bar,
    draw_text,
    draw_tooltip,
    ease_out_cubic,
    fit_text,
    format_card_name,
    format_card_short,
    lerp,
    wrap_text,
)

__all__ = [
    "CARD_ASPECT",
    "DEFAULT_THEME_KEY",
    "RGB",
    "RGBA",
    "THEMES",
    "THEME_ORDER",
    "THEME_SHORT_TITLES",
    "Button",
    "ChatBox",
    "ChatEntry",
    "FontBook",
    "ScrollState",
    "Theme",
    "TextInput",
    "button_hover",
    "clamp",
    "clear_background_cache",
    "clear_card_cache",
    "draw_background",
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
    "get_theme",
    "lerp",
    "with_alpha",
    "wrap_text",
]
