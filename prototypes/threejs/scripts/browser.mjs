// Chrome を GPU (Metal) 有効のヘッドレスで起動し、Vite 開発サーバーを同一プロセスで立てる
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { createServer } from 'vite';

export const HERE = resolve(dirname(fileURLToPath(import.meta.url)), '..'), ROOT = resolve(HERE, '../..');

export async function launch() {
  const server = await createServer({ root: HERE, configFile: resolve(HERE, 'vite.config.js'), logLevel: 'error', server: { port: 0, host: '127.0.0.1', watch: null, hmr: false } });
  await server.listen();
  const args = ['--ignore-gpu-blocklist', '--enable-gpu', ...(process.platform === 'darwin' ? ['--use-angle=metal'] : [])];
  const opts = process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' };
  let browser;
  try { browser = await chromium.launch({ ...opts, args }); } catch (e) { await server.close(); throw new Error(`Chrome を起動できません。CHROME_PATH で実行ファイルを指定してください。\n${e.message}`); }
  const base = `http://127.0.0.1:${server.httpServer.address().port}`;
  /** block: 読み込みを 404 にする URL の glob（欠落時の挙動の確認用） / setup: 開く前にページへ施す準備 */
  const open = async (path, size, block, setup) => {
    const page = await browser.newPage({ viewport: size, deviceScaleFactor: 1 }), errors = [];
    if (block) await page.route(block, (r) => r.fulfill({ status: 404 }));
    await setup?.(page);
    page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') errors.push(m.text()); });
    page.on('pageerror', (e) => errors.push(String(e)));
    await page.goto(base + path);
    await page.waitForFunction(() => document.documentElement.dataset.ready, null, { timeout: 120000 }).catch((e) => { throw new Error(`${e.message}\n${errors.join('\n')}`); });
    return { page, errors };
  };
  return { open, base, close: async () => { await browser.close(); await server.close(); } };
}
