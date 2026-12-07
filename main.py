"""
Точка входа: собирает все модули pc_tracker вместе и запускает
трекер активности + Telegram-бота.

Структура проекта:
Tracker/
├── main.py                          # точка входа, потоки, Telegram-уведомление о блокировке
├── parameters.db                    # секреты и настройки (bot_token, allowed_users, startup_recipients, blocked_sites)
├── usage.db                         # статистика активности
├── records.db                       # рекорды, для мониторинга и панели
├── ID_See_Screen.db                 # device_id 
├── tracker.heartbeat                # unix-timestamp последнего тика трекера (для внешних дашбордов)
├── stickers/                        # 17 файлов: 14 webp/webm-стикеров под команды + icon.* (иконки для сборки .exe)
└── pc_tracker/
    ├── config.py                    # BASE_DIR, ParametersDatabase, CONFIG, get_cpu_usage_like_task_manager()
    ├── database.py                  # UsageDatabase: daily_usage / app_usage / audit_log
    ├── usage_tracker.py             # UsageTracker: pynput-слушатели мыши/клавиатуры
    ├── active_app.py                # имя активного окна (win32gui+psutil → exe; фолбэк pygetwindow → заголовок)
    ├── site_blocker.py              # сканер окон браузеров + убийство процесса (мой код)
    ├── webcam.py                    # снимок с камеры через OpenCV → BytesIO JPEG
    ├── web_sync.py                  # WebApp - управление с сайта
    ├── bot/
    │   ├── handlers.py              # 20+ команд бота (~700 строк)
    │   ├── keyboard.py              # reply-клавиатура, 18 кнопок
    │   ├── access.py                # доступ по allowed_users + запись каждой попытки в audit_log
    │   └── notifications.py         # стартовый отчёт при включении ПК (скриншот + вебка → startup_recipients)
    ├── reports/
    │   ├── charts.py                # matplotlib-барчарты 7/30 дней (автопереход мин→часы после 180 мин)
    │   └── excel_report.py          # openpyxl-отчёт «История активности»
    └── monitoring/
        └── clien_scrin_see.py       # трансляция экрана по WebSocket + окно согласия + device_id

Чтобы добавить новый "модуль" (например, новую команду бота):
    1. Добавьте функцию-обработчик в pc_tracker/bot/handlers.py
       (или создайте pc_tracker/bot/my_module.py и импортируйте оттуда).
    2. Зарегистрируйте её через @bot.message_handler(...).
Для нового типа отчёта — добавьте файл в pc_tracker/reports/ и вызывайте
его из handlers.py, как create_chart / generate_excel_report.
"""

import os
import sys
import time
import threading

import telebot

from pc_tracker.config import BASE_DIR, CONFIG, params_db
from pc_tracker.database import UsageDatabase
from pc_tracker.usage_tracker import UsageTracker
from pc_tracker.site_blocker import SiteBlocker
from pc_tracker.web_sync import WebSync
from pc_tracker.bot import register_handlers
from pc_tracker.bot.notifications import send_startup_notification
from pc_tracker.monitoring.clien_scrin_see import run as see_screen


# Адрес WebApp-бэкенда. Локально — http://127.0.0.1:8000,
# после деплоя на Render заменить на https://tracker-webapp.onrender.com
# (можно переопределить переменной окружения TRACKER_SERVER_URL).
WEB_SERVER_URL = os.environ.get("TRACKER_SERVER_URL", "http://localhost:8000/")


