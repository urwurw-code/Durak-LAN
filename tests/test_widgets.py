"""Headless-тесты тем и виджетов Durak LAN.

Дисплей и звук поднимаются с dummy-драйверами SDL, поэтому тесты подходят
для CI без монитора. Проверяются публичный API, контраст тем, отрисовка
карт/кнопок/чата и обработка событий полем ввода.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402
import pytest  # noqa: E402

from durak_lan import ui as ui_package  # noqa: E402
from durak_lan.engine.cards import RANKS_36, RANKS_52, SUITS, Card, Suit  # noqa: E402
from durak_lan.ui import themes as themes_module  # noqa: E402
from durak_lan.ui import widgets as w  # noqa: E402
from durak_lan.ui.themes import (  # noqa: E402
    DEFAULT_THEME_KEY,
    THEME_ORDER,
    THEME_SHORT_TITLES,
    THEMES,
    Theme,
    get_theme,
    with_alpha,
)

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_THEME_FIELDS = {
    "key",
    "title",
    "is_dark",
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
}

THEME_COLOR_FIELDS = (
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

BUTTON_STYLES = ("primary", "secondary", "ghost", "danger", "gold", "chip", "tab")


# ---------------------------------------------------------------------------
# Вспомогательные функции тестов
# ---------------------------------------------------------------------------


def _luminance(color: tuple[int, int, int]) -> float:
    """Относительная яркость цвета по WCAG 2.x."""

    def linear(channel: int) -> float:
        value = channel / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(channel) for channel in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    """Контраст двух цветов по WCAG."""

    light = max(_luminance(first), _luminance(second))
    dark = min(_luminance(first), _luminance(second))
    return (light + 0.05) / (dark + 0.05)


def snapshot(surface: pygame.Surface) -> bytes:
    """Снимок пикселей поверхности для сравнения «до/после»."""

    return pygame.image.tobytes(surface, "RGB")


def make_surface(size: tuple[int, int] = (800, 600), background: tuple[int, int, int] = (0, 0, 0)) -> pygame.Surface:
    """Непрозрачная поверхность, имитирующая экран."""

    surface = pygame.Surface(size)
    surface.fill(background)
    return surface


def text_event(text: str) -> pygame.event.Event:
    """Событие TEXTINPUT."""

    return pygame.event.Event(pygame.TEXTINPUT, {"text": text})


def key_event(key: int, modifiers: int = 0, unicode_text: str = "") -> pygame.event.Event:
    """Событие KEYDOWN с заданными клавишей, модификаторами и символом."""

    return pygame.event.Event(
        pygame.KEYDOWN,
        {"key": key, "mod": modifiers, "unicode": unicode_text, "scancode": 0},
    )


def wheel_button_event(button: int, pos: tuple[int, int]) -> pygame.event.Event:
    """Устаревшее событие колеса (кнопки 4/5) с позицией курсора."""

    return pygame.event.Event(pygame.MOUSEBUTTONDOWN, {"button": button, "pos": pos})


def mousewheel_event(delta: float = 1.0) -> pygame.event.Event:
    """Современное событие MOUSEWHEEL с положительной дельтой (вверх)."""

    return pygame.event.Event(
        pygame.MOUSEWHEEL,
        {"x": 0, "y": int(delta), "flipped": False, "which": 0, "precise_x": 0.0, "precise_y": delta},
    )


@pytest.fixture(scope="session", autouse=True)
def _pygame_session():
    """Один раз поднимает dummy-дисплей на всю сессию тестов модуля."""

    pygame.display.init()
    try:
        pygame.display.set_mode((1024, 768))
    except pygame.error:
        pass
    yield
    pygame.display.quit()


@pytest.fixture(scope="session")
def fonts(_pygame_session) -> w.FontBook:  # noqa: ARG001 - фикстура-зависимость
    """Общий FontBook (дорогой при создании, потокобезопасен для чтения)."""

    return w.FontBook()


# ---------------------------------------------------------------------------
# Темы
# ---------------------------------------------------------------------------


def test_theme_registry_and_exports():
    assert DEFAULT_THEME_KEY == "night"
    assert list(THEME_ORDER) == list(THEMES)
    assert THEME_ORDER[:4] == ("night", "light", "forest", "ruby")
    assert len(THEMES) >= 4
    assert set(THEME_SHORT_TITLES) == set(THEME_ORDER)
    assert [THEME_SHORT_TITLES[key] for key in ("night", "light", "forest", "ruby")] == [
        "Ночь",
        "Свет",
        "Лес",
        "Рубин",
    ]
    assert get_theme("night") is THEMES["night"]
    assert get_theme(None) is THEMES["night"]
    assert get_theme("no-such-theme") is THEMES["night"]
    assert get_theme("") is THEMES["night"]
    assert get_theme("light") is THEMES["light"]
    for key, theme in THEMES.items():
        assert isinstance(theme, Theme)
        assert theme.key == key
        assert isinstance(theme.title, str) and theme.title
        assert isinstance(theme.is_dark, bool)
        names = {field.name for field in dataclasses.fields(Theme)}
        assert REQUIRED_THEME_FIELDS <= names
    assert THEMES["night"].is_dark is True
    assert THEMES["light"].is_dark is False
    assert THEMES["forest"].is_dark is True
    assert THEMES["ruby"].is_dark is True
    # Палитры визуально различимы, а не копии друг друга.
    assert len({theme.bg for theme in THEMES.values()}) == len(THEMES)
    assert len({theme.accent for theme in THEMES.values()}) == len(THEMES)
    assert len({theme.table_felt for theme in THEMES.values()}) == len(THEMES)


@pytest.mark.parametrize("key", THEME_ORDER)
def test_theme_palette_is_valid_and_readable(key: str):
    theme = THEMES[key]
    for name in THEME_COLOR_FIELDS:
        value = getattr(theme, name)
        assert isinstance(value, tuple) and len(value) == 3, name
        assert all(type(channel) is int and 0 <= channel <= 255 for channel in value), name
    readable_pairs = [
        ("text", "panel"),
        ("text", "panel_alt"),
        ("text", "input_bg"),
        ("text", "bg"),
        ("text", "chip_bg"),
        ("text_muted", "panel"),
        ("text_muted", "panel_alt"),
        ("accent_text", "accent"),
        ("accent_text", "accent_hover"),
        ("danger_text", "danger"),
        ("danger_text", "danger_hover"),
        ("accent", "panel"),
        ("accent", "panel_alt"),
        ("success", "panel"),
        ("warning", "panel"),
        ("card_red", "card_face"),
        ("card_black", "card_face"),
        ("card_red", "card_face_alt"),
        ("card_black", "card_face_alt"),
    ]
    for foreground, background in readable_pairs:
        ratio = _contrast(getattr(theme, foreground), getattr(theme, background))
        assert ratio >= 4.5, f"{key}: {foreground} на {background} = {ratio:.2f}"
    # Белая карта хорошо выделяется на сукне, а тёмный текст читается на золоте.
    assert _contrast(theme.card_face, theme.table_felt) >= 3.0
    assert _contrast((32, 24, 12), theme.gold) >= 4.5


def test_theme_is_frozen_and_normalizes_colors():
    theme = THEMES["night"]
    assert dataclasses.is_dataclass(Theme)
    with pytest.raises(dataclasses.FrozenInstanceError):
        theme.text = (1, 2, 3)
    assert hash(theme) == hash(THEMES["night"])
    assert dataclasses.replace(theme, text=[1, 2, 3]).text == (1, 2, 3)
    for bad, expected in (
        ((1, 2), ValueError),
        ((1, 2, 300), ValueError),
        ((1, 2, "x"), TypeError),
        ("red", TypeError),
    ):
        with pytest.raises(expected):
            dataclasses.replace(theme, text=bad)
    with pytest.raises(ValueError):
        dataclasses.replace(theme, key="")
    with pytest.raises(TypeError):
        dataclasses.replace(theme, is_dark=1)


def test_alpha_helpers_and_theme_rgba():
    theme = THEMES["forest"]
    assert with_alpha((10, 20, 30), 128) == (10, 20, 30, 128)
    assert with_alpha([1, 2, 3], 0.5) == (1, 2, 3, 128)
    assert with_alpha((1, 2, 3, 4), 7) == (1, 2, 3, 7)
    assert with_alpha((1, 2, 3), 0.0) == (1, 2, 3, 0)
    assert with_alpha((1, 2, 3), 999) == (1, 2, 3, 255)
    assert with_alpha((1, 2, 3), -5) == (1, 2, 3, 0)
    with pytest.raises(ValueError):
        with_alpha((1, 2), 128)
    assert theme.rgba("accent", 128) == (*theme.accent, 128)
    assert theme.rgba("panel") == (*theme.panel, 255)
    assert theme.rgba("panel", 0.5) == (*theme.panel, 128)
    assert theme.rgba("panel", 0.0) == (*theme.panel, 0)
    with pytest.raises(ValueError):
        theme.rgba("key", 128)
    with pytest.raises(ValueError):
        theme.rgba("no_such_color", 128)


# ---------------------------------------------------------------------------
# Фон
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", THEME_ORDER)
def test_draw_background_all_themes(key: str):
    theme = THEMES[key]
    surface = pygame.Surface((320, 200))
    surface.fill((255, 0, 255))
    result = themes_module.draw_background(surface, theme)
    assert result is None
    first = snapshot(surface)
    assert surface.get_at((0, 0))[:3] != (255, 0, 255)
    assert surface.get_at((160, 100))[:3] != (255, 0, 255)
    colors = {tuple(surface.get_at((x, y))[:3]) for x in range(0, 320, 16) for y in range(0, 200, 12)}
    assert len(colors) >= 8, "фон должен содержать градиент и узор, а не одну заливку"
    themes_module.draw_background(surface, theme)
    assert snapshot(surface) == first, "повторная отрисовка должна быть детерминированной"


def test_background_handles_tiny_and_odd_sizes():
    for size in ((1, 1), (2, 3), (17, 5), (64, 48), (333, 77)):
        surface = make_surface(size, (10, 20, 30))
        themes_module.draw_background(surface, THEMES["night"])
        assert surface.get_size() == size
    themes_module.clear_background_cache()
    surface = make_surface((120, 80), (0, 0, 0))
    themes_module.draw_background(surface, THEMES["forest"])
    first = snapshot(surface)
    themes_module.clear_background_cache()
    themes_module.draw_background(surface, THEMES["forest"])
    assert snapshot(surface) == first


def test_background_cache_is_bounded():
    themes_module.clear_background_cache()
    for index in range(7):
        surface = make_surface((70 + index, 45), (0, 0, 0))
        themes_module.draw_background(surface, THEMES["ruby"])
    assert len(themes_module._BACKGROUND_CACHE) <= themes_module._BACKGROUND_CACHE_LIMIT == 4
    themes_module.clear_background_cache()
    assert not themes_module._BACKGROUND_CACHE


# ---------------------------------------------------------------------------
# Шрифты, перенос и подписи карт
# ---------------------------------------------------------------------------


def test_fontbook_get_covers_cyrillic_and_suits(fonts: w.FontBook):
    regular = fonts.get(20)
    assert isinstance(regular, pygame.font.Font)
    assert fonts.get(20) is regular
    assert fonts.get(20, bold=True) is fonts.get(20, bold=True)
    assert fonts.get(20, symbols=True) is fonts.get(20, symbols=True)
    assert fonts.get(1).get_height() >= 1
    assert all(metric is not None for metric in regular.metrics("Дурак"))
    symbol_font = fonts.get(20, symbols=True)
    assert all(metric is not None for metric in symbol_font.metrics("♠♣♦♥"))
    # Символьный шрифт и основной не обязаны совпадать, но оба должны работать.
    probe = fonts.render("Туз ♠ Дама ♦", 22, (230, 230, 230))
    assert probe.get_width() > 0 and probe.get_height() > 0


def test_fontbook_render_measure_and_cache(fonts: w.FontBook):
    for text in ("Привет, Дурак!", "Туз ♠", "A♠B♥C", "", "  "):
        rendered = fonts.render(text, 24, (240, 241, 242))
        assert isinstance(rendered, pygame.Surface)
        assert rendered.get_size() == fonts.measure(text, 24)
    cached = fonts.render("Кэш", 18, [1, 2, 3])
    assert cached is fonts.render("Кэш", 18, (1, 2, 3))
    assert fonts.render("Кэш", 18, "white") is fonts.render("Кэш", 18, (255, 255, 255))
    assert fonts.render("Кэш", 18, (1, 2, 3), bold=True) is not cached
    assert fonts.render("Кэш", 18, (1, 2, 3), symbols=True) is not cached
    assert fonts.render("Кэш", 18, (1, 2, 3, 10)) is cached
    with pytest.raises(ValueError):
        fonts.render("Кэш", 18, (1, 2))
    mixed_width, mixed_height = fonts.measure("A♠B♥C", 24)
    assert mixed_width == fonts.render("A♠B♥C", 24, (255, 255, 255)).get_width()
    assert mixed_height == fonts.render("A♠B♥C", 24, (255, 255, 255)).get_height()


def test_fontbook_render_cache_is_bounded(fonts: w.FontBook):
    for index in range(w._RENDER_CACHE_LIMIT + 30):
        fonts.render(f"строка кэша {index}", 11, (250, 250, 250))
    assert len(fonts._render_cache) <= w._RENDER_CACHE_LIMIT


def test_wrap_text_words_newlines_and_long_words(fonts: w.FontBook):
    assert w.wrap_text("", fonts, 16, 200) == []
    phrase = "Привет мир, это тест переноса текста"
    lines = w.wrap_text(phrase, fonts, 16, 130)
    assert len(lines) >= 2
    assert " ".join(lines) == phrase
    for line in lines:
        assert fonts.measure(line, 16)[0] <= 130
    long_word = "А" * 80
    pieces = w.wrap_text(long_word, fonts, 16, 60)
    assert len(pieces) > 1
    assert "".join(pieces) == long_word
    for piece in pieces:
        assert fonts.measure(piece, 16)[0] <= 60
    assert w.wrap_text("a\n\nb", fonts, 16, 200) == ["a", "", "b"]
    assert w.wrap_text("   ", fonts, 16, 200) == [""]
    # Даже если один символ шире строки, прогресс гарантирован.
    assert "".join(w.wrap_text("АБВГД", fonts, 40, 1)) == "АБВГД"


def test_fit_text_truncates_with_ellipsis(fonts: w.FontBook):
    text = "Очень длинный заголовок окна"
    assert w.fit_text(fonts, text, 16, 2000) == text
    assert w.fit_text(fonts, "", 16, 100) == ""
    fitted = w.fit_text(fonts, text, 16, 90)
    assert fitted.endswith("…")
    assert len(fitted) < len(text)
    assert fonts.measure(fitted, 16)[0] <= 90
    assert w.fit_text(fonts, text, 16, 1) == ""
    assert w.fit_text(fonts, text, 16, -10) == ""
    assert w.fit_text(fonts, "short", 16, 200, bold=True) == "short"
    bold_fit = w.fit_text(fonts, text, 16, 110, bold=True)
    assert bold_fit.endswith("…")
    assert fonts.measure(bold_fit, 16, True)[0] <= 110


@pytest.mark.parametrize(
    ("anchor", "attribute"),
    [
        ("topleft", "topleft"),
        ("midtop", "midtop"),
        ("center", "center"),
        ("midleft", "midleft"),
        ("midright", "midright"),
        ("bottomleft", "bottomleft"),
        ("bottomright", "bottomright"),
        ("bottommid", "midbottom"),
    ],
)
def test_draw_text_honors_anchor(fonts: w.FontBook, anchor: str, attribute: str):
    surface = make_surface((300, 200), (0, 0, 0))
    before = snapshot(surface)
    rect = w.draw_text(surface, fonts, "Туз ♠", (150, 100), 18, THEMES["night"].text, bold=True, anchor=anchor)
    assert getattr(rect, attribute) == (150, 100)
    assert rect.width > 0 and rect.height > 0
    assert snapshot(surface) != before
    with pytest.raises(ValueError):
        w.draw_text(surface, fonts, "x", (150, 100), 18, (255, 255, 255), anchor="nowhere")


def test_format_card_name_and_short():
    assert w.format_card_name(Card(14, Suit.SPADES)) == "Туз ♠"
    assert w.format_card_name("10H") == "10 ♥"
    assert w.format_card_name("TH") == "10 ♥"
    assert w.format_card_name(Card(12, Suit.DIAMONDS)) == "Дама ♦"
    assert w.format_card_name(Card(11, Suit.CLUBS)) == "Валет ♣"
    assert w.format_card_name(Card(13, Suit.HEARTS)) == "Король ♥"
    assert w.format_card_name("6C") == "6 ♣"
    assert w.format_card_name("2S") == "Двойка ♠"
    assert w.format_card_name("5D") == "Пятёрка ♦"
    assert w.format_card_name(Card(3, Suit.HEARTS)) == "Тройка ♥"
    assert w.format_card_name(Card(4, Suit.CLUBS)) == "Четвёрка ♣"
    assert w.format_card_short(Card(14, Suit.SPADES)) == "Т♠"
    assert w.format_card_short("10H") == "10♥"
    assert w.format_card_short("JC") == "В♣"
    assert w.format_card_short("QD") == "Д♦"
    assert w.format_card_short("KH") == "К♥"
    for suit in SUITS:
        for rank in RANKS_52:
            card = Card(rank, suit)
            short = w.format_card_short(card)
            assert short == card.rank_label + suit.symbol
            name = w.format_card_name(card)
            assert name.endswith(f" {suit.symbol}")
            if 6 <= rank <= 10:
                assert name == f"{rank} {suit.symbol}"
    assert w.format_card_name("as") == "Туз ♠"
    for bad in ("", "ZZ", "1X", "10", None, 123, object()):
        with pytest.raises(ValueError):
            w.format_card_name(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            w.format_card_short(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Примитивы рисования
# ---------------------------------------------------------------------------


def test_draw_panel_basic_fill_border_alpha_and_shadow(fonts: w.FontBook):
    theme = THEMES["night"]
    surface = make_surface((360, 220), (0, 0, 0))
    w.draw_panel(surface, (20, 20, 120, 80), theme, shadow=False)
    assert surface.get_at((80, 60))[:3] == theme.panel
    # Полупрозрачная заливка обязана смешаться с фоном, а не стать непрозрачной.
    surface = make_surface((360, 220), (0, 0, 0))
    w.draw_panel(
        surface,
        pygame.Rect(180, 20, 120, 80),
        theme,
        fill=(255, 0, 0, 128),
        border_width=0,
        shadow=False,
    )
    blended = surface.get_at((240, 60))[:3]
    assert 110 <= blended[0] <= 145
    assert blended[1] <= 5 and blended[2] <= 5
    # Тень и рамка не должны ломать заливку и должны выходить за контур
    # (фон не чёрный, иначе чёрная тень просто не видна).
    surface = make_surface((360, 220), theme.bg)
    w.draw_panel(surface, (30, 30, 150, 90), theme, radius=999, border_width=2, shadow=True)
    assert surface.get_at((100, 70))[:3] == theme.panel
    assert any(surface.get_at((x, y))[:3] != theme.bg for y in range(121, 131) for x in range(35, 180)), (
        "под панелью должна быть мягкая тень"
    )
    flat = make_surface((360, 220), theme.bg)
    w.draw_panel(flat, (30, 30, 150, 90), theme, radius=999, border_width=2, shadow=False)
    assert snapshot(surface) != snapshot(flat)
    # Вырожденные прямоугольники и огромные радиусы безопасны.
    for rect in ((0, 0, 0, 0), (10, 10, 5, 5), (10, 10, 40, 3), (-50, -50, 20, 20)):
        w.draw_panel(surface, rect, theme, radius=500, border_width=100)
    w.draw_panel(surface, (5, 5, 60, 40), theme, fill="red", border="white", shadow=False)
    assert w.draw_panel(surface, (0, 0, 0, 0), theme) is None


def test_draw_pill_geometry_anchor_and_override(fonts: w.FontBook):
    theme = THEMES["light"]
    surface = make_surface((400, 200), theme.panel)
    text = "Готов"
    tw, th = fonts.measure(text, 13, True)
    box = w.draw_pill(
        surface,
        fonts,
        text,
        (200, 100),
        theme,
        size=13,
        pad_x=11,
        pad_y=6,
        anchor="center",
        bold=True,
    )
    assert box.center == (200, 100)
    assert box.w == tw + 22 and box.h == th + 12
    before = snapshot(surface)
    other = w.draw_pill(
        surface,
        fonts,
        "козырь ♦",
        (20, 20),
        theme,
        fg=theme.accent_text,
        bg=theme.accent,
        border=False,
        size=14,
        anchor="topleft",
        bold=True,
    )
    assert other.topleft == (20, 20)
    assert snapshot(surface) != before
    assert w.draw_pill(surface, fonts, "", (10, 10), theme).h > 0
    with pytest.raises(ValueError):
        w.draw_pill(surface, fonts, "x", (10, 10), theme, anchor="bad")


def test_draw_progress_bar_fractions():
    theme = THEMES["night"]
    for fraction, filled_end in ((0.0, 0), (0.5, 100), (1.0, 200), (-5.0, 0), (7.0, 200)):
        surface = make_surface((260, 60), (0, 0, 0))
        rect = pygame.Rect(20, 20, 200, 10)
        w.draw_progress_bar(surface, rect, fraction, theme, fill=theme.accent, bg=theme.panel_alt)
        quarter = surface.get_at((20 + 50, 25))[:3]
        three_quarters = surface.get_at((20 + 150, 25))[:3]
        assert quarter == (theme.accent if filled_end >= 100 else theme.panel_alt)
        assert three_quarters == (theme.accent if filled_end >= 200 else theme.panel_alt)
    for bad in (float("nan"), float("inf"), "nonsense", None):
        surface = make_surface((260, 60), (0, 0, 0))
        w.draw_progress_bar(surface, (20, 20, 200, 10), bad, theme)  # type: ignore[arg-type]
        assert surface.get_at((120, 25))[:3] == theme.panel_alt
    # Нулевые размеры и произвольный радиус не должны падать.
    surface = make_surface((50, 50), (0, 0, 0))
    w.draw_progress_bar(surface, (0, 0, 0, 0), 0.5, theme)
    w.draw_progress_bar(surface, (5, 5, 9, 40), 0.25, theme, radius=100)


# ---------------------------------------------------------------------------
# Кнопки, иконки, подсказки
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", THEME_ORDER)
def test_button_draw_all_styles_states_and_themes(key: str, fonts: w.FontBook):
    theme = THEMES[key]
    surface = make_surface((460, 280), theme.bg)
    for style in (*BUTTON_STYLES, "unknown-style"):
        for enabled in (True, False):
            for selected in (True, False):
                for hovered in (True, False):
                    button = w.Button(
                        pygame.Rect(20, 20, 240, 44),
                        "Играть",
                        style=style,
                        enabled=enabled,
                        selected=selected,
                        icon="play",
                        tooltip="Начать игру",
                    )
                    button.draw(surface, theme, fonts, hovered=hovered)
    # Кнопка с кортежем вместо Rect и с нестандартными размерами.
    for rect in ((5, 5, 1, 1), (10, 10, 12, 12), (10, 10, 400, 90), (10, 10, 0, 20)):
        button = w.Button(rect, "Очень длинная подпись кнопки", style="primary", icon="refresh")
        assert isinstance(button.rect, pygame.Rect)
        button.draw(surface, theme, fonts)


def test_button_icons_all_known_and_unknown(fonts: w.FontBook):
    theme = THEMES["night"]
    surface = make_surface((520, 420), theme.panel)
    names = [
        *w._ICON_DRAWERS,
        "unknown_icon_name",
        "?",
        "AB",
        "😀",
        "",
    ]
    for index, name in enumerate(names):
        for style in ("secondary", "primary", "ghost", "chip"):
            y = 10 + (index % 14) * 28
            icon_only = w.Button(pygame.Rect(10, y, 40, 24), "", icon=name, style=style, font_size=12)
            icon_only.draw(surface, theme, fonts)
            with_label = w.Button(
                pygame.Rect(60, y, 180, 24),
                "Кнопка",
                icon=name,
                style=style,
                font_size=12,
            )
            with_label.draw(surface, theme, fonts)


def test_button_hit_hover_and_enabled(fonts: w.FontBook):
    bottom = w.Button(pygame.Rect(0, 0, 100, 40), "Нижняя")
    top = w.Button(pygame.Rect(20, 10, 60, 20), "Верхняя")
    disabled_top = w.Button(pygame.Rect(20, 10, 60, 20), "Выкл", enabled=False)
    assert bottom.hit((50, 20)) is True
    assert bottom.hit((500, 500)) is False
    assert bottom.hit(None) is False
    assert disabled_top.hit((50, 20)) is False
    assert disabled_top.rect == pygame.Rect(20, 10, 60, 20)
    assert w.button_hover([bottom, top], (30, 15)) is top
    assert w.button_hover([top, bottom], (90, 35)) is bottom
    assert w.button_hover([bottom, disabled_top], (30, 15)) is bottom
    assert w.button_hover([disabled_top], (30, 15)) is None
    assert w.button_hover([], (30, 15)) is None
    assert w.button_hover([bottom], None) is None
    assert w.button_hover([bottom], (500, 500)) is None

    theme = THEMES["night"]
    button = w.Button(pygame.Rect(20, 20, 200, 44), "Играть", style="primary", icon="play")
    hovered_surface = make_surface((300, 120), theme.bg)
    button.draw(hovered_surface, theme, fonts, hovered=True)
    pointer_surface = make_surface((300, 120), theme.bg)
    button.draw(pointer_surface, theme, fonts, mouse_pos=(100, 40))
    assert snapshot(hovered_surface) == snapshot(pointer_surface)
    normal_surface = make_surface((300, 120), theme.bg)
    button.draw(normal_surface, theme, fonts, mouse_pos=(250, 100))
    assert snapshot(normal_surface) != snapshot(hovered_surface)

    # Выключенная кнопка не реагирует на наведение.
    disabled = w.Button(pygame.Rect(20, 20, 200, 44), "Нельзя", style="primary", enabled=False, icon="play")
    plain = make_surface((300, 120), theme.bg)
    disabled.draw(plain, theme, fonts, hovered=False)
    hover = make_surface((300, 120), theme.bg)
    disabled.draw(hover, theme, fonts, hovered=True, mouse_pos=(100, 40))
    assert snapshot(plain) == snapshot(hover)
    disabled.label = "Изменено"
    assert disabled.label == "Изменено"


def test_tooltip_wraps_and_stays_on_screen(fonts: w.FontBook):
    theme = THEMES["night"]
    text = "Очень длинная подсказка, которая должна переноситься по словам и не вылезать за экран."
    for position in ((300, 200), (595, 395), (-40, -40), (10000, 10000), (0, 0)):
        surface = make_surface((600, 400), theme.bg)
        before = snapshot(surface)
        box = w.draw_tooltip(surface, fonts, text, position, theme)
        assert isinstance(box, pygame.Rect)
        assert surface.get_rect().contains(box), (position, box)
        assert box.width <= 360
        assert snapshot(surface) != before
    surface = make_surface((600, 400), theme.bg)
    box = w.draw_tooltip(surface, fonts, text * 3, (100, 100), theme, max_width=2000)
    assert surface.get_rect().contains(box)
    assert box.width <= 600 - 8
    assert box.height > fonts.measure("Ай", 14)[1] + 20
    empty_before = snapshot(surface)
    empty_box = w.draw_tooltip(surface, fonts, "", (100, 100), theme)
    assert empty_box.size == (0, 0)
    assert snapshot(surface) == empty_before
    tiny = make_surface((80, 60), theme.bg)
    tiny_box = w.draw_tooltip(tiny, fonts, "Очень длинный текст, который не помещается целиком", (10, 10), theme)
    assert tiny.get_rect().contains(tiny_box)


# ---------------------------------------------------------------------------
# TextInput
# ---------------------------------------------------------------------------


def make_input(**kwargs) -> w.TextInput:
    """Активное поле ввода с колбэками-журналами."""

    changes: list[str] = []
    submits: list[str] = []
    field = w.TextInput(
        on_change=changes.append,
        on_submit=submits.append,
        **kwargs,
    )
    field.active = True
    field.changes = changes  # type: ignore[attr-defined]
    field.submits = submits  # type: ignore[attr-defined]
    return field


def test_text_input_inactive_ignores_events():
    field = w.TextInput("abc")
    assert field.active is False
    assert field.handle_event(text_event("x")) is False
    assert field.handle_event(key_event(pygame.K_BACKSPACE)) is False
    assert field.handle_event(key_event(pygame.K_RETURN)) is False
    assert field.handle_event(key_event(pygame.K_ESCAPE)) is False
    assert field.text == "abc"
    assert field.cursor == 3


def test_text_input_textinput_backspace_delete_arrows():
    field = make_input(text="привет", max_length=20)
    assert field.handle_event(text_event(" мир")) is True
    assert field.text == "привет мир"
    assert field.cursor == len("привет мир")
    assert field.changes == ["привет мир"]
    assert field.handle_event(key_event(pygame.K_BACKSPACE)) is True
    assert field.text == "привет ми"
    assert field.cursor == len("привет ми")
    for _ in range(4):
        field.handle_event(key_event(pygame.K_LEFT))
    assert field.cursor == 5
    field.handle_event(text_event("!"))
    assert field.text == "приве!т ми"
    assert field.cursor == 6
    field.handle_event(key_event(pygame.K_DELETE))
    assert field.text == "приве! ми"
    assert field.cursor == 6
    field.handle_event(key_event(pygame.K_HOME))
    assert field.cursor == 0
    field.handle_event(key_event(pygame.K_BACKSPACE))
    assert field.text == "приве! ми"
    field.handle_event(key_event(pygame.K_DELETE))
    assert field.text == "риве! ми"
    field.handle_event(key_event(pygame.K_END))
    assert field.cursor == len("риве! ми")
    field.handle_event(key_event(pygame.K_RIGHT))
    assert field.cursor == len("риве! ми")
    field.handle_event(key_event(pygame.K_LEFT))
    field.handle_event(key_event(pygame.K_LEFT))
    field.handle_event(key_event(pygame.K_LEFT))
    assert field.cursor == 5
    field.handle_event(text_event("?"))
    assert field.text == "риве!? ми"
    assert field.cursor == 6
    assert field.changes[-1] == field.text


def test_text_input_numeric_and_sanitizing():
    numeric = make_input(numeric=True, max_length=5)
    numeric.handle_event(text_event("12ab 3-4\n5"))
    assert numeric.text == "12345"
    assert numeric.cursor == 5
    numeric.handle_event(text_event("6"))
    assert numeric.text == "12345"
    numeric.handle_event(key_event(pygame.K_BACKSPACE))
    assert numeric.text == "1234"
    numeric.handle_event(text_event("x7"))
    assert numeric.text == "12347"
    numeric.set_text("9a8b7c6")
    assert numeric.text == "9876"
    assert numeric.cursor == 4
    numeric.set_text("12-34-5678")
    assert numeric.text == "12345"
    numeric.set_text(None)  # type: ignore[arg-type]
    assert numeric.text == ""
    numeric.on_change = None
    numeric.on_submit = None

    regular = make_input(max_length=50)
    regular.handle_event(text_event("a\nb\tc\rd"))
    assert regular.text == "abcd"
    regular.set_text("  пробелы  ")
    assert regular.text == "  пробелы  "
    regular.set_text("x\ny")
    assert regular.text == "xy"
    regular.cursor = 1
    regular.handle_event(text_event("Z"))
    assert regular.text == "xZy"


def test_text_input_max_length_and_callbacks():
    field = make_input(text="abc", max_length=5)
    assert field.text == "abc"
    assert field.changes == []
    assert field.handle_event(text_event("defgh")) is True
    assert field.text == "abcde"
    assert field.changes == ["abcde"]
    assert field.handle_event(text_event("x")) is True
    assert field.text == "abcde"
    assert field.changes == ["abcde"], "on_change не должен срабатывать без изменения"
    field.handle_event(key_event(pygame.K_END))
    field.handle_event(key_event(pygame.K_BACKSPACE))
    assert field.text == "abcd"
    field.handle_event(text_event("EFGH"))
    assert field.text == "abcdE"
    field.set_text("abcdefgh")
    assert field.text == "abcde"
    assert field.changes[-1] == "abcde"
    changes_before = len(field.changes)
    field.set_text("abcde")
    assert len(field.changes) == changes_before
    assert field.cursor == 5
    empty_limit = make_input(max_length=0)
    empty_limit.handle_event(text_event("abc"))
    assert empty_limit.text == ""
    assert empty_limit.cursor == 0


def test_text_input_enter_and_escape_tab():
    field = make_input(text="готов")
    assert field.handle_event(key_event(pygame.K_RETURN)) is True
    assert field.submits == ["готов"]
    assert field.handle_event(key_event(pygame.K_KP_ENTER)) is True
    assert field.submits == ["готов", "готов"]
    for key in (pygame.K_ESCAPE, pygame.K_TAB):
        assert field.handle_event(key_event(key)) is False
    assert field.handle_event(key_event(pygame.K_TAB, pygame.KMOD_SHIFT)) is False
    assert field.text == "готов"
    field.active = False
    assert field.handle_event(key_event(pygame.K_RETURN)) is False
    assert len(field.submits) == 2


def test_text_input_printable_keydown_consumed_but_not_inserted():
    field = make_input()
    assert field.handle_event(key_event(pygame.K_a, unicode_text="a")) is True
    assert field.handle_event(key_event(pygame.K_b, unicode_text="я")) is True
    assert field.handle_event(key_event(pygame.K_SPACE, unicode_text=" ")) is True
    assert field.text == "", "символы KEYDOWN не вставляются — только TEXTINPUT"
    assert field.handle_event(key_event(pygame.K_a, pygame.KMOD_CTRL, "a")) is True
    assert field.handle_event(key_event(pygame.K_F5)) is False
    assert (
        field.handle_event(
            pygame.event.Event(pygame.KEYUP, {"key": pygame.K_a, "mod": 0, "unicode": "a", "scancode": 0})
        )
        is False
    )
    assert field.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, {"button": 1, "pos": (0, 0)})) is False
    # Ctrl+A потребляется, но текст и курсор не меняются.
    field.cursor = 0
    assert field.handle_event(key_event(pygame.K_a, pygame.KMOD_CTRL, "a")) is True
    assert field.text == ""
    assert field.cursor == 0


def test_text_input_ctrl_u_clears_and_calls_on_change():
    field = make_input(text="удали меня")
    assert field.handle_event(key_event(pygame.K_u, pygame.KMOD_CTRL)) is True
    assert field.text == ""
    assert field.cursor == 0
    assert field.changes == [""]
    field.handle_event(key_event(pygame.K_u, pygame.KMOD_CTRL))
    assert field.changes == [""]
    field.handle_event(text_event("u"))
    assert field.text == "u", "без Ctrl клавиша U должна вводиться через TEXTINPUT"


def test_text_input_ctrl_v_uses_clipboard(monkeypatch: pytest.MonkeyPatch):
    field = make_input(text="ab", max_length=20)
    field.cursor = 1
    monkeypatch.setattr(w, "_clipboard_text", lambda: "ВСТАВКА\n42")
    assert field.handle_event(key_event(pygame.K_v, pygame.KMOD_CTRL)) is True
    assert field.text == "aВСТАВКА42b"
    assert field.cursor == 10
    assert field.changes[-1] == field.text
    monkeypatch.setattr(w, "_clipboard_text", lambda: "")
    assert field.handle_event(key_event(pygame.K_v, pygame.KMOD_CTRL)) is True
    assert field.text == "aВСТАВКА42b"
    assert field.handle_event(key_event(pygame.K_v, unicode_text="v")) is True
    assert field.text == "aВСТАВКА42b", "без Ctrl+V буква v не вставляется из KEYDOWN"


def test_clipboard_helper_reads_scrap_and_falls_back(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pygame.scrap, "init", lambda *args, **kwargs: None)
    monkeypatch.setattr(pygame.scrap, "get_text", lambda: "из буфера")
    assert w._clipboard_text() == "из буфера"
    monkeypatch.setattr(pygame.scrap, "get_text", lambda: None)
    monkeypatch.setattr(pygame.scrap, "get", lambda kind: b"bytes\x00")
    assert w._clipboard_text() == "bytes"
    monkeypatch.setattr(pygame.scrap, "get_text", lambda: None)
    monkeypatch.setattr(pygame.scrap, "get", lambda kind: "h\x00i\x00".encode("utf-16-le"))
    assert w._clipboard_text() == "hi"
    monkeypatch.setattr(pygame.scrap, "get_text", lambda: None)
    monkeypatch.setattr(pygame.scrap, "get", lambda kind: None)
    assert w._clipboard_text() == ""

    def broken(*args, **kwargs):
        raise RuntimeError("буфер недоступен")

    monkeypatch.setattr(pygame.scrap, "init", broken)
    monkeypatch.setattr(pygame.scrap, "get_text", broken)
    monkeypatch.setattr(pygame.scrap, "get", broken)
    assert w._clipboard_text() == ""
    field = w.TextInput()
    field.active = True
    assert field.handle_event(key_event(pygame.K_v, pygame.KMOD_CTRL)) is True
    assert field.text == ""


def test_text_input_draw_rect_active_placeholder_and_scroll(fonts: w.FontBook):
    theme = THEMES["night"]
    field = w.TextInput("Привет", placeholder="Введите имя", max_length=12)
    surface = make_surface((400, 120), theme.panel)
    before = snapshot(surface)
    rect = field.draw(surface, theme, fonts, (20, 30, 260, 40))
    assert field.rect == pygame.Rect(20, 30, 260, 40)
    assert rect == field.rect
    assert field.active is False
    assert snapshot(surface) != before
    field.draw(surface, theme, fonts, pygame.Rect(20, 30, 260, 40), active=True)
    assert field.active is True
    field.draw(surface, theme, fonts, (20, 30, 260, 40), active=False)
    assert field.active is False
    # Placeholder рисуется только при пустом тексте и не меняет self.placeholder.
    field.set_text("")
    placeholder_surface = make_surface((400, 120), theme.panel)
    field.draw(placeholder_surface, theme, fonts, (20, 30, 260, 40), placeholder="Подсказка")
    assert field.placeholder == "Введите имя"
    assert snapshot(placeholder_surface) != snapshot(make_surface((400, 120), theme.panel))
    # Длинный текст прокручивается, чтобы курсор оставался видимым.
    field.on_change = None
    field.set_text("Очень длинный текст для поля ввода")
    field.active = True
    for _ in range(3):
        field.draw(surface, theme, fonts, (20, 30, 120, 38), font_size=18)
    assert field._scroll > 0
    field.handle_event(key_event(pygame.K_HOME))
    field.draw(surface, theme, fonts, (20, 30, 120, 38), font_size=18)
    assert field._scroll == 0
    # Вырожденные и крошечные прямоугольники безопасны.
    for box in ((0, 0, 0, 0), (10, 10, 1, 1), (10, 10, 12, 8), (10, 10, 30, 4)):
        result = field.draw(surface, theme, fonts, box, active=True)
        assert isinstance(result, pygame.Rect)
        assert field.rect == pygame.Rect(box)
    for key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_BACKSPACE, pygame.K_DELETE):
        field.cursor = -50 if key == pygame.K_LEFT else 10_000 if key == pygame.K_RIGHT else field.cursor
        field.handle_event(key_event(key))
        field.draw(surface, theme, fonts, (20, 30, 120, 38), active=True)
        assert 0 <= field.cursor <= len(field.text)
    # Поле остаётся работоспособным при всех темах.
    for key, other in THEMES.items():
        other_surface = make_surface((300, 90), other.panel)
        field.draw(other_surface, other, fonts, (10, 10, 260, 38), active=True)


# ---------------------------------------------------------------------------
# ScrollState
# ---------------------------------------------------------------------------


def test_scroll_state_limits_and_stick_bottom():
    state = w.ScrollState()
    assert state.offset == 0
    assert state.max_offset == 0
    state.set_content(500, 200)
    assert state.content_height == 500 and state.viewport_height == 200
    assert state.max_offset == 300
    assert state.scroll(1) is True
    assert state.offset == 42
    assert state.scroll(100) is True
    assert state.offset == 300
    assert state.scroll(1) is False
    assert state.offset == 300
    assert state.scroll(-1) is True
    assert state.offset == 258
    assert state.scroll(-1000) is True
    assert state.offset == 0
    assert state.scroll(-1) is False
    state.offset = 123
    state.set_content(500, 200, stick_bottom=True)
    assert state.offset == 300 == state.max_offset
    state.set_content(800, 200)
    assert state.max_offset == 600
    assert state.offset == 300, "без stick_bottom сдвиг сохраняется в новых пределах"
    state.set_content(100, 200)
    assert state.max_offset == 0 and state.offset == 0
    state.set_content(-10, -5)
    assert state.content_height == 0 and state.viewport_height == 0
    assert state.scroll(float("inf")) is False
    assert state.scroll("плохо") is False  # type: ignore[arg-type]
    state = w.ScrollState(offset=50)
    assert state.offset == 50
    state.set_content(100, 100)
    assert state.offset == 0


def test_scroll_state_thumb_and_scrollbar():
    state = w.ScrollState()
    track = pygame.Rect(300, 20, 8, 100)
    assert state.thumb_rect(track) is None
    state.set_content(500, 200)
    thumb = state.thumb_rect(track)
    assert isinstance(thumb, pygame.Rect)
    assert thumb.x == track.x and thumb.w == track.w
    assert track.contains(thumb)
    assert thumb.h == 40
    assert thumb.top == track.top
    state.offset = state.max_offset
    bottom_thumb = state.thumb_rect(track)
    assert bottom_thumb is not None and bottom_thumb.bottom == track.bottom
    state.offset = state.max_offset / 2
    middle_thumb = state.thumb_rect(track)
    assert middle_thumb is not None and track.top < middle_thumb.top < track.bottom
    # Короткая дорожка: ползунок не выходит за неё.
    short = state.thumb_rect(pygame.Rect(0, 0, 8, 10))
    assert short is not None and 1 <= short.h <= 10
    assert state.thumb_rect((0, 0, 0, 0)) is None
    surface = make_surface((340, 140), (0, 0, 0))
    thumbnail = state.draw_scrollbar(surface, track, THEMES["night"])
    assert isinstance(thumbnail, pygame.Rect)
    assert surface.get_at((track.x + 3, thumbnail.y + 3))[:3] == THEMES["night"].scrollbar
    hovered_surface = make_surface((340, 140), (0, 0, 0))
    thumb_hover = state.draw_scrollbar(hovered_surface, track, THEMES["night"], hovered=True)
    assert thumb_hover is not None
    assert hovered_surface.get_at((track.x + 3, thumb_hover.y + 3))[:3] == (THEMES["night"].scrollbar_hover)
    empty = w.ScrollState()
    blank = make_surface((340, 140), (0, 0, 0))
    assert empty.draw_scrollbar(blank, track, THEMES["night"]) is None
    assert snapshot(blank) == snapshot(make_surface((340, 140), (0, 0, 0)))


def test_scroll_state_handle_wheel(monkeypatch: pytest.MonkeyPatch):
    rect = pygame.Rect(0, 0, 300, 300)
    state = w.ScrollState()
    state.set_content(1000, 200)
    # Устаревшие события: кнопка 5 — вниз, кнопка 4 — вверх.
    assert state.handle_wheel(wheel_button_event(5, (100, 100)), rect) is True
    assert state.offset == 42
    assert state.handle_wheel(wheel_button_event(4, (100, 100)), rect) is True
    assert state.offset == 0
    assert state.handle_wheel(wheel_button_event(4, (100, 100)), rect) is True
    assert state.offset == 0, "на границе событие всё равно потребляется"
    assert state.handle_wheel(wheel_button_event(5, (500, 500)), rect) is False
    assert state.offset == 0
    assert state.handle_wheel(wheel_button_event(1, (100, 100)), rect) is False
    assert state.handle_wheel(key_event(pygame.K_DOWN), rect) is False
    # Современное MOUSEWHEEL берёт позицию из pygame.mouse.get_pos().
    monkeypatch.setattr(pygame.mouse, "get_pos", lambda: (100, 100))
    assert state.handle_wheel(mousewheel_event(1.0), rect) is True
    assert state.offset == 0
    assert state.handle_wheel(mousewheel_event(-1.0), rect) is True
    assert state.offset == 42
    assert state.handle_wheel(mousewheel_event(-1.0), rect, line=10) is True
    assert state.offset == 52
    monkeypatch.setattr(pygame.mouse, "get_pos", lambda: (1000, 1000))
    assert state.handle_wheel(mousewheel_event(-1.0), rect) is False
    assert state.offset == 52
    # Очень большая дельта ограничивается максимумом.
    monkeypatch.setattr(pygame.mouse, "get_pos", lambda: (100, 100))
    assert state.handle_wheel(mousewheel_event(-1000.0), rect) is True
    assert state.offset == state.max_offset == 800


# ---------------------------------------------------------------------------
# ChatBox
# ---------------------------------------------------------------------------


def make_chat_with_messages(count: int = 24) -> w.ChatBox:
    """Чат с историей, гарантированно переполняющей окно."""

    chat = w.ChatBox(max_messages=count + 10)
    for index in range(count):
        if index % 7 == 0:
            chat.add("Система", f"Системное событие номер {index}", system=True)
        elif index % 3 == 0:
            chat.add("Вы", f"Моё сообщение {index}: " + "довольно длинный текст " * 2, own=True, timestamp="12:30")
        else:
            chat.add(
                f"Игрок {index}",
                f"Сообщение {index}: " + "немного текста для переноса " * 2,
                timestamp="12:31",
            )
    return chat


def test_chat_add_trim_clear_and_set_messages():
    chat = w.ChatBox(max_messages=3)
    assert chat.messages == []
    chat.add("Аня", "Привет")
    chat.add("Борис", "Здравствуйте", timestamp="12:00")
    chat.add("Система", "Игра началась", system=True)
    chat.add("Вы", "Ура!", own=True, timestamp="12:01")
    assert [entry.text for entry in chat.messages] == ["Здравствуйте", "Игра началась", "Ура!"]
    assert all(isinstance(entry, w.ChatEntry) for entry in chat.messages)
    first = chat.messages[0]
    assert (first.name, first.system, first.own, first.timestamp) == ("Борис", False, False, "12:00")
    last = chat.messages[-1]
    assert (last.name, last.own, last.system, last.timestamp) == ("Вы", True, False, "12:01")
    assert w.ChatEntry("X", "Y").timestamp is None
    assert w.ChatBox(max_messages=0).max_messages == 1

    chat.clear()
    assert chat.messages == []
    assert chat.scroll.offset == 0
    assert chat.scroll.max_offset == 0
    chat.add("Аня", "снова")
    assert len(chat.messages) == 1

    chat = w.ChatBox(max_messages=3)
    chat.set_messages(
        [
            w.ChatEntry("A", "one"),
            {"name": "B", "text": "two", "own": True},
            ("C", "three", False, False, "12:10"),
            {"name": "D", "text": "four"},
            {"name": "без текста"},
            ("только имя",),
        ]
    )
    assert [entry.text for entry in chat.messages] == ["two", "three", "four"]
    assert chat.messages[0].own is True
    assert chat.messages[1].timestamp == "12:10"
    chat.set_messages([])
    assert chat.messages == []
    chat.set_messages(["мусор", 123, None])  # type: ignore[list-item]
    assert chat.messages == []


@pytest.mark.parametrize("key", THEME_ORDER)
def test_chat_draw_all_themes_with_and_without_input(key: str, fonts: w.FontBook):
    theme = THEMES[key]
    chat = make_chat_with_messages(10)
    surface = make_surface((560, 520), theme.bg)
    before = snapshot(surface)
    result = chat.draw(surface, theme, fonts, pygame.Rect(20, 20, 500, 470), hint="Enter — отправить")
    assert result is None
    assert snapshot(surface) != before
    field = w.TextInput("", placeholder="Сообщение...")
    input_rect = chat.draw(
        surface,
        theme,
        fonts,
        pygame.Rect(20, 20, 500, 470),
        title="Чат лобби",
        input_widget=field,
        hint="Enter — отправить",
        font_size=15,
    )
    assert isinstance(input_rect, pygame.Rect)
    assert input_rect == field.rect
    assert input_rect.height == 38
    assert field.active is False
    assert pygame.Rect(20, 20, 500, 470).contains(input_rect)
    # Сам чат не активирует поле ввода — это делает экран.
    field.active = True
    again = chat.draw(surface, theme, fonts, pygame.Rect(20, 20, 500, 470), input_widget=field, title="")
    assert again == field.rect


def test_chat_empty_state_and_tiny_rects(fonts: w.FontBook):
    theme = THEMES["night"]
    chat = w.ChatBox()
    surface = make_surface((400, 300), theme.bg)
    input_rect = chat.draw(surface, theme, fonts, pygame.Rect(10, 10, 300, 240), input_widget=w.TextInput())
    assert isinstance(input_rect, pygame.Rect)
    assert chat.scroll.max_offset == 0
    assert chat.scroll.offset == 0
    empty_without_input = make_surface((400, 300), theme.bg)
    assert chat.draw(empty_without_input, theme, fonts, (10, 10, 300, 240)) is None
    assert snapshot(empty_without_input) != snapshot(make_surface((400, 300), theme.bg))
    chat.add("A", "x")
    field = w.TextInput("abc")
    for rect in ((0, 0, 0, 0), (0, 0, 1, 1), (5, 5, 30, 30), (5, 5, 70, 80), (10, 10, 200, 120)):
        test_surface = make_surface((400, 300), theme.bg)
        outcome = chat.draw(
            test_surface,
            theme,
            fonts,
            pygame.Rect(rect),
            input_widget=field if rect[2] > 0 else None,
            hint="подсказка " * 3,
        )
        if rect[2] == 0:
            assert outcome is None
        else:
            assert outcome is None or isinstance(outcome, pygame.Rect)
    assert chat.draw(surface, theme, fonts, (10, 10, 0, 100), input_widget=field) is None
    assert chat.draw(surface, theme, fonts, (10, 10, 100, 0), input_widget=field) is None


def test_chat_scroll_behavior_with_wheel(fonts: w.FontBook, monkeypatch: pytest.MonkeyPatch):
    theme = THEMES["night"]
    chat = make_chat_with_messages(28)
    surface = make_surface((640, 620), theme.bg)
    box = pygame.Rect(20, 20, 520, 560)
    field = w.TextInput("", placeholder="Сообщение...")
    chat.draw(surface, theme, fonts, box, input_widget=field)
    assert chat.scroll.max_offset > 0
    assert chat.scroll.offset == chat.scroll.max_offset
    maximum = chat.scroll.max_offset
    messages_rect = chat._last_messages
    assert messages_rect is not None and messages_rect.height > 100
    # Колесо вверх над историей — прокручиваем вверх (offset уменьшается).
    up_events = [wheel_button_event(4, messages_rect.center) for _ in range(3)]
    for event in up_events:
        assert chat.handle_wheel(event, box, input_widget=field) is True
    assert chat.scroll.offset == maximum - 3 * 42
    assert chat._follow_tail is False
    scrolled_offset = chat.scroll.offset
    # Новое сообщение не должно утягивать вид вниз, пока пользователь читает выше.
    chat.add("Игрок", "Новое сообщение, пока я читаю историю", timestamp="12:40")
    chat.draw(surface, theme, fonts, box, input_widget=field)
    assert chat.scroll.offset == scrolled_offset
    assert chat._follow_tail is False
    # Колесо над полем ввода/вне чата/не колесо — не потребляется.
    assert chat.handle_wheel(wheel_button_event(4, field.rect.center), box, input_widget=field) is False
    assert chat.handle_wheel(wheel_button_event(4, (630, 610)), box, input_widget=field) is False
    assert chat.handle_wheel(key_event(pygame.K_UP), box, input_widget=field) is False
    assert chat.scroll.offset == scrolled_offset
    # Возвращаемся вниз: достаточно колеса вниз, чтобы снова следовать за хвостом.
    for _ in range(60):
        chat.handle_wheel(wheel_button_event(5, messages_rect.center), box, input_widget=field)
    assert chat.scroll.offset == chat.scroll.max_offset
    assert chat._follow_tail is True
    chat.draw(surface, theme, fonts, box, input_widget=field)
    chat.add("Игрок", "Ещё одно сообщение", timestamp="12:41")
    chat.draw(surface, theme, fonts, box, input_widget=field)
    assert chat.scroll.offset == chat.scroll.max_offset
    assert chat._follow_tail is True
    # Современное MOUSEWHEEL: позицию даёт pygame.mouse.get_pos().
    monkeypatch.setattr(pygame.mouse, "get_pos", lambda: messages_rect.center)
    assert chat.handle_wheel(mousewheel_event(1.0), box, input_widget=field) is True
    assert chat.scroll.offset == chat.scroll.max_offset - 42
    assert chat.handle_wheel(mousewheel_event(-1.0), box, input_widget=field) is True
    assert chat.scroll.offset == chat.scroll.max_offset
    monkeypatch.setattr(pygame.mouse, "get_pos", lambda: (1, 1))
    assert chat.handle_wheel(mousewheel_event(1.0), box, input_widget=field) is False


def test_chat_scroll_position_survives_layout_change_and_scrollbar(fonts: w.FontBook):
    theme = THEMES["night"]
    chat = make_chat_with_messages(30)
    surface = make_surface((640, 620), theme.bg)
    box = pygame.Rect(10, 10, 560, 580)
    chat.draw(surface, theme, fonts, box)
    assert chat._last_input is None
    chat.scroll.offset = 0.0
    chat._follow_tail = False
    chat.draw(surface, theme, fonts, box)
    assert chat.scroll.offset == 0.0
    surface.fill(theme.bg)
    chat.draw(surface, theme, fonts, box)
    first_snapshot = snapshot(surface)
    # Перерисовка без изменений стабильна (кэш разметки не портит вид).
    surface.fill(theme.bg)
    chat.draw(surface, theme, fonts, box)
    assert snapshot(surface) == first_snapshot
    # Если не влезает — рисуется ползунок в правом желобе области сообщений.
    area = chat._last_messages
    assert area is not None
    thumb = chat.scroll.thumb_rect(pygame.Rect(area.right - 6, area.y + 2, 6, area.h - 4))
    assert thumb is not None
    assert surface.get_at((thumb.centerx, thumb.centery))[:3] == theme.scrollbar
    # Смена ширины пересчитывает разметку, не теряя сообщения.
    chat.draw(surface, theme, fonts, box, font_size=13)
    assert chat.scroll.max_offset > 0
    chat.scroll_to_bottom()
    assert chat._follow_tail is True
    assert chat.scroll.offset == chat.scroll.max_offset
    # Прямая правка публичного списка сообщений не должна ломать отрисовку.
    chat.clear()
    before = chat._version
    chat.messages.append(w.ChatEntry("A", "добавлено напрямую"))
    chat.draw(surface, theme, fonts, box)
    assert chat._version == before
    assert "добавлено напрямую" in [entry.text for entry in chat.messages]
    # Неаккуратный вызов колеса до первой отрисовки (геометрия неизвестна) безопасен.
    fresh = w.ChatBox()
    fresh.add("A", "x")
    assert fresh.handle_wheel(wheel_button_event(4, (50, 100)), (0, 0, 300, 300)) is True
    fresh.draw(surface, theme, fonts, box, input_widget=w.TextInput())
    assert chat.draw(surface, theme, fonts, (0, 0, 0, 0)) is None


# ---------------------------------------------------------------------------
# Карты
# ---------------------------------------------------------------------------


def test_card_aspect_constant():
    assert w.CARD_ASPECT == 0.70


@pytest.mark.parametrize("ranks", [RANKS_36, RANKS_52], ids=["36", "52"])
def test_draw_card_full_deck_face_up_and_backs(ranks: tuple[int, ...], fonts: w.FontBook):
    theme = THEMES["night"]
    columns = 13 if len(ranks) == 13 else 9
    card_w, card_h = (62, 89) if len(ranks) == 52 else (80, 114)
    gap = 8
    rows = len(SUITS)
    width = columns * (card_w + gap) + gap
    height = rows * (card_h + gap) + gap
    surface = make_surface((width, height), theme.table_felt)
    for row, suit in enumerate(SUITS):
        for column, rank in enumerate(ranks):
            rect = pygame.Rect(gap + column * (card_w + gap), gap + row * (card_h + gap), card_w, card_h)
            w.draw_card(surface, fonts, theme, rect, Card(rank, suit))
    # В каждой ячейке должен появиться рисунок карты, а не фон сукна.
    for row, suit in enumerate(SUITS):
        for column, rank in enumerate(ranks):
            rect = pygame.Rect(gap + column * (card_w + gap), gap + row * (card_h + gap), card_w, card_h)
            assert surface.get_at(rect.center)[:3] != theme.table_felt
    # Рубашки для всех карт колоды тоже рисуются без ошибок.
    for column, rank in enumerate(ranks):
        rect = pygame.Rect(gap + column * (card_w + gap), gap, card_w, card_h)
        w.draw_card(surface, fonts, theme, rect, Card(rank, SUITS[0]), face_up=False)
        w.draw_card(surface, fonts, theme, rect, None)


@pytest.mark.parametrize("key", THEME_ORDER)
def test_draw_card_states_and_themes(key: str, fonts: w.FontBook):
    theme = THEMES[key]
    surface = make_surface((720, 460), theme.table_felt)
    states = [
        {},
        {"selected": True},
        {"highlighted": True},
        {"hovered": True},
        {"dimmed": True},
        {"selected": True, "highlighted": True, "hovered": True},
        {"shadow": False},
        {"face_up": False},
    ]
    for row, state in enumerate(states):
        for column, code in enumerate(("AS", "10H", "QD", "7C", "2D")):
            rect = pygame.Rect(20 + column * 100, 15 + row * 55, 68, 36)
            face_up = state.get("face_up", True)
            w.draw_card(
                surface,
                fonts,
                theme,
                rect,
                None if code == "2D" else code,
                **{k: v for k, v in state.items() if k != "face_up"},
                face_up=face_up,
            )
    # Крупные карты всех мастей и достоинств-«фигур».
    for index, code in enumerate(("6S", "10H", "JD", "QC", "KH", "AS", "TH")):
        rect = pygame.Rect(20 + index * 98, 250, 86, 123)
        w.draw_card(
            surface,
            fonts,
            theme,
            rect,
            code,
            selected=index % 2 == 0,
            highlighted=index % 3 == 0,
            hovered=index % 5 == 0,
            dimmed=index == 6,
        )
    for index in range(5):
        w.draw_card(
            surface,
            fonts,
            theme,
            pygame.Rect(500 + 35 * index, 390, 30, 44),
            None,
            face_up=False,
            selected=index == 1,
            highlighted=index == 2,
            hovered=index == 3,
            dimmed=index == 4,
        )
    assert snapshot(surface) != snapshot(make_surface((720, 460), theme.table_felt))


def test_draw_card_states_change_pixels(fonts: w.FontBook):
    theme = THEMES["night"]
    rect = pygame.Rect(60, 60, 100, 143)

    def render(**kwargs) -> pygame.Surface:
        surface = make_surface((240, 260), theme.table_felt)
        w.draw_card(surface, fonts, theme, rect, "AS", **kwargs)
        return surface

    base = render()
    selected = render(selected=True)
    highlighted = render(highlighted=True)
    hovered = render(hovered=True)
    dimmed = render(dimmed=True)
    no_shadow = render(shadow=False)
    assert snapshot(selected) != snapshot(base)
    assert snapshot(highlighted) != snapshot(base)
    assert snapshot(hovered) != snapshot(base)
    assert snapshot(dimmed) != snapshot(base)
    assert snapshot(no_shadow) != snapshot(base)
    # Затемнение должно делать пиксель карты темнее.
    assert sum(dimmed.get_at((110, 130))[:3]) < sum(base.get_at((110, 130))[:3])
    # Свечение выбранной карты выходит за её прямоугольник.
    glow_point = (rect.x - 4, rect.centery)
    assert selected.get_at(glow_point)[:3] != base.get_at(glow_point)[:3]
    # Повторная отрисовка детерминирована; кэш не растёт бесконечно.
    assert snapshot(render(selected=True)) == snapshot(selected)
    assert len(w._CARD_CACHE) <= w._CARD_CACHE_LIMIT
    w.clear_card_cache()
    assert not w._CARD_CACHE


def test_draw_card_accepts_codes_none_and_tiny_rects(fonts: w.FontBook):
    theme = THEMES["light"]
    surface = make_surface((320, 200), theme.table_felt)
    for code in ("AS", "as", "10H", "TH", "6S", "2D", "KC", "QD", "JH"):
        w.draw_card(surface, fonts, theme, (10, 10, 60, 86), code)
    # None и нераспознанная карта при face_up=True безопасно рисуют рубашку.
    w.draw_card(surface, fonts, theme, (10, 110, 60, 86), None)
    w.draw_card(surface, fonts, theme, (80, 110, 60, 86), "ZZ")
    w.draw_card(surface, fonts, theme, (150, 110, 60, 86), Card(14, Suit.HEARTS), face_up=False)
    for rect in ((0, 0, 0, 0), (10, 10, 1, 1), (10, 10, 5, 7), (10, 10, 20, 28), (10, 10, 300, 40)):
        for code in ("AS", None):
            w.draw_card(
                surface,
                fonts,
                theme,
                rect,
                code,
                selected=True,
                highlighted=True,
                hovered=True,
                dimmed=True,
            )
    for key, other in THEMES.items():
        other_surface = make_surface((300, 220), other.table_felt)
        w.draw_card(other_surface, fonts, other, (10, 20, 90, 129), Card(12, Suit.HEARTS))
        w.draw_card(other_surface, fonts, other, (120, 20, 90, 129), None, face_up=False)
        w.draw_card(other_surface, fonts, other, (230, 20, 60, 86), "10S")


def test_draw_card_slot_outline(fonts: w.FontBook):
    theme = THEMES["forest"]
    surface = make_surface((620, 240), theme.table_felt)
    before = snapshot(surface)
    for index, kind in enumerate(
        ("empty", "target", "valid", "active", "drop", "invalid", "blocked", "attack", "unknown")
    ):
        result = w.draw_card_slot_outline(surface, pygame.Rect(15 + index * 65, 20, 54, 77), theme, kind=kind)
        assert result is None
    assert snapshot(surface) != before
    # Пустой слот рисует плюс, поэтому его центр отличается от центра обычного фона.
    w.draw_card_slot_outline(surface, (20, 120, 100, 100), theme)
    assert surface.get_at((70, 170))[:3] != theme.table_felt
    for rect in ((0, 0, 0, 0), (10, 10, 1, 1), (10, 10, 20, 28)):
        w.draw_card_slot_outline(surface, rect, theme, kind="empty")


# ---------------------------------------------------------------------------
# Утилиты и импорт без дисплея
# ---------------------------------------------------------------------------


def test_small_utilities():
    assert w.clamp(5, 0, 10) == 5
    assert w.clamp(-5, 0, 10) == 0
    assert w.clamp(50, 0, 10) == 10
    assert w.lerp(10.0, 20.0, 0.25) == 12.5
    assert w.lerp(-1.0, 1.0, 0.0) == -1.0
    assert w.lerp(-1.0, 1.0, 1.0) == 1.0
    assert w.ease_out_cubic(0.0) == 0.0
    assert w.ease_out_cubic(1.0) == 1.0
    assert w.ease_out_cubic(0.5) == 0.875
    assert w.ease_out_cubic(-3.0) == 0.0
    assert w.ease_out_cubic(30.0) == 1.0
    previous = -1.0
    for step in range(11):
        value = w.ease_out_cubic(step / 10.0)
        assert 0.0 <= value <= 1.0
        assert value >= previous
        previous = value


def test_public_api_names_are_present():
    required = (
        "FontBook",
        "draw_text",
        "wrap_text",
        "fit_text",
        "format_card_name",
        "format_card_short",
        "draw_panel",
        "draw_pill",
        "draw_progress_bar",
        "Button",
        "button_hover",
        "draw_tooltip",
        "TextInput",
        "ScrollState",
        "ChatBox",
        "ChatEntry",
        "CARD_ASPECT",
        "draw_card",
        "draw_card_slot_outline",
        "clamp",
        "lerp",
        "ease_out_cubic",
        "clear_card_cache",
    )
    for name in required:
        assert hasattr(w, name), name
        assert name in w.__all__, name
    for name in required:
        assert hasattr(ui_package, name), name
        assert name in ui_package.__all__, name
    for name in (
        "Theme",
        "THEMES",
        "THEME_ORDER",
        "THEME_SHORT_TITLES",
        "DEFAULT_THEME_KEY",
        "get_theme",
        "with_alpha",
        "draw_background",
    ):
        assert hasattr(ui_package, name), name
        assert name in ui_package.__all__, name
    assert themes_module.DEFAULT_THEME_KEY == "night"


def test_widgets_import_without_initialized_display():
    script = (
        "import os\n"
        "os.environ['SDL_VIDEODRIVER'] = 'dummy'\n"
        "os.environ['SDL_AUDIODRIVER'] = 'dummy'\n"
        "import pygame\n"
        "import durak_lan.ui as ui\n"
        "from durak_lan.ui import widgets\n"
        "assert not pygame.display.get_init(), 'display must stay uninitialized on import'\n"
        "assert not pygame.font.get_init(), 'font module must stay uninitialized on import'\n"
        "fonts = widgets.FontBook()\n"
        "surface = fonts.render('\\u0422\\u0443\\u0437 \\u2660', 20, (255, 255, 255))\n"
        "assert surface.get_width() > 0 and surface.get_height() > 0\n"
        "screen = pygame.Surface((320, 200))\n"
        "ui.draw_background(screen, ui.get_theme('night'))\n"
        "widgets.draw_card(screen, fonts, ui.get_theme('light'), (10, 10, 70, 100), 'AS')\n"
        "print('ok')\n"
    )
    env = os.environ.copy()
    env["SDL_VIDEODRIVER"] = "dummy"
    env["SDL_AUDIODRIVER"] = "dummy"
    env["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
