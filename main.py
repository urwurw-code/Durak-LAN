"""Корневая точка входа Durak LAN.

Запуск из корня проекта::

    python main.py
    python main.py --host
    python main.py --connect 192.168.1.10
"""

from __future__ import annotations

from durak_lan.main import main

if __name__ == "__main__":
    raise SystemExit(main())
