const assert = require('node:assert/strict')
const { createUpdateService, compareVersions } = require('../desktop/reader/updater-core.cjs')

async function main() {
  assert.equal(compareVersions('1.0.2', '1.0.1'), 1)
  assert.equal(compareVersions('v1.0.1', '1.0.1'), 0)
  assert.equal(compareVersions('1.0.1', '1.0.2'), -1)

  const manifestUrl = 'https://updates.invalid/latest.json'
  const manifest = { format: 'interlude.release', version: '1.0.2', channel: 'stable' }
  const service = createUpdateService({
    currentVersion: '1.0.1',
    manifestUrl,
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => manifest }),
  })
  assert.deepEqual(Object.keys(service), ['checkUpdate'])
  const check = await service.checkUpdate()
  assert.equal(check.currentVersion, '1.0.1')
  assert.equal(check.latestVersion, '1.0.2')
  assert.equal(check.available, true)
  assert.equal(check.channel, 'stable')

  const current = createUpdateService({
    currentVersion: '1.0.2',
    manifestUrl,
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => manifest }),
  })
  assert.equal((await current.checkUpdate()).available, false)

  const bad = createUpdateService({
    currentVersion: '1.0.2',
    manifestUrl,
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => ({ version: '1.0.3' }) }),
  })
  await assert.rejects(() => bad.checkUpdate(), /清单格式不正确/)

  const offline = createUpdateService({
    currentVersion: '1.0.2',
    manifestUrl,
    fetchImpl: async () => { throw new Error('network down') },
  })
  await assert.rejects(() => offline.checkUpdate(), /检查更新失败/)

  console.log('updater-core check-only tests: OK')
}

main().catch((err) => { console.error(err); process.exit(1) })
