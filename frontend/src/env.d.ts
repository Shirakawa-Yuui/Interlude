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
    checkUpdate: () => Promise<{ currentVersion: string; latestVersion: string; available: boolean; channel: string }>
    openRepository: () => Promise<boolean>
    getPathForFile?: (file: File) => string
  }
}
