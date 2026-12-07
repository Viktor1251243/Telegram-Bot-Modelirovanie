import asyncio
import base64
import io
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import tkinter as tk
from contextlib import closing
from tkinter import messagebox
from pathlib import Path

import mss
from PIL import Image
import websockets

import ctypes
from ctypes import wintypes

APP_DIR = Path(__file__).resolve().parent


def _resolve_db_path(frozen=None, exe_dir=None):
    """Где хранить ID_See_Screen.db.

    В скомпилированном .exe __file__ ведёт во временную папку _MEIPASS,
    которая пересоздаётся при каждом запуске (а подпапок под модули из
    PYZ-архива там вообще нет на диске) — sqlite не может там создать файл.
    Поэтому во frozen-режиме храним базу рядом с .exe (там же, где
    usage.db/parameters.db), а в обычном запуске — как раньше, рядом
    с модулем. Старую копию при переезде мигрируем, чтобы сохранить
    device_id и флаг согласия.
    """
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        db_dir = Path(exe_dir) if exe_dir else Path(sys.executable).resolve().parent
    else:
        db_dir = APP_DIR
    try:
        db_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    db_path = db_dir / "ID_See_Screen.db"
    legacy = APP_DIR / "ID_See_Screen.db"
    if db_path != legacy and legacy.exists() and not db_path.exists():
        try:
            shutil.copy2(legacy, db_path)
            # Без эмодзи: консоль .exe часто в cp1251/cp866 и падает на Unicode-символах.
            print(f"Настройки экрана перенесены: {legacy} -> {db_path}")
        except OSError as e:
            print(f"Не удалось перенести настройки экрана: {e}")
    return db_path


DB_PATH = _resolve_db_path()

SERVER_URL = os.environ.get(
    "MONITOR_SERVER_URL",
    "wss://monitor-pc-s5vu.onrender.com/ws/client",
)
# Локально: MONITOR_SERVER_URL=ws://localhost:5500/ws/client

FPS = 180
JPEG_QUALITY = 55
MAX_WIDTH = 1280


