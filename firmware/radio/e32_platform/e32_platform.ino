/*
  Arduino Mega 2560, E32-433T30D и четыре драйвера ZS-X11H.
  Радиоканал 9,6 кбит/с. Формат кадров описан в radio_proto.h.

  ПОДКЛЮЧЕНИЕ
    E32:   VCC -> 5V, GND -> GND, M0 -> GND, M1 -> GND
           TXD -> D15 (RX3)     RXD -> D14 (TX3)     AUX -> D12

    ZS-X11H        A лев. зад    B лев. перед  C прав. перед  D прав. зад
    разъём шилда     J_DRV1        J_DRV2        J_DRV3      J_DRV4
      0-5V (газ)       A3            A2            A1          A0     программный PWM ~490 Гц
      Z/F  (DIR)       D2            D5            D7          D9     5 В = вперёд, GND = назад
      CT   (BRAKE)     D4            D6            D8          D10    5 В = тормоз
      GND              GND           GND           GND         GND    тонкий сигнальный провод
    Левые A и B (M1, M2) получают одну команду,
    правые C и D (M3, M4): другую. Ручные команды T1..T4 / R1..R4: по одному мотору.
      EL (STOP), 5V -> не подключать. Подстроечники драйверов: на минимум.
    Силовой GND каждого драйвера: толстым проводом прямо на минус батареи.

    Датчики (5V Mega, GND общий):
      MPU6050  SDA -> A8,  SCL -> A9           (I2C, 0x68)
      GY-271   SDA -> A8,  SCL -> A9           (0x1E HMC5883L или 0x0D QMC5883L)
      GPS      TX  -> D17 (RX2), RX -> D16 (TX2) через делитель 1k/2k: обязателен: RX NEO-6M 3.3 В, не 5-В-толерантен (на плате 1: R42/R43)
      VBAT     A5 <- узел делителя 100k (+36V) / 10k (GND)
    Любого датчика может не быть: прошивка работает без него.

  КОМАНДЫ (кадр T_CMD, ASCII)
    MOVE:FWD|BACK|LEFT|RIGHT:<0-100>  команда на 1 с (консоль)
    STOP                       плавно до нуля, тормоз отпущен
    BRAKE | BRAKE:ON           тормоз: газ сразу 0, BRAKE ZS-X11H = 5 В
    BRAKE:OFF                  отпустить тормоз
    T1..T4 <0-255>, R1..R4     ручной газ / смена направления мотора A|B|C|D
    BEEP                       найти платформу: серия коротких сигналов
    BUZZ:OFF | BUZZ:ON         выключить / включить звук (в EEPROM)
    DIRINV:<1-4>               колесо крутится не туда: перевернуть направление мотора
                               и сохранить в EEPROM (только когда платформа стоит).
                               DIRINV:?: напечатать текущие настройки в журнал
    CAL:MAG                    калибровка компаса: 30 с крутить платформу по кругу
    CAL:GYRO                   обнулить гироскоп (платформа должна стоять 2 с)
  Езда с пульта: кадр T_DRIVE (лев, прав -100..100). Аварийный тормоз: кадр T_ESTOP.

  ОСТАНОВКА
    DRIVE_LEASE_MS ограничивает время тяги каждого мотора.
    FAILSAFE_MS задаёт тайм-аут при полном отсутствии радиокадров.
    ESTOP обнуляет газ и включает тормоз. ESTOP:RESET снимает только блокировку.
    После сброса контроллера тормоз включается в setup() до опроса датчиков.
    Реверс выполняется через нулевую тягу с паузой DIR_PAUSE_MS.

  ЗУММЕР D3
    Короткий сигнал (.) 80 мс, длинный (-) 400 мс.
    .. готовность      . связь установлена   ... связь потеряна
    - ESTOP            -- низкий заряд       --- критический заряд
    -.. отказ датчика  -.- сброс watchdog    .-. нет ответа E32
    .- подтверждение   ........ поиск по BEEP, в том числе при BUZZ:OFF

    Светодиод D13:
      горит                       связь есть
      вспышка раз в 1 с           связи нет
      двойная вспышка раз в 1 с   связь есть, батарея низкая
      мигает часто (5 Гц)         ESTOP
      мигает ровно (2 Гц)         идёт калибровка гироскопа или компаса

  Serial (USB, 115200): журнал для Монитора порта.
  Библиотеки: только EEPROM из комплекта Arduino. I2C: программный, soft_i2c.h, на A8 (SDA) / A9 (SCL):
  на этой Mega D20 и D21 замкнуты между собой (2026-11-09).
*/

#include <ctype.h>
#include <math.h>
#include "soft_i2c.h"
#include <EEPROM.h>
#include <avr/wdt.h>
#include "radio_proto.h"

#define E32     Serial3
#define GPS     Serial2
#define AUX_PIN 12

// сигналы: зуммер и светодиод
// Зуммер активный (сам пищит от 5 В): только digitalWrite. tone() НЕЛЬЗЯ: он
// перенастроит таймер 2, а на нём программный ШИМ газа.
const uint8_t BUZZER_PIN = 3;
const uint8_t LED_PIN = 13;
const uint16_t BEEP_SHORT_MS = 80, BEEP_LONG_MS = 400, BEEP_GAP_MS = 120, SIG_PAUSE_MS = 600;
const int BUZZ_EEPROM_ADDR = 72;         // 0..~30 компас, 64..66 направления моторов
const uint16_t BUZZ_MAGIC = 0x425A;      // "BZ"

enum Sig : uint8_t {
  SIG_READY, SIG_LINK_UP, SIG_LINK_LOST, SIG_ESTOP, SIG_BATT_LOW, SIG_BATT_CRIT,
  SIG_MODULE_FAIL, SIG_WDT_RESET, SIG_NO_RADIO, SIG_DONE, SIG_FIND, SIG_COUNT
};
struct SigDef { const char *code; uint8_t prio; };   // '.' короткий, '-' длинный; prio 0: важнее всех
const SigDef SIGNALS[SIG_COUNT] = {
  {"..", 6},  {".", 6},  {"...", 2},  {"-", 1},   {"--", 5},  {"---", 3},
  {"-..", 4}, {"-.-", 3}, {".-.", 3}, {".-", 6},  {"........", 0}
};

bool buzzMuted = false;
bool everLinked = false;                 // хоть один кадр от пульта с момента включения
const char *sigCode = NULL;              // что звучит сейчас
uint8_t sigIdx = 0, sigPrio = 255;
bool sigOn = false;
unsigned long sigUntil = 0, sigNextAt = 0;
uint8_t sigQueue[4];
uint8_t sigQueued = 0;

void buzz(bool on) { digitalWrite(BUZZER_PIN, on ? HIGH : LOW); }

void sigStart(Sig s) {
  sigCode = SIGNALS[s].code;
  sigPrio = SIGNALS[s].prio;
  sigIdx = 0;
  sigOn = false;
  sigUntil = 0;
  buzz(false);
}

// поставить сигнал; не ждёт: звучит из sigUpdate() в loop()
void sigPlay(Sig s) {
  if (buzzMuted && s != SIG_FIND) return;
  if (!sigCode) { sigStart(s); return; }
  if (sigCode == SIGNALS[s].code) return;                   // этот же сигнал уже звучит
  if (SIGNALS[s].prio < sigPrio) { sigStart(s); return; }   // важнее: прерывает
  for (uint8_t i = 0; i < sigQueued; i++) if (sigQueue[i] == s) return;
  if (sigQueued < sizeof(sigQueue)) sigQueue[sigQueued++] = s;
}

void sigUpdate(unsigned long now) {
  if (sigCode) {
    if (now < sigUntil) return;
    if (sigOn) {                           // звук кончился: пауза между знаками
      buzz(false);
      sigOn = false;
      sigIdx++;
      sigUntil = now + BEEP_GAP_MS;
      return;
    }
    char c = sigCode[sigIdx];
    if (!c) {                              // код кончился
      sigCode = NULL;
      sigPrio = 255;
      sigNextAt = now + SIG_PAUSE_MS;
      return;
    }
    buzz(true);
    sigOn = true;
    sigUntil = now + (c == '-' ? BEEP_LONG_MS : BEEP_SHORT_MS);
    return;
  }
  if (!sigQueued || now < sigNextAt) return;
  uint8_t best = 0;                        // из очереди: самый важный
  for (uint8_t i = 1; i < sigQueued; i++)
    if (SIGNALS[sigQueue[i]].prio < SIGNALS[sigQueue[best]].prio) best = i;
  Sig s = (Sig)sigQueue[best];
  for (uint8_t i = best; i + 1 < sigQueued; i++) sigQueue[i] = sigQueue[i + 1];
  sigQueued--;
  sigStart(s);
}

