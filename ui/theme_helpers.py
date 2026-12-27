"""ui/theme_helpers.py — palette-aware styling for DiskManager views.

All colours used by widgets come from here instead of hard-coded hex values:

- ``semantic(name)`` returns a theme-aware colour string (``#rrggbb``)
  for semantic roles: ok / warn / error / info / accent / muted / border /
  subtle_bg / *_bg tints.
- ``themed(qss)`` rewrites literal ``#hex`` colours inside a stylesheet
  to palette-derived colours at call time.  Wrap ``setStyleSheet(...)``
  arguments: ``w.setStyleSheet(themed("..."))``.
- ``sidebar_qss()``, ``list_qss()``, ``panel_qss()`` build the
  navigation/device-list stylesheets from the active palette.

Status colours stay semantic (green/yellow/red/blue) but are tuned for
contrast against the current palette; every surface colour comes from
``QPalette`` roles so the System theme truly follows KDE/colour settings.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QLabel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Palette access
# ---------------------------------------------------------------------------

def _pal() -> QPalette:
    app = QApplication.instance()
    return app.palette() if app is not None else QPalette()


def _role(role: QPalette.ColorRole,
          group: QPalette.ColorGroup = QPalette.ColorGroup.Active) -> str:
    return _pal().color(group, role).name()


def is_dark() -> bool:
    return _pal().color(QPalette.ColorRole.Window).lightness() < 128


def _blend(fg: str, bg: str, pct: int) -> str:
    """Blend *fg* into *bg* by *pct* percent (0-100) and return #rrggbb."""
    f, b = QColor(fg), QColor(bg)
    return QColor(
        b.red() + (f.red() - b.red()) * pct // 100,
        b.green() + (f.green() - b.green()) * pct // 100,
        b.blue() + (f.blue() - b.blue()) * pct // 100,
    ).name()


# ---------------------------------------------------------------------------
# Semantic colours
# ---------------------------------------------------------------------------

def _hover_of(base: str) -> str:
    """Фон цветной кнопки под курсором."""
    return _blend("#ffffff", base, 15)


def semantic(name: str) -> str:
    """Return a palette-aware colour for a semantic role name."""
    dark = is_dark()
    pal = _pal()
    base = pal.color(QPalette.ColorRole.Base).name()
    window = pal.color(QPalette.ColorRole.Window).name()

    # tones chosen so both fg-on-white and white-on-color meet WCAG 4.5:1
    if name == "ok":
        return "#2ecc71" if dark else "#146c2e"
    if name == "warn":
        return "#f5b041" if dark else "#8a5a00"
    if name == "error":
        return "#ff6b5e" if dark else "#c0392b"
    if name == "info":
        return "#5dade2" if dark else "#1a5276"
    if name == "accent":
        return "#bb8fce" if dark else "#7d3c98"
    if name == "muted":
        return "#b0b8bd" if dark else "#5a6a75"
    if name == "muted_bg":
        return "#7b8791" if dark else "#5d6d7e"
    if name == "text":
        return _role(QPalette.ColorRole.WindowText)
    if name == "base_text":
        return _role(QPalette.ColorRole.Text)
    if name == "link":
        return _role(QPalette.ColorRole.Link)
    if name == "border":
        return _role(QPalette.ColorRole.Mid)
    if name == "subtle_bg":
        return _role(QPalette.ColorRole.AlternateBase)
    if name == "highlight":
        return _role(QPalette.ColorRole.Highlight)
    if name == "highlight_text":
        return _role(QPalette.ColorRole.HighlightedText)
    if name == "badge_text":
        return "#ffffff" if not dark else "#1a1a1a"
    if name == "panel_dark":
        return _role(QPalette.ColorRole.Dark)
    if name == "base_bg":
        return _role(QPalette.ColorRole.Base)
    if name == "button_face":
        return _role(QPalette.ColorRole.Button)
    if name in ("ok_bg", "warn_bg", "error_bg", "info_bg", "accent_bg"):
        tint = 22 if dark else 10
        return _blend(semantic(name[:-3]), base, tint)
    if name.endswith("_hover"):
        return _hover_of(semantic(name[:-6]))
    if name == "panel":
        return window
    logger.warning("theme_helpers: unknown semantic colour %r", name)
    return _role(QPalette.ColorRole.WindowText)