def init_db():
    # closing() реально закрывает соединение (голый with — нет, только коммитит)
    with closing(sqlite3.connect(DB_PATH)) as conn:
        # 1. Создаем таблицу, если ее вообще нет
        conn.execute("""
            CREATE TABLE IF NOT EXISTS identity (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                device_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 2. Безопасно добавляем колонку accepted в существующую базу (миграция)
        try:
            conn.execute("ALTER TABLE identity ADD COLUMN accepted INTEGER DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:
            # Колонка уже существует — пропускаем
            pass

        row = conn.execute("SELECT device_id, accepted FROM identity WHERE id=1").fetchone()

        if row:
            device_id, accepted = row[0], bool(row[1])
            # Третий элемент — is_new: код только что сгенерирован и его нужно
            # показать пользователю окном (а не просто вернуть молча).
            return device_id, accepted, False
        else:
            import secrets
            alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
            device_id = "-".join(
                "".join(secrets.choice(alphabet) for _ in range(4))
                for _ in range(3)
            )
            conn.execute(
                "INSERT INTO identity(id, device_id, accepted) VALUES(1, ?, 0)",
                (device_id,)
            )
            conn.commit()
            return device_id, False, True


def set_accepted():
    """Отмечает в базе, что согласие получено."""
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute("UPDATE identity SET accepted = 1 WHERE id = 1")
        conn.commit()


def consent_window():
    result = {"accepted": False}
    root = tk.Tk()
    root.title("See Screen — разрешение")
    root.geometry("520x260")
    root.resizable(False, False)

    title = tk.Label(
        root,
        text="Разрешение на передачу экрана",
        font=("Segoe UI", 16, "bold")
    )
    title.pack(pady=(28, 14))

    text = tk.Label(
        root,
        text="Ваши экраны будут передавать ваши данные на сайт!\n\n"
             "Передача начинается только после вашего согласия.",
        font=("Segoe UI", 11),
        justify="center"
    )
    text.pack()

    frame = tk.Frame(root)
    frame.pack(pady=24)

    def accept():
        result["accepted"] = True
        root.destroy()

    def reject():
        result["accepted"] = False
        root.destroy()

    tk.Button(
        frame, text="Согласен", width=16, height=2,
        command=accept
    ).pack(side="left", padx=8)

    tk.Button(
        frame, text="Отказ", width=16, height=2,
        command=reject
    ).pack(side="left", padx=8)

    root.protocol("WM_DELETE_WINDOW", reject)
    root.mainloop()
    return result["accepted"]


def show_code_window(device_id):
    """Простое окно с кодом доступа к экрану.

    Показывается ТОЛЬКО в момент генерации нового кода (первый запуск
    или удалённая база), при обычных запусках не беспокоит.
    """
    root = tk.Tk()
    root.title("Код для доступа к экрану")
    root.geometry("440x230")
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass

    tk.Label(
        root,
        text="Код для доступа к экрану",
        font=("Segoe UI", 15, "bold")
    ).pack(pady=(24, 6))

    tk.Label(
        root,
        text=device_id,
        font=("Consolas", 24, "bold")
    ).pack(pady=6)

    tk.Label(
        root,
        text="Введите этот код на сайте мониторинга,\nчтобы смотреть экран этого ПК.",
        font=("Segoe UI", 10),
        justify="center"
    ).pack()

    frame = tk.Frame(root)
    frame.pack(pady=14)

    def copy_code():
        root.clipboard_clear()
        root.clipboard_append(device_id)

    tk.Button(
        frame, text="Скопировать", width=14, height=2,
        command=copy_code
    ).pack(side="left", padx=8)

    tk.Button(
        frame, text="Понятно", width=14, height=2,
        command=root.destroy
    ).pack(side="left", padx=8)

    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


def get_cursor_pos():
    """Возвращает координаты курсора в глобальной системе координат Windows."""
    if sys.platform != "win32":
        raise RuntimeError("Курсор через ctypes доступен только на Windows")
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def capture_monitor(sct, monitor):
    shot = sct.grab(monitor)
    img = Image.frombytes("RGB", shot.size, shot.rgb)

    if img.width > MAX_WIDTH:
        new_h = int(img.height * MAX_WIDTH / img.width)
        img = img.resize((MAX_WIDTH, new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _connect(url, headers):
    """Возвращает асинхронный контекстный менеджер websockets.connect
    с совместимостью версий API (новые — additional_headers, старые — extra_headers)."""
    kwargs = {
        "max_size": 8 * 1024 * 1024,
        "ping_interval": 20,
        "ping_timeout": 20,
    }
    try:
        return websockets.connect(url, additional_headers=headers, **kwargs)
    except TypeError:
        return websockets.connect(url, extra_headers=headers, **kwargs)


async def stream(device_id):
    origin = "/".join(SERVER_URL.split("/")[:3])
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Origin": origin,
    }

    delay = 3
    while True:
        try:
            async with _connect(f"{SERVER_URL}/{device_id}", headers) as ws:
                delay = 3  # коннект удался — сбрасываем backoff
                with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as sct:
                    monitors = sct.monitors[1:]
                    if not monitors:
                        raise RuntimeError("Не найдено ни одного монитора")

                    interval = 1.0 / FPS

                    while True:
                        started = time.perf_counter()

                        cursor_x, cursor_y = get_cursor_pos()

                        for index, monitor in enumerate(monitors, start=1):
                            frame = await asyncio.to_thread(capture_monitor, sct, monitor)

                            rel_x = cursor_x - monitor["left"]
                            rel_y = cursor_y - monitor["top"]
                            if (0 <= rel_x <= monitor["width"] and
                                    0 <= rel_y <= monitor["height"]):
                                mouse_x, mouse_y = rel_x, rel_y
                            else:
                                mouse_x, mouse_y = None, None

                            await ws.send(json.dumps({
                                "type": "frame",
                                "monitor": index,
                                "width": monitor["width"],
                                "height": monitor["height"],
                                "mouse_x": mouse_x,
                                "mouse_y": mouse_y,
                                "image": frame
                            }))

                        elapsed = time.perf_counter() - started
                        await asyncio.sleep(max(0.001, interval - elapsed))

        except Exception as e:
            print("Соединение потеряно:", e)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

def run():
    global DB_PATH
    # Путь вычисляем здесь заново: под PyInstaller sys.frozen известен
    # только в рантайме .exe, а не в момент сборки/модульного импорта.
    DB_PATH = _resolve_db_path()
    try:
        device_id, accepted, is_new = init_db()
    except (sqlite3.OperationalError, OSError, RuntimeError) as e:
        print(f"ОШИБКА: не удалось создать/открыть базу настроек экрана ({DB_PATH}): {e}")
        print("   Положите .exe в папку с правом записи (не Program Files) "
              "или снимите атрибут «Только чтение» с .db-файлов.")
        return
    print("Ваш ID:", device_id)

    # Окно с кодом — только если код только что сгенерирован.
    # При обычных запусках (код уже есть в базе) молча идём дальше.
    if is_new:
        try:
            show_code_window(device_id)
        except tk.TclError as e:
            print(f"Не удалось показать окно с кодом: {e}")

    # Запрашиваем согласие только если пользователь еще не нажимал "Согласен"
    if not accepted:
        if consent_window():
            set_accepted()
        else:
            print("Пользователь отказался от передачи экрана.")
            return

    print("Передача экрана запущена.")
    asyncio.run(stream(device_id))
