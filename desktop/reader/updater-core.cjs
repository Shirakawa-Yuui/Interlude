// 仅检查版本，不下载、不安装、不改写应用文件。
function normalizeVersion(value) {
  return String(value || '').trim().replace(/^v/i, '')
}

function retryUrl(url, attempt) {
  try {
    const target = new URL(url)
    target.searchParams.set('_interlude_retry', `${Date.now()}-${attempt}`)
    return target.toString()
  } catch {
    return url + (url.includes('?') ? '&' : '?') + '_interlude_retry=' + Date.now() + '-' + attempt
  }
}

function isRetryableStatus(status) {
  return status === 0 || status === 400 || status === 408 || status === 425 || status === 429 || status >= 500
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
  const fallbackApiUrl = options && options.fallbackApiUrl ? String(options.fallbackApiUrl) : ''
  const manifestAsset = (options && options.manifestAsset) || 'latest.json'
  if (!currentVersion || !manifestUrl || typeof fetchImpl !== 'function') throw new Error('更新检查配置不完整')
  const current = () => normalizeVersion(currentVersion)
  const retryDelayMs = Number.isFinite(Number(options && options.retryDelayMs)) ? Math.max(0, Number(options.retryDelayMs)) : 250
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

  async function fetchManifest(fetchUrl) {
    let lastError = null
    const attempts = 3
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const target = attempt === 0 ? fetchUrl : retryUrl(fetchUrl, attempt)
      let response
      try {
        response = await fetchImpl(target, {
          redirect: 'follow',
          headers: { Accept: 'application/json', 'Cache-Control': 'no-cache' },
        })
      } catch (err) {
        lastError = new Error(`检查更新失败：${err && err.message || err}`)
        if (attempt < attempts - 1) { await wait(retryDelayMs * (attempt + 1)); continue }
        throw lastError
      }
      if (!response || !response.ok) {
        const status = response ? response.status : 0
        let detail = ''
        try {
          if (response && typeof response.text === 'function') {
            detail = String(await response.text()).replace(/\s+/g, ' ').trim().slice(0, 180)
          }
        } catch {}
        lastError = new Error(`检查更新失败：HTTP ${response ? response.status : '?'}${detail ? ' — ' + detail : ''}`)
        if (attempt < attempts - 1 && isRetryableStatus(status)) {
          await wait(retryDelayMs * (attempt + 1))
          continue
        }
        throw lastError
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
    throw lastError || new Error('检查更新失败：未知错误')
  }

  async function fallbackManifest() {
    const response = await fetchImpl(fallbackApiUrl, {
      redirect: 'follow',
      headers: { Accept: 'application/vnd.github+json', 'Cache-Control': 'no-cache' },
    })
    if (!response || !response.ok) throw new Error(`备用接口 HTTP ${response ? response.status : '?'}`)
    let release
    try { release = await response.json() } catch { throw new Error('备用接口不是有效的 JSON') }
    const asset = Array.isArray(release && release.assets)
      ? release.assets.find((candidate) => candidate && candidate.name === manifestAsset && candidate.browser_download_url)
      : null
    if (!asset) throw new Error(`备用接口未找到 ${manifestAsset}`)
    return fetchManifest(String(asset.browser_download_url))
  }

  async function checkUpdate() {
    let primaryError
    try {
      return await fetchManifest(manifestUrl)
    } catch (err) {
      primaryError = err
    }
    if (!fallbackApiUrl) throw primaryError
    try {
      return await fallbackManifest()
    } catch (fallbackError) {
      throw new Error(`${primaryError.message}；备用接口也失败：${fallbackError.message}`)
    }
  }

  return { checkUpdate }
}

module.exports = { createUpdateService, compareVersions, normalizeVersion }
