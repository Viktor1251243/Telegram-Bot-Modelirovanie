"""
Определение активного приложения (окна в фокусе) — для разбивки
времени активности по программам.

Приоритет способов:
1. Windows + pywin32: получаем PID окна в фокусе через win32gui/win32process
   и берём имя процесса через psutil (например, "chrome.exe") — самый
   надёжный вариант, не зависит от смены заголовка окна (вкладок и т.п.).
2. Фолбэк: pygetwindow.getActiveWindow().title — заголовок окна целиком,
   если pywin32 недоступен или мы не на Windows.
3. Если ничего не сработало — None (тик просто не учитывается в разбивке).
"""

import sys

import psutil

try:
    import win32gui
    import win32process
except ImportError:
    win32gui = None
    win32process = None

try:
    import pygetwindow as gw
except ImportError:
    gw = None


# Системные/служебные процессы, которые не имеет смысла показывать в топе
IGNORED_APPS = {"explorer.exe", "searchhost.exe", "shellexperiencehost.exe", "lockapp.exe"}


def get_active_app_name():
    """Возвращает имя активного приложения (строка) или None."""
    if sys.platform == "win32" and win32gui and win32process:
        try:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                proc = psutil.Process(pid)
                name = proc.name()
                if name and name.lower() not in IGNORED_APPS:
                    return name
        except Exception:
            pass

    if gw:
        try:
            win = gw.getActiveWindow()
            if win and win.title:
                # Заголовок окна как фолбэк (менее точная группировка,
                # но лучше, чем ничего, например на macOS/Linux)
                return win.title.strip()[:60]
        except Exception:
            pass

    return None
