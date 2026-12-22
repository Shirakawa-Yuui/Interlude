import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 生产构建注入的 CSP。脚本只允许同源打包产物；样式保留 unsafe-inline（Vue/ECharts 动态样式）。
const PRODUCTION_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join('; ')

export default defineConfig({
  plugins: [
    vue(),
    {
      name: 'interlude-build-csp',
      apply: 'build',
      transformIndexHtml(html: string) {
        return html.replace(
          '</head>',
          `    <meta http-equiv="Content-Security-Policy" content="${PRODUCTION_CSP}" />\n  </head>`,
        )
      },
    },
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8765',
    },
  },
  build: {
    outDir: fileURLToPath(new URL('../src/mujian/web_dist', import.meta.url)),
    emptyOutDir: true,
    chunkSizeWarningLimit: 1400,
  },
})
