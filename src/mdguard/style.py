"""入れ子箇条書き・表示幅・深さなど Markdown の文章構造を機械検査する。

規則

  S1  本文行の概算表示幅（全角換算、既定 50 全角）を超える。
      リンクの URL 部・強調記号・バッククォート・LaTeX 制御語は表示幅へ近似し、
      表・独立数式・コードブロック・画像・見出し・引用・区切り線・HTML コメント・
      YAML frontmatter・リンク定義行は対象外とする。
  S2  箇条書きの入れ子深さが上限（既定 3 段）を超える。
  S3  箇条書き外の散文行（非箇条書き段落）。
      `prose_max_width` > 0 のときはその全角幅を超える散文行のみ報告する。
  S4  箇条書きのインデント異常（`indent_unit` の倍数でない・タブ混在）または段飛ばし
      （直前の深さより 2 段以上深くネスト、先頭項目が 2 段目以上から開始）。
  S5  （任意）1 箇条内に複数の句点「。」または 3 個以上の括弧対が詰まっている。
  S6  （任意）子要素を持つ第 1 段箇条書きが太字トピック文（`- **...**`）で始まっていない。
"""

import re
import sys
import unicodedata
from dataclasses import dataclass

DEFAULT_MAX_WIDTH = 50
DEFAULT_MAX_DEPTH = 3
DEFAULT_PROSE_MAX_WIDTH = 0
DEFAULT_INDENT_UNIT = 2

ALL_RULES = ("S1", "S2", "S3", "S4", "S5", "S6")
DEFAULT_RULES = frozenset(("S1", "S2", "S3", "S4"))

RE_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})")
RE_BULLET = re.compile(r"^([ \t]*)([-*+]|\d+[.)])[ \t]+(.*)$")
RE_HEADING = re.compile(r"^#{1,6}(?:\s|$)")
RE_HR = re.compile(r"^(?:[-*_][ \t]*){3,}$")
RE_LINK_DEF = re.compile(r"^\[[^\]]+\]:[ \t]+\S")
RE_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]+\)")
RE_INLINE_CODE = re.compile(r"`([^`]+)`")
RE_INLINE_MATH = re.compile(r"(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)")
RE_BOLD_LEAD = re.compile(r"^\*\*(?:(?!\*\*).)+\*\*")
RE_PAREN_PAIR = re.compile(r"（[^（）]{2,}）|\([^()]{2,}\)")


@dataclass
class Finding:
    line: int
    col: int
    rule: str
    msg: str


@dataclass
class Stats:
    total_lines: int
    text_lines: int
    non_bullet_lines: int
    max_depth: int
    mean_width: float
    p95_width: float
    max_width: float


def display_width(text: str) -> float:
    """East Asian Width に基づく全角換算の表示幅（全角=1.0, 半角=0.5）を返す。"""
    units = 0
    for ch in text:
        eaw = unicodedata.east_asian_width(ch)
        units += 2 if eaw in ("W", "F") else 1
    return units / 2.0


def _approx_math(match: re.Match) -> str:
    inner = match.group(1)
    inner = re.sub(
        r"\\(?:mathrm|mathbf|mathcal|mathit|mathsf|mathtt|text|textbf|textit|texttt|left|right|overline|bar|hat|tilde|vec|big|Big|bigg|Bigg)\b",
        "",
        inner,
    )
    inner = re.sub(r"\\(?:thinspace|negthinspace|quad|qquad|mskip\d+mu|,|;|:|!)\b", " ", inner)
    inner = re.sub(r"\\(?:lvert|rvert|vert)\b", "|", inner)
    inner = re.sub(r"\\(?:lVert|rVert|Vert)\b", "||", inner)
    inner = re.sub(r"\\(?:lbrace|rbrace)\b", "{", inner)
    inner = re.sub(
        r"\\(?:times|cdot|pm|mp|le|leq|ge|geq|ne|neq|approx|sim|simeq|propto|to|rightarrow|leftarrow|in|odot|oplus|otimes|alpha|beta|gamma|delta|Delta|epsilon|varepsilon|zeta|eta|theta|iota|kappa|lambda|Lambda|mu|nu|xi|pi|Pi|rho|sigma|Sigma|tau|upsilon|phi|varphi|Phi|chi|psi|Psi|omega|Omega|infty|partial|nabla)\b",
        "X",
        inner,
    )
    inner = re.sub(r"\\[A-Za-z]+", "XX", inner)
    inner = inner.replace("{", "").replace("}", "").replace("^", "").replace("_", "")
    return re.sub(r"\s+", " ", inner).strip()


def visible_text(body: str) -> str:
    """Markdown 装飾・リンク URL・LaTeX 制御語を概算の表示文字列へ変換する。"""
    s = RE_MD_LINK.sub(r"\1", body)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = RE_INLINE_MATH.sub(_approx_math, s)
    return s.strip()


