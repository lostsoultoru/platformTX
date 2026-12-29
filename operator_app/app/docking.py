"""Расположение панелей в дереве tk.PanedWindow.

При выносе панели в отдельное окно её контроллер сохраняет состояние.
В профиле хранятся доли разделителей и положение отдельных окон."""
from __future__ import annotations

import re
import sys
import tkinter as tk

from . import theme

APP_TITLE = "Пульт управления платформой"

# Минимальные размеры панелей (px) по оси их группы: ниже этого содержимое не помещается
MIN_SIZES = {
    "camera": 200, "console": 150, "modules": 150, "map": 160, "battery": 70,
    "stats": 170, "control": 230, "motors": 170, "gyro": 150,
}

LAYOUT_VERSION = 4   # сохранённая раскладка старше: заменяется новой по умолчанию

# Раскладка по умолчанию: под ноутбук 1366x768 и больше. Главное: камера (видео),
# справа карта (спутник / схема) с расстоянием до старта; внизу управление, моторы,
# журнал. Камеру и карту можно поменять местами перетаскиванием заголовка.
# Батарея по умолчанию скрыта: напряжение и заряд, в полосе приборов сверху.
DEFAULT_LAYOUT = {
    "v": LAYOUT_VERSION,
    "orient": "h", "sizes": [0.66, 0.34], "items": [
        {"orient": "v", "sizes": [0.64, 0.36], "items": [
            "camera",
            {"orient": "h", "sizes": [0.40, 0.26, 0.34], "items": ["control", "motors", "console"]},
        ]},
        {"orient": "v", "sizes": [0.50, 0.27, 0.23], "items": [
            "map",
            {"orient": "h", "sizes": [0.5, 0.5], "items": ["gyro", "modules"]},
            {"orient": "v", "sizes": [0.7, 0.3], "items": ["stats", "battery"]},
        ]},
    ],
    "hidden": ["battery"],
}

DRAG_THRESHOLD = 6   # px: меньше этого считаем кликом, а не перетаскиванием
EDGE_ZONE = 0.28     # доля ширины/высоты панели у края = зона "встать рядом"

_SIDE_HINTS = {
    "left": "◧  Встать слева", "right": "◨  Встать справа",
    "top": "⬒  Встать сверху", "bottom": "⬓  Встать снизу",
}


def _make_overlay_window(master, alpha: float) -> tk.Toplevel:
    """Окно-подсказка без рамки поверх всего, не перехватывающее мышь."""
    top = tk.Toplevel(master)
    top.overrideredirect(True)
    top.geometry("1x1+-200+-200")  # реальное окно Windows создаётся при показе: показываем за экраном
    top.attributes("-topmost", True)
    try:
        top.attributes("-alpha", alpha)
    except tk.TclError:
        pass
    try:
        top.attributes("-disabled", True)
    except tk.TclError:
        pass
    if sys.platform == "win32":
        # WS_EX_TRANSPARENT: клики и движение мыши проходят сквозь окно
        try:
            import ctypes
            top.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(top.winfo_id())
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
            ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20)
        except Exception:
            pass
    top.withdraw()
    return top


def _tooltip(widget: tk.Widget, text: str):
    """Подсказка при наведении (через 600 мс)."""
    state = {"after": None, "win": None}

    def show():
        state["after"] = None
        try:
            x = widget.winfo_rootx() + widget.winfo_width() // 2
            y = widget.winfo_rooty() + widget.winfo_height() + 6
        except tk.TclError:
            return
        win = tk.Toplevel(widget)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        tk.Label(win, text=text, bg=theme.BG_RAISED, fg=theme.TEXT_PRIMARY, font=theme.font(theme.FS_CAPTION),
                 padx=8, pady=4, bd=1, relief="solid").pack()
        win.update_idletasks()
        win.geometry(f"+{x - win.winfo_width() // 2}+{y}")
        state["win"] = win

    def enter(_e):
        state["after"] = widget.after(600, show)

    def leave(_e):
        if state["after"] is not None:
            widget.after_cancel(state["after"])
            state["after"] = None
        if state["win"] is not None:
            state["win"].destroy()
            state["win"] = None

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", leave, add="+")
    widget.bind("<Button-1>", leave, add="+")


