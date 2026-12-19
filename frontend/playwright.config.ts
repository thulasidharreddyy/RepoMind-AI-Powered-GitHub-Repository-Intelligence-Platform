import crypto from 'node:crypto'
import os from 'node:os'
import path from 'node:path'
import { defineConfig } from '@playwright/test'

if (!process.env.REPOMIND_E2E_RUN_ID) {
  process.env.REPOMIND_E2E_RUN_ID = `${Date.now().toString(36)}_${crypto.randomBytes(6).toString('hex')}`
}
const runId = process.env.REPOMIND_E2E_RUN_ID
if (!process.env.REPOMIND_E2E_STATE_FILE) {
  process.env.REPOMIND_E2E_STATE_FILE = path.join(os.tmpdir(), `repomind-p12-state-${runId}.json`)
}

export default defineConfig({
  testDir: './e2e',
  testMatch: /.*\.spec\.ts/,
  outputDir: path.join(os.tmpdir(), `repomind-playwright-results-${runId}`),
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: {
    timeout: 20_000,
  },
  reporter: [['list']],
  globalSetup: './e2e/global-setup.mjs',
  globalTeardown: './e2e/global-teardown.mjs',
  use: {
    channel: 'chrome',
    headless: true,
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
})