void buzzLoad() {
  uint16_t magic;
  uint8_t muted;
  EEPROM.get(BUZZ_EEPROM_ADDR, magic);
  EEPROM.get(BUZZ_EEPROM_ADDR + 2, muted);
  buzzMuted = (magic == BUZZ_MAGIC) && muted;
}

void buzzSave() {
  EEPROM.put(BUZZ_EEPROM_ADDR, BUZZ_MAGIC);
  EEPROM.put(BUZZ_EEPROM_ADDR + 2, (uint8_t)buzzMuted);
}

// моторы: настройки
const uint8_t NUM_MOTORS = 4;
//                                  A лев.зад    B лев.перед  C прав.пер.  D прав.зад
const uint8_t PIN_GAS[NUM_MOTORS]   = {A3,          A2,           A1,        A0};
const uint8_t PIN_DIR[NUM_MOTORS]   = {2,           5,            7,         9};
const uint8_t PIN_BRAKE[NUM_MOTORS] = {4,           6,            8,         10};
const uint8_t SIDE[NUM_MOTORS]      = {0,           0,            1,         1};   // 0 левая, 1 правая
// Колесо по команде "вперёд" крутится назад: true для этого мотора. Левые и правые
// колёса стоят зеркально, поэтому обычно инвертирована одна сторона. Это значения
// по умолчанию: на месте калибруется командой DIRINV:<n>, она сохраняется в EEPROM.
const bool DIR_INVERT_DEFAULT[NUM_MOTORS] = {true,   true,         false,     false};
bool dirInvert[NUM_MOTORS];
const int DIRINV_EEPROM_ADDR = 64;      // 0..~30 занято калибровкой компаса
const uint16_t DIRINV_MAGIC = 0x4449;   // "DI"
const bool BRAKE_ACTIVE_HIGH = true;     // ZS-X11H: тормоз = 5 В (проверено)
// Стоим без газа: держим тормоз (колесо не дёргается от помех, платформа не катится).
// Газ дали: тормоз отпускается сразу, ещё до толчка с места.
const bool AUTO_BRAKE_IDLE = true;
const unsigned long AUTO_BRAKE_DELAY_MS = 300;   // задержка тормоза после сброса тяги
// Разворот на месте (колёса в разные стороны): тяжёлая нагрузка: ZS-X11H упирается
// в свою защиту (по току / от остановки ротора), щёлкает и отключает мотор до тех пор,
// пока газ не станет 0. Поэтому при развороте раз в PIVOT_REARM_MS газ на миг
// сбрасывается в 0: защита взводится заново, и драйвер снова толкает колесо.
const bool PIVOT_REARM = true;
const unsigned long PIVOT_REARM_MS  = 700;    // как часто "перевзводить" драйвер
const unsigned long PIVOT_REARM_OFF = 60;     // на сколько убрать газ

const int  RAMP_UP_PCT     = 2;          // за шаг 20 мс: 0 -> 100 % за 1 с
const int  RAMP_DOWN_PCT   = 4;          // торможение газом: 100 -> 0 за 0.5 с
const unsigned long RAMP_MS = 20;
const int  START_KICK_PCT  = 15;         // с места сразу с 15 %, иначе ZS-X11H может не стартовать
const unsigned long DIR_PAUSE_MS   = 300;   // стоим на нуле перед сменой направления
const unsigned long DRIVE_LEASE_MS = 1000;  // сколько живёт одна команда DRIVE (пульт повторяет раз в 250 мс)
const unsigned long FAILSAFE_MS    = 1500;  // без единого кадра: стоп (PING идёт раз в 500 мс)
const unsigned long AUX_WAIT_MS    = 150;   // ждать готовности E32 не дольше: цикл моторов не стоит
// Сторожевой таймер. Если старый загрузчик Mega после сброса по watchdog уходит в
// бесконечный перезапуск (известная ошибка старых плат): поставьте false.
#define USE_WATCHDOG 1

// батарея (делитель шилда на A5)
const uint8_t VBAT_PIN = A5;
const float   VBAT_DIVIDER = (100.0 + 10.0) / 10.0;   // R1 100k, R2 10k
const float   VBAT_VREF    = 5.0;                     // опорное АЦП = 5V Mega; подстройте по мультиметру
// R1 на плате 2 стоит ПОСЛЕ F1 (PTC) и D1 (SB1100, последовательный): делитель видит батарею минус их падение.
// 2026-12-04: на стенде показания ниже мультиметра на клемме ровно на 1.0 В. Подстройка: (клемма − TP1) в мВ.
const float   VBAT_DIODE_MV = 1000.0;
const unsigned long VBAT_PERIOD_MS = 200;

// датчики: настройки
const uint8_t SENSOR_EVERY_PING   = 6;      // каждый 6-й PING (~3 с) -> ответ с датчиками
const unsigned long IMU_PERIOD_MS = 10;     // 100 Гц
const unsigned long MAG_PERIOD_MS = 50;     // 20 Гц
const unsigned long SENSOR_STALE_MS = 1000; // датчик молчит дольше: считается неработающим
const unsigned long GPS_STALE_MS  = 2500;   // от GPS нет ни одной строки NMEA: модуль не работает
const unsigned long REPROBE_MS    = 3000;   // как часто искать отсутствующие I2C-датчики
const unsigned long MAG_CAL_MS    = 30000;  // длительность калибровки компаса
const float  GPS_COURSE_MIN_KMH   = 2.0;    // ниже этой скорости курс GPS не используется

// Ориентация MPU6050 на раме. Если при наклоне вперёд тангаж растёт не туда:
// поменяйте знак; если тангаж и крен перепутаны: IMU_SWAP_XY = true.
const bool   IMU_SWAP_XY  = false;
const int8_t PITCH_SIGN   = 1;
const int8_t ROLL_SIGN    = 1;
const int8_t YAW_SIGN     = 1;      // знак скорости поворота (курс должен расти по часовой)
// Курс: магнитное склонение (Киев ≈ +8°) и поправка на установку компаса.
const float  MAG_DECLINATION_DEG = 8.0;
const float  HEADING_OFFSET_DEG  = 0.0;

// Биты модулей: как MODULE_BITS в app/protocol.py
const uint8_t MOD_GPS     = 0x01;
const uint8_t MOD_GYRO    = 0x20;
const uint8_t MOD_COMPASS = 0x40;

unsigned long lastCommandAt = 0;
bool failsafeTripped = false;
// ESTOP блокирует привод до явного ESTOP:RESET. Сброс не отпускает тормоз.
bool estopLatched = false;

RadioRx radio;

bool waitAUX(unsigned long timeoutMs = AUX_WAIT_MS) {
  unsigned long start = millis();
  while (digitalRead(AUX_PIN) == LOW) {
    if (millis() - start > timeoutMs) return false;
  }
  delay(3);
  return true;
}

uint8_t xorSum(const char *s, size_t n) {
  uint8_t c = 0;
  for (size_t i = 0; i < n; i++) c ^= (uint8_t)s[i];
  return c;
}

// ===========================================================================
// ДАТЧИКИ
// ===========================================================================

// I2C helpers
bool i2cBusOk = false;   // false: шина неисправна, к I2C не обращаемся вообще

