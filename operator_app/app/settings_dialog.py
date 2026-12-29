"""Настройка профилей, клавиш и оформления пульта."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import theme
from .settings import Settings, export_profile, import_profiles
from .settings import save as save_settings

# клавиши-модификаторы сами по себе бесполезны как бинд: при захвате их пропускаем,
# ждём содержательную клавишу
_IGNORED_KEYSYMS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock"}


def _secondary_button(master, text, command, width):
    return theme.RoundButton(master, text, command=command, width=width, height=30, radius=5,
                             bg=theme.BG_RAISED, hover=theme.BORDER_STRONG, fg=theme.TEXT_PRIMARY,
                             deskbg=theme.BG_CARD)


class _NameDialog(tk.Toplevel):
    """Ввод имени профиля."""

    def __init__(self, master, title: str, initial: str = ""):
        super().__init__(master)
        self.title(title)
        self.configure(bg=theme.BG_CARD)
        self.resizable(False, False)
        self.transient(master)
        theme.set_titlebar_theme(self, theme.CURRENT == "dark")
        self.result: str | None = None

        tk.Label(self, text="Имя профиля", bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                 font=theme.font(theme.FS_CAPTION)).pack(anchor="w", padx=16, pady=(14, 4))
        self._var = tk.StringVar(value=initial)
        entry = ttk.Entry(self, textvariable=self._var, width=34, font=theme.font(theme.FS_BODY))
        entry.pack(padx=16)
        entry.select_range(0, "end")
        entry.focus_set()

        row = tk.Frame(self, bg=theme.BG_CARD)
        row.pack(fill="x", padx=16, pady=14)
        theme.RoundButton(row, "OK", command=self._ok, width=90, height=30, radius=5,
                           deskbg=theme.BG_CARD).pack(side="right")
        _secondary_button(row, "Отмена", self.destroy, 90).pack(side="right", padx=8)

        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.grab_set()

    def _ok(self):
        name = self._var.get().strip()
        if name:
            self.result = name
            self.destroy()

    @staticmethod
    def ask(master, title, initial="") -> str | None:
        dlg = _NameDialog(master, title, initial)
        master.wait_window(dlg)
        return dlg.result


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, settings: Settings, on_apply):
        super().__init__(master)
        self.title("Параметры")
        self.configure(bg=theme.BG_CARD)
        self.geometry("640x640")
        self.minsize(500, 480)
        theme.set_titlebar_theme(self, theme.CURRENT == "dark")
        self.transient(master)

        self._settings = settings.copy()
        self._on_apply = on_apply
        self._rows: list = []
        self._capture_target = None  # строка бинда, ждущая следующего нажатия

        self._build()
        self._load_profile_into_form()
        self.bind("<KeyPress>", self._maybe_capture_key)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.update_idletasks()
        self.grab_set()
        self.focus_set()

    def _box(self, title, hint: str = "", expand=False):
        """Группа настроек с заголовком и пояснением."""
        box = tk.Frame(self, bg=theme.BG_CARD)
        box.pack(fill="both" if expand else "x", expand=expand, padx=16, pady=(14, 0))
        tk.Label(box, text=title, bg=theme.BG_CARD, fg=theme.TEXT_PRIMARY,
                 font=theme.font(theme.FS_VALUE, "bold"), anchor="w").pack(fill="x")
        if hint:
            tk.Label(box, text=hint, bg=theme.BG_CARD, fg=theme.TEXT_MUTED, justify="left", anchor="w",
                     font=theme.font(theme.FS_CAPTION), wraplength=590).pack(fill="x", pady=(2, 0))
        return box

    def _build(self):
        # низ
        # низ создаётся первым и прижимается вниз: иначе на экране 768 px список
        # клавиш забирал бы всё место и кнопки «Сохранить» уходили за край окна
        bottom = tk.Frame(self, bg=theme.BG_CARD)
        bottom.pack(side="bottom", fill="x", padx=16, pady=12)
        tk.Frame(self, bg=theme.BORDER, height=1).pack(side="bottom", fill="x")
        _secondary_button(bottom, "Импорт профиля", self._import_profile, 140).pack(side="left")
        _secondary_button(bottom, "Экспорт профиля", self._export_profile, 146).pack(side="left", padx=8)
        _secondary_button(bottom, "Отмена", self.destroy, 90).pack(side="right", padx=(8, 0))
        theme.RoundButton(bottom, "Сохранить", command=self._save, width=120, height=30, radius=5,
                           deskbg=theme.BG_CARD).pack(side="right")

        # профиль
        prof_box = self._box("Профиль", "У каждого профиля своя тема, свои клавиши и своя раскладка панелей.")
        row = tk.Frame(prof_box, bg=theme.BG_CARD)
        row.pack(fill="x", pady=8)
        self._profile_var = tk.StringVar(value=self._settings.active)
        self._profile_combo = ttk.Combobox(row, textvariable=self._profile_var, state="readonly", width=24,
                                           font=theme.font(theme.FS_BODY))
        self._profile_combo.pack(side="left")
        self._profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        _secondary_button(row, "Новый", self._new_profile, 80).pack(side="left", padx=(8, 0))
        _secondary_button(row, "Переименовать", self._rename_profile, 124).pack(side="left", padx=(6, 0))
        theme.RoundButton(row, "Удалить", command=self._delete_profile, width=84, height=30, radius=5,
                           bg=theme.BG_RAISED, hover=theme.DANGER, fg=theme.TEXT_PRIMARY,
                           deskbg=theme.BG_CARD).pack(side="left", padx=(6, 0))
        self._layout_hint = tk.Label(prof_box, text="", bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                                     font=theme.font(theme.FS_CAPTION), anchor="w")
        self._layout_hint.pack(fill="x")

        # тема
        theme_box = self._box("Тема", "«День» — высокий контраст для работы на солнце. «Ночь» — тёмная, не слепит.")
        self._theme_var = tk.StringVar()
        theme_row = tk.Frame(theme_box, bg=theme.BG_CARD)
        theme_row.pack(fill="x", pady=8)
        for value, label in (("dark", "Ночь"), ("light", "День"), ("system", "Как в Windows")):
            tk.Radiobutton(theme_row, text=label, value=value, variable=self._theme_var,
                            bg=theme.BG_CARD, fg=theme.TEXT_PRIMARY, selectcolor=theme.BG_FIELD,
                            activebackground=theme.BG_CARD, activeforeground=theme.TEXT_PRIMARY,
                            highlightthickness=0, font=theme.font(theme.FS_BODY)).pack(side="left", padx=(0, 16))

        # бинды
        binds_box = self._box(
            "Клавиши",
            "Работают, когда включены клавиши (кнопка в панели «Управление»). Esc — аварийный стоп всегда.\n"
            "Команды: DRIVE:FWD, DRIVE:BACK, DRIVE:LEFT, DRIVE:RIGHT, DRIVE:PIVOTL, DRIVE:PIVOTR — езда, пока "
            "клавиша нажата; STOP, BRAKE, ESTOP; SPEED:+10, SPEED:-10, SPEED:60 — скорость; любая команда "
            "платформы (MOVE:FWD:30, CAL:GYRO, BEEP …).", expand=True)
        header = tk.Frame(binds_box, bg=theme.BG_CARD)
        header.pack(fill="x", pady=(8, 2))
        tk.Label(header, text="Клавиша", bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                 font=theme.font(theme.FS_CAPTION), width=20, anchor="w").pack(side="left")
        tk.Label(header, text="Команда", bg=theme.BG_CARD, fg=theme.TEXT_MUTED,
                 font=theme.font(theme.FS_CAPTION), anchor="w").pack(side="left", padx=(4, 0))

        list_wrap = tk.Frame(binds_box, bg=theme.BG_CARD)
        list_wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(list_wrap, bg=theme.BG_CARD, highlightthickness=0)
        vbar = ttk.Scrollbar(list_wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        vbar.pack(side="right", fill="y")
        self._rows_host = tk.Frame(canvas, bg=theme.BG_CARD)
        self._rows_window = canvas.create_window(0, 0, window=self._rows_host, anchor="nw")
        self._rows_host.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(self._rows_window, width=e.width))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        _secondary_button(binds_box, "Добавить клавишу", lambda: self._add_row("", ""), 150).pack(anchor="w", pady=8)

    # профиль <-> форма
    def _refresh_profile_list(self):
        self._profile_combo["values"] = list(self._settings.profiles.keys())
        self._profile_var.set(self._settings.active)

    def _load_profile_into_form(self):
        self._refresh_profile_list()
        p = self._settings.profile
        self._theme_var.set(p.theme)
        self._reload_rows(p.keybinds)
        self._layout_hint.config(text="Раскладка панелей: " + ("сохранённая" if p.layout else "по умолчанию")
                                 + ". Сбросить — меню ☰ слева вверху.")

    def _store_form_into_profile(self):
        p = self._settings.profile
        p.theme = self._theme_var.get()
        p.keybinds = self._collect_keybinds()

    def _on_profile_selected(self, _event=None):
        name = self._profile_var.get()
        if name == self._settings.active:
            return
        self._store_form_into_profile()
        self._settings.active = name
        self._load_profile_into_form()

    def _new_profile(self):
        self._store_form_into_profile()
        name = _NameDialog.ask(self, "Новый профиль", self._settings.unique_name(f"{self._settings.active} — копия"))
        if not name:
            return
        name = self._settings.unique_name(name)
        self._settings.profiles[name] = self._settings.profile.copy()  # новый = копия текущего
        self._settings.active = name
        self._load_profile_into_form()

    def _rename_profile(self):
        old = self._settings.active
        name = _NameDialog.ask(self, "Переименовать профиль", old)
        if not name or name == old:
            return
        if name in self._settings.profiles:
            messagebox.showwarning("Профиль", f"Профиль «{name}» уже есть.", parent=self)
            return
        self._store_form_into_profile()
        # сохраняем порядок профилей в списке
        self._settings.profiles = {(name if k == old else k): v for k, v in self._settings.profiles.items()}
        self._settings.active = name
        self._load_profile_into_form()

    def _delete_profile(self):
        if len(self._settings.profiles) <= 1:
            messagebox.showinfo("Профиль", "Это единственный профиль — удалить его нельзя.", parent=self)
            return
        name = self._settings.active
        if not messagebox.askyesno("Удалить профиль", f"Удалить профиль «{name}»?", parent=self):
            return
        del self._settings.profiles[name]
        self._settings.active = next(iter(self._settings.profiles))
        self._load_profile_into_form()

    # строки биндов
    def _add_row(self, key: str, cmd: str):
        row = tk.Frame(self._rows_host, bg=theme.BG_CARD)
        row.pack(fill="x", pady=2)

        key_var = tk.StringVar(value=key)
        key_btn = theme.RoundButton(row, key or "нажмите клавишу…", command=None, width=170, height=26,
                                     radius=6, bg=theme.BG_FIELD, hover=theme.BORDER, fg=theme.TEXT_PRIMARY,
                                     deskbg=theme.BG_CARD, font=theme.mono(theme.FS_BODY))
        key_btn.pack(side="left", padx=(0, 6))

        cmd_var = tk.StringVar(value=cmd)
        entry = ttk.Entry(row, textvariable=cmd_var, font=theme.mono(theme.FS_BODY))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        entry_data = {"row": row, "key_var": key_var, "cmd_var": cmd_var, "key_btn": key_btn}
        key_btn.command = lambda d=entry_data: self._arm_capture(d)

        del_btn = theme.RoundButton(row, "✕", command=lambda d=entry_data: self._remove_row(d),
                                     width=26, height=26, radius=6, bg=theme.BG_RAISED,
                                     hover=theme.DANGER, fg=theme.TEXT_PRIMARY, deskbg=theme.BG_CARD)
        del_btn.pack(side="left")

        self._rows.append(entry_data)

    def _remove_row(self, entry_data: dict):
        if self._capture_target is entry_data:
            self._capture_target = None
        entry_data["row"].destroy()
        if entry_data in self._rows:
            self._rows.remove(entry_data)

    def _arm_capture(self, entry_data: dict):
        self._capture_target = entry_data
        entry_data["key_btn"].set_text("нажмите клавишу…")
        self.focus_set()

    def _maybe_capture_key(self, event):
        if not self._capture_target:
            return
        if event.keysym in _IGNORED_KEYSYMS:
            return
        entry_data = self._capture_target
        entry_data["key_var"].set(event.keysym)
        entry_data["key_btn"].set_text(event.keysym)
        self._capture_target = None

    def _reload_rows(self, keybinds: dict):
        self._capture_target = None
        for entry_data in list(self._rows):
            entry_data["row"].destroy()
        self._rows.clear()
        for key, cmd in keybinds.items():
            self._add_row(key, cmd)

    def _collect_keybinds(self) -> dict:
        result = {}
        for entry_data in self._rows:
            key = entry_data["key_var"].get().strip()
            cmd = entry_data["cmd_var"].get().strip()
            if key and cmd:
                result[key] = cmd
        return result

    # сохранить / импорт / экспорт
    def _save(self):
        self._store_form_into_profile()
        try:
            save_settings(self._settings)
        except Exception as exc:
            messagebox.showerror("Параметры", f"Не удалось сохранить settings.json:\n{exc}", parent=self)
            return
        self._on_apply(self._settings)
        self.destroy()

    def _import_profile(self):
        path = filedialog.askopenfilename(title="Импорт профиля",
                                          filetypes=[("JSON", "*.json"), ("Все файлы", "*.*")], parent=self)
        if not path:
            return
        try:
            imported = import_profiles(path)
        except Exception as exc:
            messagebox.showerror("Импорт профиля", f"Не удалось прочитать файл:\n{exc}", parent=self)
            return
        self._store_form_into_profile()
        last = None
        for name, profile in imported.items():
            last = self._settings.unique_name(name)   # существующие профили не перезаписываем
            self._settings.profiles[last] = profile
        self._settings.active = last
        self._load_profile_into_form()
        messagebox.showinfo("Импорт профиля",
                            f"Добавлено профилей: {len(imported)}. Выбран «{last}».\n"
                            "Нажмите «Сохранить», чтобы применить.", parent=self)

    def _export_profile(self):
        self._store_form_into_profile()
        name = self._settings.active
        path = filedialog.asksaveasfilename(title="Экспорт профиля", defaultextension=".json",
                                            initialfile=f"{name}.json", filetypes=[("JSON", "*.json")], parent=self)
        if not path:
            return
        try:
            export_profile(name, self._settings.profile, path)
        except Exception as exc:
            messagebox.showerror("Экспорт профиля", f"Не удалось сохранить файл:\n{exc}", parent=self)
            return
        messagebox.showinfo("Экспорт профиля", f"Профиль «{name}» сохранён:\n{path}", parent=self)
