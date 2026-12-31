"""KaTeX と MathJax の両方での数式描画互換性を検査する。

2 つの検査モードを提供する。
- fast（普段使いモード）: Python 標準ライブラリのみで動作する軽量な静的検査（C1〜C6）。
- full（本格診断モード）: Node.js 上で katex と @mathjax/src を直接実行する実エンジン検査（K1・J1）。

規則
  C1  TeX 構文の対応崩れ（波括弧 `{}`・`\\begin`/`\\end`・`\\left`/`\\right` の不一致・未閉じ）
  C2  添字・上付きの二重指定（`x^a^b`・`x_a_b`・`x^2'`・`x'_1^2` 等）
  C3  `_`・`^` 直後の波括弧なし演算子・書体切替マクロ（`f_\\max` 等。KaTeX 等でエラー）
  C4  マクロ名直後の `@`（`\\zeta@` 等。KaTeX は `@` をマクロ名に含め未定義扱い）
  C5  KaTeX / MathJax の片方で未対応の既知マクロ・環境、またはインライン数式内の display 専用環境
  C6  KaTeX・MathJax の両方で未定義のマクロ（`\\partialz`・`\\gammaz` 等の空白抜け・綴り誤り・拡張専用マクロ）
  K1  KaTeX エンジンによる描画エラー（full モード）
  J1  MathJax エンジンによる描画エラー（full モード）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from importlib.resources import as_file, files
from pathlib import Path

from .math_macros import KNOWN_MACROS

VALID_MODES = ("fast", "full", "github")
VALID_ENGINES = ("katex", "mathjax")
DEFAULT_MODE = "fast"
DEFAULT_ENGINES = ("katex", "mathjax")
DEFAULT_JOBS = 0  # 0 = 自動（min(4, CPU)）

# KaTeX 0.19.1 / MathJax 4.1.3 で実機検証済みのテーブル。
# `_`・`^` の直後に波括弧なしで置くと KaTeX（一部は MathJax も）でエラーになる演算子・書体切替マクロ。
UNBRACED_SCRIPT_MACROS = frozenset({
    "arccos", "arcsin", "arctan", "arg", "cos", "cosh", "cot", "coth", "csc",
    "deg", "det", "dim", "exp", "gcd", "hom", "inf", "injlim", "ker", "lg",
    "lim", "liminf", "limsup", "ln", "log", "max", "min", "Pr", "projlim",
    "sec", "sin", "sinh", "sup", "tan", "tanh", "bmod",
    "sum", "prod", "coprod", "bigcup", "bigcap", "bigoplus", "bigotimes",
    "bigvee", "bigwedge", "bigsqcup", "biguplus", "bigodot", "smallint",
    "rm", "bf", "it", "sf", "tt", "cal", "mit", "oldstyle",
    "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle",
})

# 1 引数修飾マクロ（`x_\mathrm{a}_b` のように `_` の引数全体が 1 塊になるもの）
ONE_ARG_SCRIPT_MACROS = frozenset({
    "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "mathcal", "mathbb",
    "mathfrak", "mathscr", "boldsymbol", "bm", "text", "texttt", "textrm",
    "textbf", "textit", "textsf", "mbox", "hat", "widehat", "bar", "tilde",
    "widetilde", "vec", "dot", "ddot", "overline", "underline", "sqrt",
    "acute", "grave", "breve", "check", "mathring", "operatorname",
})

# テキストモード引数（中身は M16 が検査し、C2・C3 の数式添字判定からは外す）
TEXT_MODE_MACROS = frozenset({
    "text", "texttt", "textrm", "textbf", "textit", "textsf", "mbox", "hbox",
})

# KaTeX 未対応環境（MathJax 標準では通る）
KATEX_UNSUPPORTED_ENVS = frozenset({
    "eqnarray", "eqnarray*", "multline", "multline*", "flalign", "flalign*",
    "subarray", "xalignat", "xxalignat", "empheq", "numcases", "subnumcases",
    "prooftree",
})

# インライン数式 `$…$` 内では KaTeX が拒否する display 専用環境（MathJax は通る）
KATEX_DISPLAY_ONLY_ENVS = frozenset({
    "align", "align*", "alignat", "alignat*", "gather", "gather*",
    "equation", "equation*", "split", "CD",
})

# MathJax 標準構成（input/tex + autoload）で未対応の KaTeX 環境
MATHJAX_UNSUPPORTED_ENVS = frozenset({
    "dcases", "rcases", "drcases", "darray",
    "matrix*", "pmatrix*", "bmatrix*", "Bmatrix*", "vmatrix*", "Vmatrix*",
})

# KaTeX 未対応マクロ（MathJax 標準構成では通る）
KATEX_UNSUPPORTED_MACROS = frozenset({
    "label", "ref", "eqref", "sideset", "unicode", "class", "cssId", "style",
    "bbox", "enclose", "shoveleft", "shoveright", "DeclareMathOperator",
    "newenvironment", "renewenvironment", "mathtip", "texttip", "toggle",
    "ce", "pu", "ketbra", "cancelto", "U",
})

# MathJax 標準構成で未対応の KaTeX マクロ（`\thickspace`・`\medspace` は M15 が担当するため除く）
MATHJAX_UNSUPPORTED_MACROS = frozenset({
    "bm", "KaTeX", "htmlClass", "htmlId", "htmlStyle", "htmlData",
    "coloneqq", "eqqcolon", "coloneq", "eqcolon", "vcentcolon", "dblcolon",
    "gdef", "edef", "xdef", "providecommand", "sout", "phase", "includegraphics",
    "overgroup", "undergroup", "Overrightarrow", "utilde", "widecheck",
    "mathllap", "mathrlap", "mathclap",
    "xleftrightarrow", "xhookleftarrow", "xhookrightarrow",
    "xleftharpoonup", "xrightharpoonup", "xleftrightharpoons", "xrightleftharpoons",
})

MACRO_HINTS = {
    "bm": r"`\boldsymbol{…}`",
    "coloneqq": r"`:=`",
    "eqqcolon": r"`=:`",
    "coloneq": r"`:=`",
    "eqcolon": r"`=:`",
    "eqnarray": r"`aligned` 環境",
    "eqnarray*": r"`aligned` 環境",
    "multline": r"`aligned` 環境",
    "multline*": r"`aligned` 環境",
    "dcases": r"`cases` 環境",
    "rcases": r"`\left. … \right\}`",
    "darray": r"`array` 環境",
}

RE_DEFINED_MACRO = re.compile(
    r"\\(?:(?:(?:re)?new|provide)command\*?\s*\{?\s*\\([A-Za-z]+)\s*\}?"
    r"|[gex]?def\s*\\([A-Za-z]+)"
    r"|let\s*\\([A-Za-z]+)"
    r"|DeclareMathOperator\*?\s*\{?\s*\\([A-Za-z]+)\s*\}?)"
)
RE_DEFINED_ENV = re.compile(r"\\(?:re)?newenvironment\*?\s*\{([A-Za-z*]+)\}")

_TWO_CHAR_SPLIT_PREFIXES = frozenset({"mu", "nu", "pi", "xi", "Pi", "Xi"})


def _suggest_split_macro(name: str) -> tuple[str, str] | None:
    """未定義マクロ名が「既知マクロ + 1 文字変数」の空白抜けに見えるとき (prefix, tail) を返す。"""
    if len(name) < 3:
        return None
    prefix, tail = name[:-1], name[-1]
    if len(prefix) >= 3 and prefix in KNOWN_MACROS:
        return prefix, tail
    if prefix in _TWO_CHAR_SPLIT_PREFIXES:
        return prefix, tail
    return None


@dataclass(frozen=True)
class Token:
    kind: str   # LBRACE, RBRACE, SUB, SUP, PRIME, MACRO, ESC, TEXT, SPACE
    value: str
    pos: int
    at_tail: bool = False  # MACRO の直後が `@` だったとき True（C4）


def tokenize_tex(tex: str) -> list[Token]:
    """TeX 数式本体を字句分割する。`%` 行コメント・`\\\\`・`\\{`・`\\verb` を正しく扱う。"""
    tokens: list[Token] = []
    n = len(tex)
    i = 0
    while i < n:
        ch = tex[i]
        if ch == "%":
            nl = tex.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                tokens.append(Token("ESC", "\\", i))
                i += 1
                continue
            nxt = tex[i + 1]
            if nxt.isascii() and nxt.isalpha():
                j = i + 2
                while j < n and tex[j].isascii() and tex[j].isalpha():
                    j += 1
                name = tex[i + 1:j]
                at_tail = j < n and tex[j] == "@"
                tokens.append(Token("MACRO", name, i, at_tail=at_tail))
                i = j
                if name == "verb":
                    if i < n and tex[i] == "*":
                        i += 1
                    if i < n:
                        delim = tex[i]
                        end = tex.find(delim, i + 1)
                        i = n if end == -1 else end + 1
                continue
            tokens.append(Token("ESC", tex[i:i + 2], i))
            i += 2
            continue
        if ch == "{":
            tokens.append(Token("LBRACE", ch, i))
            i += 1
        elif ch == "}":
            tokens.append(Token("RBRACE", ch, i))
            i += 1
        elif ch == "_":
            tokens.append(Token("SUB", ch, i))
            i += 1
        elif ch == "^":
            tokens.append(Token("SUP", ch, i))
            i += 1
        elif ch == "'":
            tokens.append(Token("PRIME", ch, i))
            i += 1
        elif ch.isspace():
            j = i + 1
            while j < n and tex[j].isspace():
                j += 1
            tokens.append(Token("SPACE", tex[i:j], i))
            i = j
        else:
            tokens.append(Token("TEXT", ch, i))
            i += 1
    return tokens


def _skip_space(tokens: list[Token], idx: int) -> int:
    while idx < len(tokens) and tokens[idx].kind == "SPACE":
        idx += 1
    return idx


def _read_braced_word(tokens: list[Token], idx: int) -> tuple[str | None, int]:
    """`{word}` を読み取って (文字列, 閉じ `}` の次の位置) を返す。読めなければ (None, idx)。"""
    j = _skip_space(tokens, idx)
    if j >= len(tokens) or tokens[j].kind != "LBRACE":
        return None, idx
    k = j + 1
    parts: list[str] = []
    while k < len(tokens) and tokens[k].kind != "RBRACE":
        if tokens[k].kind in ("TEXT", "SPACE"):
            parts.append(tokens[k].value)
        else:
            return None, idx
        k += 1
    if k >= len(tokens):
        return None, idx
    return "".join(parts).strip(), k + 1


def _find_matching_rbrace(tokens: list[Token], lbrace_idx: int) -> int:
    """`lbrace_idx` にある `{` に対応する `}` のインデックスを返す。無ければ -1。"""
    depth = 0
    for j in range(lbrace_idx, len(tokens)):
        if tokens[j].kind == "LBRACE":
            depth += 1
        elif tokens[j].kind == "RBRACE":
            depth -= 1
            if depth == 0:
                return j
    return -1


def check_tex_compat(tex: str, *, display: bool) -> list[tuple[int, str, str]]:
    """単一数式の TeX 本体を軽量静的検査（C1〜C6）し、[(tex 内オフセット, rule, msg), ...] を返す。"""
    if not tex.strip():
        return []
    tokens = tokenize_tex(tex)
    findings: list[tuple[int, str, str]] = []

    defined_macros = {
        g for m in RE_DEFINED_MACRO.finditer(tex) for g in m.groups() if g
    }
    defined_envs = {m.group(1) for m in RE_DEFINED_ENV.finditer(tex)}

    # --- 1. C1: 波括弧・環境・\left/\right の対応、および C4・C5・C6 ---
    brace_stack: list[tuple[int, int]] = []  # (pos, left_depth_at_entry)
    env_stack: list[tuple[str, int]] = []
    left_stack: list[int] = []

    i = 0
    nt = len(tokens)
    while i < nt:
        tok = tokens[i]
        if tok.kind == "LBRACE":
            brace_stack.append((tok.pos, len(left_stack)))
        elif tok.kind == "RBRACE":
            if not brace_stack:
                findings.append((tok.pos, "C1", "対応する `{` のない余分な `}` がある"))
            else:
                _, entry_left = brace_stack.pop()
                while len(left_stack) > entry_left:
                    lpos = left_stack.pop()
                    findings.append((lpos, "C1", "`\\left` が同じ `{…}` グループ内で `\\right` により閉じていない"))
        elif tok.kind == "MACRO":
            if tok.at_tail:
                findings.append((
                    tok.pos, "C4",
                    f"`\\{tok.value}@` は KaTeX で未定義マクロ扱いになる（→ `{{\\{tok.value}}}@` または空白を挟む）",
                ))
            if tok.value == "begin":
                env, nxt = _read_braced_word(tokens, i + 1)
                if env:
                    env_stack.append((env, tok.pos))
                    if env not in defined_envs:
                        if env in KATEX_UNSUPPORTED_ENVS:
                            hint = MACRO_HINTS.get(env)
                            findings.append((
                                tok.pos, "C5",
                                f"`{env}` 環境は KaTeX で未対応"
                                + (f"（→ {hint}）" if hint else ""),
                            ))
                        elif not display and env in KATEX_DISPLAY_ONLY_ENVS:
                            findings.append((
                                tok.pos, "C5",
                                f"インライン数式内の `{env}` 環境は KaTeX でエラー（→ `$$…$$` にするか `aligned` 等を使う）",
                            ))
                        elif env in MATHJAX_UNSUPPORTED_ENVS:
                            hint = MACRO_HINTS.get(env)
                            findings.append((
                                tok.pos, "C5",
                                f"`{env}` 環境は MathJax 標準構成で未対応"
                                + (f"（→ {hint}）" if hint else ""),
                            ))
                    i = nxt
                    continue
            elif tok.value == "end":
                env, nxt = _read_braced_word(tokens, i + 1)
                if env:
                    if not env_stack:
                        findings.append((tok.pos, "C1", f"対応する `\\begin{{{env}}}` のない `\\end{{{env}}}` がある"))
                    elif env_stack[-1][0] != env:
                        opened, _ = env_stack.pop()
                        findings.append((
                            tok.pos, "C1",
                            f"`\\begin{{{opened}}}` に対して `\\end{{{env}}}` で閉じている",
                        ))
                    else:
                        env_stack.pop()
                    i = nxt
                    continue
            elif tok.value == "left":
                left_stack.append(tok.pos)
            elif tok.value == "right":
                if not left_stack:
                    findings.append((tok.pos, "C1", "対応する `\\left` のない `\\right` がある"))
                else:
                    left_stack.pop()
            elif tok.value not in defined_macros:
                if tok.value in KATEX_UNSUPPORTED_MACROS:
                    hint = MACRO_HINTS.get(tok.value)
                    findings.append((
                        tok.pos, "C5",
                        f"`\\{tok.value}` は KaTeX で未対応"
                        + (f"（→ {hint}）" if hint else ""),
                    ))
                elif tok.value in MATHJAX_UNSUPPORTED_MACROS:
                    hint = MACRO_HINTS.get(tok.value)
                    findings.append((
                        tok.pos, "C5",
                        f"`\\{tok.value}` は MathJax 標準構成で未対応"
                        + (f"（→ {hint}）" if hint else ""),
                    ))
                elif not tok.at_tail and tok.value not in KNOWN_MACROS:
                    split_hint = _suggest_split_macro(tok.value)
                    findings.append((
                        tok.pos, "C6",
                        f"`\\{tok.value}` は KaTeX・MathJax で未定義のマクロ"
                        + (
                            f"（→ `\\{split_hint[0]} {split_hint[1]}` の空白抜けか）"
                            if split_hint
                            else ""
                        ),
                    ))
        i += 1

    for bpos, _ in brace_stack:
        findings.append((bpos, "C1", "開き波括弧 `{` が閉じていない"))
    for env, epos in env_stack:
        findings.append((epos, "C1", f"`\\begin{{{env}}}` が `\\end{{{env}}}` で閉じていない"))
    for lpos in left_stack:
        findings.append((lpos, "C1", "`\\left` に対応する `\\right` がない"))

    # --- 2. C2（二重添字/上付き）・C3（波括弧なし演算子マクロ） ---
    # テキストモード引数の範囲を除外しながら、グループ単位で has_sub / has_sup を追跡する。
    _check_scripts(tokens, 0, nt, findings)
    return findings


def _check_scripts(tokens: list[Token], start: int, end: int, findings: list[tuple[int, str, str]]) -> None:
    has_sub = False
    has_sup = False
    prime_allows_sup = False  # TeX 規則: 直前の `'` 連続の直後の `^` だけは結合して 1 つの上付きになる
    i = start
    while i < end:
        tok = tokens[i]
        if tok.kind == "SPACE":
            i += 1
            continue
        if tok.kind == "LBRACE":
            close = _find_matching_rbrace(tokens, i)
            if close == -1 or close >= end:
                # 未閉じ波括弧は C1 で報告済み。中身だけ走査して終了する
                _check_scripts(tokens, i + 1, end, findings)
                return
            _check_scripts(tokens, i + 1, close, findings)
            has_sub = False
            has_sup = False
            prime_allows_sup = False
            i = close + 1
            continue
        if tok.kind == "RBRACE":
            has_sub = False
            has_sup = False
            prime_allows_sup = False
            i += 1
            continue
        if tok.kind == "MACRO" and tok.value in ("limits", "nolimits"):
            # \sum\limits_{i=1}^n のように直前の原子を維持する修飾子
            i += 1
            continue
        if tok.kind == "MACRO" and tok.value in TEXT_MODE_MACROS:
            # \text{...} の中身は数式添字として検査しない（M16 が担当）
            j = _skip_space(tokens, i + 1)
            if j < end and tokens[j].kind == "LBRACE":
                close = _find_matching_rbrace(tokens, j)
                i = (close + 1) if (close != -1 and close < end) else end
            else:
                i += 1
            has_sub = False
            has_sup = False
            prime_allows_sup = False
            continue
        if tok.kind == "PRIME":
            # 連続する `''` は 1 つの上付きとして有効だが、すでに `^` がある後ろの `'` は二重上付き
            if has_sup:
                findings.append((tok.pos, "C2", "上付き `^` と `'` が二重になっている（→ `{…}` で囲む）"))
            has_sup = True
            prime_allows_sup = True
            while i < end and tokens[i].kind == "PRIME":
                i += 1
            continue
        if tok.kind in ("SUB", "SUP"):
            is_sub = tok.kind == "SUB"
            sym = "_" if is_sub else "^"
            if is_sub:
                if has_sub:
                    findings.append((tok.pos, "C2", "下付き `_` が二重になっている（→ `{…}` で囲む）"))
                has_sub = True
                prime_allows_sup = False
            else:
                if has_sup and not prime_allows_sup:
                    findings.append((tok.pos, "C2", "上付き `^` が二重になっている（→ `{…}` で囲む）"))
                has_sup = True
                prime_allows_sup = False

            arg_idx = _skip_space(tokens, i + 1)
            if arg_idx >= end:
                i = end
                continue
            arg = tokens[arg_idx]
            if arg.kind == "LBRACE":
                close = _find_matching_rbrace(tokens, arg_idx)
                if close == -1 or close >= end:
                    _check_scripts(tokens, arg_idx + 1, end, findings)
                    return
                _check_scripts(tokens, arg_idx + 1, close, findings)
                i = close + 1
                continue
            if arg.kind == "MACRO":
                if arg.value in UNBRACED_SCRIPT_MACROS:
                    findings.append((
                        arg.pos, "C3",
                        f"`{sym}\\{arg.value}` は KaTeX 等でエラーになる（→ `{sym}{{\\{arg.value}}}` のように波括弧で囲む）",
                    ))
                if arg.value in ONE_ARG_SCRIPT_MACROS:
                    # 1 引数マクロ（\mathrm{a} 等）は引数 `{...}` までを 1 つの添字引数として消費する
                    nxt = _skip_space(tokens, arg_idx + 1)
                    if nxt < end and tokens[nxt].kind == "LBRACE":
                        close = _find_matching_rbrace(tokens, nxt)
                        if close != -1 and close < end:
                            if arg.value not in TEXT_MODE_MACROS:
                                _check_scripts(tokens, nxt + 1, close, findings)
                            i = close + 1
                            continue
                i = arg_idx + 1
                continue
            i = arg_idx + 1
            continue

        # 通常の文字・マクロ・エスケープは新しい基底原子
        has_sub = False
        has_sup = False
        prime_allows_sup = False
        i += 1


# ---- 本格診断モード（Node.js: katex + @mathjax/src） ------------------------

def _default_user_engine_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "mdguard" / "engine"


def _has_engine_packages(node_modules: Path, engines: tuple[str, ...]) -> bool:
    if not node_modules.is_dir():
        return False
    if "katex" in engines and not (node_modules / "katex" / "package.json").is_file():
        return False
    return not ("mathjax" in engines and not (node_modules / "@mathjax" / "src" / "package.json").is_file())


def find_node_modules(
    engines: tuple[str, ...],
    *,
    explicit: Path | None = None,
    search_roots: tuple[Path, ...] = (),
) -> Path | None:
    """`katex` / `@mathjax/src` が入った `node_modules` ディレクトリを優先順で探す。"""
    if explicit is not None:
        return explicit
    env_dir = os.environ.get("MDGUARD_NODE_MODULES")
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    candidates: list[Path] = []
    for root in search_roots:
        if root is not None:
            candidates.append(root / "node_modules")
    # パッケージ同梱 engine ディレクトリ配下
    try:
        pkg_engine = Path(str(files("mdguard").joinpath("engine")))
        candidates.append(pkg_engine / "node_modules")
    except (TypeError, OSError):
        pass
    # ユーザーキャッシュディレクトリ（全 worktree・リポジトリで共有可）
    candidates.append(_default_user_engine_dir() / "node_modules")

    seen: set[Path] = set()
    for cand in candidates:
        resolved = cand.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if _has_engine_packages(resolved, engines):
            return resolved
    return None


def _read_installed_versions(node_modules: Path | None, engines: tuple[str, ...]) -> dict[str, str]:
    if node_modules is None:
        return {}
    versions: dict[str, str] = {}
    mapping = {"katex": node_modules / "katex" / "package.json",
               "mathjax": node_modules / "@mathjax" / "src" / "package.json"}
    for eng in engines:
        pkg = mapping.get(eng)
        if pkg is not None and pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8"))
                ver = data.get("version")
                if isinstance(ver, str) and ver:
                    versions[eng] = ver
            except (OSError, json.JSONDecodeError):
                pass
    return versions


def _expr_hash(display: bool, tex: str) -> str:
    raw = ("D:" if display else "I:") + tex
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _load_cache(cache_path: Path | None) -> dict:
    if cache_path is None or not cache_path.is_file():
        return {"schema": 1}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema") == 1:
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"schema": 1}


def _save_cache(cache_path: Path, data: dict) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, cache_path)


def _setup_hint(engines: tuple[str, ...]) -> str:
    pkgs = []
    if "katex" in engines:
        pkgs.append("katex")
    if "mathjax" in engines:
        pkgs.append("@mathjax/src")
    target = _default_user_engine_dir()
    return f"npm install --prefix {target} {' '.join(pkgs)}"


def _invoke_node_runner(
    items: list[tuple[bool, str]],
    *,
    engines: tuple[str, ...],
    node_bin: str,
    node_modules: Path | None,
    jobs: int,
    probe_only: bool = False,
) -> dict:
    payload = {
        "items": [[bool(d), t] for d, t in items],
        "engines": list(engines),
        "node_modules": str(node_modules) if node_modules is not None else None,
        "jobs": jobs,
        "probe_only": probe_only,
    }
    raw_in = json.dumps(payload, ensure_ascii=False)
    script_ref = files("mdguard").joinpath("engine", "check_math.cjs")
    with as_file(script_ref) as script_path:
        try:
            proc = subprocess.run(
                [node_bin, str(script_path)],
                input=raw_in,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        except FileNotFoundError as exc:
            raise ValueError(
                f"--mode full には Node.js が必要（実行ファイル '{node_bin}' が見つからない）"
            ) from exc
    if proc.returncode != 0:
        err = proc.stderr.strip()
        if "Cannot find module" in err or "MODULE_NOT_FOUND" in err:
            raise ValueError(
                "--mode full の実行に必要な Node パッケージ（katex / @mathjax/src）が見つからない。"
                f" 導入例: {_setup_hint(engines)}"
            )
        first = err.splitlines()[0] if err else f"終了コード {proc.returncode}"
        raise ValueError(f"--mode full の Node.js エンジンが失敗した: {first}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--mode full の Node.js エンジン出力を解釈できない: {exc}") from exc


def check_engines(
    unique_items: list[tuple[bool, str]],
    *,
    engines: tuple[str, ...] = DEFAULT_ENGINES,
    node_bin: str = "node",
    node_modules: Path | None = None,
    search_roots: tuple[Path, ...] = (),
    jobs: int = DEFAULT_JOBS,
    cache_path: Path | None = None,
) -> dict[tuple[bool, str], tuple[str | None, str | None]]:
    """重複排除済み `[(display, tex), ...]` を KaTeX / MathJax 実エンジンで検証する。

    戻り値: `{(display, tex): (katex_err_or_None, mathjax_err_or_None)}`（エラーのあった要素のみ）。
    """
    if not unique_items:
        return {}
    resolved_nm = find_node_modules(engines, explicit=node_modules, search_roots=search_roots)
    if node_modules is not None and not _has_engine_packages(resolved_nm, engines):
        raise ValueError(
            f"--node-modules '{node_modules}' に必要なパッケージ（{', '.join(engines)}）が見つからない。"
            f" 導入例: {_setup_hint(engines)}"
        )

    versions = _read_installed_versions(resolved_nm, engines)
    cache_data = _load_cache(cache_path)
    cache_dirty = False

    # バージョンが判明していればキャッシュ照合を先行し、全件ヒットなら Node.js 起動を省略する。
    have_all_versions = all(eng in versions for eng in engines)
    results: dict[tuple[bool, str], tuple[str | None, str | None]] = {}
    misses_by_engine: dict[str, list[tuple[bool, str]]] = {eng: [] for eng in engines}
    hashes = [_expr_hash(d, t) for d, t in unique_items]

    if cache_path is not None and have_all_versions:
        buckets = {eng: cache_data.setdefault(f"{eng}@{versions[eng]}", {}) for eng in engines}
        cached_k: dict[int, str | None] = {}
        cached_m: dict[int, str | None] = {}
        for idx, (item, h) in enumerate(zip(unique_items, hashes)):
            for eng in engines:
                bucket = buckets[eng]
                if h in bucket:
                    if eng == "katex":
                        cached_k[idx] = bucket[h]
                    else:
                        cached_m[idx] = bucket[h]
                else:
                    misses_by_engine[eng].append(item)
        # 両方または片方だけ未キャッシュの項目をまとめて Node へ渡す
        missing_set = {item for lst in misses_by_engine.values() for item in lst}
        missing_items = [item for item in unique_items if item in missing_set]
        if missing_items:
            # 必要なエンジン集合だけを回す（片方のエンジンが全件ヒットならもう片方のみ実行）
            needed_engines = tuple(eng for eng in engines if misses_by_engine[eng])
            node_res = _invoke_node_runner(
                missing_items,
                engines=needed_engines,
                node_bin=node_bin,
                node_modules=resolved_nm,
                jobs=jobs,
            )
            err_by_idx = {idx: (k_err, m_err) for idx, k_err, m_err in node_res.get("errors", ())}
            for m_idx, item in enumerate(missing_items):
                h = _expr_hash(*item)
                k_err, m_err = err_by_idx.get(m_idx, (None, None))
                if "katex" in needed_engines:
                    buckets["katex"][h] = k_err
                if "mathjax" in needed_engines:
                    buckets["mathjax"][h] = m_err
            cache_dirty = True
        for item, h in zip(unique_items, hashes):
            k_err = buckets["katex"].get(h) if "katex" in engines else None
            m_err = buckets["mathjax"].get(h) if "mathjax" in engines else None
            if k_err is not None or m_err is not None:
                results[item] = (k_err, m_err)
    else:
        node_res = _invoke_node_runner(
            unique_items,
            engines=engines,
            node_bin=node_bin,
            node_modules=resolved_nm,
            jobs=jobs,
        )
        node_versions = node_res.get("versions", {})
        err_by_idx = {idx: (k_err, m_err) for idx, k_err, m_err in node_res.get("errors", ())}
        for idx, item in enumerate(unique_items):
            k_err, m_err = err_by_idx.get(idx, (None, None))
            if k_err is not None or m_err is not None:
                results[item] = (k_err, m_err)
        if cache_path is not None and all(eng in node_versions for eng in engines):
            for eng in engines:
                bucket = cache_data.setdefault(f"{eng}@{node_versions[eng]}", {})
                for idx, h in enumerate(hashes):
                    k_err, m_err = err_by_idx.get(idx, (None, None))
                    bucket[h] = k_err if eng == "katex" else m_err
            cache_dirty = True

    if cache_dirty and cache_path is not None:
        try:
            _save_cache(cache_path, cache_data)
        except OSError:
            pass  # キャッシュ保存失敗で検査自体は落とさない

    return results
