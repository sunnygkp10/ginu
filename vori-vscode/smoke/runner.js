// --extensionTestsPath entry: VS Code calls run() once the window is up and
// exits non-zero if it throws.
const vscode = require("vscode");
const http = require("http");
const fs = require("fs");
const path = require("path");

const PORT = Number(process.env.VORI_SMOKE_PORT);
const OUT = process.env.VORI_SMOKE_OUT;
const get = () => new Promise((resolve) => {
  http.get({ host: "127.0.0.1", port: PORT, path: "/report" }, (res) => {
    let b = ""; res.on("data", (c) => (b += c)); res.on("end", () => resolve(JSON.parse(b || "null")));
  }).on("error", () => resolve(null));
});

async function run() {
  const results = {};
  const check = (name, ok, detail) => { results[name] = { ok: !!ok, detail }; };
  try {
    const ext = vscode.extensions.getExtension("vori-dev.vori");
    check("installed", ext, ext && ext.extensionPath);
    await ext.activate();
    check("active", ext.isActive);
    const cmds = await vscode.commands.getCommands(true);
    const want = ["vori.start", "vori.focus", "vori.askAboutThis", "vori.openInBrowser", "vori.showLog"];
    check("commands", want.every((c) => cmds.includes(c)), want.filter((c) => !cmds.includes(c)));
    await vscode.commands.executeCommand("vori.chat.focus");
    let report = null;
    for (let i = 0; i < 60 && !report; i++) { await new Promise((r) => setTimeout(r, 500)); report = await get(); }
    check("page reported", report, report && report.href);
    const heard = (report && report.heard) || [];
    const hello = heard.find((m) => m.type === "hello");
    check("hello", hello && hello.host === "vscode" && hello.folder.endsWith("ws"), hello);
    check("frame url", report && /\/ide\/new\?host=vscode&scheme=vscode&folder=/.test(report.href), report && report.href);
    const conf = heard.find((m) => m.type === "confirmed");
    check("confirmPaths keeps only real files inside the folder",
          conf && conf.id === 7 && conf.paths.length === 1 && conf.paths[0].path === "src/a.txt", conf);
    await new Promise((r) => setTimeout(r, 1000));
    const ed = vscode.window.activeTextEditor;
    check("open went to the file at the line",
          ed && ed.document.uri.fsPath.endsWith(path.join("src", "a.txt")) && ed.selection.active.line === 2,
          ed && { file: ed.document.uri.fsPath, line: ed.selection.active.line });
    const opened = vscode.workspace.textDocuments.map((d) => d.uri.fsPath);
    check("open outside the folder refused", !opened.some((p) => p.endsWith("outside.txt")), opened);
  } catch (e) {
    check("no exception", false, String(e && e.stack || e));
  }
  fs.writeFileSync(OUT, JSON.stringify(results, null, 2));
  const failed = Object.entries(results).filter(([, v]) => !v.ok).map(([k]) => k);
  if (failed.length) throw new Error(`smoke failed: ${failed.join(", ")}`);
}
module.exports = { run };
