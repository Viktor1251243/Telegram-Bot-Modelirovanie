"""Reply-клавиатура главного меню бота."""

from telebot import types


def get_main_keyboard():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    btn_today = types.KeyboardButton("⏱️ Сегодня")
    btn_live = types.KeyboardButton("📡 Live статус")
    btn_camera = types.KeyboardButton("📷 Камера")
    btn_clip = types.KeyboardButton("📋 Буфер обмена")
    btn_week = types.KeyboardButton("📅 Неделя")
    btn_month = types.KeyboardButton("🗓️ Месяц")
    btn_chart_w = types.KeyboardButton("📈 График недели")
    btn_chart_m = types.KeyboardButton("📊 График месяца")
    btn_excel = types.KeyboardButton("📄 Excel таблица")
    btn_total = types.KeyboardButton("🌍 Всё время")
    btn_shutdown = types.KeyboardButton("🛑 Выключить ПК")
    btn_reboot = types.KeyboardButton("🔄 Перезагрузка")
    btn_sleep = types.KeyboardButton("🌙 Режим сна")
    btn_cancel = types.KeyboardButton("🟢 Отменить действие")
    btn_apps = types.KeyboardButton("📱 Приложения")
    btn_audit = types.KeyboardButton("🕵️ Аудит-лог")
    btn_sites = types.KeyboardButton("🌐 Сайты")
    btn_blocked = types.KeyboardButton("🚫 Блок-лист")

    markup.add(btn_today, btn_total)
    markup.add(btn_week, btn_chart_w)
    markup.add(btn_month, btn_chart_m)
    markup.add(btn_live, btn_excel)
    markup.add(btn_camera, btn_clip)
    markup.add(btn_apps, btn_audit)
    markup.add(btn_sites, btn_blocked)
    markup.add(btn_sleep, btn_shutdown)
    markup.add(btn_reboot, btn_cancel)

    return markup
