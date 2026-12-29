<p align="center">
  <img src="resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="README.md">English</a> · <b>Русский</b> · <a href="docs/README.zh-CN.md">简体中文</a> · <a href="docs/README.es.md">Español</a> · <a href="docs/README.pt-BR.md">Português</a> · <a href="docs/README.de.md">Deutsch</a> · <a href="docs/README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Важно:** DiskManager предназначен для мониторинга состояния дисков. Перед использованием операций восстановления обязательно сделайте резервные копии. См. [Предупреждения о рисках](docs/RISK_WARNINGS.ru.md).

Программа для Linux следит за здоровьем дисков и предупреждает раньше, чем пропадут данные. Она живёт в трее, читает SMART проверенными утилитами и объясняет результат простыми словами: что происходит и на что можно нажимать без риска.

![Сводка](docs/screenshots/ru/summary.png)

## Возможности

- **Наблюдение из трея** — общий значок состояния и меню по каждому диску
- **Комплексная проверка** — одна кнопка проходит все шаги, даёт понятный итог и подробный отчёт
- **Диагностика** — самотесты SMART, журнал ошибок, кабель и порт, износ SSD, температура
- **Проверка поверхности** — карта медленных и нечитаемых мест; следующий отчёт покажет, что изменилось
- **Обслуживание** — TRIM, проверка файловых систем, освежение медленных блоков, стирание диска перед продажей
- **Восстановление данных** — копирование сбойного диска через ddrescue и OpenSuperClone, поиск поддельных флешек (F3)
- **Тест скорости** — замеры через fio и быстрый график скорости по всему диску
- **Письма на почту** — сообщение, когда диск начинает отказывать (пока программа запущена)
- **Доступ для ИИ (MCP)** — только по вашему разрешению и на ограниченное время. Форматирование, стирание и копирование дисков для ИИ недоступны. См. [SECURITY.ru.md](SECURITY.ru.md)
- **15 языков** — интерфейс и встроенная справка

| Диагностика | Обслуживание | Восстановление |
|---|---|---|
| ![Диагностика](docs/screenshots/ru/diagnostics.png) | ![Обслуживание](docs/screenshots/ru/maintenance.png) | ![Восстановление](docs/screenshots/ru/recovery.png) |
| **История проверок** | **Тест скорости** | **Настройки** |
| ![История проверок](docs/screenshots/ru/history.png) | ![Тест скорости](docs/screenshots/ru/speedtest.png) | ![Настройки](docs/screenshots/ru/settings.png) |

## Установка (для пользователя)

Целевые системы — Debian 12, Ubuntu 24.04 или новее (или дистрибутив на их основе).
Нужен Python 3.11 или новее. Автоматический CI сейчас проверяет Ubuntu 24.04
с Python 3.12; установка и работа с оборудованием на других системах требуют
отдельной проверки.

