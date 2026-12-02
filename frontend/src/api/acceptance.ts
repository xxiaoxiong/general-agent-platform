/**
 * 验收契约 / 缺陷 API（/api/v2/acceptance）：
 * 对话内展示任务契约、测试统计、质量门禁与缺陷列表。
 */
import { createRequest } from '@/utils/request'

const request = createRequest('/api/v2')

export interface AcceptanceContractBrief {
  id: number
  project_id: number
  task_key: string
  name: string
  status: string
  run_id: string | null
  source_digest: string | null
  test_version: string | null
  frozen_at: string | null
  created_at: string | null
}

export interface AcceptanceGate {
  contract_id: number
  task_key: string
  project_id: number
  status: string
  counts: Record<string, number>
  required_total: number
  required_passed: number
  blocked_requirements: string[]
  failed_requirements: string[]
  severe_unexplained_defects: string[]
  failures: string[]
  source_digest: string | null
  test_version: string | null
  run_id: string | null
}

export interface DefectBrief {
  defect_id: string
  project_id: number
  contract_id: number | null
  severity: string
  category: string
  title: string
  status: string
  repair_attempts: number
  regression_results: Record<string, any>
}

export const acceptanceApi = {
  contracts: (projectId: number) =>
    request.get<any, { items: AcceptanceContractBrief[] }>(
      '/acceptance/contracts', { params: { project_id: projectId } },
    ),
  gate: (contractId: number) =>
    request.get<any, AcceptanceGate>(`/acceptance/contracts/${contractId}/gate`),
  defects: (projectId: number) =>
    request.get<any, { items: DefectBrief[] }>(
      '/acceptance/defects', { params: { project_id: projectId } },
    ),
}
