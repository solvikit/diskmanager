"""core/help_topics.py — модель тем справки и поиск по ним (W5.2).

Содержимое справки лежит в `resources/help/<язык>.md`. Модуль разбирает
markdown на темы — разделы второго уровня (`## Заголовок`) — и даёт
поиск по заголовкам и тексту тем. `ui/views/help_view.py` строит
оглавление и фильтрацию поверх этой модели; HTML-якоря (`<a name>`)
вставляются тем же модулем, чтобы оглавление и документ не расходились.

Чистые функции: без Qt, без I/O — содержимое файла передаётся строкой.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.i18n import N_, _

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# Заголовок темы для текста до первого `## ` (вводный абзац документа).
INTRO_TITLE = N_("Введение")


@dataclass(frozen=True)
class HelpTopic:
    """Одна тема справки — раздел `## ` исходного markdown."""

    anchor: str    # html-якорь для QTextBrowser.scrollToAnchor
    title: str     # текст заголовка
    body_md: str   # markdown темы без строки заголовка


def slugify(title: str) -> str:
    """Заголовок → стабильный якорь."""
    value = title.strip().lower()
    value = re.sub(r"[^\w\s\-]", "", value)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value or "section"


def _unique_anchor(base: str, used: dict[str, int]) -> str:
    cnt = used.get(base, 0) + 1
    used[base] = cnt
    return base if cnt == 1 else f"{base}-{cnt}"


def parse_topics(markdown: str) -> list[HelpTopic]:
    """Разбить markdown на темы по заголовкам `## ` (второй уровень).

    - заголовки `# ` (первый уровень) — это название документа, пропускаем;
    - заголовки `### ` и глубже остаются внутри текста темы;
    - заголовки внутри блоков кода ``` не учитываются;
    - непустой текст до первого `## ` становится темой «Введение»;
    - якоря вычисляются через slugify с разрешением дублей (-2, -3…).
    """
    topics: list[HelpTopic] = []
    used: dict[str, int] = {}
    seen_h2 = False
    in_fence = False
    title = ""
    body: list[str] = []

    def emit(t: str, b: list[str]) -> None:
        anchor = _unique_anchor(slugify(t), used)
        topics.append(HelpTopic(anchor=anchor, title=t,
                                body_md="\n".join(b).strip()))

    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            body.append(line)
            continue
        m = None if in_fence else _HEADING_RE.match(line)
        level = len(m.group(1)) if m else 0
        if level == 1:
            continue                            # название документа
        if level == 2:
            if seen_h2:
                emit(title, body)
            elif any(l.strip() for l in body):
                emit(_(INTRO_TITLE), body)          # преамбула → «Введение»
            seen_h2 = True
            title = m.group(2).strip()
            body = []
        else:
            body.append(line)
    if seen_h2:
        emit(title, body)
    elif any(l.strip() for l in body):
        emit(_(INTRO_TITLE), body)                  # документ без `## `
    return topics


def render_document(markdown: str) -> tuple[str, list[HelpTopic]]:
    """Вставить якоря перед заголовками `## `; вернуть (markdown, темы).

    Якоря берутся из parse_topics по порядку — оглавление и документ
    гарантированно согласованы. Якорь темы «Введение» (преамбула)
    ставится в начало документа.
    """
    topics = parse_topics(markdown)
    out: list[str] = []
    in_fence = False
    h2_count = 0
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 2:
            h2_count += 1
    has_intro = len(topics) == h2_count + 1
    if has_intro:
        out.append(f'<a name="{topics[0].anchor}"></a>')
    h2_iter = iter(topics[1:] if has_intro else topics)
    in_fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        m = None if in_fence else _HEADING_RE.match(line)
        if m and len(m.group(1)) == 2:
            out.append(f'<a name="{next(h2_iter).anchor}"></a>')
        out.append(line)
    return "\n".join(out), topics


def search_topics(query: str, topics: list[HelpTopic]) -> list[HelpTopic]:
    """Найти темы по запросу: все слова запроса, без учёта регистра.

    Пустой запрос → все темы в исходном порядке. Каждое слово ищется
    подстрокой в заголовке или теле темы; темы, где слово попало в
    заголовок, идут раньше (дальше — по исходному порядку).
    """
    words = [w.casefold() for w in query.split() if w.strip()]
    if not words:
        return list(topics)
    scored: list[tuple[int, int, HelpTopic]] = []
    for pos, topic in enumerate(topics):
        title = topic.title.casefold()
        body = topic.body_md.casefold()
        if not all(w in title or w in body for w in words):
            continue
        title_hits = sum(1 for w in words if w in title)
        scored.append((-title_hits, pos, topic))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [t for _neg, _pos, t in scored]
