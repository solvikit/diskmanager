# Contributing to DiskManager

**English** · [Русский](CONTRIBUTING.ru.md)

Thank you for your interest in the project! This page explains how to set up the
environment, run the checks and prepare a contribution. Issues and pull requests
are welcome in English or Russian.

## Running from source

Use Python **3.11 or newer**. Automated CI currently runs on **Ubuntu 24.04
with Python 3.12**; this does not establish coverage of every supported distribution.
A graphical desktop session and a polkit authentication agent are needed for
interactive use and administrator prompts.

On Debian 12 / Ubuntu 24.04, install the system prerequisites:

```bash
sudo apt update
sudo apt install git python3 python3-venv smartmontools polkitd pkexec \
    libegl1 libxkbcommon0 libglib2.0-0 libdbus-1-3 libfontconfig1
```

Then obtain the sources and install the Python dependencies in a venv:

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv
venv/bin/pip install -r requirements.txt
scripts/setup_pkexec_helper_policy.sh
venv/bin/python3 main.py
```

The setup script uses `sudo` to install the privileged helper and polkit policy
system-wide. It can replace the helper from an installed `.deb`; use a development
machine or VM if you need to keep that installation unchanged. Run the GUI as a
regular user. Use the venv to isolate Python dependencies from the system.

Optional tools enable additional features: `sg3-utils` / `nvme-cli` for device
logs, `gddrescue` / `testdisk` / OpenSuperClone for recovery, `fio` for speed tests,
`f3` for fake-flash detection and `hdparm` for drive commands. See the package's
`Recommends` / `Suggests` in [scripts/build.sh](scripts/build.sh); these are not
all required just to start the GUI.

When running from source, settings are stored in `config.ini`
next to `main.py` (the installed program uses `~/.config/diskmanager/`).

## Tests

```bash
venv/bin/pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen venv/bin/python3 -m pytest tests/ -q
```

`QT_QPA_PLATFORM=offscreen` is required: UI tests run without a real X server.
If only
`tests/test_settings_autostart_integration.py::TestSettingsAutostartIntegration::test_config_default_values`
fails, the cause is your own `config.ini` with changed settings; it passes on a
clean checkout.

## Linter

CI fails only on real errors, not on style:

```bash
venv/bin/pip install flake8
venv/bin/python3 -m flake8 --select=E9,F63,F7,F82 \
    core ui modules cli main.py scripts
```

## Translations

You need the `gettext` package. New user-facing text must go through `_()` from
`core/i18n.py`. Source strings (`msgid`) are in Russian; if a translation is
missing, English is shown. All translations except Russian are machine-made, so
corrections from native speakers are very welcome.

| What              | Where                                       |
| ----------------- | ------------------------------------------- |
| Interface         | `locales/<lang>/LC_MESSAGES/diskmanager.po` |
| Help              | `resources/help/<lang>.md`                  |
| Help images       | `resources/help/images/<lang>/`             |
| Software catalogs | `packaging/po/<lang>.po`                    |
| Menu launcher     | `packaging/diskmanager.desktop`             |
| Password prompt   | `packaging/org.diskmanager.smartctl.policy` |

After changing text in the code or in a `.po` file:

```bash
python3 scripts/i18n_update.py          # collect strings, update .po, build .mo and metainfo
python3 scripts/i18n_update.py --check  # only check that translations are complete
```

Fill in the empty `msgstr ""` entries and run the script again. The `.mo` files
and the generated metainfo are stored in git: commit them together with `.po`.

**Help.** The reference is `resources/help/ru.md`. Files in all languages must
have the same structure: the same headings, lists, commands and links. Button
names in bold must match the interface in that language exactly.

All of this is checked by `tests/test_translations_complete.py`.

## Pull requests

- One logical change per PR; describe "why", not "what".
- Before submitting: tests pass, flake8 is clean, new strings are translated.
- The PR template is filled in automatically; go through its checklist.
- Destructive operations (writing to a disk) need a separate justification in
  the PR description and a confirmation in the helper-level code.

## Code style

- Compact, idiomatic Python without unnecessary `try/except`: handle errors at
  the call boundary.
- User-facing messages are in Russian through `_()`; logs and CLI output
  are in English.
- Audit events go through `core.audit_logger`, not `print`.

## Questions

Open an issue: "Bug report" for bugs, "Feature request" for ideas, "Translation"
for translation errors.
