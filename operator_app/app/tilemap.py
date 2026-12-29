"""Тайлы карты в проекции Web Mercator. Загрузка в фоне с дисковым кэшем."""
from __future__ import annotations

import math
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

try:
    from PIL import Image, ImageTk   # noqa: F401
    HAVE_PIL = True
except Exception:   # Pillow не установлен
    HAVE_PIL = False

TILE = 256
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tiles")
USER_AGENT = "platformTX/1.0 (operator console; tkinter)"
FETCH_TIMEOUT_S = 5
OFFLINE_BACKOFF_S = 20
MAX_DOWNLOAD_TILES = 3000
DOWNLOAD_RATE = 6          # плиток в секунду при «Скачать район»


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    url: str          # {z} {x} {y}
    ext: str
    max_zoom: int
    attribution: str
    needs_pil: bool


SOURCES = {
    "sat": Source("sat", "Спутник",
                  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                  "jpg", 19, "Снимки: Esri, Maxar, Earthstar Geographics", True),
    "osm": Source("osm", "Схема", "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                  "png", 19, "© участники OpenStreetMap", False),
}
# Для проверки без интернета: PLATFORMTX_TILE_URL=http://127.0.0.1:8000/{z}/{x}/{y}.png
_test_url = os.environ.get("PLATFORMTX_TILE_URL")
if _test_url:
    SOURCES = {k: Source(s.key, s.title, _test_url, "png", s.max_zoom, s.attribution, False)
               for k, s in SOURCES.items()}


# Web Mercator
def latlon_to_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Географические координаты -> пиксели мира на уровне z."""
    lat = max(-85.0511, min(85.0511, lat))
    n = TILE * (2 ** z)
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def px_to_latlon(x: float, y: float, z: int) -> tuple[float, float]:
    n = TILE * (2 ** z)
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def meters_per_px(lat: float, z: int) -> float:
    return 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)


def tiles_in_box(lat1, lon1, lat2, lon2, z) -> list[tuple[int, int, int]]:
    x1, y1 = latlon_to_px(max(lat1, lat2), min(lon1, lon2), z)
    x2, y2 = latlon_to_px(min(lat1, lat2), max(lon1, lon2), z)
    return [(z, x, y) for x in range(int(x1 // TILE), int(x2 // TILE) + 1)
            for y in range(int(y1 // TILE), int(y2 // TILE) + 1)]


# хранилище плиток
class TileStore:
    """Дисковый кэш тайлов с очередью фоновых запросов."""

    def __init__(self, cache_dir: str = CACHE_DIR, workers: int = 2):
        self.cache_dir = cache_dir
        self._want: "queue.LifoQueue" = queue.LifoQueue()   # свежие запросы: первыми
        self._queued: set = set()
        self._ready: "queue.Queue" = queue.Queue()          # (source, z, x, y): плитка появилась на диске
        self._missing: dict = {}                            # плитки, которых нет на сервере -> время
        self._lock = threading.Lock()
        self.offline_until = 0.0
        self.last_error = ""
        self._stop = threading.Event()
        self.download: dict | None = None                   # прогресс «Скачать район»
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    # -- пути и состояние --
    def path(self, src: Source, z: int, x: int, y: int) -> str:
        return os.path.join(self.cache_dir, src.key, str(z), str(x), f"{y}.{src.ext}")

    def online(self) -> bool:
        return time.time() >= self.offline_until

    def has(self, src: Source, z, x, y) -> bool:
        return os.path.exists(self.path(src, z, x, y))

    def request(self, src: Source, z: int, x: int, y: int):
        """Попросить плитку в фоне (если её нет на диске)."""
        key = (src.key, z, x, y)
        n = 2 ** z
        if not (0 <= x < n and 0 <= y < n) or z > src.max_zoom:
            return
        with self._lock:
            if key in self._queued or time.time() - self._missing.get(key, 0) < 300:
                return
            self._queued.add(key)
        self._want.put((src, z, x, y))

    def pop_ready(self) -> list:
        out = []
        while True:
            try:
                out.append(self._ready.get_nowait())
            except queue.Empty:
                return out

    # -- сеть --
    def _fetch(self, src: Source, z, x, y) -> bool:
        """Скачать одну плитку на диск. True: плитка есть на диске."""
        dest = self.path(src, z, x, y)
        if os.path.exists(dest):
            return True
        if not self.online():
            return False
        url = src.url.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
                data = r.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                with self._lock:
                    self._missing[(src.key, z, x, y)] = time.time()
                return False
            self._go_offline(f"HTTP {exc.code}")
            return False
        except Exception as exc:
            self._go_offline(str(exc)[:80])
            return False
        if len(data) < 64:
            return False
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        return True

    def _go_offline(self, why: str):
        self.offline_until = time.time() + OFFLINE_BACKOFF_S
        self.last_error = why

    def _worker(self):
        while not self._stop.is_set():
            try:
                src, z, x, y = self._want.get(timeout=0.5)
            except queue.Empty:
                continue
            key = (src.key, z, x, y)
            ok = self._fetch(src, z, x, y)
            with self._lock:
                self._queued.discard(key)
            if ok:
                self._ready.put(key)

    # -- «Скачать район» --
    def plan_download(self, src: Source, lat1, lon1, lat2, lon2, z_from: int, z_to: int) -> list:
        tiles = []
        for z in range(z_from, min(z_to, src.max_zoom) + 1):
            tiles += [t for t in tiles_in_box(lat1, lon1, lat2, lon2, z) if not self.has(src, *t)]
        return tiles

    def start_download(self, src: Source, tiles: list):
        if self.download and self.download.get("running"):
            return
        state = {"running": True, "done": 0, "total": len(tiles), "failed": 0, "cancel": False,
                 "source": src.title}
        self.download = state

        def run():
            for z, x, y in tiles:
                if state["cancel"]:
                    break
                if not self.online():
                    time.sleep(1)
                    if not self.online():
                        state["failed"] += 1
                        state["done"] += 1
                        continue
                t0 = time.time()
                if self._fetch(src, z, x, y):
                    self._ready.put((src.key, z, x, y))
                else:
                    state["failed"] += 1
                state["done"] += 1
                time.sleep(max(0.0, 1.0 / DOWNLOAD_RATE - (time.time() - t0)))
            state["running"] = False
            state["finished_at"] = time.time()

        threading.Thread(target=run, daemon=True).start()

    def cancel_download(self):
        if self.download:
            self.download["cancel"] = True

    def disk_usage_mb(self) -> float:
        total = 0
        for root, _dirs, files in os.walk(self.cache_dir):
            total += sum(os.path.getsize(os.path.join(root, f)) for f in files)
        return total / 1e6


_STORE: TileStore | None = None


def store() -> TileStore:
    """Одно хранилище на всё приложение (панель пересоздаётся при выносе/скрытии)."""
    global _STORE
    if _STORE is None:
        _STORE = TileStore()
    return _STORE
