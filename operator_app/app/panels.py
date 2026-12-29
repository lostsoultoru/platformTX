"""Контроллеры панелей хранят состояние при пересоздании виджетов."""
from __future__ import annotations

import math
import os
import re
import time
import tkinter as tk
from collections import OrderedDict
from tkinter import ttk

from . import theme, tilemap
from .protocol import MODULE_BITS, MOD_ABSENT, MOD_FAIL, MOD_ON, Telemetry
from .widgets import DrivePad, SegmentSlider, Toggle

# Батарея 10S Li-ion (36 В номинал): 3.0 В/элемент: пусто, 4.2 В/элемент: полная.
BATTERY_CELLS = 10
BATTERY_MIN_MV = 3000 * BATTERY_CELLS
BATTERY_MAX_MV = 4200 * BATTERY_CELLS
LINK_TIMEOUT_S = 2.0  # PING раз в 0.5 с (+ повторы)…2 с без ответа = связи нет

# совместимость со старым кодом
INSTRUMENT_BG = theme.INSTRUMENT_BG
INSTRUMENT_EDGE = theme.INSTRUMENT_EDGE


def _debounced(widget, delay_ms, fn):
    """Каждое событие переносит вызов fn на delay_ms от последнего события."""
    state = {"after": None}

    def handler(_event=None):
        if state["after"] is not None:
            try:
                widget.after_cancel(state["after"])
            except Exception:
                pass
        state["after"] = widget.after(delay_ms, fn)

    return handler


def header_button(header, text: str, command, danger: bool = False):
    """Маленькая текстовая кнопка в заголовке панели (справа, перед ⧉ и ✕)."""
    width = int(len(text) * 7.2) + 22
    b = theme.RoundButton(header, text, command=command, width=width, height=22, radius=5,
                          bg=theme.BG_RAISED, hover=theme.DANGER if danger else theme.BORDER_STRONG,
                          fg=theme.TEXT_PRIMARY, deskbg=theme.BG_CARD, font=theme.font(theme.FS_CAPTION, "bold"))
    b.pack(side="right", padx=(0, 6))
    return b


class PanelController:
    key = "panel"
    title = "Панель"
    default_popout_size = (360, 260)   # размер окна при выносе панели

    def __init__(self):
        self._gen = 0

    def _new_generation(self) -> int:
        """Смена поколения останавливает отложенные вызовы предыдущей панели."""
        self._gen += 1
        return self._gen

    def _alive(self, gen: int) -> bool:
        return gen == self._gen

    def build(self, parent) -> tk.Widget:
        raise NotImplementedError


def _canvas_ok(c) -> bool:
    try:
        return c is not None and bool(c.winfo_exists())
    except tk.TclError:
        return False


# Камера: место под видео. Пока видео нет: спокойный экран без имитации
# (мигающий REC и часы на пульте оператора вводили бы в заблуждение).
class CameraPanel(PanelController):
    key = "camera"
    title = "Камера"
    default_popout_size = (640, 420)

    def build(self, parent):
        c = tk.Canvas(parent, bg=theme.INSTRUMENT_BG, highlightthickness=0)
        c.pack(fill="both", expand=True)

        def draw():
            if not _canvas_ok(c):
                return
            c.delete("all")
            w, h = max(c.winfo_width(), 200), max(c.winfo_height(), 140)
            edge = theme.INSTRUMENT_EDGE
            # уголки кадра: граница будущего изображения
            m, L = 18, 26
            for x, y, dx, dy in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
                c.create_line(x, y, x + dx * L, y, fill=edge, width=2)
                c.create_line(x, y, x, y + dy * L, fill=edge, width=2)
            # прицельная метка в центре
            cx, cy = w / 2, h / 2 - 16
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                c.create_line(cx + dx * 8, cy + dy * 8, cx + dx * 20, cy + dy * 20, fill=edge, width=2)
            c.create_text(cx, cy + 46, text="Видео нет", fill=theme.INSTRUMENT_MUTED,
                          font=theme.font(theme.FS_VALUE, "bold"))
            c.create_text(cx, cy + 70, text="Камера на платформе пока не подключена",
                          fill=theme.INSTRUMENT_MUTED, font=theme.font(theme.FS_CAPTION))

        c.bind("<Configure>", _debounced(c, 30, draw))
        draw()
        return c


# Карта: подложка (спутник / схема), трек, точка старта, кольца дальности
# вокруг старта, стрелка курса: для поездок и теста дальности связи
M_PER_DEG_LAT = 110_540.0
M_PER_DEG_LON_EQ = 111_320.0


def geo_to_xy(lat: float, lon: float, lat0: float, lon0: float) -> tuple[float, float]:
    """Координаты в метрах относительно (lat0, lon0): x, на восток, y: на север."""
    x = (lon - lon0) * M_PER_DEG_LON_EQ * math.cos(math.radians(lat0))
    y = (lat - lat0) * M_PER_DEG_LAT
    return x, y


def fmt_dist(m: float) -> str:
    return f"{m / 1000:.2f} км" if m >= 1000 else f"{m:.0f} м"


def _nice_step(value: float) -> float:
    """Ближайшее "круглое" значение не больше value: 1, 2, 5, 10, 20, 50..."""
    best = 1.0
    for base in (1, 2, 5):
        for exp in range(0, 6):
            v = base * 10 ** exp
            if v <= value:
                best = max(best, v)
    return best


