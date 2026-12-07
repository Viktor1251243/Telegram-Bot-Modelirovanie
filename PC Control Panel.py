"""
PC Control Panel — локальная копия Telegram-бота трекера активности ПК.

Повторяет ВЕСЬ функционал бота, но работает напрямую с ПК, без Telegram:
  • ПРОСМОТР  — статистика, графики, Excel/CSV, приложения, аудит-лог, рекорды
                (переиспользуются страницы из PC Activity Dashboard.py)
  • УПРАВЛЕНИЕ — live-статус + скриншот, веб-камера, буфер обмена,
                открытие ссылок, локальный проводник (открыть/копия файла),
                питание ПК (выключение/перезагрузка/сон/отмена) — БЕЗ подтверждения.

Запуск:  python "PC Control Panel.py"
"""

import os
import subprocess
import sys
import time
import shutil
import threading
import importlib.util
import webbrowser
import tempfile

import flet as ft


# ---------------------------------------------------------------------------
# Пути и переиспользование модуля Дашборда (его страницы «только чтение»)
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_PATH = os.path.join(HERE, "PC Activity Dashboard.py")
TRACKER_DIR = os.path.normpath(os.path.join(HERE, "..", "Tracker"))

# Загружаем Дашборд как модуль, чтобы пользоваться его готовыми страницами
# (build_view_page / build_apps_page / build_audit_page / build_records_page /
#  build_settings_page) и утилитами чтения БД.  ft.run не сработает, т.к. он
# находится под if __name__ == "__main__".
spec = importlib.util.spec_from_file_location("dashboard_mod", DASHBOARD_PATH)
dash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dash)

# Добавляем папку Трэкера в путь, чтобы импортировать pc_tracker (веб-камера и т.п.)
if TRACKER_DIR not in sys.path:
    sys.path.insert(0, TRACKER_DIR)

try:
    from pc_tracker.webcam import get_webcam_photo
except Exception as _e:
    print(f"⚠️ Модуль веб-камеры недоступен: {_e}")
    get_webcam_photo = None

try:
    import psutil
except Exception as _e:
    print(f"⚠️ psutil недоступен: {_e}")
    psutil = None

try:
    import pyautogui
except Exception as _e:
    print(f"⚠️ pyautogui недоступен: {_e}")
    pyautogui = None

try:
    import pyperclip
except Exception as _e:
    print(f"⚠️ pyperclip недоступен: {_e}")
    pyperclip = None

try:
    import pygetwindow as gw
except Exception as _e:
    print(f"⚠️ pygetwindow недоступен: {_e}")
    gw = None


# Сокращения до часто используемых констант/хелперов Дашборда
BG = dash.BG
SURFACE = dash.SURFACE
SURFACE_ALT = dash.SURFACE_ALT
BORDER = dash.BORDER
ACCENT = dash.ACCENT
MUTED = dash.MUTED
card = dash.card
section_title = dash.section_title
empty_state = dash.empty_state


def _save_temp_image(pil_image, prefix: str) -> str:
    """Сохраняет PIL-изображение во временный файл и возвращает путь.
    Заодно удаляет вчерашние файлы с тем же префиксом, чтобы не засорять %TEMP%."""
    tmpdir = tempfile.gettempdir()
    cutoff = time.time() - 24 * 3600
    for name in os.listdir(tmpdir):
        if name.startswith(prefix + "_") and name.endswith(".png"):
            p = os.path.join(tmpdir, name)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except OSError:
                pass
    path = os.path.join(tmpdir, f"{prefix}_{os.getpid()}_{int(time.time() * 1000)}.png")
    pil_image.save(path)
    return path


def _open_file(path: str):
    """Открывает файл средствами ОС (аналог двойного клика)."""
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)


