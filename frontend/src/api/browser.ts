// Browser Automation API（Agent 公网浏览器：会话 / 控制权 / 画面 / 下载）
import { createRequest } from '@/utils/request'

const request = createRequest('/api/v2')

export interface BrowserTab {
  tab_id: string
  url: string
  title: string
  active: boolean
  ready: boolean
}

export interface BrowserSessionView {
  id: string
  mode: string
  status: string
  run_id?: string | null
  project_id?: number | null
  workspace_id?: number | null
  sandbox_id?: number | null
  sandbox_generation?: number | null
  current_url: string
  current_title: string
  control_owner: 'none' | 'agent' | 'user'
  control_lease_version: number
  control_lease_expires_at?: string | null
  active_tab_id: string
  tabs: BrowserTab[]
  expires_at?: string | null
  keep_open: boolean
  generation: number
  token?: string
  ws_url?: string
}

export interface BrowserDownloadInfo {
  id?: number
  filename: string
  size: number
  mime: string
  sha256: string
  path: string
  download_url: string
  created_at?: string | null
}

export interface BrowserSessionCreatePayload {
  run_id?: string | null
  conversation_id?: number | null
  url?: string
  viewport_width?: number
  viewport_height?: number
  ttl_seconds?: number
  keep_open?: boolean
}

export const browserApi = {
  createSession(payload: BrowserSessionCreatePayload) {
    return request.post<any, BrowserSessionView>('/browser/sessions', payload)
  },
  listSessions(params: { run_id?: string; conversation_id?: number }) {
    return request.get<any, { sessions: BrowserSessionView[] }>('/browser/sessions', { params })
  },
  getSession(sessionId: string) {
    return request.get<any, BrowserSessionView>(`/browser/sessions/${sessionId}`)
  },
  streamToken(sessionId: string) {
    return request.post<any, { session_id: string; token: string; ws_url: string }>(
      `/browser/sessions/${sessionId}/stream-token`,
    )
  },
  closeSession(sessionId: string) {
    return request.delete<any, { status: string }>(`/browser/sessions/${sessionId}`)
  },
  takeover(sessionId: string) {
    return request.post<any, BrowserSessionView>(`/browser/sessions/${sessionId}/control`, {
      action: 'takeover',
    })
  },
  release(sessionId: string, leaseVersion: number) {
    return request.post<any, BrowserSessionView>(`/browser/sessions/${sessionId}/control`, {
      action: 'release', lease_version: leaseVersion,
    })
  },
  activateTab(sessionId: string, tabId: string) {
    return request.post<any, { active_tab_id: string; tabs: BrowserTab[] }>(
      `/browser/sessions/${sessionId}/tabs/${tabId}/activate`,
    )
  },
  listDownloads(sessionId: string) {
    return request.get<any, { downloads: BrowserDownloadInfo[] }>(
      `/browser/sessions/${sessionId}/downloads`,
    )
  },
  downloadFile(sessionId: string, downloadId: number) {
    return request.get<any, Blob>(
      `/browser/sessions/${sessionId}/downloads/${downloadId}`,
      { responseType: 'blob' },
    )
  },
}
