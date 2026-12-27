"""Регрессия на синтаксис Python 3.12+ в коде, обещающем поддержку 3.11.

PEP 701 (Python 3.12) разрешил в f-строках бэкслеши, переносы строк
и комментарии внутри фигурных скобок. На 3.11 это SyntaxError, и
ast.parse(feature_version=(3, 11)) это НЕ ловит. Здесь проверяем
токены: внутри выражения f-строки не должно быть '\\' в строковых
литералах, переносов строк и комментариев.
"""
import io
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "dist", "build", "node_modules"}


def _project_py_files():
    for path in sorted(ROOT.rglob("*.py")):
        if not SKIP_DIRS.isdisjoint(path.relative_to(ROOT).parts):
            continue
        yield path


def _fstring_expr_violations(path: Path):
    """(line, msg) для конструкций f-строки, невалидных на Python < 3.12."""
    src = path.read_text(encoding="utf-8")
    violations = []
    # стек: fstring_depth -> brace_depth внутри выражения
    brace_stack = []
    try:
        toks = tokenize.generate_tokens(io.StringIO(src).readline)
        for tok in toks:
            ttype, tstr = tok.type, tok.string
            if ttype == tokenize.FSTRING_START:
                brace_stack.append(0)
            elif ttype == tokenize.FSTRING_END:
                if brace_stack:
                    brace_stack.pop()
            elif not brace_stack:
                continue
            elif ttype == tokenize.OP and tstr == "{":
                brace_stack[-1] += 1
            elif ttype == tokenize.OP and tstr == "}":
                if brace_stack[-1] > 0:
                    brace_stack[-1] -= 1
            elif brace_stack[-1] > 0:
                # внутри {...} выражения f-строки
                if ttype == tokenize.STRING and "\\" in tstr:
                    violations.append(
                        (tok.start[0],
                         "backslash inside f-string expression (3.12+)"))
                elif ttype in (tokenize.NL, tokenize.NEWLINE):
                    violations.append(
                        (tok.start[0],
                         "newline inside f-string expression (3.12+)"))
                elif ttype == tokenize.COMMENT:
                    violations.append(
                        (tok.start[0],
                         "comment inside f-string expression (3.12+)"))
    except tokenize.TokenError:
        pass
    return violations


def test_no_pep701_fstrings_in_sources():
    bad = {}
    for path in _project_py_files():
        v = _fstring_expr_violations(path)
        if v:
            bad[str(path.relative_to(ROOT))] = v
    assert not bad, "Python 3.12-only f-string syntax: " + "; ".join(
        f"{f}:{lines}" for f, lines in bad.items())
