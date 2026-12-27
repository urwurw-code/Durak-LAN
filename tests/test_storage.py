"""Тесты настроек, нормализации имён, атомарного JSON и сохранений партий."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from durak_lan.config import (
    DEFAULT_THEME,
    AppSettings,
    normalize_player_name,
    normalize_room_name,
    unique_player_name,
)
from durak_lan.engine import RuleVariant
from durak_lan.paths import (
    DATA_DIR_ENV,
    default_data_dir,
    ensure_data_dirs,
    logs_dir,
    saves_dir,
    settings_path,
)
from durak_lan.storage import (
    AUTOSAVE_NAME,
    StorageError,
    atomic_write_json,
    delete_save,
    list_save_files,
    load_settings,
    load_snapshot,
    now_iso,
    read_json,
    save_settings,
    save_snapshot,
)


# ---------------------------------------------------------------------------
# Настройки: нормализация имён
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Иван   Иванович  ", "Иван Иванович"),
        ("Игрок_1-2.3", "Игрок_1-2.3"),
        ("Игрок!", "Игрок"),
        ("a/b\\c", "abc"),
        ("   ", "Игрок"),
        ("", "Игрок"),
        (None, "Игрок"),
        (123, "Игрок"),
        ("Ж" * 30, "Ж" * 20),
        ("abc\n\t def", "abc def"),
        ("Игрок😀", "Игрок"),
        ("Игрок 2024", "Игрок 2024"),
    ],
)
def test_normalize_player_name(raw: object, expected: str) -> None:
    assert normalize_player_name(raw) == expected


def test_normalize_player_name_uses_custom_default_and_limits_length() -> None:
    assert normalize_player_name("", "Гость") == "Гость"
    assert normalize_player_name(None, "Гость") == "Гость"
    assert normalize_player_name(42, "Гость") == "Гость"
    assert normalize_player_name("Имя", "Гость") == "Имя"
    for raw in ("Ж" * 100, "  " + "Ж" * 100 + "  ", "word " * 50):
        assert 0 < len(normalize_player_name(raw)) <= 20


def test_unique_player_name_appends_free_suffix() -> None:
    assert unique_player_name("Игрок", []) == "Игрок"
    assert unique_player_name("Игрок", ["Другой"]) == "Игрок"
    assert unique_player_name("Игрок", ["Игрок"]) == "Игрок (2)"
    assert unique_player_name("Игрок", ["Игрок", "Игрок (2)"]) == "Игрок (3)"
    assert unique_player_name("Игрок", ["Игрок (2)"]) == "Игрок"
    assert unique_player_name("  Иван  ", []) == "Иван"
    assert unique_player_name("Игрок", (name for name in ["Игрок"])) == "Игрок (2)"


def test_unique_player_name_fits_max_length() -> None:
    base = "Ж" * 20
    candidate = unique_player_name(base, [base])
    assert candidate != base
    assert candidate.endswith(" (2)")
    assert len(candidate) == 20
    free = unique_player_name("Ж" * 20, [base, candidate])
    assert len(free) <= 20
    assert len({base, candidate, free}) == 3


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Моя   комната!  ", "Моя комната"),
        ("Комната_1-2.3", "Комната_1-2.3"),
        ("a/b", "ab"),
        ("   ", "default"),
        ("", "default"),
        (None, "default"),
        (42, "default"),
        ("я" * 50, "я" * 32),
    ],
)
def test_normalize_room_name(raw: object, expected: str) -> None:
    assert normalize_room_name(raw, "default") == expected


# ---------------------------------------------------------------------------
# AppSettings
# ---------------------------------------------------------------------------
def test_app_settings_defaults() -> None:
    settings = AppSettings()
    assert settings.player_name == "Игрок"
    assert settings.theme == DEFAULT_THEME == "night"
    assert settings.tcp_port == 54322
    assert settings.discovery_port == 54321
    assert settings.last_host == "127.0.0.1"
    assert settings.rules == RuleVariant()
    assert settings.bots_count == 1
    assert settings.animations is True
    assert settings.window_width == 1180
    assert settings.window_height == 780
    assert settings.window_x is None
    assert settings.window_y is None


def test_app_settings_to_dict_contains_all_fields_and_is_json_serializable() -> None:
    settings = AppSettings()
    data = settings.to_dict()
    assert set(data) == {
        "version",
        "player_name",
        "theme",
        "tcp_port",
        "discovery_port",
        "last_host",
        "rules",
        "bots_count",
        "animations",
        "window_width",
        "window_height",
        "window_x",
        "window_y",
    }
    assert data["version"] == 1
    assert data["rules"] == RuleVariant().to_dict()
    assert json.loads(json.dumps(data)) == data


def test_app_settings_to_dict_from_dict_roundtrip() -> None:
    settings = AppSettings(
        player_name="Алиса",
        theme="day",
        tcp_port=55000,
        discovery_port=55001,
        last_host="10.0.0.5",
        rules=RuleVariant(
            transfer_enabled=True,
            max_throw_in_first_bout=3,
            max_throw_in_later_bouts=7,
            trump_swap_enabled=True,
            deck_size=52,
        ),
        bots_count=5,
        animations=False,
        window_width=1400,
        window_height=900,
        window_x=-100,
        window_y=20,
    )
    data = settings.to_dict()
    assert AppSettings.from_dict(data) == settings
    assert AppSettings.from_dict(json.loads(json.dumps(data))) == settings


@pytest.mark.parametrize("data", [None, [], "settings", 42, True])
def test_app_settings_from_dict_returns_defaults_for_non_mapping(data: object) -> None:
    assert AppSettings.from_dict(data) == AppSettings()


@pytest.mark.parametrize(
    ("field", "bad", "expected"),
    [
        ("tcp_port", 0, 54322),
        ("tcp_port", 80, 54322),
        ("tcp_port", 70000, 54322),
        ("tcp_port", "5555", 54322),
        ("tcp_port", True, 54322),
        ("discovery_port", 1023, 54321),
        ("discovery_port", 65536, 54321),
        ("discovery_port", None, 54321),
        ("bots_count", 0, 1),
        ("bots_count", 6, 1),
        ("bots_count", True, 1),
        ("bots_count", "3", 1),
        ("animations", "yes", True),
        ("animations", 1, True),
        ("animations", None, True),
        ("theme", "", "night"),
        ("theme", "   ", "night"),
        ("theme", 5, "night"),
        ("theme", None, "night"),
        ("last_host", "", "127.0.0.1"),
        ("last_host", "   ", "127.0.0.1"),
        ("last_host", 5, "127.0.0.1"),
        ("last_host", None, "127.0.0.1"),
        ("player_name", 5, "Игрок"),
        ("player_name", "", "Игрок"),
        ("player_name", "   ", "Игрок"),
        ("player_name", "!!!", "Игрок"),
        ("window_width", "wide", 1180),
        ("window_width", True, 1180),
        ("window_height", "tall", 780),
        ("window_height", None, 780),
    ],
)
def test_app_settings_from_dict_replaces_bad_fields_with_defaults(field: str, bad: object, expected: object) -> None:
    result = AppSettings.from_dict({field: bad})
    assert getattr(result, field) == expected


def test_app_settings_from_dict_sanitizes_and_keeps_valid_values() -> None:
    result = AppSettings.from_dict(
        {
            "player_name": "  Игрок!!!  ",
            "theme": "  day  ",
            "last_host": "  10.0.0.7  ",
            "tcp_port": 1024,
            "discovery_port": 65535,
            "bots_count": 4,
            "animations": False,
            "window_width": 1300,
            "window_height": 800,
            "window_x": -10,
            "window_y": 20,
            "rules": {"transfer_enabled": True, "deck_size": 52},
            "unknown_future_field": {"anything": True},
        }
    )
    assert result.player_name == "Игрок"
    assert result.theme == "day"
    assert result.last_host == "10.0.0.7"
    assert result.tcp_port == 1024
    assert result.discovery_port == 65535
    assert result.bots_count == 4
    assert result.animations is False
    assert result.window_width == 1300
    assert result.window_height == 800
    assert result.window_x == -10
    assert result.window_y == 20
    assert result.rules == RuleVariant(transfer_enabled=True, deck_size=52)


@pytest.mark.parametrize("port", [1024, 55000, 65535])
def test_app_settings_accepts_valid_port_boundaries(port: int) -> None:
    settings = AppSettings.from_dict({"tcp_port": port, "discovery_port": port})
    assert settings.tcp_port == port
    assert settings.discovery_port == port


def test_app_settings_clamps_window_dimensions_and_validates_position() -> None:
    low = AppSettings.from_dict({"window_width": 10, "window_height": 10})
    assert low.window_width == 1000
    assert low.window_height == 700
    high = AppSettings.from_dict({"window_width": 10**6, "window_height": 10**6})
    assert high.window_width == 3840
    assert high.window_height == 2160
    for bad in ("1", True, 1.5, None):
        result = AppSettings.from_dict({"window_x": bad, "window_y": bad})
        assert result.window_x is None
        assert result.window_y is None


@pytest.mark.parametrize(
    "rules",
    [
        {"deck_size": 40},
        {"transfer_enabled": 1},
        {"max_throw_in_first_bout": 0},
        {"max_throw_in_later_bouts": 13},
        "rules",
        [],
        None,
    ],
)
def test_app_settings_from_dict_falls_back_to_default_rules_on_bad_value(rules: object) -> None:
    settings = AppSettings.from_dict({"rules": rules})
    assert settings.rules == RuleVariant()


def test_app_settings_from_dict_missing_and_invalid_rules() -> None:
    assert AppSettings.from_dict({}).rules == RuleVariant()
    assert AppSettings.from_dict({"rules": {"deck_size": 52}}).rules == RuleVariant(deck_size=52)
    assert AppSettings.from_dict({"rules": {"transfer_enabled": True}}).rules.transfer_enabled is True


# ---------------------------------------------------------------------------
# JSON и файлы настроек
# ---------------------------------------------------------------------------
def test_atomic_write_json_and_read_json_roundtrip(tmp_path) -> None:
    path = tmp_path / "nested" / "data.json"
    payload = {"имя": "Игрок", "числа": [1, 2, 3], "вложенное": {"ok": True}, "пусто": None}
    assert atomic_write_json(path, payload) is None
    assert path.is_file()
    assert read_json(path) == payload
    text = path.read_text(encoding="utf-8")
    assert "Игрок" in text
    assert text.endswith("\n")
    assert json.loads(text) == payload


def test_atomic_write_json_overwrites_and_leaves_no_temp_files(tmp_path) -> None:
    path = tmp_path / "data.json"
    atomic_write_json(path, {"version": 1})
    atomic_write_json(path, {"version": 2})
    assert read_json(path) == {"version": 2}
    assert [entry.name for entry in tmp_path.iterdir()] == ["data.json"]


def test_atomic_write_json_keeps_old_file_when_serialization_fails(tmp_path) -> None:
    path = tmp_path / "data.json"
    atomic_write_json(path, {"ok": True})
    with pytest.raises(TypeError):
        atomic_write_json(path, {"bad": object()})
    assert read_json(path) == {"ok": True}
    assert [entry.name for entry in tmp_path.iterdir()] == ["data.json"]


def test_read_json_returns_none_for_missing_file_and_raises_for_malformed(tmp_path) -> None:
    assert read_json(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        read_json(bad)


def test_now_iso_is_utc_iso_timestamp() -> None:
    value = now_iso()
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timezone.utc.utcoffset(parsed)


def test_load_settings_without_file_returns_defaults_and_creates_directories(tmp_path) -> None:
    data_dir = tmp_path / "data"
    settings = load_settings(data_dir)
    assert settings == AppSettings()
    assert data_dir.is_dir()
    assert (data_dir / "saves").is_dir()
    assert (data_dir / "logs").is_dir()
    assert not settings_path(data_dir).exists()


def test_save_settings_and_load_settings_roundtrip(tmp_path) -> None:
    data_dir = tmp_path / "data"
    settings = AppSettings(
        player_name="Алиса",
        theme="day",
        tcp_port=55000,
        discovery_port=55001,
        last_host="10.0.0.5",
        rules=RuleVariant(deck_size=52, transfer_enabled=True, trump_swap_enabled=True),
        bots_count=5,
        animations=False,
        window_width=1400,
        window_height=900,
        window_x=-100,
        window_y=20,
    )
    save_settings(data_dir, settings)
    target = settings_path(data_dir)
    assert target == data_dir / "settings.json"
    assert target.is_file()
    assert (data_dir / "saves").is_dir()
    assert (data_dir / "logs").is_dir()
    raw = json.loads(target.read_text(encoding="utf-8"))
    assert raw == settings.to_dict()
    assert raw["version"] == 1
    assert load_settings(data_dir) == settings
    assert not (data_dir / "settings.json.bak").exists()


def test_save_settings_creates_bak_with_previous_version(tmp_path) -> None:
    data_dir = tmp_path / "data"
    first = AppSettings(player_name="Алиса", theme="day")
    second = AppSettings(player_name="Боб", theme="night")
    save_settings(data_dir, first)
    save_settings(data_dir, second)
    backup = data_dir / "settings.json.bak"
    assert backup.is_file()
    assert raw_json(backup) == first.to_dict()
    assert load_settings(data_dir) == second


def raw_json(path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("corrupted", ["{broken", "", "[]", '"text"', "null", "42"])
def test_load_settings_recovers_from_bak_when_settings_json_is_corrupted(tmp_path, corrupted: str) -> None:
    data_dir = tmp_path / "data"
    first = AppSettings(player_name="Алиса", theme="day", bots_count=3)
    second = AppSettings(player_name="Боб", theme="night", bots_count=5)
    save_settings(data_dir, first)
    save_settings(data_dir, second)
    (data_dir / "settings.json").write_text(corrupted, encoding="utf-8")
    loaded = load_settings(data_dir)
    assert loaded == first
    # Резервная копия остаётся нетронутой.
    assert raw_json(data_dir / "settings.json.bak") == first.to_dict()


@pytest.mark.parametrize("content", ["[]", '"text"', "42", "null", "true"])
def test_load_settings_returns_defaults_for_non_object_json_without_backup(tmp_path, content: str) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "settings.json").write_text(content, encoding="utf-8")
    assert load_settings(data_dir) == AppSettings()


def test_load_settings_uses_safe_defaults_for_corrupted_values(tmp_path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    payload = {
        "player_name": 123,
        "theme": "",
        "tcp_port": 0,
        "discovery_port": 80,
        "last_host": 5,
        "rules": {"deck_size": 40},
        "bots_count": 99,
        "animations": "yes",
        "window_width": "wide",
        "window_height": "tall",
        "window_x": "x",
        "window_y": True,
    }
    (data_dir / "settings.json").write_text(json.dumps(payload), encoding="utf-8")
    assert load_settings(data_dir) == AppSettings()


def test_load_settings_keeps_valid_fields_and_ignores_version(tmp_path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    payload = {
        "version": 999,
        "player_name": "  Игрок!!! ",
        "rules": {"transfer_enabled": True, "deck_size": 52},
        "tcp_port": 55000,
        "bots_count": 4,
        "animations": False,
        "theme": " day ",
        "last_host": " 10.0.0.7 ",
        "window_width": 1300,
        "window_height": 800,
    }
    (data_dir / "settings.json").write_text(json.dumps(payload), encoding="utf-8")
    loaded = load_settings(data_dir)
    assert loaded.player_name == "Игрок"
    assert loaded.rules == RuleVariant(transfer_enabled=True, deck_size=52)
    assert loaded.tcp_port == 55000
    assert loaded.bots_count == 4
    assert loaded.animations is False
    assert loaded.theme == "day"
    assert loaded.last_host == "10.0.0.7"
    assert loaded.window_width == 1300
    assert loaded.window_height == 800


# ---------------------------------------------------------------------------
# Снимки партий
# ---------------------------------------------------------------------------
def test_save_snapshot_and_load_snapshot_roundtrip(tmp_path) -> None:
    data_dir = tmp_path / "data"
    snapshot = {"format": "durak_lan_local", "nested": {"рука": ["6S", "7H"], "n": 2}}
    path = save_snapshot(data_dir, "mygame", snapshot)
    assert path == data_dir / "saves" / "mygame.json"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == snapshot
    assert load_snapshot(data_dir, "mygame") == snapshot
    assert load_snapshot(data_dir, "mygame.json") == snapshot
    assert load_snapshot(data_dir, path) == snapshot
    assert load_snapshot(data_dir, str(path)) == snapshot
    assert AUTOSAVE_NAME == "autosave.json"
    assert save_snapshot(data_dir, AUTOSAVE_NAME, {"a": 1}) == data_dir / "saves" / AUTOSAVE_NAME


def test_save_snapshot_keeps_json_extension_and_adds_it_when_missing(tmp_path) -> None:
    data_dir = tmp_path / "data"
    assert save_snapshot(data_dir, "with_ext.json", {"a": 1}).name == "with_ext.json"
    assert save_snapshot(data_dir, "without_ext", {"a": 2}).name == "without_ext.json"
    assert load_snapshot(data_dir, "without_ext.json") == {"a": 2}
    assert load_snapshot(data_dir, "without_ext") == {"a": 2}


@pytest.mark.parametrize("name", ["", ".", "..", ".hidden", ".hidden.json"])
def test_save_snapshot_rejects_unsafe_names(tmp_path, name: str) -> None:
    with pytest.raises(StorageError):
        save_snapshot(tmp_path / "data", name, {"a": 1})
    assert list_save_files(tmp_path / "data") == []


@pytest.mark.parametrize("content", ["", "{broken", "[]", '"text"', "null", "42"])
def test_load_snapshot_rejects_missing_or_invalid_file(tmp_path, content: str) -> None:
    data_dir = tmp_path / "data"
    saves = data_dir / "saves"
    saves.mkdir(parents=True)
    with pytest.raises(StorageError):
        load_snapshot(data_dir, "missing")
    (saves / "bad.json").write_text(content, encoding="utf-8")
    with pytest.raises(StorageError):
        load_snapshot(data_dir, "bad")


def test_load_snapshot_rejects_files_outside_saves(tmp_path) -> None:
    data_dir = tmp_path / "data"
    save_snapshot(data_dir, "x", {"inside": True})
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": true}', encoding="utf-8")
    sibling = data_dir / "saves_evil"
    sibling.mkdir()
    (sibling / "x.json").write_text('{"evil": true}', encoding="utf-8")

    for candidate in (outside, str(outside.resolve()), sibling / "x.json", str(sibling / "x.json")):
        with pytest.raises(StorageError):
            load_snapshot(data_dir, candidate)
    # Относительный обход без одноимённого файла внутри saves тоже отклоняется.
    with pytest.raises(StorageError):
        load_snapshot(data_dir, "../outside.json")
    assert json.loads(outside.read_text(encoding="utf-8")) == {"secret": True}


def test_save_snapshot_should_reject_parent_traversal(tmp_path) -> None:
    data_dir = tmp_path / "data"
    with pytest.raises(StorageError):
        save_snapshot(data_dir, "../x", {"a": 1})
    assert not (data_dir / "saves" / "x.json").exists()


def test_save_snapshot_should_reject_absolute_path_outside_saves(tmp_path) -> None:
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside.json"
    outside.write_text('{"original": true}', encoding="utf-8")
    with pytest.raises(StorageError):
        save_snapshot(data_dir, str(outside), {"evil": True})
    assert json.loads(outside.read_text(encoding="utf-8")) == {"original": True}
    assert not (data_dir / "saves" / "outside.json").exists()


def test_load_snapshot_should_reject_parent_traversal_when_sanitized_name_exists(tmp_path) -> None:
    data_dir = tmp_path / "data"
    save_snapshot(data_dir, "x", {"inside": True})
    outside = tmp_path / "x.json"
    outside.write_text('{"outside": true}', encoding="utf-8")
    with pytest.raises(StorageError):
        load_snapshot(data_dir, "../x.json")


def test_delete_save_removes_file_and_returns_boolean(tmp_path) -> None:
    data_dir = tmp_path / "data"
    path = save_snapshot(data_dir, "game", {"a": 1})
    assert path.is_file()
    assert delete_save(data_dir, path) is True
    assert not path.exists()
    assert delete_save(data_dir, path) is False
    assert list_save_files(data_dir) == []


def test_delete_save_rejects_paths_outside_saves(tmp_path) -> None:
    data_dir = tmp_path / "data"
    inside = save_snapshot(data_dir, "game", {"a": 1})
    outside = tmp_path / "outside.json"
    outside.write_text('{"keep": true}', encoding="utf-8")
    sibling = data_dir / "saves_evil"
    sibling.mkdir()
    (sibling / "game.json").write_text("{}", encoding="utf-8")

    for candidate in (outside, sibling / "game.json"):
        with pytest.raises(StorageError):
            delete_save(data_dir, candidate)
    assert outside.exists()
    assert (sibling / "game.json").exists()
    assert inside.exists()


def test_list_save_files_sorts_newest_first_and_filters_entries(tmp_path) -> None:
    data_dir = tmp_path / "data"
    saves = data_dir / "saves"
    assert list_save_files(data_dir) == []
    old = save_snapshot(data_dir, "old", {"n": 1})
    new = save_snapshot(data_dir, "new", {"n": 2})
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))
    (saves / "notes.txt").write_text("x", encoding="utf-8")
    (saves / ".hidden.json").write_text("{}", encoding="utf-8")
    (saves / "folder.json").mkdir()
    listed = list_save_files(data_dir)
    assert listed == [new, old]
    assert all(path.is_file() for path in listed)
    assert all(path.parent == saves for path in listed)


# ---------------------------------------------------------------------------
# paths: каталоги данных
# ---------------------------------------------------------------------------
def test_ensure_data_dirs_and_path_helpers(tmp_path) -> None:
    data_dir = tmp_path / "appdata"
    root, saves, logs = ensure_data_dirs(data_dir)
    assert root == data_dir
    assert saves == data_dir / "saves" == saves_dir(data_dir)
    assert logs == data_dir / "logs" == logs_dir(data_dir)
    assert root.is_dir() and saves.is_dir() and logs.is_dir()
    assert settings_path(data_dir) == data_dir / "settings.json"
    # Повторный вызов идемпотентен.
    assert ensure_data_dirs(data_dir) == (data_dir, saves, logs)


def test_default_data_dir_prefers_explicit_override_then_env(tmp_path, monkeypatch) -> None:
    override = tmp_path / "override"
    env_dir = tmp_path / "env"
    assert default_data_dir(override) == override.resolve()
    monkeypatch.setenv(DATA_DIR_ENV, str(env_dir))
    assert default_data_dir() == env_dir.resolve()
    assert default_data_dir(override) == override.resolve()
    monkeypatch.delenv(DATA_DIR_ENV)
    fallback = default_data_dir()
    assert fallback != env_dir.resolve()
    assert fallback.is_absolute()
