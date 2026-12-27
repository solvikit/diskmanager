# Security Audit — DiskManager helper (2026-12-16)

Этап 4 аудит-плана (`AUDIT_2026-12_PLAN.md`). Объект: `scripts/diskmanager-helper.py`
(привилегированный pkexec-helper) + смежный код. Метод: Semgrep (`p/python`,
`p/security-audit`), Snyk Code, Snyk SCA, ручной анализ.

## Исправленные находки

| # | Находка | Локация | Вердикт | Фикс / коммит |
|---|---------|---------|---------|---------------|
| 1 | Path traversal в `.deb`-путях: `startswith('/var/cache/diskmanager/')` пропускает `../..` и symlink-escape | helper ~1431/1442/1535 | **исправлено** | `_resolve_allowed_cache_path` (realpath+commonpath, отказ на симлинке и base) + `_is_allowed_deb_path` (суффикс `.deb`); применено к deb_path, sidecar и download dest — `de2c463` |
| 2 | URL allowlist через `startswith`: `ppa.launchpad.net.evil.com` проходит | helper ~1338 | **исправлено** | `_is_allowed_repo_url`: urlsplit → `scheme=='https'`, exact `hostname` после IDNA-нормализации, без userinfo, порт только 443/по умолчанию, префикс пути `/dists` для opensuperclone — `de2c463` |
| 3 | Инъекция в `sources.list.d`: `repo_url` с `\n`/пробелом добавлял бы лишнюю строку `deb ...` | helper ~1361 (`fh.write(f"deb {repo_url} ./\n")`) | **исправлено** | отклонение любых символов `<0x21` и DEL в `_is_allowed_repo_url` — `86c56f9` |
| 4 | `re.match(r'^...$')` допускает завершающий `\n` → инъекция в пути sysfs | helper ~1934/1950/1952/1978 | **исправлено** | `re.fullmatch` без якорей в `pcie-flr`, `sata-soft-plug` (host+target), `ata-host-reset` — `de2c463` |
| 5 | Скачивание `.deb` без лимита размера и без атомарной записи | helper `_cmd_download_verified_deb` | **исправлено** | потоковое чтение с лимитом `_MAX_DEB_BYTES` (512 МиБ), `mkstemp` в каталоге назначения, SHA-256 до `os.replace`, права 0644, cleanup temp в `finally` — `de2c463` |
| 6 | `urlopen` без явной проверки схемы (Semgrep `dynamic-urllib-use-detected`) | helper ~1650 | **исправлено** | явная проверка `scheme == 'https'` и hostname до запроса; `nosec`/`nosemgrep` с пояснением — `de2c463` |
| 7 | TOCTOU: SHA-256 считался в T1, а `dpkg -i <path>` брал файл в T2 — подмена между проверкой и установкой | helper `_cmd_install_local_deb` | **исправлено** (deep review) | `.deb` открывается один раз с `O_NOFOLLOW`, хеш по fd, dpkg получает `/proc/self/fd/<fd>` через `pass_fds` — `2ab6736` |
| 8 | SCSI/NVMe partial SMART терялся: `_SMART_DATA_INDICATORS` не знал `scsi_*`/`temperature` ключей → fallback-цепочка обрывалась ошибкой | `core/smart_prober.py` | **исправлено** (deep review) | добавлены `scsi_error_counter_log`, `scsi_grown_defect_list`, `temperature`, `power_on_time`, `rotation_rate` — `2ab6736` |

## Ложные срабатывания (проверено по контексту)

