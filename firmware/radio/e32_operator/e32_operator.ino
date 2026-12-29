/*
  Arduino Nano и E32-433T30D. Мост USB/UART между пультом и радиоканалом.
  Оба модуля E32 настраиваются на 9,6 кбит/с через firmware/tools/e32_config.

  Подключение E32:
    E32 VCC -> Nano 5V      E32 M0  -> GND   (M0=M1=GND: обычный режим,
    E32 GND -> Nano GND     E32 M1  -> GND    прозрачная передача)
    E32 TXD -> Nano D2 (RX SoftwareSerial)
    E32 RXD -> Nano D3 (TX SoftwareSerial)
    E32 AUX -> Nano D4      (LOW = модуль занят, HIGH = свободен)

  UART с ПК: 9600 8N1, строки с '\n'.
  SoftwareSerial блокирует прерывания примерно на 1 мс при передаче байта.
  Более высокая скорость UART повышает риск потерь при приёме с ПК.

  ПК -> модуль:
    CMD:D:<лев>:<прав>   езда (-100..100), кадр DRIVE без ответа. Не копится в
                         очереди: новая заменяет ещё не отправленную.
    CMD:ESTOP            аварийный тормоз. Очищает очередь, уходит первым,
                         повторяется до подтверждения.
    CMD:ESTOP:RESET      снять блокировку после подтверждения ESTOP
    CMD:<команда>        любая другая команда (STOP, BRAKE, MOVE:..., CAL:...),
                         кадр CMD. STOP и BRAKE очищают очередь езды.

  Модуль -> ПК:
    INFO:BOOT:E32_READY | INFO:BOOT:E32_NO_AUX
    INFO:RETRY seq=<n>   ответа нет, команда повторена
    INFO:RX_STALE seq=<n>  ответ на старый запрос (отброшен)
    SENT:seq=<n>;cmd=<команда>   команда ушла в эфир (для DRIVE не печатается)
    TLM:seq=<n>;ack=<ответ>;status=<0..2>;mods=<ok/уст.>;batt=<мВ|->;ma=<A>;mb=<B>;mc=<C>;md=<D>
    TLM:seq=<n>;ack=PONG;status=..;mods=..;batt=..;ma=..;mb=..;mc=..;md=..;lat=..;lon=..;pitch=..;roll=..;hdg=..;sats=..
                                  ответ с датчиками (на часть PING)
    LOST:seq=<n>         ответа нет и после всех повторов
    LINK:tx=<кадров>;rx=<ответов>;lost=<потерь>;crc=<битых>   раз в 5 с
  status: 0 OK, 1 WARNING (был failsafe), 2 ESTOP (езда заблокирована до ESTOP:RESET)
  ma, mb, mc, md: моторы A, B (левые), C, D (правые): газ со знаком (-255..255),
  "B": тормоз, "R": идёт реверс; "-": датчика нет.

  В полудуплексном режиме PING, CMD и ESTOP требуют ответа, DRIVE передаётся без него.
  PING поддерживает контроль связи, но не продлевает действие команд движения.
*/

#include <SoftwareSerial.h>
#include "radio_proto.h"

#define E32_RX_PIN 2
#define E32_TX_PIN 3
#define AUX_PIN    4

SoftwareSerial e32(E32_RX_PIN, E32_TX_PIN);

const unsigned long PC_BAUD          = 9600;
const unsigned long HEARTBEAT_MS     = 500;
const unsigned long REPLY_TIMEOUT_MS = 350;   // эфир 9.6 кбит/с: PING + ответ с датчиками ~150 мс
const uint8_t       CMD_RETRIES      = 2;     // столько повторов CMD/ESTOP, если ответ потерялся
const unsigned long AUX_WAIT_MS      = 300;
const unsigned long LINK_REPORT_MS   = 5000;
const uint8_t       CMD_MAX          = 40;
const uint8_t       QUEUE_LEN        = 6;

// очередь команд от ПК
char    cmdQueue[QUEUE_LEN][CMD_MAX + 1];
uint8_t qHead = 0, qCount = 0;

