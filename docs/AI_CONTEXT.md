# DiskManager Project Context

## Обзор
Desktop-утилита для мониторинга дисков под KDE Plasma. Python 3.11+, PyQt6.

## Архитектура
- `core/`: слой данных, парсеры SMART, бизнес-логика защиты (gatekeeper)
- `modules/`: дополнительные функции и фоновые задачи (`smart_monitor.py`, `notifications.py`)
- `ui/`: графический интерфейс (PyQt6), разделенный на независимые панели (`views/`)
- `cli/`: `diskmanager_cli.py` — read-only CLI companion для headless/SSH
- `resources/`: иконки и прочие assets
- `scripts/`: вспомогательные скрипты (`diskmanager-helper.py`), запускаемые от root через `pkexec`

## Модули core/ (актуально на 2026-12)
- Данные и SMART: `smart_parser`, `smart_prober` (SAT/SCSI fallback-цепочка), `smart_thresholds`, `smart_attr_descriptions`, `disk_device`, `device_database`, `controller_identity`
- Состояние и события: `device_state_store`, `device_listener`, `history_store`, `telemetry_buffer`, `feature_store`, `audit_logger`
- Безопасность и гейты: `health_gatekeeper`, `mount_guard`, `expert_mode_gate`, `op_mode`, `privileged_helper`
- Операции: `benchmark_manager`, `power_manager`, `recovery_manager`, `recovery_tuning`, `recovery_worker`, `fs_repair_manager`, `maintenance_manager`, `autostart_manager`
- Аналитика и прогноз: `prognosis_engine`, `prognosis_contracts`, `advisory_engine`, `guided_decision`, `scalability_pipeline`
- Дистрибуция и сервисы: `dep_installer`, `dependency_checker`, `db_updater`, `diagnostic_bundle`, `bundle_exporter`, `mcp_server`, `i18n`, `app_config`

## Ключевые классы
- `DiskDevice`: унификация SMART данных, температур, wear-level.
- `SmartThresholds`: оценка состояния диска и рисков по каждому атрибуту.
- `SmartMonitor`: фоновый регулярный мониторинг устройств (в `QThread`).
- `DiskManagerTray`: системный трей и контекстное меню приложения.
- `DeviceStateStore`: централизованное хранилище состояния всех устройств.
- `PrognosisEngine`: оценка долговечности (lifetime) и рисков (rule-based v1).
- `BenchmarkManager` & `BenchmarkWorker`: бенчмаркинг дисков через `fio` с защитными механизмами.
- `PowerManager`: управление энергопотреблением (`hdparm`), Spindown таймеры.
- `AppConfig`: централизованный менеджер конфигурации (`config.ini`) с загрузкой/выгрузкой настроек.
- `smart_attr_descriptions`: словарь русскоязычных описаний ATA SMART атрибутов (ID 1–254) и NVMe псевдо-атрибутов (ID 1001–1014) с полем `watch` для критических подсказок.

## SettingsView — структура вкладок
- Вкладка `Общие`: UI/monitoring/prognosis/notifications/recovery/helper/advanced.
- Вкладка `Зависимости и База знаний`: `Dependency Center` + блок обновления `smartmontools drivedb`.
- Вкладка `MCP сервер`: параметры `diskmanager-mcp` (transport/host/port/log-level/strict-jsonrpc).

## SMART таблица в DiagnosticsView
- Столбцы таблицы SMART имеют **фиксированные единые ширины** для всех дисков (не изменяются при переключении устройства): ID=52px, Атрибут=Stretch, Значение=68px, Worst=58px, Порог=58px, Raw=110px, Статус=62px.
- Справа от таблицы — **панель «Описание атрибута»** (QSplitter horizontal). При выборе строки показывает русскоязычное название, подробное описание и подсказку `⚠` на что обращать внимание.
- Описания берутся из `core/smart_attr_descriptions.get_description(attr_id)`, язык — русский (фиксированный). При выборе языка в настройках: перевод заголовков через `_()`, тела описаний — статичные (расширение через i18n возможно).

## Текущий статус (2026-12, после аудита)
- ✅ TODO 0–13.10 завершены (Core, Мониторинг, Notifications, Telemetry, Storage, Benchmark, Power Management, Repair/Recovery, Prognosis, Maturity-модули, FS Repair).
- 📦 TODO 14 — Packaging / CI/CD (DEB-пакет) — в работе по `docs/PACKAGING_CICD_DESIGN.md` (plain `.py` + `Depends`, без PyInstaller).
- 🧪 Тесты: 1375 проходят, 0 падают (`QT_QPA_PLATFORM=offscreen`).

## Реализованные компоненты (бывшие «запланированные» TODO 10.x)
- `core/history_store.py` — persistent SMART/fault/prognosis history. ✅
- `core/bundle_exporter.py`, `core/diagnostic_bundle.py` — диагностический ZIP-bundle. ✅
- `cli/diskmanager_cli.py` — read-only CLI companion. ✅
- `ui/views/smart_diff_view.py` — SMART diff между снапшотами. ✅
- `core/guided_decision.py`, `core/advisory_engine.py` — explainability и decision support. ✅
- `ui/views/confidence_timeline.py` — confidence timeline в прогнозе. ✅
- `ui/views/recovery_session_dashboard.py` — история recovery-сессий. ✅
- `core/expert_mode_gate.py` + `ui/views/expert_mode_panel.py` — Expert Mode gate. ✅
- FS-repair (`TODO 10.11`) — helper-gated `testdisk/fsck/photorec` + surface validation. ✅

## Архитектурные Решения
- **Security / Safety First**: GUI не работает из-под root. Любые команды, требующие привилегий (восстановление, power management, hdparm), вызываются только через `pkexec` и специальный скрипт `diskmanager-helper.py`, который имеет жесткий белый список команд.
- **Read-Only / Safety Gates**: По умолчанию активен режим только на чтение. Деструктивные операции или рискованные стресс-тесты заблокированы.
- **Gatekeepers**: Для бенчмарков внедрен `HealthGatekeeper`, проверяющий состояние SMART. Переход в ручной режим требует `STRESS` подтверждения. Для Power Management существует System Mount Gatekeeper (чтобы диск с корнем случайно не остановился в Sleep).
- **Asynchronous GUI**: Длительные операции (fio stress test, ddrescue) выносятся в асинхронные потоки `QThread`. GUI отзывчив всегда.

## Технический долг и известные ограничения
- **Wayland Tray Fallback**: При использовании Wayland могут быть нюансы с QSystemTrayIcon (иногда исчезает или ведет себя некорректно в зависимости от версии плазмы/qt).
- **Специфика NVMe vs SATA**: Атрибуты SMART различаются, и логика прогнозов может быть не так точна для некоторых вендоров SSD.
- **Internationalization (i18n)**: Готова частично. Полноценная поддержка переключения языка требует перезапуска UI.
- **Double Notifications (Resolved)**: Ранее система fallback пыталась показать несколько уведомлений при `tray+notification` канале. Текущее поведение: notify-send как приоритет, и QSystemTrayIcon как fallback, если `notify-send` провалился.
