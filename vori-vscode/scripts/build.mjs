// Bundles src/extension.ts into one file, out/extension.js. `vscode` is the
// only external: the editor provides it at runtime. Everything else is
// Node's own or ours, so the VSIX ships no node_modules.
import { build } from "esbuild";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dev = process.argv.includes("--dev");

await build({
  entryPoints: [join(root, "src", "extension.ts")],
  outfile: join(root, "out", "extension.js"),
  bundle: true,
  platform: "node",
  format: "cjs",
  // VS Code 1.90 runs extensions on Electron 29's Node 20.
  target: "node20",
  external: ["vscode"],
  minify: !dev,
  sourcemap: dev,
  legalComments: "none",
  logLevel: "info",
});
