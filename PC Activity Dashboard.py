import calendar
import csv
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO

import flet as ft
import flet_charts as fch
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side



# Абсолютный путь к папке, где физически лежит программа.
# Обычный запуск (python tracker.py / IDLE / двойной клик по .py) -> папка со скриптом.
# Собранный через PyInstaller/auto-py-to-exe .exe -> __file__ внутри exe указывает на
# временную папку распаковки (%TEMP%\_MEIxxxxx), а НЕ на папку с самим .exe, поэтому
# в этом случае берём путь от sys.executable — это и есть папка с .exe файлом.
import sys
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Определение папки, в которой физически лежит этот файл скрипта
SCRIPT_DIR = BASE_DIR
# Абсолютные пути к базам данных в той же папке
USAGE_DB_PATH = os.path.join(SCRIPT_DIR, "usage.db")
PARAMETERS_DB_PATH = os.path.join(SCRIPT_DIR, "parameters.db")
RECORDS_DB_PATH = os.path.join(SCRIPT_DIR, "records.db")
HEARTBEAT_PATH = os.path.join(SCRIPT_DIR, "tracker.heartbeat")
# Определение пути к файлу иконки
ICON_PATH = os.path.join(BASE_DIR, "stickers", "icon.ico")

HEARTBEAT_TIMEOUT = 30  # секунд

# ---------------------------------------------------------------------------
# Палитра тёмной темы
# ---------------------------------------------------------------------------
BG = "#0F1115"
SURFACE = "#191C22"
SURFACE_ALT = "#20242C"
BORDER = "#2B303B"
ACCENT = ft.Colors.CYAN_400
ACCENT_SOFT = ft.Colors.CYAN_100
MUTED = ft.Colors.WHITE_54
PALETTE = [
    ft.Colors.CYAN_400, ft.Colors.PURPLE_300, ft.Colors.AMBER_400, ft.Colors.PINK_300,
    ft.Colors.GREEN_400, ft.Colors.INDIGO_300, ft.Colors.ORANGE_400, ft.Colors.TEAL_300,
    ft.Colors.RED_300, ft.Colors.LIME_400, ft.Colors.DEEP_PURPLE_200, ft.Colors.LIGHT_BLUE_300,
]

# ===========================================================================
# ЧАСТЬ 1. usage.db — ТОЛЬКО ЧТЕНИЕ
# ===========================================================================
@dataclass
class DayRecord:
    day: date
    seconds: float

def read_usage_rows() -> list[DayRecord]:
    if not os.path.exists(USAGE_DB_PATH):
        return []
    uri = f"file:{USAGE_DB_PATH}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute(
                "SELECT date, total_seconds FROM daily_usage ORDER BY date ASC"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return []
    result = []
    for date_str, seconds in rows:
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue
        result.append(DayRecord(day=d, seconds=seconds or 0.0))
    return result

@dataclass
class AppUsageRecord:
    day: date
    app_name: str
    seconds: float

def read_app_usage_rows() -> list[AppUsageRecord]:
    """Читает разбивку активности по приложениям (таблица app_usage)."""
    if not os.path.exists(USAGE_DB_PATH):
        return []
    uri = f"file:{USAGE_DB_PATH}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute(
                "SELECT date, app_name, seconds FROM app_usage ORDER BY date ASC"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        # Таблицы app_usage ещё нет или база битая — показываем пусто, а не падаем
        return []
    result = []
    for date_str, app_name, seconds in rows:
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue
        result.append(AppUsageRecord(day=d, app_name=app_name or "Неизвестно", seconds=seconds or 0.0))
    return result

def filter_app_period(rows: list[AppUsageRecord], period: str) -> list[AppUsageRecord]:
    if not rows:
        return []
    today = date.today()
    if period == "today":
        return [r for r in rows if r.day == today]
    if period == "week":
        start = today - timedelta(days=6)
        return [r for r in rows if start <= r.day <= today]
    if period == "month":
        start = today - timedelta(days=29)
        return [r for r in rows if start <= r.day <= today]
    if period == "year":
        start = today - timedelta(days=364)
        return [r for r in rows if start <= r.day <= today]
    return rows  # "all"

def aggregate_apps(rows: list[AppUsageRecord], top_n: int = 15) -> list[tuple[str, float]]:
    """Суммирует секунды по каждому приложению и возвращает топ-N по убыванию."""
    buckets: dict[str, float] = {}
    for r in rows:
        buckets[r.app_name] = buckets.get(r.app_name, 0.0) + r.seconds
    ordered = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
    return ordered[:top_n]

@dataclass
class AuditLogRecord:
    id: int
    timestamp: str
    user_id: str
    username: str
    command: str
    allowed: bool

def read_audit_log_rows(limit: int = 500) -> list[AuditLogRecord]:
    """Читает лог вызовов команд бота (таблица audit_log), последние limit записей."""
    if not os.path.exists(USAGE_DB_PATH):
        return []
    uri = f"file:{USAGE_DB_PATH}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute(
                "SELECT id, timestamp, user_id, username, command, allowed "
                "FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        # Таблицы audit_log ещё нет или база битая — показываем пусто, а не падаем
        return []
    return [
        AuditLogRecord(id=r[0], timestamp=r[1], user_id=r[2] or "—",
                       username=r[3] or "Unknown", command=r[4] or "", allowed=bool(r[5]))
        for r in rows
    ]

def filter_period(rows: list[DayRecord], period: str) -> list[DayRecord]:
    if not rows:
        return []
    today = date.today()
    if period == "today":
        return [r for r in rows if r.day == today]
    if period == "week":
        start = today - timedelta(days=6)
        return [r for r in rows if start <= r.day <= today]
    if period == "month":
        start = today - timedelta(days=29)
        return [r for r in rows if start <= r.day <= today]
    if period == "year":
        start = today - timedelta(days=364)
        return [r for r in rows if start <= r.day <= today]
    return rows  # "all"

def rows_to_day_series(rows: list[DayRecord]) -> list[tuple[str, float]]:
    return [(r.day.strftime("%d.%m"), r.seconds) for r in sorted(rows, key=lambda r: r.day)]

def aggregate_by_month(rows: list[DayRecord]) -> list[tuple[str, float]]:
    buckets: dict[str, float] = {}
    for r in rows:
        key = r.day.strftime("%Y-%m")
        buckets[key] = buckets.get(key, 0.0) + r.seconds
    ordered_keys = sorted(buckets.keys())
    labels = []
    for k in ordered_keys:
        y, m = k.split("-")
        labels.append(f"{calendar.month_abbr[int(m)]} {y[2:]}")
    return list(zip(labels, (buckets[k] for k in ordered_keys)))

def choose_unit(values_seconds: list[float]) -> tuple[str, float]:
    minutes = [v / 60 for v in values_seconds]
    if any(m > 180 for m in minutes):
        return "ч", 3600.0
    return "мин", 60.0

def fmt_hm(seconds: float) -> str:
    return f"{seconds/60:.1f} мин ({seconds/3600:.2f} ч)"

