"""Проверка доступа пользователя Telegram к командам бота + аудит-лог."""


def _describe_command(message):
    """Достаёт короткое имя команды/кнопки из сообщения для лога."""
    if not message.text:
        return "<non-text>"
    return message.text.split()[0]


def check_access(bot, message, allowed_users, db_ref=None):
    """
    Проверяет доступ пользователя. Если передан db_ref — логирует КАЖДУЮ
    попытку вызова команды (разрешённую и отклонённую) в audit_log,
    чтобы при компрометации бота было видно, кто и что вызывал.
    """
    user_id = str(message.from_user.id)
    username = message.from_user.username or message.from_user.first_name or "Unknown"
    command = _describe_command(message)
    is_allowed = user_id in allowed_users

    if db_ref is not None:
        try:
            db_ref.log_command(user_id, username, command, is_allowed)
        except Exception as e:
            print(f"⚠️ Не удалось записать audit_log: {e}")

    if is_allowed:
        return True

    bot.reply_to(message, "🚫 <b>Доступ ограничен</b>\nВы не являетесь владельцем этого трекера.", parse_mode="HTML")
    return False


def check_callback_access(bot, call, allowed_users, db_ref=None):
    """То же для inline-кнопок (callback_query): у call нет .text/.message для reply,
    поэтому отказ шлём через answer_callback_query."""
    user_id = str(call.from_user.id)
    username = call.from_user.username or call.from_user.first_name or "Unknown"
    command = f"callback:{(call.data or '')[:40]}"
    is_allowed = user_id in allowed_users

    if db_ref is not None:
        try:
            db_ref.log_command(user_id, username, command, is_allowed)
        except Exception as e:
            print(f"Не удалось записать audit_log: {e}")

    if is_allowed:
        return True

    try:
        bot.answer_callback_query(call.id, "Доступ ограничен", show_alert=True)
    except Exception:
        pass
    return False
