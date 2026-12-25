"""mdguard のコマンドライン。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
from urllib.error import URLError

from . import docs, math, style
from .config import load_config
from .repository import git_root, named_files, repo_files


def parser():
    cli = argparse.ArgumentParser(prog="mdguard", description="Markdown 文書を検査する")
    cli.add_argument("--config", metavar="FILE", help="設定ファイルを指定する")
    sub = cli.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        ap = sub.add_parser(name, help=help_text)
        ap.add_argument("--config", metavar="FILE", default=argparse.SUPPRESS)
        return ap

    ap = command("math", "GitHub・KaTeX・MathJax で壊れる数式を検査する")
    ap.add_argument("paths", nargs="*", metavar="FILES")
    ap.add_argument("--ignore", default="", help="外す規則（カンマ区切り、例: M13,M5）")
    ap.add_argument("--select", default="", help="この規則だけ見る")
    ap.add_argument("--max-spans", type=int, default=None, metavar="N",
                    help=f"1 ファイルの数式の上限（M19、既定 {math.DEFAULT_MAX_MATH_SPANS}、0 で無効）")
    ap.add_argument("--mode", choices=math.VALID_MODES, default=None,
                    help=f"検査モード（既定 {math.DEFAULT_MODE}: 軽量互換 / full: 実エンジン / github: GitHub 規則のみ）")
    ap.add_argument("--engines", default=None, metavar="LIST",
                    help="full モードで使うエンジン（カンマ区切り、既定 katex,mathjax）")
    ap.add_argument("--jobs", type=int, default=None, metavar="N",
                    help="full モードの並列ワーカー数（0 = 自動）")
    ap.add_argument("--cache", metavar="FILE", default=None,
                    help="full モードの判定キャッシュファイル（- で無効）")
    ap.add_argument("--node-modules", metavar="DIR", default=None,
                    help="full モードで katex / @mathjax/src を探す node_modules ディレクトリ")
    ap.add_argument("--node", metavar="BIN", default="node",
                    help="full モードで使う Node.js 実行ファイル（既定 node）")
    ap.add_argument("--selftest", action="store_true", help="記録した GitHub の結果と突き合わせる")
    ap.add_argument("--verify-github", action="store_true", help="GitHub の API に投げ直して突き合わせる")
    ap.add_argument("--summary", action="store_true", help="規則ごとの件数だけ出す")
    ap.add_argument("--repo", action="store_true", help="設定の math.paths を検査する")
    ap.add_argument("--under", metavar="DIR", help="--repo の対象をこのディレクトリの下に絞る")
    ap.add_argument("--list", action="store_true", help="検査対象のパスを出す")

    ap = command("style", "入れ子箇条書き・表示幅などの文章構造を検査する")
    ap.add_argument("paths", nargs="*", metavar="FILES")
    ap.add_argument("--ignore", default=None, help="外す規則（カンマ区切り、例: S3,S4）")
    ap.add_argument("--select", default=None, help="この規則だけ見る（例: S1,S2,S3,S4,S5,S6）")
    ap.add_argument("--all", dest="include_all", action="store_true", help="任意規則（S5・S6）を含め全規則を見る")
    ap.add_argument("--max-width", type=int, default=None, metavar="N",
                    help=f"1 行の概算表示幅の上限（S1、全角換算、既定 {style.DEFAULT_MAX_WIDTH}、0 で無効）")
    ap.add_argument("--max-depth", type=int, default=None, metavar="N",
                    help=f"箇条書きの入れ子深さの上限（S2、既定 {style.DEFAULT_MAX_DEPTH}、0 で無効）")
    ap.add_argument("--prose-max-width", type=int, default=None, metavar="N",
                    help=f"非箇条書き散文行の許容幅（S3、全角換算、既定 {style.DEFAULT_PROSE_MAX_WIDTH} で全散文行を検出）")
    ap.add_argument("--indent-unit", type=int, default=None, metavar="N",
                    help=f"箇条書き 1 段あたりのスペース数（S2・S4、既定 {style.DEFAULT_INDENT_UNIT}）")
    ap.add_argument("--summary", action="store_true", help="規則ごとの件数だけ出す")
    ap.add_argument("--stats", action="store_true", help="ファイルごとの幅・深さの統計を出す")
    ap.add_argument("--repo", action="store_true", help="設定の style.paths を検査する")
    ap.add_argument("--under", metavar="DIR", help="--repo の対象をこのディレクトリの下に絞る")
    ap.add_argument("--list", action="store_true", help="検査対象のパスを出す")

    for name, help_text in [
        ("index", "索引の掲載漏れを調べる"),
        ("links", "相対リンクの行き先を調べる"),
        ("ratchet", "文書の数値が上限以内か調べる"),
        ("run", "文書検査をまとめて実行する"),
    ]:
        ap = command(name, help_text)
        ap.add_argument("root", metavar="ROOT")
        if name in ("index", "run"):
            ap.add_argument("--exempt", metavar="FILE")
        if name == "ratchet":
            ap.add_argument("limits", nargs="?", metavar="LIMITS")
        if name == "run":
            ap.add_argument("--name", metavar="NAME")
            ap.add_argument("--ratchet", metavar="FILE")
            ap.add_argument("--math-under", metavar="DIR")
            ap.add_argument("--math-mode", choices=math.VALID_MODES, default=None)
    command("selftest", "種の木と数式の例で検査器を試す")
    return cli


def _resolve_math_options(config, root_config, *, cli_max_spans=None, cli_mode=None,
                          cli_engines=None, cli_jobs=None, cli_cache=None, cli_node_modules=None,
                          cwd=None, run_mode=False):
    def pick(getter):
        val = getter(config) if config is not None else None
        if val is None and root_config is not None:
            val = getter(root_config)
        return val

    max_spans = cli_max_spans if cli_max_spans is not None else pick(lambda c: c.math_max_spans())
    if max_spans is None:
        max_spans = math.DEFAULT_MAX_MATH_SPANS
    if max_spans < 0:
        raise ValueError("--max-spans は 0 以上の整数で指定する")

    mode = cli_mode
    if mode is None and run_mode and config is not None:
        mode = config.math_mode("run", "math_mode")
    if mode is None:
        mode = pick(lambda c: c.math_mode("math", "mode"))
    if mode is None:
        mode = math.DEFAULT_MODE

    if cli_engines is not None:
        engines = math.parse_engines(cli_engines)
    else:
        engines = pick(lambda c: c.math_engines()) or math.DEFAULT_ENGINES

    jobs = cli_jobs if cli_jobs is not None else pick(lambda c: c.math_jobs())
    if jobs is None:
        jobs = math.DEFAULT_JOBS
    if jobs < 0:
        raise ValueError("--jobs は 0 以上の整数で指定する")

    if cli_cache == "-":
        cache_path = None
    elif cli_cache is not None:
        p = Path(cli_cache).expanduser()
        cache_path = p if p.is_absolute() or cwd is None else (cwd / p)
    else:
        cache_path = pick(lambda c: c.math_path("cache"))

    if cli_node_modules is not None:
        p = Path(cli_node_modules).expanduser()
        node_modules = p if p.is_absolute() or cwd is None else (cwd / p)
    else:
        node_modules = pick(lambda c: c.math_path("node_modules"))

    return {
        "max_spans": max_spans,
        "mode": mode,
        "engines": engines,
        "jobs": jobs,
        "cache_path": cache_path,
        "node_modules": node_modules,
    }


def math_command(args, cwd):
    if args.selftest or args.verify_github:
        try:
            return math.run_cases(args.verify_github)
        except (URLError, TimeoutError) as exc:
            print(f"GitHub の Markdown API: {exc}", file=sys.stderr)
            return 1
    if args.under is not None and not args.repo:
        raise ValueError("--under は --repo と一緒に")
    if args.repo and args.paths:
        raise ValueError("--repo とファイルは一緒に渡さない")
    if not args.repo and not args.paths:
        raise ValueError("検査するファイルかディレクトリを渡す")
    if args.max_spans is not None and args.max_spans < 0:
        raise ValueError("--max-spans は 0 以上の整数で指定する")
    if args.jobs is not None and args.jobs < 0:
        raise ValueError("--jobs は 0 以上の整数で指定する")

    top = git_root(cwd)
    if args.repo or args.config is not None:
        config = load_config(cwd, top, args.config)
        root_config = load_config(top, top) if top is not None and args.config is None else None
    else:
        config = load_config(cwd, top)
        root_config = load_config(top, top) if top is not None else None

    opts = _resolve_math_options(
        config, root_config,
        cli_max_spans=args.max_spans,
        cli_mode=args.mode,
        cli_engines=args.engines,
        cli_jobs=args.jobs,
        cli_cache=args.cache,
        cli_node_modules=args.node_modules,
        cwd=cwd,
    )
    search_roots = tuple(r for r in (config.path.parent if config.path else None, top, cwd) if r is not None)

    if args.repo:
        try:
            patterns = config.get("math", "paths", list)
            if patterns is None and root_config is not None:
                patterns = root_config.get("math", "paths", list)
            names = repo_files(top, patterns, args.under)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        if args.list:
            print(*names, sep="\n")
            return 0
        inputs = ((os.path.relpath(top / name, cwd), top / name) for name in names)
    else:
        inputs = named_files(args.paths, cwd)
        if args.list:
            print_lines(name for name, _ in inputs)
            return 0
    return math.check(
        inputs,
        ignore=args.ignore,
        select=args.select,
        summary=args.summary,
        node_bin=args.node,
        search_roots=search_roots,
        **opts,
    )


def style_command(args, cwd):
    if args.under is not None and not args.repo:
        raise ValueError("--under は --repo と一緒に")
    if args.repo and args.paths:
        raise ValueError("--repo とファイルは一緒に渡さない")
    if not args.repo and not args.paths:
        raise ValueError("検査するファイルかディレクトリを渡す")

    top = git_root(cwd)
    config = load_config(cwd, top, args.config) if (args.repo or args.config is not None) else load_config(cwd, top)
    root_config = load_config(top, top) if top is not None and args.config is None else None

    def pick_int(cli_val, key, default, minimum=0):
        val = cli_val
        if val is None:
            val = config.style_int(key, minimum)
            if val is None and root_config is not None:
                val = root_config.style_int(key, minimum)
        if val is None:
            val = default
        if val < minimum:
            raise ValueError(f"--{key.replace('_', '-')} は {minimum} 以上の整数で指定する")
        return val

    def pick_rules(cli_val, key):
        if cli_val is not None:
            return cli_val
        val = config.style_rules(key)
        if val is None and root_config is not None:
            val = root_config.style_rules(key)
        return val or ""

    max_width = pick_int(args.max_width, "max_width", style.DEFAULT_MAX_WIDTH, 0)
    max_depth = pick_int(args.max_depth, "max_depth", style.DEFAULT_MAX_DEPTH, 0)
    prose_max_width = pick_int(args.prose_max_width, "prose_max_width", style.DEFAULT_PROSE_MAX_WIDTH, 0)
    indent_unit = pick_int(args.indent_unit, "indent_unit", style.DEFAULT_INDENT_UNIT, 1)
    select = pick_rules(args.select, "select")
    ignore = pick_rules(args.ignore, "ignore")

    if args.repo:
        try:
            patterns = config.get("style", "paths", list)
            if patterns is None and root_config is not None:
                patterns = root_config.get("style", "paths", list)
            names = repo_files(top, patterns, args.under)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        if args.list:
            print(*names, sep="\n")
            return 0
        inputs = ((os.path.relpath(top / name, cwd), top / name) for name in names)
    else:
        inputs = named_files(args.paths, cwd)
        if args.list:
            print_lines(name for name, _ in inputs)
            return 0

    return style.check(
        inputs,
        ignore=ignore,
        select=select,
        include_all=args.include_all,
        summary=args.summary,
        show_stats=args.stats,
        max_width=max_width,
        max_depth=max_depth,
        prose_max_width=prose_max_width,
        indent_unit=indent_unit,
    )


def selected_path(arg, config, key):
    if arg == "-":
        return None
    return Path(arg) if arg is not None else config.run_path(key)


def print_lines(lines):
    for line in lines:
        print(line)


def run(root, name, exempt, limits, under, config, top, explicit_config, math_mode=None):
    rc = 0

    def ng(message, details, hint):
        nonlocal rc
        print(f"NG  {message}")
        print_lines(f"    {line}" for line in details[:10])
        print(f"    {hint}")
        rc = 1

    def find(check, *args):
        try:
            return check(root, *args)
        except (OSError, ValueError) as exc:
            return [f"mdguard が落ちた: {exc}"]

    try:
        findings, sizes = docs.index(root, config.index_rules(), exempt, top)
    except (OSError, ValueError) as exc:
        findings = [f"mdguard が落ちた: {exc}"]
    if findings:
        ng(f"文書の索引の点呼（{name}）が合わない（{len(findings)} 件）", findings,
           "→ 索引に項目を追加するか、除外リストに理由を記す")
    elif sizes:
        summary = "・".join(f"{label} {count}" for label, count in sizes)
        print(f"OK  文書の索引の点呼（{name}: {summary} がどれも索引に載っている）")
    else:
        print(f"OK  文書の索引の点呼（{name}: 対象ルールなし）")

    findings = find(docs.links, config, top)
    if findings:
        ng(f"壊れた相対リンクがある（{name}: {len(findings)} 件）", findings,
           "→ リンク元からの相対パスとリンク先を確認する")
    else:
        print(f"OK  文書の相対リンクの検査に合格（{name}）")

    if limits is not None:
        try:
            measured = docs.counts(root, config.metrics())
            findings = docs.ratchet(limits, measured)
        except (OSError, ValueError) as exc:
            findings = [f"mdguard が落ちた: {exc}"]
        if findings:
            ng(f"文書のラチェットを越えた（{name}）", findings,
               f"→ 指標を上限以内に収め、減らしたら上限 {limits} も下げる")
        else:
            values = " ".join(f"{key} {val}" for key, val in measured.items())
            print(f"OK  文書のラチェット（{name}: {values} が上限以内。上限は {limits}）")

    if under is not None and under != "-":
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            patterns = config.get("run", "math_paths", list) or config.get("math", "paths", list)
            root_config = load_config(top, top) if top is not None and explicit_config is None else None
            if patterns is None and root_config is not None:
                patterns = root_config.get("math", "paths", list)
            opts = _resolve_math_options(
                config, root_config, cli_mode=math_mode, cwd=root, run_mode=True,
            )
            search_roots = tuple(r for r in (config.path.parent if config.path else None, top, root) if r is not None)
            names = repo_files(top, patterns, under)
            inputs = ((os.path.relpath(top / name, root), top / name) for name in names)
            with redirect_stdout(stdout), redirect_stderr(stderr):
                failed = math.check(inputs, search_roots=search_roots, **opts)
        except (OSError, ValueError) as exc:
            print(exc, file=stderr)
            failed = 1
        if failed:
            ng(f"文書の数式に GitHub で壊れる書き方がある（{name}: --under {under}）",
               (stderr.getvalue() + stdout.getvalue()).splitlines(),
               "→ 数式の直し方は mdguard の README を参照（M1 は空白、\\, は \\thinspace など）")
        else:
            print(f"OK  文書の数式が GitHub で壊れない（{name}: mdguard math --repo --under {under} で 0 件）")
    return rc


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    cwd = Path.cwd()
    try:
        if args.command == "math":
            return math_command(args, cwd)
        if args.command == "style":
            return style_command(args, cwd)
        if args.command == "selftest":
            from .selftest import run_selftest
            return run_selftest()

        root = Path(args.root).resolve()
        if not root.is_dir():
            raise ValueError(f"根 '{args.root}' が無い")
        top = git_root(root)
        config = load_config(root, top, args.config)
        if args.command == "links":
            print_lines(docs.links(root, config, top))
        elif args.command == "index":
            findings, _ = docs.index(root, config.index_rules(), selected_path(args.exempt, config, "exempt"), top)
            print_lines(findings)
        elif args.command == "ratchet":
            limits = selected_path(args.limits, config, "ratchet")
            if limits is None:
                raise ValueError("上限ファイルを指定する")
            print_lines(docs.ratchet(limits, docs.counts(root, config.metrics())))
        else:
            name = args.name or config.get("run", "name", str)
            if name is None:
                raise ValueError("--name または run.name を指定する")
            under = args.math_under or config.get("run", "math_under", str)
            return run(root, name, selected_path(args.exempt, config, "exempt"),
                       selected_path(args.ratchet, config, "ratchet"), under, config, top, args.config,
                       math_mode=args.math_mode)
    except (OSError, ValueError) as exc:
        print(f"mdguard: {exc}", file=sys.stderr)
        return 2
    return 0
