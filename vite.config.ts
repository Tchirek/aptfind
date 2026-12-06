import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { defineConfig } from 'vitest/config';

/**
 * 仅开发服务器：接收 tools/amap.html 采集到的高德数据，写进 pipeline/raw/amap/
 * 或 pipeline/raw/<site>/amap/。生产构建里不存在这个接口。
 */
function collectPlugin(): Plugin {
  const root = resolve(import.meta.dirname, 'pipeline/raw');
  return {
    name: 'jianguang-collect',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use('/__collect', (req, res) => {
        const url = new URL(req.url ?? '', 'http://x');
        const name = url.searchParams.get('name') ?? '';
        const site = url.searchParams.get('site') ?? '';
        if (req.method !== 'POST' || !/^[\w-]+$/.test(name) || !/^[a-z0-9-]*$/.test(site)) {
          res.statusCode = 400;
          res.end();
          return;
        }
        const dir =
          site && site !== 'shizishan' ? resolve(root, site, 'amap') : resolve(root, 'amap');
        const chunks: Buffer[] = [];
        req.on('data', (c: Buffer) => chunks.push(c));
        req.on('end', () => {
          mkdirSync(dir, { recursive: true });
          writeFileSync(resolve(dir, `${name}.json`), Buffer.concat(chunks));
          res.end('ok');
        });
      });
    },
  };
}

export default defineConfig({
  // Qoder Sites 是纯静态托管，用相对路径，部署到任意子路径都能打开
  base: './',
  plugins: [react(), collectPlugin()],
  worker: { format: 'es' },
  // 部署包不带 source map（约 8 MB），排查线上问题时临时打开
  build: { target: 'es2023', sourcemap: false },
  test: {
    include: ['src/**/*.test.ts', 'scripts/**/*.test.ts'],
  },
});
