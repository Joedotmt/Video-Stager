import { defineConfig } from 'vite';
export default defineConfig({
  base: '/Video-Stager/',
  build: { rollupOptions: { input: ['index.html', 'legacy/index.html'] } },
  worker: { format: 'es' },
  optimizeDeps: { exclude: ['@ffmpeg/ffmpeg'] }
});
