import { existsSync, readFileSync } from 'node:fs';
import { defineConfig } from 'vite';

// Keep the artwork separate so a checkout without brand/ also builds cleanly.
const branded = existsSync('brand/video-stager.svg');
const artwork = {
  name: 'app-artwork',
  transformIndexHtml: {
    order: 'pre',
    handler(html) {
      if (!branded) return html.replace(/<(?:link|img) data-logo\b[^>]*>/g, '');
    }
  },
  generateBundle() {
    if (branded) this.emitFile({
      type: 'asset', fileName: 'licenses/LOGO-LICENSE.md', source: readFileSync('LOGO-LICENSE.md')
    });
  }
};

export default defineConfig({
  base: '/Video-Stager/',
  plugins: [artwork],
  build: { rollupOptions: { input: ['index.html', 'legacy/index.html'] } },
  worker: { format: 'es' },
  optimizeDeps: { exclude: ['@ffmpeg/ffmpeg'] }
});