// Проверка шины до первого обращения: если SDA или SCL прижаты к GND, датчики не опрашиваем.
bool i2cBusCheck() {
  const uint8_t SDA_PIN = I2C_SDA, SCL_PIN = I2C_SCL;
  pinMode(SDA_PIN, INPUT_PULLUP);
  pinMode(SCL_PIN, INPUT_PULLUP);
  delay(5);
  if (digitalRead(SCL_PIN) == LOW) {
    Serial.println(F("I2C: SCL (A9) stuck LOW - check wiring and sensor power"));
    return false;
  }
  if (digitalRead(SDA_PIN) == LOW) {
    // датчик мог "застрять" посреди передачи: 9 тактов SCL его освобождают
    pinMode(SCL_PIN, OUTPUT);
    for (uint8_t i = 0; i < 9 && digitalRead(SDA_PIN) == LOW; i++) {
      digitalWrite(SCL_PIN, LOW);  delayMicroseconds(10);
      digitalWrite(SCL_PIN, HIGH); delayMicroseconds(10);
    }
    pinMode(SCL_PIN, INPUT_PULLUP);
    delay(1);
    if (digitalRead(SDA_PIN) == LOW) {
      Serial.println(F("I2C: SDA (A8) stuck LOW - check wiring and sensor power"));
      return false;
    }
  }
  return true;
}

bool i2cPresent(uint8_t addr) {
  if (!i2cBusOk) return false;
  return si2cPresent(addr);
}

bool i2cWrite(uint8_t addr, uint8_t reg, uint8_t val) {
  if (!i2cBusOk) return false;
  return si2cWrite(addr, reg, val);
}

bool i2cRead(uint8_t addr, uint8_t reg, uint8_t *buf, uint8_t n) {
  if (!i2cBusOk) return false;
  return si2cRead(addr, reg, buf, n);
}

// MPU6050: гироскоп + акселерометр
const uint8_t MPU_ADDR = 0x68;

struct Imu {
  bool  present = false;          // нашли на шине
  unsigned long lastOk = 0;       // последнее удачное чтение
  float pitch = 0, roll = 0;      // градусы, комплементарный фильтр
  float yawRate = 0;              // °/с, по часовой > 0
  float biasX = 0, biasY = 0, biasZ = 0;
  unsigned long lastUs = 0;
  bool  calibrating = false;      // CAL:GYRO, копим смещение нуля
  unsigned long calStart = 0;
  float sumX = 0, sumY = 0, sumZ = 0;
  uint16_t calN = 0;
} imu;

bool mpuInit() {
  if (!i2cPresent(MPU_ADDR)) return false;
  bool ok = i2cWrite(MPU_ADDR, 0x6B, 0x00);   // проснуться, тактирование от гироскопа X
  ok &= i2cWrite(MPU_ADDR, 0x1A, 0x03);       // DLPF ~44 Гц: меньше вибраций
  ok &= i2cWrite(MPU_ADDR, 0x1B, 0x00);       // гироскоп ±250 °/с
  ok &= i2cWrite(MPU_ADDR, 0x1C, 0x00);       // акселерометр ±2 g
  return ok;
}

void imuStartCal() {
  imu.calibrating = true;
  imu.calStart = millis();
  imu.sumX = imu.sumY = imu.sumZ = 0;
  imu.calN = 0;
  Serial.println(F("IMU: gyro zero calibration, keep still 2 s"));
}

void imuUpdate() {
  if (!imu.present) return;
  uint8_t b[14];
  if (!i2cRead(MPU_ADDR, 0x3B, b, 14)) return;
  int16_t ax = (b[0] << 8) | b[1],  ay = (b[2] << 8) | b[3],  az = (b[4] << 8) | b[5];
  int16_t gx = (b[8] << 8) | b[9],  gy = (b[10] << 8) | b[11], gz = (b[12] << 8) | b[13];
  if (IMU_SWAP_XY) { int16_t t = ax; ax = ay; ay = t; t = gx; gx = gy; gy = t; }

  float gxd = gx / 131.0, gyd = gy / 131.0, gzd = gz / 131.0;   // °/с при ±250
  unsigned long now = micros();
  float dt = imu.lastUs ? (now - imu.lastUs) / 1e6 : 0;
  imu.lastUs = now;
  if (dt <= 0 || dt > 0.1) dt = 0.01;  // после паузы (например, waitAUX) не прыгаем
  imu.lastOk = millis();

  if (imu.calibrating) {
    imu.sumX += gxd; imu.sumY += gyd; imu.sumZ += gzd; imu.calN++;
    if (millis() - imu.calStart >= 2000 && imu.calN > 0) {
      imu.biasX = imu.sumX / imu.calN;
      imu.biasY = imu.sumY / imu.calN;
      imu.biasZ = imu.sumZ / imu.calN;
      imu.calibrating = false;
      Serial.println(F("IMU: gyro zero done"));
      sigPlay(SIG_DONE);
    }
  }
  gxd -= imu.biasX; gyd -= imu.biasY; gzd -= imu.biasZ;

  // углы по акселерометру (направление силы тяжести)
  float accRoll  = atan2((float)ay, (float)az) * RAD_TO_DEG;
  float accPitch = atan2(-(float)ax, sqrt((float)ay * ay + (float)az * az)) * RAD_TO_DEG;
  // комплементарный фильтр: гироскоп, быстро, акселерометр: без дрейфа
  imu.roll  = 0.98 * (imu.roll  + gxd * dt) + 0.02 * accRoll;
  imu.pitch = 0.98 * (imu.pitch + gyd * dt) + 0.02 * accPitch;
  imu.yawRate = -gzd * YAW_SIGN;
}

float imuPitch() { return imu.pitch * PITCH_SIGN; }
float imuRoll()  { return imu.roll * ROLL_SIGN; }

// GY-271: компас (HMC5883L или QMC5883L)
const uint8_t HMC_ADDR = 0x1E;
const uint8_t QMC_ADDR = 0x0D;
enum MagChip : uint8_t { MAG_NONE, MAG_HMC, MAG_QMC };

struct MagCal {
  uint16_t magic;
  float offX, offY, offZ;
  float sclX, sclY, sclZ;
};
const uint16_t MAGCAL_MAGIC = 0x4D47;   // "MG"
const int MAGCAL_EEPROM_ADDR = 0;

struct Mag {
  MagChip chip = MAG_NONE;
  unsigned long lastOk = 0;
  float x = 0, y = 0, z = 0;      // после калибровки
  MagCal cal = {MAGCAL_MAGIC, 0, 0, 0, 1, 1, 1};
  bool  calibrating = false;
  unsigned long calStart = 0;
  float minX, maxX, minY, maxY, minZ, maxZ;
} mag;

bool magInit() {
  if (i2cPresent(QMC_ADDR)) {
    bool ok = i2cWrite(QMC_ADDR, 0x0B, 0x01);  // период SET/RESET
    ok &= i2cWrite(QMC_ADDR, 0x09, 0x1D);      // непрерывно, 200 Гц, ±8 Гс, OSR 512
    if (ok) { mag.chip = MAG_QMC; return true; }
  }
  if (i2cPresent(HMC_ADDR)) {
    bool ok = i2cWrite(HMC_ADDR, 0x00, 0x70);  // усреднение 8, 15 Гц
    ok &= i2cWrite(HMC_ADDR, 0x01, 0x20);      // ±1.3 Гс
    ok &= i2cWrite(HMC_ADDR, 0x02, 0x00);      // непрерывный режим
    if (ok) { mag.chip = MAG_HMC; return true; }
  }
  mag.chip = MAG_NONE;
  return false;
}

void magLoadCal() {
  MagCal c;
  EEPROM.get(MAGCAL_EEPROM_ADDR, c);
  if (c.magic == MAGCAL_MAGIC && c.sclX > 0.2 && c.sclX < 5 && c.sclY > 0.2 && c.sclY < 5) {
    mag.cal = c;
    Serial.println(F("MAG: calibration loaded from EEPROM"));
  } else {
    Serial.println(F("MAG: not calibrated - send CAL:MAG"));
  }
}

void magStartCal() {
  mag.calibrating = true;
  mag.calStart = millis();
  mag.minX = mag.minY = mag.minZ = 1e9;
  mag.maxX = mag.maxY = mag.maxZ = -1e9;
  Serial.println(F("MAG: calibration 30 s - rotate the platform slowly, 2-3 full turns"));
}

