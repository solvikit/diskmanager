# Quick Start для нового разработчика

## Первые шаги

1. Получите исходники и настройте окружение по
   [CONTRIBUTING.ru.md](../CONTRIBUTING.ru.md#запуск-из-исходников): там описаны
   системные зависимости, venv и установка привилегированного helper.
2. Прочитайте [AI_CONTEXT.md](AI_CONTEXT.md) для понимания архитектуры и
   [AGENTS.md](../AGENTS.md) для правил версионирования.
3. Для разработки установите зависимости тестов из корня репозитория:
   ```bash
   venv/bin/pip install -r requirements-dev.txt
   ```
4. Запустите GUI обычным пользователем:
   ```bash
   venv/bin/python3 main.py
   ```

Фиксированные версии зависимостей приведены в `requirements.lock`.

## Правила разработки

- **Подготовка изменений**: Следуйте [CONTRIBUTING.ru.md](../CONTRIBUTING.ru.md): одна логическая правка на PR, проверки перед отправкой и обновление документации при изменении поведения.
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
