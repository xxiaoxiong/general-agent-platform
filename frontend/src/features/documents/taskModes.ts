import type { DocumentMode } from '../../api/documents'

export interface DocumentTaskSelection {
  mode: DocumentMode
  profileId?: number
  documentId?: number
  version?: number
  title?: string
}

export const documentTaskLabels: Record<string, string> = {
  general_chat: '普通对话',
  document_analyze: '分析文档',
  profile_extract: '提炼规范',
  document_generate: '生成 Word',
  document_edit: '修改文档',
}

export function documentTaskPayload(selection: DocumentTaskSelection) {
  return {
    task_mode: selection.mode === 'auto' ? undefined : selection.mode,
    document_profile_id: selection.mode === 'document_generate' ? selection.profileId : undefined,
    document_id: selection.mode === 'document_edit' ? selection.documentId : undefined,
    task_options: selection.mode === 'document_edit' && selection.documentId && selection.version
      ? { document_version_no: selection.version }
      : undefined,
  }
}
