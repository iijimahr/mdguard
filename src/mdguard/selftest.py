"""索引・相対リンク・ラチェットの種の木を使った動作確認。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from . import docs, math, style
from .config import Config


def seed_checks(base):
    """不合格と修正後の両方を調べ、期待と違った結果を返す。"""
    root = base / "tree/project"
    extern = base / "external"
    extern.mkdir()
    (extern / "exists.md").touch()
    exempt, limits = base / "exempt.txt", base / "limits.txt"
    allow = "settings/external.txt"
    index_errors, ratchet_errors = [], []

    def write(name, content=""):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def expect(errors, label, got, expected):
        if got != expected:
            errors.append(f"{label}: {got!r} / 期待値 {expected!r}")

    write(".mdguard.toml", r'''
[index]
rules = [
    { base = "guides", glob = "**/*.md", index = "nearest-readme" },
    { base = "journal", glob = "*", index = "journal/README.md" },
]
[links]
paths = ["guides/**/*.md", "*/README.md"]
external_allow = "settings/external.txt"
[ratchet.metrics.dated_headings]
paths = ["guides/**/*.md"]
pattern = '^#+ .*20[0-9]{2}-[0-9]{2}-[0-9]{2}'
[ratchet.metrics.long_lines]
paths = ["reference/conventions.md"]
pattern = '^.{401,}'
[ratchet.metrics.source_refs]
paths = ["guides/**/*.md"]
pattern = '[A-Za-z0-9_]\.(hpp|cpp|h|cu|py|sh|mk|c):[0-9]+'
count = "matches"
''')
    config = Config(root / ".mdguard.toml")
    rules, metrics = config.index_rules(), config.metrics()

    def check_index():
        return docs.index(root, rules, exempt)[0]

    def check_links():
        return docs.links(root, config, None)

    def check_ratchet():
        return docs.ratchet(limits, docs.counts(root, metrics))

    write("sub/README.md", "# 1 段下\n[無い](gone.md)\n")
    write("guides/README.md", "# 索引\n[a](design/a.md) [無い](design/nothere.md)\n")
    write("guides/design/a.md", "# a\n## 1. 中身\n")
    write("guides/design/b.md", "# b\n## 2020-01-01 の実測\n### 2020-01-02 の続き\n`x.hpp:12` の `f`\n")
    write("journal/README.md", "[記録](2020-01-01_entry.md)\n")
    write("journal/2020-01-01_entry.md")
    write("journal/2020-01-02_entry.md")
    write("reference/conventions.md", "決" * 401 + "\n" + "決" * 400 + "\n")
    exempt.write_text("# 除外\njournal/2020-01-03_gone.md 腐った行\n", encoding="utf-8")
    limits.write_text("dated_headings 1\nlong_lines 0\nsource_refs 0\n", encoding="utf-8")

    expect(index_errors, "索引", check_index(), [
        "guides/design/b.md: guides/README.md に載っていない",
        "journal/2020-01-02_entry.md: journal/README.md に載っていない",
        "journal/2020-01-03_gone.md: 除外リストにあるのに無い（腐った行）",
    ])
    expect(index_errors, "相対リンク", check_links(), [
        "guides/README.md: design/nothere.md", "sub/README.md: gone.md",
    ])
    expect(ratchet_errors, "ラチェット", check_ratchet(), [
        "dated_headings: 2 が上限 1 を越えた",
        "long_lines: 1 が上限 0 を越えた",
        "source_refs: 1 が上限 0 を越えた",
    ])

    write("guides/README.md", "# 索引\n[a](design/a.md) [b](design/b.md)\n")
    write("sub/README.md", "# 1 段下\n")
    write("journal/README.md", "[記録](2020-01-01_entry.md) [記録](2020-01-02_entry.md)\n")
    exempt.write_text("# 除外\n", encoding="utf-8")
    limits.write_text("dated_headings 2\nlong_lines 1\nsource_refs 1\n", encoding="utf-8")
    expect(index_errors, "修正後の索引", check_index(), [])
    expect(index_errors, "修正後の相対リンク", check_links(), [])
    expect(ratchet_errors, "上限ちょうど", check_ratchet(), [])

    missing = "[外](../../../external/gone.md)\n"
    existing = "[外](../../../external/exists.md)\n"
    write("sub/README.md", missing)
    expect(index_errors, "未許可", check_links(), [
        f"sub/README.md: ../../../external/gone.md: リポジトリ外への相対リンク（未許可: {extern}/gone.md）",
    ])
    write(allow, f"{extern}/ ### 1 ### 試験材料\n")
    expect(index_errors, "許可内の欠損", check_links(), [])
    write("sub/README.md", missing + existing)
    expect(index_errors, "上限超過", check_links(), [
        f"sub/README.md: ../../../external/exists.md: リポジトリ外への相対リンク（{extern}/ の上限 1 を越えた）",
    ])
    write(allow, f"{extern}/ ### 2 ### 試験材料\n")
    expect(index_errors, "許可内の 2 件", check_links(), [])
    write("sub/README.md", missing + existing + "[兄弟](../../../external_other/gone.md)\n"
          "[逸脱](../../../external/../gone.md)\n")
    expect(index_errors, "許可範囲外", check_links(), [
        f"sub/README.md: ../../../external_other/gone.md: リポジトリ外への相対リンク（未許可: {base}/external_other/gone.md）",
        f"sub/README.md: ../../../external/../gone.md: リポジトリ外への相対リンク（未許可: {base}/gone.md）",
    ])
    malformed = f"{extern}/ ### 2 ### "
    write(allow, malformed + "\n")
    expect(index_errors, "理由なし", check_links()[:1], [
        f"{allow}: 許可表の書式（<絶対パスの頭（末尾 /）> ### <上限の数> ### <理由>）: {malformed}",
    ])
    return index_errors, ratchet_errors


def run_selftest():
    with TemporaryDirectory() as temp:
        index_errors, ratchet_errors = seed_checks(Path(temp).resolve())
    if index_errors:
        print("NG  文書の索引・リンクの番人が種を拾い違えた")
        for line in index_errors:
            print(f"    {line}")
    else:
        print("OK  索引の点呼とリンクの番人が種の抜け 3 件・壊れたリンク 2 件を拾い、直した木では黙る。外向きは未許可・上限超過・許可範囲の逸脱・理由なしで NG、許可内で OK")
    if ratchet_errors:
        print("NG  文書のラチェットが種を数え違えた")
        for line in ratchet_errors:
            print(f"    {line}")
    else:
        print("OK  文書のラチェットが日付見出し 2 > 1・401 字の行 1 > 0・行番号の参照 1 > 0 で落ち（400 字の行は数えない = 字で数える）、上限ちょうどは通す")
    style_errors = []
    bad_style = (
        "# 見出し\n\n"
        "これは箇条書きの外に置かれた散文行である。\n"
        "- **主張**: " + "あ" * 48 + "\n"
        "      - 4 段目で段飛ばし\n"
        "- 親だが太字ではない\n"
        "  - 子要素があり、1 文目。2 文目もある。\n"
    )
    got_rules = sorted({f.rule for f in style.lint_text(bad_style)[0]})
    if got_rules != ["S1", "S2", "S3", "S4", "S5", "S6"]:
        style_errors.append(f"style 違反種: {got_rules!r}")
    good_style = (
        "# 見出し\n\n"
        "- **主張は短く書く**\n"
        "  - 根拠は 2 段目に置く\n"
        "    - 補足は 3 段目まで\n\n"
        "| 列 | 値 |\n|---|---|\n| 例 | 1 |\n"
    )
    got_clean = style.lint_text(good_style)[0]
    if got_clean:
        style_errors.append(f"style 正常例: {got_clean!r}")
    if style_errors:
        print("NG  文章構造の番人が種を拾い違えた")
        for line in style_errors:
            print(f"    {line}")
    else:
        print("OK  文章構造の番人が S1〜S6 の種 6 種を拾い、正常な入れ子箇条書きでは黙る")
    compat_errors = []
    bad_compat = (
        "$\\frac{a}{b$ と $x^2^3$ と $f_\\max$ と $F_\\zeta@$ と $\\bm{x}$ と $\\lparen a \\rparen$ と $\\unknownmacroxyz{a}$\n"
    )
    got_compat = sorted({f.rule for f in math.lint_text(bad_compat, mode="fast")[0]})
    if got_compat != ["C1", "C2", "C3", "C4", "C5", "C6"]:
        compat_errors.append(f"compat 違反種: {got_compat!r}")
    good_compat = (
        "$\\frac{a}{b}$ と $x^{2^3}$ と $f_{\\max}$ と $F_{\\zeta}@$ と $\\boldsymbol{x}$"
        " と $\\left.(a)\\right\\vert_x$ と $\\lbrack a \\rbrack_x$\n"
    )
    got_compat_clean = math.lint_text(good_compat, mode="fast")[0]
    if got_compat_clean:
        compat_errors.append(f"compat 正常例: {got_compat_clean!r}")
    if compat_errors:
        print("NG  数式互換の番人が種を拾い違えた")
        for line in compat_errors:
            print(f"    {line}")
    else:
        print("OK  数式互換の番人が C1〜C6 の種 6 種を拾い、KaTeX・MathJax 共通記法では黙る")
    tag_errors = []
    bad_tag = "$$\nE = mc^2 \\tag{1}\n$$\n\n$$\nx = 1 \\tag*{Eq. 2}\n$$\n"
    got_tag = [(f.line, f.col, f.rule) for f in math.lint_text(bad_tag, mode="github")[0]]
    if got_tag != [(2, 10, "M20"), (6, 7, "M20")]:
        tag_errors.append(f"M20 違反種: {got_tag!r}")
    good_tag = "$$\nE = mc^2 \\qquad \\text{(1)}\n$$\n\n$$\n% \\tag{1}\na \\\\\ntag\n$$\n"
    got_tag_clean = math.lint_text(good_tag, mode="github")[0]
    if got_tag_clean:
        tag_errors.append(f"M20 正常例: {got_tag_clean!r}")
    if tag_errors:
        print("NG  \\tag の番人（M20）が種を拾い違えた")
        for line in tag_errors:
            print(f"    {line}")
    else:
        print("OK  \\tag の番人（M20）が \\tag・\\tag* を拾い、\\qquad \\text{(1)}・コメント・改行後 tag では黙る")
    math_status = math.run_cases(live=False)
    return int(bool(index_errors or ratchet_errors or style_errors or compat_errors or tag_errors or math_status))
