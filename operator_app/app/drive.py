"""Управление тягой левого и правого бортов.

При удержании клавиши команда D повторяется каждые REPEAT_MS.
Без обновления в течение секунды Mega снижает тягу до нуля."""
from __future__ import annotations

from typing import Callable

DIRECTIONS = ("FWD", "BACK", "LEFT", "RIGHT", "PIVOTL", "PIVOTR")

REPEAT_MS = 250          # повтор команды, пока клавиша зажата (lease платформы 1 с: переживёт 3 потери)
RELEASE_DEBOUNCE_MS = 40 # X11 при автоповторе шлёт пары Release/Press: их не считаем отпусканием
TURN_RATIO = 0.6         # на дуге внутреннее колесо медленнее на 60 %
PIVOT_RATIO = 0.7        # разворот на месте: 70 % от выбранной скорости
PIVOT_ON_TURN = True     # A / D = разворот на месте (False: дуга вперёд)
PIVOT_MIN_PCT = 40       # разворот на месте слабее этого не трогается: колёса только жужжат
ARC_MIN_PCT = 50         # поворот дугой: внешнему колесу нужна сила, иначе оно просто жужжит
ARC_INNER = 0.15         # внутреннее колесо на дуге: 15 % от внешнего (крутой поворот)


def mix(held: set, speed: int) -> tuple[int, int]:
    """Набор зажатых направлений + скорость 0..100 -> газ (левый, правый) -100..100."""
    fwd = ("FWD" in held) - ("BACK" in held)
    turn = ("RIGHT" in held) - ("LEFT" in held)
    speed = max(0, min(100, int(speed)))
    if fwd and turn:
        outer, inner = speed, round(speed * (1 - TURN_RATIO))
        l, r = (outer, inner) if turn > 0 else (inner, outer)
        return fwd * l, fwd * r
    if fwd:
        return fwd * speed, fwd * speed
    if turn and PIVOT_ON_TURN:
        held = held | {"PIVOTR" if turn > 0 else "PIVOTL"}
        turn = 0
    if turn:   # поворот дугой вперёд
        outer = max(speed, ARC_MIN_PCT) if speed else 0
        inner = round(outer * ARC_INNER)
        return (outer, inner) if turn > 0 else (inner, outer)
    pivot = ("PIVOTR" in held) - ("PIVOTL" in held)
    if pivot:
        p = max(round(speed * PIVOT_RATIO), PIVOT_MIN_PCT) if speed else 0
        return pivot * p, -pivot * p
    return 0, 0


class DriveController:
    def __init__(self, tk_root, send: Callable[[str], bool], get_speed: Callable[[], int],
                 on_change: Callable[[int, int], None] | None = None):
        """send(cmd) -> True, если команда ушла в порт; get_speed() -> 0..100."""
        self._root = tk_root
        self._send = send
        self._get_speed = get_speed
        self._on_change = on_change
        self._held: dict[str, set] = {}       # направление -> кто держит (клавиши/кнопки)
        self._pending_release: dict = {}      # (источник, направление) -> after id
        self._last: tuple[int, int] = (0, 0)
        self._repeat_after = None

    # нажатия
    def press(self, direction: str, source: str = "key"):
        direction = direction.upper()
        if direction not in DIRECTIONS:
            return
        pend = self._pending_release.pop((source, direction), None)
        if pend is not None:
            self._root.after_cancel(pend)    # это был автоповтор, а не отпускание
        holders = self._held.setdefault(direction, set())
        if source in holders:
            return
        holders.add(source)
        self._update()

    def release(self, direction: str, source: str = "key", debounce: bool = True):
        direction = direction.upper()
        key = (source, direction)
        if key in self._pending_release:
            return
        if not debounce:
            self._do_release(source, direction)
            return
        self._pending_release[key] = self._root.after(
            RELEASE_DEBOUNCE_MS, lambda: self._do_release(source, direction))

    def _do_release(self, source: str, direction: str):
        self._pending_release.pop((source, direction), None)
        holders = self._held.get(direction)
        if holders and source in holders:
            holders.discard(source)
            self._update()

    def release_all(self):
        """Отпускает все направления и отменяет повторы."""
        for after_id in self._pending_release.values():
            self._root.after_cancel(after_id)
        self._pending_release.clear()
        was_moving = self._last != (0, 0) or any(self._held.values())
        self._held.clear()
        if was_moving:
            self._update(force=True)

    def speed_changed(self):
        if self.active:
            self._update()

    @property
    def active(self) -> bool:
        return any(self._held.values())

    @property
    def held(self) -> set:
        return {d for d, holders in self._held.items() if holders}

    # отправка
    def _update(self, force: bool = False):
        lr = mix(self.held, self._get_speed())
        if lr != self._last or force:
            self._emit(lr)
        if lr != (0, 0):
            self._schedule_repeat()
        else:
            self._cancel_repeat()

    def _emit(self, lr: tuple[int, int]):
        if self._send(f"D:{lr[0]}:{lr[1]}"):
            changed = lr != self._last
            self._last = lr
            if changed and self._on_change:   # повторы раз в REPEAT_MS в консоль не пишем
                self._on_change(*lr)

    def _schedule_repeat(self):
        if self._repeat_after is None:
            self._repeat_after = self._root.after(REPEAT_MS, self._repeat)

    def _cancel_repeat(self):
        if self._repeat_after is not None:
            self._root.after_cancel(self._repeat_after)
            self._repeat_after = None

    def _repeat(self):
        self._repeat_after = None
        lr = mix(self.held, self._get_speed())
        if lr == (0, 0):
            if self._last != (0, 0):
                self._emit(lr)
            return
        self._emit(lr)
        self._schedule_repeat()
