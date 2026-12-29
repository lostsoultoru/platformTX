/*
  Настройка скорости радиоканала E32 на 9,6 кбит/с. Адрес, канал и UART сохраняются.
  Настройка выполняется отдельно для каждого модуля.

  Mega (USE_MEGA 1): TXD -> D15, RXD -> D14, AUX -> D12.
  Nano (USE_MEGA 0): TXD -> D2,  RXD -> D3,  AUX -> D4.
  VCC -> 5V, GND -> GND. Для настройки M0 и M1 подключаются к 5V.
  После сообщения «ГОТОВО» в мониторе порта (115200) M0 и M1 возвращаются на GND.
  Для возврата к 2,4 кбит/с используется AIR_CODE = 0b010.
*/
#define USE_MEGA 1

// Код скорости эфира (биты 2..0 байта SPED):
// 000 0.3 | 001 1.2 | 010 2.4 | 011 4.8 | 100 9.6 | 101 19.2 кбит/с
const uint8_t AIR_CODE = 0b100;   // 9.6 кбит/с

#if USE_MEGA
  #define E32 Serial3
  const uint8_t AUX_PIN = 12;
#else
  #include <SoftwareSerial.h>
  SoftwareSerial E32(2, 3);
  const uint8_t AUX_PIN = 4;
#endif

static const char *AIR[] = {"0.3", "1.2", "2.4", "4.8", "9.6", "19.2", "19.2", "19.2"};

void hex(uint8_t b) {
  if (b < 0x10) Serial.print('0');
  Serial.print(b, HEX);
  Serial.print(' ');
}

bool waitAUX(unsigned long timeoutMs = 2000) {
  unsigned long start = millis();
  while (digitalRead(AUX_PIN) == LOW) {
    if (millis() - start > timeoutMs) return false;
  }
  delay(5);
  return true;
}

// прочитать 6 байт настроек (C1 C1 C1); true: ответ правильный
bool readParams(uint8_t *p) {
  while (E32.available()) E32.read();
  waitAUX();
  E32.write(0xC1); E32.write(0xC1); E32.write(0xC1);
  uint8_t n = 0;
  unsigned long t = millis();
  while (n < 6 && millis() - t < 1000) {
    if (E32.available()) p[n++] = E32.read();
  }
  return n == 6 && p[0] == 0xC0;
}

void printParams(const uint8_t *p) {
  for (uint8_t i = 0; i < 6; i++) hex(p[i]);
  Serial.print(F(" -> эфир "));
  Serial.print(AIR[p[3] & 7]);
  Serial.println(F(" кбит/с"));
}

void setup() {
  Serial.begin(115200);
  E32.begin(9600);               // в режиме настройки модуль всегда 9600 8N1
  pinMode(AUX_PIN, INPUT);
  delay(500);
  Serial.println(F("\n=== E32: СКОРОСТЬ ЭФИРА ==="));
  Serial.println(F("M0 и M1 должны быть на 5V."));

  uint8_t p[6];
  if (!readParams(p)) {
    Serial.println(F("ОШИБКА: модуль не отвечает. Проверь M0/M1 на 5V, TXD/RXD, питание."));
    return;
  }
  Serial.print(F("сейчас:   ")); printParams(p);

  if ((p[3] & 7) == AIR_CODE) {
    Serial.println(F("Скорость уже нужная. Ничего не меняю."));
    Serial.println(F("ГОТОВО. Верни M0 и M1 на GND."));
    return;
  }

  uint8_t sped = (p[3] & 0xF8) | AIR_CODE;   // UART и чётность: без изменений
  waitAUX();
  E32.write(0xC0);                           // C0 = сохранить во флеш модуля
  E32.write(p[1]); E32.write(p[2]);          // адрес
  E32.write(sped);
  E32.write(p[4]);                           // канал
  E32.write(p[5]);                           // режим, мощность и т.д.
  delay(100);
  while (E32.available()) E32.read();        // модуль возвращает записанное: не нужно
  waitAUX();
  delay(100);

  uint8_t q[6];
  if (!readParams(q)) {
    Serial.println(F("ОШИБКА: после записи модуль не отвечает. Сбрось питание и запусти снова."));
    return;
  }
  Serial.print(F("записано: ")); printParams(q);
  bool ok = (q[3] & 7) == AIR_CODE && q[1] == p[1] && q[2] == p[2] && q[4] == p[4] && q[5] == p[5];
  Serial.println(ok ? F("ГОТОВО. Верни M0 и M1 на GND.")
                    : F("ОШИБКА: настройки не совпадают. Запусти снова."));
}

void loop() {}
