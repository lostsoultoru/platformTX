# platformTX

<p>
<img src="https://img.shields.io/badge/status-v0.5%20%C2%B7%20in%20development-f0743f" alt="Версия 0.5, в разработке">
<img src="https://img.shields.io/badge/board-Arduino%20Mega%202560-00979d" alt="Arduino Mega 2560">
<img src="https://img.shields.io/badge/radio-LoRa%20433%20MHz-3b82f6" alt="LoRa 433 МГц">
<img src="https://img.shields.io/badge/license-MIT%20%2F%20CERN--OHL--P-6b7280" alt="MIT и CERN-OHL-P">
</p>

**Наземный роботизированный комплекс с дистанционным управлением.**

Наземная станция platformTX уже позволяет управлять машиной и следить за её состоянием с ноутбука. В дальнейшем оператор сможет вести машину по видео с бортовой камеры и видеть маршрут на карте в том же окне.

*platformTX is a ground robotics project in development. Its goal is to bring remote control, live video, navigation and telemetry together at a single operator station.*

<p align="center"><img src="docs/dashboard.png" alt="Интерфейс наземной станции platformTX" width="860"></p>
<p align="center"><em>Наземная станция · демонстрационная телеметрия</em></p>

## Наземная станция

Оператор управляет движением с ноутбука. Команды передаются по LoRa, а в ответ станция получает данные о работе четырёх приводов и напряжении аккумулятора. График связи показывает задержку за последнюю минуту. Рядом видны потери пакетов.

Панели можно перемещать между мониторами. У каждого профиля своя раскладка приборов, настройки клавиш и тема оформления.

## Мобильная платформа

<p align="center"><a href="assembly/platformTX.pdf"><img src="assembly/layout.svg" alt="Общий вид мобильной платформы и размещение бортовых систем" width="820"></a></p>

За управление четырьмя приводами отвечает Arduino Mega 2560. У каждого колеса свой драйвер, поэтому бортовой контроллер может менять тягу левого и правого бортов независимо.

<p align="center"><img src="docs/platform.jpg" alt="Собранный прототип платформы" width="620"></p>

<p align="center"><a href="docs/first-drive.mp4"><img src="docs/first-drive.jpg" alt="Видео первой поездки платформы" width="620"></a></p>
<p align="center"><em>Первая поездка · нажмите, чтобы посмотреть видео</em></p>

**Комплекс в разработке.** Шасси собрано, радиосвязь с наземной станцией работает. Платформа уже ездит и поворачивает. Четвёртый привод ждёт драйвер, после его установки предстоят ходовые испытания. Затем планируется подключить бортовую камеру, GPS и датчики ориентации.

## Документация

[Общие чертежи](assembly/platformTX.pdf) · [Сборка и электроника](assembly/README.md) · [Модели для печати](parts/README.md) · [Настройка и запуск](operator_app/README.md)

## Лицензии

Прошивки и приложение оператора распространяются по лицензии [MIT](LICENSE). На конструкцию, чертежи, 3D-модели и документацию распространяется [CERN-OHL-P v2](LICENSE-HARDWARE).
