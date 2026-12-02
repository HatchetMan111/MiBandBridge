import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Build landet direkt im Backend-Ordner, damit der Python-Server sie ausliefert.
export default defineConfig({
  plugins: [react()],
  base: './',
  build: {
    outDir: '../mibandbridge/web',
    emptyOutDir: true,
    assetsInlineLimit: 8192,
  },
  server: {
    port: 5199,
    proxy: { '/api': 'http://127.0.0.1:8790' },
  },
});
