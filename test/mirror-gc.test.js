// Mirror GC: every sidecar process owns a per-PID plaintext mirror under %TEMP%.
// Before 0.9.6 the mirror-<pid> directory outlived the process (~1GB per restart).
// These tests spawn python with an isolated TEMP so they never touch real WeChat data.
// Run: node --test test/mirror-gc.test.js
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, utimesSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const vendorDir = join(here, '..', 'vendor', 'wechat')

function findPython() {
  for (const exe of [process.env.DSH_WECHAT_TEST_PYTHON, 'python', 'python3']) {
    if (!exe) continue
    const r = spawnSync(exe, ['-c', 'import sys; print(sys.version_info[0])'], { encoding: 'utf8' })
    if (r.status === 0 && r.stdout.trim() === '3') return exe
  }
  return null
}

const PYTHON = findPython()
const skip = PYTHON ? false : 'python is not available'

const IMPORT_CODE = [
  'import sys',
  'sys.path.insert(0, sys.argv[1])',
  'import wechat_core as c',
  "print('MIRROR=' + c.MIRROR_DIR, flush=True)",
].join('\n')

// Stand-in for another live sidecar: create a mirror-* dir and hold its owner lock.
const OWNER_CODE = [
  'import os, sys, time',
  'd = sys.argv[1]',
  'os.makedirs(d, exist_ok=True)',
  'f = open(os.path.join(d, "owner.lock"), "a+b")',
  'f.write(b"\\0")',
  'f.flush()',
  'f.seek(0)',
  'if os.name == "nt":',
  '    import msvcrt',
  '    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)',
  'else:',
  '    import fcntl',
  '    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)',
  'print(d, flush=True)',
  'time.sleep(120)',
].join('\n')

function fakeEnv(root) {
  return { ...process.env, TEMP: root, TMP: root, TMPDIR: root, PYTHONWARNINGS: 'ignore', PYTHONIOENCODING: 'utf-8' }
}

function runImport(root) {
  const r = spawnSync(PYTHON, ['-W', 'ignore', '-X', 'utf8', '-c', IMPORT_CODE, vendorDir], {
    encoding: 'utf8',
    env: fakeEnv(root),
    timeout: 30_000,
  })
  assert.equal(r.status, 0, `import wechat_core failed: ${r.stderr}`)
  const line = (r.stdout || '').split(/\r?\n/).find((l) => l.startsWith('MIRROR='))
  assert.ok(line, `no MIRROR= line in stdout: ${r.stdout}`)
  return line.slice('MIRROR='.length).trim()
}

function age(path, days = 1) {
  const t = new Date(Date.now() - days * 86_400_000)
  utimesSync(path, t, t)
}

test('import sweeps dead mirrors and stale caches; its own mirror goes away on exit', { skip }, () => {
  const root = mkdtempSync(join(tmpdir(), 'wechat-gc-'))
  try {
    const work = join(root, 'lumii-wechat-mcp')
    mkdirSync(join(work, 'mirror-999999'), { recursive: true })
    writeFileSync(join(work, 'mirror-999999', 'plain_demo.db'), 'stale')
    age(join(work, 'mirror-999999'))

    mkdirSync(join(work, 'image'), { recursive: true })
    writeFileSync(join(work, 'image', 'old.jpg'), 'old')
    age(join(work, 'image', 'old.jpg'), 40)
    writeFileSync(join(work, 'image', 'fresh.jpg'), 'fresh')

    mkdirSync(join(work, 'voice'), { recursive: true })
    writeFileSync(join(work, 'voice', 'old.silk'), 'old')
    age(join(work, 'voice', 'old.silk'), 40)

    mkdirSync(join(root, 'lumii-pdf-stale'))
    age(join(root, 'lumii-pdf-stale'), 2)

    const mirror = runImport(root)
    assert.equal(dirname(mirror), work)
    assert.match(mirror.split(/[\\/]/).pop(), /^mirror-\d+$/)
    assert.equal(existsSync(mirror), false, 'own mirror must be removed after a normal exit')
    assert.equal(existsSync(join(work, 'mirror-999999')), false, 'dead legacy mirror must be swept')
    assert.deepEqual(
      readdirSync(work).filter((n) => n.startsWith('mirror-')),
      [],
      'no mirror-* directory may be left behind',
    )
    assert.equal(existsSync(join(work, 'image', 'old.jpg')), false)
    assert.equal(existsSync(join(work, 'image', 'fresh.jpg')), true)
    assert.equal(existsSync(join(work, 'voice', 'old.silk')), false)
    assert.equal(existsSync(join(root, 'lumii-pdf-stale')), false)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('a live owner lock protects its dir; after an abrupt death the next start sweeps it', { skip }, async () => {
  const root = mkdtempSync(join(tmpdir(), 'wechat-gc-'))
  const work = join(root, 'lumii-wechat-mcp')
  mkdirSync(work, { recursive: true })

  // The dir name deliberately has a PID unrelated to the owner: liveness must come from
  // the lock, not from the name. PID 555555 is dead, so a PID-only check would delete it.
  const ownerDir = join(work, 'mirror-555555')
  mkdirSync(ownerDir)
  const child = spawn(PYTHON, ['-W', 'ignore', '-X', 'utf8', '-c', OWNER_CODE, ownerDir], {
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  let childErr = ''
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', (chunk) => { childErr += chunk })

  try {
    await new Promise((resolve, reject) => {
      let buf = ''
      const timer = setTimeout(() => reject(new Error(`owner did not become ready: ${childErr}`)), 15_000)
      child.stdout.setEncoding('utf8')
      child.stdout.on('data', (chunk) => {
        buf += chunk
        if (buf.includes('\n')) {
          clearTimeout(timer)
          resolve()
        }
      })
      child.once('exit', (code) => {
        clearTimeout(timer)
        reject(new Error(`owner exited early (code=${code}): ${childErr}`))
      })
    })

    // A legacy (no owner.lock) dir whose PID is still alive must also be kept.
    const legacyDir = join(work, `mirror-${child.pid}`)
    mkdirSync(legacyDir)
    writeFileSync(join(legacyDir, 'plain_demo.db'), 'legacy')
    age(legacyDir)

    runImport(root)
    assert.equal(existsSync(ownerDir), true, 'locked dir of a live process must survive a sweep')
    assert.equal(existsSync(legacyDir), true, 'legacy dir of a live PID must survive a sweep')

    // TerminateProcess: no atexit, no graceful shutdown — exactly how a host kills a stuck sidecar.
    await new Promise((resolve) => {
      child.once('exit', resolve)
      child.kill()
    })
    assert.equal(existsSync(ownerDir), true, 'abrupt death skips atexit, so the dir remains for now')
    age(ownerDir, 1)

    runImport(root)
    assert.equal(existsSync(ownerDir), false, 'the released lock marks the dead owner; next start sweeps it')
    assert.equal(existsSync(legacyDir), false, 'legacy dir with a dead PID is swept too')
    assert.deepEqual(readdirSync(work).filter((n) => n.startsWith('mirror-')), [])
  } finally {
    if (child.exitCode === null && child.signalCode === null) child.kill()
    rmSync(root, { recursive: true, force: true })
  }
})
