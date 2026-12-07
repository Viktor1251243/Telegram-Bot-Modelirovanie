"""
Регистрация всех обработчиков команд/кнопок Telegram-бота.

Чтобы добавить новую команду-"модуль":
1. Напишите функцию-обработчик по образцу уже существующих ниже
   (внутри register_handlers, чтобы иметь доступ к bot/db_ref/tracker/config).
2. Зарегистрируйте её через @bot.message_handler(commands=[...]).
3. При необходимости добавьте кнопку в pc_tracker/bot/keyboard.py
   и обработайте её текст в handle_text_buttons.
"""

import os
import re
import sys
import time
import uuid
import webbrowser
import html
from datetime import date, datetime

import psutil
import pyautogui
from telebot import types
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

try:
    import pyperclip
except ImportError:
    pyperclip = None

try:
    import pygetwindow as gw
except ImportError:
    gw = None

from .access import check_access, check_callback_access
from .keyboard import get_main_keyboard
from ..webcam import get_webcam_photo
from ..config import params_db
from ..site_blocker import get_open_sites, normalize_site
from ..reports.charts import create_chart
from ..reports.excel_report import generate_excel_report

BASE_DIR = os.path.expanduser("~")  # fallback проводника: дом. папка, а не корень C:\


# Кэш для обхода лимита Telegram в 64 байта на callback_data
PATH_CACHE = {}
PATH_CACHE_LIMIT = 500


def md_escape(text):
    """Экранирует спецсимволы Markdown (для путей с _ * [ ] и т.п.)."""
    return re.sub(r"([_*\[\]`])", r"\\\1", str(text))

def get_path_id(path: str) -> str:
    # кэш без чистки рос бесконечно (uuid на каждый файл) — режем старые записи
    while len(PATH_CACHE) >= PATH_CACHE_LIMIT:
        PATH_CACHE.pop(next(iter(PATH_CACHE)))
    path_id = str(uuid.uuid4())[:8]
    PATH_CACHE[path_id] = path
    return path_id

def format_top_apps(rows, include_header=True):
    """Форматирует список [(app_name, seconds), ...] в HTML-текст для Telegram."""
    if not rows:
        return "📱 <i>Нет данных по приложениям за этот период.</i>" if include_header else "<i>Нет данных.</i>"

    medals = ["🥇", "🥈", "🥉", "▫️", "▫️"]
    lines = []
    if include_header:
        lines.append("📱 <b>Топ-5 приложений:</b>")
    for i, (app_name, seconds) in enumerate(rows):
        medal = medals[i] if i < len(medals) else "▫️"
        mins = seconds / 60
        lines.append(f"{medal} {html.escape(str(app_name))} — {mins:.1f} мин ({mins / 60:.2f} ч)")
    return "\n".join(lines)


def human_readable_size(size_in_bytes):
    for unit in ['Б', 'КБ', 'МБ', 'ГБ']:
        if size_in_bytes < 1024.0:
            return f"{size_in_bytes:.1f} {unit}"
        size_in_bytes /= 1024.0
    return f"{size_in_bytes:.1f} ТБ"

def get_available_drives():
    """Возвращает список смонтированных дисков/флешек."""
    drives = []
    for part in psutil.disk_partitions(all=False):
        if part.mountpoint:
            drives.append(part.mountpoint)
    return drives