void magFinishCal() {
  mag.calibrating = false;
  float dx = (mag.maxX - mag.minX) / 2, dy = (mag.maxY - mag.minY) / 2, dz = (mag.maxZ - mag.minZ) / 2;
  if (dx < 1 || dy < 1) {
    Serial.println(F("MAG: calibration failed - platform was not rotated"));
    return;
  }
  if (dz < 1) dz = (dx + dy) / 2;   // по Z при вращении на ровном полу размах маленький
  float avg = (dx + dy + dz) / 3;
  mag.cal.magic = MAGCAL_MAGIC;
  mag.cal.offX = (mag.maxX + mag.minX) / 2;   // hard iron
  mag.cal.offY = (mag.maxY + mag.minY) / 2;
  mag.cal.offZ = (mag.maxZ + mag.minZ) / 2;
  mag.cal.sclX = avg / dx;                    // soft iron (упрощённо: по осям)
  mag.cal.sclY = avg / dy;
  mag.cal.sclZ = avg / dz;
  EEPROM.put(MAGCAL_EEPROM_ADDR, mag.cal);
  Serial.println(F("MAG: calibration saved to EEPROM"));
  sigPlay(SIG_DONE);
}

void magUpdate() {
  if (mag.chip == MAG_NONE) return;
  uint8_t b[6];
  int16_t rx, ry, rz;
  if (mag.chip == MAG_QMC) {
    if (!i2cRead(QMC_ADDR, 0x00, b, 6)) return;      // X, Y, Z: младший байт первым
    rx = (int16_t)(b[1] << 8 | b[0]);
    ry = (int16_t)(b[3] << 8 | b[2]);
    rz = (int16_t)(b[5] << 8 | b[4]);
  } else {
    if (!i2cRead(HMC_ADDR, 0x03, b, 6)) return;      // X, Z, Y: старший байт первым
    rx = (int16_t)(b[0] << 8 | b[1]);
    rz = (int16_t)(b[2] << 8 | b[3]);
    ry = (int16_t)(b[4] << 8 | b[5]);
  }
  if (rx == -4096 || ry == -4096 || rz == -4096) return;  // HMC: переполнение
  mag.lastOk = millis();

  if (mag.calibrating) {
    if (rx < mag.minX) mag.minX = rx;  if (rx > mag.maxX) mag.maxX = rx;
    if (ry < mag.minY) mag.minY = ry;  if (ry > mag.maxY) mag.maxY = ry;
    if (rz < mag.minZ) mag.minZ = rz;  if (rz > mag.maxZ) mag.maxZ = rz;
    if (millis() - mag.calStart >= MAG_CAL_MS) magFinishCal();
  }
  mag.x = (rx - mag.cal.offX) * mag.cal.sclX;
  mag.y = (ry - mag.cal.offY) * mag.cal.sclY;
  mag.z = (rz - mag.cal.offZ) * mag.cal.sclZ;
}

// курс по компасу с компенсацией наклона, 0..360
float magHeading(bool useTilt) {
  float mx = mag.x, my = mag.y, mz = mag.z;
  float xh = mx, yh = my;
  if (useTilt) {
    float p = imu.pitch * DEG_TO_RAD, r = imu.roll * DEG_TO_RAD;
    xh = mx * cos(p) + my * sin(r) * sin(p) + mz * cos(r) * sin(p);
    yh = my * cos(r) - mz * sin(r);
  }
  float h = atan2(-yh, xh) * RAD_TO_DEG + MAG_DECLINATION_DEG + HEADING_OFFSET_DEG;
  while (h < 0) h += 360;
  while (h >= 360) h -= 360;
  return h;
}

// GPS NEO-6M: разбор NMEA ($GPRMC/$GNRMC, $GPGGA/$GNGGA)
struct Gps {
  unsigned long lastSentence = 0;   // любая валидная строка: модуль жив
  bool  fix = false;
  long  latE5 = 0, lonE5 = 0;       // градусы × 100000
  uint8_t sats = 0;
  float speedKmh = 0;
  float course = 0;
  bool  courseValid = false;
  char  buf[100];
  uint8_t len = 0;
} gps;

// "ddmm.mmmmm" -> градусы × 100000, без float (на AVR float: всего 7 знаков)
bool nmeaCoord(const char *s, uint8_t degDigits, long &out) {
  if (!s || !*s) return false;
  long deg = 0;
  for (uint8_t i = 0; i < degDigits; i++) {
    if (!isdigit(s[i])) return false;
    deg = deg * 10 + (s[i] - '0');
  }
  s += degDigits;
  long minE5 = 0;              // минуты × 100000
  uint8_t frac = 0;
  bool dot = false;
  for (; *s; s++) {
    if (*s == '.') { dot = true; continue; }
    if (!isdigit(*s)) break;
    if (dot) { if (frac >= 5) continue; frac++; }
    minE5 = minE5 * 10 + (*s - '0');
  }
  while (frac < 5) { minE5 *= 10; frac++; }
  out = deg * 100000L + minE5 / 60;
  return true;
}

// разбить строку NMEA по запятым (на месте)
uint8_t nmeaSplit(char *s, char **f, uint8_t maxF) {
  uint8_t n = 0;
  f[n++] = s;
  for (; *s && n < maxF; s++) {
    if (*s == ',') { *s = '\0'; f[n++] = s + 1; }
  }
  return n;
}

void gpsHandleSentence(char *line) {
  // проверка контрольной суммы "*HH"
  char *star = strrchr(line, '*');
  if (line[0] != '$' || !star) return;
  uint8_t sum = (uint8_t)strtoul(star + 1, NULL, 16);
  if (xorSum(line + 1, star - line - 1) != sum) return;
  *star = '\0';
  gps.lastSentence = millis();

  char *f[20];
  uint8_t n = nmeaSplit(line, f, 20);
  const char *type = f[0] + 3;   // "$GPRMC" -> "RMC"

  if (strcmp(type, "RMC") == 0 && n >= 9) {
    // 1 время, 2 статус A/V, 3 lat, 4 N/S, 5 lon, 6 E/W, 7 скорость (узлы), 8 курс
    gps.fix = (f[2][0] == 'A');
    long la, lo;
    if (gps.fix && nmeaCoord(f[3], 2, la) && nmeaCoord(f[5], 3, lo)) {
      gps.latE5 = (f[4][0] == 'S') ? -la : la;
      gps.lonE5 = (f[6][0] == 'W') ? -lo : lo;
    } else {
      gps.fix = false;
    }
    gps.speedKmh = atof(f[7]) * 1.852;
    gps.courseValid = gps.fix && f[8][0] && gps.speedKmh >= GPS_COURSE_MIN_KMH;
    if (gps.courseValid) gps.course = atof(f[8]);
  } else if (strcmp(type, "GGA") == 0 && n >= 8) {
    // 6 качество фиксации, 7 число спутников
    gps.sats = (uint8_t)atoi(f[7]);
  }
}

void gpsPoll() {
  while (GPS.available()) {
    char c = GPS.read();
    if (c == '\r') continue;
    if (c == '\n') {
      gps.buf[gps.len] = '\0';
      if (gps.len) gpsHandleSentence(gps.buf);
      gps.len = 0;
    } else if (gps.len < sizeof(gps.buf) - 1) {
      gps.buf[gps.len++] = c;
    } else {
      gps.len = 0;
    }
  }
}

// курс: компас + гироскоп, без компаса: курс GPS на ходу
float fusedHeading = 0;
bool  headingValid = false;

void headingUpdate(float dt) {
  bool magOk = mag.chip != MAG_NONE && millis() - mag.lastOk < SENSOR_STALE_MS;
  bool imuOk = imu.present && millis() - imu.lastOk < SENSOR_STALE_MS;
  if (magOk) {
    float m = magHeading(imuOk);
    if (!headingValid) { fusedHeading = m; headingValid = true; return; }
    // гироскоп сглаживает быстрые повороты, компас убирает дрейф
    float predicted = fusedHeading + (imuOk ? imu.yawRate * dt : 0);
    float err = m - predicted;
    while (err > 180) err -= 360;
    while (err < -180) err += 360;
    fusedHeading = predicted + 0.05 * err;
  } else if (gps.courseValid && millis() - gps.lastSentence < GPS_STALE_MS) {
    fusedHeading = gps.course;
    headingValid = true;
  } else if (headingValid && imuOk) {
    fusedHeading += imu.yawRate * dt;   // компас пропал: недолго держимся на гироскопе
  } else {
    headingValid = false;
  }
  while (fusedHeading < 0) fusedHeading += 360;
  while (fusedHeading >= 360) fusedHeading -= 360;
}

// планировщик датчиков
unsigned long lastImuAt = 0, lastMagAt = 0, lastProbeAt = 0, lastHeadingAt = 0;

