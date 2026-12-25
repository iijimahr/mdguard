#!/usr/bin/env node
/**
 * mdguard の本格診断モード（--mode full）用 KaTeX / MathJax 検証ランナー。
 *
 * ブラウザを使わず、Node.js 上で katex と @mathjax/src（TeX -> MathML コンパイル段）
 * を直接実行する。標準入力から重複排除済みの数式バッチ JSON を受け取り、
 * エラーのあった要素だけを JSON で標準出力へ返す。
 */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const { createRequire } = require("module");
const { Worker, isMainThread, parentPort, workerData } = require("worker_threads");

// MathJax v4 標準 Web 構成（input/tex + autoload 既定群）。
// ✗ noundefined / noerrors はエラーを握りつぶすため入れない。
// ✗ bussproofs は出力 Jax の getBBox() を要求し、KaTeX も未対応のため除外する。
const MJ_DEFAULT_PKGS = {
  ams: "cjs/input/tex/ams/AmsConfiguration.js",
  newcommand: "cjs/input/tex/newcommand/NewcommandConfiguration.js",
  textmacros: "cjs/input/tex/textmacros/TextMacrosConfiguration.js",
  action: "cjs/input/tex/action/ActionConfiguration.js",
  amscd: "cjs/input/tex/amscd/AmsCdConfiguration.js",
  bbox: "cjs/input/tex/bbox/BboxConfiguration.js",
  boldsymbol: "cjs/input/tex/boldsymbol/BoldsymbolConfiguration.js",
  braket: "cjs/input/tex/braket/BraketConfiguration.js",
  cancel: "cjs/input/tex/cancel/CancelConfiguration.js",
  color: "cjs/input/tex/color/ColorConfiguration.js",
  enclose: "cjs/input/tex/enclose/EncloseConfiguration.js",
  extpfeil: "cjs/input/tex/extpfeil/ExtpfeilConfiguration.js",
  html: "cjs/input/tex/html/HtmlConfiguration.js",
  mhchem: "cjs/input/tex/mhchem/MhchemConfiguration.js",
  unicode: "cjs/input/tex/unicode/UnicodeConfiguration.js",
  verb: "cjs/input/tex/verb/VerbConfiguration.js",
};

// MathJax の texInput.reset() ではクリアされないマクロ・環境定義系コマンド。
// これらを含む数式だけ独立 TeX インスタンスで評価し、式間の状態汚染を防ぐ。
const RE_MJ_STATEFUL = /\\(?:(?:re|provide)?new(?:command|environment)|[gex]?def|let|DeclareMathOperator|begingroup|global)\b/;

function makeResolver(nodeModulesDir) {
  if (nodeModulesDir) {
    const anchor = path.join(path.resolve(nodeModulesDir), "_mdguard_resolve_.js");
    return createRequire(anchor);
  }
  return require;
}

function loadEngines(engines, nodeModulesDir) {
  const req = makeResolver(nodeModulesDir);
  const versions = {};
  let katex = null;
  let mj = null;

  if (engines.includes("katex")) {
    katex = req("katex");
    versions.katex = katex.version || "unknown";
  }

  if (engines.includes("mathjax")) {
    const mjPkgJsonPath = req.resolve("@mathjax/src/package.json");
    const mjRoot = path.dirname(mjPkgJsonPath);
    const mjPkg = JSON.parse(fs.readFileSync(mjPkgJsonPath, "utf8"));
    versions.mathjax = mjPkg.version || "unknown";

    const { mathjax } = require(path.join(mjRoot, "cjs/mathjax.js"));
    const { TeX } = require(path.join(mjRoot, "cjs/input/tex.js"));
    const { liteAdaptor } = require(path.join(mjRoot, "cjs/adaptors/liteAdaptor.js"));
    const { RegisterHTMLHandler } = require(path.join(mjRoot, "cjs/handlers/html.js"));

    for (const rel of Object.values(MJ_DEFAULT_PKGS)) {
      require(path.join(mjRoot, rel));
    }

    const adaptor = liteAdaptor();
    RegisterHTMLHandler(adaptor);

    const pkgList = ["base", ...Object.keys(MJ_DEFAULT_PKGS)];

    function createDoc() {
      const state = { err: null };
      const texInput = new TeX({
        packages: pkgList,
        formatError(jax, err) {
          state.err = { id: err.id || "TexError", message: err.message || String(err) };
          return jax.formatError(err);
        },
      });
      const doc = mathjax.document("", { InputJax: texInput });
      return { doc, texInput, state };
    }

    const shared = createDoc();
    mj = { createDoc, shared };
  }

  return { katex, mj, versions };
}

