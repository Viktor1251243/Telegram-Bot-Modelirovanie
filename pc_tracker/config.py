"""
Конфигурация приложения:
- определение BASE_DIR (папка, где физически лежит программа/exe)
- хранилище параметров (bot_token, allowed_users, startup_recipients) в SQLite
- сборка словаря CONFIG
- утилита получения загрузки ЦП "как в диспетчере задач"

Если нужно добавить новый настраиваемый параметр — добавьте его ключ
в ParametersDatabase.REQUIRED_KEYS и (при необходимости) геттер/сеттер,
а также прокиньте его в CONFIG.
"""

import os
import sys
import json
import sqlite3
import threading

import psutil

try:
    import wmi
    import pythoncom
except ImportError:
    wmi = None


# Абсолютный путь к папке, где физически лежит программа.
# Обычный запуск (python main.py / IDLE / двойной клик по .py) -> папка проекта.
# Собранный через PyInstaller/auto-py-to-exe .exe -> берём путь от sys.executable —
# это и есть папка с самим .exe файлом.
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    # config.py лежит в pc_tracker/, поэтому поднимаемся на уровень выше,
    # к корню проекта (туда же, где лежит main.py, stickers/, *.db).
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Укажите здесь ваше старое значение общего времени в СЕКУНДАХ
OLD_SYSTEM_SECONDS = 0.0

PARAMETERS_DB_PATH = os.path.join(BASE_DIR, "parameters.db")


class ParametersDatabase:
    """
    Хранит секретные/настраиваемые параметры (bot_token, allowed_users,
    startup_recipients) в SQLite вместо того, чтобы держать их прямо в коде.

    Таблица parameters: key TEXT PRIMARY KEY, value TEXT
    - bot_token хранится как обычная строка (TEXT), т.к. токен вида
      "123456:AAE..." не является чистым числом.
    - allowed_users / startup_recipients — это "arrow of string", хранятся
      как JSON-массив строк в текстовом поле, например: '["123", "456"]'.
    - Если параметр отсутствует, ячейка создаётся со значением NULL (None).
    """

    REQUIRED_KEYS = ("bot_token", "allowed_users", "startup_recipients", "blocked_sites")

    def __init__(self, db_path):
        self.db_path = db_path
        self.lock = threading.Lock()
        # Если файл/папка недоступны для записи (например, .exe лежит в
        # Program Files или у .db стоит атрибут "только чтение") —
        # переходим в режим read-only вместо падения с OperationalError:
        # чтение настроек (токен, списки) продолжает работать.
        self.readonly = False
        try:
            self._init()
        except sqlite3.OperationalError as e:
            self.readonly = True
            print(f"⚠️ parameters.db недоступен для записи ({e}). "
                  f"Настройки будут читаться, но изменения через бота "
                  f"сохраняться не будут. Положите программу в папку с правом записи.")

    def _init(self):
        with self.lock:
            with sqlite3.connect(self.db_path, check_same_thread=False) as conn:
                conn.execute('''CREATE TABLE IF NOT EXISTS parameters (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )''')
                conn.commit()
        for key in self.REQUIRED_KEYS:
            self._ensure_key_exists(key)

    def _ensure_key_exists(self, key):
        with self.lock:
            try:
                with sqlite3.connect(self.db_path) as conn:
                    row = conn.execute("SELECT 1 FROM parameters WHERE key=?", (key,)).fetchone()
                    if row is None:
                        conn.execute("INSERT INTO parameters (key, value) VALUES (?, NULL)", (key,))
                        conn.commit()
            except sqlite3.OperationalError as e:
                self.readonly = True
                print(f"⚠️ Не удалось создать ключ '{key}' в parameters.db ({e}). "
                      f"Работаю в режиме только чтения.")

    def _get_raw(self, key):
        with self.lock:
            try:
                with sqlite3.connect(self.db_path) as conn:
                    row = conn.execute("SELECT value FROM parameters WHERE key=?", (key,)).fetchone()
                    return row[0] if row else None
            except sqlite3.OperationalError:
                return None

    def _set_raw(self, key, value):
        if self.readonly:
            raise RuntimeError("parameters.db открыт только для чтения — "
                               "переместите программу в папку с правом записи.")
        with self.lock:
            try:
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute('''INSERT INTO parameters (key, value) VALUES (?, ?)
                                      ON CONFLICT(key) DO UPDATE SET value=excluded.value''',
                                   (key, value))
                    conn.commit()
            except sqlite3.OperationalError as e:
                self.readonly = True
                raise RuntimeError(f"Не удалось записать в parameters.db ({e}) — "
                                   f"переместите программу в папку с правом записи.")

    # ---- bot_token (TEXT) ----
    def get_token(self):
        return self._get_raw("bot_token")

    def set_token(self, token):
        self._set_raw("bot_token", token)

    # ---- allowed_users / startup_recipients (arrow of string -> JSON) ----
    def _get_str_list(self, key):
        raw = self._get_raw(key)
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
        # защита от не-списка: JSON-строка "abc" иначе распадётся на ['a','b','c']
        if isinstance(data, str):
            return [data]
        if not isinstance(data, list):
            return []
        return [str(v) for v in data]

    def _set_str_list(self, key, values):
        self._set_raw(key, json.dumps([str(v) for v in values]))

    def get_allowed_users(self):
        return self._get_str_list("allowed_users")

    def set_allowed_users(self, values):
        self._set_str_list("allowed_users", values)

    def get_startup_recipients(self):
        return self._get_str_list("startup_recipients")

    def set_startup_recipients(self, values):
        self._set_str_list("startup_recipients", values)

    # ---- blocked_sites (arrow of string -> JSON) ----
    # Список запрещённых сайтов, например: ["youtube.com", "tiktok.com"].
    # Сопоставление идёт по заголовку окна браузера (там обычно есть
    # название сайта), поэтому достаточно ядра домена.
    def get_blocked_sites(self):
        return self._get_str_list("blocked_sites")

    def set_blocked_sites(self, values):
        # Нормализуем: нижний регистр, без протокола и путей.
        cleaned = []
        for v in values:
            s = str(v).strip().lower()
            s = s.removeprefix("http://").removeprefix("https://").removeprefix("www.")
            s = s.split("/")[0].split("?")[0].strip()
            if s and s not in cleaned:
                cleaned.append(s)
        self._set_str_list("blocked_sites", cleaned)