void sensorsBegin() {
  GPS.begin(9600);

  Serial.println(F("I2C: checking bus..."));
  i2cBusOk = i2cBusCheck();
  if (i2cBusOk) {
    si2cBegin();                       // A8/A9, ~70 кГц; зависшая шина: таймаут 1 мс на такт
    Serial.println(F("I2C: bus OK"));
  } else {
    Serial.println(F("I2C: disabled - gyro and compass off until reset"));
  }

  imu.present = mpuInit();
  Serial.println(imu.present ? F("MPU6050: found") : F("MPU6050: not found"));
  if (imu.present) imuStartCal();

  magInit();
  if (mag.chip == MAG_QMC)      Serial.println(F("GY-271: QMC5883L found"));
  else if (mag.chip == MAG_HMC) Serial.println(F("GY-271: HMC5883L found"));
  else                          Serial.println(F("GY-271: not found"));
  magLoadCal();
}

void sensorsUpdate() {
  unsigned long now = millis();
  gpsPoll();

  if (now - lastImuAt >= IMU_PERIOD_MS) {
    lastImuAt = now;
    imuUpdate();
  }
  if (now - lastMagAt >= MAG_PERIOD_MS) {
    lastMagAt = now;
    magUpdate();
  }
  if (now - lastHeadingAt >= 20) {
    float dt = lastHeadingAt ? (now - lastHeadingAt) / 1000.0 : 0.02;
    if (dt > 0.2) dt = 0.02;
    lastHeadingAt = now;
    headingUpdate(dt);
  }
  // датчик отвалился или его подключили на ходу: ищем заново
  if (now - lastProbeAt >= REPROBE_MS) {
    lastProbeAt = now;
    if (!imu.present || now - imu.lastOk > SENSOR_STALE_MS) {
      bool was = imu.present;
      imu.present = mpuInit();
      if (imu.present && !was) { Serial.println(F("MPU6050: found")); imuStartCal(); }
    }
    if (mag.chip == MAG_NONE || now - mag.lastOk > SENSOR_STALE_MS) {
      MagChip was = mag.chip;
      magInit();
      if (mag.chip != MAG_NONE && was == MAG_NONE) Serial.println(F("GY-271: found"));
    }
  }
}

// маски модулей: что работает сейчас / что вообще стоит на платформе
uint8_t modsOk() {
  unsigned long now = millis();
  uint8_t m = 0;
  if (gps.lastSentence && now - gps.lastSentence < GPS_STALE_MS)            m |= MOD_GPS;
  if (imu.present && imu.lastOk && now - imu.lastOk < SENSOR_STALE_MS)       m |= MOD_GYRO;
  if (mag.chip != MAG_NONE && mag.lastOk && now - mag.lastOk < SENSOR_STALE_MS) m |= MOD_COMPASS;
  return m;
}

// "установлен" = хоть раз отозвался с момента включения; пропал: значит Failure
uint8_t modsPresent() {
  uint8_t m = 0;
  if (gps.lastSentence) m |= MOD_GPS;
  if (imu.lastOk)       m |= MOD_GYRO;
  if (mag.lastOk)       m |= MOD_COMPASS;
  return m;
}

// батарея: делитель на A5
// Есть ли делитель, проверяем внутренней подтяжкой: без делителя вход "висит" и подтяжка
// тянет его к 5 В (АЦП ~1023); с делителем 10k на GND напряжение заметно ниже.
bool  vbatPresent = false;
float vbatMv = 0;
unsigned long lastVbatAt = 0, lastVbatProbeAt = 0;

bool vbatProbe() {
  pinMode(VBAT_PIN, INPUT_PULLUP);
  delay(20);                               // 100 нФ на входе должны зарядиться
  int raw = analogRead(VBAT_PIN);
  pinMode(VBAT_PIN, INPUT);
  return raw < 1000;
}

void vbatUpdate() {
  unsigned long now = millis();
  // делителя нет: раз в 10 с проверяем снова (вдруг подключили); есть: просто меряем
  if (!vbatPresent && (now - lastVbatProbeAt >= 10000 || !lastVbatProbeAt)) {
    bool first = lastVbatProbeAt == 0;
    lastVbatProbeAt = now ? now : 1;
    vbatPresent = vbatProbe();
    if (vbatPresent || first)            // журнал: только при первой проверке и при находке
      Serial.println(vbatPresent ? F("VBAT: divider found on A5") : F("VBAT: no divider on A5"));
    if (!vbatPresent) return;
  }
  if (!vbatPresent || now - lastVbatAt < VBAT_PERIOD_MS) return;
  lastVbatAt = now;
  float mv = analogRead(VBAT_PIN) * (VBAT_VREF * 1000.0 / 1023.0) * VBAT_DIVIDER;
  if (mv > 2000) mv += VBAT_DIODE_MV;      // без +36V (только USB)…0, а не 1 В
  vbatMv = vbatMv ? vbatMv * 0.8 + mv * 0.2 : mv;   // сглаживание: просадки от моторов
}

uint16_t battField() {
  return vbatPresent ? (uint16_t)constrain(lround(vbatMv), 0, 65000) : BATT_NONE;
}

// число с одним знаком после точки, без printf-float (на AVR %f не работает)
void fmt1(char *out, size_t n, float v) {
  long t = lround(v * 10);
  bool neg = t < 0;
  if (neg) t = -t;
  snprintf(out, n, "%s%ld.%ld", neg ? "-" : "", t / 10, t % 10);
}

// градусы × 100000 -> "50.45012"
void fmtE5(char *out, size_t n, long v) {
  bool neg = v < 0;
  if (neg) v = -v;
  snprintf(out, n, "%s%ld.%05ld", neg ? "-" : "", v / 100000L, v % 100000L);
}


// ===========================================================================
// МОТОРЫ (ZS-X11H)
// ===========================================================================
struct Motor {
  int   target;            // требуемый газ со знаком, -100..100 %
  float current;           // фактический газ, 0..100 % (направление: в isForward)
  bool  isForward;         // как сейчас выставлен DIR
  bool  wantForward;       // куда нужно ехать (DIR сменится только на нуле)
  bool  brake;             // тормоз по команде BRAKE
  bool  idleBrake;         // автотормоз на стоянке (AUTO_BRAKE_IDLE)
  unsigned long zeroSince; // с какого момента стоим на нуле
};
Motor motors[NUM_MOTORS];
unsigned long targetAt[NUM_MOTORS] = {};  // время последней команды газа по каждому мотору

unsigned long lastRampAt = 0;

// газ: аппаратный PWM, если пин умеет, иначе программный на таймере 2
bool hwPwm[NUM_MOTORS];
volatile uint8_t *swPort[NUM_MOTORS];
uint8_t swMask[NUM_MOTORS];
volatile uint8_t swDuty[NUM_MOTORS] = {0, 0, 0, 0};   // 0..64
volatile uint8_t swPhase = 0;

ISR(TIMER2_COMPB_vect) {                // 31.25 кГц, 64 шага = PWM ~490 Гц
  if (++swPhase >= 64) swPhase = 0;
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    if (hwPwm[i]) continue;
    if (swPhase < swDuty[i]) *swPort[i] |= swMask[i];
    else                     *swPort[i] &= ~swMask[i];
  }
}

void gasBegin() {
  bool anySw = false;
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    uint8_t p = PIN_GAS[i];
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
    hwPwm[i] = digitalPinHasPWM(p);
    if (hwPwm[i]) {
      if (p == 2 || p == 3 || p == 5)  TCCR3B = (TCCR3B & 0xF8) | 0x01;   // 31 кГц
      else if (p >= 6 && p <= 8)       TCCR4B = (TCCR4B & 0xF8) | 0x01;
      else if (p == 11 || p == 12)     TCCR1B = (TCCR1B & 0xF8) | 0x01;
      else if (p >= 44 && p <= 46)     TCCR5B = (TCCR5B & 0xF8) | 0x01;
      analogWrite(p, 0);
    } else {
      swPort[i] = portOutputRegister(digitalPinToPort(p));
      swMask[i] = digitalPinToBitMask(p);
      anySw = true;
    }
  }
  if (anySw) {
    noInterrupts();
    TCCR2A = (1 << WGM21);   // CTC
    TCCR2B = (1 << CS21);    // /8 -> 2 МГц
    OCR2A  = 63;             // 31.25 кГц
    OCR2B  = 0;
    TIMSK2 = (1 << OCIE2B);  // COMPA не трогаем: его использует tone()
    interrupts();
  }
}

