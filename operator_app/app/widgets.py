"""Элементы управления на Canvas."""
from __future__ import annotations

import tkinter as tk

from . import theme


class StatusTile(tk.Canvas):
    HEIGHT = 56

    def __init__(self, master, label: str, width: int = 150, command=None, deskbg=None):
        super().__init__(master, width=width, height=self.HEIGHT, highlightthickness=0, bd=0,
                         bg=deskbg or theme.BG_APP)
        self.label = label
        self.value = "—"
        self.sub = ""
        self.level = "off"
        self._blink = False
        self._blink_on = True
        self._blink_after = None
        self.command = command
        if command:
            self.config(cursor="hand2")
            self.bind("<Button-1>", lambda e: command())
        self.bind("<Configure>", lambda e: self._redraw())

    def set(self, value: str, sub: str = "", level: str = "off", blink: bool = False):
        changed = (value, sub, level) != (self.value, self.sub, self.level)
        self.value, self.sub, self.level = value, sub, level
        if blink != self._blink:
            self._blink = blink
            self._blink_on = True
            if blink:
                self._blink_tick()
            elif self._blink_after is not None:
                self.after_cancel(self._blink_after)
                self._blink_after = None
            changed = True
        if changed:
            self._redraw()

    def _blink_tick(self):
        if not self._blink or not self.winfo_exists():
            self._blink_after = None
            return
        self._blink_on = not self._blink_on
        self._redraw()
        self._blink_after = self.after(500, self._blink_tick)

    def _redraw(self):
        if not self.winfo_exists():
            return
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        color = theme.level_color(self.level)
        crit = self.level == "crit"
        fill = theme.DANGER_MUTED if crit and self._blink_on else theme.BG_CARD
        self.create_polygon(theme.rounded_points(0, 0, w, h, 6), smooth=True, fill=fill,
                            outline=color if crit else theme.BORDER)
        self.create_rectangle(0, 8, 4, h - 8, fill=color, outline="")
        self.create_text(14, 7, text=self.label, anchor="nw", fill=theme.TEXT_MUTED,
                         font=theme.font(theme.FS_CAPTION))
        value_color = (color if self.level in ("warn", "crit")
                       else theme.TEXT_MUTED if self.level == "off" else theme.TEXT_PRIMARY)
        vid = self.create_text(14, h - 6, text=self.value, anchor="sw", fill=value_color,
                               font=theme.font(theme.FS_READOUT - 1, "bold"))
        if self.sub:
            x = self.bbox(vid)[2] + 8
            self.create_text(x, h - 9, text=self.sub, anchor="sw", fill=theme.TEXT_MUTED,
                             font=theme.font(theme.FS_CAPTION))
        if self.command:   # можно нажать: маленький знак в углу
            self.create_text(w - 8, 8, text="⏵", anchor="ne", fill=theme.TEXT_FAINT,
                             font=theme.font(theme.FS_CAPTION))


class SegmentSlider(tk.Canvas):
    """Регулятор от 0 до 100 с шагом step."""

    def __init__(self, master, value: int = 50, step: int = 5, height: int = 30, command=None, deskbg=None):
        super().__init__(master, height=height, highlightthickness=0, bd=0, bg=deskbg or theme.BG_CARD,
                         cursor="hand2", takefocus=False)
        self.step = step
        self.value = value
        self.command = command
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<Button-1>", self._on_mouse)
        self.bind("<B1-Motion>", self._on_mouse)
        self.bind("<MouseWheel>", lambda e: self.set(self.value + (self.step if e.delta > 0 else -self.step), True))
        self.bind("<Button-4>", lambda e: self.set(self.value + self.step, True))
        self.bind("<Button-5>", lambda e: self.set(self.value - self.step, True))

    def set(self, value: int, notify: bool = False):
        value = max(0, min(100, int(round(value / self.step) * self.step)))
        if value == self.value:
            return
        self.value = value
        self._redraw()
        if notify and self.command:
            self.command(value)

    def _on_mouse(self, event):
        w = max(self.winfo_width(), 1)
        self.set(event.x / w * 100 + self.step / 2, True)

    def _redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        n = 100 // self.step
        if w < n * 3:
            return
        gap = 3
        seg = (w - gap * (n - 1)) / n
        filled = self.value // self.step
        for i in range(n):
            x0 = i * (seg + gap)
            color = theme.ACCENT if i < filled else theme.BG_RAISED
            self.create_polygon(theme.rounded_points(x0, 0, x0 + seg, h, 2), smooth=True, fill=color, outline="")


