"""Helper отвечает по-английски — причины отказа должны переводиться."""
import re
from pathlib import Path

import core.i18n as i18n
from core.recovery_manager import translate_blocker


def test_every_helper_blocker_is_translated(monkeypatch):
    source = (Path(__file__).parent.parent / "scripts/diskmanager-helper.py").read_text()
    body = source.split("def _cmd_recovery_precheck(")[1].split("\ndef ")[0]
    found = re.findall(r'blockers\.append\(\s*f?"(.+)"\s*\)', body)
    assert len(found) == body.count("blockers.append(") == 5
    monkeypatch.setattr(i18n, "_current_language", "de")
    monkeypatch.setattr(i18n, "_translation", i18n._load_translation("de"))
    for template in found:
        text = re.sub(r"\{[^{}]*(source|destination|tool|pts)\}", "/dev/sda", template)
        text = text.replace("{install_hint}", "sudo apt install gddrescue")
        text = re.sub(r"\{[^{}]*_bytes[^{}]*\}", "5", text)
        assert translate_blocker(text) != text, template
