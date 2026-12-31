import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // The Markdown entity decoder needs its DOM-free entry in export workers.
  resolve: { conditions: ['module', 'worker', 'browser', 'development|production'] },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
})