def handle_web_command(cmd):
    """Выполняет команды «по запросу» с сайта. Возвращает строку-результат."""
    import base64
    import io
    import json as _json

    ctype = cmd.get("type", "")
    try:
        payload = _json.loads(cmd.get("payload") or "{}")
    except Exception:
        payload = {}

    if ctype == "screenshot":
        try:
            import mss
            from PIL import Image
            _mss_cls = getattr(mss, "MSS", None) or getattr(mss, "mss")
            with _mss_cls() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                img.thumbnail((960, 960))
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=60)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as e:
            return f"screenshot error: {e}"

    if ctype == "webcam":
        try:
            from pc_tracker.webcam import get_webcam_photo
            photo = get_webcam_photo()
            if not photo:
                return "webcam: камера недоступна"
            return "data:image/jpeg;base64," + base64.b64encode(photo.getvalue()).decode("ascii")
        except Exception as e:
            return f"webcam error: {e}"

    if ctype == "block_sites":
        try:
            sites = payload.get("sites", [])
            params_db.set_blocked_sites(sites)
            CONFIG["blocked_sites"] = params_db.get_blocked_sites()
            return f"blocked: {CONFIG['blocked_sites']}"
        except Exception as e:
            return f"block_sites error: {e}"

    if ctype == "message":
        text = str(payload.get("text", ""))[:500]
        print(f"💬 Сообщение с сайта: {text}")
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            root = _tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            _mb.showinfo("Сообщение с сайта", text or "(пусто)")
            root.destroy()
        except Exception:
            pass
        return "message shown"

    if ctype == "clipboard":
        action = str(payload.get("action", "get"))
        try:
            text = _clipboard(action, payload.get("text", ""))
            if action == "get":
                if len(text) > 20000:
                    return text[:20000] + f"\n...[обрезано, всего {len(text)} символов]"
                return text if text else "(буфер обмена пуст)"
            return f"clipboard {action}: ok"
        except Exception as e:
            return f"clipboard error: {e}"

    if ctype == "list_dir":
        import os as _os
        path = str(payload.get("path", "")) or _os.path.expanduser("~")
        try:
            if not _os.path.isdir(path):
                return _json.dumps({"error": f"Нет такой папки: {path}"}, ensure_ascii=False)
            dirs, files = [], []
            with _os.scandir(path) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            dirs.append(entry.name)
                        else:
                            files.append({"name": entry.name, "size": entry.stat().st_size})
                    except OSError:
                        pass
                    if len(dirs) + len(files) >= 500:
                        break
            return _json.dumps({"path": _os.path.abspath(path),
                                "dirs": sorted(dirs)[:500],
                                "files": sorted(files, key=lambda f: f["name"])[:500]},
                               ensure_ascii=False)
        except Exception as e:
            return _json.dumps({"error": str(e)}, ensure_ascii=False)

    if ctype == "get_file":
        import os as _os
        path = str(payload.get("path", ""))
        try:
            if not _os.path.isfile(path):
                return _json.dumps({"error": f"Нет такого файла: {path}"}, ensure_ascii=False)
            size = _os.path.getsize(path)
            if size > 400 * 1024:
                return _json.dumps(
                    {"error": f"Файл слишком большой ({size // 1024} КБ, лимит 400 КБ)"},
                    ensure_ascii=False)
            with open(path, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
            return _json.dumps({"name": _os.path.basename(path), "size": size, "b64": data},
                               ensure_ascii=False)
        except Exception as e:
            return _json.dumps({"error": str(e)}, ensure_ascii=False)

    return f"unknown command: {ctype}"


def _clipboard(action, text=""):
    """Буфер обмена Windows: get/set/clear. Только текст."""
    if action == "set":
        _clipboard_set(str(text)[:20000])
        return ""
    if action == "clear":
        _clipboard_set("")
        return ""
    # get
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or ""
            return ""
        finally:
            win32clipboard.CloseClipboard()
    except ImportError:
        pass
    try:
        import tkinter as _tk
        root = _tk.Tk()
        root.withdraw()
        try:
            return root.clipboard_get()
        except Exception:
            return ""
        finally:
            root.destroy()
    except Exception:
        return ""


def _clipboard_set(text):
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return
    except ImportError:
        pass
    import tkinter as _tk
    root = _tk.Tk()
    root.withdraw()
    try:
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
    finally:
        root.destroy()



def run_bot(bot):
    """Держит бота живым: при падении polling ждёт и перезапускается."""
    while True:
        try:
            print("Telegram-бот запущен с защитой доступа по ID...")
            bot.infinity_polling()
        except Exception as e:
            print(f"Бот остановлен: {e}. Перезапуск через 10 сек...")
        time.sleep(10)


def run_tracker(tracker):
    """Держит трекер живым: при падении ждёт и перезапускается."""
    while True:
        try:
            tracker.run()
        except Exception as e:
            print(f"Трекер остановлен с ошибкой: {e}. Перезапуск через 10 сек...")
        time.sleep(10)


def run_monitor():
    """Обёртка для запуска мониторинга (передача экрана)."""
    try:
        see_screen()
    except Exception as e:
        print(f"⚠️ Мониторинг остановлен с ошибкой: {e}")


def run_siteblocker(blocker):
    """Держит сторожа сайтов живым: при падении ждёт и перезапускается."""
    while True:
        try:
            blocker.run()
        except Exception as e:
            print(f"SiteBlocker остановлен с ошибкой: {e}. Перезапуск через 10 сек...")
        time.sleep(10)


def make_block_notifier(bot, config):
    """Колбэк: при убийстве браузера шлёт уведомление в Telegram."""
    def _notify(site, win):
        if not bot:
            return
        title = (win.get("title") or "—")[:120]
        text = (f"🚫 <b>Заблокирован запрещённый сайт!</b>\n\n"
                f"🌐 Сайт: <code>{site}</code>\n"
                f"🪟 Окно: <code>{title}</code>\n"
                f"🧭 Браузер: <code>{win.get('browser')}</code>\n"
                f"⛔ Процесс браузера завершён.")
        for recipient in config.get("startup_recipients", []):
            try:
                bot.send_message(recipient, text, parse_mode="HTML")
            except Exception as e:
                print(f"⚠️ Не удалось уведомить {recipient} о блокировке: {e}")
    return _notify


def is_dir_writable(path):
    """Проверяет, можно ли писать в папку (иначе .db-базы работать не будут)."""
    try:
        probe = os.path.join(path, ".write_test")
        with open(probe, "w") as f:
            f.write("1")
        os.remove(probe)
        return True
    except OSError:
        return False


def main():
    # Форсируем UTF-8 для stdout: иначе print с эмодзи роняет программу
    # на консолях с cp1251/cp866 (UnicodeEncodeError).
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not is_dir_writable(BASE_DIR):
        print(f"❌ Нет прав на запись в папку программы:\n   {BASE_DIR}\n"
              f"   Трекеру нужно постоянно писать в usage.db / parameters.db.\n"
              f"   Решения (любое):\n"
              f"   1. Переместите .exe и .db-файлы в папку с правом записи\n"
              f"      (например, C:\\Tracker или Документы) — НЕ Program Files.\n"
              f"   2. Снимите атрибут «Только чтение» с .db-файлов\n"
              f"      (правый клик → Свойства).\n"
              f"   3. Запустите .exe от имени администратора.")
        sys.exit(1)

    token = CONFIG.get("bot_token")
    bot = telebot.TeleBot(token) if token else None
    db_ref = UsageDatabase(CONFIG["db_path"])

    tracker = UsageTracker(CONFIG)

    site_blocker = SiteBlocker(
        CONFIG,
        params_db=params_db,
        on_blocked=make_block_notifier(bot, CONFIG) if bot else None,
    )

    if bot:
        register_handlers(bot, db_ref, tracker, CONFIG, BASE_DIR, site_blocker=site_blocker)
        threading.Thread(target=run_bot, args=(bot,), daemon=True).start()
        time.sleep(1)
        send_startup_notification(bot, db_ref, CONFIG, BASE_DIR)
    else:
        print("⚠️ Telegram-бот отключён: не задан bot_token в parameters.db.\n"
              "   Трекер активности продолжает работу в локальном режиме "
              "(данные пишутся в usage.db, бот не запускается).")

    # Трекер (tracker.run) — бесконечный цикл, поэтому запускаем его
    # в отдельном потоке, а мониторинг — в главном потоке (там tkinter-окно
    # согласия, ему лучше жить в main thread). Так оба работают одновременно.
    tracker_thread = threading.Thread(
        target=run_tracker, args=(tracker,), daemon=True, name="UsageTracker"
    )
    tracker_thread.start()

    siteblocker_thread = threading.Thread(
        target=run_siteblocker, args=(site_blocker,), daemon=True, name="SiteBlocker"
    )
    siteblocker_thread.start()

    # Связка с сайтом: регистрирует пару ID (P-…/C-…), шлёт статистику
    # на бэкенд и выполняет команды «по запросу». При недоступности
    # сервера трекер молча работает офлайн — локальные .db не трогаем.
    try:
        web_sync = WebSync(server_url=WEB_SERVER_URL, db_path=CONFIG["db_path"])
        web_sync.start_in_background(on_command=handle_web_command)
    except Exception as e:
        print(f"⚠️ WebSync не запустился: {e}")

    try:
        run_monitor()
        # Если мониторинг завершился раньше (например, пользователь нажал
        # "Отказ" в окне согласия) — не даём программе молча выйти и убить
        # daemon-поток трекера: ждём трекер вечно, пока жив процесс.
        tracker_thread.join()
    except KeyboardInterrupt:
        print("\n⏹️ Завершение по Ctrl+C...")


if __name__ == "__main__":
    main()