def build_explorer_keyboard(current_path=None):
    markup = InlineKeyboardMarkup(row_width=1)

    # Если путь не передан или запрошен корень выбора дисков ("DRIVES")
    if current_path is None or current_path == "DRIVES":
        drives = get_available_drives()
        for drive in drives:
            p_id = get_path_id(drive)
            markup.add(InlineKeyboardButton(text=f"💽 Диск {drive}", callback_data=f"d:{p_id}"))
        return markup, None, "DRIVES"

    try:
        items = os.listdir(current_path)
    except PermissionError:
        return None, "❌ Нет доступа к этой папке.", current_path
    except Exception as e:
        return None, f"❌ Ошибка: {e}", current_path

    # Кнопка "Назад"
    parent_dir = os.path.dirname(current_path)
    # Если родительский каталог совпадает с текущим (корень диска) — возвращаем к выбору дисков
    if parent_dir == current_path:
        markup.add(InlineKeyboardButton(text="⬆️ .. (К выбору дисков)", callback_data="d:DRIVES"))
    else:
        p_id = get_path_id(parent_dir)
        markup.add(InlineKeyboardButton(text="⬆️ .. (Назад)", callback_data=f"d:{p_id}"))

    folders = []
    files = []

    for item in items:
        full_path = os.path.join(current_path, item)
        if os.path.isdir(full_path):
            folders.append((item, full_path))
        elif os.path.isfile(full_path):
            files.append((item, full_path))

    # Папки (лимит кнопок: у Telegram ~100 на сообщение, иначе send/edit упадёт)
    shown_folders = sorted(folders, key=lambda x: x[0])[:40]
    for folder_name, full_path in shown_folders:
        p_id = get_path_id(full_path)
        markup.add(InlineKeyboardButton(text=f"📁 {folder_name}", callback_data=f"d:{p_id}"))

    # Файлы
    shown_files = sorted(files, key=lambda x: x[0])[:40]
    for file_name, full_path in shown_files:
        try:
            size = human_readable_size(os.path.getsize(full_path))
            f_id = get_path_id(full_path)
            markup.add(InlineKeyboardButton(text=f"📄 {file_name} ({size})", callback_data=f"f:{f_id}"))
        except Exception:
            markup.add(InlineKeyboardButton(text=f"📄 {file_name} (ошибка доступа)", callback_data="ignore"))

    if len(folders) > len(shown_folders) or len(files) > len(shown_files):
        markup.add(InlineKeyboardButton(
            text=f"… показано {len(shown_folders) + len(shown_files)} из {len(folders) + len(files)}",
            callback_data="ignore"))

    return markup, None, current_path

# Функция для вызова проводника из внешнего модуля / функций
def open_explorer(bot, chat_id: int, path: str = None):
    drives = get_available_drives()
    if path is None:
        if len(drives) > 1:
            path = "DRIVES"
        else:
            path = drives[0] if drives else BASE_DIR

    kb, err, real_path = build_explorer_keyboard(path)
    if err:
        return bot.send_message(chat_id, err)

    if real_path == "DRIVES":
        text = "📂 **Проводник ПК**\nВыберите диск:"
    else:
        text = f"📂 **Проводник ПК**\nТекущий путь:\n`{md_escape(real_path)}`"

    bot.send_message(chat_id, text, reply_markup=kb, parse_mode="Markdown")


