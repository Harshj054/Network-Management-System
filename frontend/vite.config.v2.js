import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Second instance config (ports 5000 / 5010) — leaves vite.config.js
// (ports 3000 / 3010) untouched for the other running deployment.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5000,
    strictPort: true,
    // 127.0.0.1:5000 is occupied by the datadog agent, so bind the LAN address only.
    host: '192.168.2.190',
    proxy: {
      '/api/ws': {
        target: 'http://localhost:5010',
        changeOrigin: true,
        ws: true,
      },
      '/api': {
        target: 'http://localhost:5010',
        changeOrigin: true,
      },
    },
  },
})
