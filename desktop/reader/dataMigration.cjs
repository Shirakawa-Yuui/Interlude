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

/** V1.0.3：把便携数据库/作品库从 electron 子目录上移到 InterludeData\reader-data。 */
function migrateReaderData(exeDir, log = () => {}) {
  const runtime = path.join(exeDir, 'InterludeData')
  const oldDir = path.join(runtime, 'electron', 'reader-data')
  const target = path.join(runtime, 'reader-data')
  if (fs.existsSync(target)) return { migrated: false, reason: 'target-exists', target }
  if (!fs.existsSync(oldDir) || !fs.statSync(oldDir).isDirectory()) return { migrated: false, reason: 'no-old-data', target }
  const staging = path.join(runtime, `.reader-data-migrating-${process.pid}`)
  try {
    fs.mkdirSync(runtime, { recursive: true })
    try {
      fs.renameSync(oldDir, target)
    } catch (renameError) {
      log(`rename reader-data failed, copy fallback: ${renameError && renameError.message || renameError}`)
      fs.rmSync(staging, { recursive: true, force: true })
      fs.cpSync(oldDir, staging, { recursive: true })
      fs.renameSync(staging, target)
      try { fs.rmSync(oldDir, { recursive: true, force: true }) } catch (e) { log(`reader-data cleanup failed: ${e && e.message || e}`) }
    }
    log(`migrated reader data: ${oldDir} -> ${target}`)
    return { migrated: true, source: oldDir, target }
  } catch (e) {
    log(`migrate reader data failed: ${e && e.stack || e}`)
    try { fs.rmSync(staging, { recursive: true, force: true }) } catch {}
    return { migrated: false, reason: 'error', error: String(e && e.message || e), source: oldDir, target }
  }
}

module.exports = { migratePortableData, migrateReaderData }
