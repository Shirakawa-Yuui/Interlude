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
    retryDelayMs: 0,
    fetchImpl: async () => { throw new Error('network down') },
  })
  await assert.rejects(() => offline.checkUpdate(), /检查更新失败/)

  let transientCalls = []
  const transient = createUpdateService({
    currentVersion: '1.0.1',
    manifestUrl,
    retryDelayMs: 0,
    fetchImpl: async (url) => {
      transientCalls.push(String(url))
      if (transientCalls.length === 1) {
        return { ok: false, status: 400, text: async () => '<html>Bad Request</html>' }
      }
      return { ok: true, status: 200, json: async () => manifest }
    },
  })
  const recovered = await transient.checkUpdate()
  assert.equal(recovered.available, true)
  assert.equal(transientCalls.length, 2)
  assert.ok(transientCalls[1].includes('_interlude_retry'))

  let failedCalls = 0
  const stillBad = createUpdateService({
    currentVersion: '1.0.1',
    manifestUrl,
    retryDelayMs: 0,
    fetchImpl: async () => {
      failedCalls += 1
      return { ok: false, status: 400, text: async () => '<html>Bad Request</html>' }
    },
  })
  await assert.rejects(() => stillBad.checkUpdate(), /HTTP 400/)
  assert.equal(failedCalls, 3)

  const apiUrl = 'https://api.github.com/repos/test/interlude/releases/latest'
  const assetUrl = 'https://github.com/test/interlude/releases/download/v1.0.2/latest.json'
  let fallbackCalls = []
  const withFallback = createUpdateService({
    currentVersion: '1.0.1',
    manifestUrl,
    fallbackApiUrl: apiUrl,
    manifestAsset: 'latest.json',
    retryDelayMs: 0,
    fetchImpl: async (url) => {
      fallbackCalls.push(String(url))
      if (String(url) === apiUrl) {
        return { ok: true, status: 200, json: async () => ({ assets: [{ name: 'latest.json', browser_download_url: assetUrl }] }) }
      }
      if (String(url) === assetUrl) return { ok: true, status: 200, json: async () => manifest }
      return { ok: false, status: 400, text: async () => '<html>Bad Request</html>' }
    },
  })
  const fallbackResult = await withFallback.checkUpdate()
  assert.equal(fallbackResult.available, true)
  assert.equal(fallbackCalls.length, 5)
  assert.equal(fallbackCalls[3], apiUrl)
  assert.equal(fallbackCalls[4], assetUrl)

  const bothBad = createUpdateService({
    currentVersion: '1.0.1',
    manifestUrl,
    fallbackApiUrl: apiUrl,
    retryDelayMs: 0,
    fetchImpl: async (url) => {
      if (String(url) === apiUrl) return { ok: false, status: 503, text: async () => 'unavailable' }
      return { ok: false, status: 400, text: async () => '<html>Bad Request</html>' }
    },
  })
  await assert.rejects(() => bothBad.checkUpdate(), /备用接口也失败/)

  console.log('updater-core check-only tests: OK')
}

main().catch((err) => { console.error(err); process.exit(1) })
