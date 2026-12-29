"""Фоновое чтение COM-порта и очередь событий для интерфейса."""
from __future__ import annotations

import queue
import threading
import time
from typing import Optional

import serial
import serial.tools.list_ports

from . import protocol

WRITE_TIMEOUT_S = 0.5   # USB завис: запись не держит окно дольше этого


def list_ports() -> list:
    """Список доступных COM-портов (для выпадающего списка в GUI)."""
    return [p.device for p in serial.tools.list_ports.comports()]


class SerialLink:
    """Читает строки в фоновом потоке и передаёт разобранные события через очередь."""

    def __init__(self) -> None:
        self._ser: Optional[serial.Serial] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._write_lock = threading.Lock()
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.connected = False
        self.port_name = ""
        self.baud = 9600

    def connect(self, port: str, baud: int = 9600) -> None:
        self.disconnect()
        self._ser = serial.Serial(port, baud, timeout=0.1, write_timeout=WRITE_TIMEOUT_S)
        self.port_name = port
        self.baud = baud
        self.connected = True
        self._stop_event.clear()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

    def disconnect(self) -> None:
        self._stop_event.set()
        if self._reader_thread is not None and self._reader_thread is not threading.current_thread():
            self._reader_thread.join(timeout=1.0)
        self._reader_thread = None
        self._close_port()

    def _close_port(self) -> None:
        ser, self._ser = self._ser, None
        self.connected = False
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def send_command(self, text: str) -> None:
        ser = self._ser
        if not ser or not self.connected:
            raise RuntimeError("Порт не подключён")
        line = protocol.build_command_line(text)
        try:
            with self._write_lock:
                ser.write(line.encode("utf-8", errors="ignore"))
        except serial.SerialTimeoutException as exc:
            raise RuntimeError("USB-модуль не принимает данные (таймаут записи)") from exc
        except Exception as exc:
            self._fail(exc)
            raise RuntimeError(f"Ошибка порта: {exc}") from exc

    def _fail(self, exc: Exception) -> None:
        if self.connected:
            self.events.put({"type": "ERROR", "text": str(exc), "_ts": time.time()})
        self._stop_event.set()
        self._close_port()

    def _read_loop(self) -> None:
        buf = b""
        while not self._stop_event.is_set():
            ser = self._ser
            if ser is None:
                return
            try:
                chunk = ser.read(256)
            except Exception as exc:
                self._fail(exc)
                return
            if not chunk:
                continue
            buf += chunk
            if len(buf) > 4096:          # мусор без \n (не та скорость порта): не копим бесконечно
                buf = buf[-512:]
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode("utf-8", errors="ignore")
                event = protocol.parse_line(line)
                if event:
                    event["_ts"] = time.time()
                    self.events.put(event)
