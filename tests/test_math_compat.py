import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mdguard.math import check, lint_text
from mdguard.math_compat import check_tex_compat, find_node_modules


def _find_test_node_modules() -> Path | None:
    """テスト環境で利用可能な katex + @mathjax/src の node_modules を探す。"""
    candidates = []
    env_nm = os.environ.get("MDGUARD_NODE_MODULES")
    if env_nm:
        candidates.append(Path(env_nm))
    found = find_node_modules(("katex", "mathjax"), search_roots=(Path.cwd(),))
    if found is not None:
        return found
    for cand in candidates:
        if (cand / "katex" / "package.json").is_file() and (cand / "@mathjax" / "src" / "package.json").is_file():
            return cand
    return None


NODE_AVAILABLE = shutil.which("node") is not None
TEST_NODE_MODULES = _find_test_node_modules() if NODE_AVAILABLE else None


class FastCompatUnitTests(unittest.TestCase):
    def rules(self, src, *, mode="fast"):
        found, _ = lint_text(src, mode=mode)
        return [(f.line, f.col, f.rule) for f in found]

    def test_c1_braces_envs_and_left_right(self):
        self.assertEqual(self.rules("$\\frac{a}{b$\n"), [(1, 10, "C1")])
        self.assertEqual(self.rules("$a + b}$\n"), [(1, 7, "C1")])
        self.assertEqual(self.rules("$\\left( x$\n"), [(1, 2, "C1")])
        self.assertEqual(self.rules("$x \\right)$\n"), [(1, 4, "C1")])
        self.assertEqual(
            self.rules("$$\n\\begin{aligned}\na &= b\n\\end{cases}\n$$\n"),
            [(4, 1, "C1")],
        )
        self.assertEqual(
            self.rules("$$\n\\begin{aligned}\na &= b\n$$\n"),
            [(2, 1, "C1")],
        )
        # Escaped braces, comments, and balanced \left/\right do not trigger C1
        self.assertEqual(
            self.rules("$$\n\\left\\{ a \\right\\} % }\n$$\n", mode="fast"),
            [(2, 6, "M6"), (2, 17, "M6")],  # M6 only, zero C1
        )
        self.assertEqual(
            self.rules("$$\n\\left\\lbrace a \\right\\rbrace\n$$\n", mode="fast"),
            [],
        )
        # \left closed outside its brace group
        self.assertEqual(self.rules("${\\left( x} \\right)$\n"), [(1, 3, "C1"), (1, 13, "C1")])

    def test_c2_double_scripts_and_primes(self):
        self.assertEqual(self.rules("$x^2^3$\n"), [(1, 5, "C2")])
        self.assertEqual(self.rules("$x_1_2$\n"), [(1, 5, "C2")])
        self.assertEqual(self.rules("$x_1^2_3$\n"), [(1, 7, "C2")])
        self.assertEqual(self.rules("$x^2'$\n"), [(1, 5, "C2")])
        self.assertEqual(self.rules("$x'_1^2$\n"), [(1, 6, "C2")])
        self.assertEqual(self.rules("$x'^2'$\n"), [(1, 6, "C2")])
        # Valid TeX prime/script combinations (including Knuth's x'^2 rule)
        self.assertEqual(self.rules("$x'^2$ と $x''^2$ と $x_1'^2$ と $x^{a^b}$ と $x_{a_b}$ と ${}_1^2 X_3^4$\n"), [])
        self.assertEqual(self.rules("$\\sum\\limits_{i=1}^n a_i$\n"), [])
        self.assertEqual(self.rules("$x_\\mathrm{a}^2$\n"), [])
        self.assertEqual(self.rules("$x_\\mathrm{a}_b$\n"), [(1, 14, "C2")])

    def test_c3_unbraced_operator_in_script(self):
        self.assertEqual(self.rules("$f_\\max = 1$\n"), [(1, 4, "C3")])
        self.assertEqual(self.rules("$g_\\min$\n"), [(1, 4, "C3")])
        self.assertEqual(self.rules("$x^\\sin$\n"), [(1, 4, "C3")])
        self.assertEqual(self.rules("$x_\\rm$\n"), [(1, 4, "C3")])
        # Braced versions are valid in both KaTeX and MathJax
        self.assertEqual(self.rules("$f_{\\max} = 1$ と $g_{\\min}$ と $x^{\\sin}$ と $x_{\\rm a}$\n"), [])

    def test_c4_macro_followed_by_at(self):
        self.assertEqual(self.rules("$F_\\zeta@$\n"), [(1, 4, "C4")])
        self.assertEqual(self.rules("$F_{\\zeta}@$ と $F_\\zeta @$\n"), [])

    def test_c5_engine_specific_macros_and_envs(self):
        # MathJax-unsupported (KaTeX-only)
        self.assertEqual(self.rules("$\\bm{x}$\n"), [(1, 2, "C5")])
        self.assertEqual(self.rules("$a \\coloneqq b$\n"), [(1, 4, "C5")])
        self.assertEqual(self.rules("$$\n\\begin{dcases}\na & b\n\\end{dcases}\n$$\n"), [(2, 1, "C5")])
        # KaTeX-unsupported (MathJax-only)
        self.assertEqual(self.rules("$$\n\\begin{eqnarray}\na &=& b\n\\end{eqnarray}\n$$\n"), [(2, 1, "C5")])
        self.assertEqual(self.rules("$\\eqref{eq:1}$\n"), [(1, 2, "C5")])
        # Display-only env inside inline $...$
        self.assertEqual(self.rules("$\\begin{align}a&=b\\end{align}$\n"), [(1, 2, "C5")])
        # Same align env inside display $$...$$ is OK
        self.assertEqual(self.rules("$$\n\\begin{align}\na &= b\n\\end{align}\n$$\n"), [])
        # Locally defined macro via \def is not flagged as unsupported
        self.assertEqual(self.rules("$\\def\\bm#1{\\boldsymbol{#1}}\\bm{x}$\n"), [])
        # ```math fence body is also checked by C1-C5
        self.assertEqual(self.rules("```math\nf_\\max = 1\n```\n"), [(2, 3, "C3")])

    def test_c6_undefined_macro_and_hints(self):
        # Missing-space typo macros get C6 with split hint
        found, _ = lint_text("$\\frac{\\partialz}{\\partial t} + \\gammaz + \\fracC + \\mux$\n", mode="fast")
        self.assertEqual([(f.line, f.col, f.rule) for f in found], [
            (1, 8, "C6"),
            (1, 33, "C6"),
            (1, 43, "C6"),
            (1, 52, "C6"),
        ])
        self.assertIn("`\\partial z`", found[0].msg)
        self.assertIn("`\\gamma z`", found[1].msg)
        self.assertIn("`\\frac C`", found[2].msg)
        self.assertIn("`\\mu x`", found[3].msg)

        # Unknown / extension-only macros get C6 without bogus split hint
        found2, _ = lint_text("$\\pdv{u}{t} + \\unknownmacroxyz$\n", mode="fast")
        self.assertEqual([(f.line, f.col, f.rule) for f in found2], [(1, 2, "C6"), (1, 15, "C6")])
        self.assertNotIn("空白抜け", found2[0].msg)
        self.assertNotIn("空白抜け", found2[1].msg)

        # Standard macros in KaTeX/MathJax stay clean
        clean = (
            "$\\frac{\\partial z}{\\partial t} + \\gamma z + \\boldsymbol{x} + "
            "\\thinspace \\lbrace \\lvert R_\\odot \\rvert \\rbrace + \\check h + \\textcolor{red}{a}$\n"
        )
        self.assertEqual(self.rules(clean), [])

        # Locally defined macros (\def, \newcommand, \renewcommand, \providecommand, \let) are excluded from C6
        self.assertEqual(self.rules("$\\def\\myfoo{1}\\myfoo$\n"), [])
        self.assertEqual(self.rules("$\\newcommand{\\mybar}{2}\\mybar$\n"), [])
        self.assertEqual(self.rules("$\\renewcommand{\\mybar}{2}\\mybar$\n"), [])
        # \providecommand itself triggers C5 (MathJax unsupported), but defined \mybaz must not trigger C6
        self.assertEqual(self.rules("$\\providecommand{\\mybaz}{3}\\mybaz$\n"), [(1, 2, "C5")])
        self.assertEqual(self.rules("$\\let\\myqux\\alpha\\myqux$\n"), [])

        # Comments and \verb are ignored
        self.assertEqual(self.rules("$$\n% \\partialz\nx + \\verb|\\gammaz|\n$$\n"), [])

        # No duplicate C6 on C4 (@-tail), C5 (engine-specific), M15, or M20
        self.assertEqual([r for _, _, r in self.rules("$F_\\partialz@$\n")], ["C4"])
        self.assertEqual([r for _, _, r in self.rules("$\\bm{x}$ と $\\eqref{e}$\n")], ["C5", "C5"])
        self.assertEqual([r for _, _, r in self.rules("$\\operatorname{sin}(x)$\n")], ["M15"])

        # ```math fence is also checked, and github mode skips C6
        self.assertEqual(self.rules("```math\n\\partialz\n```\n", mode="fast"), [(2, 1, "C6")])
        self.assertEqual(self.rules("$\\partialz + \\gammaz$\n", mode="github"), [])

    def test_github_mode_preserves_legacy_rules_only(self):
        src = "$f_\\max$ と $\\bm{x}$ と $x^2^3$ と $\\partialz$\n"
        self.assertEqual(self.rules(src, mode="github"), [])
        self.assertEqual([r for _, _, r in self.rules(src, mode="fast")], ["C3", "C5", "C2", "C6"])

    def test_table_escaped_pipe_unescaped_for_compat(self):
        # Table cell `\|` becomes `|` before math engine; check_tex_compat on valid table math stays clean
        self.assertEqual(check_tex_compat("a | b", display=False), [])
        found = self.rules("| a |\n|---|\n| $a \\| b$ |\n", mode="fast")
        self.assertEqual(found, [])
        # Also verify table cell with unbraced operator is still caught at the right column
        self.assertEqual(self.rules("| a | b |\n|---|---|\n| $a \\| b$ | $f_\\max$ |\n", mode="fast"), [(3, 17, "C3")])