# ===========================================================================
# ЧАСТЬ 2. parameters.db — ЧТЕНИЕ И ЗАПИСЬ
# ===========================================================================
class ParametersDatabase:
    REQUIRED_KEYS = ("bot_token", "allowed_users", "startup_recipients", "blocked_sites")
    def __init__(self, db_path):
        self.db_path = db_path
        self.lock = threading.Lock()
        self._init()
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
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT 1 FROM parameters WHERE key=?", (key,)).fetchone()
                if row is None:
                    conn.execute("INSERT INTO parameters (key, value) VALUES (?, NULL)", (key,))
                    conn.commit()
    def _get_raw(self, key):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT value FROM parameters WHERE key=?", (key,)).fetchone()
                return row[0] if row else None
    def _set_raw(self, key, value):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT INTO parameters (key, value) VALUES (?, ?)
                                 ON CONFLICT(key) DO UPDATE SET value=excluded.value''',
                              (key, value))
                conn.commit()
    def get_token(self):
        return self._get_raw("bot_token")
    def set_token(self, token):
        self._set_raw("bot_token", token)
    def _get_str_list(self, key):
        raw = self._get_raw(key)
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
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

# ===========================================================================
# ЧАСТЬ 2.5. records.db — РЕКОРДЫ
# ===========================================================================
class RecordsDatabase:
    def __init__(self, db_path):
        self.db_path = db_path
        self.lock = threading.Lock()
        self._init()
    # Ключ, под которым пароль панели прячется в records.db.
    # Таблица records_meta выглядит как безобидные системные метаданные,
    # поэтому никто не догадается искать пароль именно здесь 🤣
    PANEL_LOCK_KEY = "panel_lock_v1"

    def _init(self):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''CREATE TABLE IF NOT EXISTS records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    period_type TEXT NOT NULL,
                    period_value INTEGER NOT NULL,
                    record_type TEXT NOT NULL,
                    date TEXT,
                    seconds REAL,
                    created_at TEXT,
                    is_active INTEGER DEFAULT 1
                )''')
                # Безобидная на вид таблица-метаданные — сейф для пароля панели
                conn.execute('''CREATE TABLE IF NOT EXISTS records_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )''')
                conn.commit()
    def add_record(self, name, period_type, period_value, record_type, date, seconds):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT INTO records (name, period_type, period_value, record_type, date, seconds, created_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?)''',
                             (name, period_type, period_value, record_type, date, seconds, datetime.now().isoformat()))
                conn.commit()
    def get_all_records(self):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute("SELECT * FROM records ORDER BY created_at DESC").fetchall()
    def get_active_records(self):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute("SELECT * FROM records WHERE is_active=1 ORDER BY created_at DESC").fetchall()
    def toggle_record(self, record_id):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT is_active FROM records WHERE id=?", (record_id,)).fetchone()
                if row:
                    new_val = 0 if row[0] else 1
                    conn.execute("UPDATE records SET is_active=? WHERE id=?", (new_val, record_id))
                    conn.commit()
    def delete_record(self, record_id):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM records WHERE id=?", (record_id,))
                conn.commit()

    # --- Пароль панели (прячется в records.db) ---
    def _get_meta(self, key):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT value FROM records_meta WHERE key=?", (key,)).fetchone()
                return row[0] if row else None

    def _set_meta(self, key, value):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT INTO records_meta (key, value) VALUES (?, ?)
                                 ON CONFLICT(key) DO UPDATE SET value=excluded.value''',
                             (key, value))
                conn.commit()

    def _delete_meta(self, key):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM records_meta WHERE key=?", (key,))
                conn.commit()

    @staticmethod
    def _hash_password(password: str) -> str:
        salt = secrets.token_hex(16)
        iters = 200_000
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iters)
        return f"pbkdf2$sha256${iters}${salt}${dk.hex()}"

    @staticmethod
    def _check_password(password: str, stored: str) -> bool:
        try:
            _, algo, iters_s, salt, hash_hex = stored.split("$")
            if algo != "sha256":
                return False
            iters = int(iters_s)
            dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iters)
            return hmac.compare_digest(dk.hex(), hash_hex)
        except Exception:
            return False

    def has_panel_password(self) -> bool:
        return bool(self._get_meta(self.PANEL_LOCK_KEY))

    def set_panel_password(self, password: str):
        self._set_meta(self.PANEL_LOCK_KEY, self._hash_password(password))

    def verify_panel_password(self, password: str) -> bool:
        stored = self._get_meta(self.PANEL_LOCK_KEY)
        if not stored:
            return False
        return self._check_password(password, stored)

    def clear_panel_password(self):
        self._delete_meta(self.PANEL_LOCK_KEY)

# ===========================================================================
# ЧАСТЬ 3. Переиспользуемые визуальные компоненты
# ===========================================================================
def card(content: ft.Control, padding=20) -> ft.Container:
    return ft.Container(
        content=content,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        padding=padding,
    )

