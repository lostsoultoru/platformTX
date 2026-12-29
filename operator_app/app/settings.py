"""Профили пульта. При загрузке старого формата создаётся один профиль."""
from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings.json")
DEFAULT_PROFILE = "Основной"

# Бинды по умолчанию: DRIVE:<направление>, езда, пока клавиша зажата (см. app/drive.py),
# скорость: ползунок панели «Управление». W A S D работают и в русской раскладке.
DEFAULT_KEYBINDS = {
    "Up": "DRIVE:FWD",
    "Down": "DRIVE:BACK",
    "Left": "DRIVE:LEFT",
    "Right": "DRIVE:RIGHT",
    "w": "DRIVE:FWD",
    "s": "DRIVE:BACK",
    "a": "DRIVE:LEFT",
    "d": "DRIVE:RIGHT",
    "q": "DRIVE:PIVOTL",
    "e": "DRIVE:PIVOTR",
    "space": "STOP",
    "b": "BRAKE",
    "bracketleft": "SPEED:-10",
    "bracketright": "SPEED:+10",
}
# Миграция стандартных клавиш MOVE на управление с удержанием.
_OLD_DEFAULT_KEYBINDS = {
    "Up": "MOVE:FWD:50",
    "Down": "MOVE:BACK:50",
    "Left": "MOVE:LEFT:50",
    "Right": "MOVE:RIGHT:50",
}


def _migrate_keybinds(kb: dict) -> dict:
    # профиль без клавиш скорости: добавить [ и ] (если они ничем не заняты)
    if not any(v.upper().startswith("SPEED:") for v in kb.values()):
        kb = dict(kb)
        kb.setdefault("bracketleft", "SPEED:-10")
        kb.setdefault("bracketright", "SPEED:+10")
    # профиль уже на DRIVE, но без разворота на месте: добавить Q / E
    if any(v.upper().startswith("DRIVE:") for v in kb.values()) and \
            not any("PIVOT" in v.upper() for v in kb.values()):
        kb = dict(kb)
        kb.setdefault("q", "DRIVE:PIVOTL")
        kb.setdefault("e", "DRIVE:PIVOTR")
    if not any(kb.get(k) == v for k, v in _OLD_DEFAULT_KEYBINDS.items()):
        return kb
    kb = dict(kb)
    for k, v in _OLD_DEFAULT_KEYBINDS.items():
        if kb.get(k) == v:
            kb[k] = DEFAULT_KEYBINDS[k]
    for k, v in DEFAULT_KEYBINDS.items():
        kb.setdefault(k, v)
    return kb

VALID_THEMES = ("dark", "light", "system")


@dataclass
class Profile:
    theme: str = "dark"
    keybinds: dict = field(default_factory=lambda: dict(DEFAULT_KEYBINDS))
    layout: dict | None = None   # раскладка панелей (см. docking.Dashboard.export_layout)

    def to_dict(self) -> dict:
        d = {"theme": self.theme, "keybinds": dict(self.keybinds)}
        if self.layout:
            d["layout"] = copy.deepcopy(self.layout)
        return d

    @staticmethod
    def from_dict(d: dict) -> "Profile":
        p = Profile()
        theme = d.get("theme", "dark")
        p.theme = theme if theme in VALID_THEMES else "dark"
        kb = d.get("keybinds")
        if isinstance(kb, dict):
            p.keybinds = _migrate_keybinds({str(k): str(v) for k, v in kb.items()})
        layout = d.get("layout")
        p.layout = copy.deepcopy(layout) if isinstance(layout, dict) else None
        return p

    def copy(self) -> "Profile":
        return Profile.from_dict(self.to_dict())


class Settings:
    """Профили и параметры активного профиля."""

    def __init__(self, profiles: dict | None = None, active: str | None = None):
        self.profiles: dict[str, Profile] = profiles or {DEFAULT_PROFILE: Profile()}
        self.active = active if active in self.profiles else next(iter(self.profiles))

    # активный профиль
    @property
    def profile(self) -> Profile:
        return self.profiles[self.active]

    @property
    def theme(self) -> str:
        return self.profile.theme

    @theme.setter
    def theme(self, value: str):
        self.profile.theme = value

    @property
    def keybinds(self) -> dict:
        return self.profile.keybinds

    @keybinds.setter
    def keybinds(self, value: dict):
        self.profile.keybinds = value

    @property
    def layout(self) -> dict | None:
        return self.profile.layout

    @layout.setter
    def layout(self, value: dict | None):
        self.profile.layout = value

    # операции с профилями
    def unique_name(self, base: str) -> str:
        name, i = base, 2
        while name in self.profiles:
            name = f"{base} ({i})"
            i += 1
        return name

    def copy(self) -> "Settings":
        return Settings({k: p.copy() for k, p in self.profiles.items()}, self.active)

    # сериализация
    def to_dict(self) -> dict:
        return {"active": self.active, "profiles": {k: p.to_dict() for k, p in self.profiles.items()}}

    @staticmethod
    def from_dict(d: dict) -> "Settings":
        raw = d.get("profiles")
        if isinstance(raw, dict) and raw:
            profiles = {str(k): Profile.from_dict(v) for k, v in raw.items() if isinstance(v, dict)}
            if profiles:
                return Settings(profiles, d.get("active"))
        # старый формат без профилей
        return Settings({DEFAULT_PROFILE: Profile.from_dict(d)})


def load(path: str = DEFAULT_PATH) -> Settings:
    """При ошибке чтения возвращает настройки по умолчанию."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return Settings.from_dict(data) if isinstance(data, dict) else Settings()
    except Exception:
        return Settings()


def save(settings: Settings, path: str = DEFAULT_PATH) -> None:
    tmp = path + ".tmp"   # пишем во временный файл и подменяем: сбой посреди записи не испортит настройки
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings.to_dict(), f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# импорт/экспорт одного профиля
def export_profile(name: str, profile: Profile, path: str) -> None:
    data = {"profile": name, **profile.to_dict()}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def import_profiles(path: str) -> dict[str, Profile]:
    """Профили из файла: экспорт одного профиля, весь settings.json или старый формат."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("файл не похож на конфигурацию platformTX (ожидался JSON-объект)")
    if isinstance(data.get("profiles"), dict):
        result = Settings.from_dict(data).profiles
    elif any(k in data for k in ("theme", "keybinds", "layout")):
        result = {str(data.get("profile") or "Импорт"): Profile.from_dict(data)}
    else:
        raise ValueError("в файле нет ни темы, ни биндов, ни раскладки")
    return result