def _strip_code_and_math(body: str) -> str:
    s = RE_MD_LINK.sub(r"\1", body)
    s = RE_INLINE_CODE.sub("", s)
    s = RE_INLINE_MATH.sub("", s)
    return s


def _validate_nonneg_int(name: str, value: int, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} は {minimum} 以上の整数で指定する")
    return value


def lint_text(
    src: str,
    *,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_depth: int = DEFAULT_MAX_DEPTH,
    prose_max_width: int = DEFAULT_PROSE_MAX_WIDTH,
    indent_unit: int = DEFAULT_INDENT_UNIT,
) -> tuple[list[Finding], Stats]:
    """Markdown テキストを検査し、(指摘一覧, 統計) を返す。全規則（S1–S6）を評価する。"""
    _validate_nonneg_int("max_width", max_width, 0)
    _validate_nonneg_int("max_depth", max_depth, 0)
    _validate_nonneg_int("prose_max_width", prose_max_width, 0)
    _validate_nonneg_int("indent_unit", indent_unit, 1)

    lines = src.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    findings: list[Finding] = []
    widths: list[float] = []
    non_bullet = 0
    max_seen_depth = 0

    in_fence = False
    fence_char = ""
    fence_len = 0
    in_math = False
    in_comment = False
    in_frontmatter = False
    prev_depth = 0
    # 第 1 段の候補（子要素が来たら S6 判定する）: (line_no, col, has_bold)
    pending_top: tuple[int, int, bool] | None = None
    top_checked = False

    def reset_list_context():
        nonlocal prev_depth, pending_top, top_checked
        prev_depth = 0
        pending_top = None
        top_checked = False

    for idx, raw in enumerate(lines, 1):
        st = raw.strip()

        # YAML frontmatter（先頭行が --- のとき）
        if idx == 1 and st == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if st in ("---", "..."):
                in_frontmatter = False
            continue

        # HTML コメント（複数行対応）
        if in_comment:
            if "-->" in st:
                in_comment = False
            continue
        if st.startswith("<!--"):
            if "-->" not in st[4:]:
                in_comment = True
            continue

        # フェンスコードブロック
        if in_fence:
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", raw):
                in_fence = False
            continue
        fm = RE_FENCE.match(raw)
        if fm:
            marker = fm.group(0).lstrip(" \t")
            in_fence = True
            fence_char = marker[0]
            fence_len = len(marker)
            if not raw.startswith((" ", "\t")):
                reset_list_context()
            continue

        # 独立数式ブロック $$（列 0 の独立ブロックは CommonMark で先行リストを終える）
        if st == "$$":
            in_math = not in_math
            if in_math and not raw.startswith((" ", "\t")):
                reset_list_context()
            continue
        if in_math:
            continue
        if st.startswith("$$") and st.endswith("$$") and len(st) >= 4:
            if not raw.startswith((" ", "\t")):
                reset_list_context()
            continue

        # 構造行（空行・区切り線・見出し・表・画像・引用・リンク定義）は対象外
        if (
            not st
            or RE_HR.match(st)
            or RE_HEADING.match(st)
            or st.startswith(("|", "![", ">"))
            or RE_LINK_DEF.match(st)
        ):
            if RE_HEADING.match(st) or RE_HR.match(st) or (st.startswith("|") and not raw.startswith((" ", "\t"))):
                reset_list_context()
            continue

        bm = RE_BULLET.match(raw)
        if bm:
            indent_str, _marker, body = bm.group(1), bm.group(2), bm.group(3)
            col = len(indent_str) + 1
            bad_indent = ("\t" in indent_str) or (len(indent_str) % indent_unit != 0)
            indent_spaces = len(indent_str.replace("\t", " " * indent_unit))
            depth = indent_spaces // indent_unit + 1
            max_seen_depth = max(max_seen_depth, depth)

            if bad_indent:
                findings.append(Finding(
                    idx, 1, "S4",
                    f"箇条書きの字下げが {indent_unit} スペース単位でない（タブ混在または端数）",
                ))
            elif depth > prev_depth + 1:
                if prev_depth == 0:
                    findings.append(Finding(
                        idx, col, "S4",
                        f"箇条書きの先頭が {depth} 段目から始まっている（1 段目から始める）",
                    ))
                else:
                    findings.append(Finding(
                        idx, col, "S4",
                        f"箇条書きの段飛ばし（{prev_depth} 段目 → {depth} 段目）",
                    ))

            if max_depth > 0 and depth > max_depth:
                findings.append(Finding(
                    idx, col, "S2",
                    f"箇条書きの深さが {depth} 段で上限 {max_depth} 段を超える",
                ))

            # S6: 子要素を持つ第 1 段箇条書きの太字トピック文チェック
            if depth == 1:
                pending_top = (idx, col, RE_BOLD_LEAD.match(body.strip()) is not None)
                top_checked = False
            elif depth >= 2 and pending_top is not None and not top_checked:
                top_line, top_col, has_bold = pending_top
                top_checked = True
                if not has_bold:
                    findings.append(Finding(
                        top_line, top_col, "S6",
                        "子要素を持つ第 1 段箇条書きが太字の主張文（`- **…**`）で始まっていない",
                    ))

            prev_depth = depth
            vis = visible_text(body)
            zk = display_width(vis)
            widths.append(zk)

            if max_width > 0 and zk > max_width:
                findings.append(Finding(
                    idx, col, "S1",
                    f"表示幅が {zk:.1f} 全角文字で上限 {max_width} を超える",
                ))

            # S5: 1 箇条内の複文（句点 2 個以上）または括弧 3 組以上
            plain = _strip_code_and_math(body)
            periods = plain.count("。")
            parens = len(RE_PAREN_PAIR.findall(plain))
            if periods >= 2:
                findings.append(Finding(
                    idx, col, "S5",
                    f"1 箇条内に句点「。」が {periods} 個ある（1 箇条 1 文へ分割する）",
                ))
            elif parens >= 3:
                findings.append(Finding(
                    idx, col, "S5",
                    f"1 箇条内に括弧の組が {parens} 個ある（補足は子箇条へ分ける）",
                ))
        else:
            # 非箇条書きの散文行
            reset_list_context()
            non_bullet += 1
            vis = visible_text(st)
            zk = display_width(vis)
            widths.append(zk)

            if prose_max_width == 0 or zk > prose_max_width:
                if prose_max_width == 0:
                    findings.append(Finding(
                        idx, 1, "S3",
                        f"箇条書き外の散文行（表示幅 {zk:.1f} 全角文字。入れ子箇条書きへ分解する）",
                    ))
                else:
                    findings.append(Finding(
                        idx, 1, "S3",
                        f"箇条書き外の散文行が表示幅 {zk:.1f} 全角文字で上限 {prose_max_width} を超える",
                    ))
            if max_width > 0 and zk > max_width:
                findings.append(Finding(
                    idx, 1, "S1",
                    f"表示幅が {zk:.1f} 全角文字で上限 {max_width} を超える",
                ))

    zks = sorted(widths)
    p95 = zks[int(0.95 * (len(zks) - 1))] if zks else 0.0
    stats = Stats(
        total_lines=len(lines),
        text_lines=len(widths),
        non_bullet_lines=non_bullet,
        max_depth=max_seen_depth,
        mean_width=(sum(zks) / len(zks)) if zks else 0.0,
        p95_width=p95,
        max_width=zks[-1] if zks else 0.0,
    )
    findings.sort(key=lambda f: (f.line, f.col, f.rule))
    return findings, stats