# ---------------------------------------------------------------------------
# Legacy hex → semantic mapping (used by themed())
# ---------------------------------------------------------------------------

_SEMANTIC_OF = {
    # muted / secondary text
    "#7f8c8d": "muted", "#95a5a6": "muted", "#bdc3c7": "muted",
    "#5d6d7e": "muted", "#566573": "muted", "#adb5bd": "muted",
    "#555": "muted", "#555555": "muted",
    "#9fb3c8": "muted", "#6f99c0": "muted", "#a9a9a9": "muted",
    # error family
    "#e74c3c": "error", "#c0392b": "error", "#d62728": "error",
    "#a93226": "error", "#b03a2e": "error", "#922b21": "error",
    "#7b241c": "error", "#cb4335": "error",
    # warning family
    "#e67e22": "warn", "#f39c12": "warn", "#d35400": "warn",
    "#ff7f0e": "warn", "#b9770e": "warn", "#856404": "warn",
    "#7d6608": "warn", "#f1c40f": "warn",
    # ok / success family
    "#27ae60": "ok", "#2ecc71": "ok", "#1e8449": "ok",
    "#2ca02c": "ok", "#145a32": "ok", "#16a085": "ok",
    # info family
    "#2980b9": "info", "#3498db": "info", "#4f8fca": "info",
    "#1f77b4": "info", "#1a5276": "info", "#2e86c1": "info",
    # accent / violet
    "#8e44ad": "accent", "#9b59b6": "accent", "#9467bd": "accent",
    "#8c564b": "accent",
    # tinted backgrounds
    "#eaf4fb": "info_bg", "#eaf2f8": "info_bg", "#d6e6f5": "info_bg",
    "#c5dcf1": "info_bg", "#b9d5ee": "info_bg", "#aed6f1": "info_bg",
    "#f0f7ff": "info_bg",
    "#fef9e7": "warn_bg", "#fff3cd": "warn_bg",
    "#fdedec": "error_bg", "#fdecea": "error_bg", "#fdf2f2": "error_bg",
    "#f9ebea": "error_bg", "#e6b0aa": "error_bg",
    "#eafaf1": "ok_bg", "#e8f8f0": "ok_bg",
    "#f8f0fb": "accent_bg",
    # subtle / panel backgrounds
    "#f9fafb": "subtle_bg", "#f8f9fa": "subtle_bg", "#f4f6f7": "subtle_bg",
    "#f4f6f6": "subtle_bg", "#f2f3f4": "subtle_bg", "#fafafa": "subtle_bg",
    "#f5f5f5": "subtle_bg", "#dee2e6": "border", "#dce0e5": "border",
    "#d5dbdb": "border", "#d5dbdd": "border", "#cfd8dc": "border",
    "#dde": "border",
    # plain text / surfaces
    "#2c3e50": "text", "#1f2d3a": "text", "#1f3a56": "text",
    "#1a252f": "text", "#1b2631": "text",
    "#34495e": "text", "#3d566e": "text",
    "#ecf0f1": "badge_text", "#ffffff": "badge_text", "#fff": "badge_text",
    "#000000": "text",
}

# Context-specific maps: the same hex is a text colour in one place and a
# background in another — resolving by CSS property keeps contrast.
_BG_OF = {
    # dark surfaces (headers, meter bars) → palette Dark
    "#2c3e50": "panel_dark", "#1f2d3a": "panel_dark",
    "#1f3a56": "panel_dark", "#1a252f": "panel_dark",
    "#1a5276": "panel_dark",
    # button-like faces → palette Button
    "#34495e": "button_face", "#3d566e": "button_face",
    "#ecf0f1": "subtle_bg",
    "#d5dbdb": "subtle_bg", "#d5dbdd": "subtle_bg",
    "#dee2e6": "subtle_bg", "#dce0e5": "subtle_bg",
    "#cfd8dc": "subtle_bg",
    "#ffffff": "base_bg", "#fff": "base_bg", "#fdfefe": "base_bg",
    "#f4f9fd": "info_bg",
    # strong status backgrounds (badges, CTAs) → strong semantic colour
    "#2980b9": "info", "#3498db": "info", "#4f8fca": "info",
    "#1f77b4": "info", "#2e86c1": "info",
    "#27ae60": "ok", "#2ecc71": "ok", "#1e8449": "ok", "#16a085": "ok",
    "#e74c3c": "error", "#c0392b": "error", "#a93226": "error",
    "#d62728": "error", "#b03a2e": "error", "#922b21": "error",
    "#cb4335": "error",
    "#f39c12": "warn", "#e67e22": "warn", "#f1c40f": "warn",
    "#d35400": "warn", "#ff7f0e": "warn",
    "#8e44ad": "accent", "#9b59b6": "accent", "#9467bd": "accent",
    "#7f8c8d": "muted_bg", "#95a5a6": "muted_bg",
    "#bdc3c7": "subtle_bg", "#555": "border", "#555555": "border",
}

