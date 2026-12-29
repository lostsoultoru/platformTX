/*
  radio_proto.h: бинарный радиопротокол пульт <-> платформа (E32, прозрачный режим).
  Обе прошивки используют одну версию формата кадра.

  Кадр:  SYNC LEN TYPE SEQ PAYLOAD... CRC
    SYNC  0xA5
    LEN   число байт TYPE + SEQ + PAYLOAD (2..2+RADIO_MAX_PAYLOAD)
    CRC   CRC-8 (полином 0x07, начальное 0x00) по байтам LEN..последний байт PAYLOAD
  Многобайтовые числа: младший байт первым (little-endian).

  Пульт -> платформа
    T_DRIVE  int8 лев, int8 прав (-100..100)   без ответа
    T_PING: ответ T_STATUS, на каждый N-й: T_SENSORS
    T_CMD    ASCII-команда (STOP, BRAKE, MOVE:FWD:50, CAL:MAG ...)   ответ T_STATUS
    T_ESTOP: аварийный тормоз, ответ T_STATUS
  Платформа -> пульт
    T_STATUS   StatusPayload  (14 байт)
    T_SENSORS  StatusPayload + SensorPayload (29 байт)

  В пределах CMD_DEDUP_MS повтор последней команды T_CMD с тем же SEQ
  возвращает сохранённый ответ.
*/
#pragma once
#include <Arduino.h>

const uint8_t RADIO_SYNC        = 0xA5;
const uint8_t RADIO_MAX_PAYLOAD = 48;
const uint8_t RADIO_MAX_FRAME   = RADIO_MAX_PAYLOAD + 5;   // SYNC LEN TYPE SEQ ... CRC

// типы кадров
const uint8_t T_DRIVE   = 0x01;
const uint8_t T_PING    = 0x02;
const uint8_t T_CMD     = 0x03;
const uint8_t T_ESTOP   = 0x04;
const uint8_t T_STATUS  = 0x81;
const uint8_t T_SENSORS = 0x82;

// коды ответа (ack). Строки: для журнала и для приложения на ПК.
enum Ack : uint8_t {
  ACK_PONG, ACK_DRIVE, ACK_MOVING, ACK_STOPPED, ACK_BRAKE, ACK_OK, ACK_NOMOTOR,
  ACK_BADARG, ACK_UNKNOWN, ACK_CALMAG, ACK_CALGYRO, ACK_NOMAG, ACK_NOGYRO, ACK_ESTOP,
  ACK_DIRSAVED, ACK_BUSY,
  ACK_COUNT
};
static const char *const ACK_NAMES[ACK_COUNT] = {
  "PONG", "DRIVE", "MOVING", "STOPPED", "BRAKE", "OK", "NOMOTOR",
  "BADARG", "UNKNOWN", "CALMAG", "CALGYRO", "NOMAG", "NOGYRO", "ESTOP",
  "DIRSAVED", "BUSY"
};
inline const char *ackName(uint8_t a) { return a < ACK_COUNT ? ACK_NAMES[a] : "?"; }

// специальные значения
const int16_t  MOTOR_BRAKE = 0x7FFF;   // ma/mb: тормоз
const int16_t  MOTOR_REV   = 0x7FFE;   // ma/mb: меняется направление
const uint16_t BATT_NONE   = 0xFFFF;   // батарея: датчика нет
const int32_t  COORD_NONE  = 0x7FFFFFFF;
const int16_t  ANGLE_NONE  = 0x7FFF;
const uint16_t HDG_NONE    = 0xFFFF;

struct __attribute__((packed)) StatusPayload {
  uint8_t  ack;
  uint8_t  status;        // 0 OK, 1 WARNING (сработал failsafe), 2 ESTOP (езда заблокирована)
  uint8_t  modsOk;
  uint8_t  modsPresent;
  uint16_t battMv;        // BATT_NONE: нет датчика
  int16_t  ma, mb;        // A, B (левые): газ со знаком -255..255 | MOTOR_BRAKE | MOTOR_REV
  int16_t  mc, md;        // C, D (правые)
};

struct __attribute__((packed)) SensorPayload {
  int32_t  latE5, lonE5;  // градусы x 100000 | COORD_NONE
  int16_t  pitch10, roll10;   // градусы x 10 | ANGLE_NONE
  uint16_t hdg10;         // курс x 10 (0..3599) | HDG_NONE
  uint8_t  sats;
};

inline uint8_t crc8(const uint8_t *d, uint8_t n) {
  uint8_t c = 0;
  while (n--) {
    c ^= *d++;
    for (uint8_t i = 0; i < 8; i++) c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x07) : (uint8_t)(c << 1);
  }
  return c;
}

// собрать кадр в buf; возвращает длину кадра
inline uint8_t radioBuild(uint8_t *buf, uint8_t type, uint8_t seq, const void *payload, uint8_t n) {
  if (n > RADIO_MAX_PAYLOAD) n = RADIO_MAX_PAYLOAD;
  buf[0] = RADIO_SYNC;
  buf[1] = (uint8_t)(n + 2);
  buf[2] = type;
  buf[3] = seq;
  if (n) memcpy(buf + 4, payload, n);
  buf[4 + n] = crc8(buf + 1, (uint8_t)(n + 3));
  return (uint8_t)(n + 5);
}

// Приёмник кадров: feed() по одному байту; true: принят целый кадр с верным CRC.
struct RadioRx {
  uint8_t buf[RADIO_MAX_FRAME];
  uint8_t pos = 0;
  unsigned long lastByteAt = 0;
  uint16_t badCrc = 0;

  uint8_t type() const { return buf[2]; }
  uint8_t seq() const { return buf[3]; }
  const uint8_t *payload() const { return buf + 4; }
  uint8_t payloadLen() const { return (uint8_t)(buf[1] - 2); }

  bool feed(uint8_t b) {
    unsigned long now = millis();
    if (pos && now - lastByteAt > 50) pos = 0;     // кадр оборвался: ищем новый
    lastByteAt = now;
    if (pos == 0) {
      if (b == RADIO_SYNC) buf[pos++] = b;
      return false;
    }
    if (pos == 1 && (b < 2 || b > RADIO_MAX_PAYLOAD + 2)) {   // неверная длина
      pos = (b == RADIO_SYNC) ? 1 : 0;
      return false;
    }
    buf[pos++] = b;
    if (pos < 2 || pos < (uint8_t)(buf[1] + 3)) return false;
    pos = 0;
    if (crc8(buf + 1, (uint8_t)(buf[1] + 1)) == buf[buf[1] + 2]) return true;
    badCrc++;
    return false;
  }
};