def register_handlers(bot, db_ref, tracker, config, base_dir, site_blocker=None):
    """Регистрирует все обработчики на переданном экземпляре bot."""

    allowed_users = config["allowed_users"]

    def _sticker_path(name):
        return os.path.join(base_dir, "stickers", name)

    def send_sticker_safe(chat_id, name):
        path = _sticker_path(name)
        try:
            with open(path, "rb") as sti:
                bot.send_sticker(chat_id, sti)
        except FileNotFoundError:
            pass
        except Exception as e:
            # webm/невалидный файл и ошибки API не должны обрывать команду
            print(f"Не удалось отправить стикер {name}: {e}")

    def mood_sticker_name(time_chas):
        if time_chas <= 2:
            return 'veselwebp.webp'
        elif time_chas <= 3.5:
            return 'radost.webp'
        elif time_chas <= 5:
            return 'like.webp'
        else:
            return 'plach.webp'

    # -------------------- базовые команды --------------------

    @bot.message_handler(commands=['start', 'help'])
    def send_welcome(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "start.webm")
        bot.reply_to(message, "🤖 <b>Трекер активности ПК</b>\n\n"
                              "Вы можете управлять ботом с помощью меню кнопок снизу или командами:\n"
                              "/today ⏱️ Сегодня\n"
                              "/week 📅 Неделя\n"
                              "/month 🗓️ Месяц\n"
                              "/total 🌍 Всё время\n"
                              "/live 📡 Умный статус + Скриншот\n"
                              "/camera 📷 Снимок с веб-камеры\n"
                              "/chart 📈 График за неделю\n"
                              "/chart_month 📊 График за месяц\n"
                              "/excel 📄 Отчет в Excel\n"
                              "/shutdown_pc 🛑 Выключить компьютер\n"
                              "/reboot_pc 🔄 Перезагрузить ПК\n"
                              "/sleep_pc 🌙 Отправить ПК в сон\n"
                              "/cancel_shutdown 🟢 Отменить действие\n"
                              "/get_clip - Получить текст из буфера обмена\n"
                              "/set_clip [текст] - Вставить текст в буфер ПК\n"
                              "/open [ссылка] - Открыть URL в браузере\n"
                              "/download - Скачать файл с ПК (Проводник)\n"
                               "/apps 📱 Топ-5 приложений (сегодня/неделя)\n"
                               "/audit_log 🕵️ Лог вызовов команд бота\n"
                               "/sites 🌐 Открытые сайты в браузерах\n"
                               "/blocked 🚫 Список запрещённых сайтов\n"
                               "/block [сайт ...] ⛔ Запретить сайт(ы)\n"
                               "/unblock [сайт ...] ✅ Разрешить сайт(ы)",
                      parse_mode="HTML", reply_markup=get_main_keyboard())

    @bot.message_handler(commands=['today'])
    def today_stats(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        today = date.today().isoformat()
        sec = db_ref.get_seconds(today)
        time_chas = sec / 3600
        send_sticker_safe(message.chat.id, mood_sticker_name(time_chas))

        text = f"📊 <b>Сегодня</b> ({today}):\n" \
               f"⏱️ {sec / 60:.1f} мин\n" \
               f"🕒 {sec / 3600:.2f} ч"

        text += "\n\n" + format_top_apps(db_ref.get_top_apps(today, limit=5))

        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['apps'])
    def apps_stats(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        today = date.today().isoformat()
        send_sticker_safe(message.chat.id, "live.webp")

        text = "📱 <b>Топ-5 приложений сегодня:</b>\n"
        text += format_top_apps(db_ref.get_top_apps(today, limit=5), include_header=False)
        text += "\n\n📱 <b>Топ-5 приложений за неделю:</b>\n"
        text += format_top_apps(db_ref.get_top_apps_range(days=7, limit=5), include_header=False)

        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['audit_log'])
    def audit_log_cmd(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        logs = db_ref.get_recent_logs(limit=20)
        if not logs:
            bot.reply_to(message, "📭 Аудит-лог пуст.")
            return

        text = "🕵️ <b>Аудит-лог последних 20 команд:</b>\n\n"
        for timestamp, user_id, username, command, allowed in logs:
            mark = "✅" if allowed else "⛔"
            text += (f"{mark} <code>{html.escape(str(timestamp))}</code> — "
                     f"@{html.escape(str(username))} (<code>{html.escape(str(user_id))}</code>): "
                     f"{html.escape(str(command))}\n")

        if len(text) > 4000:
            text = text[:3900] + "\n... (список усечен из-за лимитов Telegram)"

        bot.reply_to(message, text, parse_mode="HTML")

    # -------------------- контроль сайтов --------------------

    def _current_blocked():
        try:
            return params_db.get_blocked_sites()
        except Exception:
            return config.get("blocked_sites", []) or []

    @bot.message_handler(commands=['sites'])
    def sites_status(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        try:
            windows = site_blocker.get_open_sites() if site_blocker else get_open_sites()
        except Exception as e:
            bot.reply_to(message, f"⚠️ Не удалось получить список сайтов: {e}")
            return
        if not windows:
            bot.reply_to(message, "🌐 <b>Открытые сайты</b>\n\n📭 Браузеры не запущены или открытых окон нет.",
                         parse_mode="HTML")
            return
        blocked = {normalize_site(s) for s in _current_blocked()}
        lines = ["🌐 <b>Открытые сайты (окна браузеров):</b>\n"]
        for i, w in enumerate(windows[:20], 1):
            title = html.escape((w.get("title") or "—")[:100])
            browser = html.escape(str(w.get("browser") or "—"))
            lines.append(f"{i}. 🧭 <code>{browser}</code>\n   🪟 {title}")
        if len(windows) > 20:
            lines.append(f"\n<i>... и ещё {len(windows) - 20} окон.</i>")
        if blocked:
            lines.append(f"\n🚫 <b>Запрещены:</b> {', '.join(sorted(blocked))}")
        text = "\n".join(lines)
        if len(text) > 4000:
            text = text[:3900] + "\n... (усечено)"
        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['blocked'])
    def blocked_list(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        sites = _current_blocked()
        if not sites:
            bot.reply_to(message, "🚫 <b>Блок-лист пуст.</b>\n\nДобавить: <code>/block youtube.com tiktok.com</code>",
                         parse_mode="HTML")
            return
        text = "🚫 <b>Запрещённые сайты (блок-лист):</b>\n\n"
        text += "\n".join(f"{i}. <code>{s}</code>" for i, s in enumerate(sites, 1))
        text += "\n\nУбрать: <code>/unblock youtube.com</code>"
        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['block'])
    def block_sites(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            bot.reply_to(message, "⚠️ <b>Укажите сайт!</b>\nПример: <code>/block youtube.com tiktok.com</code>",
                         parse_mode="HTML")
            return
        raw = parts[1].replace(",", " ").split()
        new_sites = [normalize_site(s) for s in raw]
        new_sites = [s for s in new_sites if s]
        if not new_sites:
            bot.reply_to(message, "⚠️ Не удалось распознать сайты.", parse_mode="HTML")
            return
        current = _current_blocked()
        merged = current + [s for s in new_sites if s not in current]
        try:
            params_db.set_blocked_sites(merged)
        except Exception as e:
            bot.reply_to(message, f"⚠️ <b>Не удалось сохранить блок-лист:</b> {e}", parse_mode="HTML")
            return
        config["blocked_sites"] = params_db.get_blocked_sites()
        bot.reply_to(message, f"⛔ <b>Запрещено:</b> {', '.join(new_sites)}\n\n"
                              f"🚫 Всего в блок-листе: {len(config['blocked_sites'])}",
                     parse_mode="HTML")

    @bot.message_handler(commands=['unblock'])
    def unblock_sites(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            bot.reply_to(message, "⚠️ <b>Укажите сайт!</b>\nПример: <code>/unblock youtube.com</code>",
                         parse_mode="HTML")
            return
        raw = parts[1].replace(",", " ").split()
        to_remove = {normalize_site(s) for s in raw if normalize_site(s)}
        current = _current_blocked()
        remaining = [s for s in current if s not in to_remove]
        try:
            params_db.set_blocked_sites(remaining)
        except Exception as e:
            bot.reply_to(message, f"⚠️ <b>Не удалось сохранить блок-лист:</b> {e}", parse_mode="HTML")
            return
        config["blocked_sites"] = params_db.get_blocked_sites()
        bot.reply_to(message, f"✅ <b>Разрешено:</b> {', '.join(sorted(to_remove))}\n\n"
                              f"🚫 Осталось в блок-листе: {len(config['blocked_sites'])}",
                     parse_mode="HTML")

    @bot.message_handler(commands=['week'])
    def week_stats(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        data = db_ref.get_range(7)
        if not data:
            bot.reply_to(message, "📭 Нет данных за неделю.")
            return
        text = "📅 <b>Статистика за 7 дней:</b>\n"
        total = 0
        for d in sorted(data.keys(), reverse=True):
            mins = data[d] / 60
            total += data[d]
            text += f"• <code>{d}</code>:\n<b>   {mins:.1f} min = {mins / 60:.2f} ч</b>\n"
        text += f"\n🔹 <b>Итого за неделю:</b> {total / 60:.1f} мин ({total / 3600:.2f} ч)"

        days_count = len(data)
        time_chas = (total / 3600) / 7  # среднее за календарную неделю, а не только дни с записями
        send_sticker_safe(message.chat.id, mood_sticker_name(time_chas))
        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['month'])
    def month_stats(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        data = db_ref.get_range(30)
        if not data:
            bot.reply_to(message, "📭 Нет данных за последние 30 дней.")
            return

        text = "🗓️ <b>Статистика за 30 дней (Месяц):</b>\n\n"
        total = 0
        active_days = 0
        details_text = ""
        for d in sorted(data.keys(), reverse=True):
            if data[d] > 0:
                mins = data[d] / 60
                total += data[d]
                active_days += 1
                details_text += f"• <code>{d}</code>: {mins:.1f} мин ({mins / 60:.2f} ч)\n"

        avg_seconds = total / active_days if active_days > 0 else 0

        text += f"🔹 <b>Итого за month:</b> {total / 60:.1f} мин (<b>{total / 3600:.2f} ч</b>)\n"
        text += f"📈 <b>Дней с активностью:</b> {active_days} из 30\n"
        text += f"🕒 <b>В среднем за активный день:</b> {avg_seconds / 60:.1f} мин ({avg_seconds / 3600:.2f} ч)\n\n"
        text += "📋 <b>Детализация по дням:</b>\n" + details_text

        if len(text) > 4000:
            text = text[:3900] + "\n... (список усечен из-за лимитов Telegram)"

        time_chas = avg_seconds / 3600
        send_sticker_safe(message.chat.id, mood_sticker_name(time_chas))
        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['total'])
    def total_stats(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        from ..config import OLD_SYSTEM_SECONDS
        current_sec = db_ref.get_total()
        total_sec = current_sec + OLD_SYSTEM_SECONDS

        text = "🌍 <b>Общая статистика времени:</b>\n\n"
        text += f"⚡<b>Всего:</b>\n  ⏱️ {total_sec / 60:.1f} мин = <b>{total_sec / 3600:.2f} ч</b>"

        send_sticker_safe(message.chat.id, "total.webp")
        bot.reply_to(message, text, parse_mode="HTML")

    @bot.message_handler(commands=['camera'])
    def camera_photo(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        bot.send_chat_action(message.chat.id, 'upload_photo')

        photo_buf = get_webcam_photo()
        if photo_buf:
            current_time = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
            send_sticker_safe(message.chat.id, "camera.webp")
            bot.send_photo(
                message.chat.id,
                photo_buf,
                caption=f"📷 <b>Снимок с веб-камеры ПК</b>\n🕒 Время: {current_time}",
                parse_mode="HTML"
            )
        else:
            bot.reply_to(message, "⚠️ <b>Не удалось получить доступ к веб-камере.</b>\n"
                                  "Возможно, она отключена или используется другим приложением.")

    # -------------------- буфер обмена / ссылки / файлы --------------------

    @bot.message_handler(commands=['get_clip'])
    def get_clipboard(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        if pyperclip is None:
            bot.reply_to(message, "⚠️ Библиотека <b>pyperclip</b> не установлена.\n"
                                  "Выполните в консоли: <code>pip install pyperclip</code>", parse_mode="HTML")
            return
        try:
            send_sticker_safe(message.chat.id, "bufer.webp")
            text = pyperclip.paste()
            if text:
                safe = html.escape(text[:3500])
                tail = "\n<i>... (усечено)</i>" if len(text) > 3500 else ""
                bot.reply_to(message, f"📋 <b>Буфер обмена ПК:</b>\n\n<code>{safe}</code>{tail}",
                             parse_mode="HTML}")
            else:
                bot.reply_to(message, "📭 Буфер обмена на ПК пуст.")
        except Exception as e:
            bot.reply_to(message, f"❌ Ошибка при чтении буфера: {e}")

    @bot.message_handler(commands=['set_clip'])
    def set_clipboard(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        if pyperclip is None:
            bot.reply_to(message, "⚠️ Библиотека <b>pyperclip</b> не установлена.\n"
                                  "Выполните в консоли: <code>pip install pyperclip</code>", parse_mode="HTML")
            return

        # аргумент после команды (устойчиво к /set_clip@botname)
        parts = (message.text or "").split(maxsplit=1)
        text = parts[1].strip() if len(parts) > 1 else ""
        if not text:
            bot.reply_to(message, "⚠️ <b>Укажите текст для копирования!</b>\n"
                                  "Пример: <code>/set_clip Привет, мир!</code>", parse_mode="HTML")
            return
        try:
            pyperclip.copy(text)
            bot.reply_to(message, "✅ <b>Текст успешно скопирован в буфер обмена ПК.</b>", parse_mode="HTML")
        except Exception as e:
            bot.reply_to(message, f"❌ Ошибка при копировании в буфер: {e}")

    @bot.message_handler(commands=['open'])
    def open_url(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "open.webp")

        parts = (message.text or "").split(maxsplit=1)
        url = parts[1].strip() if len(parts) > 1 else ""
        if not url:
            bot.reply_to(message, "⚠️ <b>Укажите ссылку!</b>\nПример: <code>/open youtube.com</code>", parse_mode="HTML")
            return
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url
        try:
            webbrowser.open(url)
            bot.reply_to(message, f"🌐 <b>Ссылка открыта на ПК:</b>\n{url}", parse_mode="HTML")
        except Exception as e:
            bot.reply_to(message, f"❌ Не удалось открыть ссылку: {e}")

    # -------------------- live-статус --------------------

    @bot.message_handler(commands=['live'])
    def live_status(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        if not tracker:
            bot.reply_to(message, "⏳ Трекер ещё не запущен.")
            return

        send_sticker_safe(message.chat.id, "live.webp")
        bot.send_chat_action(message.chat.id, 'upload_photo')

        is_active, idle_min = tracker.get_live_info()
        status_str = "🟢 Активен" if is_active else f"🟡 В простое уже {idle_min} мин"

        cpu_usage = psutil.cpu_percent(interval=0.5)
        ram_info = psutil.virtual_memory()
        ram_usage = ram_info.percent

        battery = psutil.sensors_battery()
        if battery:
            bat_percent = f"{battery.percent}%"
            bat_plugged = "🔌 Заряжается" if battery.power_plugged else "🔋 От батареи"
        else:
            bat_percent = "Н/Д"
            bat_plugged = "🖥️ Стационарный ПК"

        boot_time = psutil.boot_time()
        uptime_seconds = time.time() - boot_time
        uptime_hours = int(uptime_seconds // 3600)
        uptime_mins = int((uptime_seconds % 3600) // 60)
        uptime_str = f"{uptime_hours} ч {uptime_mins} мин"

        active_app = "Не удалось определить (не Windows)"
        if gw:
            try:
                win = gw.getActiveWindow()
                if win and win.title:
                    active_app = win.title
                else:
                    active_app = "[Рабочий стол / Окно без названия]"
            except Exception:
                active_app = "[Ошибка чтения заголовка окна]"

        today = date.today().isoformat()
        sec = db_ref.get_seconds(today)

        text = f"📡 <b>Умный LIVE статус ПК</b>\n\n" \
               f"ℹ️ <b>Статус:</b> {status_str}\n" \
               f"📊 <b>Активность сегодня:</b> {sec / 60:.1f} мин\n" \
               f"⏱️ <b>Время работы ПК (Uptime):</b> {uptime_str}\n\n" \
               f"⚙️ <b>Система:</b>\n" \
               f"💻 Нагрузка на ЦП: {cpu_usage}%\n" \
               f"🧠 Нагрузка на ОЗУ: {ram_usage}%\n" \
               f"🔋 Заряд: {bat_percent} ({bat_plugged})\n\n" \
               f"🔎 <b>Активное окно:</b>\n<code>{html.escape(str(active_app))}</code>"

        try:
            screenshot = pyautogui.screenshot()
            img_buf = __import__('io').BytesIO()
            screenshot.save(img_buf, format='JPEG', quality=75)
            img_buf.seek(0)
            bot.send_photo(message.chat.id, img_buf, caption=text, parse_mode="HTML")
        except Exception as e:
            text += f"\n\n⚠️ <i>Не удалось сделать скриншот: {e}</i>"
            bot.reply_to(message, text, parse_mode="HTML")

    # -------------------- питание ПК --------------------

    @bot.message_handler(commands=['shutdown_pc'])
    def shutdown_computer(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "off.webp")
        bot.reply_to(message, "🛑 <b>Получена команда на выключение!</b>\n"
                              "Компьютер будет выключен через 60 секунд.", parse_mode="HTML")
        if sys.platform == "win32":
            os.system("shutdown /s /t 60")
        elif sys.platform in ("darwin", "linux"):
            os.system("sudo shutdown -h +1")

    @bot.message_handler(commands=['reboot_pc'])
    def reboot_computer(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "off.webp")
        bot.reply_to(message, "🔄 <b>Получена команда на перезагрузку!</b>\n"
                              "Компьютер будет перезагружен через 60 секунд.", parse_mode="HTML")
        if sys.platform == "win32":
            os.system("shutdown /r /t 60")
        elif sys.platform in ["darwin", "linux"]:
            os.system("sudo shutdown -r +1")

    @bot.message_handler(commands=['sleep_pc'])
    def sleep_computer(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "off.webp")
        bot.reply_to(message, "🌙 <b>Компьютер отправляется в режим сна...</b>", parse_mode="HTML")

        if tracker:
            tracker.db.upsert_day(
                tracker.today_key,
                tracker.total_seconds,
                tracker.start_time,
                None,
                time.time()
            )

        if sys.platform == "win32":
            os.system("rundll32.exe powrprof.dll,SetSuspendState 0,1,0")
        elif sys.platform == "darwin":
            os.system("pmset sleepnow")
        elif sys.platform == "linux":
            os.system("systemctl suspend")

    @bot.message_handler(commands=['cancel_shutdown'])
    def cancel_shutdown_computer(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        success = False
        send_sticker_safe(message.chat.id, "not.webp")

        if sys.platform == "win32":
            os.system("shutdown /a")
            success = True
        elif sys.platform == "linux":
            os.system("busctl call org.freedesktop.login1 /org/freedesktop/login1 "
                      "org.freedesktop.login1.Manager CancelScheduledShutdown")
            success = True
        elif sys.platform == "darwin":
            os.system("killall shutdown")
            success = True

        if success:
            bot.reply_to(message, "🟢 <b>Выключение или перезагрузка успешно отменены!</b>", parse_mode="HTML")
        else:
            bot.reply_to(message, "⚠️ <b>Не удалось обработать отмену для текущей ОС.</b>", parse_mode="HTML")

    # -------------------- графики и отчёты --------------------

    @bot.message_handler(commands=['chart'])
    def send_weekly_chart(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        chart_buf = create_chart(db_ref, days_count=7)
        if chart_buf is None:
            bot.reply_to(message, "📭 Нет данных для построения графика.")
            return
        send_sticker_safe(message.chat.id, "graf_week.webp")
        bot.send_photo(message.chat.id, chart_buf,
                       caption="📊 <b>График активности за 7 дней</b>\n\n"
                               "Если активность превышает 180 мин, график автоматически переводится в часы.",
                       parse_mode="HTML")

    @bot.message_handler(commands=['chart_month'])
    def send_monthly_chart(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        chart_buf = create_chart(db_ref, days_count=30)
        if chart_buf is None:
            bot.reply_to(message, "📭 Нет данных для построения графика.")
            return
        send_sticker_safe(message.chat.id, "graf_month.webp")
        bot.send_photo(message.chat.id, chart_buf,
                       caption="📊 <b>График активности за 30 дней (Месяц)</b>\n\n"
                               "Если активность превышает 180 мин, график автоматически переводится в часы.",
                       parse_mode="HTML")

    @bot.message_handler(commands=['excel', 'exel'])
    def send_excel_file(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return
        send_sticker_safe(message.chat.id, "exel.webp")
        bot.send_chat_action(message.chat.id, 'upload_document')
        excel_buf = generate_excel_report(db_ref)
        if excel_buf is None:
            bot.reply_to(message, "📭 База данных пуста. Нечего экспортировать.")
            return
        excel_buf.name = f"activity_report_{date.today().isoformat()}.xlsx"
        bot.send_document(message.chat.id, excel_buf,
                          caption="📄 <b>Полный отчет по активности за все дни</b>", parse_mode="HTML")

    # --- Менеджер ---
    @bot.message_handler(commands=["download"])
    def cmd_download(message):
        # ВАЖНО: раньше здесь не было проверки доступа — любой человек
        # мог пролистать диски и скачать файлы с ПК. Исправлено.
        if not check_access(bot, message, allowed_users, db_ref):
            return
        open_explorer(bot, message.chat.id, None)

    @bot.callback_query_handler(func=lambda call: call.data.startswith("d:"))
    def navigate_dir(call):
        if not check_callback_access(bot, call, allowed_users, db_ref):
            return
        path_id = call.data.split("d:", 1)[1]

        if path_id == "DRIVES":
            target_path = "DRIVES"
        else:
            target_path = PATH_CACHE.get(path_id)

        if target_path != "DRIVES" and (not target_path or not os.path.exists(target_path)):
            bot.answer_callback_query(call.id, "Путь устарел или папка не найдена!", show_alert=True)
            return

        kb, err, real_path = build_explorer_keyboard(target_path)
        if err:
            bot.answer_callback_query(call.id, err, show_alert=True)
            return

        if real_path == "DRIVES":
            text = "📂 **Проводник ПК**\nВыберите диск:"
        else:
            text = f"📂 **Проводник ПК**\nТекущий путь:\n`{md_escape(real_path)}`"

        bot.edit_message_text(
            text=text,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=kb,
            parse_mode="Markdown"
        )
        bot.answer_callback_query(call.id)

    @bot.callback_query_handler(func=lambda call: call.data.startswith("f:"))
    def download_file(call):
        if not check_callback_access(bot, call, allowed_users, db_ref):
            return
        path_id = call.data.split("f:", 1)[1]
        file_path = PATH_CACHE.get(path_id)

        if not file_path or not os.path.isfile(file_path):
            bot.answer_callback_query(call.id, "Файл не найден!", show_alert=True)
            return

        try:
            file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
        except OSError:
            bot.answer_callback_query(call.id, "Файл недоступен!", show_alert=True)
            return
        if file_size_mb > 50:
            bot.answer_callback_query(call.id, f"❌ Файл слишком большой ({file_size_mb:.1f} МБ). Лимит Telegram API: 50 МБ.", show_alert=True)
            return

        bot.answer_callback_query(call.id, "⏳ Отправка файла...")
        filename = os.path.basename(file_path)
        try:
            with open(file_path, 'rb') as doc:
                bot.send_document(call.message.chat.id, doc, visible_file_name=filename)
        except Exception as e:
            bot.send_message(call.message.chat.id, f"❌ Не удалось отправить файл: {e}")

    @bot.callback_query_handler(func=lambda call: call.data == "ignore")
    def ignore_click(call):
        bot.answer_callback_query(call.id, "Файл недоступен")

    # -------------------- обработка кнопок меню --------------------

    @bot.message_handler(content_types=['text'])
    def handle_text_buttons(message):
        if not check_access(bot, message, allowed_users, db_ref):
            return

        button_map = {
            "⏱️ Сегодня": today_stats,
            "📡 Live статус": live_status,
            "📷 Камера": camera_photo,
            "📋 Буфер обмена": get_clipboard,
            "📅 Неделя": week_stats,
            "🗓️ Месяц": month_stats,
            "📈 График недели": send_weekly_chart,
            "📊 График месяца": send_monthly_chart,
            "📄 Excel таблица": send_excel_file,
            "🌍 Всё время": total_stats,
            "🛑 Выключить ПК": shutdown_computer,
            "🔄 Перезагрузка": reboot_computer,
            "🌙 Режим сна": sleep_computer,
            "🟢 Отменить действие": cancel_shutdown_computer,
            "🟢 Отменить выключение": cancel_shutdown_computer,
            "⬇️ Скачать": cmd_download,
            "📱 Приложения": apps_stats,
            "🕵️ Аудит-лог": audit_log_cmd,
            "🌐 Сайты": sites_status,
            "🚫 Блок-лист": blocked_list,
        }

        handler = button_map.get(message.text)
        if handler:
            handler(message)

    return {
        "send_welcome": send_welcome,
        "today_stats": today_stats,
        "week_stats": week_stats,
        "month_stats": month_stats,
        "total_stats": total_stats,
        "camera_photo": camera_photo,
        "live_status": live_status,
        "shutdown_computer": shutdown_computer,
        "reboot_computer": reboot_computer,
        "sleep_computer": sleep_computer,
        "cancel_shutdown_computer": cancel_shutdown_computer,
        "send_weekly_chart": send_weekly_chart,
        "send_monthly_chart": send_monthly_chart,
        "send_excel_file": send_excel_file,
        "download": cmd_download,
        "apps_stats": apps_stats,
        "audit_log_cmd": audit_log_cmd,
        "sites_status": sites_status,
        "blocked_list": blocked_list,
        "block_sites": block_sites,
        "unblock_sites": unblock_sites,
    }
