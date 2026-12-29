"""Окно оператора, подключение к Nano и обработка событий."""
from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import serial_link, settings as app_settings, theme
from .docking import APP_TITLE, Dashboard, _tooltip
from .drive import DriveController
from .widgets import StatusTile
from .panels import (
    BatteryPanel, CameraPanel, ConsolePanel, ControlPanel, GyroPanel, MapPanel, ModulesPanel,
    MotorsPanel, StatsPanel,
)
from .panels import LINK_TIMEOUT_S, fmt_dist
from .protocol import STATUS_ESTOP, STATUS_WARNING, Telemetry
from .settings_dialog import SettingsDialog

POLL_MS = 30
LINK_TICK_MS = 250
RECONNECT_MS = 2000           # порт пропал (выдернули USB): пробуем открыть снова так часто
KEY_REPEAT_COOLDOWN_S = 0.15  # антидребезг: не слать одну и ту же команду чаще этого интервала

# Русская раскладка: те же физические клавиши, что W A S D / B: бинды работают в любой раскладке
_CYRILLIC_TO_LATIN = {
    "Cyrillic_tse": "w", "Cyrillic_ef": "a", "Cyrillic_yeru": "s", "Cyrillic_ve": "d",
    "Cyrillic_i": "b", "Cyrillic_er": "h", "Cyrillic_ka": "r", "Cyrillic_ie": "t",
    "Cyrillic_shorti": "q", "Cyrillic_u": "e", "Cyrillic_ya": "z", "Cyrillic_che": "x",
    "Cyrillic_es": "c", "Cyrillic_em": "v", "Cyrillic_te": "n", "Cyrillic_softsign": "m",
    "Cyrillic_a": "f", "Cyrillic_pe": "g", "Cyrillic_o": "j", "Cyrillic_el": "k",
    "Cyrillic_de": "l", "Cyrillic_ghe": "u", "Cyrillic_sha": "i", "Cyrillic_shcha": "o",
    "Cyrillic_ze": "p", "Cyrillic_en": "y",
    "Cyrillic_ha": "bracketleft", "Cyrillic_hardsign": "bracketright",
}


def key_names(event) -> list:
    """Имя клавиши и его латинский эквивалент для русской раскладки."""
    names = [event.keysym]
    low = event.keysym.lower()
    if low != event.keysym:
        names.append(low)
    if event.keysym.startswith("Cyrillic_"):
        latin = _CYRILLIC_TO_LATIN.get("Cyrillic_" + event.keysym[9:].lower()) or \
            _CYRILLIC_TO_LATIN.get(event.keysym)
        if latin:
            names.append(latin)
    code = getattr(event, "keycode", 0)
    widget = getattr(event, "widget", None)
    if isinstance(code, int) and 65 <= code <= 90 and hasattr(widget, "tk"):
        try:
            if widget.tk.call("tk", "windowingsystem") == "win32":
                names.append(chr(code).lower())   # Windows: keycode = буква латиницы в любой раскладке
        except tk.TclError:
            pass
    return names


# Полоса приборов: порт, состояние платформы крупно, аварийный стоп
class PortButton(tk.Canvas):
    """Выбор порта и индикация подключения."""

    def __init__(self, master, on_click):
        super().__init__(master, width=150, height=StatusTile.HEIGHT, highlightthickness=0, bd=0,
                         bg=theme.BG_APP, cursor="hand2")
        self.text, self.sub, self.level = "Порт", "не подключён", "off"
        self._hover = False
        self.bind("<Button-1>", lambda e: on_click(self))
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Configure>", lambda e: self._redraw())

    def _set_hover(self, on):
        self._hover = on
        self._redraw()

    def set(self, text, sub, level):
        self.text, self.sub, self.level = text, sub, level
        self._redraw()

    def _redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        self.create_polygon(theme.rounded_points(0, 0, w, h, 6), smooth=True,
                            fill=theme.BG_RAISED if self._hover else theme.BG_CARD, outline=theme.BORDER)
        color = theme.level_color(self.level)
        self.create_oval(12, h / 2 - 5, 22, h / 2 + 5, fill=color, outline="")
        self.create_text(32, 8, text="USB-модуль", anchor="nw", fill=theme.TEXT_MUTED,
                         font=theme.font(theme.FS_CAPTION))
        self.create_text(32, h - 8, text=self.text, anchor="sw", fill=theme.TEXT_PRIMARY,
                         font=theme.font(theme.FS_VALUE, "bold"))
        self.create_text(w - 10, h / 2, text="▾", anchor="e", fill=theme.TEXT_MUTED, font=theme.font(theme.FS_BODY))


