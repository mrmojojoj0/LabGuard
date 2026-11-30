import { defineConfig } from 'vitest/config'
import { loadEnv, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const guiCaptureFile = fileURLToPath(new URL('../gui_components.json', import.meta.url))

function guiCaptureSource(): Plugin {
  return {
    name: 'labguard-gui-capture-source',
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0] !== '/gui_components.json') return next()
        void readFile(guiCaptureFile).then((contents) => {
          response.statusCode = 200
          response.setHeader('Content-Type', 'application/json; charset=utf-8')
          response.setHeader('Cache-Control', 'no-store')
          response.end(contents)
        }).catch((error: unknown) => next(error instanceof Error ? error : new Error(String(error))))
      })
    },
    async generateBundle() {
      const contents = await readFile(guiCaptureFile)
      this.emitFile({ type: 'asset', fileName: 'gui_components.json', source: contents })
    },
  }
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '')
  return {
    plugins: [react(), tailwindcss(), guiCaptureSource()],
    server: {
      host: env.LABGUARD_DASHBOARD_HOST || '127.0.0.1',
      port: Number(env.LABGUARD_DASHBOARD_PORT || 5173),
      proxy: {
        '/api': {
          target: env.LABGUARD_API_PROXY_TARGET || 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
      },
    },
    test: { environment: 'jsdom' },
  }
})
