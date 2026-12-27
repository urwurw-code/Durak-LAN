"""Общая настройка тестов: Pygame работает без дисплея и звуковой карты.

Здесь же переопределён ``tmp_path``: в ограниченных песочницах Windows
каталоги, созданные с POSIX-режимом 0700 (как делает стандартный fixture),
могут получать ACL без права записи для процесса. Наш вариант создаёт
уникальную папку внутри проекта обычным образом и удаляет её после теста.
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pytest


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest):
    """Уникальная временная папка внутри проекта (совместима с обычным tmp_path)."""
    base = Path(__file__).resolve().parent.parent / ".tmp" / "pytest-data"
    base.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.name)[:60] or "test"
    path = base / f"{safe}-{uuid.uuid4().hex[:10]}"
    path.mkdir(parents=True, exist_ok=False)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
