import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import license from 'rollup-plugin-license'
import { defineConfig } from 'vitest/config'

// The backend `pnpm dev` proxies /api, sockets included, and the SDK's docs to: an anvil-web started as the README says.
const BACKEND = process.env.ANVIL_WEB_BACKEND ?? 'http://127.0.0.1:8026'

// The fonts the page bundles, each a package of @fontsource-variable, under the SIL Open Font License.
const FONTS = ['geist', 'geist-mono']

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    // The packages bundled into the page are MIT and the like, whose notices have to travel with it.
    license({ thirdParty: { output: fileURLToPath(new URL('./dist/THIRD_PARTY_NOTICES.txt', import.meta.url)) } }),
    // The fonts come in through CSS, where that plugin does not look.
    {
      name: 'font-licenses',
      generateBundle() {
        for (const font of FONTS) {
          const source = readFileSync(new URL(`./node_modules/@fontsource-variable/${font}/LICENSE`, import.meta.url))
          this.emitFile({ type: 'asset', fileName: `FONT_LICENSE_${font}.txt`, source })
        }
      },
    },
  ],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  server: { proxy: { '/api': { target: BACKEND, ws: true }, '/sdk-docs': BACKEND } },
  // three.js is a chunk of its own, loaded by the robot view alone. Source maps without the comment that points a
  // browser at them, and without the source itself, as the libraries' debug files are: build.sh uploads them to Sentry
  // and leaves them out of the wheel.
  build: {
    chunkSizeWarningLimit: 700,
    sourcemap: 'hidden',
    rolldownOptions: { output: { sourcemapExcludeSources: true } },
  },
  test: { include: ['src/**/*.test.ts'] },
})