class DrivePad(tk.Canvas):
    """Кнопки движения и остановки с обработкой нажатия и отпускания."""
    CELLS = (
        (0, 0, "PIVOTL", "↺", "DRIVE:PIVOTL"), (0, 1, "FWD", "▲", "DRIVE:FWD"), (0, 2, "PIVOTR", "↻", "DRIVE:PIVOTR"),
        (1, 0, "LEFT", "◀", "DRIVE:LEFT"), (1, 1, "STOP", "■", "STOP"), (1, 2, "RIGHT", "▶", "DRIVE:RIGHT"),
        (2, 1, "BACK", "▼", "DRIVE:BACK"),
    )

    def __init__(self, master, on_press, on_release, on_stop, get_held, key_hint=None, size=132, deskbg=None):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0,
                         bg=deskbg or theme.BG_CARD, cursor="hand2")
        self._on_press, self._on_release, self._on_stop = on_press, on_release, on_stop
        self._get_held = get_held
        self._key_hint = key_hint or (lambda cmd: "")
        self._mouse = None          # направление, которое держит мышь
        self._hover = None
        self._held_was = None
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._leave)
        self._tick()

    def _cell_at(self, x, y):
        w, h = self.winfo_width(), self.winfo_height()
        s = min(w, h) / 3
        col, row = int(x // s), int(y // s)
        for r, c, name, _g, _cmd in self.CELLS:
            if (r, c) == (row, col):
                return name
        return None

    def _press(self, e):
        name = self._cell_at(e.x, e.y)
        if name == "STOP":
            self._on_stop()
        elif name:
            self._mouse = name
            self._on_press(name)
        self._redraw()

    def _release(self, _e=None):
        if self._mouse:
            self._on_release(self._mouse)
            self._mouse = None
            self._redraw()

    def _motion(self, e):
        name = self._cell_at(e.x, e.y)
        if self._mouse and name != self._mouse:   # увёл курсор с кнопки: отпустить
            self._release()
        if name != self._hover:
            self._hover = name
            self._redraw()

    def _leave(self, _e):
        self._release()
        self._hover = None
        self._redraw()

    def _tick(self):
        if not self.winfo_exists():
            return
        held = frozenset(self._get_held())
        if held != self._held_was:
            self._held_was = held
            self._redraw()
        self.after(60, self._tick)

    def _redraw(self):
        if not self.winfo_exists():
            return
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        s = min(w, h) / 3
        if s < 16:
            return
        gap = max(3, s * 0.07)
        held = self._held_was or frozenset()
        for r, c, name, glyph, cmd in self.CELLS:
            x0, y0 = c * s + gap / 2, r * s + gap / 2
            x1, y1 = x0 + s - gap, y0 + s - gap
            active = name in held or name == self._mouse
            stop = name == "STOP"
            if active:
                fill, fg = theme.ACCENT, theme.ACCENT_TEXT
            elif stop:
                fill = theme.DANGER if self._hover == name else theme.DANGER_MUTED
                fg = "#ffffff" if self._hover == name else theme.DANGER
            else:
                fill = theme.BORDER_STRONG if self._hover == name else theme.BG_RAISED
                fg = theme.TEXT_PRIMARY
            self.create_polygon(theme.rounded_points(x0, y0, x1, y1, max(4, s * 0.14)), smooth=True,
                                fill=fill, outline="")
            self.create_text((x0 + x1) / 2, (y0 + y1) / 2 - (2 if s > 36 else 0), text=glyph, fill=fg,
                             font=theme.font(max(11, int(s * 0.3)), "bold"))
            hint = self._key_hint(cmd)
            if hint and s >= 34:
                self.create_text(x1 - 4, y1 - 2, text=hint, anchor="se",
                                 fill=fg if active else theme.TEXT_FAINT, font=theme.font(theme.FS_CAPTION - 1))


class Toggle(tk.Canvas):
    """Переключатель с подписью."""

    def __init__(self, master, label: str, get_state, command, sub_on: str = "", sub_off: str = "",
                 height: int = 44, deskbg=None):
        super().__init__(master, height=height, highlightthickness=0, bd=0, bg=deskbg or theme.BG_CARD,
                         cursor="hand2")
        self.label, self.sub_on, self.sub_off = label, sub_on, sub_off
        self._get_state = get_state
        self._hover = False
        self.bind("<Button-1>", lambda e: (command(), self._redraw()))
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Configure>", lambda e: self._redraw())

    def _set_hover(self, on):
        self._hover = on
        self._redraw()

    def refresh(self):
        self._redraw()

    def _redraw(self):
        if not self.winfo_exists():
            return
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 60:
            return
        on = bool(self._get_state())
        self.create_polygon(theme.rounded_points(1, 1, w - 1, h - 1, 6), smooth=True,
                            fill=theme.BG_RAISED if self._hover else theme.BG_FIELD,
                            outline=theme.OK if on else theme.BORDER)
        tw, th = 38, 20
        tx, ty = w - tw - 10, (h - th) / 2
        self.create_polygon(theme.rounded_points(tx, ty, tx + tw, ty + th, th / 2), smooth=True,
                            fill=theme.OK if on else theme.BORDER_STRONG, outline="")
        kx = tx + tw - th / 2 if on else tx + th / 2
        self.create_oval(kx - th / 2 + 3, ty + 3, kx + th / 2 - 3, ty + th - 3, fill="#ffffff", outline="")
        lid = self.create_text(10, h / 2, text=self.label, anchor="w", fill=theme.TEXT_PRIMARY,
                               font=theme.font(theme.FS_BODY, "bold"))
        sid = self.create_text(tx - 8, h / 2, text=self.sub_on if on else self.sub_off, anchor="e",
                               fill=theme.OK if on else theme.TEXT_MUTED, font=theme.font(theme.FS_CAPTION, "bold"))
        if self.bbox(lid)[2] + 6 > self.bbox(sid)[0]:   # тесно: состояние видно по цвету переключателя
            self.delete(sid)
