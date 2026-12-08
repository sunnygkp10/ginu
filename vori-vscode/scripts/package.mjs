// Builds the VSIX and checks it (design T22). CI-safe: publishes nothing,
// signs nothing, talks to no registry.
//
//   node scripts/package.mjs            typecheck, test, bundle, package, check
//   node scripts/package.mjs --no-test  skip the unit tests (they ran already)
//
// The checks, each a hard failure:
//   - package.json's publisher equals PUBLISHER in src/constants.ts (the one
//     line T25 changes; the URI handler's authority depends on both agreeing)
//   - the VSIX holds only the bundle, the manifest, the README and media/:
//     no .ts, no source maps, no node_modules, nothing from spike/
//   - it is under 1 MB
//
// Open VSX takes this same file (`ovsx publish <file>.vsix`); there is no
// separate build for it, and no dry-run mode to call.

import { execFileSync } from "node:child_process";
import { readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { inflateRawSync } from "node:zlib";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const bin = (name) => join(root, "node_modules", ".bin", process.platform === "win32" ? `${name}.cmd` : name);
const run = (cmd, args) => execFileSync(cmd, args, { cwd: root, stdio: "inherit", shell: process.platform === "win32" });
const fail = (msg) => { console.error(`package: FAIL — ${msg}`); process.exit(1); };

const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const constants = readFileSync(join(root, "src", "constants.ts"), "utf8");
const pub = /export const PUBLISHER = "([^"]+)"/.exec(constants)?.[1];
if (!pub) fail("PUBLISHER not found in src/constants.ts");
if (pkg.publisher !== pub) fail(`package.json publisher "${pkg.publisher}" != PUBLISHER "${pub}"`);

run(bin("tsc"), ["--noEmit", "-p", "."]);
if (!process.argv.includes("--no-test")) run(bin("vitest"), ["run"]);
run(process.execPath, [join(root, "scripts", "build.mjs")]);

const vsix = join(root, `${pkg.name}-${pkg.version}.vsix`);
run(bin("vsce"), ["package", "--no-dependencies", "--skip-license", "--allow-missing-repository", "--out", vsix]);

// Read the zip's central directory: no unzip binary needed, so this runs the
// same on every OS.
function zipEntries(file) {
  const buf = readFileSync(file);
  let eocd = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 65_557); i--) {
    if (buf.readUInt32LE(i) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) fail("not a zip");
  const count = buf.readUInt16LE(eocd + 10);
  let off = buf.readUInt32LE(eocd + 16);
  const out = [];
  for (let n = 0; n < count; n++) {
    if (buf.readUInt32LE(off) !== 0x02014b50) fail("bad central directory");
    const method = buf.readUInt16LE(off + 10);
    const csize = buf.readUInt32LE(off + 20);
    const usize = buf.readUInt32LE(off + 24);
    const nlen = buf.readUInt16LE(off + 28), elen = buf.readUInt16LE(off + 30), clen = buf.readUInt16LE(off + 32);
    const local = buf.readUInt32LE(off + 42);
    const name = buf.subarray(off + 46, off + 46 + nlen).toString("utf8");
    const dataAt = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28);
    const raw = buf.subarray(dataAt, dataAt + csize);
    out.push({ name, size: usize, read: () => (method === 8 ? inflateRawSync(raw) : raw) });
    off += 46 + nlen + elen + clen;
  }
  return out;
}

const entries = zipEntries(vsix);
const ALLOWED = [
  /^\[Content_Types\]\.xml$/,
  /^extension\.vsixmanifest$/,
  /^extension\/package\.json$/,
  /^extension\/readme\.md$/i,
  /^extension\/out\/extension\.js$/,
  /^extension\/media\/[^/]+\.(svg|png)$/,
];
const bad = entries.filter((e) => !ALLOWED.some((re) => re.test(e.name)));
if (bad.length) fail(`unexpected files in the VSIX:\n  ${bad.map((e) => e.name).join("\n  ")}`);
for (const must of ["extension/package.json", "extension/out/extension.js"]) {
  if (!entries.some((e) => e.name === must)) fail(`missing ${must}`);
}
const shipped = JSON.parse(entries.find((e) => e.name === "extension/package.json").read().toString("utf8"));
if (shipped.publisher !== pub) fail("the shipped manifest's publisher differs");
if (Object.keys(shipped.dependencies ?? {}).length) fail("the bundle must carry its code; package.json declares runtime dependencies");

const size = statSync(vsix).size;
if (size >= 1024 * 1024) fail(`VSIX is ${size} bytes; the ceiling is 1 MB`);

console.log(`package: OK — ${vsix.split(/[\\/]/).pop()}, ${(size / 1024).toFixed(1)} KB, ${entries.length} files:`);
for (const e of entries) console.log(`  ${e.name} (${e.size} B)`);