| # | Находка (строка до правок) | Вердикт | Обоснование |
|---|---------------------------|---------|-------------|
| 9 | `Path(mapfile).parent.mkdir(...)` / `Path(logfile).parent.mkdir(...)` — helper 536–537 | ложная | mapfile/logfile проходят `_validate_path`: `resolve()` + запрет `..` + allowlist `_SAFE_PATH_PREFIXES` до mkdir |
| 10 | `_cmd_recovery_resume` → `_cmd_recovery_start` — helper 634 | ложная | resume — это делегирование в start, где все входы валидируются заново (device/tool/destination/profile/paths) |
| 11 | `_cmd_photorec_run` — helper 1039 | ложная | device — `DEVICE_RE`; output_dir — `_validate_photorec_output_dir` (абсолютный путь, запрет `..`, allowlist `_PHOTOREC_OUTPUT_PREFIXES`, запрет системных префиксов); mount-guard до запуска |
| 12 | `_cmd_surface_validate` — helper 1078 | ложная | mapfile — `_validate_path`; device — `_validate_device`; mount-guard до запуска |
| 13 | `logger.info` в `install-from-alt-repo` — helper 1350 | ложная (после фикса №3) | в лог попадают allowlisted package и строго провалидированный `repo_url` без control-символов — log-forging закрыт №3 |
| 14 | `except subprocess.TimeoutExpired` в alt-repo — helper 1409 | ложная | корректная обработка таймаута apt-get |
| 15 | `_write_session_descriptor` (pid+argv) — helper 1775 | ложная | pid связывается со `start_ticks` из `/proc/<pid>/stat` — защита от pid-reuse реализована (`_verify_recovery_pid`) |
| 16 | Жёстко заданный «пароль» в тесте — `tests/test_audit_logger.py:178` | ложная | намеренная фикстура для проверки редактирования секретов; помечена комментарием — `de2c463` |

## Deep review (codex, commit-range a92ed5d..81b0cf8)

Найдены и закрыты 2 дефекта — №7 (P1 TOCTOU) и №8 (P2 SCSI partial) в таблице выше.
Сканеры в окружении ревьюера были недоступны (Snyk 401, Semgrep sandbox) — повторные
прогоны выполнены локально (см. таблицу «Повторные прогоны»).

## Повторные прогоны сканеров (после фиксов)

| Сканер | Команда / scope | Результат |
|--------|-----------------|-----------|
| Semgrep | `semgrep scan --config p/python --config p/security-audit --exclude venv --exclude .venv .` | **0 findings** (201 правило, 180 файлов) |
| Snyk Code | `snyk code test --severity-threshold=medium` | **0 issues** |
| Snyk SCA | `snyk test --command=venv/bin/python3` | **1 issue**: `pyyaml@6.0.3` SNYK-PYTHON-PYYAML-23352466 (medium, DoS через algorithmic complexity; патча нет). Вердикт: **принятый риск** — YAML парсится только через `yaml.safe_load` из локального конфиг-файла (`core/smart_thresholds.py:60`), недоверенный ввод не обрабатывается |
| Snyk Secrets | — | `[PARTIAL]` — недоступно в организации; замена gitleaks/detect-secrets запланирована в pre-commit (этап 5) |

## Тестовое покрытие

`tests/test_helper_deb_path_validation.py` — 30 тестов:
- `_is_allowed_deb_path`: traversal, symlink, пустая/относительная строка, суффикс, prefix-without-slash (`/var/cache/diskmanager-evil/`).
- `_is_allowed_repo_url`: evil-suffix домен, http, userinfo, порт 8443, Unicode-гомоглифы, malformed, path-prefix, `\n`-инъекция, пробелы/tab.
- `_cmd_download_verified_deb`: успешная запись+sidecar, sha-mismatch без файла, oversize abort, отсутствие temp-остатков.
- regex fullmatch: `\n`-суффиксы для host/target/bdf.

## Деплой helper

Установленная копия `/usr/libexec/diskmanager-helper.py` (42 КБ) устарела относительно
репозитория (~89 КБ) — в ней нет `fstrim`, `install-from-repo`, `sata-soft-plug`,
установки `.deb`. Команды для пользователя (требуют sudo, агент сам не выполняет):

```bash
sudo install -m 0755 -o root -g root scripts/diskmanager-helper.py /usr/libexec/diskmanager-helper.py
scripts/setup_pkexec_helper_policy.sh
```