def empty_state(message: str) -> ft.Control:
    return ft.Container(
        content=ft.Column(
            [
                ft.Icon(ft.Icons.INSERT_CHART_OUTLINED, size=42, color=MUTED),
                ft.Text(message, color=MUTED, size=14),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        ),
        alignment=ft.Alignment.CENTER,
        height=300,
    )

def section_title(text: str, icon=None) -> ft.Control:
    children = []
    if icon:
        children.append(ft.Icon(icon, color=ACCENT, size=20))
    children.append(ft.Text(text, size=16, weight=ft.FontWeight.W_600))
    return ft.Row(children, spacing=8)

# ===========================================================================
# ЧАСТЬ 3.5. Пароль панели (хранится в records.db, чтобы никто не догадался 🤣)
# ===========================================================================
def build_lock_screen(page: ft.Page, on_unlocked) -> ft.Control:
    """Экран блокировки панели.

    - При первом открытии пароля нет → предлагает придумать и сохраняет
      хеш в records.db (таблица records_meta).
    - При следующих открытиях → просит ввести пароль.
    После успеха вызывает on_unlocked().
    Без диалогов и снекбаров — только обычные тексты, чтобы не падать.
    """
    records_db = RecordsDatabase(RECORDS_DB_PATH)
    try:
        first_run = not records_db.has_panel_password()
    except Exception:
        first_run = True

    title = ft.Text(
        "Придумайте пароль для панели" if first_run else "Введите пароль панели",
        size=22, weight=ft.FontWeight.BOLD,
    )
    subtitle = ft.Text(
        "Пароль сохранится в records.db — там его никто искать не будет"
        if first_run else
        "Панель заблокирована. Введите пароль, чтобы продолжить.",
        size=12, color=MUTED,
    )
    msg = ft.Text("", size=12)
    pw1 = ft.TextField(label="Пароль", password=True, can_reveal_password=True,
                       dense=True, border_color=BORDER, focused_border_color=ACCENT)
    pw2 = ft.TextField(label="Повторите пароль", password=True, can_reveal_password=True,
                       dense=True, border_color=BORDER, focused_border_color=ACCENT,
                       visible=first_run)

    def do_action(e=None):
        try:
            # пароль НЕ strip'аем: пробелы по краям — часть пароля, молча менять его нельзя
            p1 = pw1.value or ""
            if first_run:
                p2 = pw2.value or ""
                if len(p1) < 4:
                    msg.value = "Пароль слишком короткий — минимум 4 символа"
                    msg.color = ft.Colors.RED_300
                    page.update()
                    return
                if p1 != p2:
                    msg.value = "Пароли не совпадают"
                    msg.color = ft.Colors.RED_300
                    page.update()
                    return
                records_db.set_panel_password(p1)
                msg.value = "Пароль сохранён в records.db"
                msg.color = ft.Colors.GREEN_300
                page.update()
                on_unlocked()
            else:
                if records_db.verify_panel_password(p1):
                    msg.value = ""
                    page.update()
                    on_unlocked()
                else:
                    msg.value = "Неверный пароль"
                    msg.color = ft.Colors.RED_300
                    page.update()
        except Exception as ex:
            msg.value = f"Ошибка: {ex}"
            msg.color = ft.Colors.RED_300
            try:
                page.update()
            except Exception:
                pass

    pw1.on_submit = do_action
    pw2.on_submit = do_action
    btn = ft.FilledButton(
        "Сохранить пароль и войти" if first_run else "Разблокировать",
        icon=ft.Icons.SAVE if first_run else ft.Icons.LOCK_OPEN,
        on_click=do_action,
    )

    return ft.Container(
        content=ft.Column(
            [
                card(ft.Column([title, subtitle, pw1, pw2, msg, btn], spacing=12), padding=28),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        expand=True,
        alignment=ft.Alignment.CENTER,
        padding=28,
    )


def build_panel_password_card(page: ft.Page) -> ft.Control:
    """Карточка смены пароля панели для раздела Параметры. Без диалогов."""
    records_db = RecordsDatabase(RECORDS_DB_PATH)
    try:
        has_pw = records_db.has_panel_password()
    except Exception:
        has_pw = False
    status = ft.Text(
        "Пароль установлен" if has_pw else "Пароль не задан",
        size=12, color=ft.Colors.GREEN_300 if has_pw else ft.Colors.AMBER_300,
    )
    old_field = ft.TextField(label="Текущий пароль (если задан)", password=True,
                             can_reveal_password=True, dense=True,
                             border_color=BORDER, focused_border_color=ACCENT,
                             visible=has_pw)
    new_field = ft.TextField(label="Новый пароль (мин. 4 символа)", password=True,
                             can_reveal_password=True, dense=True,
                             border_color=BORDER, focused_border_color=ACCENT)
    confirm_field = ft.TextField(label="Повторите новый пароль", password=True,
                                 can_reveal_password=True, dense=True,
                                 border_color=BORDER, focused_border_color=ACCENT)
    msg = ft.Text("", size=12)

    def refresh_status():
        try:
            has = records_db.has_panel_password()
        except Exception:
            has = False
        status.value = "Пароль установлен" if has else "Пароль не задан"
        status.color = ft.Colors.GREEN_300 if has else ft.Colors.AMBER_300
        old_field.visible = has
        page.update()

    def change_pw(e=None):
        new_pw = new_field.value or ""
        confirm_pw = confirm_field.value or ""
        if len(new_pw) < 4:
            msg.value = "Новый пароль слишком короткий"
            msg.color = ft.Colors.RED_300
            page.update()
            return
        if new_pw != confirm_pw:
            msg.value = "Новые пароли не совпадают"
            msg.color = ft.Colors.RED_300
            page.update()
            return
        try:
            # Сброс только после ввода текущего (старого) пароля
            if records_db.has_panel_password():
                cur = old_field.value or ""
                if not cur:
                    msg.value = "Введите текущий пароль"
                    msg.color = ft.Colors.RED_300
                    page.update()
                    return
                if not records_db.verify_panel_password(cur):
                    msg.value = "Текущий пароль неверный"
                    msg.color = ft.Colors.RED_300
                    page.update()
                    return
            records_db.set_panel_password(new_pw)
        except Exception as ex:
            msg.value = f"Ошибка сохранения: {ex}"
            msg.color = ft.Colors.RED_300
            page.update()
            return
        old_field.value = ""
        new_field.value = ""
        confirm_field.value = ""
        msg.value = "Пароль панели обновлён (лежит в records.db)"
        msg.color = ft.Colors.GREEN_300
        refresh_status()

    return card(ft.Column([
        section_title("Пароль панели", ft.Icons.LOCK),
        ft.Text("Хранится в records.db (таблица records_meta) — там его никто искать не будет",
                size=12, color=MUTED),
        status,
        old_field,
        new_field,
        confirm_field,
        ft.Row([
            ft.FilledButton("Сбросить пароль", icon=ft.Icons.SAVE, on_click=change_pw),
        ], spacing=8, wrap=True),
        msg,
    ], spacing=10))


# ===========================================================================
# ЧАСТЬ 4. Heartbeat и проверка токена
# ===========================================================================
def get_tracker_status() -> tuple[bool, str]:
    if not os.path.exists(HEARTBEAT_PATH):
        return False, "Трекер не запущен"
    try:
        with open(HEARTBEAT_PATH, "r") as f:
            ts = float(f.read().strip())
        diff = time.time() - ts
        if diff < HEARTBEAT_TIMEOUT:
            return True, f"Активен ({int(diff)}с назад)"
        else:
            return False, f"Неактивен ({int(diff)}с назад)"
    except:
        return False, "Ошибка чтения heartbeat"

def check_telegram_token(token: str) -> tuple[bool, str]:
    if not token:
        return False, "Токен не задан"
    url = f"https://api.telegram.org/bot{token}/getMe"
    try:
        response = urllib.request.urlopen(url, timeout=5)
        data = json.loads(response.read().decode())
        if data.get("ok"):
            return True, f"@{data['result']['username']} ({data['result']['first_name']})"
        else:
            return False, data.get("description", "Неизвестная ошибка")
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.reason}"
    except Exception as e:
        return False, str(e)

# ===========================================================================
# ЧАСТЬ 5. Экспорт Excel/CSV
# ===========================================================================
def generate_excel_report(rows_data):
    if not rows_data:
        return None
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "История активности"
    headers = ["Дата", "Время (Секунды)", "Время (Минуты)", "Время (Часы)"]
    ws.append(headers)
    header_font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2C3E50", end_color="2C3E50", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center")
    for col_num in range(1, 5):
        cell = ws.cell(row=1, column=col_num)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
    thin_border = Border(
        left=Side(style='thin', color='BDC3C7'),
        right=Side(style='thin', color='BDC3C7'),
        top=Side(style='thin', color='BDC3C7'),
        bottom=Side(style='thin', color='BDC3C7')
    )
    data_font = Font(name="Arial", size=10)
    center_align = Alignment(horizontal="center")
    right_align = Alignment(horizontal="right")
    for row_idx, (date_str, total_sec) in enumerate(rows_data, start=2):
        total_min = round(total_sec / 60, 1)
        total_hour = round(total_sec / 3600, 2)
        ws.append([date_str, total_sec, total_min, total_hour])
        ws.cell(row=row_idx, column=1).alignment = center_align
        ws.cell(row=row_idx, column=2).alignment = right_align
        ws.cell(row=row_idx, column=3).alignment = right_align
        ws.cell(row=row_idx, column=4).alignment = right_align
        ws.cell(row=row_idx, column=2).number_format = '#,##0'
        ws.cell(row=row_idx, column=3).number_format = '#,##0.0'
        ws.cell(row=row_idx, column=4).number_format = '#,##0.00'
        for col_num in range(1, 5):
            c = ws.cell(row=row_idx, column=col_num)
            c.font = data_font
            c.border = thin_border
    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)
    file_path = os.path.join(SCRIPT_DIR, f"activity_report_{date.today().isoformat()}.xlsx")
    wb.save(file_path)
    return file_path