1. Скачайте файл `diskmanager_<версия>_all.deb` из [последнего релиза](https://github.com/solvikit/diskmanager/releases/latest).
2. Откройте его двойным щелчком — установка запустится в программе управления пакетами (Discover, GDebi и т.п.).
3. Подтвердите установку — приложение появится в меню и будет запускаться вместе с системой.

Или в терминале, из папки загрузок:

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # по желанию: нужен файл .sha256 из того же релиза
sudo apt install ./diskmanager_*_all.deb
```

Обновление ставится тем же способом поверх старой версии. Чтобы узнавать о новых версиях, нажмите на GitHub **Watch → Custom → Releases**. Удалить программу: `sudo apt remove diskmanager`.

**Другие дистрибутивы:** начинаем с `.deb` (Debian/Ubuntu). На Arch, Fedora и NixOS — запуск из исходников ниже; `PKGBUILD`/`.spec` приветствуются.

## Почему не просто `smartctl`?

`smartctl` — это API, а не продукт, и DiskManager сам его вызывает вместе с ещё дюжиной утилит (ddrescue, testdisk, f3, fio, hdparm...). Если вам удобно держать в голове все утилиты и их опасные флаги — программа не нужна. DiskManager — для остальных: следит за дисками, объясняет цифры простыми словами и останавливает до того, как деструктивный флаг потеряет данные.

## Запуск из исходников (для разработчиков)
Сначала установите [системные зависимости](CONTRIBUTING.ru.md#запуск-из-исходников), затем:

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv
venv/bin/pip install -r requirements.txt
scripts/setup_pkexec_helper_policy.sh
venv/bin/python3 main.py
```

Установка helper запросит права администратора; сам GUI запускайте обычным пользователем. Используйте venv, чтобы изолировать зависимости Python от системного окружения.

## Права на SMART
Ядро разрешает SMART-команды к диску только администратору, поэтому DiskManager читает SMART через небольшой привилегированный helper, который запускается через `pkexec`:
- Пакет `.deb` ставит helper сам, настраивать ничего не нужно.
- Все привилегированные операции helper требуют пароль администратора (`auth_admin`): правил без пароля пакет не ставит и прямого доступа к дискам никому не даёт.
- При запуске из исходников helper ставится один раз: `scripts/setup_pkexec_helper_policy.sh`.

## Документация

- [Режимы работы](docs/OPERATION_MODES.md) — подробное описание всех режимов интерфейса и мониторинга
- [Технические заметки](docs/TECHNICAL.ru.md) — `config.ini`, `controller:ataN`, внутреннее устройство
- [Предупреждения о рисках](docs/RISK_WARNINGS.ru.md) — критически важная информация о безопасности
- [Пользовательская справка](resources/help/ru.md) — полное руководство пользователя
- [Контекст для ИИ/разработчиков](docs/AI_CONTEXT.md) — техническая документация
- [Участие в разработке](CONTRIBUTING.ru.md) — окружение, проверки, переводы
- [Политика безопасности](SECURITY.ru.md) — как сообщить об уязвимости
- [Онбординг разработчика](docs/ONBOARDING.md) — quick start для контрибьюторов

### Безопасность
- ⚠️ **Never run as root** — GUI от root может повредить систему
- 📁 **Always backup** — делайте резервные копии перед операциями восстановления
- 🔍 **Read-only by default** — автоматический режим только для чтения
- 🛡️ **Triple confirmation** — критические операции требуют тройного подтверждения

### Поддержка
- Нашли ошибку или есть идея? [Создайте обращение](https://github.com/solvikit/diskmanager/issues/new/choose), можно по-русски.
- Нашли уязвимость? [Сообщите закрыто](https://github.com/solvikit/diskmanager/security/advisories/new).
- Лог: `~/.local/share/diskmanager/diskmanager.log`. Перед отправкой уберите из него серийные номера.
- Что изменилось в версиях: [CHANGELOG.md](CHANGELOG.md).

## На чём построен DiskManager

DiskManager — удобная оболочка над проверенными свободными утилитами. Диски читают, проверяют и восстанавливают именно они, а программа собирает их вывод, объясняет его простыми словами и предупреждает перед опасными шагами. Спасибо авторам этих проектов: без них DiskManager не было бы.

| Проект                                                              | Что делает в программе                       |
| ------------------------------------------------------------------- | -------------------------------------------- |
| [smartmontools](https://www.smartmontools.org/)                     | читает SMART и запускает самотесты           |
| [GNU ddrescue](https://www.gnu.org/software/ddrescue/ddrescue.html) | копирует данные со сбойного диска            |
| [OpenSuperClone](https://github.com/ISpillMyDrink/OpenSuperClone)   | копирует особо повреждённые диски            |
| [TestDisk и PhotoRec](https://www.cgsecurity.org/)                  | возвращают разделы и удалённые файлы         |
| [F3](https://github.com/AltraMayor/f3)                              | находит поддельные флешки                    |
| [e2fsprogs](https://e2fsprogs.sourceforge.net/)                     | проверяет поверхность и файловые системы ext |
| [NTFS-3G](https://github.com/tuxera/ntfs-3g)                        | исправляет простые ошибки NTFS               |
| [xfsprogs](https://xfs.wiki.kernel.org/)                            | чинит XFS                                    |
| [btrfs-progs](https://btrfs.readthedocs.io/)                        | проверяет и чинит Btrfs                      |
| [nvme-cli](https://github.com/linux-nvme/nvme-cli)                  | читает журналы NVMe                          |
| [sg3_utils](https://sg.danny.cz/sg/)                                | работает с дисками SCSI и SAS                |
| [hdparm](https://sourceforge.net/projects/hdparm/)                  | настраивает диски, чинит секторы             |
| [fio](https://github.com/axboe/fio)                                 | измеряет скорость                            |

Интерфейс написан на [PyQt6](https://riverbankcomputing.com/software/pyqt/) и [Qt](https://www.qt.io/), графики рисует [PyQtGraph](https://www.pyqtgraph.org/). Также используются [NumPy](https://numpy.org/), [psutil](https://github.com/giampaolo/psutil), [pyudev](https://pyudev.readthedocs.io/) и [PyYAML](https://pyyaml.org/).

Утилиты не входят в пакет DiskManager: их ставит система, и у каждой своя лицензия. DiskManager — независимый проект, авторы утилит в нём не участвуют и за него не отвечают.

## Лицензия

DiskManager — свободная программа под лицензией **GPL-3.0-only**: GNU General Public License, только версия 3. Полный текст — в файле [LICENSE](LICENSE). Программа распространяется **без каких-либо гарантий**.

Авторы сторонних иконок указаны в [packaging/copyright](packaging/copyright).