class EstopButton(tk.Canvas):
    """Кнопка аварийной остановки."""

    def __init__(self, master, command):
        super().__init__(master, width=176, height=StatusTile.HEIGHT, highlightthickness=0, bd=0,
                         bg=theme.BG_APP, cursor="hand2")
        self._fill = theme.DANGER
        self.bind("<Button-1>", lambda e: (self._flash(), command()))
        self.bind("<Enter>", lambda e: self._paint(theme.DANGER_HOVER))
        self.bind("<Leave>", lambda e: self._paint(theme.DANGER))
        self.bind("<Configure>", lambda e: self._redraw())

    def _paint(self, color):
        self._fill = color
        self._redraw()

    def _flash(self):
        self._paint("#ffffff")
        self.after(120, lambda: self._paint(theme.DANGER) if self.winfo_exists() else None)

    def _redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        self.create_polygon(theme.rounded_points(0, 0, w, h, 6), smooth=True, fill=self._fill, outline="")
        fg = theme.DANGER if self._fill == "#ffffff" else "#ffffff"
        self.create_text(w / 2, h / 2 - 7, text="АВАРИЙНЫЙ СТОП", fill=fg, font=theme.font(12, "bold"))
        self.create_text(w / 2, h / 2 + 12, text="клавиша Esc", fill=fg, font=theme.font(theme.FS_CAPTION))


class ConnectionBar(tk.Frame):
    TILES = (
        ("link", "Связь"),
        ("platform", "Платформа"),
        ("battery", "Батарея"),
        ("gps", "От старта"),
        ("speed", "Скорость"),
        ("capture", "Клавиши"),
    )

    def __init__(self, master, on_connect, on_disconnect, on_settings, on_estop,
                 on_panels=None, on_capture=None):
        super().__init__(master, bg=theme.BG_APP, padx=6, pady=6)
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._connected = False
        self._port = ""

        left = tk.Frame(self, bg=theme.BG_APP)
        left.pack(side="left", fill="y")
        tools = tk.Frame(left, bg=theme.BG_APP)
        tools.pack(side="left", fill="y", padx=(0, 6))
        gear = theme.RoundButton(tools, "⚙", command=on_settings, width=34, height=26, radius=5,
                                 bg=theme.BG_CARD, hover=theme.BG_RAISED, fg=theme.TEXT_MUTED,
                                 deskbg=theme.BG_APP, font=theme.font(12))
        gear.pack(side="top", pady=(0, 4))
        _tooltip(gear, "Параметры: тема, клавиши, профили")
        self._panels_btn = theme.RoundButton(tools, "☰", command=lambda: on_panels(self._panels_btn) if on_panels else None,
                                             width=34, height=26, radius=5, bg=theme.BG_CARD, hover=theme.BG_RAISED,
                                             fg=theme.TEXT_MUTED, deskbg=theme.BG_APP, font=theme.font(12))
        self._panels_btn.pack(side="top")
        _tooltip(self._panels_btn, "Панели: показать, скрыть, раскладка по умолчанию")
        self.port_btn = PortButton(left, self._port_menu)
        self.port_btn.pack(side="left", fill="y")

        EstopButton(self, on_estop).pack(side="right", fill="y", padx=(6, 0))

        tiles = tk.Frame(self, bg=theme.BG_APP)
        tiles.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.tiles: dict[str, StatusTile] = {}
        for i, (key, label) in enumerate(self.TILES):
            t = StatusTile(tiles, label, width=120, command=on_capture if key == "capture" else None)
            t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            tiles.columnconfigure(i, weight=1, uniform="tile")
            self.tiles[key] = t

        # совместимость: выбранный порт
        self.port_var = tk.StringVar()
        self.refresh_ports()
        self.set_connected(False)

    # порт
    def refresh_ports(self):
        ports = serial_link.list_ports()
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])
        return ports

    def _port_menu(self, widget):
        m = tk.Menu(widget, tearoff=False)
        if self._connected:
            m.add_command(label=f"Отключить {self._port}", command=self._on_disconnect)
        else:
            ports = self.refresh_ports()
            if not ports:
                m.add_command(label="Порты не найдены — подключите USB-модуль", state="disabled")
            for p in ports:
                m.add_command(label=f"Подключить {p}", command=lambda p=p: self._on_connect(p, 9600))
            m.add_separator()
            m.add_command(label="Обновить список портов", command=self.refresh_ports)
        m.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height() + 2)

    def set_connected(self, connected: bool, port: str = ""):
        self._connected = connected
        if port:
            self._port = port
            self.port_var.set(port)
        if connected:
            self.port_btn.set(self._port, "", "ok")
        else:
            self.port_btn.set(self._port or "Подключить", "", "off")

    def set_reconnecting(self, port: str):
        self._port = port
        self.port_btn.set(f"{port} …", "", "warn")

    def update_status(self, values: dict):
        """values: key -> (значение, уточнение, уровень, мигать)."""
        for key, v in values.items():
            tile = self.tiles.get(key)
            if tile is not None and tile.winfo_exists():
                tile.set(*v)