def generate_csv_report(rows_data):
    if not rows_data:
        return None
    file_path = os.path.join(SCRIPT_DIR, f"activity_report_{date.today().isoformat()}.csv")
    with open(file_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(["Дата", "Секунды", "Минуты", "Часы"])
        for date_str, total_sec in rows_data:
            total_min = round(total_sec / 60, 1)
            total_hour = round(total_sec / 3600, 2)
            writer.writerow([date_str, total_sec, total_min, total_hour])
    return file_path

# ===========================================================================
# ЧАСТЬ 6. Сохранение графика как PNG
# ===========================================================================
def save_chart_as_png(series, filename):
    labels = [s[0] for s in series]
    values_seconds = [s[1] for s in series]
    unit_label, divisor = choose_unit(values_seconds)
    values = [v / divisor for v in values_seconds]
    
    fig, ax = plt.subplots(figsize=(12, 6))
    colors = ['#2ecc71' if v > 0 else '#95a5a6' for v in values]
    bars = ax.bar(range(len(labels)), values, color=colors, alpha=0.8, edgecolor='black')
    ax.set_xlabel('Дата', fontsize=12, fontweight='bold')
    ax.set_ylabel(unit_label, fontsize=12, fontweight='bold')
    ax.set_title('Активность', fontsize=14, fontweight='bold', pad=20)
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels, rotation=45, ha='right')
    
    for bar, val in zip(bars, values):
        if val > 0:
            ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + (max(values)*0.01), 
                    f'{val:.1f}', ha='center', va='bottom', fontsize=9)
    
    ax.grid(axis='y', alpha=0.3, linestyle='--')
    ax.set_axisbelow(True)
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    max_val = max(values) if values else 10
    ax.set_ylim(0, max_val * 1.15 if max_val > 0 else 10)
    
    plt.tight_layout()
    plt.savefig(filename, dpi=150, bbox_inches='tight')
    plt.close(fig)
    return filename

# ===========================================================================
# ЧАСТЬ 7. Построение графиков/таблиц для раздела "Просмотр"
# ===========================================================================
def build_stat_card(seconds: float, label: str) -> ft.Control:
    return card(
        ft.Column(
            [
                ft.Text(label, size=13, color=MUTED),
                ft.Text(f"{seconds/3600:.2f} ч", size=40, weight=ft.FontWeight.BOLD, color=ACCENT),
                ft.Text(f"{seconds/60:.1f} мин · {seconds:.0f} сек", size=13, color=MUTED),
            ],
            spacing=4,
        ),
        padding=24,
    )

def build_today_view(rows: list[DayRecord]) -> ft.Control:
    today_rows = filter_period(rows, "today")
    seconds = today_rows[0].seconds if today_rows else 0.0
    if not today_rows:
        note = "Записей за сегодня в usage.db пока нет (трекер ещё не сохранял)."
    else:
        note = None
    col = ft.Column(
        [
            build_stat_card(seconds, f"Сегодня — {date.today().strftime('%d.%m.%Y')}"),
        ],
        spacing=12,
    )
    if note:
        col.controls.append(ft.Text(note, color=MUTED, size=12, italic=True))
    return col

def build_text_view(series: list[tuple[str, float]], label_header: str) -> ft.Control:
    if not series:
        return empty_state("Нет данных для отображения")
    rows_ui = []
    total = 0.0
    for label, seconds in reversed(series):
        total += seconds
        rows_ui.append(
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(label)),
                    ft.DataCell(ft.Text(f"{seconds/60:.1f}")),
                    ft.DataCell(ft.Text(f"{seconds/3600:.2f}")),
                ]
            )
        )
    table = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text(label_header)),
            ft.DataColumn(ft.Text("Минуты"), numeric=True),
            ft.DataColumn(ft.Text("Часы"), numeric=True),
        ],
        rows=rows_ui,
        heading_row_color=SURFACE_ALT,
        divider_thickness=0.4,
        column_spacing=32,
    )
    return ft.Column(
        [
            ft.Container(
                content=ft.Column([table], scroll=ft.ScrollMode.AUTO),
                height=420,
            ),
            ft.Divider(color=BORDER, height=1),
            ft.Text(f"Итого за период: {fmt_hm(total)}", color=MUTED, size=13),
        ],
        spacing=10,
    )

def build_bar_view(series: list[tuple[str, float]]) -> ft.Control:
    if not series:
        return empty_state("Нет данных для графика")
    labels = [s[0] for s in series]
    values_seconds = [s[1] for s in series]
    unit_label, divisor = choose_unit(values_seconds)
    values = [v / divisor for v in values_seconds]
    max_val = max(values) if values else 1.0
    groups = []
    for i, (label, val) in enumerate(zip(labels, values)):
        color = PALETTE[i % len(PALETTE)]
        groups.append(
            fch.BarChartGroup(
                x=i,
                rods=[
                    fch.BarChartRod(
                        to_y=val,
                        width=16 if len(series) <= 12 else 8,
                        color=color,
                        border_radius=6,
                        tooltip=f"{label}: {val:.1f} {unit_label}",
                    )
                ],
            )
        )
    step = max(1, len(labels) // 12)
    bottom_labels = [
        fch.ChartAxisLabel(value=i, label=labels[i])
        for i in range(0, len(labels), step)
    ]
    chart = fch.BarChart(
        groups=groups,
        min_y=0,
        max_y=max_val * 1.2 if max_val > 0 else 10,
        interactive=True,
        left_axis=fch.ChartAxis(label_size=42, title=ft.Text(unit_label, color=MUTED, size=12)),
        bottom_axis=fch.ChartAxis(labels=bottom_labels, label_size=34, show_labels=True),
        horizontal_grid_lines=fch.ChartGridLines(
            interval=(max_val / 4) if max_val else 1,
            color=ft.Colors.with_opacity(0.08, ft.Colors.WHITE),
        ),
        expand=True,
    )
    return ft.Container(content=chart, height=380, padding=ft.Padding(top=10, right=20, left=0, bottom=0))

PERIOD_CONFIG = {
    "today": {"label": "Сегодня", "icon": ft.Icons.TODAY},
    "week": {"label": "Неделя", "icon": ft.Icons.DATE_RANGE},
    "month": {"label": "Месяц", "icon": ft.Icons.CALENDAR_MONTH},
    "year": {"label": "Год", "icon": ft.Icons.CALENDAR_MONTH},
    "all": {"label": "Всё время", "icon": ft.Icons.ALL_INCLUSIVE},
}
MODE_CONFIG = {
    "text": {"label": "Таблица", "icon": ft.Icons.TABLE_CHART},
    "bar": {"label": "Столбцы", "icon": ft.Icons.BAR_CHART},
}

def build_view_content(period: str, mode: str) -> ft.Control:
    rows = read_usage_rows()
    if not rows:
        return empty_state("usage.db не найдена или пуста. Запусти основной трекер, чтобы начали накапливаться данные.")
    if period == "today":
        return build_today_view(rows)
    filtered = filter_period(rows, period)
    if period in ("week", "month"):
        series = rows_to_day_series(filtered)
        label_header = "Дата"
    else:
        series = aggregate_by_month(filtered)
        label_header = "Месяц"
    if mode == "text":
        return build_text_view(series, label_header)
    return build_bar_view(series)

# ===========================================================================
# ЧАСТЬ 8. Раздел "Параметры" (редактор parameters.db)
# ===========================================================================
def build_id_list_editor(
    page: ft.Page,
    title: str,
    icon,
    get_values,
    set_values,
    hint_text: str,
    status_column: ft.Column,
):
    list_column = ft.Column(spacing=6)
    new_value_field = ft.TextField(
        hint_text=hint_text,
        expand=True,
        dense=True,
        border_color=BORDER,
        focused_border_color=ACCENT,
    )
    def flash(message: str, error: bool = False):
        page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message),
                bgcolor=ft.Colors.RED_700 if error else ft.Colors.GREEN_700,
            )
        )
    def refresh_list():
        values = get_values()
        list_column.controls.clear()
        if not values:
            list_column.controls.append(ft.Text("Список пуст", color=MUTED, size=12, italic=True))
        for v in values:
            list_column.controls.append(build_row(v))
        page.update()
    def build_row(value: str) -> ft.Control:
        def confirm_delete(e):
            def do_delete(e2):
                current = get_values()
                if value in current:
                    current.remove(value)
                    set_values(current)
                page.pop_dialog()
                refresh_list()
                flash(f"ID {value} удалён")
            def cancel(e2):
                page.pop_dialog()
            dlg = ft.AlertDialog(
                modal=True,
                title=ft.Text("Удалить ID?"),
                content=ft.Text(f"Убрать {value} из списка «{title}»?"),
                actions=[
                    ft.TextButton("Отмена", on_click=cancel),
                    ft.FilledButton("Удалить", on_click=do_delete, style=ft.ButtonStyle(bgcolor=ft.Colors.RED_700)),
                ],
            )
            page.show_dialog(dlg)
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.PERSON, size=16, color=MUTED),
                    ft.Text(value, size=13, selectable=True, expand=True),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=18,
                        icon_color=ft.Colors.RED_300,
                        tooltip="Удалить",
                        on_click=confirm_delete,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            bgcolor=SURFACE_ALT,
            border_radius=10,
            padding=ft.Padding(left=10, right=10, top=4, bottom=4),
        )
    def add_value(e):
        raw = new_value_field.value.strip() if new_value_field.value else ""
        if not raw:
            flash("Введите ID перед добавлением", error=True)
            return
        try:
            int(raw)
        except ValueError:
            flash("ID должен быть числом (например 8478739107 или -5209065604)", error=True)
            return
        current = get_values()
        if raw in current:
            flash("Такой ID уже есть в списке", error=True)
            return
        current.append(raw)
        set_values(current)
        new_value_field.value = ""
        refresh_list()
        flash(f"ID {raw} добавлен")
    refresh_list()
    return card(
        ft.Column(
            [
                section_title(title, icon),
                ft.Container(content=list_column, padding=ft.Padding(top=6, bottom=6, left=0, right=0)),
                ft.Row(
                    [
                        new_value_field,
                        ft.IconButton(icon=ft.Icons.ADD_CIRCLE, icon_color=ACCENT, tooltip="Добавить", on_click=add_value),
                    ]
                ),
            ],
            spacing=8,
        )
    )

