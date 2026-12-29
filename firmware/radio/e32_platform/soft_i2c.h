// Программный I2C на A8/A9, около 70 кГц. На плате прототипа D20 и D21 замкнуты.
// Открытый сток: OUTPUT LOW для нуля, INPUT_PULLUP для освобождения линии.
#pragma once
#include <Arduino.h>

const uint8_t I2C_SDA = A8, I2C_SCL = A9;
const uint8_t SI2C_HALF_US = 5;          // полпериода; с накладными digitalWrite выходит ~70 кГц

static inline void si2cLow(uint8_t p)  { digitalWrite(p, LOW); pinMode(p, OUTPUT); }
static inline void si2cRel(uint8_t p)  { pinMode(p, INPUT_PULLUP); }

// отпустить SCL и дождаться 1 (датчик может растягивать такт); false: шина зависла
static bool si2cSclHigh() {
  si2cRel(I2C_SCL);
  for (uint16_t t = 0; t < 1000; t++) {
    if (digitalRead(I2C_SCL)) return true;
    delayMicroseconds(1);
  }
  return false;
}

static void si2cBegin() {
  // старые выводы шины не трогаем: только вход без подтяжки
  pinMode(20, INPUT); pinMode(21, INPUT);
  si2cRel(I2C_SDA); si2cRel(I2C_SCL);
}

static bool si2cStart() {
  si2cRel(I2C_SDA);
  if (!si2cSclHigh()) return false;
  delayMicroseconds(SI2C_HALF_US);
  si2cLow(I2C_SDA); delayMicroseconds(SI2C_HALF_US);
  si2cLow(I2C_SCL); delayMicroseconds(SI2C_HALF_US);
  return true;
}

static void si2cStop() {
  si2cLow(I2C_SDA); delayMicroseconds(SI2C_HALF_US);
  si2cSclHigh(); delayMicroseconds(SI2C_HALF_US);
  si2cRel(I2C_SDA); delayMicroseconds(SI2C_HALF_US);
}

// true: устройство ответило ACK
static bool si2cWriteByte(uint8_t b) {
  for (uint8_t i = 0; i < 8; i++, b <<= 1) {
    if (b & 0x80) si2cRel(I2C_SDA); else si2cLow(I2C_SDA);
    delayMicroseconds(SI2C_HALF_US);
    if (!si2cSclHigh()) return false;
    delayMicroseconds(SI2C_HALF_US);
    si2cLow(I2C_SCL);
  }
  si2cRel(I2C_SDA); delayMicroseconds(SI2C_HALF_US);
  if (!si2cSclHigh()) return false;
  bool ack = digitalRead(I2C_SDA) == LOW;
  delayMicroseconds(SI2C_HALF_US);
  si2cLow(I2C_SCL);
  return ack;
}

static uint8_t si2cReadByte(bool ack) {
  uint8_t b = 0;
  si2cRel(I2C_SDA);
  for (uint8_t i = 0; i < 8; i++) {
    delayMicroseconds(SI2C_HALF_US);
    si2cSclHigh();
    b = (b << 1) | (digitalRead(I2C_SDA) ? 1 : 0);
    delayMicroseconds(SI2C_HALF_US);
    si2cLow(I2C_SCL);
  }
  if (ack) si2cLow(I2C_SDA); else si2cRel(I2C_SDA);
  delayMicroseconds(SI2C_HALF_US);
  si2cSclHigh(); delayMicroseconds(SI2C_HALF_US);
  si2cLow(I2C_SCL);
  si2cRel(I2C_SDA);
  return b;
}

static bool si2cPresent(uint8_t addr) {
  if (!si2cStart()) return false;
  bool ok = si2cWriteByte(addr << 1);
  si2cStop();
  return ok;
}

static bool si2cWrite(uint8_t addr, uint8_t reg, uint8_t val) {
  if (!si2cStart()) return false;
  bool ok = si2cWriteByte(addr << 1) && si2cWriteByte(reg) && si2cWriteByte(val);
  si2cStop();
  return ok;
}

static bool si2cRead(uint8_t addr, uint8_t reg, uint8_t *buf, uint8_t n) {
  if (!si2cStart()) return false;
  bool ok = si2cWriteByte(addr << 1) && si2cWriteByte(reg);
  if (ok) {
    si2cRel(I2C_SDA); delayMicroseconds(SI2C_HALF_US);   // повторный START
    ok = si2cStart() && si2cWriteByte((addr << 1) | 1);
  }
  if (ok)
    for (uint8_t i = 0; i < n; i++) buf[i] = si2cReadByte(i + 1 < n);
  si2cStop();
  return ok;
}
