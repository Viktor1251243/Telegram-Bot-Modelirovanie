"""
Трекер активности: слушает мышь/клавиатуру (только факт активности,
без записи нажатий), считает секунды активного времени и периодически
сохраняет их в UsageDatabase.
"""

import time
from datetime import date, datetime

from pynput import mouse, keyboard

from .database import UsageDatabase
from .active_app import get_active_app_name


class UsageTracker:
    def __init__(self, config):
        self.config = config
        self.db = UsageDatabase(config["db_path"])
        self.idle_threshold = config["idle_threshold_sec"]
        self.check_interval = config["check_interval_sec"]
        self.auto_save_interval = config["auto_save_interval_sec"]
        self.today_key = date.today().isoformat()
        self.total_seconds = self.db.get_seconds(self.today_key)
        self.last_active = time.time()
        self.last_check = time.time()
        self.last_save = time.time()
        self.start_time = time.time()
        # Накопленное (ещё не сохранённое в БД) время по приложениям за сегодня
        self.app_seconds = {}
        # Путь к файлу-«пульсу» для индикатора «трекер активен» в Дашборде/
        # Панели управления (работает и без Telegram-бота).
        self.heartbeat_path = config.get("heartbeat_path")
        self.m_listener = mouse.Listener(
            on_move=lambda x, y: self._activity(),
            on_click=lambda x, y, b, p: p and self._activity()
        )
        self.k_listener = keyboard.Listener(on_press=lambda e: self._activity())

    def _activity(self):
        self.last_active = time.time()

    def _write_heartbeat(self):
        """Обновляет файл-«пульс», чтобы GUI знал, что трекер жив прямо сейчас."""
        if not self.heartbeat_path:
            return
        try:
            with open(self.heartbeat_path, "w") as f:
                f.write(str(time.time()))
        except Exception as e:
            print(f"⚠️ Не удалось обновить heartbeat: {e}")

    def get_live_info(self):
        now = time.time()
        idle_sec = now - self.last_active
        is_active = idle_sec < self.idle_threshold
        idle_min = round(idle_sec / 60, 1)
        return is_active, idle_min

    def _flush_app_seconds(self, date_key):
        """Сбрасывает накопленное время по приложениям в БД и очищает буфер."""
        for app_name, seconds in self.app_seconds.items():
            self.db.add_app_seconds(date_key, app_name, seconds)
        self.app_seconds = {}

    def run(self):
        print(f"[{datetime.now()}] 🖥️ Трекер запущен (SQLite). День: {self.today_key}")
        self.m_listener.start()
        self.k_listener.start()
        self._write_heartbeat()
        try:
            while True:
                time.sleep(self.check_interval)
                now = time.time()
                self._write_heartbeat()
                current_today = date.today().isoformat()
                if current_today != self.today_key:
                    self.db.upsert_day(self.today_key, self.total_seconds, self.start_time, now, self.last_active)
                    self._flush_app_seconds(self.today_key)
                    print(f"\n📅 Смена дня. Сохранено за {self.today_key}: {self.total_seconds / 60:.1f} min")
                    self.today_key = current_today
                    self.total_seconds = 0
                    self.start_time = now
                    self.last_active = now
                    self.last_check = now
                    self.last_save = now
                    print(f"🆕 Новый день: {self.today_key}\n")
                    continue
                is_active_now = now - self.last_active < self.idle_threshold
                if is_active_now:
                    elapsed = now - self.last_check
                    self.total_seconds += elapsed
                    # Учитываем время в разрезе приложений только пока пользователь активен
                    app_name = get_active_app_name()
                    if app_name:
                        self.app_seconds[app_name] = self.app_seconds.get(app_name, 0) + elapsed
                self.last_check = now
                if now - self.last_save > self.auto_save_interval:
                    self.db.upsert_day(self.today_key, self.total_seconds, self.start_time, None, self.last_active)
                    self._flush_app_seconds(self.today_key)
                    self.last_save = now
                    print(f"💾 Автосохранение: {self.total_seconds / 60:.1f} мин")
        except KeyboardInterrupt:
            print("\n⏹️ Завершение...")
        finally:
            self.db.upsert_day(self.today_key, self.total_seconds, self.start_time, time.time(), self.last_active)
            self._flush_app_seconds(self.today_key)
            self.m_listener.stop()
            self.k_listener.stop()
            print(f"✅ Данные сохранены. Итог: {self.total_seconds / 60:.1f} мин ({self.total_seconds:.0f} сек)")