def build_token_editor(page: ft.Page, params_db: ParametersDatabase) -> ft.Control:
    current_token = params_db.get_token()
    token_field = ft.TextField(
        value=current_token or "",
        password=True,
        can_reveal_password=True,
        hint_text="Токен от @BotFather, например 123456789:AAExxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        border_color=BORDER,
        focused_border_color=ACCENT,
        dense=True,
    )
    status_text = ft.Text(
        "Токен задан" if current_token else "Токен не задан — бот не запустится",
        size=12,
        color=ft.Colors.GREEN_300 if current_token else ft.Colors.AMBER_300,
    )
    check_result = ft.Text("", size=12)
    
    def save_token(e):
        value = (token_field.value or "").strip()
        params_db.set_token(value if value else None)
        status_text.value = "Токен задан" if value else "Токен не задан — бот не запустится"
        status_text.color = ft.Colors.GREEN_300 if value else ft.Colors.AMBER_300
        page.show_dialog(ft.SnackBar(content=ft.Text("Токен сохранён в parameters.db"), bgcolor=ft.Colors.GREEN_700))
        page.update()
    
    def check_token(e):
        check_result.value = "Проверка..."
        check_result.color = ft.Colors.WHITE_54
        page.update()
        ok, message = check_telegram_token((token_field.value or "").strip())
        check_result.value = f"{'✅' if ok else '❌'} {message}"
        check_result.color = ft.Colors.GREEN_300 if ok else ft.Colors.RED_300
        page.update()
    
    return card(
        ft.Column(
            [
                section_title("Токен Telegram-бота", ft.Icons.KEY),
                token_field,
                ft.Row(
                    [
                        status_text,
                        ft.FilledButton("Проверить", icon=ft.Icons.VERIFIED, on_click=check_token),
                        ft.FilledButton("Сохранить", icon=ft.Icons.SAVE, on_click=save_token),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                check_result,
            ],
            spacing=10,
        )
    )

def build_settings_page(page: ft.Page, show_password_card: bool = False) -> ft.Control:
    """Страница настроек. Карточка сброса пароля панели показывается только
    там, где замок нужен (Control Panel передаёт show_password_card=True)."""
    params_db = ParametersDatabase(PARAMETERS_DB_PATH)
    status_column = ft.Column()
    settings_blocks: list = []
    if show_password_card:
        settings_blocks.append(build_panel_password_card(page))
    return ft.Column(
        [
            ft.Text("Параметры бота", size=22, weight=ft.FontWeight.BOLD),
            ft.Text(
                f"Хранятся в {PARAMETERS_DB_PATH}. Изменения применяются сразу — "
                f"основному скрипту (tracker.py) достаточно перезапуска, чтобы их подхватить.",
                size=12,
                color=MUTED,
            ),
            ft.Divider(color=BORDER, height=1),
            *settings_blocks,
            build_token_editor(page, params_db),
            build_id_list_editor(
                page,
                title="Allowed users (кому бот отвечает)",
                icon=ft.Icons.GROUP,
                get_values=params_db.get_allowed_users,
                set_values=params_db.set_allowed_users,
                hint_text="Telegram ID, например 8478739107",
                status_column=status_column,
            ),
            build_id_list_editor(
                page,
                title="Startup recipients (куда слать стартовый отчёт)",
                icon=ft.Icons.NOTIFICATIONS_ACTIVE,
                get_values=params_db.get_startup_recipients,
                set_values=params_db.set_startup_recipients,
                hint_text="Telegram ID или ID группы, например -5209065604",
                status_column=status_column,
            ),
        ],
        spacing=16,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )

# ===========================================================================
# ЧАСТЬ 9. Раздел "Просмотр"
# ===========================================================================
def build_view_page(page: ft.Page) -> ft.Control:
    state = {"period": "week", "mode": "bar"}
    content_area = ft.Container(expand=True)
    records_db = RecordsDatabase(RECORDS_DB_PATH)
    
    def refresh_content():
        content_area.content = build_view_content(state["period"], state["mode"])
        page.update()
    
    def on_period_change(e):
        state["period"] = e.control.selected[0] if e.control.selected else "week"
        mode_selector.disabled = state["period"] == "today"
        refresh_content()
    
    def on_mode_change(e):
        state["mode"] = e.control.selected[0] if e.control.selected else "text"
        refresh_content()
    
    def on_refresh_click(e):
        refresh_content()
        page.show_dialog(ft.SnackBar(content=ft.Text("Данные обновлены из usage.db"), bgcolor=ft.Colors.GREEN_700))
    
    def on_save_png(e):
        rows = read_usage_rows()
        if not rows:
            page.show_dialog(ft.SnackBar(content=ft.Text("Нет данных для сохранения"), bgcolor=ft.Colors.RED_700))
            return
        filtered = filter_period(rows, state["period"])
        if state["period"] in ("week", "month"):
            series = rows_to_day_series(filtered)
        else:
            series = aggregate_by_month(filtered)
        filename = os.path.join(SCRIPT_DIR, f"chart_{state['period']}_{date.today().isoformat()}.png")
        save_chart_as_png(series, filename)
        page.show_dialog(ft.SnackBar(content=ft.Text(f"График сохранён: {filename}"), bgcolor=ft.Colors.GREEN_700))
    
    def on_export_excel(e):
        rows = read_usage_rows()
        if not rows:
            page.show_dialog(ft.SnackBar(content=ft.Text("Нет данных для экспорта"), bgcolor=ft.Colors.RED_700))
            return
        rows_data = [(r.day.isoformat(), r.seconds) for r in rows]
        file_path = generate_excel_report(rows_data)
        if file_path:
            page.show_dialog(ft.SnackBar(content=ft.Text(f"Excel сохранён: {file_path}"), bgcolor=ft.Colors.GREEN_700))
    
    def on_export_csv(e):
        rows = read_usage_rows()
        if not rows:
            page.show_dialog(ft.SnackBar(content=ft.Text("Нет данных для экспорта"), bgcolor=ft.Colors.RED_700))
            return
        rows_data = [(r.day.isoformat(), r.seconds) for r in rows]
        file_path = generate_csv_report(rows_data)
        if file_path:
            page.show_dialog(ft.SnackBar(content=ft.Text(f"CSV сохранён: {file_path}"), bgcolor=ft.Colors.GREEN_700))
    
    period_selector = ft.SegmentedButton(
        segments=[
            ft.Segment(value=key, label=cfg["label"], icon=cfg["icon"])
            for key, cfg in PERIOD_CONFIG.items()
        ],
        selected=[state["period"]],
        allow_empty_selection=False,
        on_change=on_period_change,
    )
    mode_selector = ft.SegmentedButton(
        segments=[
            ft.Segment(value=key, label=cfg["label"], icon=cfg["icon"])
            for key, cfg in MODE_CONFIG.items()
        ],
        selected=[state["mode"]],
        allow_empty_selection=False,
        on_change=on_mode_change,
    )
    
    refresh_content()
    return ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Активность ПК", size=22, weight=ft.FontWeight.BOLD),
                    ft.IconButton(icon=ft.Icons.REFRESH, tooltip="Обновить из usage.db", on_click=on_refresh_click),
                    ft.IconButton(icon=ft.Icons.IMAGE, tooltip="Сохранить график как PNG", on_click=on_save_png),
                    ft.IconButton(icon=ft.Icons.TABLE_CHART, tooltip="Экспорт в Excel", on_click=on_export_excel),
                    ft.IconButton(icon=ft.Icons.DESCRIPTION, tooltip="Экспорт в CSV", on_click=on_export_csv)
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Text("Данные только для чтения — редактирование usage.db здесь недоступно.", size=12, color=MUTED),
            ft.Divider(color=BORDER, height=1),
            period_selector,
            mode_selector,
            ft.Container(content=content_area, expand=True, padding=ft.Padding(top=10, left=0, right=0, bottom=0)),
        ],
        spacing=14,
        expand=True,
    )

