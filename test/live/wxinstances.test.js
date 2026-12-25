// Regression: wxinstances used to require the account dir to start with `wxid_`.
// On this machine the account folder is `EP_945_6e25`; the Weixin process was found
// but the account was still reported as not running, so the Live panel said "微信没开".
// Run: node --test test/live/wxinstances.test.js
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const vendorDir = join(here, '..', '..', 'vendor', 'wechat')

function findPython() {
  for (const exe of [process.env.DSH_WECHAT_TEST_PYTHON, 'python', 'python3']) {
    if (!exe) continue
    const r = spawnSync(exe, ['-c', 'import sys; print(sys.version_info[0])'], { encoding: 'utf8' })
    if (r.status === 0 && r.stdout.trim() === '3') return exe
  }
  return null
}

const PYTHON = findPython()
const skip = process.platform !== 'win32'
  ? 'wxinstances is Windows-only'
  : (PYTHON ? false : 'python is not available')

test('wxinstances._wxid_from_path accepts account dirs that do not start with wxid_', { skip }, () => {
  const cases = [
    ['\\Device\\HarddiskVolume4\\WeChat\\datas_20261220\\xwechat_files\\EP_945_6e25\\db_storage\\general\\general.db', 'EP_945'],
    ['C:\\Users\\x\\xwechat_files\\wxid_abc_1a2b\\db_storage\\contact\\contact.db', 'wxid_abc'],
    ['C:\\x\\xwechat_files\\all_users\\sqlite\\lock.ini', ''],
    ['C:\\x\\xwechat_files\\EP_945_6e25', 'EP_945'],
  ]
  const code = [
    'import json, sys',
    'sys.path.insert(0, sys.argv[1])',
    'import wxinstances as w',
    'paths = json.loads(sys.argv[2])',
    'print(json.dumps([w._wxid_from_path(p) for p in paths]))',
  ].join('\n')
  const r = spawnSync(PYTHON, ['-W', 'ignore', '-X', 'utf8', '-c', code, vendorDir, JSON.stringify(cases.map((c) => c[0]))], {
    encoding: 'utf8',
    timeout: 30_000,
  })
  assert.equal(r.status, 0, `import wxinstances failed: ${r.stderr}`)
  assert.deepEqual(JSON.parse(r.stdout.trim()), cases.map((c) => c[1]))
})
