# Участие в разработке DiskManager

[English](CONTRIBUTING.md) · **Русский**

Спасибо за интерес к проекту! Ниже — как поднять окружение, прогнать
проверки и подготовить вклад.

## Запуск из исходников

Нужен Python **3.11 или новее**. Автоматический CI сейчас работает на **Ubuntu
24.04 с Python 3.12**; это не подтверждает проверку всех поддерживаемых дистрибутивов.
Для работы GUI и запросов пароля нужны графический сеанс и агент аутентификации polkit.

На Debian 12 / Ubuntu 24.04 установите системные зависимости:

```bash
sudo apt update
sudo apt install git python3 python3-venv smartmontools polkitd pkexec \
    libegl1 libxkbcommon0 libglib2.0-0 libdbus-1-3 libfontconfig1
```

Затем получите исходники и установите Python-зависимости в venv:

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv
venv/bin/pip install -r requirements.txt
scripts/setup_pkexec_helper_policy.sh
venv/bin/python3 main.py
```

Скрипт настройки использует `sudo` и устанавливает helper и политику polkit
для всей системы. Он может заменить helper установленного `.deb`; если нужно
сохранить ту установку без изменений, используйте машину разработки или VM.
GUI запускайте обычным пользователем. Venv изолирует зависимости Python от системы.

Дополнительные утилиты нужны для отдельных функций: `sg3-utils` / `nvme-cli`
для журналов устройств, `gddrescue` / `testdisk` / OpenSuperClone для восстановления,
`fio` для тестов скорости, `f3` для проверки поддельных флешек и `hdparm` для
команд накопителя. Список `Recommends` / `Suggests` приведён в
[scripts/build.sh](scripts/build.sh); для самого запуска GUI нужны не все эти инструменты.

Настройки при запуске из исходников лежат в `config.ini`
рядом с `main.py` (у установленной программы — `~/.config/diskmanager/`).

## Тесты

```bash
venv/bin/pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen venv/bin/python3 -m pytest tests/ -q
```

`QT_QPA_PLATFORM=offscreen` обязателен — UI-тесты работают без
реального X-сервера. Если падает только
`tests/test_settings_autostart_integration.py::TestSettingsAutostartIntegration::test_config_default_values`,
причина в вашем `config.ini` с изменёнными настройками: на чистой копии он проходит.

## Линтер

CI останавливает сборку только на настоящих ошибках, не на стиле:

```bash
venv/bin/pip install flake8
venv/bin/python3 -m flake8 --select=E9,F63,F7,F82 \
    core ui modules cli main.py scripts
```

## Переводы

Нужен пакет `gettext`. Новые тексты для пользователя — только через `_()` из
`core/i18n.py`. Исходные строки (`msgid`) — русские; если перевода нет,
показывается английский. Все переводы, кроме русского, машинные: правки
носителей языка очень нужны.

| Что                 | Где лежит                                   |
| ------------------- | ------------------------------------------- |
| Интерфейс           | `locales/<lang>/LC_MESSAGES/diskmanager.po` |
| Справка             | `resources/help/<lang>.md`                  |
| Картинки справки    | `resources/help/images/<lang>/`             |
| Каталоги программ   | `packaging/po/<lang>.po`                    |
| Ярлык в меню        | `packaging/diskmanager.desktop`             |
| Окно запроса пароля | `packaging/org.diskmanager.smartctl.policy` |

После правки текстов в коде или в `.po`:

```bash
python3 scripts/i18n_update.py          # собрать строки, дополнить .po, собрать .mo и metainfo
python3 scripts/i18n_update.py --check  # только проверить полноту переводов
```

Переведите пустые `msgstr ""` и запустите скрипт ещё раз. Файлы `.mo` и готовый
metainfo лежат в git — коммитьте их вместе с `.po`.

**Справка.** Основа — `resources/help/ru.md`. Файлы всех языков должны совпадать
по структуре: те же заголовки, списки, команды и ссылки. Названия кнопок,
выделенные жирным, пишите точно как в интерфейсе на этом языке.

Всё это проверяет `tests/test_translations_complete.py`.

## Pull Requests

- Одна логическая правка — один PR; описывайте «почему», не «что».
- Перед отправкой: тесты зелёные, flake8 чистый, новые строки переведены.
- Шаблон PR подставится автоматически — пройдите его чек-лист.
- Деструктивные операции (запись на диск) требуют отдельного обоснования
  в описании PR и подтверждения в коде уровня helper.

## Стиль кода

- Компактный идиоматичный Python, без лишних `try/except` — границы
  ошибок на уровне вызова.
- Пользовательские сообщения — на русском через `_()`; логи и CLI-вывод —
  на английском.
- Audit-события — через `core.audit_logger`, не `print`.

## Вопросы

Открывайте issue: баг — по шаблону «Баг», идея — «Идея», ошибка
перевода — «Перевод».
