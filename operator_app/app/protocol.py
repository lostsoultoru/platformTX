"""Строковый протокол между приложением и Nano, 9600 8N1.

CMD передаёт команду, SENT и LOST содержат номер запроса.
TLM содержит ответ и телеметрию, LINK содержит статистику за 5 с.
Пропущенные показания и знак "-" преобразуются в None.

mods содержит маски работающих и установленных модулей.
batt измеряется в мВ. Поля ma..md содержат тягу от -255 до 255,
B при торможении или R при смене направления.
Формат радиокадров описан в radio_proto.h."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

STATUS_NAMES = {0: "OK", 1: "WARNING", 2: "ESTOP"}
STATUS_OK, STATUS_WARNING, STATUS_ESTOP = 0, 1, 2

# Битовая маска работоспособности бортовых модулей платформы. Порядок в списке:
# порядок строк в панели «Модули» (установленные датчики: сверху), значения бит
# как в прошивке платформы.
MODULE_BITS = [
    (0x01, "GPS"),
    (0x20, "Гироскоп"),
    (0x40, "Компас"),
    (0x02, "RC"),
    (0x04, "Камера"),
    (0x08, "BlackBox"),
    (0x10, "Starlink"),
]

# Состояние одного модуля в панели «Модули»
MOD_ON, MOD_FAIL, MOD_ABSENT = "on", "fail", "absent"
ALL_MODULES_MASK = sum(bit for bit, _ in MODULE_BITS)

# моторы 4WD: A (M1): левый зад, B (M2): левый перед, C (M3), D (M4): правая сторона
MOTOR_FIELDS = (("A", "ma"), ("B", "mb"), ("C", "mc"), ("D", "md"))

MAX_COMMAND_LEN = 40  # столько помещается в радиопакет E32 вместе с заголовком и контрольной суммой


@dataclass
class Telemetry:
    seq: int
    battery_mv: Optional[int]
    lat: Optional[float]
    lon: Optional[float]
    status: int
    modules: Optional[int]
    ack: str
    motors: dict = field(default_factory=dict)  # {"A": 120 | "B" | "R", "B": ...}
    modules_present: Optional[int] = None    # какие модули вообще стоят на платформе
    pitch: Optional[float] = None
    roll: Optional[float] = None
    heading: Optional[float] = None
    sats: Optional[int] = None
    sensor_packet: bool = False              # это ответ с датчиками (поля pitch/roll/... есть в строке)

    @property
    def status_name(self) -> str:
        return STATUS_NAMES.get(self.status, f"UNKNOWN({self.status})")

    def module_states(self) -> list:
        """[("GPS", "on"), ("RC", "absent"), ("Компас", "fail"), ...];
        None: платформа об этом модуле не сообщает (старая прошивка без датчиков)."""
        if self.modules is None:
            return [(name, None) for _, name in MODULE_BITS]
        present = ALL_MODULES_MASK if self.modules_present is None else self.modules_present
        out = []
        for bit, name in MODULE_BITS:
            if not present & bit:
                out.append((name, MOD_ABSENT))
            elif self.modules & bit:
                out.append((name, MOD_ON))
            else:
                out.append((name, MOD_FAIL))
        return out


def build_command_line(text: str) -> str:
    """Строка для отправки в USB-модуль, чтобы он передал команду на платформу."""
    text = text.strip().replace("\n", " ").replace("\r", "")
    return f"CMD:{text[:MAX_COMMAND_LEN]}\n"


def _parse_kv(body: str) -> dict:
    out: dict = {}
    for part in body.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _opt(fields: dict, key: str, conv):
    """Необязательное поле: нет или "-" -> None."""
    value = fields.get(key)
    if value is None or value in ("", "-"):
        return None
    return conv(value)


def _mods(value: Optional[str]):
    """"33/97" -> (33, 97); "33" -> (33, None); "-" -> (None, None)."""
    if value is None or value in ("", "-"):
        return None, None
    if "/" in value:
        ok, present = value.split("/", 1)
        return int(ok), int(present)
    return int(value), None


def _motor(value: Optional[str]):
    if value is None or value in ("", "-"):
        return None
    if value.upper() in ("B", "R"):
        return value.upper()
    return int(value)


def parse_line(line: str) -> Optional[dict]:
    """
    Разбирает одну строку от USB-модуля.
    Возвращает dict {"type": "TLM"|"SENT"|"LOST"|"INFO"|"RAW", ...}, либо None
    для пустой/нераспознанной строки.
    """
    line = line.strip()
    if not line or ":" not in line:
        return None

    kind, _, rest = line.partition(":")
    kind = kind.strip().upper()

    if kind == "TLM":
        fields = _parse_kv(rest)
        try:
            motors = {name: v for name, v in ((n, _motor(fields.get(k))) for n, k in MOTOR_FIELDS)
                      if v is not None}
            mods_ok, mods_present = _mods(fields.get("mods"))
            return {
                "type": "TLM",
                "telemetry": Telemetry(
                    seq=int(fields.get("seq", 0)),
                    battery_mv=_opt(fields, "batt", int),
                    lat=_opt(fields, "lat", float),
                    lon=_opt(fields, "lon", float),
                    status=int(fields.get("status", 0)),
                    modules=mods_ok,
                    ack=fields.get("ack", ""),
                    motors=motors,
                    modules_present=mods_present,
                    pitch=_opt(fields, "pitch", float),
                    roll=_opt(fields, "roll", float),
                    heading=_opt(fields, "hdg", float),
                    sats=_opt(fields, "sats", int),
                    sensor_packet="pitch" in fields or "sats" in fields,
                ),
            }
        except ValueError:
            return None

    if kind == "SENT":
        fields = _parse_kv(rest)
        return {"type": "SENT", "seq": fields.get("seq"), "cmd": fields.get("cmd", "")}

    if kind == "LOST":
        fields = _parse_kv(rest)
        return {"type": "LOST", "seq": fields.get("seq")}

    if kind == "LINK":
        fields = _parse_kv(rest)
        try:
            return {"type": "LINK", **{k: int(fields.get(k, 0)) for k in ("tx", "rx", "lost", "crc")}}
        except ValueError:
            return None

    if kind == "INFO":
        return {"type": "INFO", "text": rest}

    return {"type": "RAW", "text": line}
