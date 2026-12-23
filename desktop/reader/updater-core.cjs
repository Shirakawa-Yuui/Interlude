// 仅检查版本，不下载、不安装、不改写应用文件。
function normalizeVersion(value) {
  return String(value || '').trim().replace(/^v/i, '')
}

function compareVersions(left, right) {
  const parse = (value) => {
    const raw = normalizeVersion(value)
    const [main, pre = ''] = raw.split('-', 2)
    return { nums: main.split('.').slice(0, 3).map((x) => parseInt(x, 10) || 0), pre }
  }
  const a = parse(left)
  const b = parse(right)
  for (let i = 0; i < 3; i++) {
    if (a.nums[i] !== b.nums[i]) return a.nums[i] < b.nums[i] ? -1 : 1
  }
  if (a.pre === b.pre) return 0
  if (!a.pre) return 1
  if (!b.pre) return -1
  return a.pre < b.pre ? -1 : 1
}

function createUpdateService(options) {
  const { currentVersion, manifestUrl, fetchImpl } = options || {}
  if (!currentVersion || !manifestUrl || typeof fetchImpl !== 'function') throw new Error('更新检查配置不完整')
  const current = () => normalizeVersion(currentVersion)

  async function checkUpdate() {
    let response
    try {
      response = await fetchImpl(manifestUrl, {
        redirect: 'follow',
        headers: { Accept: 'application/json', 'Cache-Control': 'no-cache' },
      })
    } catch (err) {
      throw new Error(`检查更新失败：${err && err.message || err}`)
    }
    if (!response || !response.ok) {
      let detail = ''
      try {
        detail = String(await response.text()).replace(/\s+/g, ' ').trim().slice(0, 180)
      } catch {}
      throw new Error(`检查更新失败：HTTP ${response ? response.status : '?'}${detail ? ' — ' + detail : ''}`)
    }
    let manifest
    try { manifest = await response.json() } catch { throw new Error('更新清单不是有效的 JSON') }
    if (!manifest || manifest.format !== 'interlude.release' || !manifest.version) throw new Error('更新清单格式不正确')
    const latest = normalizeVersion(manifest.version)
    if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/.test(latest)) throw new Error('更新清单版本号格式不正确')
    return {
      currentVersion: current(),
      latestVersion: latest,
      available: compareVersions(latest, current()) > 0,
      channel: manifest.channel || '',
    }
  }

  return { checkUpdate }
}

module.exports = { createUpdateService, compareVersions, normalizeVersion }
