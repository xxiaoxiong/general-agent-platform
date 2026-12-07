/**
 * Browser Agent Runtime 真实浏览器 E2E（已部署栈 + Workspace Computer 内 Chromium）。
 *
 * 前置：
 * - E2E_USERNAME / E2E_PASSWORD（可登录账号）
 * - 后端 `COMPUTER_RUNTIME_ENABLED=true`、目标项目 Computer 已 ready，
 *   且 `BROWSER_AGENT_ENABLED=true`
 * - 可选 E2E_BROWSER_URL（默认 https://example.com）
 *
 * 覆盖：Agent 浏览器会话创建 → 面板画面 → 用户接管 → 交还 Agent →
 * 页面刷新后恢复会话 → 关闭会话。
 * Sandbox Preview 兼容性由 `sandbox-preview.spec.ts` 单独覆盖。
 */
import { expect, test, type APIRequestContext } from '@playwright/test'

const USERNAME = process.env.E2E_USERNAME || ''
const PASSWORD = process.env.E2E_PASSWORD || ''
const ACCESS_TOKEN = process.env.E2E_ACCESS_TOKEN || ''
const API_BASE = process.env.E2E_API_BASE || process.env.E2E_BASE_URL || 'http://localhost'
const TARGET_URL = process.env.E2E_BROWSER_URL || 'https://example.com'

async function login(request: APIRequestContext): Promise<string> {
  if (ACCESS_TOKEN) return ACCESS_TOKEN
  const response = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { username: USERNAME, password: PASSWORD },
  })
  expect(response.ok(), `登录失败: ${response.status()} ${await response.text()}`).toBeTruthy()
  return (await response.json()).access_token as string
}

async function openBrowserPane(page: import('@playwright/test').Page, conversationTitle: string) {
  await page.getByRole('button', { name: conversationTitle, exact: true }).first().click()
  await expect(page.getByRole('button', { name: 'Agent 浏览器' })).toBeVisible()
  await page.getByRole('button', { name: 'Agent 浏览器' }).click()
  await expect(page.locator('.browser-task-pane')).toBeVisible()
}

test('Agent 浏览器：画面 / 接管 / 交还 / 刷新恢复 / 关闭', async ({ page, request }) => {
  test.skip(!ACCESS_TOKEN && (!USERNAME || !PASSWORD), '需要 E2E_ACCESS_TOKEN 或 E2E_USERNAME / E2E_PASSWORD')
  test.setTimeout(180_000)

  const token = await login(request)
  const headers = { Authorization: `Bearer ${token}` }
  const title = `E2E Browser ${Date.now()}`

  const conversation = await request.post(`${API_BASE}/api/v2/conversations`, {
    headers, data: { title },
  })
  expect(conversation.ok(), await conversation.text()).toBeTruthy()
  const conversationId = (await conversation.json()).id as number

  const created = await request.post(`${API_BASE}/api/v2/browser/sessions`, {
    headers,
    data: { conversation_id: conversationId, url: TARGET_URL, keep_open: true },
  })
  if (created.status() === 503 || created.status() === 403) {
    test.skip(true, 'Computer 浏览器未启用（BROWSER_AGENT_ENABLED / Computer ready）')
  }
  expect(created.ok(), await created.text()).toBeTruthy()
  const session = await created.json()
  const sessionId = session.id as string
  expect(session.ws_url).toContain(`/api/v2/browser/sessions/${sessionId}/stream`)

  try {
    await page.addInitScript((accessToken: string) => {
      localStorage.setItem('access_token', accessToken)
      localStorage.setItem('refresh_token', '')
    }, token)
    await page.goto('/')
    await openBrowserPane(page, title)

    // 画面与当前地址（真实 JPEG 帧由 canvas 接收，不依赖 DOM 文本）
    await expect(page.locator('.browser-task-pane canvas')).toBeVisible({ timeout: 60_000 })
    await expect(page.locator('.browser-task-pane .sbv-overlay')).toHaveCount(0, {
      timeout: 60_000,
    })
    await expect(page.locator('.bt-url')).toContainText(
      TARGET_URL.replace(/^https?:\/\//, '').split('/')[0], { timeout: 60_000 },
    )

    // 用户接管 → 交还
    await page.getByRole('button', { name: '接管浏览器' }).click()
    await expect(page.locator('.browser-status')).toContainText('用户接管中')
    await page.getByRole('button', { name: '交还 Agent' }).click()
    await expect(page.locator('.browser-status')).not.toContainText('用户接管中')

    // 页面刷新后重新查询会话并恢复画面
    await page.reload()
    await openBrowserPane(page, title)
    await expect(page.locator('.browser-task-pane canvas')).toBeVisible({ timeout: 60_000 })

    // 关闭会话
    await page.getByRole('button', { name: '关闭会话' }).click()
    await expect(page.locator('.browser-task-pane .btp-start')).toBeVisible()
  } finally {
    await request.delete(`${API_BASE}/api/v2/browser/sessions/${sessionId}`, { headers })
  }
})
