## What and why / Что и зачем

<!-- One logical change per PR. Describe "why", not "what". Можно писать по-русски. -->

## Checklist

- [ ] `QT_QPA_PLATFORM=offscreen venv/bin/python3 -m pytest tests/ -q` passes
- [ ] `flake8 --select=E9,F63,F7,F82 core ui modules cli main.py scripts` is clean
- [ ] New user-facing strings go through `_()`, translations updated with `scripts/i18n_update.py`
- [ ] UI change: screenshot attached (light and dark themes)
- [ ] Behavior change: a test is added or updated
- [ ] Disk write operations: justified separately, the helper-level gate is preserved
