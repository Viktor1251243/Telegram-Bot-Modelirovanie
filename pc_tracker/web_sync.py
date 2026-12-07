"""
WebSync — модуль трекера для связи с WebApp-бэкендом.

Что делает:
1. При первом запуске: POST /api/devices/register -> получает пару
   (parent_code P-..., child_code C-...), сохраняет в pair.json рядом
   с модулем, печатает оба кода (P-код отдать родителю для регистрации
   на сайте, C-код никуда вводить не надо — трекер сам его использует).
2. Каждые `report_interval` сек: читает usage.db (daily_usage за сегодня,
   app_usage за сегодня, новые строки audit_log) и шлёт POST /api/report
   + heartbeat. Никаких новых зависимостей — только urllib из stdlib.
   При первом успешном коннекте делает backfill: отправляет ВСЮ историю
   (все дни daily_usage + app_usage + audit_log), чтобы сайт показывал
   неделю/месяц/год/всего, а не только данные с момента подключения.
   Факт backfill'а и последний отправленный audit id хранятся в pair.json.
3. Каждые `poll_interval` сек: GET /api/devices/commands?child_code=...
   Забирает команды «по запросу» (screenshot / webcam / block_sites / message).
   Обработчики команд подключаются снаружи через `on_command` — чтобы не
   тащить сюда mss/OpenCV, WebSync только доставляет команду и отправляет
   результат обратно (POST /api/devices/command_result).

Подключение в Tracker/main.py (3 строки):

    from pc_tracker.web_sync import WebSync   # скопируйте этот файл в Tracker/pc_tracker/
    sync = WebSync(server_url="https://ВАШ-БЭКЕНД.onrender.com", db_path=CONFIG["db_path"])
    sync.start_in_background(on_command=my_handler)  # или sync.start_in_background() без команд

Локальный тест без сервера бэкенда не нужен — модуль молча ждёт сервер
и ретраит с паузой, трекер продолжает работать офлайн.
"""

import json
import socket
import sqlite3
import threading
import time
import urllib.request
import urllib.parse
import urllib.error
from contextlib import closing
from datetime import date
from pathlib import Path

PAIR_FILE = Path(__file__).resolve().parent / "pair.json"


def _log(msg):
    """Печать без падения на cp1251-консолях (эмодзи режем)."""
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("cp1251", "replace").decode("cp1251"))


