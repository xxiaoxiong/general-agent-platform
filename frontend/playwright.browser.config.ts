import { defineConfig } from '@playwright/test'

/**
 * Browser Agent Runtime 真实浏览器 E2E：访问已部署栈（默认 http://localhost），
 * 不启动开发服务器。需要 E2E_USERNAME / E2E_PASSWORD，以及已启用的
 * COMPUTER_RUNTIME_ENABLED / BROWSER_AGENT_ENABLED 与 ready 的项目 Computer。
 *
 * 运行：E2E_USERNAME=... E2E_PASSWORD=... npm run test:e2e:browser
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: 'browser-agent.spec.ts',
  timeout: 180_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://localhost',
    viewport: { width: 1440, height: 900 },
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    ignoreHTTPSErrors: true,
    channel: (process.env.PLAYWRIGHT_CHANNEL as 'msedge' | 'chrome' | undefined) || 'msedge',
  },
})
