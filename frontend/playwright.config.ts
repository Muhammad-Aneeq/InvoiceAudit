import { defineConfig } from '@playwright/test'

// E2E runs against the FastAPI server serving the BUILT frontend (dist/), in
// stub-extractor mode: real HTTP, real pipeline, real validator and router —
// scripted extraction, so no API key and zero spend.
export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  use: {
    baseURL: 'http://127.0.0.1:8043',
  },
  webServer: {
    command: 'uv run python -m invoiceaudit serve',
    cwd: '..',
    port: 8043,
    reuseExistingServer: false,
    env: { INVOICEAUDIT_STUB_EXTRACTOR: '1' },
    timeout: 30_000,
  },
})