# ===========================================================================
# ЧАСТЬ 9.5. Раздел "Приложения" (app_usage — только чтение)
# ===========================================================================
def build_apps_text_view(series: list[tuple[str, float]]) -> ft.Control:
    if not series:
        return empty_state("Нет данных по приложениям за выбранный период")
    medals = ["🥇", "🥈", "🥉"]
    rows_ui = []
    total = 0.0
    for i, (app_name, seconds) in enumerate(series):
        total += seconds
        prefix = medals[i] if i < len(medals) else f"{i + 1}."
        rows_ui.append(
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(f"{prefix} {app_name}")),
                    ft.DataCell(ft.Text(f"{seconds/60:.1f}")),
                    ft.DataCell(ft.Text(f"{seconds/3600:.2f}")),
                ]
            )
        )
    table = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("Приложение")),
            ft.DataColumn(ft.Text("Минуты"), numeric=True),
            ft.DataColumn(ft.Text("Часы"), numeric=True),
        ],
        rows=rows_ui,
        heading_row_color=SURFACE_ALT,
        divider_thickness=0.4,
        column_spacing=32,
    )
    return ft.Column(
        [
            ft.Container(content=ft.Column([table], scroll=ft.ScrollMode.AUTO), height=420),
            ft.Divider(color=BORDER, height=1),
            ft.Text(f"Суммарно по топ-{len(series)}: {fmt_hm(total)}", color=MUTED, size=13),
        ],
        spacing=10,
    )

def build_apps_bar_view(series: list[tuple[str, float]]) -> ft.Control:
    if not series:
        return empty_state("Нет данных по приложениям за выбранный период")
    labels = [s[0] for s in series]
    values_seconds = [s[1] for s in series]
    unit_label, divisor = choose_unit(values_seconds)
    values = [v / divisor for v in values_seconds]
    max_val = max(values) if values else 1.0
    groups = []
    for i, (label, val) in enumerate(zip(labels, values)):
        color = PALETTE[i % len(PALETTE)]
        groups.append(
            fch.BarChartGroup(
                x=i,
                rods=[
                    fch.BarChartRod(
                        to_y=val,
                        width=16 if len(series) <= 12 else 8,
                        color=color,
                        border_radius=6,
                        tooltip=f"{label}: {val:.1f} {unit_label}",
                    )
                ],
            )
        )
    bottom_labels = [
        fch.ChartAxisLabel(value=i, label=labels[i][:12])
        for i in range(len(labels))
    ]
    chart = fch.BarChart(
        groups=groups,
        min_y=0,
        max_y=max_val * 1.2 if max_val > 0 else 10,
        interactive=True,
        left_axis=fch.ChartAxis(label_size=42, title=ft.Text(unit_label, color=MUTED, size=12)),
        bottom_axis=fch.ChartAxis(labels=bottom_labels, label_size=34, show_labels=True),
        horizontal_grid_lines=fch.ChartGridLines(
            interval=(max_val / 4) if max_val else 1,
            color=ft.Colors.with_opacity(0.08, ft.Colors.WHITE),
        ),
        expand=True,
    )
    return ft.Container(content=chart, height=380, padding=ft.Padding(top=10, right=20, left=0, bottom=0))

def build_apps_page(page: ft.Page) -> ft.Control:
    state = {"period": "week", "mode": "text"}
    content_area = ft.Container(expand=True)

    def refresh_content():
        rows = read_app_usage_rows()
        if not rows:
            content_area.content = empty_state(
                "Данных по приложениям пока нет. Либо таблица app_usage отсутствует "
                "в usage.db (нужна свежая версия tracker.py), либо трекер ещё ничего не записал."
            )
        else:
            filtered = filter_app_period(rows, state["period"])
            series = aggregate_apps(filtered, top_n=15)
            content_area.content = (
                build_apps_text_view(series) if state["mode"] == "text" else build_apps_bar_view(series)
            )
        page.update()

    def on_period_change(e):
        state["period"] = e.control.selected[0] if e.control.selected else "week"
        refresh_content()

    def on_mode_change(e):
        state["mode"] = e.control.selected[0] if e.control.selected else "text"
        refresh_content()

    def on_refresh_click(e):
        refresh_content()
        page.show_dialog(ft.SnackBar(content=ft.Text("Данные обновлены из usage.db"), bgcolor=ft.Colors.GREEN_700))

    period_selector = ft.SegmentedButton(
        segments=[
            ft.Segment(value=key, label=cfg["label"], icon=cfg["icon"])
            for key, cfg in PERIOD_CONFIG.items() if key != "today"
        ],
        selected=[state["period"]],
        allow_empty_selection=False,
        on_change=on_period_change,
    )
    mode_selector = ft.SegmentedButton(
        segments=[
            ft.Segment(value=key, label=cfg["label"], icon=cfg["icon"])
            for key, cfg in MODE_CONFIG.items()
        ],
        selected=[state["mode"]],
        allow_empty_selection=False,
        on_change=on_mode_change,
    )

    refresh_content()
    return ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Приложения", size=22, weight=ft.FontWeight.BOLD),
                    ft.IconButton(icon=ft.Icons.REFRESH, tooltip="Обновить из usage.db", on_click=on_refresh_click),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Text("Топ-15 приложений по времени активности за период. Только для чтения.", size=12, color=MUTED),
            ft.Divider(color=BORDER, height=1),
            period_selector,
            mode_selector,
            ft.Container(content=content_area, expand=True, padding=ft.Padding(top=10, left=0, right=0, bottom=0)),
        ],
        spacing=14,
        expand=True,
    )

