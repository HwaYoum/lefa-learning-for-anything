import { defineConfig } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const port = 8270
const baseURL = `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: './test/e2e',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  workers: 1,
  use: {
    baseURL,
    channel: process.env.LEFA_E2E_CHANNEL,
    viewport: { width: 1440, height: 900 },
    actionTimeout: 15_000,
    screenshot: 'only-on-failure',
  },
  webServer: {
    command: `uv run --locked --no-sync python -m src.api --demo --port ${port}`,
    cwd: root,
    url: `${baseURL}/api/courses`,
    reuseExistingServer: false,
    env: {
      LEFA_DATA_DIR: join(root, '.lefa', 'web-e2e', randomUUID()),
      PYTHON_DOTENV_DISABLED: '1',
      LANGSMITH_TRACING: 'false',
    },
  },
})