# Главное окно
class MainWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        # ноутбук 1366x768: окно на весь экран; меньше 1200x680 панели не помещаются
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1600, sw - 40)}x{min(940, sh - 80)}+10+10")
        self.minsize(1200, 660)
        if sw <= 1440:
            try:
                self.state("zoomed")
            except tk.TclError:
                pass
        theme.init_fonts(self)

        self.settings = app_settings.load()
        self.keybinds: dict = dict(self.settings.keybinds)
        self.capturing = False
        self._key_cooldown: dict = {}
        self._platform_status = 0          # status из последнего TLM
        self._reconnect_port: str | None = None   # порт пропал: пробуем вернуть
        self._reconnect_after = None
        self._link_blink = False

        resolved = theme.effective_theme(self.settings.theme)
        theme.set_palette(resolved)
        theme.apply_style(self)
        theme.set_titlebar_theme(self, resolved == "dark")

        self.link = serial_link.SerialLink()

        # панели создаются один раз: их внутреннее состояние (лог, точки пути,
        # счётчики) переживает и вынос/возврат, и полную пересборку темы
        self.console_panel = ConsolePanel(self.send_command)
        self.map_panel = MapPanel()
        self.battery_panel = BatteryPanel()
        self.stats_panel = StatsPanel()
        self.modules_panel = ModulesPanel()
        self.control_panel = ControlPanel(self.send_command, self.toggle_capture, lambda: self.capturing)
        self.control_panel.key_hint = self._key_hint
        self.drive = DriveController(self, self._send_drive, lambda: self.control_panel.speed,
                                     on_change=self._on_drive_change)
        self.control_panel.drive = self.drive
        self.camera_panel = CameraPanel()
        self.motors_panel = MotorsPanel()
        self.gyro_panel = GyroPanel()
        self._panels = {
            "camera": self.camera_panel,
            "console": self.console_panel,
            "stats": self.stats_panel,
            "modules": self.modules_panel,
            "map": self.map_panel,
            "battery": self.battery_panel,
            "control": self.control_panel,
            "motors": self.motors_panel,
            "gyro": self.gyro_panel,
        }

        self._chrome: tk.Frame | None = None
        self._layout_save_after = None
        self._build_chrome(self.settings.layout)  # раскладка активного профиля: как её оставили

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<FocusOut>", self._on_focus_out, add="+")
        # клик мимо полей ввода забирает фокус у них: иначе захват клавиш "молчит",
        # пока курсор стоит в поле порта/BAUD/консоли
        self.bind_all("<Button-1>", self._on_any_click, add="+")
        # Esc: аварийный стоп всегда, в любом режиме и в любом окне программы
        # (и заодно отмена перетаскивания панели, если оно шло)
        self.bind_all("<Escape>", self._on_escape)
        self.after(POLL_MS, self._poll_events)
        self.after(LINK_TICK_MS, self._link_tick)
        self._fade_in()

    def _fade_in(self, steps=14, duration_ms=220):
        """Плавное появление окна."""
        try:
            self.attributes("-alpha", 0.0)
        except tk.TclError:
            return  # платформа не поддерживает alpha: просто показываем как есть
        step_ms = max(1, duration_ms // steps)

        def step(i=0):
            if not self.winfo_exists():
                return
            try:
                self.attributes("-alpha", i / steps)
            except tk.TclError:
                return
            if i < steps:
                self.after(step_ms, lambda: step(i + 1))

        step()

    # Обновление интерфейса при смене темы
    def _build_chrome(self, layout: dict | None = None):
        if self._chrome is not None:
            self._chrome.destroy()
        chrome = tk.Frame(self, bg=theme.BG_APP)
        chrome.pack(fill="both", expand=True)
        self._chrome = chrome

        self.conn_bar = ConnectionBar(chrome, self._connect, self._disconnect, self.open_settings, self.estop,
                                      on_panels=self._panels_menu, on_capture=self.toggle_capture)
        self.conn_bar.pack(fill="x")
        self.conn_bar.set_connected(self.link.connected, self.link.port_name)
        self._refresh_status()

        self.dashboard = Dashboard(chrome, self, self._panels, layout, on_change=self._schedule_layout_save)

    _KEY_GLYPHS = {"space": "␣", "Up": "↑", "Down": "↓", "Left": "←", "Right": "→",
                   "bracketleft": "[", "bracketright": "]"}

    def _key_hint(self, cmd: str) -> str:
        """Буквенная клавиша имеет приоритет перед стрелкой."""
        keys = [k for k, c in self.keybinds.items() if c.strip().upper() == cmd]
        if not keys:
            return ""
        keys.sort(key=lambda k: (len(k) != 1, k))
        k = keys[0]
        return self._KEY_GLYPHS.get(k, k.upper() if len(k) == 1 else k)

    def _on_escape(self, _event=None):
        try:
            self.dashboard.drag.cancel()
        except Exception:
            pass
        self.estop()

    # меню «Панели»: показать/скрыть, раскладка по умолчанию
    def _panels_menu(self, widget):
        m = tk.Menu(widget, tearoff=False)
        for key, panel in self._panels.items():
            var = tk.BooleanVar(value=self.dashboard.is_shown(key))
            m.add_checkbutton(label=panel.title, variable=var,
                              command=lambda k=key, v=var: self.dashboard.show(k) if v.get() else self.dashboard.hide(k))
            setattr(m, f"_var_{key}", var)   # держим ссылку, иначе переменную соберёт GC
        m.add_separator()
        m.add_command(label="Раскладка по умолчанию", command=self._reset_layout)
        m.tk_popup(widget.winfo_rootx(), widget.winfo_rooty() + widget.winfo_height() + 2)

    def _reset_layout(self):
        for pane in self.dashboard.panes:
            if pane.popped:
                pane.close_popout()
        self.settings.layout = None
        self._build_chrome(None)
        self._schedule_layout_save()
        self.console_panel.write("Раскладка панелей — по умолчанию")

    # сохранение раскладки
    def _schedule_layout_save(self):
        # раскладка меняется пачками событий (тянут окно, двигают сплиттер): пишем
        # файл один раз, когда всё утихло
        if self._layout_save_after is not None:
            self.after_cancel(self._layout_save_after)
        self._layout_save_after = self.after(700, self._save_layout)

    def _save_layout(self):
        self._layout_save_after = None
        try:
            self.settings.layout = self.dashboard.export_layout()
            app_settings.save(self.settings)
        except Exception as exc:
            self.console_panel.write(f"Не удалось сохранить раскладку: {exc}")

    # параметры (⚙ в левом верхнем углу)
    def open_settings(self):
        self.settings.layout = self.dashboard.export_layout()  # новый профиль-копия получит текущую раскладку
        SettingsDialog(self, self.settings, self._on_settings_applied)

    def _on_settings_applied(self, new_settings: app_settings.Settings):
        old_active = self.settings.active
        live_layout = self.dashboard.export_layout()
        if old_active in new_settings.profiles:
            # раскладка, оставленная в прежнем профиле, сохраняется за ним
            new_settings.profiles[old_active].layout = live_layout
        profile_changed = new_settings.active != old_active

        self.settings = new_settings
        self.keybinds = dict(new_settings.keybinds)

        resolved = theme.effective_theme(new_settings.theme)
        if resolved != theme.CURRENT or profile_changed:
            # вынесенные окна не входят в пересобираемый chrome: закрываем их;
            # их положение уже есть в раскладке, и новая сетка вынесет их снова
            for pane in self.dashboard.panes:
                if pane.popped:
                    pane.close_popout()
            theme.set_palette(resolved)
            theme.apply_style(self)
            theme.set_titlebar_theme(self, resolved == "dark")
            self._build_chrome(new_settings.layout)

        try:
            app_settings.save(new_settings)
        except Exception as exc:
            self.console_panel.write(f"Не удалось сохранить settings.json: {exc}")
        suffix = f" · профиль «{new_settings.active}»" if profile_changed else ""
        self.console_panel.write("Параметры сохранены" + suffix)

    # режим захвата клавиатуры
    def toggle_capture(self):
        self.capturing = not self.capturing
        if self.capturing:
            self.bind_all("<KeyPress>", self._on_capture_key)
            self.bind_all("<KeyRelease>", self._on_capture_key_release)
            self.focus_set()   # убрать курсор из полей ввода, иначе клавиши уйдут туда
            self.console_panel.write("Режим захвата клавиатуры: ВКЛЮЧЁН — держите W A S D / стрелки")
            if not self.link.connected:
                self.console_panel.write("  (порт не подключён — команды езды никуда не уйдут)")
        else:
            self.unbind_all("<KeyPress>")
            self.unbind_all("<KeyRelease>")
            self.drive.release_all()
            self.console_panel.write("Режим захвата клавиатуры: выключен")
        self.control_panel.refresh_capture_state()
        self._refresh_status()

    def _on_capture_key(self, event):
        # не перехватываем клавиши, пока фокус в поле ввода (консоль и т.п.):
        # иначе станет невозможно печатать команды текстом
        try:
            focused = self.focus_get()
        except (KeyError, tk.TclError):
            focused = None
        if isinstance(focused, (tk.Entry, tk.Text)):
            if self._bind_for(event) and not getattr(self, "_focus_hint_shown", False):
                self._focus_hint_shown = True
                self.console_panel.write("Захват: курсор стоит в поле ввода — клавиши уходят туда. "
                                         "Кликните по пустому месту окна.")
            return

        cmd = self._bind_for(event)
        if not cmd:
            return

        if cmd.upper().startswith("DRIVE:"):          # езда: пока клавиша зажата
            self.drive.press(cmd.split(":", 1)[1].strip(), source="key:" + event.keysym)
            return
        if cmd.strip().upper() in ("STOP", "BRAKE", "BRAKE:ON"):
            self.drive.release_all()                  # иначе повтор D: тут же поедет снова

        now = time.time()
        if now - self._key_cooldown.get(event.keysym, 0) < KEY_REPEAT_COOLDOWN_S:
            return  # антидребезг: игнорируем автоповтор ОС при удержании клавиши
        self._key_cooldown[event.keysym] = now

        self.console_panel.write(f"KEYBIND {event.keysym} -> {cmd}")
        self.send_command(cmd)

    def _on_any_click(self, event):
        w = event.widget
        if isinstance(w, str) or w is None:
            return
        try:
            if not isinstance(w, (tk.Entry, tk.Text, tk.Spinbox)) and w.winfo_toplevel() is self:
                self.focus_set()
        except (KeyError, tk.TclError):
            pass

    def _bind_for(self, event) -> str | None:
        for name in key_names(event):
            cmd = self.keybinds.get(name)
            if cmd:
                return cmd
        return None

    def _on_capture_key_release(self, event):
        cmd = self._bind_for(event)
        if cmd and cmd.upper().startswith("DRIVE:"):
            self.drive.release(cmd.split(":", 1)[1].strip(), source="key:" + event.keysym)

    def _on_focus_out(self, _event):
        # окно программы потеряло фокус (Alt+Tab): отпущенную "там" клавишу мы не
        # увидим, поэтому останавливаемся сами
        def check():
            try:
                focused = self.focus_get()
            except (KeyError, tk.TclError):
                focused = None
            if focused is None:
                self.drive.release_all()
        self.after(60, check)

    # езда (D:<лев>:<прав>)
    def _send_drive(self, cmd: str) -> bool:
        if self._platform_status == STATUS_ESTOP or not self.link.connected:
            return False
        try:
            self.link.send_command(cmd)
        except Exception as exc:
            self.console_panel.write(f"Ошибка отправки: {exc}")
            return False
        self.motors_panel.apply_command(cmd)
        return True

    def _on_drive_change(self, left: int, right: int):
        self.console_panel.write(f">> D:{left}:{right}" + ("  (стоп)" if left == right == 0 else ""))

    # подключение
    def _connect(self, port, baud, quiet: bool = False) -> bool:
        try:
            self.link.connect(port, baud)
        except Exception as exc:
            if not quiet:
                messagebox.showerror(APP_TITLE, f"Не удалось открыть порт {port}:\n{exc}")
            return False
        self._cancel_reconnect()
        self.conn_bar.set_connected(True, port)
        # порт открылся, но пока не пришло ни строчки: считаем это "нет ответа",
        # а не полноценным "в норме"; note_usb_activity() переведёт в зелёный
        # сразу как только реально появятся данные (см. _handle_event)
        self.modules_panel.set_usb_connected(True)
        self.console_panel.write(f"Подключено к {port} @ {baud}")
        return True

    def _cancel_reconnect(self):
        self._reconnect_port = None
        if self._reconnect_after is not None:
            self.after_cancel(self._reconnect_after)
            self._reconnect_after = None

    def _start_reconnect(self, port: str, baud: int):
        self._reconnect_port = port
        self.conn_bar.set_reconnecting(port)

        def attempt():
            self._reconnect_after = None
            if self._reconnect_port != port or self.link.connected:
                return
            if port in serial_link.list_ports() and self._connect(port, baud, quiet=True):
                self.console_panel.write(f"Порт {port} снова доступен — переподключено")
                return
            self._reconnect_after = self.after(RECONNECT_MS, attempt)

        self._reconnect_after = self.after(RECONNECT_MS, attempt)

    def _disconnect(self):
        self._cancel_reconnect()
        self.drive.release_all()
        self.link.disconnect()
        self.conn_bar.set_connected(False)
        self.modules_panel.set_usb_connected(False)
        self.console_panel.write("Отключено")

    def _on_close(self):
        self._cancel_reconnect()
        if self._layout_save_after is not None:
            self.after_cancel(self._layout_save_after)
        self._save_layout()  # раскладка (и вынесенные окна) переживает перезапуск
        self.link.disconnect()
        self.destroy()

    # отправка команд (консоль + панель управления используют её же)
    def _local_command(self, text: str) -> bool:
        """Возвращает True, если команду обработал сам пульт."""
        t = text.strip().upper()
        if t == "ESTOP":
            self.estop()
            return True
        if t.startswith("SPEED:"):
            arg = t[6:].strip()
            try:
                value = int(arg)
            except ValueError:
                self.console_panel.write(f"Неверная скорость: {text}")
                return True
            new = self.control_panel.speed + value if arg[:1] in "+-" else value
            self.control_panel.set_speed(new)
            self.console_panel.write(f"Скорость: {self.control_panel.speed} %")
            return True
        return False

    def estop(self):
        """Сбрасывает ввод и отправляет ESTOP с приоритетом над движением."""
        self.drive.release_all()
        self.motors_panel.apply_command("ESTOP")
        if not self.link.connected:
            self.console_panel.write("АВАРИЙНЫЙ СТОП: порт не подключён — команда не ушла!")
            return
        try:
            self.link.send_command("ESTOP")
        except Exception as exc:
            self.console_panel.write(f"АВАРИЙНЫЙ СТОП НЕ ОТПРАВЛЕН: {exc}")
            return
        self.console_panel.write(">> ESTOP — тормоз. Отпустите клавиши и введите ESTOP:RESET в журнале")

    def send_command(self, text: str):
        if text.strip().upper() == "ESTOP:RESET" and self.drive.active:
            self.console_panel.write("Перед сбросом ESTOP отпустите кнопки движения")
            return
        if self._local_command(text):
            return
        if self._platform_status == STATUS_ESTOP and text.strip().upper() != "ESTOP:RESET":
            self.console_panel.write("ESTOP активен. Команда не отправлена")
            return
        if not self.link.connected:
            messagebox.showwarning(APP_TITLE, "Сначала подключитесь к USB-модулю")
            return
        try:
            self.link.send_command(text)
        except Exception as exc:
            self.console_panel.write(f"Ошибка отправки: {exc}")
            return
        self.console_panel.write(f">> {text}")
        self.motors_panel.apply_command(text)  # визуализация моторов: по реально ушедшим командам

    def _link_tick(self):
        try:
            self._refresh_status()
        finally:
            self.after(LINK_TICK_MS, self._link_tick)

    def _refresh_status(self):
        if getattr(self, "conn_bar", None) is not None:
            self.conn_bar.update_status(status_values(self))

    # обработка входящих событий
    def _poll_events(self):
        while True:
            try:
                event = self.link.events.get_nowait()
            except Exception:
                break
            self._handle_event(event)
        self.after(POLL_MS, self._poll_events)

    def _handle_event(self, event: dict):
        ts = event.get("_ts", time.time())
        etype = event.get("type")

        # любая строка, реально пришедшая по UART (кроме ERROR), значит USB-модуль
        # жив и отвечает: независимо от того, дошла ли радиокоманда до платформы
        if etype in ("TLM", "SENT", "LOST", "INFO", "RAW", "LINK"):
            self.modules_panel.note_usb_activity()

        if etype == "TLM":
            tlm: Telemetry = event["telemetry"]
            if tlm.status != self._platform_status:
                if tlm.status == STATUS_ESTOP:
                    self.console_panel.write("Платформа: ESTOP — езда заблокирована")
                elif self._platform_status == STATUS_ESTOP:
                    self.drive.release_all()
                    self.console_panel.write("Платформа: ESTOP снят")
                elif tlm.status == STATUS_WARNING:
                    self.console_panel.write("Платформа: сработал FAILSAFE (пропала связь) — моторы остановлены")
            self._platform_status = tlm.status
            self.map_panel.update_telemetry(tlm)
            self.battery_panel.update_telemetry(tlm)
            self.modules_panel.update_telemetry(tlm, ts)
            if tlm.motors:
                self.motors_panel.update_feedback(tlm.motors, ts)
            if tlm.sensor_packet:  # ответ с датчиками: углы и курс, в авиагоризонт
                self.gyro_panel.set_attitude(tlm.pitch, tlm.roll, tlm.heading)
            self.stats_panel.record_tlm(tlm, ts)
            if tlm.ack not in ("PONG", "DRIVE"):  # heartbeat и повторы езды не засоряют консоль
                parts = [f"TLM seq={tlm.seq} ack={tlm.ack} status={tlm.status_name}"]
                if tlm.motors:
                    parts.append(" ".join(f"{k}={v}" for k, v in tlm.motors.items()))
                if tlm.battery_mv is not None:
                    parts.append(f"batt={tlm.battery_mv}mV")
                if tlm.lat is not None and tlm.lon is not None:
                    parts.append(f"lat={tlm.lat:.6f} lon={tlm.lon:.6f}")
                self.console_panel.write(" ".join(parts))

        elif etype == "SENT":
            self.stats_panel.record_sent(event.get("seq"), ts)
            cmd = event.get("cmd") or ""
            if cmd != "PING" and not cmd.startswith("D:"):
                self.console_panel.write(f"SENT seq={event.get('seq')} cmd={event.get('cmd')}")

        elif etype == "LOST":
            self.stats_panel.record_lost(event.get("seq"), ts)
            self.console_panel.write(f"LOST seq={event.get('seq')} (нет ответа платформы)")

        elif etype == "LINK":
            self.stats_panel.record_link(event)

        elif etype == "INFO":
            text = event.get("text") or ""
            if text.startswith("RETRY"):
                self.stats_panel.record_retry()
            self.console_panel.write(f"INFO: {text}")

        elif etype == "ERROR":
            port, baud = self.link.port_name, self.link.baud
            self.drive.release_all()
            self.link.disconnect()
            self.console_panel.write(f"ОШИБКА ПОРТА: {event.get('text')} — пробую переподключиться")
            self.conn_bar.set_connected(False)
            self.modules_panel.set_usb_connected(False)
            if port:
                self._start_reconnect(port, baud)

        elif etype == "RAW":
            self.console_panel.write(event.get("text", ""))


def status_values(app: "MainWindow") -> dict:
    """Плитки полосы приборов: key -> (значение, уточнение, уровень, мигать)."""
    out = {}
    connected = app.link.connected
    last = app.stats_panel.last_tlm_ts
    age = None if last is None else time.time() - last
    link_up = connected and age is not None and age <= LINK_TIMEOUT_S

    # связь с платформой
    if not connected:
        out["link"] = ("—", "порт закрыт", "off", False)
    elif age is None:
        out["link"] = ("Ждём", "ответа", "warn", False)
    elif not link_up:
        out["link"] = ("Нет", f"{age:.0f} с", "crit", True)
    else:
        rtt = app.stats_panel.last_rtt
        q = app.stats_panel.values.get("quality", "")
        out["link"] = (f"{rtt:.0f} мс" if rtt is not None else "Есть", q if q != "—" else "", "ok", False)

    # состояние платформы
    st = app._platform_status
    if not link_up:
        out["platform"] = ("—", "", "off", False)
    elif st == STATUS_ESTOP:
        out["platform"] = ("ESTOP", "ESTOP:RESET", "crit", False)
    elif st == STATUS_WARNING:
        out["platform"] = ("Failsafe", "был", "warn", False)
    else:
        out["platform"] = ("Готова", "", "ok", False)

    # батарея
    mv = app.battery_panel.mv
    if mv is None:
        out["battery"] = ("—", "нет датчика" if link_up else "", "off", False)
    else:
        pct = app.battery_panel.pct
        level = "crit" if pct < 15 else "warn" if pct < 30 else "ok"
        if link_up:
            out["battery"] = (f"{mv / 1000:.1f} В", f"{pct:.0f} %", level, False)
        else:   # последнее известное значение: серым, с пометкой
            out["battery"] = (f"{mv / 1000:.1f} В", "было", "off", False)

    # GPS: расстояние до старта
    mp, mods = app.map_panel, app.modules_panel
    d = mp.distance_home_m()
    sats = mods.gps_sats
    if d is not None and mods.gps_fix and not link_up:
        out["gps"] = (fmt_dist(d), "было", "off", False)
    elif d is not None and mods.gps_fix:
        out["gps"] = (fmt_dist(d), f"{sats} спутн." if sats is not None else "", "ok", False)
    elif sats is not None and link_up:
        out["gps"] = ("—", "нет фиксации", "warn", False)
    else:
        out["gps"] = ("—", "", "off", False)

    out["speed"] = (f"{app.control_panel.speed} %", "клавиши [ ]", "info", False)
    out["capture"] = (("Вкл", "WASD, стрелки", "ok", False) if app.capturing
                      else ("Выкл", "нажмите", "off", False))
    return out


def run():
    app = MainWindow()
    app.mainloop()
