import { createReadStream, cpSync, existsSync, mkdirSync, statSync, writeFileSync } from 'node:fs';
import { dirname, extname, join, normalize, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import { AUDIO_SOURCES } from './src/audio.js';

const HERE = dirname(fileURLToPath(import.meta.url)), ROOT = resolve(HERE, '../..');
const SCENE_ID = process.env.SCENE_ID ?? '01_dawn_cape';
// 共通データは複製せずリポジトリの正本を配信する（build 時だけ dist へコピー）
const MOUNTS = { '/scene/': join(ROOT, 'scenes', SCENE_ID), '/audio/': join(ROOT, 'outputs/audio_preview') };
const TYPES = { '.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg', '.glb': 'model/gltf-binary', '.wav': 'audio/wav' };

// 任意のプレビュー音声の一覧。無ければ空配列（404 にしない）。v は差し替え時に古いキャッシュを使わないための更新時刻
const audioFiles = () => AUDIO_SOURCES.map((s) => s.file).filter((f) => existsSync(join(MOUNTS['/audio/'], f)));
const audioIndex = () => JSON.stringify(audioFiles().map((file) => ({ file, v: Math.round(statSync(join(MOUNTS['/audio/'], file)).mtimeMs) })));
const USED = ['scene_spec.json', 'camera_path.json', 'terrain', 'assets', 'textures']; // textures は任意（無ければ手続きテクスチャで動く）

function serve(req, res, next) {
  const path = decodeURIComponent(req.url.split('?')[0]), mount = Object.keys(MOUNTS).find((m) => path.startsWith(m));
  if (path === '/audio/index.json') { res.setHeader('Content-Type', 'application/json'); return res.end(audioIndex()); }
  if (!mount) return next();
  const file = normalize(join(MOUNTS[mount], path.slice(mount.length)));
  if (!file.startsWith(MOUNTS[mount]) || !existsSync(file) || !statSync(file).isFile()) { res.statusCode = 404; return res.end(); }
  const { size } = statSync(file), range = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '');
  res.setHeader('Content-Type', TYPES[extname(file)] ?? 'application/octet-stream');
  res.setHeader('Accept-Ranges', 'bytes');
  let start = 0, end = size - 1;
  if (range) { // 音声のシークに必要
    start = range[1] ? +range[1] : Math.max(0, size - +range[2]);
    end = range[1] && range[2] ? Math.min(+range[2], size - 1) : size - 1;
    if (start > end) { res.statusCode = 416; return res.end(); }
    res.statusCode = 206;
    res.setHeader('Content-Range', `bytes ${start}-${end}/${size}`);
  }
  res.setHeader('Content-Length', end - start + 1);
  if (req.method === 'HEAD') return res.end();
  createReadStream(file, { start, end }).pipe(res);
}

export default defineConfig({
  base: './',
  build: { chunkSizeWarningLimit: 1200, rollupOptions: { input: { main: join(HERE, 'index.html'), viewer: join(HERE, 'viewer.html') } } },
  plugins: [{
    name: 'shared-scene',
    configureServer: (s) => { s.middlewares.use(serve); },
    closeBundle() {
      const out = (p) => join(HERE, 'dist', p);
      for (const f of USED) if (f !== 'textures' || existsSync(join(MOUNTS['/scene/'], f))) cpSync(join(MOUNTS['/scene/'], f), out(`scene/${f}`), { recursive: true });
      mkdirSync(out('audio'), { recursive: true });
      for (const f of audioFiles()) cpSync(join(MOUNTS['/audio/'], f), out(`audio/${f}`));
      writeFileSync(out('audio/index.json'), audioIndex());
    },
  }],
});
