// Electron 主进程使用的纯 URL 校验，便于用 node:test 直接做单元测试。
// 应用页面只信任启动时本地后端的 origin；外部浏览器只允许项目的 GitHub HTTPS 地址。

function originOf(value) {
  try {
    const url = new URL(String(value))
    return url.origin === 'null' ? '' : url.origin
  } catch {
    return ''
  }
}

function isTrustedAppUrl(value, baseUrl) {
  const base = originOf(baseUrl)
  return Boolean(base && originOf(value) === base)
}

function isAllowedExternalUrl(value) {
  try {
    const url = new URL(String(value))
    return url.protocol === 'https:'
      && url.hostname === 'github.com'
      && !url.username
      && !url.password
  } catch {
    return false
  }
}

function isAllowedPermission(permission, requestingUrl, baseUrl) {
  // 只放行同源页面写纯文本剪贴板（复制台词按钮所需），其他权限/来源一律拒绝。
  return permission === 'clipboard-sanitized-write' && isTrustedAppUrl(requestingUrl, baseUrl)
}

module.exports = { isTrustedAppUrl, isAllowedExternalUrl, isAllowedPermission }
