import { execFileSync } from 'node:child_process'
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const PACKAGE_ROOT = fileURLToPath(new URL('../', import.meta.url))

// The suite proves the build against the checked-in fixture, never against the
// published manifest entity.json now points at: no test touches the network,
// and "nothing published yet" stays a state the tests can assert.
process.env.VORI_SITE_MANIFEST ??= fileURLToPath(new URL('../fixtures/manifest.json', import.meta.url))

/**
 * A throwaway source tree with a planted violation in it. The lints are run
 * against this rather than against the real tree, so a test can prove a check
 * fires without leaving anything behind.
 */
export function plantedTree(files) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-site-test-'))
  mkdirSync(path.join(dir, 'src', 'styles'), { recursive: true })
  for (const file of ['src/styles/type.css', 'src/styles/motion.css']) {
    copyFileSync(path.join(PACKAGE_ROOT, file), path.join(dir, file))
  }
  writeFileSync(
    path.join(dir, 'entity.json'),
    JSON.stringify({ origin: 'https://beta.vori.dev', apex_origin: 'https://vori.dev' }, null, 2),
  )
  for (const [rel, contents] of Object.entries(files)) {
    const file = path.join(dir, rel)
    mkdirSync(path.dirname(file), { recursive: true })
    writeFileSync(file, contents)
  }
  return {
    dir,
    cleanup: () => rmSync(dir, { recursive: true, force: true }),
  }
}

/**
 * Serves one built output over loopback, for tests that need a real browser
 * against the real files. Same-origin only; anything outside the directory is
 * a 404, so a test can never quietly read the source tree instead.
 */
export async function serveDirectory(directory) {
  const { createServer } = await import('node:http')
  const { readFile, stat } = await import('node:fs/promises')
  const root = path.resolve(directory)
  const types = {
    '.html': 'text/html',
    '.js': 'text/javascript',
    '.css': 'text/css',
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
    '.woff2': 'font/woff2',
    '.webm': 'video/webm',
    '.mp4': 'video/mp4',
  }
  const server = createServer(async (request, response) => {
    try {
      let file = path.resolve(root, '.' + decodeURIComponent(new URL(request.url, 'http://local').pathname))
      if (file !== root && !file.startsWith(root + path.sep)) throw new Error('outside the build')
      if ((await stat(file)).isDirectory()) file = path.join(file, 'index.html')
      response.writeHead(200, { 'Content-Type': types[path.extname(file)] ?? 'application/octet-stream' })
      response.end(await readFile(file))
    } catch {
      response.writeHead(404)
      response.end('Not found')
    }
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  return {
    origin: `http://127.0.0.1:${server.address().port}`,
    close: () => new Promise((resolve) => server.close(resolve)),
  }
}

/** Runs a script in the package and reports how it went. */
export function run(args, options = {}) {
  try {
    const stdout = execFileSync(process.execPath, args, {
      cwd: PACKAGE_ROOT,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
      ...options,
    })
    return { status: 0, output: stdout }
  } catch (error) {
    return {
      status: error.status ?? 1,
      output: `${error.stdout ?? ''}${error.stderr ?? ''}`,
    }
  }
}