# ===========================================================================
# РАЗДЕЛ «УПРАВЛЕНИЕ» — локальный аналог команд бота
# ===========================================================================
def build_control_page(page: ft.Page) -> ft.Control:
    result_text = ft.Text("", size=12, color=ft.Colors.GREEN_300)

    def flash(msg: str, error: bool = False):
        result_text.value = msg
        result_text.color = ft.Colors.RED_300 if error else ft.Colors.GREEN_300
        page.update()

    # --- Live-статус + скриншот ---
    live_status = ft.Text("—", size=13, selectable=True)
    screenshot_img = ft.Image(src="", width=340, height=210, fit=ft.BoxFit.CONTAIN,
                              visible=False, border_radius=8)
    camera_img = ft.Image(src="", width=340, height=255, fit=ft.BoxFit.CONTAIN,
                          visible=False, border_radius=8)

    def update_live(e=None):
        if not psutil:
            flash("psutil не установлен — статус недоступен", error=True)
            return
        cpu = psutil.cpu_percent(interval=0.5)
        ram = psutil.virtual_memory().percent
        bat = psutil.sensors_battery()
        if bat:
            bat_s = f"{bat.percent}% ({'🔌 заряжается' if bat.power_plugged else '🔋 от батареи'})"
        else:
            bat_s = "Н/Д (стационарный ПК)"
        up = time.time() - psutil.boot_time()
        up_s = f"{int(up // 3600)} ч {int((up % 3600) // 60)} мин"
        active = "Не удалось определить"
        if gw:
            try:
                w = gw.getActiveWindow()
                if w and w.title:
                    active = w.title
            except Exception:
                pass
        live_status.value = (
            f"💻 Нагрузка ЦП: {cpu}%\n"
            f"🧠 Нагрузка ОЗУ: {ram}%\n"
            f"🔋 Заряд: {bat_s}\n"
            f"⏱️ Аптайм ПК: {up_s}\n"
            f"🔎 Активное окно: {active}"
        )
        if pyautogui:
            try:
                shot = pyautogui.screenshot()
                p = _save_temp_image(shot, "live")
                screenshot_img.src = p
                screenshot_img.visible = True
            except Exception as ex:
                flash(f"Скриншот не удался: {ex}", error=True)
        else:
            flash("pyautogui не установлен — скриншот недоступен", error=True)
        page.update()

    def take_camera(e=None):
        if not get_webcam_photo:
            flash("Модуль веб-камеры недоступен (нет cv2)", error=True)
            return
        buf = get_webcam_photo()
        if not buf:
            flash("Не удалось получить кадр с веб-камеры", error=True)
            return
        path = os.path.join(tempfile.gettempdir(), f"cam_{os.getpid()}_{int(time.time() * 1000)}.jpg")
        with open(path, "wb") as f:
            f.write(buf.getvalue())
        camera_img.src = path
        camera_img.visible = True
        page.update()
        flash("📷 Снимок с веб-камеры получен")

    # --- Буфер обмена ---
    clipboard_field = ft.TextField(label="Текст для вставки в буфер ПК", expand=True, dense=True)
    clipboard_view = ft.Text("—", size=13, selectable=True)

    def get_clip(e=None):
        if not pyperclip:
            flash("pyperclip не установлен", error=True)
            return
        try:
            clipboard_view.value = pyperclip.paste() or "Буфер обмена пуст"
        except Exception as ex:
            clipboard_view.value = f"Ошибка чтения буфера: {ex}"
        page.update()

    def set_clip(e=None):
        if not pyperclip:
            flash("pyperclip не установлен", error=True)
            return
        txt = (clipboard_field.value or "").strip()
        if not txt:
            flash("Введите текст перед вставкой", error=True)
            return
        try:
            pyperclip.copy(txt)
            flash("✅ Текст скопирован в буфер ПК")
        except Exception as ex:
            flash(f"Ошибка копирования: {ex}", error=True)

    # --- Открытие ссылки ---
    url_field = ft.TextField(label="Ссылка (например youtube.com)", expand=True, dense=True)

    def open_url(e=None):
        url = (url_field.value or "").strip()
        if not url:
            flash("Введите ссылку", error=True)
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            webbrowser.open(url)
            flash(f"🌐 Открыто: {url}")
        except Exception as ex:
            flash(f"Ошибка открытия ссылки: {ex}", error=True)

    # --- Питание ПК (без подтверждения, как в боте) ---
    def shutdown_pc(e=None):
        if sys.platform == "win32":
            os.system("shutdown /s /t 60")
        elif sys.platform in ("darwin", "linux"):
            os.system("sudo shutdown -h +1")
        flash("🛑 ПК будет выключен через 60 сек")

    def reboot_pc(e=None):
        if sys.platform == "win32":
            os.system("shutdown /r /t 60")
        elif sys.platform in ("darwin", "linux"):
            os.system("sudo shutdown -r +1")
        flash("🔄 ПК будет перезагружен через 60 сек")

    def sleep_pc(e=None):
        if sys.platform == "win32":
            os.system("rundll32.exe powrprof.dll,SetSuspendState 0,1,0")
        elif sys.platform == "darwin":
            os.system("pmset sleepnow")
        elif sys.platform == "linux":
            os.system("systemctl suspend")
        flash("🌙 ПК уходит в режим сна")

    def cancel_shutdown(e=None):
        if sys.platform == "win32":
            os.system("shutdown /a")
        elif sys.platform == "linux":
            os.system("busctl call org.freedesktop.login1 /org/freedesktop/login1 "
                      "org.freedesktop.login1.Manager CancelScheduledShutdown")
        elif sys.platform == "darwin":
            os.system("killall shutdown")
        flash("🟢 Выключение/перезагрузка отменены")

    # --- Локальный проводник (открыть / копия файла) ---
    explorer_label = ft.Text("—", size=12, color=MUTED, selectable=True)
    explorer_list = ft.Column(spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)

    def list_dir(path: str):
        try:
            entries = sorted(os.listdir(path))
        except PermissionError:
            flash("❌ Нет доступа к этой папке", error=True)
            return
        except Exception as ex:
            flash(f"❌ Ошибка: {ex}", error=True)
            return
        controls = []
        parent = os.path.dirname(path)
        if parent != path:
            controls.append(_explorer_row("⬆️ .. (Назад)", parent, is_dir=True))
        for name in entries:
            full = os.path.join(path, name)
            controls.append(_explorer_row(
                f"📁 {name}" if os.path.isdir(full) else f"📄 {name}",
                full, is_dir=os.path.isdir(full)))
        explorer_list.controls = controls
        explorer_label.value = path
        page.update()

    def show_drives(e=None):
        if not psutil:
            flash("psutil не установлен — список дисков недоступен", error=True)
            return
        controls = []
        for part in psutil.disk_partitions(all=False):
            if part.mountpoint:
                controls.append(_explorer_row(f"💽 Диск {part.mountpoint}",
                                              part.mountpoint, is_dir=True))
        explorer_list.controls = controls
        explorer_label.value = "Выберите диск:"
        page.update()

    def _explorer_row(label: str, path: str, is_dir: bool) -> ft.Control:
        if is_dir:
            return ft.Container(
                content=ft.TextButton(label, on_click=lambda e, p=path: list_dir(p)),
                padding=4,
            )
        return ft.Container(
            content=ft.Row(
                [
                    ft.TextButton(label, on_click=lambda e, p=path: _open_file(p)),
                    ft.IconButton(icon=ft.Icons.DOWNLOAD, tooltip="Скопировать в папку программы",
                                  on_click=lambda e, p=path: _copy_file(p)),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            padding=4,
        )

    def _copy_file(path: str):
        try:
            dest = os.path.join(dash.SCRIPT_DIR, os.path.basename(path))
            shutil.copy2(path, dest)
            flash(f"📥 Скопировано в папку программы: {dest}")
        except Exception as ex:
            flash(f"Ошибка копирования: {ex}", error=True)

    show_drives()

    # --- Сборка раздела ---
    live_card = card(ft.Column([
        section_title("📡 Live статус ПК", ft.Icons.SIGNAL_WIFI_STATUSBAR_4_BAR),
        ft.Row([ft.FilledButton("Обновить статус + скриншот",
                                icon=ft.Icons.REFRESH, on_click=update_live)], spacing=8),
        live_status,
        ft.Container(content=screenshot_img, padding=ft.Padding(top=8, right=0, left=0, bottom=0)),
    ], spacing=8))

    camera_card = card(ft.Column([
        section_title("📷 Веб-камера", ft.Icons.PHOTO_CAMERA),
        ft.FilledButton("Сделать снимок", icon=ft.Icons.CAMERA_ALT, on_click=take_camera),
        ft.Container(content=camera_img, padding=ft.Padding(top=8, right=0, left=0, bottom=0)),
    ], spacing=8))

    clip_card = card(ft.Column([
        section_title("📋 Буфер обмена", ft.Icons.CONTENT_PASTE),
        ft.Row([clipboard_field,
                ft.IconButton(icon=ft.Icons.CONTENT_COPY, tooltip="Скопировать в буфер ПК",
                              on_click=set_clip)], spacing=8),
        ft.FilledButton("Получить буфер ПК", icon=ft.Icons.CONTENT_PASTE, on_click=get_clip),
        clipboard_view,
    ], spacing=8))

    url_card = card(ft.Column([
        section_title("🌐 Открыть ссылку", ft.Icons.LANGUAGE),
        ft.Row([url_field,
                ft.IconButton(icon=ft.Icons.OPEN_IN_BROWSER, tooltip="Открыть",
                              on_click=open_url)], spacing=8),
    ], spacing=8))

    power_card = card(ft.Column([
        section_title("⚡ Питание ПК", ft.Icons.POWER_SETTINGS_NEW),
        ft.Text("Команды выполняются сразу, без подтверждения (как в боте).",
                size=12, color=MUTED),
        ft.Row([
            ft.FilledButton("🛑 Выключить (60с)", style=ft.ButtonStyle(bgcolor=ft.Colors.RED_700), on_click=shutdown_pc),
            ft.FilledButton("🔄 Перезагрузка (60с)", style=ft.ButtonStyle(bgcolor=ft.Colors.ORANGE_800), on_click=reboot_pc),
        ], spacing=8, wrap=True),
        ft.Row([
            ft.FilledButton("🌙 Сон", on_click=sleep_pc),
            ft.FilledButton("🟢 Отменить выключение", on_click=cancel_shutdown),
        ], spacing=8, wrap=True),
    ], spacing=8))

    explorer_card = card(ft.Column([
        section_title("⬇️ Проводник ПК (локальные файлы)", ft.Icons.FOLDER_OPEN),
        ft.Text("Открыть — запустить файл средствами ОС. Скачать — скопировать "
                "в папку программы (рядом с этим .py/.exe).", size=12, color=MUTED),
        ft.Row([
            ft.FilledButton("💽 Диски", icon=ft.Icons.STORAGE, on_click=show_drives),
        ], spacing=8),
        explorer_label,
        ft.Container(content=explorer_list, height=300, padding=ft.Padding(top=6, right=0, left=0, bottom=0)),
    ], spacing=8))

    return ft.Column([
        ft.Text("Управление ПК", size=22, weight=ft.FontWeight.BOLD),
        ft.Text("Локальный аналог команд Telegram-бота. Действия выполняются "
                "непосредственно на этом компьютере.", size=12, color=MUTED),
        ft.Divider(color=BORDER, height=1),
        ft.Row([live_card, camera_card], spacing=16, wrap=True, expand=True),
        ft.Row([clip_card, url_card], spacing=16, wrap=True, expand=True),
        power_card,
        explorer_card,
        result_text,
    ], spacing=16, scroll=ft.ScrollMode.AUTO, expand=True)


# ===========================================================================
# main() — точка входа (копия структуры Дашборда + вкладка Управление)
# ===========================================================================
def main(page: ft.Page):
    page.title = "PC Control Panel"
    if os.path.exists(dash.ICON_PATH):
        page.window.icon = dash.ICON_PATH
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.CYAN, use_material3=True)
    page.dark_theme = ft.Theme(color_scheme_seed=ft.Colors.CYAN, use_material3=True)
    page.padding = 0
    page.window.width = 1180
    page.window.height = 800
    page.window.min_width = 820
    page.window.min_height = 600

    body = ft.Container(expand=True, padding=28)
    heartbeat_indicator = ft.Row([
        ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=12, color=ft.Colors.GREY),
        ft.Text("Проверка...", size=12, color=MUTED),
    ], spacing=6)

    async def update_heartbeat():
        is_active, message = dash.get_tracker_status()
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

    threading.Thread(target=heartbeat_loop, daemon=True).start()

    def show_view(e=None):
        nav_rail.selected_index = 0
        body.content = dash.build_view_page(page)
        page.update()

    def show_apps(e=None):
        nav_rail.selected_index = 1
        body.content = dash.build_apps_page(page)
        page.update()

    def show_audit(e=None):
        nav_rail.selected_index = 2
        body.content = dash.build_audit_page(page)
        page.update()

    def show_records(e=None):
        nav_rail.selected_index = 3
        body.content = dash.build_records_page(page)
        page.update()

    def show_settings(e=None):
        nav_rail.selected_index = 4
        # show_password_card=True: сброс пароля панели, только после ввода старого
        body.content = dash.build_settings_page(page, show_password_card=True)
        page.update()

    def show_control(e=None):
        nav_rail.selected_index = 5
        body.content = build_control_page(page)
        page.update()

    def on_nav_change(e):
        idx = e.control.selected_index
        [show_view, show_apps, show_audit, show_records, show_settings, show_control][idx]()

    nav_rail = ft.NavigationRail(
        selected_index=0,
        label_type=ft.NavigationRailLabelType.ALL,
        min_width=96,
        bgcolor=SURFACE,
        destinations=[
            ft.NavigationRailDestination(icon=ft.Icons.BAR_CHART_OUTLINED, selected_icon=ft.Icons.BAR_CHART, label="Просмотр"),
            ft.NavigationRailDestination(icon=ft.Icons.APPS_OUTLINED, selected_icon=ft.Icons.APPS, label="Приложения"),
            ft.NavigationRailDestination(icon=ft.Icons.SECURITY_OUTLINED, selected_icon=ft.Icons.SECURITY, label="Аудит-лог"),
            ft.NavigationRailDestination(icon=ft.Icons.TRENDING_UP, selected_icon=ft.Icons.TRENDING_UP, label="Рекорды"),
            ft.NavigationRailDestination(icon=ft.Icons.SETTINGS_OUTLINED, selected_icon=ft.Icons.SETTINGS, label="Параметры"),
            ft.NavigationRailDestination(icon=ft.Icons.TERMINAL_OUTLINED, selected_icon=ft.Icons.TERMINAL, label="Управление"),
        ],
        on_change=on_nav_change,
    )

    state = {"unlocked": False}

    def _unlock():
        state["unlocked"] = True
        show_view()

    def _show_lock():
        state["unlocked"] = False
        try:
            nav_rail.selected_index = 0
        except Exception:
            pass
        try:
            body.content = dash.build_lock_screen(page, on_unlocked=_unlock)
        except Exception as ex:
            body.content = ft.Text(f"Ошибка экрана блокировки: {ex}")
        try:
            page.update()
        except Exception:
            pass

    _orig_on_nav = on_nav_change

    def on_nav_change_locked(e):
        if not state["unlocked"]:
            _show_lock()
            return
        _orig_on_nav(e)

    try:
        nav_rail.on_change = on_nav_change_locked
    except Exception:
        pass

    page.add(ft.Row([
        nav_rail,
        ft.VerticalDivider(width=1, color=BORDER),
        ft.Column([
            ft.Row([
                ft.Text("PC Control Panel", size=18, weight=ft.FontWeight.BOLD),
                ft.Container(expand=True),
                heartbeat_indicator,
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ft.Divider(color=BORDER, height=1),
            body,
        ], expand=True),
    ], expand=True, spacing=0))

    # 🔒 Пароль панели: первый запуск — придумать (сохранится в records.db,
    # там его никто искать не будет), дальше — вводить при каждом открытии.
    _show_lock()


if __name__ == "__main__":
    ft.run(main)