class MapPanel(PanelController):
    """Карта, пройденный путь и расстояние до точки старта."""
    key = "map"
    title = "Карта"
    default_popout_size = (520, 460)
    MAX_POINTS = 5000
    MIN_STEP_M = 2.0           # шум GPS на месте не превращаем в "пройденный путь"
    DEFAULT_VIEW = (50.4501, 30.5234, 12)   # пока нет GPS
    FOLLOW_ZOOM = 17
    MEM_TILES = 160            # плиток в памяти (PhotoImage ~ 256 КБ каждая)

    def __init__(self):
        super().__init__()
        self.points: list[tuple[float, float]] = []   # (lat, lon) трека
        self.home: tuple[float, float] | None = None  # (lat, lon) точки старта
        self.lat = None
        self.lon = None
        self.heading: float | None = None
        self.path_m = 0.0
        self.view_lat, self.view_lon, self.zoom = self.DEFAULT_VIEW
        self.follow = True
        self.source_key = "sat" if tilemap.HAVE_PIL else "osm"
        self._canvas = None
        self._dl_btn = None
        self._images: "OrderedDict" = OrderedDict()   # (src, z, x, y) -> PhotoImage
        self._visible: set = set()
        self._drag = None

    # заголовок
    def header_actions(self, header):
        header_button(header, "Сброс старта", self.clear)
        self._dl_btn = header_button(header, self._dl_label(), self._download_click)

    def _dl_label(self):
        d = tilemap.store().download
        return "Остановить загрузку" if d and d.get("running") else "Скачать район"

    # данные
    def distance_home_m(self) -> float | None:
        if self.home is None or self.lat is None:
            return None
        return math.hypot(*geo_to_xy(self.lat, self.lon, *self.home))

    def clear(self):
        """Новая точка старта: текущее положение."""
        self.points.clear()
        self.path_m = 0.0
        self.home = (self.lat, self.lon) if self.lat is not None else None
        if self.home:
            self.points.append(self.home)
        self._redraw()

    def update_telemetry(self, tlm: Telemetry):
        if tlm.heading is not None:
            self.heading = tlm.heading
        if tlm.lat is None or tlm.lon is None:
            return  # нет GPS или нет фиксации: трек не трогаем
        first_fix = self.lat is None
        self.lat, self.lon = tlm.lat, tlm.lon
        if self.home is None:
            self.home = (tlm.lat, tlm.lon)
        if not self.points:
            self.points.append((tlm.lat, tlm.lon))
        else:
            step = math.hypot(*geo_to_xy(tlm.lat, tlm.lon, *self.points[-1]))
            if step >= self.MIN_STEP_M:
                self.points.append((tlm.lat, tlm.lon))
                self.path_m += step
        if len(self.points) > self.MAX_POINTS:
            self.points.pop(0)
        if self.follow:
            self.view_lat, self.view_lon = self.lat, self.lon
            if first_fix:
                self.zoom = self.FOLLOW_ZOOM
        self._redraw()

    # виджет
    def build(self, parent):
        c = tk.Canvas(parent, bg=theme.INSTRUMENT_BG, highlightthickness=0, cursor="fleur")
        c.pack(fill="both", expand=True)
        self._canvas = c
        c.bind("<Configure>", _debounced(c, 30, self._redraw))
        c.bind("<ButtonPress-1>", self._on_press)
        c.bind("<B1-Motion>", self._on_drag)
        c.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        c.bind("<Double-Button-1>", lambda e: self._zoom_at(e.x, e.y, +1))
        c.bind("<MouseWheel>", lambda e: self._zoom_at(e.x, e.y, 1 if e.delta > 0 else -1))
        c.bind("<Button-4>", lambda e: self._zoom_at(e.x, e.y, +1))
        c.bind("<Button-5>", lambda e: self._zoom_at(e.x, e.y, -1))
        gen = self._new_generation()
        state = {"dl": None, "online": None}

        def tick():   # плитки, пришедшие из сети, и прогресс загрузки района
            if not self._alive(gen) or not c.winfo_exists():
                return
            st = tilemap.store()
            ready = st.pop_ready()
            d = st.download
            dl = (d["done"], d["running"]) if d else None
            if any(k in self._visible for k in ready) or dl != state["dl"] or st.online() != state["online"]:
                state["dl"], state["online"] = dl, st.online()
                if self._dl_btn is not None and self._dl_btn.winfo_exists():
                    self._dl_btn.set_text(self._dl_label())
                self._redraw()
            c.after(200, tick)

        tick()
        return c

    @property
    def source(self) -> "tilemap.Source":
        return tilemap.SOURCES[self.source_key]

    def _center_px(self):
        return tilemap.latlon_to_px(self.view_lat, self.view_lon, self.zoom)

    def _on_press(self, e):
        c = self._canvas
        tags = c.gettags("current")
        for t in tags:   # кнопки на карте
            if t.startswith("ctl:"):
                self._control(t[4:])
                self._drag = None
                return "break"
        self._drag = (e.x, e.y, *self._center_px())

    def _on_drag(self, e):
        if not self._drag:
            return
        x0, y0, cx, cy = self._drag
        self.follow = False
        self.view_lat, self.view_lon = tilemap.px_to_latlon(cx - (e.x - x0), cy - (e.y - y0), self.zoom)
        self._redraw()

    def _zoom_at(self, x, y, step):
        c = self._canvas
        if not _canvas_ok(c):
            return
        z_new = max(3, min(self.source.max_zoom, self.zoom + step))
        if z_new == self.zoom:
            return
        w, h = c.winfo_width(), c.winfo_height()
        cx, cy = self._center_px()
        if self.follow and self.lat is not None:
            x, y = w / 2, h / 2      # при слежении приближаем к платформе
        glat, glon = tilemap.px_to_latlon(cx - w / 2 + x, cy - h / 2 + y, self.zoom)
        gx, gy = tilemap.latlon_to_px(glat, glon, z_new)
        self.zoom = z_new
        self.view_lat, self.view_lon = tilemap.px_to_latlon(gx - (x - w / 2), gy - (y - h / 2), z_new)
        self._redraw()

    def _control(self, name):
        c = self._canvas
        if name == "zin":
            self._zoom_at(c.winfo_width() / 2, c.winfo_height() / 2, +1)
        elif name == "zout":
            self._zoom_at(c.winfo_width() / 2, c.winfo_height() / 2, -1)
        elif name == "follow":
            self.follow = True
            if self.lat is not None:
                self.view_lat, self.view_lon = self.lat, self.lon
                self.zoom = max(self.zoom, 15)
            self._redraw()
        elif name.startswith("src:"):
            key = name[4:]
            if tilemap.SOURCES[key].needs_pil and not tilemap.HAVE_PIL:
                return
            self.source_key = key
            self.zoom = min(self.zoom, self.source.max_zoom)
            self._redraw()

    # «Скачать район»
    def _download_click(self):
        from tkinter import messagebox
        st = tilemap.store()
        c = self._canvas
        if st.download and st.download.get("running"):
            st.cancel_download()
            return
        if not _canvas_ok(c):
            return
        w, h = c.winfo_width(), c.winfo_height()
        cx, cy = self._center_px()
        lat1, lon1 = tilemap.px_to_latlon(cx - w / 2, cy - h / 2, self.zoom)
        lat2, lon2 = tilemap.px_to_latlon(cx + w / 2, cy + h / 2, self.zoom)
        z_to = min(self.zoom + 3, 18, self.source.max_zoom)
        tiles = st.plan_download(self.source, lat1, lon1, lat2, lon2, self.zoom, z_to)
        parent = c.winfo_toplevel()
        if not tiles:
            messagebox.showinfo("Скачать район", "Этот район уже сохранён — карта работает без интернета.",
                                parent=parent)
            return
        if len(tiles) > tilemap.MAX_DOWNLOAD_TILES:
            messagebox.showwarning("Скачать район",
                                   f"Район слишком большой: {len(tiles)} плиток (не больше "
                                   f"{tilemap.MAX_DOWNLOAD_TILES}).\nПриблизьте карту или уменьшите окно панели.",
                                   parent=parent)
            return
        mb = len(tiles) * (0.02 if self.source.ext == "jpg" else 0.015)
        minutes = len(tiles) / tilemap.DOWNLOAD_RATE / 60
        if messagebox.askyesno(
                "Скачать район",
                f"Сохранить видимый район ({self.source.title}, приближение {self.zoom}–{z_to}) "
                f"для работы без интернета?\n\n{len(tiles)} плиток, около {mb:.0f} МБ, "
                f"около {max(1, round(minutes))} мин.", parent=parent):
            st.start_download(self.source, tiles)
            self._redraw()

    # рисование
    def _image(self, key):
        """Возвращает PhotoImage из кэша или None, пока тайл недоступен."""
        img = self._images.get(key)
        if img is not None:
            self._images.move_to_end(key)
            return img
        src = tilemap.SOURCES[key[0]]
        path = tilemap.store().path(src, *key[1:])
        if not os.path.exists(path):
            return None
        try:
            if tilemap.HAVE_PIL:
                from PIL import Image, ImageTk
                with Image.open(path) as im:
                    img = ImageTk.PhotoImage(im.convert("RGB"), master=self._canvas)
            else:
                img = tk.PhotoImage(file=path, master=self._canvas)
        except Exception:
            try:
                os.remove(path)   # битый файл: скачается заново
            except OSError:
                pass
            return None
        self._images[key] = img
        while len(self._images) > self.MEM_TILES:
            self._images.popitem(last=False)
        return img

    def _redraw(self):
        c = self._canvas
        if not _canvas_ok(c):
            return
        c.delete("all")
        w, h = max(c.winfo_width(), 200), max(c.winfo_height(), 160)
        src, z, st = self.source, self.zoom, tilemap.store()
        ink, muted = theme.INSTRUMENT_TEXT, theme.INSTRUMENT_MUTED
        cx, cy = self._center_px()
        ox, oy = cx - w / 2, cy - h / 2          # пиксель мира в левом верхнем углу

        # подложка
        n = 2 ** z
        self._visible = set()
        missing = 0
        if src.needs_pil and not tilemap.HAVE_PIL:
            c.create_text(w / 2, h / 2, text="Для спутниковой карты установите Pillow:\npip install Pillow",
                          fill=muted, font=theme.font(theme.FS_BODY), justify="center")
        else:
            for tx in range(int(ox // tilemap.TILE), int((ox + w) // tilemap.TILE) + 1):
                for ty in range(int(oy // tilemap.TILE), int((oy + h) // tilemap.TILE) + 1):
                    if not (0 <= ty < n):
                        continue
                    key = (src.key, z, tx % n, ty)
                    self._visible.add(key)
                    px, py = tx * tilemap.TILE - ox, ty * tilemap.TILE - oy
                    img = self._image(key)
                    if img is not None:
                        c.create_image(px, py, image=img, anchor="nw")
                    else:
                        missing += 1
                        c.create_rectangle(px, py, px + tilemap.TILE, py + tilemap.TILE,
                                           outline=theme.INSTRUMENT_EDGE, fill="")
                        st.request(src, *key[1:])

        def to_px(lat, lon):
            x, y = tilemap.latlon_to_px(lat, lon, z)
            return x - ox, y - oy

        shadow = "#000000"
        # кольца дальности вокруг старта
        if self.home is not None:
            hx, hy = to_px(*self.home)
            mpp = tilemap.meters_per_px(self.home[0], z)
            reach = math.hypot(w, h) * mpp
            ring = _nice_step(reach / 4)
            r = ring
            while r <= reach and r <= ring * 8:
                rp = r / mpp
                c.create_oval(hx - rp, hy - rp, hx + rp, hy + rp, outline=shadow, width=3)
                c.create_oval(hx - rp, hy - rp, hx + rp, hy + rp, outline="#e8eef2", dash=(4, 6))
                for ang in (45, 135, -45, -135, 90, -90, 0, 180):
                    t = math.radians(ang)
                    lx, ly = hx + rp * math.cos(t), hy - rp * math.sin(t)
                    if 60 < lx < w - 60 and 70 < ly < h - 40:
                        self._label(c, lx + 4, ly - 2, fmt_dist(r), "sw")
                        break
                r += ring

        # трек (с тёмной обводкой: читается и на снимке, и на схеме)
        if len(self.points) >= 2:
            pts = [v for p in self.points for v in to_px(*p)]
            c.create_line(*pts, fill=shadow, width=5, capstyle="round", joinstyle="round")
            c.create_line(*pts, fill=theme.ACCENT, width=3, capstyle="round", joinstyle="round")
        if self.home is not None:
            hx, hy = to_px(*self.home)
            c.create_rectangle(hx - 6, hy - 6, hx + 6, hy + 6, outline=shadow, width=4)
            c.create_rectangle(hx - 6, hy - 6, hx + 6, hy + 6, outline="#ffffff", width=2)
        if self.lat is not None:
            x, y = to_px(self.lat, self.lon)
            if self.home is not None:
                hx, hy = to_px(*self.home)
                c.create_line(hx, hy, x, y, fill="#ffffff", dash=(4, 4))
            if self.heading is not None:
                a = math.radians(self.heading)
                pts = []
                for ang, rad in ((0, 15), (140, 10), (180, 5), (220, 10)):
                    t = a + math.radians(ang)
                    pts += [x + rad * math.sin(t), y - rad * math.cos(t)]
                c.create_polygon(pts, fill=theme.WARNING, outline=shadow, width=2)
            else:
                c.create_oval(x - 7, y - 7, x + 7, y + 7, fill=theme.WARNING, outline=shadow, width=2)

        # показания
        if self.lat is not None:
            d = self.distance_home_m() or 0.0
            self._box(c, 8, 8, 8 + 150, 8 + 52)
            c.create_text(16, 12, text=fmt_dist(d), anchor="nw", fill=ink, font=theme.font(theme.FS_HERO, "bold"))
            c.create_text(16, 44, text=f"от старта · путь {fmt_dist(self.path_m)}", anchor="nw", fill=muted,
                          font=theme.font(theme.FS_CAPTION))
        else:
            self._box(c, 8, 8, w - 150, 44)
            c.create_text(16, 26, text="Нет координат GPS — карту можно двигать и скачать район заранее",
                          anchor="w", fill=ink, font=theme.font(theme.FS_CAPTION, "bold"), width=w - 170)

        # переключатель подложки
        x = w - 8
        for key in reversed(list(tilemap.SOURCES)):
            s = tilemap.SOURCES[key]
            active = key == self.source_key
            bw = len(s.title) * 7 + 18
            tag = f"ctl:src:{key}"
            c.create_rectangle(x - bw, 8, x, 32, fill=theme.ACCENT if active else theme.INSTRUMENT_BG,
                               outline=theme.INSTRUMENT_EDGE, tags=(tag,))
            c.create_text(x - bw / 2, 20, text=s.title, fill=theme.ACCENT_TEXT if active else ink,
                          font=theme.font(theme.FS_CAPTION, "bold"), tags=(tag,))
            x -= bw
        # +, −, ◎
        for i, (tag, text, active) in enumerate((("zin", "+", False), ("zout", "−", False),
                                                 ("follow", "◎", self.follow))):
            y0 = 44 + i * 34
            c.create_rectangle(w - 38, y0, w - 8, y0 + 30, fill=theme.ACCENT if active else theme.INSTRUMENT_BG,
                               outline=theme.INSTRUMENT_EDGE, tags=(f"ctl:{tag}",))
            c.create_text(w - 23, y0 + 15, text=text, fill=theme.ACCENT_TEXT if active else ink,
                          font=theme.font(14, "bold"), tags=(f"ctl:{tag}",))
        for tag in ("ctl:zin", "ctl:zout", "ctl:follow") + tuple(f"ctl:src:{k}" for k in tilemap.SOURCES):
            c.tag_bind(tag, "<Enter>", lambda e: c.config(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda e: c.config(cursor="fleur"))

        # масштаб, состояние, авторство
        mpp = tilemap.meters_per_px(self.view_lat, z)
        bar_m = _nice_step(w / 5 * mpp)
        bar = bar_m / mpp
        by = h - 30
        self._box(c, 8, by - 12, 8 + bar + 70, by + 10)
        c.create_line(16, by, 16 + bar, by, fill=ink, width=2)
        c.create_line(16, by - 5, 16, by + 5, fill=ink, width=2)
        c.create_line(16 + bar, by - 5, 16 + bar, by + 5, fill=ink, width=2)
        c.create_text(22 + bar, by, text=fmt_dist(bar_m), anchor="w", fill=ink, font=theme.font(theme.FS_CAPTION))

        note, note_color = None, muted
        d = st.download
        if d and d.get("running"):
            note = f"Скачивание района: {d['done']} из {d['total']}"
            note_color = theme.ACCENT
        elif not st.online() and missing:
            note, note_color = "Нет сети — показаны сохранённые участки", theme.WARNING
        elif d and not d.get("running") and time.time() - d.get("finished_at", 0) < 10:
            note = (f"Район сохранён: {d['done'] - d['failed']} плиток" +
                    (f", не скачано {d['failed']}" if d["failed"] else ""))
            note_color = theme.WARNING if d["failed"] else theme.OK
        elif missing and not (src.needs_pil and not tilemap.HAVE_PIL):
            note = "Загрузка карты…"
        if note:
            tid = c.create_text(16, by - 22, text=note, anchor="sw", fill=note_color,
                                font=theme.font(theme.FS_CAPTION, "bold"))
            x1, y1, x2, y2 = c.bbox(tid)
            bg = c.create_rectangle(x1 - 8, y1 - 3, x2 + 6, y2 + 3, fill=theme.INSTRUMENT_BG, outline="")
            c.tag_lower(bg, tid)
        self._label(c, w - 6, h - 4, src.attribution, "se")

    @staticmethod
    def _box(c, x1, y1, x2, y2):
        c.create_rectangle(x1, y1, x2, y2, fill=theme.INSTRUMENT_BG, outline=theme.INSTRUMENT_EDGE)

    @staticmethod
    def _label(c, x, y, text, anchor):
        tid = c.create_text(x, y, text=text, anchor=anchor, fill=theme.INSTRUMENT_TEXT,
                            font=theme.font(theme.FS_CAPTION))
        x1, y1, x2, y2 = c.bbox(tid)
        bg = c.create_rectangle(x1 - 3, y1 - 1, x2 + 3, y2 + 1, fill=theme.INSTRUMENT_BG, outline="")
        c.tag_lower(bg, tid)


# Модули: свой USB-модуль + бортовые модули платформы
class ModulesPanel(PanelController):
    """Состояние USB и бортовых модулей. Доступность Nano отслеживается отдельно от радиоканала."""

    key = "modules"
    title = "Модули"
    default_popout_size = (300, 320)

    USB_TIMEOUT_S = 3.0              # USB-модуль пишет SENT (PING) раз в 0.5 с: 3 с тишины = USB "молчит"
    PLATFORM_TIMEOUT_S = LINK_TIMEOUT_S

    def __init__(self):
        super().__init__()
        self.states = [(name, None) for _, name in MODULE_BITS]
        self.gps_sats: int | None = None     # из ответа с датчиками
        self.gps_fix = False
        self._rows: list = []
        self._layout_key = None
        self._platform_last_tlm: float | None = None
        self.usb_connected = False   # порт открыт на уровне pyserial
        self.usb_ok = False          # порт открыт И реально идут строки от USB-модуля
        self._usb_last_activity: float | None = None
        self._usb_row = None

    def build(self, parent):
        f = tk.Frame(parent, bg=theme.BG_CARD, padx=10, pady=6)
        f.pack(fill="both", expand=True)
        self._frame = f
        self._usb_row = self._row(f, "USB-модуль", bold=True)
        tk.Frame(f, bg=theme.BORDER, height=1).pack(fill="x", pady=4)
        self._rows_host = tk.Frame(f, bg=theme.BG_CARD)
        self._rows_host.pack(fill="x")
        self._absent_lbl = tk.Label(f, text="", bg=theme.BG_CARD, fg=theme.TEXT_FAINT, justify="left",
                                    anchor="w", font=theme.font(theme.FS_CAPTION))
        self._absent_lbl.pack(fill="x", pady=(4, 0))
        self._absent_lbl.bind("<Configure>", lambda e: self._absent_lbl.config(wraplength=max(e.width, 80)))
        self._layout_key = None
        self._rows = []
        self._refresh_usb_widgets()
        self._refresh_module_rows()

        gen = self._new_generation()

        def tick():
            if not self._alive(gen) or not f.winfo_exists():
                return
            self._check_usb_timeout()
            self._refresh_module_rows()  # без нового ответа статус сам "протухнет" по таймауту
            f.after(400, tick)

        tick()
        return f

    @staticmethod
    def _row(parent, name, bold=False):
        row = tk.Frame(parent, bg=theme.BG_CARD)
        row.pack(fill="x", pady=1)
        dot = tk.Canvas(row, width=10, height=10, highlightthickness=0, bg=theme.BG_CARD)
        dot_id = dot.create_oval(1, 1, 9, 9, fill=theme.TEXT_FAINT, outline="")
        dot.pack(side="left", padx=(0, 8))
        tk.Label(row, text=name, bg=theme.BG_CARD, fg=theme.TEXT_PRIMARY,
                 font=theme.font(theme.FS_BODY, "bold" if bold else "normal")).pack(side="left")
        val = tk.Label(row, text="—", bg=theme.BG_CARD, fg=theme.TEXT_MUTED, font=theme.font(theme.FS_BODY))
        val.pack(side="right")
        return dot, dot_id, val

    def update_telemetry(self, tlm: Telemetry, ts: float | None = None):
        self._platform_last_tlm = ts if ts is not None else time.time()
        self.states = tlm.module_states()
        if tlm.sensor_packet:
            self.gps_sats = tlm.sats
            self.gps_fix = tlm.lat is not None and tlm.lon is not None
        self._refresh_module_rows()

    def _detail(self, name: str) -> str:
        if name == "GPS" and self.gps_sats is not None:
            return f"{self.gps_sats} спутн." if self.gps_fix else "нет фиксации"
        return "работает"

    def _refresh_module_rows(self):
        """
        Четыре состояния:
          нет свежего ответа платформы -> серый «:» (факт неизвестен);
          не установлен -> бледный «нет»;
          установлен, не отвечает -> красный «отказ»;
          работает -> зелёный.
        """
        stale = (self._platform_last_tlm is None
                 or time.time() - self._platform_last_tlm > self.PLATFORM_TIMEOUT_S)
        host = getattr(self, "_rows_host", None)
        if host is None or not host.winfo_exists():
            return
        # строки: только установленные модули; остальные: одной строкой внизу.

        if stale:
            shown, absent = [], []
        else:
            shown = [(n, st) for n, st in self.states if st is None or st != MOD_ABSENT]
            absent = [n for n, st in self.states if st == MOD_ABSENT]
        key = tuple(n for n, _ in shown)
        if key != self._layout_key:
            for child in host.winfo_children():
                child.destroy()
            self._rows = [self._row(host, n) for n in key]
            self._layout_key = key
        if stale:
            self._absent_lbl.config(text="Платформа не отвечает — состояние модулей неизвестно",
                                    fg=theme.TEXT_MUTED)
        else:
            self._absent_lbl.config(text=("Не установлены: " + ", ".join(absent)) if absent else "",
                                    fg=theme.TEXT_FAINT)
        for (dot, dot_id, val), (name, state) in zip(self._rows, shown):
            if not dot.winfo_exists():
                continue
            if stale or state is None:
                color, text, fg = theme.TEXT_FAINT, "—", theme.TEXT_FAINT
            elif state == MOD_ON:
                detail = self._detail(name)
                warn = name == "GPS" and not self.gps_fix and self.gps_sats is not None
                color = theme.WARNING if warn else theme.OK
                text, fg = detail, (theme.WARNING if warn else theme.TEXT_PRIMARY)
            else:
                color, text, fg = theme.DANGER, "отказ", theme.DANGER
            dot.itemconfig(dot_id, fill=color)
            val.config(text=text, fg=fg)

    # статус самого USB-модуля
    def set_usb_connected(self, connected: bool):
        self.usb_connected = connected
        if not connected:
            self.usb_ok = False
            self._usb_last_activity = None
            self._platform_last_tlm = None
            self._refresh_module_rows()
        self._refresh_usb_widgets()

    def note_usb_activity(self):
        self.usb_connected = True
        was_ok = self.usb_ok
        self.usb_ok = True
        self._usb_last_activity = time.time()
        if not was_ok:
            self._refresh_usb_widgets()

    def _check_usb_timeout(self):
        if self.usb_connected and self.usb_ok and self._usb_last_activity is not None:
            if time.time() - self._usb_last_activity > self.USB_TIMEOUT_S:
                self.usb_ok = False
                self._refresh_usb_widgets()

    def _refresh_usb_widgets(self):
        if self._usb_row is None:
            return
        dot, dot_id, val = self._usb_row
        try:
            if not dot.winfo_exists():
                return
        except tk.TclError:
            return
        if not self.usb_connected:
            color, text, fg = theme.TEXT_FAINT, "откл.", theme.TEXT_MUTED
        elif self.usb_ok:
            color, text, fg = theme.OK, "работает", theme.TEXT_PRIMARY
        else:
            color, text, fg = theme.WARNING, "молчит", theme.WARNING
        dot.itemconfig(dot_id, fill=color)
        val.config(text=text, fg=fg)


# Журнал (консоль): цвет строк по смыслу, ввод команд с историей
_LOG_RULES = (
    ("crit", re.compile(r"ОШИБК|LOST|АВАРИЙ|ESTOP|FAILSAFE|НЕ ОТПРАВЛЕН|не ушла")),
    ("warn", re.compile(r"RETRY|RX_STALE|переподключ|Неверн|BAD|молчит|нет ответа", re.I)),
    ("sent", re.compile(r"^>> |KEYBIND")),
    ("muted", re.compile(r"^INFO:|^SENT ")),
)


class ConsolePanel(PanelController):
    key = "console"
    title = "Журнал"
    default_popout_size = (640, 320)
    MAX_WIDGET_LINES = 1000   # больше строк в Text: интерфейс заметно тормозит

    PLACEHOLDER = "Команда: STOP, BRAKE, MOVE:FWD:30, CAL:GYRO …"

    def __init__(self, send_callback):
        super().__init__()
        self._send_callback = send_callback
        self.log_lines: list[str] = []
        self.history: list[str] = []
        self._history_pos = -1
        self._text = None

    def header_actions(self, header):
        header_button(header, "Очистить", self.clear)

    def clear(self):
        self.log_lines.clear()
        t = self._text
        if t is not None and t.winfo_exists():
            t.config(state="normal")
            t.delete("1.0", "end")
            t.config(state="disabled")

    @staticmethod
    def _tag_for(text: str) -> str:
        for tag, rx in _LOG_RULES:
            if rx.search(text):
                return tag
        return "normal"

    def build(self, parent):
        wrap = tk.Frame(parent, bg=theme.BG_CARD)
        wrap.pack(fill="both", expand=True)

        box = tk.Frame(wrap, bg=theme.BG_FIELD)
        box.pack(fill="both", expand=True, padx=8, pady=(8, 6))
        text = tk.Text(box, state="disabled", bg=theme.BG_FIELD, fg=theme.TEXT_PRIMARY,
                       insertbackground=theme.TEXT_PRIMARY, font=theme.mono(theme.FS_CAPTION),
                       relief="flat", bd=0, wrap="word", highlightthickness=0, padx=8, pady=6,
                       spacing1=1, selectbackground=theme.ACCENT, selectforeground=theme.ACCENT_TEXT)
        sb = ttk.Scrollbar(box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.tag_configure("time", foreground=theme.TEXT_FAINT)
        text.tag_configure("crit", foreground=theme.DANGER)
        text.tag_configure("warn", foreground=theme.WARNING)
        text.tag_configure("sent", foreground=theme.ACCENT)
        text.tag_configure("muted", foreground=theme.TEXT_MUTED)
        text.tag_configure("normal", foreground=theme.TEXT_PRIMARY)
        self._text = text
        text.config(state="normal")
        for line in self.log_lines[-self.MAX_WIDGET_LINES:]:
            self._insert(text, line)
        text.see("end")
        text.config(state="disabled")

        bar = tk.Frame(wrap, bg=theme.BG_CARD)
        bar.pack(fill="x", padx=8, pady=(0, 8))
        self.entry_var = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.entry_var, font=theme.mono(theme.FS_BODY))
        entry.pack(side="left", fill="x", expand=True)
        self._entry = entry
        self._set_placeholder(entry, True)
        entry.bind("<FocusIn>", lambda e: self._set_placeholder(entry, False))
        entry.bind("<FocusOut>", lambda e: self._set_placeholder(entry, not self.entry_var.get()))
        entry.bind("<Return>", lambda e: self._send())
        entry.bind("<Up>", self._history_up)
        entry.bind("<Down>", self._history_down)
        theme.RoundButton(bar, "Отправить", command=self._send, width=96, height=30, radius=5,
                          deskbg=theme.BG_CARD).pack(side="left", padx=(6, 0))
        return wrap

    def _set_placeholder(self, entry, show: bool):
        if show and not self.entry_var.get():
            entry._ph = True
            self.entry_var.set(self.PLACEHOLDER)
            entry.configure(foreground=theme.TEXT_FAINT)
        elif not show and getattr(entry, "_ph", False):
            entry._ph = False
            self.entry_var.set("")
            entry.configure(foreground=theme.TEXT_PRIMARY)

    def _insert(self, t, line: str):
        ts, _, body = line.partition(" ")
        t.insert("end", ts + " ", "time")
        t.insert("end", body + "\n", self._tag_for(body))

    def _send(self):
        if getattr(self._entry, "_ph", False):
            return
        text = self.entry_var.get().strip()
        if not text:
            return
        self.history.append(text)
        self._history_pos = len(self.history)
        self.entry_var.set("")
        self._send_callback(text)

    def _history_up(self, _event):
        if self.history and self._history_pos > 0:
            self._history_pos -= 1
            self.entry_var.set(self.history[self._history_pos])

    def _history_down(self, _event):
        if self.history and self._history_pos < len(self.history) - 1:
            self._history_pos += 1
            self.entry_var.set(self.history[self._history_pos])
        else:
            self._history_pos = len(self.history)
            self.entry_var.set("")

    def write(self, text: str):
        line = f"{time.strftime('%H:%M:%S')} {text}"
        self.log_lines.append(line)
        if len(self.log_lines) > 2000:
            self.log_lines.pop(0)
        t = self._text
        if t is not None and t.winfo_exists():
            at_end = t.yview()[1] >= 0.999       # при просмотре истории: не дёргаем вниз
            t.config(state="normal")
            self._insert(t, line)
            lines = int(t.index("end-1c").split(".")[0])
            if lines > self.MAX_WIDGET_LINES:
                t.delete("1.0", f"{lines - self.MAX_WIDGET_LINES}.0")
            if at_end:
                t.see("end")
            t.config(state="disabled")


# Батарея: напряжение крупно, заряд, напряжение на элемент
class BatteryPanel(PanelController):
    key = "battery"
    title = "Батарея"
    default_popout_size = (320, 140)

    def __init__(self):
        super().__init__()
        self.pct = 0.0
        self.mv = None
        self._canvas = None

    def build(self, parent):
        c = tk.Canvas(parent, bg=theme.BG_CARD, highlightthickness=0, height=70)
        c.pack(fill="both", expand=True)
        self._canvas = c
        c.bind("<Configure>", _debounced(c, 30, self._redraw))
        self._redraw()
        return c

    def update_telemetry(self, tlm: Telemetry):
        if tlm.battery_mv is None:
            return  # датчика напряжения на платформе нет: остаётся "нет данных"
        pct = (tlm.battery_mv - BATTERY_MIN_MV) / (BATTERY_MAX_MV - BATTERY_MIN_MV) * 100
        self.pct = max(0.0, min(100.0, pct))
        self.mv = tlm.battery_mv
        self._redraw()

    def _redraw(self):
        c = self._canvas
        if not _canvas_ok(c):
            return
        c.delete("all")
        w, h = max(c.winfo_width(), 120), max(c.winfo_height(), 60)
        if self.mv is None:
            c.create_text(12, h / 2, anchor="w", text="Нет данных: на платформе нет делителя на A5",
                          fill=theme.TEXT_MUTED, font=theme.font(theme.FS_BODY))
            return
        level = "crit" if self.pct < 15 else "warn" if self.pct < 30 else "ok"
        color = theme.level_color(level)
        c.create_text(12, 8, anchor="nw", text=f"{self.mv / 1000:.1f} В", fill=theme.TEXT_PRIMARY,
                      font=theme.font(theme.FS_HERO, "bold"))
        c.create_text(w - 12, 8, anchor="ne", text=f"{self.pct:.0f} %", fill=color,
                      font=theme.font(theme.FS_HERO, "bold"))
        cell = self.mv / 1000 / BATTERY_CELLS
        c.create_text(w / 2, 22, text=f"{cell:.2f} В на элемент · {BATTERY_CELLS}S", fill=theme.TEXT_MUTED,
                      font=theme.font(theme.FS_CAPTION))
        y0, y1 = h - 20, h - 10
        c.create_rectangle(12, y0, w - 12, y1, fill=theme.BG_FIELD, outline="")
        c.create_rectangle(12, y0, 12 + (w - 24) * self.pct / 100, y1, fill=color, outline="")
        for frac in (0.15, 0.30):   # пороги "мало" и "критично"
            x = 12 + (w - 24) * frac
            c.create_line(x, y0 - 3, x, y1 + 3, fill=theme.TEXT_FAINT)


# Связь: RTT, качество, потери, повторы, эфир + график RTT
class StatsPanel(PanelController):
    key = "stats"
    title = "Связь"
    default_popout_size = (400, 320)

    ROWS = [
        ("rtt", "Задержка"), ("quality", "Качество"), ("lost", "Потеряно"),
        ("retry", "Повторы"), ("air", "Эфир, 5 с"), ("ok", "Принято"),
    ]
    CHART_WINDOW_S = 60   # сколько секунд истории видно на графике

    def __init__(self):
        super().__init__()
        self.values = {key: "—" for key, _ in self.ROWS}
        self.values.update({"ok": "0", "lost": "0", "retry": "0", "status": "—", "ack": "—", "link": "—",
                            "last_seq": "—"})
        self._ok = 0
        self._lost = 0
        self._retries = 0
        self._sent_ts: dict = {}
        self._last_tlm_ts = None
        self.last_rtt: float | None = None
        self._vars: dict = {}
        self.history: list[tuple[float, float | None]] = []   # (время, RTT в мс | None = потеря)
        self._chart = None
        self._hover_x = None

    def build(self, parent):
        f = tk.Frame(parent, bg=theme.BG_CARD, padx=10, pady=6)
        f.pack(fill="both", expand=True)
        tiles = tk.Frame(f, bg=theme.BG_CARD)
        tiles.pack(fill="x")
        self._vars = {}
        for i, (key, title) in enumerate(self.ROWS):
            r, col = i // 2, (i % 2) * 2
            tk.Label(tiles, text=title, bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                     font=theme.font(theme.FS_CAPTION)).grid(row=r, column=col, sticky="w", padx=(0 if col == 0 else 14, 6))
            var = tk.StringVar(value=self.values[key])
            tk.Label(tiles, textvariable=var, bg=theme.BG_CARD, fg=theme.TEXT_PRIMARY,
                     font=theme.font(theme.FS_BODY, "bold")).grid(row=r, column=col + 1, sticky="e")
            self._vars[key] = var
        for col in (1, 3):
            tiles.columnconfigure(col, weight=1)

        chart = tk.Canvas(f, bg=theme.BG_FIELD, highlightthickness=0, height=56)
        chart.pack(fill="both", expand=True, pady=(6, 0))
        self._chart = chart
        chart.bind("<Configure>", _debounced(chart, 30, self._draw_chart))
        chart.bind("<Motion>", self._on_hover)
        chart.bind("<Leave>", self._on_hover_leave)

        gen = self._new_generation()

        def tick():
            if not self._alive(gen) or not f.winfo_exists():
                return
            self._draw_chart()  # время идёт: график сдвигается влево
            f.after(500, tick)

        tick()
        return f

    # график RTT
    def _on_hover(self, event):
        self._hover_x = event.x
        self._draw_chart()

    def _on_hover_leave(self, _event):
        self._hover_x = None
        self._draw_chart()

    @staticmethod
    def _nice_ceiling(value: float) -> float:
        for step in (100, 200, 250, 500, 1000, 1500, 2000, 3000, 5000):
            if value <= step:
                return step
        return math.ceil(value / 1000) * 1000

    def _draw_chart(self):
        c = self._chart
        if not _canvas_ok(c):
            return
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 60 or h < 40:
            return
        now = time.time()
        t0 = now - self.CHART_WINDOW_S
        samples = [(t, v) for t, v in self.history if t >= t0]
        rtts = [v for _, v in samples if v is not None]
        top = self._nice_ceiling(max(rtts) * 1.15) if rtts else 500

        left, right, top_pad, bottom = 8, w - 8, 18, h - 6
        x_of = lambda t: left + (t - t0) / self.CHART_WINDOW_S * (right - left)
        y_of = lambda v: bottom - min(v, top) / top * (bottom - top_pad)

        for frac in (0.0, 0.5, 1.0):
            y = bottom - frac * (bottom - top_pad)
            c.create_line(left, y, right, y, fill=theme.BORDER, dash=(2, 4) if frac else ())
        c.create_text(left, 3, anchor="nw", text=f"Задержка за {self.CHART_WINDOW_S} с, до {top:.0f} мс",
                      fill=theme.TEXT_MUTED, font=theme.font(theme.FS_CAPTION))

        if not samples:
            c.create_text(w / 2, (top_pad + bottom) / 2, text="Нет данных", fill=theme.TEXT_FAINT,
                          font=theme.font(theme.FS_CAPTION))
            return

        segment: list[float] = []
        for t, v in samples:
            if v is None:
                if len(segment) >= 4:
                    c.create_line(*segment, fill=theme.ACCENT, width=2)
                segment = []
                x = x_of(t)
                c.create_line(x, top_pad, x, bottom, fill=theme.DANGER, width=2)   # потеря: красная черта
            else:
                segment += [x_of(t), y_of(v)]
        if len(segment) >= 4:
            c.create_line(*segment, fill=theme.ACCENT, width=2)
        if segment:
            x, y = segment[-2], segment[-1]
            c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=theme.ACCENT, outline="")

        if self._hover_x is not None and left <= self._hover_x <= right:
            t_hover = t0 + (self._hover_x - left) / (right - left) * self.CHART_WINDOW_S
            t, v = min(samples, key=lambda s: abs(s[0] - t_hover))
            x = x_of(t)
            c.create_line(x, top_pad, x, bottom, fill=theme.TEXT_MUTED, dash=(2, 2))
            label = f"{v:.0f} мс, {now - t:.0f} с назад" if v is not None else f"потеря, {now - t:.0f} с назад"
            anchor = "nw" if x < w / 2 else "ne"
            tid = c.create_text(x + (6 if anchor == "nw" else -6), top_pad + 2, anchor=anchor, text=label,
                                fill=theme.TEXT_PRIMARY, font=theme.font(theme.FS_CAPTION, "bold"))
            x1, y1, x2, y2 = c.bbox(tid)
            bg = c.create_rectangle(x1 - 4, y1 - 2, x2 + 4, y2 + 2, fill=theme.BG_CARD, outline=theme.BORDER)
            c.tag_lower(bg, tid)

    def _push_history(self, ts: float, value: float | None):
        self.history.append((ts, value))
        cutoff = ts - self.CHART_WINDOW_S * 5
        while self.history and self.history[0][0] < cutoff:
            self.history.pop(0)
        self._draw_chart()

    def _set(self, key, value):
        self.values[key] = str(value)
        var = self._vars.get(key)
        if var is not None:
            try:
                var.set(str(value))
            except tk.TclError:
                pass

    def record_sent(self, seq, ts):
        self._sent_ts[seq] = ts
        if len(self._sent_ts) > 200:   # ответы на эти номера уже не придут
            for k in list(self._sent_ts)[:100]:
                self._sent_ts.pop(k, None)

    def record_tlm(self, tlm: Telemetry, ts):
        self._ok += 1
        self._last_tlm_ts = ts
        self._set("ok", self._ok)
        self.values["status"] = tlm.status_name
        self.values["ack"] = tlm.ack
        self.values["last_seq"] = str(tlm.seq)
        send_ts = self._sent_ts.pop(str(tlm.seq), None)
        if send_ts is not None:
            rtt = (ts - send_ts) * 1000
            self.last_rtt = rtt
            self._set("rtt", f"{rtt:.0f} мс")
            self._push_history(ts, rtt)
        self._update_quality()

    def record_lost(self, seq, ts):
        self._lost += 1
        self._set("lost", self._lost)
        self._sent_ts.pop(str(seq), None)
        self._update_quality()
        self._push_history(ts, None)

    def record_link(self, ev: dict):
        """LINK:tx/rx/lost/crc за 5 с от USB-модуля."""
        text = f"{ev.get('rx', 0)} / {ev.get('tx', 0)}"
        if ev.get("crc"):
            text += f", CRC {ev['crc']}"
        self._set("air", text)

    def record_retry(self):
        self._retries += 1
        self._set("retry", self._retries)

    @property
    def last_tlm_ts(self):
        return self._last_tlm_ts

    def _update_quality(self):
        total = self._ok + self._lost
        if total:
            self._set("quality", f"{self._ok / total * 100:.0f} %")


# Управление: скорость, крестовина (держать: едет), тормоз, захват клавиш
class ControlPanel(PanelController):
    """Управление направлением, скоростью и захватом клавиатуры."""
    key = "control"
    title = "Управление"
    default_popout_size = (380, 300)

    def __init__(self, send_callback, capture_toggle_callback=None, is_capturing_fn=None):
        super().__init__()
        self._send_callback = send_callback
        self._capture_toggle = capture_toggle_callback
        self._is_capturing = is_capturing_fn or (lambda: False)
        self.speed = 50
        self.drive = None          # DriveController: подставляет главное окно
        self.key_hint = None       # cmd -> подпись клавиши (из биндов): подставляет главное окно
        self._toggle = None
        self._slider = None
        self._speed_lbl = None

    def build(self, parent):
        # [ крестовина ]  скорость, клавиатура, тормоз, найти
        f = tk.Frame(parent, bg=theme.BG_CARD, padx=12, pady=10)
        f.pack(fill="both", expand=True)

        pad = DrivePad(f, on_press=lambda d: self._hold(d, True), on_release=lambda d: self._hold(d, False),
                       on_stop=self._stop, get_held=lambda: self.drive.held if self.drive is not None else set(),
                       key_hint=lambda cmd: self.key_hint(cmd) if self.key_hint else "",
                       size=150, deskbg=theme.BG_CARD)
        pad.pack(side="left", anchor="n")

        def square(e):   # квадрат по высоте панели, не шире 44 % и не больше 210 px
            side_px = int(max(96, min(e.height - 20, e.width * 0.44, 210)))
            if abs(int(pad.cget("width")) - side_px) > 2:
                pad.config(width=side_px, height=side_px)
        f.bind("<Configure>", square)

        col = tk.Frame(f, bg=theme.BG_CARD)
        col.pack(side="left", fill="both", expand=True, padx=(14, 0))

        top = tk.Frame(col, bg=theme.BG_CARD)
        top.pack(fill="x")
        tk.Label(top, text="Скорость", bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                 font=theme.font(theme.FS_CAPTION)).pack(side="left", anchor="s")
        tk.Label(top, text="  [ ]", bg=theme.BG_CARD, fg=theme.TEXT_FAINT,
                 font=theme.font(theme.FS_CAPTION)).pack(side="left", anchor="s")
        self._speed_lbl = tk.Label(top, text=f"{self.speed} %", bg=theme.BG_CARD, fg=theme.TEXT_PRIMARY,
                                   font=theme.font(theme.FS_VALUE, "bold"))
        self._speed_lbl.pack(side="right")
        row = tk.Frame(col, bg=theme.BG_CARD)
        row.pack(fill="x", pady=(4, 10))

        def step_btn(text, delta):
            return theme.RoundButton(row, text, command=lambda: self.set_speed(self.speed + delta), width=26,
                                     height=22, radius=5, bg=theme.BG_RAISED, hover=theme.BORDER_STRONG,
                                     fg=theme.TEXT_PRIMARY, deskbg=theme.BG_CARD, font=theme.font(12, "bold"))

        step_btn("−", -10).pack(side="left")
        step_btn("+", +10).pack(side="right")
        self._slider = SegmentSlider(row, value=self.speed, step=10, height=22,
                                     command=lambda v: self.set_speed(v), deskbg=theme.BG_CARD)
        self._slider.pack(side="left", fill="x", expand=True, padx=6)

        self._toggle = Toggle(col, "Клавиши", self._is_capturing, self._on_capture_click,
                              sub_on="вкл", sub_off="выкл", height=34, deskbg=theme.BG_CARD)
        self._toggle.pack(fill="x")
        theme.RoundButton(col, "Тормоз   B", command=self._brake, width=120, height=34, radius=6,
                          bg=theme.BG_RAISED, hover=theme.DANGER_MUTED, fg=theme.DANGER, deskbg=theme.BG_CARD,
                          font=theme.font(theme.FS_BODY, "bold")).pack(fill="x", pady=(8, 0))
        # платформа пищит серией коротких сигналов: найти её на слух
        theme.RoundButton(col, "Найти: пискнуть", command=lambda: self._send_callback("BEEP"), width=120,
                          height=30, radius=6, bg=theme.BG_RAISED, hover=theme.BORDER_STRONG,
                          fg=theme.TEXT_MUTED, deskbg=theme.BG_CARD,
                          font=theme.font(theme.FS_CAPTION, "bold")).pack(fill="x", pady=(8, 0))
        return f

    def set_speed(self, value: int):
        """Скорость с клавиатуры (SPEED:+10 и т.п.) или с регулятора."""
        self.speed = max(0, min(100, int(value)))
        try:
            if self._slider is not None and self._slider.winfo_exists():
                self._slider.set(self.speed)
            if self._speed_lbl is not None and self._speed_lbl.winfo_exists():
                self._speed_lbl.config(text=f"{self.speed} %")
        except tk.TclError:
            pass
        if self.drive is not None:
            self.drive.speed_changed()

    def _on_capture_click(self):
        if self._capture_toggle:
            self._capture_toggle()
        self.refresh_capture_state()

    def refresh_capture_state(self):
        t = self._toggle
        if t is not None and t.winfo_exists():
            t.refresh()

    def _hold(self, direction: str, pressed: bool):
        if self.drive is None:
            if pressed:
                self._send_callback(f"MOVE:{direction}:{self.speed}")
            return
        if pressed:
            self.drive.press(direction, source="button")
        else:
            self.drive.release(direction, source="button", debounce=False)

    def _stop(self):
        if self.drive is not None:
            self.drive.release_all()
        self._send_callback("STOP")

    def _brake(self):
        if self.drive is not None:
            self.drive.release_all()
        self._send_callback("BRAKE")


# Моторы 4WD: дуговые шкалы газа, расположены как колёса на шасси (вид сверху)
class MotorsPanel(PanelController):
    """Индикация тяги и торможения. При отсутствии свежей телеметрии используется прогноз по командам."""

    key = "motors"
    title = "Моторы"
    default_popout_size = (420, 280)

    NAMES = ("A", "B", "C", "D")
    SIDES = {"A": "лев. зад", "B": "лев. перед", "C": "прав. ?", "D": "прав. ?"}
    POS = {"A": (0, 1), "B": (0, 0), "C": (1, 0), "D": (1, 1)}   # (столбец, ряд) на шасси, ряд 0: перед
    LEFT, RIGHT = ("A", "B"), ("C", "D")
    _TANK = {"FWD": (1, 1), "BACK": (-1, -1), "LEFT": (-1, 1), "RIGHT": (1, -1)}
    FEEDBACK_TIMEOUT_S = LINK_TIMEOUT_S

    def __init__(self):
        super().__init__()
        self.target = {n: 0.0 for n in self.NAMES}     # со знаком, -255..255
        self.current = {n: 0.0 for n in self.NAMES}    # плавно догоняет target
        self.direction = {n: 1 for n in self.NAMES}
        self.reversing = {n: False for n in self.NAMES}
        self.brake = {n: False for n in self.NAMES}
        self.last_cmd = "—"
        self._feedback_ts: float | None = None
        self._canvas = None
        self._dirty = True

    def _feedback_fresh(self) -> bool:
        return self._feedback_ts is not None and time.time() - self._feedback_ts < self.FEEDBACK_TIMEOUT_S

    # данные
    def update_feedback(self, motors: dict, ts: float | None = None):
        for n in self.NAMES:
            value = motors.get(n)
            if value is None:
                continue
            self.reversing[n] = value == "R"
            self.brake[n] = value == "B"
            if isinstance(value, int):
                self.target[n] = float(value)
                if value:
                    self.direction[n] = 1 if value > 0 else -1
            else:
                self.target[n] = 0.0
        self._feedback_ts = ts if ts is not None else time.time()
        self._dirty = True

    def apply_command(self, text: str):
        """Прогноз по отправленной команде: сразу, не дожидаясь ответа платформы."""
        t = text.strip().upper()
        m = re.fullmatch(r"MOVE:(FWD|BACK|LEFT|RIGHT):(\d+)", t)
        if (d := re.fullmatch(r"D:(-?\d+):(-?\d+)", t)):
            for names, v in ((self.LEFT, int(d.group(1))), (self.RIGHT, int(d.group(2)))):
                v = max(-100, min(100, v))
                for n in names:
                    if v:
                        self.direction[n] = 1 if v > 0 else -1
                        self.brake[n] = False
                    self.target[n] = v * 255 / 100
        elif t in ("BRAKE", "BRAKE:ON", "ESTOP"):
            for n in self.NAMES:
                self.brake[n] = True
                self.target[n] = 0.0
        elif t == "BRAKE:OFF":
            for n in self.NAMES:
                self.brake[n] = False
        elif m:
            pwm = max(0, min(100, int(m.group(2)))) * 255 / 100
            for names, sign in zip((self.LEFT, self.RIGHT), self._TANK[m.group(1)]):
                for n in names:
                    self.direction[n] = sign
                    self.target[n] = sign * pwm
        elif t == "STOP":
            for n in self.NAMES:
                self.target[n] = 0.0
                self.brake[n] = False
        elif (m := re.fullmatch(r"T([1-4])\s+(\d+)", t)):
            n = self.NAMES[int(m.group(1)) - 1]
            self.target[n] = self.direction[n] * max(0, min(255, int(m.group(2))))
        elif (m := re.fullmatch(r"R([1-4])", t)):
            n = self.NAMES[int(m.group(1)) - 1]
            self.direction[n] *= -1
            self.target[n] = 0.0
        else:
            return
        self.last_cmd = text.strip()
        self._dirty = True

    # виджет
    def build(self, parent):
        c = tk.Canvas(parent, bg=theme.BG_CARD, highlightthickness=0)
        c.pack(fill="both", expand=True)
        self._canvas = c
        self._dirty = True
        c.bind("<Configure>", _debounced(c, 30, self._redraw))
        gen = self._new_generation()
        state = {"fresh": None}

        def tick():
            if not self._alive(gen) or not c.winfo_exists():
                return
            fresh = self._feedback_fresh()
            if fresh != state["fresh"]:
                state["fresh"] = fresh
                self._dirty = True
            if self._step() or self._dirty:
                self._redraw()
            c.after(40, tick)

        tick()
        return c

    def _step(self) -> bool:
        moving = False
        for n in self.NAMES:
            if self.brake[n]:
                self.current[n] = 0.0
            diff = self.target[n] - self.current[n]
            if abs(diff) > 0.5:
                self.current[n] += diff * 0.2
                moving = True
            else:
                self.current[n] = self.target[n]
            if self.reversing[n]:
                moving = True  # пунктир реверса "бежит"
        return moving

    def _redraw(self):
        c = self._canvas
        if not _canvas_ok(c):
            return
        self._dirty = False
        c.delete("all")
        w, h = max(c.winfo_width(), 200), max(c.winfo_height(), 160)
        footer = 22
        area = h - footer
        # колёса по углам шасси (вид сверху, POS): B лев. перед, A лев. зад, C и D справа
        r = max(20, min(w * 0.17, area / 4 - 12))
        xs = (w * 0.27, w * 0.73)
        ys = (area * 0.26 + 2, area * 0.74)
        if xs[1] - xs[0] - 2 * r > 44:   # между передними колёсами есть место: подписать "перед"
            c.create_text(w / 2, ys[0] - 6, text="▲", fill=theme.TEXT_FAINT, font=theme.font(theme.FS_CAPTION))
            c.create_text(w / 2, ys[0] + 10, text="перед", fill=theme.TEXT_FAINT, font=theme.font(theme.FS_CAPTION))
        for n in self.NAMES:
            ix, iy = self.POS[n]
            self._draw_gauge(c, n, xs[ix], ys[iy], r)

        if self._feedback_fresh():
            source, color = "По данным платформы", theme.TEXT_MUTED
        else:
            source, color = "Нет связи — показ по командам", theme.WARNING
        c.create_text(10, h - footer / 2, anchor="w", fill=color, font=theme.font(theme.FS_CAPTION), text=source)
        if w >= 360:
            c.create_text(w - 10, h - footer / 2, anchor="e", fill=theme.TEXT_FAINT,
                          font=theme.font(theme.FS_CAPTION), text="левые A+B, правые C+D")

    def _draw_gauge(self, c, name, x, y, r):
        value = self.current[name]
        pct = min(abs(value), 255) / 255 * 100
        if self.brake[name]:
            color, state = theme.DANGER, "тормоз"
        elif self.reversing[name]:
            color, state = theme.WARNING, "реверс…"
        elif pct < 0.5:
            color, state = theme.TEXT_FAINT, "стоп"
        elif value > 0:
            color, state = theme.ACCENT, "вперёд"
        else:
            color, state = theme.ACCENT, "назад"

        box = (x - r, y - r, x + r, y + r)
        aw = max(5, int(r * 0.15))
        c.create_arc(*box, start=225, extent=-270, style="arc", outline=theme.BG_RAISED, width=aw)
        if self.brake[name]:
            c.create_arc(*box, start=225, extent=-270, style="arc", outline=theme.DANGER, width=aw)
        elif self.reversing[name]:
            spin = (time.time() * 240) % 360
            c.create_arc(*box, start=spin, extent=-300, style="arc", outline=theme.WARNING, width=4, dash=(6, 6))
        elif pct >= 0.5:
            c.create_arc(*box, start=225, extent=-270 * pct / 100, style="arc", outline=color, width=aw)

        big = max(theme.FS_BODY + 1, int(r * 0.42))
        c.create_text(x, y - r * 0.12, text=f"{pct:.0f}", fill=theme.TEXT_PRIMARY, font=theme.font(big, "bold"))
        arrow = "▲ " if value > 0.5 and not self.brake[name] else "▼ " if value < -0.5 and not self.brake[name] else ""
        c.create_text(x, y + r * 0.42, text=f"{arrow}{state}", fill=color if pct >= 0.5 or self.brake[name]
                      or self.reversing[name] else theme.TEXT_MUTED, font=theme.font(theme.FS_CAPTION, "bold"))
        c.create_text(x, y + r + 9, text=f"{name} · {self.SIDES[name]}", fill=theme.TEXT_MUTED,
                      font=theme.font(theme.FS_CAPTION))


# Гироскоп: авиагоризонт. Без данных: прибор в нуле и надпись "Нет данных":
# имитация на пульте оператора опасна: её можно принять за реальный крен.
class GyroPanel(PanelController):
    key = "gyro"
    title = "Гироскоп"
    default_popout_size = (340, 360)

    SKY = "#2f6aa0"
    SKY_DARK = "#24527d"
    GROUND = "#6d4a2b"
    GROUND_DARK = "#553920"
    SYMBOL = "#f2b134"
    STALE_S = 8.0   # пакет с датчиками приходит раз в ~3 с: 8 с без него = данные устарели

    def __init__(self):
        super().__init__()
        self.pitch = self.roll = 0.0          # то, что нарисовано (плавно)
        self._tp = self._tr = 0.0             # цель
        self.heading = 0.0
        self.heading_valid = False
        self.attitude_valid = False
        self._last_ts: float | None = None
        self._canvas = None

    def _stale(self) -> bool:
        return self._last_ts is None or time.time() - self._last_ts > self.STALE_S

    def set_attitude(self, pitch: float | None, roll: float | None, heading: float | None = None):
        """Реальные данные с платформы. None: датчика нет или он не работает."""
        self._last_ts = time.time()
        self.attitude_valid = pitch is not None and roll is not None
        self._tp, self._tr = (pitch, roll) if self.attitude_valid else (0.0, 0.0)
        self.heading_valid = heading is not None
        if heading is not None:
            self.heading = heading % 360

    def build(self, parent):
        c = tk.Canvas(parent, bg=theme.INSTRUMENT_BG, highlightthickness=0)
        c.pack(fill="both", expand=True)
        self._canvas = c
        gen = self._new_generation()
        state = {"stale": None}
        c.bind("<Configure>", _debounced(c, 30, self._redraw))

        def tick():
            if not self._alive(gen) or not c.winfo_exists():
                return
            tp, tr = (self._tp, self._tr) if self.attitude_valid and not self._stale() else (0.0, 0.0)
            dp, dr = tp - self.pitch, tr - self.roll
            if abs(dp) > 0.05 or abs(dr) > 0.05 or state["stale"] != self._stale():
                self.pitch += dp * 0.2
                self.roll += dr * 0.2
                state["stale"] = self._stale()
                self._redraw()
            c.after(33, tick)

        tick()
        return c

    @staticmethod
    def _clip(poly, hx, hy, nx, ny, keep_positive):
        """Отсечение многоугольника полуплоскостью (Сазерленд-Ходжман)."""
        def side(p):
            v = (p[0] - hx) * nx + (p[1] - hy) * ny
            return v if keep_positive else -v

        out = []
        for i in range(len(poly)):
            cur, prev = poly[i], poly[i - 1]
            sc, sp = side(cur), side(prev)
            if sc >= 0:
                if sp < 0:
                    t = sp / (sp - sc)
                    out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
                out.append(cur)
            elif sp >= 0:
                t = sp / (sp - sc)
                out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
        return out

    def _redraw(self):
        c = self._canvas
        if not _canvas_ok(c):
            return
        c.delete("all")
        w, h = max(c.winfo_width(), 140), max(c.winfo_height(), 140)
        footer = 40
        R = max(36, min(w - 16, h - footer - 12) / 2)
        cx, cy = w / 2, (h - footer) / 2 + 4
        r = R * 0.86
        k = r / 32  # пикселей на градус тангажа
        stale = self._stale()
        live = self.attitude_valid and not stale

        a = math.radians(self.roll)
        nx, ny = -math.sin(a), -math.cos(a)
        dx, dy = math.cos(a), -math.sin(a)
        hx, hy = cx - nx * self.pitch * k, cy - ny * self.pitch * k

        c.create_oval(cx - R, cy - R, cx + R, cy + R, fill=theme.INSTRUMENT_BG, outline=theme.INSTRUMENT_EDGE, width=2)
        circle = [(cx + r * math.cos(t * math.pi / 36), cy + r * math.sin(t * math.pi / 36)) for t in range(72)]
        sky = self._clip(circle, hx, hy, nx, ny, True)
        ground = self._clip(circle, hx, hy, nx, ny, False)
        sky_c, ground_c = (self.SKY, self.GROUND) if live else ("#2a3138", "#23292f")   # без данных: серый прибор
        if len(sky) >= 3:
            c.create_polygon([v for p in sky for v in p], fill=sky_c, outline="")
        if len(ground) >= 3:
            c.create_polygon([v for p in ground for v in p], fill=ground_c, outline="")

        dist = abs(self.pitch * k)
        if dist < r:
            half = math.sqrt(r * r - dist * dist)
            c.create_line(hx - dx * half, hy - dy * half, hx + dx * half, hy + dy * half, fill="#ffffff", width=2)

        if live:
            for p in range(-30, 31, 10):
                if p == 0:
                    continue
                off = (p - self.pitch) * k
                px, py = cx + nx * off, cy + ny * off
                if math.hypot(px - cx, py - cy) > r * 0.72:
                    continue
                ln = r * 0.26
                c.create_line(px - dx * ln, py - dy * ln, px + dx * ln, py + dy * ln, fill="#ffffff", width=1)
            for deg in (-60, -30, -10, 0, 10, 30, 60):
                t = math.radians(deg - 90)
                ln = R * (0.12 if deg % 30 == 0 else 0.07)
                x1, y1 = cx + (r + 2) * math.cos(t), cy + (r + 2) * math.sin(t)
                x2, y2 = cx + (r + 2 + ln) * math.cos(t), cy + (r + 2 + ln) * math.sin(t)
                c.create_line(x1, y1, x2, y2, fill="#ffffff" if deg else self.SYMBOL, width=2)

        s = r
        for sgn in (-1, 1):
            wing = [(cx + sgn * s * 0.6, cy), (cx + sgn * s * 0.22, cy), (cx + sgn * s * 0.13, cy + s * 0.09)]
            c.create_line(*[v for p in wing for v in p], fill=self.SYMBOL, width=4, capstyle="round",
                          joinstyle="round")
        c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=self.SYMBOL, outline="")

        if self._last_ts is None:
            msg, col = "Нет данных", theme.INSTRUMENT_MUTED
        elif stale:
            msg, col = "Данные устарели", theme.WARNING
        elif not self.attitude_valid:
            msg, col = "Гироскоп не работает", theme.DANGER
        else:
            msg = None
        if msg:
            c.create_text(cx, cy - r * 0.45, text=msg, fill=col, font=theme.font(theme.FS_BODY, "bold"))

        att = live
        hdg = self.heading_valid and not stale
        readouts = (("Тангаж", f"{self.pitch:+.0f}°" if att else "—"),
                    ("Крен", f"{self.roll:+.0f}°" if att else "—"),
                    ("Курс", f"{self.heading:03.0f}°" if hdg else "—"))
        col_w = w / 3
        for i, (label, value) in enumerate(readouts):
            x = col_w * i + col_w / 2
            c.create_text(x, h - footer + 6, text=label, fill=theme.INSTRUMENT_MUTED,
                          font=theme.font(theme.FS_CAPTION))
            c.create_text(x, h - 10, text=value, fill=theme.INSTRUMENT_TEXT, font=theme.font(theme.FS_VALUE, "bold"))