class WebSync:
    def __init__(self, server_url, db_path, report_interval=60, poll_interval=15):
        self.server = server_url.rstrip("/")
        self.db_path = db_path
        self.report_interval = report_interval
        self.poll_interval = poll_interval
        self.pair = self._load_pair()
        self._stop = threading.Event()
        self._last_audit_id = self.pair.get("last_audit_id", 0)
        self.on_command = None

    # ---------- пара ID ----------

    def _load_pair(self):
        if PAIR_FILE.exists():
            try:
                data = json.loads(PAIR_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception as e:
                _log(f"[WebApp] pair.json битый ({e}) — зарегистрируюсь заново.")
        return {}

    def _save_pair(self, parent_code, child_code):
        self.pair.update({"parent_code": parent_code, "child_code": child_code})
        self._save_state()

    def _save_state(self):
        PAIR_FILE.write_text(json.dumps(self.pair, ensure_ascii=False, indent=2), encoding="utf-8")

    def ensure_registered(self):
        """Возвращает (parent_code, child_code). Регистрируется один раз."""
        if not (self.pair.get("parent_code") and self.pair.get("child_code")):
            data = json.dumps({"hostname": socket.gethostname()}).encode("utf-8")
            try:
                req = urllib.request.Request(
                    self.server + "/api/devices/register", data=data,
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=10) as r:
                    j = json.loads(r.read().decode("utf-8"))
                self._save_pair(j["parent_code"], j["child_code"])
                _log(f"[WebApp] Получены ID. Родительский: {j['parent_code']} "
                     f"(отдайте родителю для регистрации на сайте). "
                     f"Детский: {j['child_code']} (используется трекером).")
            except Exception as e:
                _log(f"[WebApp] Не удалось получить ID с сервера ({e}). Работаю офлайн.")
                return None, None
        # Backfill истории — один раз за всё время (флаг в pair.json).
        if not self.pair.get("full_synced"):
            try:
                self.full_sync_once()
            except Exception as e:
                _log(f"[WebApp] Backfill истории не удался ({e}). Повторю при следующем запуске.")
        return self.pair.get("parent_code"), self.pair.get("child_code")

    def full_sync_once(self):
        """Отправляет на бэкенд ВСЮ историю usage.db (все дни + все приложения + аудит)."""
        child = self.pair.get("child_code")
        if not child:
            return
        # closing() реально закрывает соединение (голый with — нет, только коммитит)
        with closing(sqlite3.connect(self.db_path, timeout=10)) as conn:
            days = conn.execute(
                "SELECT date, total_seconds FROM daily_usage ORDER BY date").fetchall()
            apps = conn.execute(
                "SELECT date, app_name, seconds FROM app_usage").fetchall()
            audit = conn.execute(
                "SELECT id, timestamp, user_id, username, command, allowed FROM audit_log "
                "ORDER BY id").fetchall()
        if not days and not audit:
            self.pair["full_synced"] = True
            self._save_state()
            return
        apps_by_date = {}
        for d, name, sec in apps:
            apps_by_date.setdefault(d, []).append({"name": name, "seconds": sec})
        audit_items, max_id = [], self._last_audit_id
        for i, ts, uid, un, cmd, al in audit:
            audit_items.append({"timestamp": ts or "", "user_id": str(uid or ""),
                                "username": un or "", "command": cmd or "",
                                "allowed": al})
            max_id = max(max_id, i)
        _log(f"[WebApp] Отправляю историю: дней {len(days)}, приложений {len(apps)}, "
             f"событий аудита {len(audit_items)}...")
        # Аудит режем чанками по 200, дни шлём по одному (идемпотентно:
        # бэкенд перезаписывает итоги, задвоений нет).
        for n, (day, total) in enumerate(days):
            chunk = audit_items[n * 200:(n + 1) * 200] if n * 200 < len(audit_items) else []
            self._post("/api/report", {
                "child_code": child, "date": day, "total_seconds": total or 0,
                "apps": apps_by_date.get(day, []), "audit": chunk})
        rest = audit_items[len(days) * 200:]
        today_key = date.today().isoformat()
        today_total = next((t or 0 for d, t in days if d == today_key), 0)
        for k in range(0, len(rest), 200):
            self._post("/api/report", {
                "child_code": child, "date": today_key,
                "total_seconds": today_total, "apps": [], "audit": rest[k:k + 200]})
        self._last_audit_id = max_id
        self.pair["last_audit_id"] = max_id
        self.pair["full_synced"] = True
        self._save_state()
        _log("[WebApp] История отправлена, сайт покажет неделю/месяц/год/всего.")

    # ---------- HTTP ----------

    def _post(self, path, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.server + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    def _get(self, path):
        with urllib.request.urlopen(self.server + path, timeout=10) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    # ---------- чтение локальной usage.db ----------

    def _read_local(self):
        """Читает сегодняшние итоги. Возвращает (today, total, apps, audit, max_id)
        или None, если базу прочитать не удалось (тогда _report_loop ничего не шлёт,
        чтобы бэкенд с SET-семантикой не перезаписал день нулями)."""
        today = date.today().isoformat()
        try:
            # closing() реально закрывает соединение (голый with — нет)
            with closing(sqlite3.connect(self.db_path, timeout=10)) as conn:
                row = conn.execute(
                    "SELECT total_seconds FROM daily_usage WHERE date=?", (today,)).fetchone()
                total = row[0] if row else 0
                apps = [{"name": n, "seconds": s} for n, s in
                        conn.execute("SELECT app_name, seconds FROM app_usage WHERE date=?", (today,))]
                # только новые строки аудита (по id больше запомненного)
                rows = conn.execute(
                    "SELECT id, timestamp, user_id, username, command, allowed FROM audit_log "
                    "WHERE id > ? ORDER BY id LIMIT 100", (self._last_audit_id,)).fetchall()
        except Exception as e:
            _log(f"[WebApp] Не смог прочитать usage.db ({e}) — пропуск отправки.")
            return None
        audit, max_id = [], self._last_audit_id
        for i, ts, uid, un, cmd, al in rows:
            audit.append({"timestamp": ts or "", "user_id": str(uid or ""),
                          "username": un or "", "command": cmd or "", "allowed": al})
            max_id = max(max_id, i)
        return today, total, apps, audit, max_id

    # ---------- циклы ----------

    def _report_loop(self):
        while not self._stop.is_set():
            try:
                child = self.pair.get("child_code")
                if child:
                    data = self._read_local()
                    if data is None:
                        self._stop.wait(self.report_interval)
                        continue
                    today, total, apps, audit, max_id = data
                    self._post("/api/report", {
                        "child_code": child, "date": today,
                        "total_seconds": total, "apps": apps, "audit": audit})
                    # маркер аудита двигаем ТОЛЬКО после успешной отправки,
                    # иначе при обрыве сети строки потеряются навсегда
                    if max_id != self._last_audit_id:
                        self._last_audit_id = max_id
                        self.pair["last_audit_id"] = max_id
                        self._save_state()
                    # heartbeat идёт внутри /api/report, но шлём и отдельно для точности онлайна
                    try:
                        self._post("/api/devices/heartbeat", {"child_code": child})
                    except Exception:
                        pass
            except Exception as e:
                _log(f"[WebApp] report: {e}")
            self._stop.wait(self.report_interval)

    def _poll_loop(self):
        fails = 0
        while not self._stop.is_set():
            try:
                child = self.pair.get("child_code")
                if child:
                    j = self._get(f"/api/devices/commands?child_code={urllib.parse.quote(child)}")
                    fails = 0
                    for cmd in j.get("commands", []):
                        _log(f"[WebApp] Команда #{cmd['id']} ({cmd['type']}) — выполняю...")
                        result = ""
                        try:
                            if self.on_command:
                                result = str(self.on_command(cmd) or "")
                            else:
                                result = "(нет обработчика on_command в main.py)"
                        except Exception as e:
                            result = f"handler error: {e}"
                        try:
                            self._post("/api/devices/command_result", {
                                "child_code": child, "command_id": cmd["id"], "result": result})
                            _log(f"[WebApp] Команда #{cmd['id']} выполнена, результат отправлен "
                                 f"({len(result)} символов).")
                        except Exception as e:
                            _log(f"[WebApp] command_result: {e}")
            except Exception as e:
                # сервер недоступен — ждём, но не спамим: первая ошибка + каждая 20-я
                fails += 1
                if fails == 1 or fails % 20 == 0:
                    _log(f"[WebApp] Опрос команд: нет связи с сервером ({e}).")
            self._stop.wait(self.poll_interval)

    # ---------- публичное ----------

    def start_in_background(self, on_command=None):
        """Регистрируется (если надо) и запускает фоновые потоки. Не блокирует."""
        self.on_command = on_command
        self.ensure_registered()
        threading.Thread(target=self._report_loop, daemon=True, name="WebSyncReport").start()
        threading.Thread(target=self._poll_loop, daemon=True, name="WebSyncPoll").start()
        return self

    def stop(self):
        self._stop.set()
