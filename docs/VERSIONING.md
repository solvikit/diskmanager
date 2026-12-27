# Версионирование DiskManager

## Где живёт версия

Единственный источник истины — `core/version.py`:

```python
APP_VERSION = "X.Y.Z"
```

Оттуда версию читают:

- `scripts/build.sh` — имя пакета `diskmanager_<ver>_all.deb` и поле
  `Version:` в `DEBIAN/control` (генерируется на лету, debian/changelog нет);
- `ui/views/help_view.py` — экран «Справка» и проверка обновлений
  (`update_checker` сравнивает `APP_VERSION` с манифестом — без бампа
  пользователи не увидят новую сборку);
- `core/mcp_server.py`, `core/diagnostic_bundle.py` — отчёты и MCP.

## Когда какую цифру поднимать (SemVer)

`MAJOR.MINOR.PATCH`:

| Изменение | Бамп | Пример |
|---|---|---|
| Ломающая несовместимость (формат БД, удалённые фичи) | MAJOR | 1.1.0 → 2.0.0 |
| Новая функциональность, обратно совместимая | MINOR | 1.0.0 → 1.1.0 |
| Только исправления ошибок | PATCH | 1.1.0 → 1.1.1 |

До релиза 1.0 версия не гарантирует совместимость, но правило то же.

## Чеклист повышения версии

1. **Запустить `python3 scripts/bump_version.py patch`** (или `minor`, `major`):
   он меняет номер в `core/version.py`, `CHANGELOG.md`, metainfo и шаблоне бага.
   Если версия уже выпущена, а номер не поднят, падает `tests/test_version_bump.py`.
2. **Дописать `CHANGELOG.md`** — раздел `## [X.Y.Z] — YYYY-MM-DD`
   с группами `Добавлено / Изменено / Исправлено / Удалено`. Переносить
   туда записи из `## [Unreleased]` (если вели) или собирать по
   `git log --oneline` с прошлого бампа.
3. **Собрать пакет**: `scripts/build.sh` — проверить, что `.deb` получил
   новое имя (`dist/diskmanager_X.Y.Z_all.deb`), а `dpkg-deb -I` показывает
   новую `Version:`.
4. **Тег** после мёрджа в основную ветку: `git tag vX.Y.Z` — тег должен
   совпадать с `APP_VERSION` (пункт 7.2 `docs/PUBLICATION_PLAN.md`).
5. **APT-репозиторий** (если публикуем): `scripts/build_apt_repo.sh`
   подхватывает все `dist/diskmanager_*_all.deb` — старые версии в индексе
   сохраняются, apt выберет наивысшую.

## Важно

- **Никогда не выпускать сборку без бампа версии**, если артефакт уходит
  наружу (deb, манифест обновлений): одинаковый номер = «обновления нет».
- Старые `.deb` в `dist/` — артефакты, не история. История версий —
  `CHANGELOG.md` + git-теги.
- `Maintainer:` в `scripts/build.sh` — пока заглушка `noreply@local.invalid`,
  заменить перед публикацией (пункт 7.1 `docs/PUBLICATION_PLAN.md`).