params_db = ParametersDatabase(PARAMETERS_DB_PATH)

if not params_db.get_token():
    print(f"⚠️ В {PARAMETERS_DB_PATH} не задан bot_token (значение NULL). "
          f"Бот не будет запущен, пока параметр не будет заполнен.")

CONFIG = {
    "db_path": os.path.join(BASE_DIR, "usage.db"),
    "idle_threshold_sec": 60,
    "check_interval_sec": 10,
    "auto_save_interval_sec": 60,
    "bot_token": params_db.get_token(),
    "allowed_users": params_db.get_allowed_users(),
    "startup_recipients": params_db.get_startup_recipients(),
    "blocked_sites": params_db.get_blocked_sites(),
    # Как часто проверять открытые сайты (сек). 2 сек — компромисс между
    # скоростью реакции и нагрузкой на CPU (EnumWindows дешёвый).
    "site_check_interval_sec": 2,
    # Пауза между повторными убийствами одного и того же сайта (сек),
    # чтобы не спамить убийствами/уведомлениями пока браузер перезапускается.
    "siteblock_cooldown_sec": 15,
    # Файл-«пульс»: трекер обновляет его каждый цикл, а Дашборд/Панель
    # управления читают его, чтобы показать «трекер активен / не активен» —
    # это работает независимо от того, включён Telegram-бот или нет.
    "heartbeat_path": os.path.join(BASE_DIR, "tracker.heartbeat"),
}


def get_cpu_usage_like_task_manager():
    if wmi is None or sys.platform != "win32":
        return psutil.cpu_percent(interval=0.5)
    try:
        pythoncom.CoInitialize()
        c = wmi.WMI()
        items = c.Win32_PerfFormattedData_Counters_ProcessorInformation(Name="_Total")
        if items:
            return round(float(items[0].PercentProcessorUtility), 1)
    except Exception:
        pass
    finally:
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return psutil.cpu_percent(interval=0.5)