_BORDER_OF = {
    "#555": "border", "#555555": "border", "#dde": "border",
    "#dee2e6": "border", "#dce0e5": "border", "#d5dbdb": "border",
    "#d5dbdd": "border", "#cfd8dc": "border", "#bdc3c7": "border",
    "#34495e": "border", "#3d566e": "border", "#2c3e50": "border",
    "#1f2d3a": "border", "#b9d5ee": "info_bg", "#aed6f1": "info_bg",
    "#e6b0aa": "error_bg",
    "#27ae60": "ok", "#e74c3c": "error", "#f39c12": "warn",
    "#2980b9": "info", "#3498db": "info", "#5dade2": "info",
    "#a93226": "error",
    "#c0392b": "error", "#1a252f": "border",
}

_DECL_RE = re.compile(r"([a-zA-Z][a-zA-Z-]*)\s*:\s*([^;{}'\"<>]*)")
_RULE_BODY_RE = re.compile(r"([^{}<>]+\{)([^{}]*)\}")
_STYLE_ATTR_RE = re.compile(r"(style\s*=\s*)([\"'])(.*?)\2")
_STYLE_BLOCK_RE = re.compile(r"(<style(?:\s[^>]*)?>)(.*?)</style>",
                             re.DOTALL | re.IGNORECASE)
_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
_warned: set = set()


def _resolve(mapp: dict, token: str) -> str:
    role = mapp.get(token) or _SEMANTIC_OF.get(token)
    if role is None:
        if token not in _warned:
            _warned.add(token)
            logger.warning("theme_helpers: unmapped colour %s", token)
        return token
    return semantic(role)


def _rewrite_colours(qss: str, colour) -> str:
    """Заменить hex-цвета в QSS или HTML: colour(вид свойства, hex) → hex.

    Вид: "bg", "border" или "fg" — один и тот же hex значит разное."""
    def _fix_decl(m: re.Match) -> str:
        prop, val = m.group(1), m.group(2)
        if val.lstrip().startswith("//"):
            # URL scheme inside HTML (href="http://…") — not a declaration.
            return m.group(0)
        plow = prop.lower()
        if "background" in plow or plow.startswith("stop"):
            kind = "bg"
        elif "border" in plow or "gridline" in plow:
            kind = "border"
        else:
            kind = "fg"
        val = _HEX_RE.sub(lambda mm: colour(kind, mm.group(0).lower()), val)
        return f"{prop}: {val}"

    def _fix_rule(m: re.Match) -> str:
        return m.group(1) + _DECL_RE.sub(_fix_decl, m.group(2)) + "}"

    def _fix_style_attr(m: re.Match) -> str:
        return (m.group(1) + m.group(2)
                + _DECL_RE.sub(_fix_decl, m.group(3))
                + m.group(2))

    if "<" in qss:
        # Inline HTML — transform colours only inside style="…" /
        # style='…' attributes and <style>…</style> blocks; plain text
        # ('Raw: #a1b2c3') and hrefs are left alone.
        out = _STYLE_BLOCK_RE.sub(
            lambda m: m.group(1)
                      + _RULE_BODY_RE.sub(_fix_rule, m.group(2))
                      + "</style>",
            qss,
        )
        return _STYLE_ATTR_RE.sub(_fix_style_attr, out)
    if _RULE_BODY_RE.search(qss):
        # Full stylesheet: transform declarations inside rule bodies
        # only — selectors like 'QScrollBar::handle:vertical' must stay
        # byte-identical.
        return _RULE_BODY_RE.sub(_fix_rule, qss)
    # Bare declaration list ('color: #555; font-size: 11px').
    return _DECL_RE.sub(_fix_decl, qss)


