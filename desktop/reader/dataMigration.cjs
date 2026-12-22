const fs = require('node:fs')
const path = require('node:path')

/** V1.0：把旧便携数据目录 MujianReaderData 迁移到 InterludeData（只迁移一次）。 */
function migratePortableData(exeDir, log = () => {}) {
  const target = path.join(exeDir, 'InterludeData')
  if (fs.existsSync(target)) return { migrated: false, reason: 'target-exists', target }
  const parent = path.dirname(exeDir)
  const candidates = [
    path.join(exeDir, 'MujianReaderData'),
    path.join(parent, 'MujianReader-win32-x64', 'MujianReaderData'),
    path.join(parent, 'MujianReaderData'),
  ]
  for (const source of candidates) {
    if (!fs.existsSync(source) || !fs.statSync(source).isDirectory()) continue
    const staging = path.join(exeDir, `.InterludeData-migrating-${process.pid}`)
    try {
      fs.rmSync(staging, { recursive: true, force: true })
      fs.cpSync(source, staging, { recursive: true })
      fs.renameSync(staging, target)
      try { fs.rmSync(source, { recursive: true, force: true }) } catch (e) { log(`migrate cleanup failed: ${e && e.message || e}`) }
      log(`migrated portable data: ${source} -> ${target}`)
      return { migrated: true, source, target }
    } catch (e) {
      log(`migrate portable data failed: ${e && e.stack || e}`)
      try { fs.rmSync(staging, { recursive: true, force: true }) } catch {}
      return { migrated: false, reason: 'error', error: String(e && e.message || e), source, target }
    }
  }
  return { migrated: false, reason: 'no-old-data', target }
}

module.exports = { migratePortableData }