class CompatCliAndConfigTests(unittest.TestCase):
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

    def cmd(self, *args, input=None, cwd=None, env=None):
        run_env = os.environ.copy()
        src_dir = str(Path(__file__).resolve().parent.parent / "src")
        run_env["PYTHONPATH"] = src_dir + (os.pathsep + run_env["PYTHONPATH"] if run_env.get("PYTHONPATH") else "")
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, "-m", "mdguard", *args],
            cwd=cwd or self.root,
            input=input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=run_env,
            check=False,
        )

    def test_cli_mode_switch_and_config_inheritance(self):
        self.git("init", "-q")
        self.write(".mdguard.toml", '[math]\npaths = ["doc/*.md"]\nmode = "github"\n')
        self.write("doc/.mdguard.toml", '[run]\nname = "Doc"\nmath_under = "doc"\n')
        self.write("doc/a.md", "$f_\\max$\n")

        # Inherited mode=github ignores C3
        gh = self.cmd("math", "--repo", cwd=self.root / "doc")
        self.assertEqual((gh.returncode, gh.stdout, gh.stderr), (0, "", ""))
        # CLI --mode fast overrides config
        fast = self.cmd("math", "--repo", "--mode", "fast", cwd=self.root / "doc")
        self.assertEqual(fast.returncode, 1)
        self.assertIn("a.md:1:4: C3 ", fast.stdout)
        self.assertEqual(fast.stderr, "計 C3 1\n")
        # run inherits mode=github from root config, and --math-mode fast overrides it
        run_gh = self.cmd("run", "doc")
        self.assertEqual(run_gh.returncode, 0)
        run_fast = self.cmd("run", "doc", "--math-mode", "fast")
        self.assertEqual(run_fast.returncode, 1)
        self.assertIn("C3", run_fast.stdout)

    def test_invalid_config_values_exit_2(self):
        self.write(".mdguard.toml", '[math]\nmode = "bogus"\n')
        bad_mode = self.cmd("math", "-", input="$x$\n")
        self.assertEqual(bad_mode.returncode, 2)
        self.assertIn("math.mode", bad_mode.stderr)

        self.write(".mdguard.toml", '[math]\nengines = ["unknown"]\n')
        bad_eng = self.cmd("math", "-", input="$x$\n")
        self.assertEqual(bad_eng.returncode, 2)
        self.assertIn("math.engines", bad_eng.stderr)

        self.write(".mdguard.toml", '[math]\njobs = -1\n')
        bad_jobs = self.cmd("math", "-", input="$x$\n")
        self.assertEqual(bad_jobs.returncode, 2)
        self.assertIn("math.jobs", bad_jobs.stderr)

    def test_full_mode_missing_node_exits_2(self):
        res = self.cmd("math", "--mode", "full", "--node", "nonexistent_node_binary_xyz", "-", input="$x$\n")
        self.assertEqual(res.returncode, 2)
        self.assertIn("Node.js", res.stderr)

    def test_full_mode_missing_node_modules_exits_2(self):
        empty_nm = self.root / "empty_nm"
        empty_nm.mkdir()
        res = self.cmd("math", "--mode", "full", "--node-modules", str(empty_nm), "-", input="$x$\n")
        self.assertEqual(res.returncode, 2)
        self.assertIn("npm install", res.stderr)