_MAP_OF = {"bg": _BG_OF, "border": _BORDER_OF, "fg": _SEMANTIC_OF}


def themed(qss: str) -> str:
    """Return *qss* with literal hex colours replaced by palette colours.

    The mapping is property-aware: ``color:`` picks the text map,
    ``background``/``stop:`` picks the background map, ``border`` picks
    the border map — so e.g. ``#ecf0f1`` means 'badge text' as fg but
    'subtle panel' as bg.
    """
    out = _rewrite_colours(
        qss, lambda kind, token: _resolve(_MAP_OF[kind], token))
    # common named colours on semantic backgrounds
    out = re.sub(r"(color\s*:\s*)white\b",
                 r"\g<1>" + semantic("badge_text"), out)
    out = re.sub(r"(background(?:-color)?\s*:\s*)white\b",
                 r"\g<1>" + _role(QPalette.ColorRole.Base), out)
    return out


# Роли по виду свойства; при одинаковом цвете выигрывает первая.
_STATUS = ("ok", "warn", "error", "info", "accent")
_STATUS_BG = tuple(f"{name}_bg" for name in _STATUS)
_STATUS_HOVER = tuple(f"{name}_hover" for name in _STATUS)
_ROLES_OF = {
    "fg": ("text", "muted", *_STATUS, "badge_text", "link", "border"),
    "bg": ("base_bg", "subtle_bg", "panel", "panel_dark", "button_face",
           "highlight", "muted_bg", *_STATUS_BG, *_STATUS, "border",
           *_STATUS_HOVER),
    "border": ("border", *_STATUS, *_STATUS_BG, "highlight", "muted"),
}


def theme_colours() -> dict[str, str]:
    """Цвета всех ролей в текущей теме — снимок для retheme_widgets()."""
    return {role: semantic(role) for roles in _ROLES_OF.values() for role in roles}


def retheme_widgets(old: dict[str, str]) -> dict[str, str]:
    """Перекрасить открытые экраны после смены темы; вернуть новый снимок.

    Стили виджетов ставятся один раз при построении, поэтому без этого
    карточки и подписи оставались в прежних цветах до перезапуска."""
    new = theme_colours()
    if new == old:
        return new
    swap = {kind: {old[role]: new[role] for role in reversed(roles)}
            for kind, roles in _ROLES_OF.items()}

    def colour(kind: str, token: str) -> str:
        return swap[kind].get(token, token)

    for widget in QApplication.allWidgets():
        qss = widget.styleSheet()
        out = _rewrite_colours(qss, colour) if qss else qss
        if out != qss:
            widget.setStyleSheet(out)
        if isinstance(widget, QLabel) and "style=" in widget.text():
            widget.setText(_rewrite_colours(widget.text(), colour))
    return new


def badge_qss(level: str) -> str:
    """Stylesheet for a rounded status badge (label)."""
    return themed(
        f"font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        f"background: {semantic(level)}; color: {semantic('badge_text')};"
    )


def colored_qss(qss: str) -> str:  # pragma: no cover - alias kept for call sites
    return themed(qss)


# ---------------------------------------------------------------------------
# Navigation sidebar built from the palette
# ---------------------------------------------------------------------------

