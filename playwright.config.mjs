import { defineConfig } from '@playwright/test';
import os from 'node:os';
import path from 'node:path';
export default defineConfig({
  testDir: './tests/browser',
  workers: 1,
  timeout: 15000,
  reporter: 'list',
  outputDir: process.env.PMV_BROWSER_OUTPUT || path.join(os.tmpdir(), 'pmv-browser-results'),
  use: { headless: true, channel: process.env.PMV_BROWSER_CHANNEL || undefined, viewport: {width: 1280, height: 800} },
});
