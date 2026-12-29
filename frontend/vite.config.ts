import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { version } from '../desktop/package.json';

export default defineConfig({
  plugins: [react()],
  base: './',
  define: { __HS_DESKTOP_VERSION__: JSON.stringify(version) },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8765',
        changeOrigin: true,
      },
      '/hs-art': {
        target: 'https://art.hearthstonejson.com/v1',
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/hs-art/, ''),
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
  },
});
