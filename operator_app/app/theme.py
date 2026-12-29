"""Палитры и виджеты Tkinter.

При смене темы стили ttk обновляются по имени. Обычные виджеты
пересоздаются. Цвета по умолчанию выбираются при создании виджета."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

# Палитры станции управления. Цвет несёт смысл и нигде не используется "для красоты":
#   OK (зелёный): в норме, работает, связь есть;
#   WARNING (янтарный): внимание: устаревшие данные, был failsafe, мало заряда;
#   DANGER (красный): опасно: нет связи, ESTOP, отказ модуля, аварийный стоп;
#   ACCENT (голубой): то, что можно нажать, и линии данных (трек, график).
# "dark": ночь и помещение, "light": день: высокий контраст для работы на солнце.
_PALETTES = {
    "dark": dict(
        BG_APP="#101418", BG_CARD="#181d22", BG_CARD_HEAD="#181d22", BG_FIELD="#0c0f12",
        BG_RAISED="#232a32", BORDER="#283039", BORDER_STRONG="#3a444f",
        TEXT_PRIMARY="#edf1f4", TEXT_MUTED="#8b97a3", TEXT_FAINT="#5c6773",
        ACCENT="#41b6e6", ACCENT_HOVER="#6ccbf0", ACCENT_TEXT="#061018",
        OK="#35d07f", WARNING="#f0b23a", DANGER="#ff5148", DANGER_HOVER="#ff7a72", DANGER_MUTED="#3a1c1c",
    ),
    "light": dict(
        BG_APP="#d3d9df", BG_CARD="#f7f9fa", BG_CARD_HEAD="#f7f9fa", BG_FIELD="#e5eaef",
        BG_RAISED="#e0e6ec", BORDER="#b8c2cc", BORDER_STRONG="#8c98a5",
        TEXT_PRIMARY="#0b1117", TEXT_MUTED="#3f4b57", TEXT_FAINT="#6b7783",
        ACCENT="#0b78a8", ACCENT_HOVER="#0e8fc6", ACCENT_TEXT="#ffffff",
        OK="#0e7f45", WARNING="#a86400", DANGER="#c8231b", DANGER_HOVER="#de3a31", DANGER_MUTED="#f5d3d0",
    ),
}
for _p in _PALETTES.values():
    _p["SUCCESS"] = _p["OK"]   # старое имя

# Приборы (авиагоризонт, колёса, карта, камера) всегда тёмные: как экран прибора.
INSTRUMENT_BG = "#0c0f12"
INSTRUMENT_EDGE = "#2a323b"
INSTRUMENT_TEXT = "#e6ebef"
INSTRUMENT_MUTED = "#7d8994"

# Шрифты. Bahnschrift (Windows 10/11): шрифт в духе DIN 1451, как на дорожных
# знаках: узкий, чёткие цифры одинаковой ширины, читается с расстояния и на солнце.
# Если его нет: ближайший из списка. Выбирается один раз в init_fonts(root).
_UI_CANDIDATES = ("Bahnschrift", "Fira Sans", "Segoe UI", "DejaVu Sans")
_MONO_CANDIDATES = ("Cascadia Mono", "Consolas", "Fira Mono", "DejaVu Sans Mono")
FONT_FAMILY = "Segoe UI"
FONT_MONO = "Consolas"

# Шкала размеров (pt). Меньше 9 pt в поле не читается: меньше не используем.
FS_CAPTION = 9      # подписи, подсказки
FS_BODY = 10        # обычный текст
FS_TITLE = 10       # заголовки панелей
FS_VALUE = 13       # значения в панелях
FS_READOUT = 17     # крупные показания (полоса приборов)
FS_HERO = 22        # главное число панели


def init_fonts(root: tk.Misc) -> None:
    """Выбрать семейства шрифтов, которые реально есть в системе."""
    global FONT_FAMILY, FONT_MONO
    from tkinter import font as tkfont
    try:
        have = {f.lower(): f for f in tkfont.families(root)}
    except tk.TclError:
        return
    FONT_FAMILY = next((have[c.lower()] for c in _UI_CANDIDATES if c.lower() in have), FONT_FAMILY)
    FONT_MONO = next((have[c.lower()] for c in _MONO_CANDIDATES if c.lower() in have), FONT_MONO)


def font(size: int = FS_BODY, weight: str = "normal") -> tuple:
    return (FONT_FAMILY, size, weight)


def mono(size: int = FS_BODY, weight: str = "normal") -> tuple:
    return (FONT_MONO, size, weight)


CURRENT = "dark"


def _set_globals(pal: dict) -> None:
    globals().update(pal)


_set_globals(_PALETTES["dark"])


def level_color(level: str) -> str:
    """Цвет уровня состояния: ok / warn / crit / off / info."""
    return {"ok": OK, "warn": WARNING, "crit": DANGER, "info": ACCENT}.get(level, TEXT_FAINT)


def resolve_system_theme() -> str:
    """Тема, выставленная в Windows ('Параметры > Персонализация > Цвета'). Безопасный fallback: 'dark'."""
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if value == 1 else "dark"
        except Exception:
            pass
    return "dark"


def effective_theme(mode: str) -> str:
    """Для режима system возвращает текущую тему Windows."""
    if mode == "system":
        return resolve_system_theme()
    return mode if mode in _PALETTES else "dark"


def set_palette(name: str) -> None:
    global CURRENT
    CURRENT = name if name in _PALETTES else "dark"
    _set_globals(_PALETTES[CURRENT])


def apply_style(root: tk.Tk) -> None:
    root.configure(bg=BG_APP)
    style = ttk.Style(root)
    style.theme_use("clam")  # 'clam': единственная встроенная тема, которая красит виджеты

    style.configure(".", background=BG_CARD, foreground=TEXT_PRIMARY, font=(FONT_FAMILY, FS_BODY))
    style.configure("TFrame", background=BG_CARD)
    style.configure("App.TFrame", background=BG_APP)
    style.configure("TLabel", background=BG_CARD, foreground=TEXT_PRIMARY)
    style.configure("Muted.TLabel", background=BG_CARD, foreground=TEXT_MUTED)
    style.configure("App.TLabel", background=BG_APP, foreground=TEXT_PRIMARY)

    style.configure("TEntry", fieldbackground=BG_FIELD, foreground=TEXT_PRIMARY,
                    insertcolor=TEXT_PRIMARY, bordercolor=BORDER, lightcolor=BORDER,
                    darkcolor=BORDER, padding=6)
    style.map("TEntry", fieldbackground=[("readonly", BG_FIELD)],
              bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])

    style.configure("TCombobox", fieldbackground=BG_FIELD, background=BG_RAISED,
                    foreground=TEXT_PRIMARY, arrowcolor=TEXT_MUTED, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, padding=5)
    style.map("TCombobox", fieldbackground=[("readonly", BG_FIELD)],
              foreground=[("readonly", TEXT_PRIMARY)], bordercolor=[("focus", ACCENT)],
              background=[("active", BG_RAISED)])
    root.option_add("*TCombobox*Listbox.background", BG_FIELD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT_PRIMARY)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", ACCENT_TEXT)
    root.option_add("*TCombobox*Listbox.font", (FONT_FAMILY, FS_BODY))
    root.option_add("*Menu.background", BG_RAISED)
    root.option_add("*Menu.foreground", TEXT_PRIMARY)
    root.option_add("*Menu.activeBackground", ACCENT)
    root.option_add("*Menu.activeForeground", ACCENT_TEXT)
    root.option_add("*Menu.selectColor", ACCENT)
    root.option_add("*Menu.font", (FONT_FAMILY, FS_BODY))
    root.option_add("*Menu.relief", "flat")

    style.configure("Horizontal.TScale", background=BG_CARD, troughcolor=BG_FIELD)
    style.configure("TProgressbar", troughcolor=BG_FIELD, background=ACCENT,
                    bordercolor=BG_CARD, lightcolor=ACCENT, darkcolor=ACCENT)
    style.configure("TSeparator", background=BORDER)
    for orient in ("Vertical", "Horizontal"):
        style.configure(f"{orient}.TScrollbar", background=BG_RAISED, troughcolor=BG_FIELD,
                        bordercolor=BG_FIELD, arrowcolor=TEXT_MUTED, lightcolor=BG_RAISED, darkcolor=BG_RAISED)
    style.configure("TCheckbutton", background=BG_CARD, foreground=TEXT_PRIMARY)
    style.configure("TRadiobutton", background=BG_CARD, foreground=TEXT_PRIMARY)


def set_titlebar_theme(win: tk.Misc, dark: bool) -> None:
    """Best-effort: тёмный/светлый системный заголовок окна на Windows 10/11. Безопасный no-op иначе."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE: 20 (новые сборки), 19 (старые)
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
            if res == 0:
                break
    except Exception:
        pass