bool pivotGap = false;   // сейчас тот миг, когда газ убран для перевзвода драйвера

void outputGas(uint8_t i) {
  const Motor &m = motors[i];
  int v = 0;
  if (!m.brake && m.current > 0 && !pivotGap) v = (int)(m.current * 255 / 100 + 0.5f);
  v = constrain(v, 0, 255);
  if (hwPwm[i]) analogWrite(PIN_GAS[i], v);
  else          swDuty[i] = (uint8_t)((v * 64L + 127) / 255);
}

void applyDir(uint8_t i) {
  bool reverse = (motors[i].isForward == dirInvert[i]);
  digitalWrite(PIN_DIR[i], reverse ? LOW : HIGH);
}

void applyBrake(uint8_t i) {
  bool on = motors[i].brake || motors[i].idleBrake;
  bool level = on ? BRAKE_ACTIVE_HIGH : !BRAKE_ACTIVE_HIGH;
  digitalWrite(PIN_BRAKE[i], level ? HIGH : LOW);
}

void setTarget(uint8_t i, int pct) {
  Motor &m = motors[i];
  if (estopLatched) return;
  targetAt[i] = millis();
  m.target = constrain(pct, -100, 100);
  if (m.target != 0) m.wantForward = m.target > 0;
  if (m.target != 0 && (m.brake || m.idleBrake)) {   // поехали: тормоз отпускаем
    m.brake = false;
    m.idleBrake = false;
    applyBrake(i);
  }
}

void setBrake(bool on) {
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    Motor &m = motors[i];
    m.brake = on;
    if (on) { m.target = 0; m.current = 0; }
    outputGas(i);
    applyBrake(i);
  }
}

void stopAll() {   // плавно до нуля
  for (uint8_t i = 0; i < NUM_MOTORS; i++) motors[i].target = 0;
}

bool anyMotorActive() {
  for (uint8_t i = 0; i < NUM_MOTORS; i++)
    if (motors[i].target != 0 || motors[i].current > 0) return true;
  return false;
}

// шаг плавного разгона/торможения, каждые RAMP_MS
void rampMotors() {
  // разворот на месте: колёса крутятся в разные стороны
  static unsigned long pivotSince = 0;
  // стороны едут в разные стороны: сравниваем левый A (M1) и правый C (M3).
  bool pivot = PIVOT_REARM && (long)motors[0].target * motors[2].target < 0 &&
               motors[0].current > 0 && motors[2].current > 0;
  if (!pivot) { pivotSince = 0; pivotGap = false; }
  else {
    if (!pivotSince) pivotSince = millis();
    unsigned long t = (millis() - pivotSince) % (PIVOT_REARM_MS + PIVOT_REARM_OFF);
    pivotGap = (millis() - pivotSince) >= PIVOT_REARM_MS && t >= PIVOT_REARM_MS;
  }
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    Motor &m = motors[i];
    bool wantForward = m.wantForward;
    int goal = (wantForward != m.isForward || m.brake) ? 0 : abs(m.target);

    if (m.current < goal) {
      if (m.current == 0) m.current = min(goal, START_KICK_PCT);   // толчок с места
      else                m.current = min((float)goal, m.current + RAMP_UP_PCT);
    } else if (m.current > goal) {
      m.current = max((float)goal, m.current - RAMP_DOWN_PCT);
      if (goal == 0 && m.current < 3) m.current = 0;
    }

    if (m.current == 0) {
      if (!m.zeroSince) m.zeroSince = millis();
      if (wantForward != m.isForward && millis() - m.zeroSince >= DIR_PAUSE_MS) {
        m.isForward = wantForward;
        applyDir(i);
        Serial.print(F("Motor "));
        Serial.print((char)('A' + i));
        Serial.println(m.isForward ? F(" -> forward") : F(" -> reverse"));
      }
    } else {
      m.zeroSince = 0;
    }

    // уже стоим на тормозе (в том числе с момента включения): держим, пока не дадут газ;
    // иначе тормоз включается через AUTO_BRAKE_DELAY_MS после остановки
    bool idle = AUTO_BRAKE_IDLE && m.target == 0 && m.current == 0 &&
                (m.idleBrake || (m.zeroSince && millis() - m.zeroSince >= AUTO_BRAKE_DELAY_MS));
    if (idle != m.idleBrake) {
      m.idleBrake = idle;
      applyBrake(i);
    }
    outputGas(i);
  }
}

// поле ma/mb в ответе: газ со знаком -255..255 | MOTOR_BRAKE | MOTOR_REV
int16_t motorValue(uint8_t i) {
  const Motor &m = motors[i];
  if (m.brake)                    return MOTOR_BRAKE;
  if (m.wantForward != m.isForward) return MOTOR_REV;
  int v = (int)(m.current * 255 / 100 + 0.5f);
  return m.isForward ? v : -v;
}

// ===========================================================================
// КОМАНДЫ
// ===========================================================================
int motorIndex(char c) {
  if (c >= '1' && c < '1' + NUM_MOTORS) return c - '1';
  return -1;
}

// газ со знаком для стороны: левая (A, B) и правая (C, D)
void setSides(int left, int right) {
  for (uint8_t i = 0; i < NUM_MOTORS; i++) setTarget(i, SIDE[i] == 0 ? left : right);
}

// калибровка направления: маска в EEPROM
void dirInvLoad() {
  uint16_t magic;
  uint8_t mask;
  EEPROM.get(DIRINV_EEPROM_ADDR, magic);
  EEPROM.get(DIRINV_EEPROM_ADDR + 2, mask);
  bool saved = magic == DIRINV_MAGIC;
  for (uint8_t i = 0; i < NUM_MOTORS; i++)
    dirInvert[i] = saved ? (mask >> i) & 1 : DIR_INVERT_DEFAULT[i];
  Serial.println(saved ? F("DIRINV: loaded from EEPROM") : F("DIRINV: defaults"));
}

void dirInvPrint() {
  Serial.print(F("DIRINV:"));
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    Serial.print(' ');
    Serial.print((char)('A' + i));
    Serial.print(dirInvert[i] ? F("=inv") : F("=norm"));
  }
  Serial.println();
}

void dirInvSave() {
  uint8_t mask = 0;
  for (uint8_t i = 0; i < NUM_MOTORS; i++) if (dirInvert[i]) mask |= 1 << i;
  EEPROM.put(DIRINV_EEPROM_ADDR, DIRINV_MAGIC);
  EEPROM.put(DIRINV_EEPROM_ADDR + 2, mask);
}

// "D:-40:75" -> true, l=-40, r=75
bool parseDrive(const char *s, int &l, int &r) {
  char *end;
  long a = strtol(s, &end, 10);
  if (end == s || *end != ':') return false;
  const char *s2 = end + 1;
  long b = strtol(s2, &end, 10);
  if (end == s2 || *end != '\0') return false;
  l = constrain(a, -100, 100);
  r = constrain(b, -100, 100);
  return true;
}

// езда с пульта (кадр DRIVE или текст D:<л>:<п>): действует DRIVE_LEASE_MS
void applyDrive(int l, int r) {
  l = constrain(l, -100, 100);
  r = constrain(r, -100, 100);
  if (estopLatched) return;
  failsafeTripped = false;
  setSides(l, r);
}

