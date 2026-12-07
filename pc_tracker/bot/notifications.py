"""Отправка стартового уведомления (скриншот + веб-камера) при запуске ПК."""

import os
import sys
import time
from io import BytesIO
from datetime import date, datetime

import psutil
import pyautogui
from telebot import types

from ..webcam import get_webcam_photo


def send_startup_notification(bot, db_ref, config, base_dir):
    if not bot:
        return

    print("📸 Сбор стартовой информации (скриншот, веб-камера)...")

    username = os.getlogin() if sys.platform == "win32" else os.getenv("USER", "Неизвестно")
    current_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    today_key = date.today().isoformat()
    today_seconds = db_ref.get_seconds(today_key)
    was_active_today = "Да" if today_seconds > 60 else "Нет"
    today_mins_str = f"{today_seconds / 60:.1f} мин"

    boot_time = psutil.boot_time()
    uptime_seconds = time.time() - boot_time
    uptime_hours = int(uptime_seconds // 3600)
    uptime_mins = int((uptime_seconds % 3600) // 60)
    uptime_str = f"{uptime_hours} ч {uptime_mins} мин"

    text = f"🚀 <b>ПК Запущен! Стартовый отчет</b>\n\n" \
           f"👤 <b>Пользователь:</b> {username}\n" \
           f"🕒 <b>Время запуска:</b> {current_time_str}\n" \
           f"📅 <b>Активность сегодня до этого:</b> {was_active_today} ({today_mins_str})\n" \
           f"⏱️ <b>Время работы процессора (Uptime):</b> {uptime_str}"

    media = []
    buffers_to_close = []

    try:
        screenshot = pyautogui.screenshot()
        scr_buf = BytesIO()
        screenshot.save(scr_buf, format='JPEG', quality=70)
        scr_buf.seek(0)
        scr_buf.name = 'screenshot.jpg'
        media.append(types.InputMediaPhoto(scr_buf, caption=text, parse_mode="HTML"))
        buffers_to_close.append(scr_buf)
    except Exception as e:
        print(f"Не удалось сделать скриншот экрана при старте: {e}")

    webcam_buf = get_webcam_photo()
    if webcam_buf:
        if media:
            media.append(types.InputMediaPhoto(webcam_buf))
        else:
            media.append(types.InputMediaPhoto(webcam_buf, caption=text, parse_mode="HTML"))
        buffers_to_close.append(webcam_buf)

    if not media:
        for recipient in config["startup_recipients"]:
            try:
                bot.send_message(recipient, text, parse_mode="HTML")
            except Exception as e:
                print(f"Ошибка отправки текста для {recipient}: {e}")
        return

    for recipient in config["startup_recipients"]:
        try:
            for buf in buffers_to_close:
                buf.seek(0)

            sticker_path = os.path.join(base_dir, 'stickers', "on_pc.webp")
            try:
                with open(sticker_path, 'rb') as sti:
                    bot.send_sticker(recipient, sti)
            except FileNotFoundError:
                pass

            bot.send_media_group(recipient, media)
        except Exception as e:
            print(f"Ошибка отправки медиа-группы для {recipient}: {e}")