// ожидание ответа
uint8_t       seqCounter = 0;
// Блокируем очередь с момента нажатия до подтверждённого сброса.
bool stopLocked = false;
bool stopConfirmed = false;
bool          waiting    = false;
uint8_t       waitSeq    = 0;
unsigned long sentAt     = 0;
unsigned long lastPingAt = 0;
// последняя команда, ждущая ответа (для повтора)
uint8_t  pendType = 0;
char     pendCmd[CMD_MAX + 1];
uint8_t  pendRetries = 0;

// статистика для LINK:
unsigned long statTx = 0, statRx = 0, statLost = 0, lastReportAt = 0;

char    pcBuf[CMD_MAX + 8];
uint8_t pcLen = 0;
RadioRx radio;

bool waitAUX(unsigned long timeoutMs = AUX_WAIT_MS) {
  unsigned long start = millis();
  while (digitalRead(AUX_PIN) == LOW) {
    if (millis() - start > timeoutMs) return false;  // защита от зависания
  }
  delay(2);
  return true;
}

bool isDriveCmd(const char *cmd) {
  return (cmd[0] == 'D' || cmd[0] == 'd') && cmd[1] == ':';
}

bool isUrgent(const char *cmd) {      // очищают езду в очереди
  return strcasecmp(cmd, "ESTOP") == 0 || strcasecmp(cmd, "STOP") == 0 ||
         strcasecmp(cmd, "BRAKE") == 0 || strcasecmp(cmd, "BRAKE:ON") == 0;
}

// "D:-40:75" -> true
bool parseDrive(const char *s, int &l, int &r) {
  char *end;
  long a = strtol(s, &end, 10);
  if (end == s || *end != ':') return false;
  const char *s2 = end + 1;
  long b = strtol(s2, &end, 10);
  if (end == s2 || (*end != '\0' && *end != ' ')) return false;
  l = constrain(a, -100, 100);
  r = constrain(b, -100, 100);
  return true;
}

// очередь
void queueClear() { qHead = 0; qCount = 0; }

void queuePushFront(const char *cmd) {
  if (qCount == QUEUE_LEN) qCount--;   // выбросить последнюю
  qHead = (qHead + QUEUE_LEN - 1) % QUEUE_LEN;
  strncpy(cmdQueue[qHead], cmd, CMD_MAX);
  cmdQueue[qHead][CMD_MAX] = '\0';
  qCount++;
}

void queuePush(const char *cmd) {
  if (isDriveCmd(cmd)) {               // езда: важна только самая свежая команда
    for (uint8_t k = 0; k < qCount; k++) {
      uint8_t idx = (qHead + k) % QUEUE_LEN;
      if (isDriveCmd(cmdQueue[idx])) {
        strncpy(cmdQueue[idx], cmd, CMD_MAX);
        cmdQueue[idx][CMD_MAX] = '\0';
        return;
      }
    }
  }
  if (qCount == QUEUE_LEN) {          // переполнение: выбрасываем самую старую
    qHead = (qHead + 1) % QUEUE_LEN;
    qCount--;
  }
  uint8_t tail = (qHead + qCount) % QUEUE_LEN;
  strncpy(cmdQueue[tail], cmd, CMD_MAX);
  cmdQueue[tail][CMD_MAX] = '\0';
  qCount++;
}

void handlePcLine(char *line) {
  if (strncmp(line, "CMD:", 4) != 0) return;
  char *cmd = line + 4;
  while (*cmd == ' ') cmd++;
  if (*cmd == '\0') return;
  if (strcasecmp(cmd, "ESTOP") == 0) {
    stopLocked = true;
    stopConfirmed = false;
    queueClear();
    queuePushFront(cmd);
    return;
  }
  if (stopLocked) {
    if (stopConfirmed && strcasecmp(cmd, "ESTOP:RESET") == 0) {
      queueClear();
      queuePushFront(cmd);
    } else {
      Serial.println(F("INFO:ESTOP_LOCKED"));
    }
    return;
  }
  if (isUrgent(cmd)) {
    queueClear();                     // стоп важнее всего, что ещё не ушло
    queuePushFront(cmd);
    return;
  }
  queuePush(cmd);
}