uint8_t execute(char *cmd) {
  if (strcasecmp(cmd, "PING") == 0) return ACK_PONG;
  if (strcasecmp(cmd, "ESTOP:RESET") == 0) {
    if (estopLatched) {
      setBrake(true);
      estopLatched = false;
    }
    return ACK_OK;
  }
  if (estopLatched) return ACK_ESTOP;

  if ((cmd[0] == 'D' || cmd[0] == 'd') && cmd[1] == ':') {   // D:<лев>:<прав>
    int l, r;
    if (!parseDrive(cmd + 2, l, r)) return ACK_BADARG;
    applyDrive(l, r);
    return ACK_DRIVE;
  }

  if (strcasecmp(cmd, "STOP") == 0) {
    stopAll();
    bool anyBrake = false;
    for (uint8_t i = 0; i < NUM_MOTORS; i++) anyBrake |= motors[i].brake;
    if (anyBrake) setBrake(false);
    return ACK_STOPPED;
  }

  if (strcasecmp(cmd, "BRAKE") == 0 || strcasecmp(cmd, "BRAKE:ON") == 0) {
    setBrake(true);
    return ACK_BRAKE;
  }
  if (strcasecmp(cmd, "BRAKE:OFF") == 0) {
    setBrake(false);
    return ACK_OK;
  }

  if (strncasecmp(cmd, "MOVE:", 5) == 0) {
    char *dirName = cmd + 5;
    char *colon = strchr(dirName, ':');
    if (!colon) return ACK_BADARG;
    *colon = '\0';
    int pct = constrain(atoi(colon + 1), 0, 100);
    int a, b;
    if      (strcasecmp(dirName, "FWD") == 0)   { a = pct;  b = pct;  }
    else if (strcasecmp(dirName, "BACK") == 0)  { a = -pct; b = -pct; }
    else if (strcasecmp(dirName, "LEFT") == 0)  { a = -pct; b = pct;  }   // разворот на месте
    else if (strcasecmp(dirName, "RIGHT") == 0) { a = pct;  b = -pct; }
    else return ACK_BADARG;
    failsafeTripped = false;
    setSides(a, b);
    return ACK_MOVING;
  }

  if (strcasecmp(cmd, "CAL:MAG") == 0) {
    if (mag.chip == MAG_NONE) return ACK_NOMAG;
    magStartCal();
    return ACK_CALMAG;
  }
  if (strcasecmp(cmd, "CAL:GYRO") == 0) {
    if (!imu.present) return ACK_NOGYRO;
    imuStartCal();
    return ACK_CALGYRO;
  }

  if (strcasecmp(cmd, "BEEP") == 0) {               // найти платформу на слух
    sigPlay(SIG_FIND);
    return ACK_OK;
  }
  if (strcasecmp(cmd, "BUZZ:OFF") == 0 || strcasecmp(cmd, "BUZZ:ON") == 0) {
    buzzMuted = strcasecmp(cmd, "BUZZ:OFF") == 0;
    if (buzzMuted) { sigCode = NULL; sigQueued = 0; buzz(false); }
    buzzSave();
    Serial.println(buzzMuted ? F("BUZZ: muted") : F("BUZZ: on"));
    if (!buzzMuted) sigPlay(SIG_DONE);
    return ACK_OK;
  }
  if (strncasecmp(cmd, "DIRINV:", 7) == 0) {        // DIRINV:3, перевернуть мотор C
    if (cmd[7] == '?') { dirInvPrint(); return ACK_OK; }
    int i = motorIndex(cmd[7]);
    if (i < 0 || cmd[8] != '\0') return ACK_BADARG;
    if (anyMotorActive()) return ACK_BUSY;          // только на стоянке: DIR меняется "на ходу"
    dirInvert[i] = !dirInvert[i];
    applyDir(i);
    dirInvSave();
    dirInvPrint();
    sigPlay(SIG_DONE);
    return ACK_DIRSAVED;
  }

  char c0 = toupper(cmd[0]);
  if (c0 == 'T' && isdigit(cmd[1])) {             // T1 200: газ 0..255, направление прежнее
    int i = motorIndex(cmd[1]);
    if (i < 0) return ACK_NOMOTOR;
    int pct = map(constrain(atoi(cmd + 2), 0, 255), 0, 255, 0, 100);
    failsafeTripped = false;
    setTarget(i, motors[i].wantForward ? pct : -pct);
    return ACK_OK;
  }
  if (c0 == 'R' && isdigit(cmd[1]) && cmd[2] == '\0') {   // R1: сменить направление (с остановкой)
    int i = motorIndex(cmd[1]);
    if (i < 0) return ACK_NOMOTOR;
    Motor &m = motors[i];
    m.target = 0;                      // встанет, постоит DIR_PAUSE_MS и переключит DIR
    m.wantForward = !m.wantForward;
    return ACK_OK;
  }

  return ACK_UNKNOWN;
}

// ===========================================================================
// РАДИО (бинарный протокол, см. radio_proto.h)
// ===========================================================================
uint8_t pingCounter = 0;
unsigned long rxFrames = 0;           // для журнала "связь есть" раз в 5 с
uint8_t lastCmdSeq = 0, lastCmdAck = ACK_OK;
bool    haveLastCmd = false;
unsigned long lastCmdAt = 0;
// Повтор команды пульт шлёт в течение ~1 с. SEQ: 1 байт и через 256 кадров (~40 с)
// повторяется, поэтому "тот же SEQ" считаем повтором только в этом окне.
const unsigned long CMD_DEDUP_MS = 3000;

void radioSend(uint8_t type, uint8_t seq, const void *payload, uint8_t n) {
  uint8_t frame[RADIO_MAX_FRAME];
  uint8_t len = radioBuild(frame, type, seq, payload, n);
  waitAUX();
  E32.write(frame, len);
}

void fillStatus(StatusPayload &st, uint8_t ack) {
  st.ack = ack;
  st.status = estopLatched ? 2 : (failsafeTripped ? 1 : 0);   // 2 = ESTOP, 1 = был failsafe
  st.modsOk = modsOk();
  st.modsPresent = modsPresent();
  st.battMv = battField();
  st.ma = motorValue(0);
  st.mb = motorValue(1);
  st.mc = motorValue(2);
  st.md = motorValue(3);
}

void sendStatus(uint8_t seq, uint8_t ack) {
  StatusPayload st;
  fillStatus(st, ack);
  radioSend(T_STATUS, seq, &st, sizeof(st));
}

void sendSensors(uint8_t seq) {
  struct __attribute__((packed)) { StatusPayload st; SensorPayload se; } p;
  fillStatus(p.st, ACK_PONG);
  unsigned long now = millis();
  bool imuOk = imu.present && now - imu.lastOk < SENSOR_STALE_MS;
  bool gpsOk = gps.fix && now - gps.lastSentence < GPS_STALE_MS;
  p.se.latE5   = gpsOk ? gps.latE5 : COORD_NONE;
  p.se.lonE5   = gpsOk ? gps.lonE5 : COORD_NONE;
  p.se.pitch10 = imuOk ? (int16_t)lround(imuPitch() * 10) : ANGLE_NONE;
  p.se.roll10  = imuOk ? (int16_t)lround(imuRoll() * 10) : ANGLE_NONE;
  p.se.hdg10   = headingValid ? (uint16_t)(lround(fusedHeading * 10) % 3600) : HDG_NONE;
  p.se.sats    = gps.sats;
  radioSend(T_SENSORS, seq, &p, sizeof(p));
}

void handleFrame() {
  uint8_t type = radio.type(), seq = radio.seq(), n = radio.payloadLen();
  const uint8_t *pl = radio.payload();
  lastCommandAt = millis();
  everLinked = true;
  rxFrames++;

  switch (type) {
    case T_DRIVE:                       // без ответа
      if (n >= 2) applyDrive((int8_t)pl[0], (int8_t)pl[1]);
      break;

    case T_PING:
      if (++pingCounter >= SENSOR_EVERY_PING) {
        pingCounter = 0;
        sendSensors(seq);
      } else {
        sendStatus(seq, ACK_PONG);
      }
      break;

    case T_ESTOP:
      haveLastCmd = false;  // подтверждения до остановки больше не действуют
      setBrake(true);
      estopLatched = true;
      Serial.println(F("ESTOP"));
      sendStatus(seq, ACK_ESTOP);
      break;

    case T_CMD: {
      // повтор той же команды (ответ потерялся): не выполняем второй раз
      if (haveLastCmd && seq == lastCmdSeq && millis() - lastCmdAt < CMD_DEDUP_MS) {
        sendStatus(seq, lastCmdAck);
        break;
      }
      char cmd[RADIO_MAX_PAYLOAD + 1];
      memcpy(cmd, pl, n);
      cmd[n] = '\0';
      char logCmd[24];
      strncpy(logCmd, cmd, sizeof(logCmd) - 1);
      logCmd[sizeof(logCmd) - 1] = '\0';
      uint8_t ack = execute(cmd);
      lastCmdSeq = seq;
      lastCmdAck = ack;
      lastCmdAt = millis();
      haveLastCmd = true;
      sendStatus(seq, ack);
      Serial.print(F("RX #"));
      Serial.print(seq);
      Serial.print(F(": "));
      Serial.print(logCmd);
      Serial.print(F(" -> "));
      Serial.println(ackName(ack));
      break;
    }

    default:
      break;                            // неизвестный тип: молчим
  }
}

