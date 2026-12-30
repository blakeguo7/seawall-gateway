import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// `npm run dev` shows the page with a gateway that runs on port 8000.
const gateway = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 },
  server: { proxy: { '/api': gateway, '/v1': gateway } },
})