void pollPc() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      pcBuf[pcLen] = '\0';
      if (pcLen) handlePcLine(pcBuf);
      pcLen = 0;
    } else if (pcLen < sizeof(pcBuf) - 1) {
      pcBuf[pcLen++] = c;
    }
  }
}

// передача
void radioSend(uint8_t type, uint8_t seq, const void *payload, uint8_t n) {
  uint8_t frame[RADIO_MAX_FRAME];
  uint8_t len = radioBuild(frame, type, seq, payload, n);
  waitAUX();
  e32.write(frame, len);
  statTx++;
}

void expectReply(uint8_t seq) {
  waiting = true;
  waitSeq = seq;
  sentAt = millis();
}

void sendPending(uint8_t seq) {
  if (pendType == T_PING || pendType == T_ESTOP) radioSend(pendType, seq, NULL, 0);
  else radioSend(T_CMD, seq, pendCmd, strlen(pendCmd));
  expectReply(seq);
}

void sendCommand(const char *cmd) {
  int l, r;
  if (isDriveCmd(cmd)) {
    if (!parseDrive(cmd + 2, l, r)) {
      Serial.print(F("INFO:BAD_DRIVE "));
      Serial.println(cmd);
      return;
    }
    int8_t p[2] = {(int8_t)l, (int8_t)r};
    radioSend(T_DRIVE, ++seqCounter, p, 2);   // без ответа и без SENT
    return;
  }

  pendType = strcasecmp(cmd, "ESTOP") == 0 ? T_ESTOP :
             strcasecmp(cmd, "PING") == 0  ? T_PING  : T_CMD;
  strncpy(pendCmd, cmd, CMD_MAX);
  pendCmd[CMD_MAX] = '\0';
  pendRetries = (pendType == T_PING) ? 0 : CMD_RETRIES;   // PING не повторяем: следующий скоро
  uint8_t seq = ++seqCounter;
  sendPending(seq);

  Serial.print(F("SENT:seq="));
  Serial.print(seq);
  Serial.print(F(";cmd="));
  Serial.println(pendCmd);
}

// приём ответа платформы
void printMotor(int16_t v) {
  if (v == MOTOR_BRAKE) Serial.print('B');
  else if (v == MOTOR_REV) Serial.print('R');
  else Serial.print(v);
}

void printTenths(int16_t v) {            // 123 -> "12.3", -5 -> "-0.5"
  if (v < 0) { Serial.print('-'); v = -v; }
  Serial.print(v / 10);
  Serial.print('.');
  Serial.print(v % 10);
}

void printE5(int32_t v) {                // 5045012 -> "50.45012"
  if (v < 0) { Serial.print('-'); v = -v; }
  Serial.print(v / 100000L);
  Serial.print('.');
  char frac[6];
  snprintf(frac, sizeof(frac), "%05ld", (long)(v % 100000L));
  Serial.print(frac);
}

void printStatus(uint8_t seq, const StatusPayload &st) {
  Serial.print(F("TLM:seq="));    Serial.print(seq);
  Serial.print(F(";ack="));       Serial.print(ackName(st.ack));
  Serial.print(F(";status="));    Serial.print(st.status);
  Serial.print(F(";mods="));      Serial.print(st.modsOk); Serial.print('/'); Serial.print(st.modsPresent);
  Serial.print(F(";batt="));
  if (st.battMv == BATT_NONE) Serial.print('-'); else Serial.print(st.battMv);
  Serial.print(F(";ma="));        printMotor(st.ma);
  Serial.print(F(";mb="));        printMotor(st.mb);
  Serial.print(F(";mc="));        printMotor(st.mc);
  Serial.print(F(";md="));        printMotor(st.md);
}