# ===========================================================================
# ЧАСТЬ 9.7. Раздел "Аудит-лог" (audit_log — только чтение)
# ===========================================================================
def build_audit_table(logs: list[AuditLogRecord]) -> ft.Control:
    rows_ui = []
    for log in logs:
        status_icon = "✅" if log.allowed else "⛔"
        status_color = ft.Colors.GREEN_300 if log.allowed else ft.Colors.RED_300
        rows_ui.append(
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(log.timestamp, size=12)),
                    ft.DataCell(ft.Text(f"@{log.username}", size=12)),
                    ft.DataCell(ft.Text(log.user_id, size=12, selectable=True)),
                    ft.DataCell(ft.Text(log.command, size=12)),
                    ft.DataCell(ft.Text(status_icon, size=13, color=status_color)),
                ]
            )
        )
    table = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("Время")),
            ft.DataColumn(ft.Text("Пользователь")),
            ft.DataColumn(ft.Text("Telegram ID")),
            ft.DataColumn(ft.Text("Команда")),
            ft.DataColumn(ft.Text("Статус")),
        ],
        rows=rows_ui,
        heading_row_color=SURFACE_ALT,
        divider_thickness=0.4,
        column_spacing=24,
    )
    return ft.Column([table], scroll=ft.ScrollMode.AUTO, expand=True)

def build_audit_page(page: ft.Page) -> ft.Control:
    state = {"only_denied": False}
    content_area = ft.Container(expand=True)

    def refresh_content():
        logs = read_audit_log_rows(limit=500)
        if state["only_denied"]:
            logs = [l for l in logs if not l.allowed]
        if not logs:
            msg = (
                "Отклонённых попыток не найдено." if state["only_denied"] else
                "Аудит-лог пуст. Либо таблица audit_log отсутствует в usage.db "
                "(нужна свежая версия бота), либо команд ещё не вызывали."
            )
            content_area.content = empty_state(msg)
        else:
            content_area.content = build_audit_table(logs)
        page.update()

    def on_filter_change(e):
        state["only_denied"] = e.control.value
        refresh_content()

    def on_refresh_click(e):
        refresh_content()
        page.show_dialog(ft.SnackBar(content=ft.Text("Лог обновлён из usage.db"), bgcolor=ft.Colors.GREEN_700))

    filter_switch = ft.Switch(
        label="Только отклонённые (⛔)",
        value=False,
        on_change=on_filter_change,
        active_color=ft.Colors.RED_300,
    )

    refresh_content()
    return ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Аудит-лог команд бота", size=22, weight=ft.FontWeight.BOLD),
                    ft.IconButton(icon=ft.Icons.REFRESH, tooltip="Обновить из usage.db", on_click=on_refresh_click),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Text(
                "Кто и когда вызывал команды бота — последние 500 записей (включая отклонённые). Только для чтения.",
                size=12, color=MUTED,
            ),
            filter_switch,
            ft.Divider(color=BORDER, height=1),
            ft.Container(content=content_area, expand=True, padding=ft.Padding(top=10, left=0, right=0, bottom=0)),
        ],
        spacing=14,
        expand=True,
    )

# ===========================================================================
# ЧАСТЬ 10. Раздел "Рекорды"
# ===========================================================================
def build_records_page(page: ft.Page) -> ft.Control:
    records_db = RecordsDatabase(RECORDS_DB_PATH)
    records_column = ft.Column(spacing=10)
    
    def flash(message: str, error: bool = False):
        page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message),
                bgcolor=ft.Colors.RED_700 if error else ft.Colors.GREEN_700,
            )
        )
    
    def refresh_records():
        records_column.controls.clear()
        records = records_db.get_all_records()
        if not records:
            records_column.controls.append(ft.Text("Нет сохранённых рекордов", color=MUTED, size=12, italic=True))
        for rec in records:
            records_column.controls.append(build_record_card(rec))
        page.update()
    
    def build_record_card(rec) -> ft.Control:
        rec_id, name, period_type, period_value, record_type, date, seconds, created_at, is_active = rec
        icon = ft.Icons.TRENDING_UP if record_type == "max" else ft.Icons.TRENDING_DOWN
        color = ft.Colors.GREEN_400 if record_type == "max" else ft.Colors.ORANGE_400
        return card(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(icon, color=color, size=20),
                            ft.Text(name, size=14, weight=ft.FontWeight.W_600, expand=True),
                            ft.IconButton(
                                icon=ft.Icons.TOGGLE_ON if is_active else ft.Icons.TOGGLE_OFF,
                                icon_color=ft.Colors.GREEN_400 if is_active else ft.Colors.GREY,
                                tooltip="Активировать/Деактивировать",
                                on_click=lambda e, rid=rec_id: toggle_record(rid),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_color=ft.Colors.RED_300,
                                tooltip="Удалить",
                                on_click=lambda e, rid=rec_id: delete_record(rid),
                            ),
                        ]
                    ),
                    ft.Text(f"{period_type} · {record_type}", size=12, color=MUTED),
                    ft.Text(f"{seconds/3600:.2f} ч ({seconds/60:.1f} мин)", size=16, weight=ft.FontWeight.BOLD, color=ACCENT),
                    ft.Text(f"Дата: {date or 'Н/Д'}", size=11, color=MUTED),
                ],
                spacing=4,
            ),
            padding=16,
        )
    
    def toggle_record(record_id):
        records_db.toggle_record(record_id)
        refresh_records()
        flash("Статус рекорда изменён")
    
    def delete_record(record_id):
        def do_delete(e):
            records_db.delete_record(record_id)
            page.pop_dialog()
            refresh_records()
            flash("Рекорд удалён")
        def cancel(e):
            page.pop_dialog()
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Удалить рекорд?"),
            content=ft.Text("Это действие нельзя отменить."),
            actions=[
                ft.TextButton("Отмена", on_click=cancel),
                ft.FilledButton("Удалить", on_click=do_delete, style=ft.ButtonStyle(bgcolor=ft.Colors.RED_700)),
            ],
        )
        page.show_dialog(dlg)
    
    def create_record(e):
        name = name_field.value.strip()
        period_type = period_dropdown.value
        record_type = type_dropdown.value
        if not name:
            flash("Введите название рекорда", error=True)
            return
        rows = read_usage_rows()
        if not rows:
            flash("Нет данных в usage.db", error=True)
            return
        filtered = filter_period(rows, period_type)
        if not filtered:
            flash(f"Нет данных за период: {period_type}", error=True)
            return
        if record_type == "max":
            best = max(filtered, key=lambda r: r.seconds)
        else:
            best = min(filtered, key=lambda r: r.seconds)
        records_db.add_record(name, period_type, 0, record_type, best.day.isoformat(), best.seconds)
        name_field.value = ""
        refresh_records()
        flash(f"Рекорд '{name}' сохранён: {best.seconds/60:.1f} мин")
    
    name_field = ft.TextField(
        hint_text="Название рекорда, например 'Самый активный день'",
        border_color=BORDER,
        focused_border_color=ACCENT,
        dense=True,
    )
    period_dropdown = ft.Dropdown(
        label="Период",
        value="week",
        options=[
            ft.dropdown.Option("week", "Неделя"),
            ft.dropdown.Option("month", "Месяц"),
            ft.dropdown.Option("year", "Год"),
            ft.dropdown.Option("all", "Всё время"),
        ],
        border_color=BORDER,
        focused_border_color=ACCENT,
    )
    type_dropdown = ft.Dropdown(
        label="Тип",
        value="max",
        options=[
            ft.dropdown.Option("max", "Максимум (самый активный)"),
            ft.dropdown.Option("min", "Минимум (самый спокойный)"),
        ],
        border_color=BORDER,
        focused_border_color=ACCENT,
    )
    
    refresh_records()
    return ft.Column(
        [
            ft.Text("Рекорды активности", size=22, weight=ft.FontWeight.BOLD),
            ft.Text("Сохраняйте рекорды за выбранный период. Активные рекорды отображаются над графиком.", size=12, color=MUTED),
            ft.Divider(color=BORDER, height=1),
            card(
                ft.Column(
                    [
                        section_title("Создать новый рекорд", ft.Icons.ADD_CIRCLE),
                        name_field,
                        ft.Row([period_dropdown, type_dropdown], spacing=12),
                        ft.FilledButton("Сохранить рекорд", icon=ft.Icons.SAVE, on_click=create_record),
                    ],
                    spacing=10,
                )
            ),
            ft.Text("Сохранённые рекорды", size=16, weight=ft.FontWeight.W_600),
            ft.Container(content=records_column, expand=True, padding=ft.Padding(top=10, left=0, right=0, bottom=0)),
        ],
        spacing=16,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )

# ===========================================================================
# ЧАСТЬ 11. main()
# ===========================================================================
def main(page: ft.Page):
    page.title = "PC Activity Dashboard"

    # Установка иконки приложения (если файл существует)
    if os.path.exists(ICON_PATH):
        page.window.icon = ICON_PATH  # Для современных версий Flet
        # page.icon = ICON_PATH       # Раскомментируйте, если используете старую версию Flet
    
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.CYAN, use_material3=True)
    page.dark_theme = ft.Theme(color_scheme_seed=ft.Colors.CYAN, use_material3=True)
    page.padding = 0
    page.window.width = 1080
    page.window.height = 760
    page.window.min_width = 760
    page.window.min_height = 560
    
    body = ft.Container(expand=True, padding=28)
    heartbeat_indicator = ft.Row(
        [
            ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=12, color=ft.Colors.GREY),
            ft.Text("Проверка...", size=12, color=MUTED),
        ],
        spacing=6,
    )
    
    async def update_heartbeat():
        is_active, message = get_tracker_status()
        heartbeat_indicator.controls[0].color = ft.Colors.GREEN_400 if is_active else ft.Colors.RED_400
        heartbeat_indicator.controls[1].value = message
        heartbeat_indicator.controls[1].color = ft.Colors.GREEN_400 if is_active else ft.Colors.RED_400
        page.update()

    def heartbeat_loop():
        while True:
            time.sleep(5)
            try:
                page.run_task(update_heartbeat)
            except Exception:
                pass  # страница закрыта — поток-daemon умрёт вместе с процессом
    
    import threading
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    
    def show_view(e=None):
        nav_rail.selected_index = 0
        body.content = build_view_page(page)
        page.update()
    
    def show_settings(e=None):
        # selected_index не трогаем: допустимы только 0..N-1, -1 роняет NavigationRail
        body.content = build_settings_page(page)
        page.update()
    
    def show_records(e=None):
        nav_rail.selected_index = 1
        body.content = build_records_page(page)
        page.update()

    def show_apps(e=None):
        nav_rail.selected_index = 2
        body.content = build_apps_page(page)
        page.update()

    def show_audit(e=None):
        # selected_index не трогаем: допустимы только 0..N-1, -1 роняет NavigationRail
        body.content = build_audit_page(page)
        page.update()

    def on_nav_change(e):
        index = e.control.selected_index
        if index == 0:
            show_view()
        elif index == 1:
            show_records()
        elif index == 2:
            show_apps()
        elif index == 3:
            show_audit()
        else:
            show_view()
    
    nav_rail = ft.NavigationRail(
        selected_index=0,
        label_type=ft.NavigationRailLabelType.ALL,
        min_width=90,
        bgcolor=SURFACE,
        destinations=[
            ft.NavigationRailDestination(icon=ft.Icons.BAR_CHART_OUTLINED, selected_icon=ft.Icons.BAR_CHART, label="Просмотр"),
            ft.NavigationRailDestination(icon=ft.Icons.TRENDING_UP, selected_icon=ft.Icons.TRENDING_UP, label="Рекорды"),
            ft.NavigationRailDestination(icon=ft.Icons.APPS_OUTLINED, selected_icon=ft.Icons.APPS, label="Приложения"),
            ft.NavigationRailDestination(icon=ft.Icons.HISTORY_OUTLINED, selected_icon=ft.Icons.HISTORY, label="Аудит"),
        ],
        on_change=on_nav_change,
    )
    
    # ПАРОЛЬ ДЛЯ ДАШБОРДА ОТКЛЮЧЁН — весь блок ниже закомментирован.
    # Чтобы вернуть замок: раскомментируй блок и замени show_view() в конце на _show_lock().
    # state = {"unlocked": False}
    #
    # def _unlock():
    #     state["unlocked"] = True
    #     show_view()
    #
    # def _show_lock():
    #     state["unlocked"] = False
    #     try:
    #         nav_rail.selected_index = 0
    #     except Exception:
    #         pass
    #     body.content = build_lock_screen(page, on_unlocked=_unlock)
    #     try:
    #         page.update()
    #     except Exception:
    #         pass
    #
    # _orig_show_view = show_view
    #
    # def show_view(e=None):
    #     if not state["unlocked"]:
    #         _show_lock()
    #         return
    #     _orig_show_view(e)
    #
    # def show_records_locked(e=None):
    #     if not state["unlocked"]:
    #         _show_lock()
    #         return
    #     nav_rail.selected_index = 1
    #     body.content = build_records_page(page)
    #     page.update()
    #
    # def show_apps_locked(e=None):
    #     if not state["unlocked"]:
    #         _show_lock()
    #         return
    #     nav_rail.selected_index = 2
    #     body.content = build_apps_page(page)
    #     page.update()
    #
    # def on_nav_change(e):
    #     index = e.control.selected_index
    #     if not state["unlocked"]:
    #         _show_lock()
    #         return
    #     if index == 0:
    #         state["unlocked"] = True
    #         _orig_show_view()
    #     elif index == -1:
    #         show_settings()
    #     elif index == 1:
    #         show_records_locked(e)
    #     elif index == 2:
    #         show_apps_locked(e)
    #     else:
    #         state["unlocked"] = True
    #         _orig_show_view()
    #
    # # подменяем обработчик навигации на версию с проверкой блокировки
    # try:
    #     nav_rail.on_change = on_nav_change
    # except Exception:
    #     pass

    page.add(
        ft.Row(
            [
                nav_rail,
                ft.VerticalDivider(width=1, color=BORDER),
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text("PC Activity Dashboard", size=18, weight=ft.FontWeight.BOLD),
                                ft.Container(expand=True),
                                heartbeat_indicator,
                            ],
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        ),
                        ft.Divider(color=BORDER, height=1),
                        body,
                    ],
                    expand=True,
                ),
            ],
            expand=True,
            spacing=0,
        )
    )

    # 🔒 Пароль панели ОТКЛЮЧЁН для дашборда (замок остался только в Control Panel).
    # Было: первый запуск — создать (сохранится в records.db), дальше — вводить.
    # _show_lock()
    show_view()

if __name__ == "__main__":
    ft.run(main)