# Узлы дерева
class PaneGroup:
    def __init__(self, master, orient: str, parent: "PaneGroup | None" = None):
        # opaqueresize=False: при перетаскивании сплиттера рисуется лёгкая линия,
        # содержимое пересчитывается один раз на отпускании: без лагов
        self.pw = tk.PanedWindow(master, orient=orient, bg=theme.BG_APP, bd=0,
                                  sashwidth=4, sashpad=0, sashrelief="flat", showhandle=False,
                                  opaqueresize=False, sashcursor="sb_h_double_arrow"
                                  if orient == "horizontal" else "sb_v_double_arrow")
        self.orient = orient
        self.parent = parent
        self.children: list = []
        self.pending = None      # (w, h), которые надо выставить при следующей перекладке
        self.fractions = None    # доли детей для начальной расстановки сплиттеров

    def widget(self):
        return self.pw

    def is_visible(self) -> bool:
        return any(c.is_visible() for c in self.children)

    def min_size(self) -> int:
        return 100


class DockPane:
    def __init__(self, dashboard: "Dashboard", panel, min_size=90):
        self.dashboard = dashboard
        self.panel = panel
        self._min = min_size
        self.parent: PaneGroup | None = None
        self.popped = False
        self.hidden = False
        self.frame: tk.Frame | None = None
        self.toplevel: tk.Toplevel | None = None
        self.pending = None
        self._card: theme.RoundedFrame | None = None

    def widget(self):
        return self.frame

    def is_visible(self) -> bool:
        return not self.popped and not self.hidden

    def min_size(self) -> int:
        return self._min

    # место в дереве
    def attach(self, group: PaneGroup, index: int | None = None):
        self.parent = group
        if index is None:
            group.children.append(self)
        else:
            group.children.insert(index, self)

    def detach(self):
        if self.parent is not None and self in self.parent.children:
            self.parent.children.remove(self)
        self.parent = None
        self._destroy_frame()

    def _destroy_frame(self):
        if self.frame is not None:
            self.frame.destroy()
            self.frame = None
            self._card = None

    def ensure_frame(self):
        # родитель фрейма: строго PanedWindow своей группы: PanedWindow.add()
        # принимает и "чужих" детей, но тогда они не уничтожаются вместе с группой
        if self.is_visible() and self.frame is None and self.parent is not None:
            self.frame = tk.Frame(self.parent.pw, bg=theme.BG_APP, highlightthickness=0)
            self._build_chrome(self.frame, docked=True)

    # оформление карточки
    def _build_chrome(self, host: tk.Widget, docked: bool):
        card = theme.RoundedFrame(host, radius=6, fill=theme.BG_CARD, outline=theme.BORDER,
                                  deskbg=theme.BG_APP, pad=3)
        card.pack(fill="both", expand=True, padx=3, pady=3)
        body = card.inner
        if docked:
            self._card = card

        header = tk.Frame(body, bg=theme.BG_CARD, height=30)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)
        title = tk.Label(header, text=self.panel.title, bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                         font=theme.font(theme.FS_TITLE, "bold"))
        title.pack(side="left", padx=(9, 6))

        def small_btn(char, cmd, hover, tip):
            b = theme.RoundButton(header, char, command=cmd, width=24, height=22, radius=5,
                                  bg=theme.BG_CARD, hover=hover, fg=theme.TEXT_FAINT,
                                  deskbg=theme.BG_CARD, font=theme.font(theme.FS_CAPTION, "bold"))
            b.pack(side="right", padx=(0, 4))
            _tooltip(b, tip)
            return b

        if docked:
            small_btn("✕", lambda: self.dashboard.hide(self.panel.key), theme.BG_RAISED,
                      "Скрыть панель (вернуть — меню «Панели»)")
            small_btn("⧉", self.pop_out, theme.BG_RAISED, "Вынести в отдельное окно")
        else:
            small_btn("↩", self.dock_back, theme.BG_RAISED, "Вернуть в окно программы")
        actions = getattr(self.panel, "header_actions", None)
        if actions:   # кнопки самой панели (например, «Сброс старта» у карты)
            actions(header)

        tk.Frame(body, bg=theme.BORDER, height=1).pack(fill="x", side="top")
        content = tk.Frame(body, bg=theme.BG_CARD)
        content.pack(fill="both", expand=True)
        self.panel.build(content)

        drag = self.dashboard.drag
        for w in (header, title):
            w.config(cursor="fleur")
            w.bind("<ButtonPress-1>", lambda e, p=self: drag.press(p, e))
            w.bind("<B1-Motion>", drag.motion)
            w.bind("<ButtonRelease-1>", drag.release)
            w.bind("<Enter>", lambda e: title.config(fg=theme.TEXT_PRIMARY), add="+")
            w.bind("<Leave>", lambda e: title.config(fg=theme.TEXT_MUTED), add="+")

    # вынос в окно / возврат
    def pop_out(self, x: int | None = None, y: int | None = None, geometry: str | None = None):
        if self.popped:
            return
        self.popped = True
        self._destroy_frame()
        self.dashboard.relayout()

        w, h = self.panel.default_popout_size
        top = tk.Toplevel(self.dashboard.root)
        top.title(f"{self.panel.title} — {APP_TITLE}")
        top.configure(bg=theme.BG_APP)
        if geometry:
            top.geometry(geometry)
        else:
            top.geometry(f"{w}x{h}" + (f"+{x}+{y}" if x is not None and y is not None else ""))
        # перемещение/ресайз вынесенного окна: тоже часть раскладки
        top.bind("<Configure>", lambda e: self.dashboard.changed() if e.widget is top else None)
        top.minsize(220, 160)
        top.protocol("WM_DELETE_WINDOW", self.dock_back)
        theme.set_titlebar_theme(top, theme.CURRENT == "dark")
        self._build_chrome(top, docked=False)
        self.toplevel = top
        self.dashboard.changed()

    def close_popout(self):
        """Закрыть окно, не возвращая панель в сетку: место задаст вызывающий."""
        if self.toplevel is not None:
            self.toplevel.destroy()
            self.toplevel = None
        self.popped = False

    def dock_back(self):
        if not self.popped:
            return
        self.close_popout()
        self.dashboard.relayout()
        self.dashboard.changed()