void handleReply() {
  uint8_t type = radio.type(), seq = radio.seq(), n = radio.payloadLen();
  if (type != T_STATUS && type != T_SENSORS) return;
  if (!waiting || seq != waitSeq) {
    Serial.print(F("INFO:RX_STALE seq="));
    Serial.println(seq);
    return;
  }
  StatusPayload st;
  if (n < sizeof(st)) return;
  memcpy(&st, radio.payload(), sizeof(st));
  waiting = false;
  statRx++;
  if (st.status == 2) {
    stopLocked = stopConfirmed = true;
    queueClear();
  } else if (stopLocked && stopConfirmed && pendType == T_CMD &&
             strcasecmp(pendCmd, "ESTOP:RESET") == 0 && st.ack == ACK_OK) {
    stopLocked = stopConfirmed = false;
    queueClear();
  }

  printStatus(seq, st);
  if (type == T_SENSORS && n >= sizeof(StatusPayload) + sizeof(SensorPayload)) {
    SensorPayload se;
    memcpy(&se, radio.payload() + sizeof(StatusPayload), sizeof(se));
    Serial.print(F(";lat="));   if (se.latE5 == COORD_NONE) Serial.print('-'); else printE5(se.latE5);
    Serial.print(F(";lon="));   if (se.lonE5 == COORD_NONE) Serial.print('-'); else printE5(se.lonE5);
    Serial.print(F(";pitch=")); if (se.pitch10 == ANGLE_NONE) Serial.print('-'); else printTenths(se.pitch10);
    Serial.print(F(";roll="));  if (se.roll10 == ANGLE_NONE) Serial.print('-'); else printTenths(se.roll10);
    Serial.print(F(";hdg="));   if (se.hdg10 == HDG_NONE) Serial.print('-'); else printTenths((int16_t)se.hdg10);
    Serial.print(F(";sats="));  Serial.print(se.sats);
  }
  Serial.println();
}

void pollRadio() {
  while (e32.available()) {
    if (radio.feed((uint8_t)e32.read())) handleReply();
  }
}

void setup() {
  Serial.begin(PC_BAUD);
  e32.begin(9600);
  pinMode(AUX_PIN, INPUT);
  delay(500);
  Serial.println(waitAUX(2000) ? F("INFO:BOOT:E32_READY") : F("INFO:BOOT:E32_NO_AUX"));
}

void loop() {
  pollPc();
  pollRadio();
  unsigned long now = millis();

  if (waiting && now - sentAt > REPLY_TIMEOUT_MS) {
    waiting = false;
    // срочная команда пришла, пока ждали ответ на PING/команду: повтор подождёт
    bool urgentQueued = qCount > 0 && isUrgent(cmdQueue[qHead]);
    if (pendRetries > 0 && !urgentQueued) {
      pendRetries--;
      Serial.print(F("INFO:RETRY seq="));
      Serial.println(waitSeq);
      sendPending(waitSeq);            // тот же seq: платформа не выполнит дважды
    } else {
      statLost++;
      Serial.print(F("LOST:seq="));
      Serial.println(waitSeq);
    }
  }

  if (!waiting) {
    if (qCount > 0) {                  // команды: первыми: езда не ждёт PING
      char cmd[CMD_MAX + 1];
      strcpy(cmd, cmdQueue[qHead]);
      qHead = (qHead + 1) % QUEUE_LEN;
      qCount--;
      sendCommand(cmd);
    } else if (now - lastPingAt >= HEARTBEAT_MS) {
      lastPingAt = now;                // PING по своему таймеру: и во время езды
      sendCommand(stopLocked && !stopConfirmed ? "ESTOP" : "PING");
    }
  }

  if (now - lastReportAt >= LINK_REPORT_MS) {
    lastReportAt = now;
    Serial.print(F("LINK:tx="));   Serial.print(statTx);
    Serial.print(F(";rx="));       Serial.print(statRx);
    Serial.print(F(";lost="));     Serial.print(statLost);
    Serial.print(F(";crc="));      Serial.println(radio.badCrc);
    statTx = statRx = statLost = 0;
    radio.badCrc = 0;
  }
}