void pollRadio() {
  while (E32.available()) {
    if (radio.feed((uint8_t)E32.read())) handleFrame();
  }
}

// ===========================================================================
// СИГНАЛЫ: когда пищать и как мигать (см. таблицу в начале файла)
// ===========================================================================
const unsigned long LOST_REPEAT_MS = 10000, ESTOP_REPEAT_MS = 5000;
const unsigned long BATT_LOW_REPEAT_MS = 30000, BATT_CRIT_REPEAT_MS = 10000, BATT_CONFIRM_MS = 5000;
const uint8_t  BATT_CELLS = 10;
const uint16_t BATT_LOW_MV_CELL = 3300, BATT_CRIT_MV_CELL = 3100, BATT_HYST_MV_CELL = 50;

bool linkWasUp = false;
unsigned long lostRepeatAt = 0, estopRepeatAt = 0, battRepeatAt = 0, battBelowSince = 0;
bool estopWas = false;
uint8_t battLevel = 0;                   // 0 норма, 1 низкая, 2 критическая
uint8_t modsFailedWas = 0;
unsigned long modsCheckAt = 0;

bool linkUp(unsigned long now) {
  return everLinked && now - lastCommandAt < FAILSAFE_MS;
}

void signalsUpdate() {
  unsigned long now = millis();
  bool up = linkUp(now);

  // связь
  if (up && !linkWasUp) sigPlay(SIG_LINK_UP);
  if (!up && linkWasUp) { sigPlay(SIG_LINK_LOST); lostRepeatAt = now + LOST_REPEAT_MS; }
  if (!up && everLinked && now >= lostRepeatAt) { sigPlay(SIG_LINK_LOST); lostRepeatAt = now + LOST_REPEAT_MS; }
  linkWasUp = up;

  // ESTOP
  if (estopLatched && (!estopWas || now >= estopRepeatAt)) {
    sigPlay(SIG_ESTOP);
    estopRepeatAt = now + ESTOP_REPEAT_MS;
  }
  estopWas = estopLatched;

  // батарея: уровень меняется, только если держится BATT_CONFIRM_MS (просадки от моторов: не тревога)
  if (vbatPresent && vbatMv > 0) {
    float cell = vbatMv / BATT_CELLS;
    uint8_t want = cell < BATT_CRIT_MV_CELL ? 2 : cell < BATT_LOW_MV_CELL ? 1 : 0;
    if (want < battLevel && cell > (battLevel == 2 ? BATT_CRIT_MV_CELL : BATT_LOW_MV_CELL) + BATT_HYST_MV_CELL) {
      battLevel = want;                    // поднялось с запасом: тревога снята сразу
      battBelowSince = 0;
    } else if (want > battLevel) {
      if (!battBelowSince) battBelowSince = now;
      if (now - battBelowSince >= BATT_CONFIRM_MS) { battLevel = want; battRepeatAt = now; }
    } else {
      battBelowSince = 0;
    }
    if (battLevel && now >= battRepeatAt) {
      sigPlay(battLevel == 2 ? SIG_BATT_CRIT : SIG_BATT_LOW);
      battRepeatAt = now + (battLevel == 2 ? BATT_CRIT_REPEAT_MS : BATT_LOW_REPEAT_MS);
    }
  }

  // датчик был и пропал
  if (now >= modsCheckAt) {
    modsCheckAt = now + 1000;
    uint8_t failed = modsPresent() & ~modsOk();
    if (failed & ~modsFailedWas) sigPlay(SIG_MODULE_FAIL);
    modsFailedWas = failed;
  }

  sigUpdate(now);

  // светодиод
  bool led;
  uint16_t t = now % 1000;
  if (estopLatched)                            led = (now / 100) % 2;          // 5 Гц
  else if (imu.calibrating || mag.calibrating) led = (now / 250) % 2;          // 2 Гц
  else if (!up)                                led = t < 80;                   // вспышка раз в 1 с
  else if (battLevel)                          led = !(t < 80 || (t >= 200 && t < 280));  // гаснет дважды
  else                                         led = true;
  digitalWrite(LED_PIN, led ? HIGH : LOW);
}

void setup() {
  uint8_t resetFlags = MCUSR;           // причина сброса (если загрузчик её не стёр)
#if USE_WATCHDOG
  MCUSR = 0;
  wdt_disable();                       // после сброса по watchdog: выключить, пока идёт setup
#endif
  pinMode(BUZZER_PIN, OUTPUT);
  buzz(false);
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  // Уровень BRK задаётся до pinMode(OUTPUT), чтобы исключить короткий импульс LOW.
  for (uint8_t i = 0; i < NUM_MOTORS; i++) dirInvert[i] = DIR_INVERT_DEFAULT[i];
  for (uint8_t i = 0; i < NUM_MOTORS; i++) {
    motors[i] = Motor{0, 0, true, true, false, AUTO_BRAKE_IDLE, 0};
    applyDir(i);
    applyBrake(i);
    pinMode(PIN_DIR[i], OUTPUT);
    pinMode(PIN_BRAKE[i], OUTPUT);
  }
  gasBegin();

  Serial.begin(115200);
  Serial.println(F("BOOT: platform firmware (4WD ZS-X11H, binary radio)"));
  dirInvLoad();                        // калибровка направлений из EEPROM
  for (uint8_t i = 0; i < NUM_MOTORS; i++) applyDir(i);
  dirInvPrint();

  E32.begin(9600);
  pinMode(AUX_PIN, INPUT);

  sensorsBegin();
  vbatUpdate();

  delay(500);
  bool radioOk = waitAUX(2000);
  Serial.println(radioOk ? F("E32 ready. Waiting for commands...")
                         : F("E32 AUX timeout - check wiring (AUX -> D12)"));
  buzzLoad();
  if (buzzMuted) Serial.println(F("BUZZ: muted (BUZZ:ON to enable)"));
  if (resetFlags & _BV(WDRF)) {
    Serial.println(F("RESET: watchdog - firmware hung and was restarted"));
    sigPlay(SIG_WDT_RESET);
  }
  if (radioOk) sigPlay(SIG_READY);
  else if (!buzzMuted)
    for (uint8_t i = 0; i < 3 && sigQueued < sizeof(sigQueue); i++) sigQueue[sigQueued++] = SIG_NO_RADIO;  // 3 раза подряд
  lastCommandAt = millis();
#if USE_WATCHDOG
  wdt_enable(WDTO_1S);
#endif
}

void loop() {
#if USE_WATCHDOG
  wdt_reset();
#endif
  pollRadio();
  sensorsUpdate();
  vbatUpdate();
  signalsUpdate();

  unsigned long now = millis();
  // PING и команды соседних моторов не продлевают тягу.
  for (uint8_t i = 0; i < NUM_MOTORS; ++i) {
    Motor &m = motors[i];
    if (m.target != 0 && now - targetAt[i] >= DRIVE_LEASE_MS) m.target = 0;
  }
  if (anyMotorActive() && now - lastCommandAt > FAILSAFE_MS && !failsafeTripped) {
    stopAll();
    failsafeTripped = true;
    Serial.println(F("FAILSAFE: no link, motors stopped"));
  }

  static unsigned long lastLinkLog = 0;
  if (now - lastLinkLog >= 5000) {        // кадры не печатаются по одному: сводка раз в 5 с
    lastLinkLog = now;
    Serial.print(F("LINK: "));
    Serial.print(rxFrames);
    Serial.print(F(" frames in 5 s"));
    if (radio.badCrc) { Serial.print(F(", bad CRC ")); Serial.print(radio.badCrc); }
    Serial.println(rxFrames ? F("") : F("  <- nothing from operator"));
    rxFrames = 0;
    radio.badCrc = 0;
  }

  if (now - lastRampAt >= RAMP_MS) {
    lastRampAt = now;
    rampMotors();
  }
}