# Drag & drop
class DragController:
    def __init__(self, dashboard: "Dashboard"):
        self.d = dashboard
        self.source: DockPane | None = None
        self.active = False
        self._press_xy = (0, 0)
        self._win_offset = (0, 0)
        self._drop = None
        self._ghost: tk.Toplevel | None = None
        self._preview: tk.Toplevel | None = None
        self._preview_label: tk.Label | None = None
        self._ghost_hint: tk.Label | None = None
        self._slot: tk.Canvas | None = None

    # события
    def press(self, pane: DockPane, event):
        self.source = pane
        self.active = False
        self._drop = None
        self._press_xy = (event.x_root, event.y_root)
        if pane.popped and pane.toplevel is not None:
            gx, gy = self._toplevel_pos(pane.toplevel)
            self._win_offset = (event.x_root - gx, event.y_root - gy)

    def motion(self, event):
        if self.source is None:
            return
        x, y = event.x_root, event.y_root
        if not self.active:
            px, py = self._press_xy
            if abs(x - px) + abs(y - py) < DRAG_THRESHOLD:
                return
            self._begin()
        self._update(x, y)

    def release(self, event):
        if self.source is None:
            return
        drop = None
        if self.active:
            self._update(event.x_root, event.y_root)
            drop = self._drop
        source = self.source
        self._cleanup()
        if drop is not None:
            self._commit(source, drop, event.x_root, event.y_root)

    def cancel(self, _event=None):
        if self.source is not None:
            self._cleanup()

    # визуал
    def _begin(self):
        self.active = True
        src = self.source
        root = self.d.root

        if src.popped and src.toplevel is not None:
            try:
                src.toplevel.attributes("-alpha", 0.82)
            except tk.TclError:
                pass
        else:
            self._dim_source(src)
            self._ghost = self._make_ghost(src)

        self._preview = _make_overlay_window(root, 0.32)
        self._preview.configure(bg=theme.ACCENT)
        self._preview_label = tk.Label(self._preview, text="", bg=theme.ACCENT, fg=theme.ACCENT_TEXT,
                                       font=theme.font(11, "bold"))
        self._preview_label.place(relx=0.5, rely=0.5, anchor="center")

    def _make_ghost(self, src: DockPane) -> tk.Toplevel:
        g = _make_overlay_window(self.d.root, 0.94)
        g.configure(bg=theme.ACCENT)
        body = tk.Frame(g, bg=theme.BG_CARD_HEAD)
        body.pack(padx=(4, 1), pady=1)  # слева акцентная полоса, по краям тонкая рамка
        tk.Label(body, text=src.panel.title, bg=theme.BG_CARD_HEAD, fg=theme.TEXT_PRIMARY,
                 font=theme.font(theme.FS_BODY, "bold")).pack(anchor="w", padx=(12, 18), pady=(8, 0))
        self._ghost_hint = tk.Label(body, text=self._IDLE_HINT, bg=theme.BG_CARD_HEAD, fg=theme.TEXT_MUTED,
                                    font=theme.font(theme.FS_CAPTION))
        self._ghost_hint.pack(anchor="w", padx=(12, 18), pady=(1, 8))
        g.geometry("")  # снять технический размер 1x1: окно подстроится под содержимое
        g.deiconify()
        return g

    _IDLE_HINT = "Центр панели — поменять местами, край — встать рядом, вне окна — отдельное окно"

    def _dim_source(self, src: DockPane):
        """На месте поднятой панели: пустой слот с пунктирной рамкой."""
        card = src._card
        if card is None:
            return
        card.fill = theme.BORDER
        card._redraw()
        slot = tk.Canvas(card.inner, bg=theme.BORDER, highlightthickness=0, bd=0)
        slot.place(x=0, y=0, relwidth=1, relheight=1)

        def draw(_e=None):
            slot.delete("all")
            w, h = slot.winfo_width(), slot.winfo_height()
            if w < 20 or h < 20:
                return
            slot.create_polygon(theme.rounded_points(6, 6, w - 6, h - 6, 10), smooth=True,
                                fill="", outline=theme.TEXT_MUTED, dash=(5, 4), width=2)
            slot.create_text(w / 2, h / 2, text="перемещается…", fill=theme.TEXT_MUTED,
                             font=theme.font(theme.FS_BODY))

        slot.bind("<Configure>", draw)
        draw()
        self._slot = slot

    def _update(self, x, y):
        src = self.source
        self._drop = self._hit(x, y)
        self._show_preview(self._drop, x, y)
        # перемещать окна: строго ПОСЛЕ lift() в _show_preview: в Tk на Windows
        # lift() у окна с только что заданной геометрией возвращает ему старую
        # позицию, и призрак "прилипал" к точке старта
        if self._ghost is not None:
            self._ghost.geometry(f"+{x + 18}+{y + 16}")
        if src.popped and src.toplevel is not None:
            ox, oy = self._win_offset
            src.toplevel.geometry(f"+{x - ox}+{y - oy}")

    def _show_preview(self, drop, x, y):
        pv = self._preview
        if pv is None:
            return
        hint = getattr(self, "_ghost_hint", None)
        if drop is None:
            pv.withdraw()
            if hint is not None:
                hint.config(text=self._IDLE_HINT, fg=theme.TEXT_MUTED)
            return
        kind, target, side = drop
        if kind == "float":
            w, h = self.source.panel.default_popout_size
            rect = (x - w // 2, y - 14, w, h)
            text = "⧉  Отдельное окно"
        else:
            rx, ry, rw, rh = self._rect(target)
            if kind == "swap":
                rect = (rx + 4, ry + 4, rw - 8, rh - 8)
                text = "⇄  Поменять местами"
            else:
                half_w, half_h = rw // 2, rh // 2
                rect = {
                    "left": (rx + 4, ry + 4, half_w - 6, rh - 8),
                    "right": (rx + half_w + 2, ry + 4, half_w - 6, rh - 8),
                    "top": (rx + 4, ry + 4, rw - 8, half_h - 6),
                    "bottom": (rx + 4, ry + half_h + 2, rw - 8, half_h - 6),
                }[side]
                text = _SIDE_HINTS[side]
        px, py, pw, ph = rect
        pv.geometry(f"{max(pw, 20)}x{max(ph, 20)}+{px}+{py}")
        if hint is not None:
            # с призраком подсказка: в нём (непрозрачный, читается); на превью только цвет
            where = "" if target is None else f"  «{target.panel.title}»"
            hint.config(text=text + where, fg=theme.ACCENT)
        elif self._preview_label is not None:
            self._preview_label.config(text=text)
        pv.deiconify()
        pv.lift()
        if self._ghost is not None:
            self._ghost.lift()

    def _cleanup(self):
        src = self.source
        for win in (self._ghost, self._preview):
            if win is not None:
                try:
                    win.destroy()
                except tk.TclError:
                    pass
        self._ghost = self._preview = self._preview_label = self._ghost_hint = None
        if self._slot is not None:
            try:
                self._slot.destroy()
            except tk.TclError:
                pass
            self._slot = None
        if src is not None:
            if src._card is not None:
                src._card.fill = theme.BG_CARD
                src._card._redraw()
            if src.popped and src.toplevel is not None:
                try:
                    src.toplevel.attributes("-alpha", 1.0)
                except tk.TclError:
                    pass
        self.source = None
        self.active = False
        self._drop = None

    # геометрия
    @staticmethod
    def _rect(pane: DockPane):
        f = pane.frame
        return f.winfo_rootx(), f.winfo_rooty(), f.winfo_width(), f.winfo_height()

    @staticmethod
    def _toplevel_pos(top: tk.Toplevel):
        # "WxH+X+Y": та же система координат, в которой окно потом двигаем
        m = re.match(r"\d+x\d+([+-]-?\d+)([+-]-?\d+)", top.geometry())
        if m:
            return int(m.group(1).replace("+-", "-")), int(m.group(2).replace("+-", "-"))
        return top.winfo_x(), top.winfo_y()

    def _hit(self, x, y):
        c = self.d.container
        cx, cy = c.winfo_rootx(), c.winfo_rooty()
        inside = cx <= x < cx + c.winfo_width() and cy <= y < cy + c.winfo_height()
        if not inside:
            # вынесенное окно за его пределами просто едет за курсором
            return None if self.source.popped else ("float", None, None)

        for pane in self.d.panes:
            if not pane.is_visible() or pane.frame is None:
                continue
            rx, ry, rw, rh = self._rect(pane)
            if not (rx <= x < rx + rw and ry <= y < ry + rh):
                continue
            if pane is self.source:
                return None
            fx, fy = (x - rx) / max(rw, 1), (y - ry) / max(rh, 1)
            edges = {"left": fx, "right": 1 - fx, "top": fy, "bottom": 1 - fy}
            side = min(edges, key=edges.get)
            if edges[side] < EDGE_ZONE:
                return ("insert", pane, side)
            return ("swap", pane, None)
        return None

    # применение
    def _commit(self, src: DockPane, drop, x, y):
        kind, target, side = drop
        if kind == "float":
            w, _h = src.panel.default_popout_size
            src.pop_out(x - w // 2, y - 14)
            return
        if src.popped:
            src.close_popout()
        if kind == "swap":
            self.d.swap(src, target)
        else:
            self.d.insert(src, target, side)


# Рабочая область целиком
class Dashboard:
    def __init__(self, master: tk.Widget, root: tk.Tk, panels: dict, layout: dict | None = None,
                 on_change=None):
        self.root = root
        self.panels = panels
        self._by_key: dict[str, DockPane] = {}
        self._on_change = None   # включается после начальной расстановки, см. ниже
        self.drag = DragController(self)

        self.container = tk.Frame(master, bg=theme.BG_APP)
        self.container.pack(fill="both", expand=True, padx=3, pady=(0, 3))
        if not layout or (layout.get("v") or 1) < LAYOUT_VERSION:
            layout = DEFAULT_LAYOUT   # старая раскладка не знает новых панелей и размеров

        try:
            self.root_group = self._build_group(layout or DEFAULT_LAYOUT, self.container, None)
        except Exception:
            # повреждённая сохранённая раскладка не должна мешать запуску
            for pane in self._by_key.values():
                pane._destroy_frame()
            self._by_key.clear()
            self.root_group = self._build_group(DEFAULT_LAYOUT, self.container, None)
            layout = None
        self.root_group.pw.pack(fill="both", expand=True)
        # панели, которых нет в сохранённой раскладке (например, добавлены позже): в конец
        for key, panel in panels.items():
            if key not in self._by_key:
                self._new_pane(key).attach(self.root_group)
        for key in (layout or {}).get("hidden") or []:
            if key in self._by_key:
                self._by_key[key].hidden = True

        self.relayout()
        # вынесенные в отдельные окна до перезапуска: снова выносим, туда же, где были
        for key, geometry in ((layout or {}).get("popped") or {}).items():
            pane = self._by_key.get(key)
            if pane is not None:
                pane.pop_out(geometry=geometry if isinstance(geometry, str) else None)

        def finish():
            self._apply_fractions(self.root_group)
            self._on_change = on_change

        root.after(80, finish)

    # скрыть / показать панель
    def is_shown(self, key: str) -> bool:
        pane = self._by_key.get(key)
        return pane is not None and not pane.hidden

    def hide(self, key: str):
        pane = self._by_key.get(key)
        if pane is None or pane.hidden:
            return
        snap = self.snapshot()
        if pane.popped:
            pane.close_popout()
        pane.hidden = True
        pane._destroy_frame()
        self.relayout(snap)
        self.changed()

    def show(self, key: str):
        pane = self._by_key.get(key)
        if pane is None or not pane.hidden:
            return
        pane.hidden = False
        self.relayout()
        self.changed()

    # уведомление об изменении раскладки (для автосохранения)
    def changed(self):
        if self._on_change is not None:
            self._on_change()

    def _watch(self, group: "PaneGroup"):
        # отпустили сплиттер: размеры панелей поменялись
        group.pw.bind("<ButtonRelease-1>", lambda e: self.changed(), add="+")

    # построение
    def _new_pane(self, key) -> DockPane:
        pane = DockPane(self, self.panels[key], MIN_SIZES.get(key, 90))
        self._by_key[key] = pane
        return pane

    def _build_group(self, spec: dict, master, parent) -> PaneGroup:
        g = PaneGroup(master, "horizontal" if spec.get("orient") == "h" else "vertical", parent)
        self._watch(g)
        sizes = spec.get("sizes") or []
        kept_fractions = []
        for i, item in enumerate(spec.get("items", [])):
            frac = sizes[i] if i < len(sizes) else None
            if isinstance(item, str):
                if item not in self.panels or item in self._by_key:
                    continue
                self._new_pane(item).attach(g)
            else:
                sub = self._build_group(item, g.pw, g)
                g.children.append(sub)
            kept_fractions.append(frac)
        g.fractions = kept_fractions if any(f for f in kept_fractions) else None
        return g

    @property
    def panes(self) -> list[DockPane]:
        return list(self._by_key.values())

    # Совместимость со старым кодом MainWindow, который обходил список панелей
    @property
    def _panes(self) -> list[DockPane]:
        return self.panes

    # перекладка
    def _iter_nodes(self, group=None):
        group = group or self.root_group
        for c in group.children:
            yield c
            if isinstance(c, PaneGroup):
                yield from self._iter_nodes(c)

    def snapshot(self) -> dict:
        # досчитать отложенную геометрию: иначе при двух перекладках подряд (например,
        # восстановление вынесенных окон сразу после сборки) свежие панели ещё не
        # размещены, их размер не попадает в снимок, и колонка схлопывается до минимума
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        snap = {}
        for node in self._iter_nodes():
            w = node.widget()
            if w is not None and w.winfo_exists() and w.winfo_ismapped():
                snap[node] = (w.winfo_width(), w.winfo_height())
        return snap

    def relayout(self, snap: dict | None = None):
        if snap is None:
            snap = self.snapshot()
        self._prune(self.root_group, snap)
        self._reflow(self.root_group, snap)
        for node in self._iter_nodes():
            node.pending = None

    def _prune(self, group: PaneGroup, snap: dict):
        for child in list(group.children):
            if not isinstance(child, PaneGroup):
                continue
            self._prune(child, snap)
            if not child.children:
                group.children.remove(child)
                child.pw.destroy()
            elif len(child.children) == 1 and isinstance(child.children[0], DockPane):
                # группа из одной панели не нужна: поднимаем панель на уровень выше
                pane = child.children[0]
                idx = group.children.index(child)
                pane.pending = pane.pending or child.pending or snap.get(child)
                pane.detach()
                group.children.remove(child)
                child.pw.destroy()
                pane.attach(group, idx)

    def _reflow(self, group: PaneGroup, snap: dict):
        for child in group.children:
            if isinstance(child, PaneGroup):
                child.parent = group
                self._reflow(child, snap)
            else:
                child.parent = group
                child.ensure_frame()

        for managed in group.pw.panes():
            try:
                group.pw.tk.call(group.pw._w, "forget", managed)
            except tk.TclError:
                pass

        axis = 0 if group.orient == "horizontal" else 1
        option = "width" if axis == 0 else "height"
        for child in group.children:
            if not child.is_visible():
                continue
            w = child.widget()
            if w is None:
                continue
            kw = {"minsize": child.min_size(), "stretch": "always"}
            size = child.pending or snap.get(child)
            if size and size[axis] > 1:
                kw[option] = int(size[axis])
            group.pw.add(w, **kw)

    def _apply_fractions(self, group: PaneGroup):
        """Расставить сплиттеры по долям (начальная раскладка / после смены темы)."""
        try:
            self.root.update_idletasks()
        except tk.TclError:
            return
        if group.fractions and len(group.fractions) == len(group.children):
            visible = [(c, f) for c, f in zip(group.children, group.fractions) if c.is_visible()]
            if len(visible) > 1:
                known = [f for _, f in visible if f]
                fill = (sum(known) / len(known)) if known else 1.0
                weights = [f if f else fill for _, f in visible]
                total_w = sum(weights)
                horizontal = group.orient == "horizontal"
                length = group.pw.winfo_width() if horizontal else group.pw.winfo_height()
                if length > 10:
                    acc = 0.0
                    for i, wgt in enumerate(weights[:-1]):
                        acc += wgt / total_w
                        pos = int(length * acc)
                        try:
                            if horizontal:
                                group.pw.sash_place(i, pos, 0)
                            else:
                                group.pw.sash_place(i, 0, pos)
                        except tk.TclError:
                            pass
        group.fractions = None
        for child in group.children:
            if isinstance(child, PaneGroup):
                self._apply_fractions(child)

    # операции drag & drop
    def swap(self, a: DockPane, b: DockPane):
        if a is b or a.parent is None or b.parent is None:
            return
        snap = self.snapshot()
        pa, pb = a.parent, b.parent
        ia, ib = pa.children.index(a), pb.children.index(b)
        a.pending, b.pending = snap.get(b), snap.get(a)
        if pa is pb:
            pa.children[ia], pa.children[ib] = b, a
        else:
            a.detach()
            b.detach()
            a.attach(pb, ib)
            b.attach(pa, ia)
        self.relayout(snap)
        self.changed()

    def insert(self, a: DockPane, target: DockPane, side: str):
        if a is target or target.parent is None:
            return
        snap = self.snapshot()
        orient = "horizontal" if side in ("left", "right") else "vertical"
        after = side in ("right", "bottom")
        tsize = snap.get(target)
        axis = 0 if orient == "horizontal" else 1

        def halves(size):
            if not size:
                return None
            s = list(size)
            s[axis] = s[axis] / 2
            return tuple(s)

        a.detach()
        g = target.parent
        idx = g.children.index(target)
        if g.orient == orient:
            a.attach(g, idx + 1 if after else idx)
            target.pending = a.pending = halves(tsize)
        else:
            ng = PaneGroup(g.pw, orient, g)
            self._watch(ng)
            ng.pending = tsize
            target.detach()
            g.children.insert(idx, ng)
            first, second = (target, a) if after else (a, target)
            first.attach(ng)
            second.attach(ng)
            target.pending = a.pending = halves(tsize)
        self.relayout(snap)
        self.changed()

    # сохранение раскладки
    def export_layout(self) -> dict:
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        layout = self._export(self.root_group)
        popped = {key: pane.toplevel.geometry() for key, pane in self._by_key.items()
                  if pane.popped and pane.toplevel is not None and pane.toplevel.winfo_exists()}
        if popped:
            layout["popped"] = popped
        layout["hidden"] = [key for key, pane in self._by_key.items() if pane.hidden]
        layout["v"] = LAYOUT_VERSION
        return layout

    def _export(self, group: PaneGroup) -> dict:
        items, sizes = [], []
        horizontal = group.orient == "horizontal"
        for c in group.children:
            items.append(c.panel.key if isinstance(c, DockPane) else self._export(c))
            w = c.widget()
            if c.is_visible() and w is not None and w.winfo_exists():
                sizes.append(w.winfo_width() if horizontal else w.winfo_height())
            else:
                sizes.append(0)
        total = sum(sizes) or 1
        return {"orient": "h" if horizontal else "v", "items": items,
                "sizes": [round(s / total, 4) for s in sizes]}
