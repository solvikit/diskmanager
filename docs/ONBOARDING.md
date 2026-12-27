# Quick Start для нового разработчика

## Первые шаги
1. Прочитать `docs/AI_CONTEXT.md` для понимания архитектуры.
2. Прочитать этот документ (`docs/ONBOARDING.md`) и `docs/DEVELOPMENT_GUIDE.md`.
3. Убедиться, что в системе установлены обязательные зависимости ОС:  
   `sudo apt install smartmontools hdparm fio gddrescue`
4. Настроить виртуальное окружение Python (если еще не создано):
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```
5. Установить зависимости Python:
   ```bash
   # Только для запуска приложения:
   pip install -r requirements.txt
   # Для разработки (добавляет pytest и пр.):
   pip install -r requirements-dev.txt
   ```
   Воспроизводимое окружение — `requirements.lock` (pip-compile).
6. Запустить приложение локально:
   ```bash
   python3 main.py
   ```

## Правила разработки
- **Структура TODO**: Разработка ведется по файлу `project_plan.md`. Нужно полностью завершить и протестировать TODO перед переходом к следующему. После завершения TODO – поставить галочку в markdown-файле и обновить документацию при необходимости.
- **Тесты**: Все функциональные изменения (особенно связанные с ядром, парсерами и защитными слоями) должны покрываться unit-тестами. Запускать из корня проекта с offscreen-платформой (тесты Qt не требуют дисплея):
  ```bash
  QT_QPA_PLATFORM=offscreen venv/bin/python3 -m pytest -q -p no:cacheprovider
  ```
  (`tests/conftest.py` уже выставляет `QT_QPA_PLATFORM=offscreen`, но явная переменная надёжнее для IDE/скриптов.)
- **Безопасность (Никакого Root!)**: Графический интерфейс **никогда** не запускается из-под суперпользователя. Используйте `core/privileged_helper.py`, чтобы обращаться к скрипту `/usr/libexec/diskmanager-helper.py` (или из папки `scripts/`) для привилегированных команд.
- **Фоновые Задачи**: Используйте только подкласс `QThread` для фоновых и долгих задач (`BenchmarkWorker`, `RecoveryWorker`), чтобы не фризить главный цикл Qt.
- **Запуск CLI Команд**: Не используйте `shell=True` в `subprocess.run()`. Аргументы передаются через list. Устанавливайте `timeout`, чтобы избежать зависаний парсинга `smartctl`.

## Где что искать
- **Точка Входа**: `main.py`
- **Мониторинг**: `modules/smart_monitor.py` (регулярный опрос дисков), `core/device_state_store.py` (сохранение состояния).
- **Сборка Данных**: `core/smart_parser.py` (парсинг вывода `smartctl`), `core/disk_device.py`.
- **UI и View**: Главное окно `ui/main_window.py`. Содержимое разделено по вкладкам (QStackedWidget) в папке `ui/views/` (напр., `benchmark_view.py`, `power_management_view.py`).
- **Бизнес-Логика Безопасности**: Посмотрите на `core/health_gatekeeper.py` и `core/power_manager.py`.
- **Конфигурация**: `core/app_config.py` - обертка над INI, предоставляющая свойства по умолчанию и загрузку.
- **Уведомления**: `modules/notifications.py` (логика notify-send / tray balloon notification с debounce механизмом).