@unittest.skipUnless(NODE_AVAILABLE and TEST_NODE_MODULES is not None, "Node.js + katex/@mathjax/src not installed")
class FullEngineIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def write(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def cmd(self, *args, input=None, cwd=None):
        run_env = os.environ.copy()
        src_dir = str(Path(__file__).resolve().parent.parent / "src")
        run_env["PYTHONPATH"] = src_dir + (os.pathsep + run_env["PYTHONPATH"] if run_env.get("PYTHONPATH") else "")
        return subprocess.run(
            [sys.executable, "-m", "mdguard", *args],
            cwd=cwd or self.root,
            input=input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=run_env,
            check=False,
        )

    def test_full_mode_detects_katex_mathjax_and_both_errors(self):
        doc = (
            "1: $f_\\max$\n"
            "2: $\\bm{x}$\n"
            "3: $\\unknownmacroxyz{a}$\n"
            "4: $x + y$\n"
            "5: $\\frac{a}$\n"
        )
        res = self.cmd(
            "math", "--mode", "full",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(res.returncode, 1)
        lines = res.stdout.splitlines()
        self.assertTrue(any(ln.startswith("-:1:4: K1 ") for ln in lines), lines)
        self.assertFalse(any(ln.startswith("-:1:4: J1 ") for ln in lines), lines)
        self.assertTrue(any(ln.startswith("-:2:4: J1 ") for ln in lines), lines)
        self.assertFalse(any(ln.startswith("-:2:4: K1 ") for ln in lines), lines)
        self.assertTrue(any(ln.startswith("-:3:4: K1 ") for ln in lines), lines)
        self.assertTrue(any(ln.startswith("-:3:4: J1 ") for ln in lines), lines)
        self.assertFalse(any(ln.startswith("-:4:") for ln in lines), lines)
        self.assertTrue(any(ln.startswith("-:5:4: K1 ") for ln in lines), lines)
        self.assertTrue(any(ln.startswith("-:5:4: J1 ") for ln in lines), lines)
        self.assertEqual(res.stderr, "計 K1 3  J1 3\n")

    def test_full_mode_engines_subset_and_fence(self):
        doc = "```math\n\\bm{x}\n```\n\n$f_\\max$\n"
        only_k = self.cmd(
            "math", "--mode", "full", "--engines", "katex",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(only_k.returncode, 1)
        self.assertEqual(only_k.stderr, "計 K1 1\n")

        only_m = self.cmd(
            "math", "--mode", "full", "--engines", "mathjax",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(only_m.returncode, 1)
        self.assertEqual(only_m.stderr, "計 J1 1\n")

    def test_full_mode_mathjax_macro_isolation(self):
        # Expression 1 defines \mycustomfoo; Expression 2 must NOT inherit it
        doc = "$\\def\\mycustomfoo{1}\\mycustomfoo$\n\n$\\mycustomfoo$\n"
        res = self.cmd(
            "math", "--mode", "full", "--engines", "mathjax",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(res.returncode, 1)
        lines = res.stdout.splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("-:3:1: J1 "), lines)

    def test_full_mode_cache_skips_node_on_warm_hit(self):
        self.write("a.md", "$x + 1$ と $f_\\max$\n")
        cache = self.root / "cache.json"
        inputs = [("a.md", self.root / "a.md")]

        # Cold run populates cache
        with redirect_stderr(io.StringIO()):
            rc1 = check(
                inputs, mode="full", summary=True,
                node_modules=TEST_NODE_MODULES, cache_path=cache,
            )
        self.assertEqual(rc1, 1)
        self.assertTrue(cache.is_file())
        data = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 1)

        # Warm run MUST NOT spawn Node.js at all
        with patch("mdguard.math_compat._invoke_node_runner") as mock_invoke, redirect_stderr(io.StringIO()):
            rc2 = check(
                inputs, mode="full", summary=True,
                node_modules=TEST_NODE_MODULES, cache_path=cache,
            )
            self.assertEqual(rc2, 1)
            mock_invoke.assert_not_called()

    def test_full_mode_parallel_workers(self):
        # 120 distinct expressions to exercise worker_threads path (> 64 items)
        lines = [f"$a_{{{i}}} + b_{{{i}}}$" for i in range(118)]
        lines.append("$f_\\max$")
        lines.append("$\\bm{z}$")
        doc = "\n".join(lines) + "\n"
        res = self.cmd(
            "math", "--mode", "full", "--jobs", "2",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stderr, "計 K1 1  J1 1\n")

    def test_full_mode_agrees_with_c6_on_undefined_macros(self):
        doc = "1: $\\partialz$\n2: $\\gammaz$\n3: $\\fracC$\n4: $\\pdv{u}{t}$\n"
        res = self.cmd(
            "math", "--mode", "full",
            "--node-modules", str(TEST_NODE_MODULES),
            "-", input=doc,
        )
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stderr, "計 K1 4  J1 4\n")


if __name__ == "__main__":
    unittest.main()