def parse_rule_set(raw: str, label: str) -> set[str]:
    rules = {item.strip() for item in raw.split(",") if item.strip()}
    unknown = sorted(rules - set(ALL_RULES))
    if unknown:
        raise ValueError(f"{label} に未定義の規則がある: {', '.join(unknown)}（有効: {', '.join(ALL_RULES)}）")
    return rules


def check(
    inputs,
    *,
    ignore: str = "",
    select: str = "",
    include_all: bool = False,
    summary: bool = False,
    show_stats: bool = False,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_depth: int = DEFAULT_MAX_DEPTH,
    prose_max_width: int = DEFAULT_PROSE_MAX_WIDTH,
    indent_unit: int = DEFAULT_INDENT_UNIT,
) -> int:
    ign = parse_rule_set(ignore, "--ignore")
    sel = parse_rule_set(select, "--select")
    if sel:
        active = sel - ign
    elif include_all:
        active = set(ALL_RULES) - ign
    else:
        active = set(DEFAULT_RULES) - ign

    total: dict[str, int] = {}
    unread = 0
    for name, path in inputs:
        try:
            raw = sys.stdin.buffer.read() if path is None else path.read_bytes()
            src = raw.decode("utf-8").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError) as e:
            print(f"{name}: 読めない（{e}）", file=sys.stderr)
            unread += 1
            continue
        found, stats = lint_text(
            src,
            max_width=max_width,
            max_depth=max_depth,
            prose_max_width=prose_max_width,
            indent_unit=indent_unit,
        )
        if show_stats:
            print(
                f"{name}: text={stats.text_lines} non_bullet={stats.non_bullet_lines} "
                f"max_depth={stats.max_depth} width(mean={stats.mean_width:.1f}, "
                f"p95={stats.p95_width:.1f}, max={stats.max_width:.1f})",
                file=sys.stderr,
            )
        for x in found:
            if x.rule not in active:
                continue
            total[x.rule] = total.get(x.rule, 0) + 1
            if not summary:
                print(f"{name}:{x.line}:{x.col}: {x.rule} {x.msg}")
    if summary or total:
        key = lambda r: int(r[1:])
        print(
            "計 " + "  ".join(f"{r} {total[r]}" for r in sorted(total, key=key)) if total else "計 0",
            file=sys.stderr,
        )
    return 1 if total or unread else 0
