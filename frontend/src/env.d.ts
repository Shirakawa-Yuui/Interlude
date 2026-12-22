/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<{}, {}, any>
  export default component
}

interface Window {
  mujian?: {
    pickFolder: (title?: string) => Promise<string | null>
    pickFile?: (title?: string, filters?: Array<{ name: string; extensions: string[] }>) => Promise<string | null>
    getAppInfo: () => Promise<{ version: string; platform: string; desktop: boolean; dataDir?: string }>
    checkUpdate: () => Promise<{ currentVersion: string; latestVersion: string; available: boolean; channel: string; changedComponents: string[]; totalBytes: number }>
    downloadUpdate: () => Promise<{ ready: boolean; toVersion: string; downloadedComponents: string[] }>
    installUpdate: () => Promise<{ started: boolean }>
    rollbackUpdate: () => Promise<{ started: boolean }>
    getUpdateState: () => Promise<{ status: string; version?: string; fromVersion?: string; message?: string; rollbackAvailable: boolean; ready: boolean }>
    onUpdateProgress?: (callback: (progress: { phase: string; component?: string; index?: number; total?: number }) => void) => () => void
  }
}