function cleanKatexError(err) {
  const msg = (err && err.message ? err.message : String(err)).replace(/\s+/g, " ").trim();
  return msg.replace(/^KaTeX parse error:\s*/, "");
}

function checkBatch(items, engines, nodeModulesDir) {
  const { katex, mj, versions } = loadEngines(engines, nodeModulesDir);
  const errors = [];

  for (let i = 0; i < items.length; i++) {
    const [display, tex] = items[i];
    let kErr = null;
    let mErr = null;

    if (katex) {
      try {
        katex.renderToString(tex, {
          displayMode: Boolean(display),
          throwOnError: true,
          strict: "ignore",
          macros: {},
        });
      } catch (err) {
        kErr = cleanKatexError(err);
      }
    }

    if (mj) {
      const runner = RE_MJ_STATEFUL.test(tex) ? mj.createDoc() : mj.shared;
      runner.state.err = null;
      runner.texInput.reset();
      try {
        const mi = new runner.doc.options.MathItem(tex, runner.texInput, Boolean(display));
        mi.compile(runner.doc);
      } catch (err) {
        runner.state.err = { id: "Exception", message: err && err.message ? err.message : String(err) };
      }
      if (runner.state.err) {
        mErr = `${runner.state.err.id}: ${runner.state.err.message}`.replace(/\s+/g, " ").trim();
      }
    }

    if (kErr !== null || mErr !== null) {
      errors.push([i, kErr, mErr]);
    }
  }

  return { versions, errors };
}

if (!isMainThread) {
  const { items, engines, nodeModulesDir } = workerData;
  const result = checkBatch(items, engines, nodeModulesDir);
  parentPort.postMessage(result);
  process.exit(0);
}

async function runMain() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  const raw = Buffer.concat(chunks).toString("utf8");
  const payload = JSON.parse(raw);

  const items = Array.isArray(payload.items) ? payload.items : [];
  const engines = Array.isArray(payload.engines) && payload.engines.length
    ? payload.engines
    : ["katex", "mathjax"];
  const nodeModulesDir = payload.node_modules || null;
  const requestedJobs = typeof payload.jobs === "number" ? payload.jobs : 0;

  if (payload.probe_only) {
    const { versions } = loadEngines(engines, nodeModulesDir);
    process.stdout.write(JSON.stringify({ versions, errors: [] }));
    return;
  }

  const cpuCount = typeof os.availableParallelism === "function"
    ? os.availableParallelism()
    : os.cpus().length;
  const autoJobs = items.length >= 256 ? Math.min(4, Math.max(1, cpuCount)) : 1;
  const jobs = requestedJobs > 0 ? Math.min(requestedJobs, Math.max(1, items.length)) : autoJobs;

  if (jobs <= 1 || items.length < 64) {
    const result = checkBatch(items, engines, nodeModulesDir);
    process.stdout.write(JSON.stringify(result));
    return;
  }

  const chunkSize = Math.ceil(items.length / jobs);
  const promises = [];
  for (let w = 0; w < jobs; w++) {
    const start = w * chunkSize;
    const slice = items.slice(start, start + chunkSize);
    if (!slice.length) continue;
    promises.push(
      new Promise((resolve, reject) => {
        const worker = new Worker(__filename, {
          workerData: { items: slice, engines, nodeModulesDir },
        });
        worker.on("message", (res) => {
          resolve({
            versions: res.versions,
            errors: res.errors.map(([idx, kErr, mErr]) => [start + idx, kErr, mErr]),
          });
        });
        worker.on("error", reject);
        worker.on("exit", (code) => {
          if (code !== 0) reject(new Error(`worker exited with code ${code}`));
        });
      })
    );
  }

  const parts = await Promise.all(promises);
  const versions = parts.length ? parts[0].versions : {};
  const errors = parts.flatMap((p) => p.errors).sort((a, b) => a[0] - b[0]);
  process.stdout.write(JSON.stringify({ versions, errors }));
}

runMain().catch((err) => {
  process.stderr.write((err && err.stack ? err.stack : String(err)) + "\n");
  process.exit(2);
});
