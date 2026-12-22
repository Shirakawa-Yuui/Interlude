const assert = require('node:assert/strict')
const { isTrustedAppUrl, isAllowedExternalUrl, isAllowedPermission } = require('../desktop/reader/security.cjs')

const base = 'http://127.0.0.1:45678'
assert.equal(isTrustedAppUrl(`${base}/`, base), true)
assert.equal(isTrustedAppUrl(`${base}/api/library/tree?x=1`, base), true)
assert.equal(isTrustedAppUrl('http://127.0.0.1:45679/', base), false)
assert.equal(isTrustedAppUrl('http://localhost:45678/', base), false)
assert.equal(isTrustedAppUrl('http://127.0.0.1:45678.evil.example/', base), false)
assert.equal(isTrustedAppUrl('https://127.0.0.1:45678/', base), false)
assert.equal(isTrustedAppUrl('javascript:alert(1)', base), false)
assert.equal(isTrustedAppUrl('data:text/html,<script>alert(1)</script>', base), false)
assert.equal(isTrustedAppUrl('about:blank', base), false)
assert.equal(isTrustedAppUrl('', base), false)
assert.equal(isTrustedAppUrl(`${base}/`, ''), false)

assert.equal(isAllowedExternalUrl('https://github.com/Shirakawa-Yuui/Interlude'), true)
assert.equal(isAllowedExternalUrl('https://github.com/Shirakawa-Yuui/Interlude/releases'), true)
assert.equal(isAllowedExternalUrl('http://github.com/Shirakawa-Yuui/Interlude'), false)
assert.equal(isAllowedExternalUrl('https://github.com.evil.example/'), false)
assert.equal(isAllowedExternalUrl('https://github.com@evil.example/'), false)
assert.equal(isAllowedExternalUrl('https://evil.example/github.com'), false)
assert.equal(isAllowedExternalUrl('javascript:alert(1)'), false)
assert.equal(isAllowedExternalUrl('file:///C:/Windows/System32/calc.exe'), false)

// 只允许同源复制纯文本，其他权限与异源请求都拒绝。
assert.equal(isAllowedPermission('clipboard-sanitized-write', base, base), true)
assert.equal(isAllowedPermission('clipboard-read', base, base), false)
assert.equal(isAllowedPermission('media', base, base), false)
assert.equal(isAllowedPermission('clipboard-sanitized-write', 'https://evil.example/', base), false)
assert.equal(isAllowedPermission('clipboard-sanitized-write', `${base}/`, base), true)
assert.equal(isAllowedPermission('clipboard-sanitized-write', '', base), false)

console.log('desktop security tests: OK')