def sidebar_qss() -> str:
    """Stylesheet for the dark navigation sidebar, derived from palette."""
    pal = _pal()
    dark = is_dark()
    base = pal.color(QPalette.ColorRole.Window).name()
    # sidebar slightly darker/lighter than window for separation
    side = _blend("#000000", base, 12) if dark else _blend("#2c3e50", base, 30)
    side_deep = _blend("#000000", side, 25) if dark else _blend("#1a252f", side, 20)
    hover = _blend("#ffffff", side, 10) if dark else _blend("#ffffff", side, 12)
    sel = pal.color(QPalette.ColorRole.Highlight).name()
    sel_text = pal.color(QPalette.ColorRole.HighlightedText).name()
    fg = pal.color(QPalette.ColorRole.WindowText).name()
    muted = _blend(fg, side, 45)
    return (
        f"#sidebar {{ background: {side}; }}"
        f"#sidebarHeader {{ background: {side_deep}; color: {fg};"
        f" font-weight: bold; font-size: 13px; }}"
        f"#sidebarSubHeader {{ background: {side_deep}; color: {muted};"
        f" font-size: 11px; font-weight: bold; }}"
        f"QListWidget#diskList, QListWidget#navList {{"
        f"  background: {side}; color: {fg}; border: none; font-size: 11px; }}"
        f"QListWidget#diskList::item {{ padding: 8px 12px;"
        f"  border-bottom: 1px solid {hover}; }}"
        f"QListWidget#diskList::icon {{ width: 24px; height: 24px;"
        f"  margin-right: 8px; }}"
        f"QListWidget#navList::item {{ padding: 4px 12px; }}"
        f"QListWidget#diskList::item:selected,"
        f"QListWidget#navList::item:selected {{"
        f"  background: {sel}; color: {sel_text}; }}"
        f"QListWidget#diskList::item:hover:!selected,"
        f"QListWidget#navList::item:hover:!selected {{ background: {hover}; }}"
        f"QPushButton#refreshBtn {{ background: {hover}; color: {fg};"
        f"  border: none; padding: 8px; font-size: 11px; }}"
        f"QPushButton#refreshBtn:hover {{"
        f"  background: {_blend('#ffffff', hover, 10) if not dark else _blend('#ffffff', hover, 8)}; }}"
        f"QPushButton#refreshBtn:pressed {{ background: {side}; }}"
    )


def header_panel_qss() -> str:
    """Device header strip under the toolbar."""
    pal = _pal()
    border = pal.color(QPalette.ColorRole.Mid).name()
    return f"#deviceHeader {{ border-bottom: 1px solid {border}; }}"


# ---------------------------------------------------------------------------
# Unified button styles
# ---------------------------------------------------------------------------

def primary_button_qss(bg: str, hover: str = "", *, font_size: int = 12) -> str:
    """Единый стиль цветных кнопок действий: скруглённые (5px), объёмные
    (нижняя грань 2px, схлопывается при нажатии), одинаковый паддинг.

    *bg*/*hover* — literal hex или semantic(); известные hex-литералы
    резолвятся через ту же карту, что у themed(). *hover* не задан или
    сводится к тому же тону → автоматически осветлённый *bg*."""
    sem = _SEMANTIC_OF.get(bg.lower())
    base = semantic(sem) if sem else bg
    hov = ""
    if hover:
        sem_h = _SEMANTIC_OF.get(hover.lower())
        hov = semantic(sem_h) if sem_h else hover
    if not hov or hov == base:
        hov = _hover_of(base)
    return (
        "QPushButton { padding: 6px 16px; border-radius: 5px; font-weight: bold;"
        f" background: {base}; color: {semantic('badge_text')};"
        f" font-size: {font_size}px;"
        " border: 1px solid rgba(0, 0, 0, 0.25);"
        " border-bottom: 2px solid rgba(0, 0, 0, 0.35); }"
        f"QPushButton:hover {{ background: {hov}; }}"
        "QPushButton:pressed { border-bottom-width: 1px; }"
        f"QPushButton:disabled {{ background: {semantic('muted_bg')};"
        f" color: {semantic('muted')}; }}"
    )


def secondary_button_qss(selector: str = "QPushButton",
                         *, font_size: int = 0) -> str:
    """Единый стиль нейтральных кнопок: контурные, скруглённые (5px).

    Метрики совпадают с primary_button_qss (padding 6px, нижняя грань
    2px), чтобы кнопки «рядом» имели одинаковую высоту."""
    fs = f" font-size: {font_size}px;" if font_size else ""
    return themed(
        f"{selector} {{ padding: 6px 14px; border-radius: 5px;{fs}"
        " border: 1px solid #2980b9; border-bottom: 2px solid #2980b9;"
        " color: #2980b9; }"
        f"{selector}:hover {{ background: rgba(41, 128, 185, 0.15); }}"
        f"{selector}:pressed {{ background: rgba(41, 128, 185, 0.25);"
        " border-bottom-width: 1px; }"
        f"{selector}:disabled {{ color: #7f8c8d; border-color: #bdc3c7; }}"
    )