def rounded_points(x0, y0, x1, y1, r):
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    return [
        x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
        x1, y1 - r, x1, y1, x1 - r, y1,
        x0 + r, y1, x0, y1, x0, y1 - r,
        x0, y0 + r, x0, y0,
    ]


def lerp_color(c1: str, c2: str, t: float) -> str:
    """Линейная интерполяция между двумя '#rrggbb' цветами, t в [0, 1]. Используется анимациями."""
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
    r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
    r = round(r1 + (r2 - r1) * t)
    g = round(g1 + (g2 - g1) * t)
    b = round(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


class RoundedFrame(tk.Canvas):
    """Контейнер Frame со скруглённым фоном на Canvas."""

    # На быстрый Configure (тянут за угол окна/сплиттер) перерисовка откладывается
    # на REDRAW_DELAY_MS и постоянно переносится, пока события идут потоком: рисуем
    # только когда движение утихло. Без этого 7 скруглённых карточек,
    # перерисовывающих полигон на КАЖДЫЙ промежуточный размер во время resize,
    # и давали то самое подтормаживание.
    REDRAW_DELAY_MS = 30

    def __init__(self, master, radius=8, fill=None, outline=None, deskbg=None, pad=None, **kw):
        fill = fill if fill is not None else BG_CARD
        outline = outline if outline is not None else BORDER
        deskbg = deskbg if deskbg is not None else BG_APP
        super().__init__(master, highlightthickness=0, bg=deskbg, bd=0, **kw)
        self.radius = radius
        self.fill = fill
        self.outline = outline
        self.pad = pad if pad is not None else max(2, int(radius))
        self._highlight = False
        self._highlight_color = TEXT_MUTED
        self._highlight_width = 1
        self._redraw_after = None
        self.inner = tk.Frame(self, bg=fill)
        self._win = self.create_window(0, 0, window=self.inner, anchor="nw")
        self.bind("<Configure>", self._schedule_redraw)

    def _schedule_redraw(self, _event=None):
        if self._redraw_after is not None:
            try:
                self.after_cancel(self._redraw_after)
            except Exception:
                pass
        self._redraw_after = self.after(self.REDRAW_DELAY_MS, self._redraw)

    def set_highlight(self, active: bool, color: str = None, width: int = 3) -> None:
        """Подсветка карточки как цели drag&drop (серая рамка вместо обычной тонкой)."""
        self._highlight = active
        if color:
            self._highlight_color = color
        self._highlight_width = width
        self._redraw()

    def _redraw(self, _event=None):
        self._redraw_after = None
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4:
            return
        self.delete("bg")
        pts = rounded_points(1, 1, w - 1, h - 1, self.radius)
        outline = self._highlight_color if self._highlight else self.outline
        owidth = self._highlight_width if self._highlight else 1
        self.create_polygon(pts, smooth=True, fill=self.fill, outline=outline, width=owidth, tags="bg")
        self.tag_lower("bg")
        pad = self.pad
        self.coords(self._win, pad, pad)
        self.itemconfig(self._win, width=max(w - 2 * pad, 1), height=max(h - 2 * pad, 1))


class RoundButton(tk.Canvas):
    """Кнопка с плавной сменой цвета. set_fill_now отключает переход для внешней анимации."""

    _ANIM_STEPS = 8
    _ANIM_MS = 120

    def __init__(self, master, text, command=None, width=110, height=32, radius=None,
                 bg=None, hover=None, fg=None, deskbg=None, font=None):
        font = font if font is not None else (FONT_FAMILY, FS_BODY, "bold")
        bg = bg if bg is not None else ACCENT
        hover = hover if hover is not None else ACCENT_HOVER
        fg = fg if fg is not None else ACCENT_TEXT
        deskbg = deskbg if deskbg is not None else BG_CARD
        super().__init__(master, width=width, height=height, highlightthickness=0, bg=deskbg, bd=0)
        self.command = command
        self._bg = bg
        self._hover = hover
        self._anim_after = None
        radius = radius if radius is not None else height / 2
        self._radius = radius
        self._shape = self.create_polygon(rounded_points(1, 1, width - 1, height - 1, radius),
                                           smooth=True, fill=bg, outline="")
        self._label = self.create_text(width / 2, height / 2, text=text, fill=fg, font=font)
        # pack(fill="x") растягивает кнопку: форма и надпись следуют за размером
        self.bind("<Configure>", self._on_resize, add="+")
        self.bind("<Enter>", lambda e: self._animate_to(self._hover))
        self.bind("<Leave>", lambda e: self._animate_to(self._bg))
        self.bind("<Button-1>", self._on_click)
        self.config(cursor="hand2")

    def _on_resize(self, event):
        w, h = event.width, event.height
        if w < 4 or h < 4:
            return
        self.coords(self._shape, *rounded_points(1, 1, w - 1, h - 1, self._radius))
        self.coords(self._label, w / 2, h / 2)

    def _on_click(self, _event):
        if self.command:
            self.command()

    def set_text(self, text):
        self.itemconfig(self._label, text=text)

    def set_colors(self, bg=None, hover=None):
        if hover:
            self._hover = hover
        if bg:
            self._bg = bg
            self._animate_to(bg)

    def set_fill_now(self, color):
        """Прямая установка цвета без анимации: для внешних циклов (пульсация и т.п.)."""
        if self._anim_after is not None:
            self.after_cancel(self._anim_after)
            self._anim_after = None
        self._bg = color
        if self.winfo_exists():
            self.itemconfig(self._shape, fill=color)

    def _animate_to(self, target: str):
        if not self.winfo_exists():
            return
        if self._anim_after is not None:
            self.after_cancel(self._anim_after)
            self._anim_after = None
        try:
            start = self.itemcget(self._shape, "fill") or target
        except tk.TclError:
            return
        step_ms = max(1, self._ANIM_MS // self._ANIM_STEPS)

        def step(i=0):
            if not self.winfo_exists():
                self._anim_after = None
                return
            self.itemconfig(self._shape, fill=lerp_color(start, target, i / self._ANIM_STEPS))
            if i < self._ANIM_STEPS:
                self._anim_after = self.after(step_ms, lambda: step(i + 1))
            else:
                self._anim_after = None

        step()
