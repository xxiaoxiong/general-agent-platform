/**
 * Browser Workspace 状态：绑定当前会话 / Run 的 Agent 浏览器。
 *
 * - 会话由后端管理，组件卸载只断开画面，不关闭服务端 Session；
 * - 用户接管 / 交还是显式控制租约变更，不是前端本地状态；
 * - 页面刷新后重新查询会话并申请新的短期 WebSocket 令牌。
 */
import { onUnmounted, ref, watch } from 'vue'

import { browserApi, type BrowserSessionView } from '@/api/browser'

export function useBrowserSession(
  conversationId: () => number | null,
  runId: () => string | null,
  runStreaming: () => boolean = () => false,
) {
  const session = ref<BrowserSessionView | null>(null)
  const wsUrl = ref('')
  const loading = ref(false)
  const error = ref('')
  const busy = ref(false)
  let pollTimer: number | undefined

  const isUserControlling = () => session.value?.control_owner === 'user'

  async function attachToken(target: BrowserSessionView) {
    session.value = target
    if (target.ws_url) {
      wsUrl.value = target.ws_url
      return
    }
    try {
      const info = await browserApi.streamToken(target.id)
      wsUrl.value = info.ws_url
    } catch (exc: any) {
      wsUrl.value = ''
      error.value = exc?.message || '无法建立浏览器画面连接'
    }
  }

  async function refresh() {
    const convId = conversationId()
    if (!convId) {
      session.value = null
      wsUrl.value = ''
      return
    }
    try {
      // 浏览器页面在 Run 结束后默认保留：按会话查询，优先当前 Run 的会话；
      // 当前 Run 已结束且没有自己的会话时，继续展示会话内仍活动的页面
      // （多轮任务中页面通常由前一轮创建，不能在面板里“消失”）。
      const result = await browserApi.listSessions({ conversation_id: convId })
      const activeSessions = (result.sessions || []).filter(
        (item) => item.status !== 'closed' && item.status !== 'expired' && item.status !== 'failed',
      )
      const active = activeSessions.find((item) => item.run_id === runId())
        || (!runStreaming() ? activeSessions[0] : undefined)
      if (!active) {
        // 没有活动会话时不应保留上一轮/重启瞬间的 5xx 报错，避免面板一直显示红字
        if (!session.value) error.value = ''
        if (session.value) {
          // 指定了 run_id 时，不把上一轮 Run 的旧会话继续显示在当前任务面板里
          if (runId() && session.value.run_id && session.value.run_id !== runId()) {
            session.value = null
            wsUrl.value = ''
            return
          }
          // 会话可能刚被 Run 收尾 / 用户关闭：直接查询一次，避免面板停留在旧画面
          try {
            const current = await browserApi.getSession(session.value.id)
            if (['closed', 'expired', 'failed'].includes(current.status)) {
              session.value = null
              wsUrl.value = ''
            }
          } catch {
            session.value = null
            wsUrl.value = ''
          }
        }
        return
      }
      if (!session.value || session.value.id !== active.id || !wsUrl.value) {
        await attachToken(active)
      } else {
        const currentVersion = Number(session.value.control_lease_version || 0)
        const incomingVersion = Number(active.control_lease_version || 0)
        const merged = { ...session.value, ...active }
        if (Number.isFinite(currentVersion) && incomingVersion < currentVersion) {
          // 轮询响应可能早于 WS 的接管/交还消息返回：旧版本不能覆盖新控制权，
          // 否则“交还”会携带过期版本被后端拒绝，用户误以为已交还。
          merged.control_owner = session.value.control_owner
          merged.control_lease_version = currentVersion
        }
        session.value = merged
      }
      error.value = ''
    } catch (exc: any) {
      const status = Number(exc?.response?.status || 0)
      if (status >= 500) {
        // 后端/浏览器服务重启瞬间的 5xx 属于可恢复状态：提示稍候并继续轮询
        error.value = '浏览器服务正在重启，稍后会自动重连'
      } else {
        error.value = exc?.message || '浏览器会话查询失败'
      }
    }
  }

  async function open(url: string) {
    const convId = conversationId()
    busy.value = true
    error.value = ''
    try {
      const created = await browserApi.createSession({
        conversation_id: convId || undefined,
        run_id: runId() || undefined,
        url: url.trim(),
      })
      await attachToken(created)
      return created
    } catch (exc: any) {
      error.value = exc?.message || '打开网站失败'
      throw exc
    } finally {
      busy.value = false
    }
  }

  async function takeover() {
    if (!session.value) return
    busy.value = true
    try {
      const view = await browserApi.takeover(session.value.id)
      session.value = { ...session.value, ...view }
    } catch (exc: any) {
      error.value = exc?.message || '接管浏览器失败'
    } finally {
      busy.value = false
    }
  }

  async function release() {
    if (!session.value) return
    busy.value = true
    try {
      const view = await browserApi.release(
        session.value.id, session.value.control_lease_version,
      )
      session.value = { ...session.value, ...view }
    } catch (exc: any) {
      error.value = exc?.message || '交还控制权失败'
    } finally {
      busy.value = false
    }
  }

  async function close() {
    if (!session.value) return
    busy.value = true
    try {
      await browserApi.closeSession(session.value.id)
      session.value = null
      wsUrl.value = ''
    } catch (exc: any) {
      error.value = exc?.message || '关闭浏览器失败'
    } finally {
      busy.value = false
    }
  }

  async function attachSessionById(sessionId: string) {
    if (!sessionId) return
    if (session.value?.id === sessionId && wsUrl.value) return
    try {
      const view = await browserApi.getSession(sessionId)
      if (['closed', 'expired', 'failed'].includes(view.status)) return
      await attachToken(view)
      error.value = ''
    } catch {
      // 会话可能仍在创建中 / 已结束：下一次轮询或工具事件会重试
    }
  }

  function startPolling() {
    stopPolling()
    // 浏览器任务对实时性敏感：面板打开期间用短轮询，保证会话创建后 1~2 秒内出现画面
    pollTimer = window.setInterval(() => {
      void refresh()
    }, 1500)
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = undefined
    }
  }

  watch(conversationId, () => {
    session.value = null
    wsUrl.value = ''
    void refresh()
  })

  watch(runId, () => {
    const target = runId()
    if (target && session.value?.run_id && session.value.run_id !== target) {
      // 新一轮任务开始：先清掉上一轮页面，等本轮 browser_* 工具创建会话后再展示
      session.value = null
      wsUrl.value = ''
    }
    void refresh()
  })

  onUnmounted(stopPolling)

  return {
    session,
    wsUrl,
    loading,
    error,
    busy,
    isUserControlling,
    refresh,
    open,
    takeover,
    release,
    close,
    attachSessionById,
    startPolling,
    stopPolling,
  }
}
