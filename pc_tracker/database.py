"""
Работа с БД активности пользователя (daily_usage): чтение/запись
статистики по дням, выборки за диапазон дат и т.д.
"""

import sqlite3
import threading
from datetime import date, timedelta, datetime


class UsageDatabase:
    def __init__(self, db_path):
        self.db_path = db_path
        self.lock = threading.Lock()
        self._init()

    def _init(self):
        with self.lock:
            with sqlite3.connect(self.db_path, check_same_thread=False) as conn:
                conn.execute('''CREATE TABLE IF NOT EXISTS daily_usage (
                    date TEXT PRIMARY KEY,
                    total_seconds REAL DEFAULT 0,
                    total_minutes REAL DEFAULT 0,
                    start_time REAL,
                    end_time REAL,
                    last_active REAL
                )''')
                conn.execute('''CREATE TABLE IF NOT EXISTS app_usage (
                    date TEXT,
                    app_name TEXT,
                    seconds REAL DEFAULT 0,
                    PRIMARY KEY (date, app_name)
                )''')
                conn.execute('''CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    user_id TEXT,
                    username TEXT,
                    command TEXT,
                    allowed INTEGER
                )''')
                conn.commit()

    def get_seconds(self, date_str):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT total_seconds FROM daily_usage WHERE date=?", (date_str,)).fetchone()
                return row[0] if row else 0.0

    def upsert_day(self, date_str, seconds, start_time, end_time, last_active):
        minutes = round(seconds / 60.0, 2)
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT OR REPLACE INTO daily_usage 
                                (date, total_seconds, total_minutes, start_time, end_time, last_active)
                                VALUES (?, ?, ?, ?, ?, ?)''',
                             (date_str, seconds, minutes, start_time, end_time, last_active))
                conn.commit()

    def get_range(self, days=7):
        today = date.today()
        dates = [(today - timedelta(days=i)).isoformat() for i in range(days)]
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                rows = conn.execute(
                    f"SELECT date, total_seconds FROM daily_usage WHERE date IN ({','.join('?' * len(dates))})",
                    dates
                ).fetchall()
        return {r[0]: r[1] for r in rows}

    def get_total(self):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute("SELECT SUM(total_seconds) FROM daily_usage").fetchone()
                return row[0] if row and row[0] else 0.0

    def get_all_days(self):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute("SELECT date, total_seconds FROM daily_usage ORDER BY date DESC").fetchall()

    # ==================== Разбивка активности по приложениям ====================

    def add_app_seconds(self, date_str, app_name, seconds):
        """Прибавляет seconds к накопленному времени app_name за date_str."""
        if not app_name or seconds <= 0:
            return
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT INTO app_usage (date, app_name, seconds)
                                 VALUES (?, ?, ?)
                                 ON CONFLICT(date, app_name)
                                 DO UPDATE SET seconds = seconds + excluded.seconds''',
                             (date_str, app_name, seconds))
                conn.commit()

    def get_top_apps(self, date_str, limit=5):
        """Топ приложений по времени активности за конкретный день."""
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute(
                    "SELECT app_name, seconds FROM app_usage WHERE date=? ORDER BY seconds DESC LIMIT ?",
                    (date_str, limit)
                ).fetchall()

    def get_top_apps_range(self, days=7, limit=5):
        """Топ приложений по суммарному времени за последние days дней."""
        today = date.today()
        dates = [(today - timedelta(days=i)).isoformat() for i in range(days)]
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                placeholders = ','.join('?' * len(dates))
                return conn.execute(
                    f"SELECT app_name, SUM(seconds) as total FROM app_usage "
                    f"WHERE date IN ({placeholders}) GROUP BY app_name ORDER BY total DESC LIMIT ?",
                    dates + [limit]
                ).fetchall()

    # ==================== Аудит-лог команд бота ====================

    def log_command(self, user_id, username, command, allowed):
        """Записывает факт вызова команды: кем, когда, разрешено или нет."""
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute('''INSERT INTO audit_log (timestamp, user_id, username, command, allowed)
                                 VALUES (?, ?, ?, ?, ?)''',
                             (datetime.now().isoformat(timespec='seconds'),
                              str(user_id), username or "—", command, int(bool(allowed))))
                conn.commit()

    def get_recent_logs(self, limit=20):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute(
                    "SELECT timestamp, user_id, username, command, allowed "
                    "FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()

    def get_denied_logs(self, limit=20):
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                return conn.execute(
                    "SELECT timestamp, user_id, username, command "
                    "FROM audit_log WHERE allowed=0 ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
