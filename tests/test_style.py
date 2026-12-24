import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mdguard.style import display_width, lint_text, visible_text


class StyleLintTests(unittest.TestCase):
    def rules(self, src, **kwargs):
        findings, _ = lint_text(src, **kwargs)
        return [(f.line, f.col, f.rule) for f in findings]

    def test_display_width_and_visible_text(self):
        self.assertEqual(display_width("あいう"), 3.0)
        self.assertEqual(display_width("abcd"), 2.0)
        self.assertEqual(display_width("あa"), 1.5)
        # リンク URL・太字・バッククォート・LaTeX 制御語は表示幅へ近似する
        vis = visible_text("**太字**と[`code`](https://example.com/very/long/path)と $B_r \\thinspace \\mathrm{nT}$")
        self.assertNotIn("https://", vis)
        self.assertNotIn("**", vis)
        self.assertNotIn("`", vis)
        self.assertNotIn("\\mathrm", vis)
        self.assertLess(display_width(vis), 25.0)

    def test_s1_width_limit(self):
        exact = "- " + "あ" * 50 + "\n"
        self.assertEqual(self.rules(exact), [])
        over = "- " + "あ" * 50 + "a\n"
        self.assertEqual(self.rules(over), [(1, 1, "S1")])
        self.assertEqual(self.rules(over, max_width=0), [])
        self.assertEqual(self.rules(over, max_width=51), [])

    def test_s2_depth_and_s4_indent_and_skip(self):
        ok = "- **1**\n  - 2\n    - 3\n"
        self.assertEqual(self.rules(ok), [])
        deep = ok + "      - 4\n"
        self.assertEqual(self.rules(deep), [(4, 7, "S2")])
        self.assertEqual(self.rules(deep, max_depth=4), [])
        self.assertEqual(self.rules(deep, max_depth=0), [])
        # 段飛ばし（1 -> 3）
        skip = "- **1**\n    - 3\n"
        self.assertEqual(self.rules(skip), [(2, 5, "S4")])
        # 先頭が 2 段目
        head_skip = "# 見出し\n\n  - いきなり 2 段目\n"
        self.assertEqual(self.rules(head_skip), [(3, 3, "S4")])
        # インデント端数・タブ混在
        bad_indent = "- **1**\n   - 3 スペース\n\t- タブ\n"
        self.assertEqual(self.rules(bad_indent), [(2, 1, "S4"), (3, 1, "S4")])
        # indent_unit=4
        four = "- **1**\n    - 2\n        - 3\n"
        self.assertEqual(self.rules(four, indent_unit=4), [])

    def test_s3_prose_and_prose_max_width(self):
        src = "# 見出し\n\n短い散文。\n"
        self.assertEqual(self.rules(src), [(3, 1, "S3")])
        # prose_max_width=10 なら 5 全角の散文は許容、11 全角は S3
        self.assertEqual(self.rules(src, prose_max_width=10), [])
        long_prose = "あ" * 11 + "\n"
        self.assertEqual(self.rules(long_prose, prose_max_width=10), [(1, 1, "S3")])

    def test_s5_multiple_sentences_and_crowded_parens(self):
        multi = "- 1 文目。2 文目。\n"
        self.assertEqual(self.rules(multi), [(1, 1, "S5")])
        # コード・数式・リンク URL 内の括弧や 1 文字記号 (a)/(b) は括弧過密に数えない
        clean_links = (
            "- 要約: [`A.md`](../../a.md)・[`B.md`](../../b.md)・[`C.md`](../../c.md)\n"
            "- (a) 窓 $T = 1$ 、(b) 極大、(c) 高緯度\n"
            "- 単位: $v$ ［ $\\mathrm{km/s}$ ］、 $T$ ［ $\\mathrm{eV}$ ］、 $n$ ［ $\\mathrm{cm^{-3}}$ ］\n"
        )
        self.assertEqual(self.rules(clean_links), [])
        crowded = "- 値（条件1）・比（条件2）・差（条件3）\n"
        self.assertEqual(self.rules(crowded), [(1, 1, "S5")])

    def test_s6_bold_lead_when_children_exist(self):
        # 子が無い第 1 段は S6 にしない
        flat = "- 太字なしの単独項目\n- 別の単独項目\n"
        self.assertEqual(self.rules(flat), [])
        # 子がある第 1 段は太字始まりを要求する
        nested_ng = "- 太字なしの親\n  - 子 1\n  - 子 2\n"
        self.assertEqual(self.rules(nested_ng), [(1, 1, "S6")])
        nested_ok = "- **太字の主張文**\n  - 子 1\n  - 子 2\n"
        self.assertEqual(self.rules(nested_ok), [])

    def test_exempt_blocks_and_math_between_parent_and_child(self):
        src = (
            "---\n"
            "title: frontmatter with a very long line " + "x" * 120 + "\n"
            "---\n\n"
            "<!--\n"
            "長い HTML コメント " + "あ" * 80 + "\n"
            "-->\n\n"
            "# 長い見出し " + "あ" * 80 + "\n\n"
            "---\n\n"
            "| 列 1 | 列 2 |\n"
            "|---|---|\n"
            "| " + "あ" * 70 + " | 値 |\n\n"
            "![代替文](fig.png)\n\n"
            "> 引用行 " + "あ" * 80 + "\n\n"
            "[ref]: https://example.com/" + "a" * 120 + "\n\n"
            "```sh\n"
            "echo " + "a" * 120 + "\n"
            "```\n\n"
            "- **定義**\n\n"
            "  $$x = a + b$$\n\n"
            "  - 式中の $x$ は状態量\n"
        )
        findings, stats = lint_text(src)
        self.assertEqual(findings, [])
        self.assertEqual(stats.text_lines, 2)
        self.assertEqual(stats.non_bullet_lines, 0)
        self.assertEqual(stats.max_depth, 2)
        # 列 0 の独立数式ブロックは CommonMark でリストを終えるため、直後の 2 段目は S4 になる
        broken_after_math = "- **定義**\n\n$$\nx = 1\n$$\n\n  - 孤立した 2 段目\n"
        self.assertEqual(self.rules(broken_after_math), [(7, 3, "S4")])

    def test_invalid_parameters(self):
        for kwargs in (
            {"max_width": -1},
            {"max_width": True},
            {"max_depth": -1},
            {"prose_max_width": -1},
            {"indent_unit": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                lint_text("- ok\n", **kwargs)


class StyleCliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def write(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

    def cmd(self, *args, input=None, cwd=None):
        env = os.environ.copy()
        src = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
        return subprocess.run(
            [sys.executable, "-m", "mdguard", *args],
            cwd=cwd or self.root,
            input=input,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def test_default_rules_vs_all_select_ignore_and_stats(self):
        doc = "- 親だが太字なし\n  - 1 文目。2 文目。\n"
        # 既定（S1–S4）では S5・S6 は黙る
        default_res = self.cmd("style", "-", input=doc)
        self.assertEqual((default_res.returncode, default_res.stdout, default_res.stderr), (0, "", ""))
        # --all で S5・S6 を検出
        all_res = self.cmd("style", "--all", "--stats", "-", input=doc)
        self.assertEqual(all_res.returncode, 1)
        self.assertIn("-:1:1: S6 ", all_res.stdout)
        self.assertIn("-:2:3: S5 ", all_res.stdout)
        self.assertIn("-: text=2 non_bullet=0 max_depth=2", all_res.stderr)
        self.assertIn("計 S5 1  S6 1\n", all_res.stderr)
        # --select と --ignore と --summary
        sel = self.cmd("style", "--select", "S5,S6", "--ignore", "S6", "--summary", "-", input=doc)
        self.assertEqual((sel.returncode, sel.stdout, sel.stderr), (1, "", "計 S5 1\n"))
        # 未定義の規則は終了コード 2
        bad_rule = self.cmd("style", "--select", "S9", "-", input=doc)
        self.assertEqual(bad_rule.returncode, 2)
        self.assertIn("未定義の規則", bad_rule.stderr)

    def test_style_repo_and_config_options(self):
        self.git("init", "-q")
        self.write(
            ".mdguard.toml",
            '[style]\n'
            'paths = ["docs/*.md"]\n'
            'max_width = 10\n'
            'max_depth = 2\n'
            'prose_max_width = 5\n'
            'select = ["S1", "S2", "S3", "S6"]\n',
        )
        self.write("docs/ok.md", "# 題\n\n短い。\n\n- **主張**\n  - 根拠\n")
        self.write("docs/ng.md", "- 親\n  - " + "あ" * 12 + "\n    - 3 段目\n")
        self.write("other/ignored.md", "あ" * 80 + "\n")

        listing = self.cmd("style", "--repo", "--list")
        self.assertEqual((listing.returncode, listing.stdout.splitlines()), (0, ["docs/ng.md", "docs/ok.md"]))

        checked = self.cmd("style", "--repo")
        self.assertEqual(checked.returncode, 1)
        self.assertIn("docs/ng.md:1:1: S6 ", checked.stdout)
        self.assertIn("docs/ng.md:2:3: S1 ", checked.stdout)
        self.assertIn("docs/ng.md:3:5: S2 ", checked.stdout)
        self.assertNotIn("docs/ok.md", checked.stdout)

        # CLI が設定を上書きする
        relaxed = self.cmd("style", "--repo", "--max-width", "20", "--max-depth", "3", "--ignore", "S6")
        self.assertEqual((relaxed.returncode, relaxed.stdout, relaxed.stderr), (0, "", ""))

        # 不正な設定値は終了コード 2
        self.write(".mdguard.toml", '[style]\nmax_width = true\n')
        bad = self.cmd("style", "docs/ok.md")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("style.max_width", bad.stderr)

    def test_unreadable_file_and_argument_errors(self):
        missing = self.cmd("style", "missing.md")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("missing.md: 読めない", missing.stderr)
        no_args = self.cmd("style")
        self.assertEqual(no_args.returncode, 2)
        both = self.cmd("style", "--repo", "a.md")
        self.assertEqual(both.returncode, 2)
        under_alone = self.cmd("style", "--under", "docs", "a.md")
        self.assertEqual(under_alone.returncode, 2)
