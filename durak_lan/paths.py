"""Пути к данным приложения: настройкам, сохранениям и журналам."""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    "DATA_DIR_ENV",
    "default_data_dir",
    "ensure_data_dirs",
    "settings_path",
    "saves_dir",
    "logs_dir",
]

DATA_DIR_ENV = "DURAK_LAN_DATA_DIR"


def default_data_dir(override: str | os.PathLike[str] | None = None) -> Path:
    """Возвращает папку данных.

    Приоритет: явный ``override`` (флаг ``--data-dir``), переменная окружения
    ``DURAK_LAN_DATA_DIR``, папка рядом с исполняемым файлом (для собранного
    EXE) или корень проекта (при запуске из исходников).
    """
    if override is not None:
        return Path(override).expanduser().resolve()
    env_value = os.environ.get(DATA_DIR_ENV)
    if env_value:
        return Path(env_value).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "durak_lan_data"
    return Path(__file__).resolve().parent.parent


def ensure_data_dirs(data_dir: Path) -> tuple[Path, Path, Path]:
    """Создаёт папки ``saves`` и ``logs`` и возвращает их пути."""
    data_dir.mkdir(parents=True, exist_ok=True)
    saves = data_dir / "saves"
    logs = data_dir / "logs"
    saves.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    return data_dir, saves, logs


def settings_path(data_dir: Path) -> Path:
    """Путь к файлу пользовательских настроек."""
    return data_dir / "settings.json"


def saves_dir(data_dir: Path) -> Path:
    """Путь к папке сохранений партий."""
    return data_dir / "saves"


def logs_dir(data_dir: Path) -> Path:
    """Путь к папке журналов."""
    return data_dir / "logs"
