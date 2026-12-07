"""
Модуль контроля сайтов: видит открытые в браузерах "сайты" (по заголовкам
окон) и убивает процесс браузера, если открыт запрещённый сайт.

Как это работает:
- Windows не отдаёт URL вкладки без UI Automation / расширений, поэтому
  берём заголовки видимых окон браузеров (win32gui). Заголовок вкладки
  обычно содержит название сайта ("YouTube", "TikTok" ...), по нему и
  матчим список из parameters.db -> blocked_sites.
- Если в заголовке найдено совпадение с запрещёнкой — убиваем процесс
  этого окна через psutil (так выбрал владелец: жёстко, но надёжно —
  закрывается и вкладка, и всё окно).
- Список открытых "сайтов" (браузер + заголовок) отдаёт get_open_sites()
  — его показывают команды бота /sites.

Если позже понадобится точное совпадение по URL (а не по заголовку),
можно доставить пакет `uiautomation` и читать адресную строку Chrome/Edge
напрямую — точка расширения помечена в _try_get_url_via_uiautomation().

Чтобы добавить новый браузер — допишите его exe в BROWSER_PROCESSES.
"""

import re
import sys
import time

import psutil

try:
    import win32gui
    import win32process
except ImportError:
    win32gui = None
    win32process = None


# Исполняемые файлы популярных браузеров (нижний регистр).
BROWSER_PROCESSES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "opera.exe",
    "opera_gx.exe",
    "brave.exe",
    "vivaldi.exe",
    "yandex.exe",
    "browser.exe",  # Яндекс.Браузер тоже называется browser.exe
    "whale.exe",
    "arc.exe",
    "chromium.exe",
    "iexplore.exe",
}


def normalize_site(site):
    """youtube.com / https://www.youtube.com/watch?v=.. -> youtube.com"""
    s = str(site).strip().lower()
    s = s.removeprefix("http://").removeprefix("https://").removeprefix("www.")
    s = s.split("/")[0].split("?")[0].strip()
    return s


def site_matches_title(site, title):
    """
    True, если заголовок окна похож на запрещённый сайт.

    Примеры:
      site="youtube.com", title="Top 10 - YouTube - Google Chrome" -> True
      site="tiktok.com",  title="TikTok - Make Your Day"           -> True
      site="vk.com",      title="Добро пожаловать | VK"            -> True
    Короткие ядра (vk, ok...) матчим по границам слов, чтобы "vk"
    не срабатывало внутри случайных слов.
    """
    if not site or not title:
        return False
    blocked = normalize_site(site)
    if not blocked:
        return False
    t = title.strip().lower()
    if not t:
        return False
    if blocked in t:
        return True
    core = blocked.split(".")[0]  # youtube.com -> youtube
    if len(core) < 2:
        return False
    # ядро ищем только по границам слов — иначе "youtube" сработает
    # внутри случайных слов (ложные блокировки)
    return re.search(r"(?<![a-zа-я0-9])" + re.escape(core) + r"(?![a-zа-я0-9])", t) is not None


def _try_get_url_via_uiautomation(hwnd):
    """
    Точка расширения: точный URL из адресной строки через UIAutomation.
    Возвращает None, если пакет `uiautomation` не установлен.
    Хотите точность до домена — выполните: pip install uiautomation
    и реализуйте здесь поиск Edit-контрола адресной строки.
    """
    try:
        import uiautomation  # noqa: F401
    except ImportError:
        return None
    # TODO: найти дочерний Edit адресной строки окна hwnd и вернуть его value.
    return None


def get_browser_windows():
    """
    Возвращает список открытых окон браузеров:
    [{"browser": "chrome.exe", "pid": 1234, "hwnd": 5678, "title": "..."}]
    На не-Windows или без pywin32 — пустой список.
    """
    if sys.platform != "win32" or not win32gui or not win32process:
        return []
    found = []

    def _cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                proc_name = psutil.Process(pid).name().lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return
            if proc_name in BROWSER_PROCESSES:
                found.append({"browser": proc_name, "pid": pid, "hwnd": hwnd, "title": title})
        except Exception:
            pass

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception as e:
        print(f"⚠️ Не удалось перечислить окна браузеров: {e}")
    return found


def get_open_sites():
    """Короткий алиас для бота: какие сайты (окна) сейчас открыты."""
    return get_browser_windows()


def find_blocked_window(windows, blocked_sites):
    """Первое окно, чей заголовок совпал с запрещёнкой. Иначе None."""
    sites = [normalize_site(s) for s in (blocked_sites or [])]
    sites = [s for s in sites if s]
    if not sites or not windows:
        return None, None
    for win in windows:
        for site in sites:
            url = _try_get_url_via_uiautomation(win.get("hwnd"))
            if url and site in url.lower():
                return win, site
            if site_matches_title(site, win.get("title", "")):
                return win, site
    return None, None


def kill_browser_window(win):
    """Жёстко завершает процесс браузера, которому принадлежит окно."""
    pid = win.get("pid")
    try:
        psutil.Process(pid).kill()
        return True
    except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
        print(f"⚠️ Не удалось завершить {win.get('browser')} (pid={pid}): {e}")
        return False


class SiteBlocker:
    """
    Фоновый сторож: раз в site_check_interval_sec сканирует окна браузеров
    и убивает процесс при заходе на запрещённый сайт.

    blocked_sites перечитываются из parameters.db каждый цикл — команды
    бота /block и /unblock действуют без перезапуска программы.

    on_blocked(site, win) — опциональный колбэк (например, уведомление в TG).
    """

    def __init__(self, config, params_db=None, on_blocked=None):
        self.config = config
        self.params_db = params_db
        self.on_blocked = on_blocked
        self.check_interval = config.get("site_check_interval_sec", 2)
        self.cooldown = config.get("siteblock_cooldown_sec", 15)
        self._last_kill = {}  # (site, browser) -> timestamp
        self._running = False

    def _current_blocked(self):
        if self.params_db is not None:
            try:
                return self.params_db.get_blocked_sites()
            except Exception:
                pass
        return self.config.get("blocked_sites", []) or []

    def check_once(self):
        """Одна проверка. Возвращает (win, site) если была блокировка."""
        blocked = self._current_blocked()
        if not blocked:
            return None, None
        windows = get_browser_windows()
        if not windows:
            return None, None
        win, site = find_blocked_window(windows, blocked)
        if not win:
            return None, None
        key = (site, win.get("browser"))
        now = time.time()
        if now - self._last_kill.get(key, 0) < self.cooldown:
            return None, None
        if kill_browser_window(win):
            self._last_kill[key] = now
            print(f"🚫 Заблокирован сайт '{site}' "
                  f"(окно: '{win.get('title')[:80]}', {win.get('browser')}). Процесс завершён.")
            if self.on_blocked:
                try:
                    self.on_blocked(site, win)
                except Exception as e:
                    print(f"⚠️ Ошибка колбэка on_blocked: {e}")
            return win, site
        return None, None

    def get_open_sites(self):
        return get_open_sites()

    def run(self):
        print(f"🌐 SiteBlocker запущен (проверка каждые {self.check_interval} сек).")
        self._running = True
        while self._running:
            try:
                self.check_once()
            except Exception as e:
                print(f"⚠️ Ошибка SiteBlocker: {e}")
            time.sleep(self.check_interval)

    def stop(self):
        self._running = False
