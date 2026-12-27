"""Атомарное сохранение настроек и снимков партий в JSON."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .config import SETTINGS_VERSION, AppSettings
from .paths import ensure_data_dirs, settings_path

logger = logging.getLogger(__name__)

__all__ = [
    "StorageError",
    "atomic_write_json",
    "read_json",
    "load_settings",
    "save_settings",
    "now_iso",
    "save_snapshot",
    "load_snapshot",
    "list_save_files",
    "delete_save",
    "AUTOSAVE_NAME",
]

AUTOSAVE_NAME = "autosave.json"


class StorageError(Exception):
    """Ошибка чтения или записи файла данных."""


def now_iso() -> str:
    """Текущее время в UTC, ISO 8601."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write_json(path: Path, data: Any) -> None:
    """Атомарно записывает JSON: временный файл в той же папке, затем replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def read_json(path: Path) -> Any:
    """Читает JSON; при отсутствии файла возвращает ``None``."""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None


def load_settings(data_dir: Path) -> AppSettings:
    """Загружает ``settings.json``; при повреждении пробует резервную копию."""
    directory = ensure_data_dirs(Path(data_dir))[0]
    target = settings_path(directory)
    for candidate in (target, target.with_name(target.name + ".bak")):
        try:
            raw = read_json(candidate)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Не удалось прочитать настройки %s: %s", candidate, exc)
            continue
        if raw is None:
            continue
        if isinstance(raw, Mapping):
            try:
                settings = AppSettings.from_dict(raw)
            except Exception as exc:  # noqa: BLE001 - защита от неожиданных данных
                logger.warning("Повреждены настройки %s: %s", candidate, exc)
                continue
            if candidate != target:
                logger.warning("Настройки восстановлены из резервной копии %s.", candidate.name)
            return settings
    return AppSettings()


def save_settings(data_dir: Path, settings: AppSettings) -> None:
    """Атомарно сохраняет настройки, оставляя предыдущую версию в ``.bak``."""
    directory = ensure_data_dirs(Path(data_dir))[0]
    target = settings_path(directory)
    try:
        if target.exists():
            try:
                backup = target.with_name(target.name + ".bak")
                backup.write_bytes(target.read_bytes())
            except OSError as exc:
                logger.warning("Не удалось создать резервную копию настроек: %s", exc)
        payload = settings.to_dict()
        payload["version"] = SETTINGS_VERSION
        atomic_write_json(target, payload)
    except OSError as exc:
        raise StorageError(f"Не удалось сохранить настройки: {exc}") from exc


def _snapshot_target(saves: Path, name_or_path: str | os.PathLike[str]) -> Path:
    """Возвращает путь к файлу сохранения, не позволяя выйти за пределы ``saves``.

    Относительное имя должно быть простым именем файла (без каталогов, ``..``
    и скрытых имён). Абсолютный путь допустим, только если он уже указывает
    внутрь папки сохранений. Расширение ``.json`` добавляется при отсутствии.
    """
    raw = os.fspath(name_or_path)
    if not isinstance(raw, str) or not raw.strip():
        raise StorageError("Недопустимое имя файла сохранения.")
    saves_root = saves.resolve()
    candidate = Path(raw)
    if candidate.is_absolute() or candidate.drive:
        resolved = candidate.resolve()
        try:
            resolved.relative_to(saves_root)
        except ValueError as exc:
            raise StorageError("Файл сохранения находится вне папки сохранений.") from exc
        if not resolved.name or resolved.name in {".", ".."} or resolved.name.startswith("."):
            raise StorageError("Недопустимое имя файла сохранения.")
        if resolved.suffix.lower() != ".json":
            resolved = resolved.with_name(resolved.name + ".json")
        if resolved.parent != saves_root:
            raise StorageError("Файл сохранения должен находиться непосредственно в папке saves.")
        return resolved
    if "/" in raw or "\\" in raw or raw in {".", ".."} or raw.startswith(".") or candidate.name != raw:
        raise StorageError("Недопустимое имя файла сохранения.")
    filename = raw if raw.lower().endswith(".json") else raw + ".json"
    return saves_root / filename


def save_snapshot(data_dir: Path, name: str, snapshot: Mapping[str, Any]) -> Path:
    """Сохраняет снимок партии в ``saves/<name>`` и возвращает путь."""
    _, saves, _ = ensure_data_dirs(Path(data_dir))
    target = _snapshot_target(saves, name)
    try:
        atomic_write_json(target, dict(snapshot))
    except OSError as exc:
        raise StorageError(f"Не удалось сохранить партию: {exc}") from exc
    return target


def load_snapshot(data_dir: Path, name_or_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Читает снимок партии из ``saves`` или по явному пути внутри неё."""
    _, saves, _ = ensure_data_dirs(Path(data_dir))
    target = _snapshot_target(saves, name_or_path)
    try:
        resolved = target.resolve()
        resolved.relative_to(saves.resolve())
    except (OSError, ValueError) as exc:
        raise StorageError("Файл сохранения находится вне папки сохранений.") from exc
    try:
        raw = read_json(resolved)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise StorageError(f"Не удалось прочитать сохранение: {exc}") from exc
    if not isinstance(raw, dict):
        raise StorageError("Файл сохранения пуст или имеет неверный формат.")
    return raw


def list_save_files(data_dir: Path) -> list[Path]:
    """Возвращает файлы сохранений, сначала самые свежие."""
    _, saves, _ = ensure_data_dirs(Path(data_dir))
    files = [p for p in saves.glob("*.json") if p.is_file() and not p.name.startswith(".")]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def delete_save(data_dir: Path, path: Path) -> bool:
    """Удаляет файл сохранения внутри ``saves``. Возвращает ``True`` при успехе."""
    _, saves, _ = ensure_data_dirs(Path(data_dir))
    try:
        resolved = Path(path).resolve()
        resolved.relative_to(saves.resolve())
    except (OSError, ValueError) as exc:
        raise StorageError("Нельзя удалить файл вне папки сохранений.") from exc
    try:
        resolved.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StorageError(f"Не удалось удалить сохранение: {exc}") from exc
