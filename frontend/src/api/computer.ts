// Persistent Computer Runtime API（状态 / 能力 / 控制权 / 网关票据）
import { createRequest } from '@/utils/request'

const request = createRequest('/api/v2')

export interface ComputerCapabilityState {
  status: 'available' | 'unavailable' | 'unknown'
  version?: string
  error?: string
  probed_at?: string | null
}

export interface ComputerCapabilities {
  declared?: Record<string, boolean>
  available?: Record<string, ComputerCapabilityState>
  healthy?: Record<string, ComputerCapabilityState>
  probed_at?: string | null
  health?: string
}

export interface ComputerControlState {
  controller_type: 'none' | 'agent' | 'user'
  controller_id?: string | null
  lease_token: number
  status: string
  expires_at?: string | null
  sandbox_id?: number | null
  sandbox_generation?: number | null
}

export interface ComputerSnapshot {
  workspace_id: number
  sandbox_id?: number | null
  sandbox_generation?: number | null
  template: {
    name: string
    version?: number | null
    image: string
    image_digest?: string
  }
  observed_state: string
  runtime_health: string
  container_ready: boolean
  capabilities: ComputerCapabilities
  last_probe_at?: string | null
  control?: ComputerControlState
}

export interface ComputerTicket {
  ticket: string
  ticket_id: string
  purpose: 'browser' | 'desktop' | 'terminal'
  expires_at: string
  ttl_seconds: number
  sandbox_id: number
  sandbox_generation: number
  gateway_path: string
}

export interface ComputerTerminal {
  session_id: string
  terminal_path: string
  sandbox_id: number
  sandbox_generation: number
  gateway_purpose: string
}

export interface ComputerWakeResult {
  woken: boolean
  invalidated_sessions: string[]
  snapshot: ComputerSnapshot
}

export const computerApi = {
  get: (workspaceId: number) =>
    request.get<any, ComputerSnapshot>(`/computer/workspaces/${workspaceId}`),
  probe: (workspaceId: number) =>
    request.post<any, ComputerCapabilities>(
      `/computer/workspaces/${workspaceId}/probe`,
    ),
  runCommand: (
    workspaceId: number,
    data: { command: string; working_directory?: string; timeout_seconds?: number },
  ) =>
    request.post<any, {
      status: string
      exit_code?: number | null
      stdout: string
      stderr: string
      truncated: boolean
    }>(`/computer/workspaces/${workspaceId}/commands`, data),
  browser: (workspaceId: number) =>
    request.get<any, Record<string, any>>(`/computer/workspaces/${workspaceId}/browser`),
  desktop: (workspaceId: number) =>
    request.get<any, Record<string, any>>(`/computer/workspaces/${workspaceId}/desktop`),
  terminal: (workspaceId: number) =>
    request.get<any, ComputerTerminal>(`/computer/workspaces/${workspaceId}/terminal`),
  wake: (workspaceId: number) =>
    request.post<any, ComputerWakeResult>(
      `/computer/workspaces/${workspaceId}/wake`, {},
    ),
  issueTicket: (workspaceId: number, purpose: 'browser' | 'desktop' | 'terminal') =>
    request.post<any, ComputerTicket>(
      `/computer/workspaces/${workspaceId}/access-tickets`,
      { purpose, ttl_seconds: 120 },
    ),
  control: (workspaceId: number) =>
    request.get<any, ComputerControlState>(
      `/computer/workspaces/${workspaceId}/control`,
    ),
  takeover: (workspaceId: number) =>
    request.post<any, ComputerControlState>(
      `/computer/workspaces/${workspaceId}/control/takeover`, {},
    ),
  release: (workspaceId: number, leaseToken: number) =>
    request.post<any, ComputerControlState>(
      `/computer/workspaces/${workspaceId}/control/release`,
      { lease_token: leaseToken },
    ),
}

export function computerGatewayUrl(ticket: ComputerTicket, path: string): string {
  const clean = path.replace(/^\/+/, '')
  return `${ticket.gateway_path}/${clean}?ticket=${encodeURIComponent(ticket.ticket)}`
}
