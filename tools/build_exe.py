"""Собирает Durak LAN в один Windows EXE через PyInstaller (--onefile --windowed).

Запуск из корня проекта::

    python -m pip install -r requirements-build.txt
    python tools/build_exe.py

Результат: ``dist/DurakLAN.exe``. После сборки скрипт автоматически запускает
встроенную самопроверку EXE (``--self-test``) в headless-режиме. Для отладки
с консольным окном используйте ``--console``.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP_VERSION = "1.0.0"
EXE_NAME = "DurakLAN"
ICON_NAME = "durak_lan.ico"
VERSION_FILE_NAME = "version_info.txt"

VERSION_FILE_TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0),
    prodvers=(1, 0, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', 'Durak LAN'),
        StringStruct('FileDescription', 'Durak LAN - LAN card game'),
        StringStruct('FileVersion', '1.0.0.0'),
        StringStruct('InternalName', 'DurakLAN'),
        StringStruct('LegalCopyright', 'Copyright (c) 2026 Durak LAN contributors'),
        StringStruct('OriginalFilename', 'DurakLAN.exe'),
        StringStruct('ProductName', 'Durak LAN'),
        StringStruct('ProductVersion', '1.0.0')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def _font(names: list[str], size: int):
    """Загружает системный шрифт для иконки; при отсутствии — шрифт Pillow по умолчанию."""
    from PIL import ImageFont

    folders = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/truetype/liberation"),
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
    ]
    for name in names:
        for folder in folders:
            candidate = folder / name
            if candidate.is_file():
                try:
                    return ImageFont.truetype(str(candidate), size)
                except OSError:
                    continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # старый Pillow
        return ImageFont.load_default()


def generate_icon(path: Path) -> bool:
    """Рисует иконку приложения и сохраняет многоразмерный .ico."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("  Pillow не установлен — собираю EXE без пользовательской иконки.")
        return False
    size = 256
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    # Тёмная скруглённая подложка с золотой обводкой.
    draw.rounded_rectangle((8, 8, 248, 248), radius=58, fill=(15, 22, 38, 255))
    draw.rounded_rectangle((8, 8, 248, 248), radius=58, outline=(234, 184, 96, 255), width=5)
    # Мягкая тень и две карты: золотая сзади и кремовая спереди.
    draw.rounded_rectangle((51, 47, 177, 222), radius=22, fill=(100, 72, 28, 130))
    draw.rounded_rectangle((46, 43, 173, 219), radius=22, fill=(234, 184, 96, 255))
    draw.rounded_rectangle((46, 43, 173, 219), radius=22, outline=(146, 103, 39, 255), width=3)
    draw.rounded_rectangle((78, 35, 207, 229), radius=24, fill=(80, 85, 95, 90))
    draw.rounded_rectangle((73, 29, 202, 225), radius=24, fill=(250, 246, 236, 255))
    draw.rounded_rectangle((73, 29, 202, 225), radius=24, outline=(198, 188, 168, 255), width=4)
    # Буква «Д» и масть.
    small_font = _font(["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"], 44)
    symbol_font = _font(
        ["seguisym.ttf", "DejaVuSans.ttf", "Arial Unicode.ttf", "arial.ttf"],
        102,
    )
    draw.text((104, 77), "Д", font=small_font, fill=(190, 44, 52, 255), anchor="mm")
    draw.text((140, 137), "♠", font=symbol_font, fill=(28, 36, 50, 255), anchor="mm")
    try:
        draw.text(
            (130, 190),
            "LAN",
            font=_font(["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"], 26),
            fill=(120, 84, 28, 255),
            anchor="mm",
        )
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return True


def build(*, console: bool = False, run_selftest: bool = True, onefile: bool = True) -> Path:
    """Запускает PyInstaller и возвращает путь к готовому EXE."""
    try:
        import PyInstaller  # noqa: F401
    except ImportError as exc:  # pragma: no cover - зависит от окружения сборки
        raise SystemExit(
            "PyInstaller не установлен. Выполните: python -m pip install -r requirements-build.txt"
        ) from exc

    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    work_dir = build_dir / "pyinstaller"
    spec_dir = build_dir / "spec"
    for directory in (work_dir, spec_dir):
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)

    icon_path = build_dir / ICON_NAME
    has_icon = generate_icon(icon_path)
    version_path = build_dir / VERSION_FILE_NAME
    version_path.write_text(VERSION_FILE_TEMPLATE, encoding="utf-8")

    command: list[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        EXE_NAME,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(ROOT),
        "--collect-submodules",
        "durak_lan",
        "--hidden-import",
        "pygame",
        "--exclude-module",
        "tkinter",
        "--version-file",
        str(version_path),
    ]
    command.append("--onefile" if onefile else "--onedir")
    command.append("--console" if console else "--windowed")
    if has_icon:
        command.extend(["--icon", str(icon_path)])
    command.append(str(ROOT / "main.py"))

    print("Сборка Durak LAN через PyInstaller…")
    print("  " + " ".join(command[:-1]) + " <main.py>")
    started = time.monotonic()
    result = subprocess.run(command, cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller завершился с кодом {result.returncode}.")
    exe_path = (dist_dir / EXE_NAME / EXE_NAME) if not onefile else (dist_dir / f"{EXE_NAME}.exe")
    if not exe_path.is_file():
        raise SystemExit(f"Готовый файл не найден: {exe_path}")
    size_mb = exe_path.stat().st_size / (1024 * 1024)
    print(f"Готово за {time.monotonic() - started:.1f} с: {exe_path} ({size_mb:.1f} МБ)")

    if run_selftest:
        self_test_data = build_dir / "selftest-data"
        self_test_temp = build_dir / "selftest-temp"
        for directory in (self_test_data, self_test_temp):
            if directory.exists():
                shutil.rmtree(directory, ignore_errors=True)
            directory.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["SDL_VIDEODRIVER"] = "dummy"
        env["SDL_AUDIODRIVER"] = "dummy"
        env["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
        # onefile-распаковка PyInstaller идёт во временную папку; используем
        # предсказуемую папку сборки, а не зависящий от окружения %TEMP%.
        env["TEMP"] = str(self_test_temp)
        env["TMP"] = str(self_test_temp)
        check = subprocess.run(
            [str(exe_path), "--self-test", "--data-dir", str(self_test_data)],
            cwd=str(ROOT),
            env=env,
            timeout=240,
        )
        if check.returncode != 0:
            raise SystemExit(f"Самопроверка EXE не пройдена (код {check.returncode}).")
        print("Самопроверка EXE: OK.")
    return exe_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сборка DurakLAN.exe (PyInstaller onefile)")
    parser.add_argument("--console", action="store_true", help="собрать с консольным окном для отладки")
    parser.add_argument("--skip-selftest", action="store_true", help="не запускать самопроверку после сборки")
    parser.add_argument("--onedir", action="store_true", help="собрать папку вместо одного EXE (для отладки)")
    args = parser.parse_args(argv)
    try:
        build(console=args.console, run_selftest=not args.skip_selftest, onefile=not args.onedir)
    except subprocess.TimeoutExpired:
        print("Самопроверка EXE не уложилась в отведённое время.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
