/**
 * 会话附件、右侧临时文件预览与工作目录文件面板：
 * - 附件上传即写入会话工作区（uploads/），随消息告知模型读取；
 * - 点文件名 → 右侧预览（对齐 Trae），可关闭 / 下载；
 * - 文件面板列出当前工作目录文件（Codex 式），点击预览，可打包下载。
 */
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { conversationApi, type PreviewContent } from '@/api/conversations'
import { requireZipSignature, saveBlob } from '@/api/artifacts'
import { filePreviewError } from '@/features/preview/previewError'
import type { PreviewState } from './chatDisplay'
import type { WorkspaceState } from './chatState'
import type { useChatWorkspace } from './useChatWorkspace'

export function useFileAttachments(
  st: WorkspaceState,
  chat: ReturnType<typeof useChatWorkspace>,
) {
  /** 同一文件的预览请求序号：强制刷新或关闭后丢弃过期响应 */
  const previewSequence = new Map<string, number>()

  async function uploadAttachments(files: File[]) {
    st.uploading.value += files.length
    try {
      const conv = await chat.ensureConversation()
      const results = await Promise.allSettled(files.map(async (file) => {
        const res = await conversationApi.uploadFile(conv.id, file)
        if (st.currentConversation.value?.id !== conv.id || st.inactive.value) return
        st.attachments.value.push({ ...res, previewUrl: st.isImageName(res.name) ? st.attachmentUrl(file) : undefined })
      }))
      const completeCount = results.filter((result) => result.status === 'fulfilled').length
      if (completeCount && st.currentConversation.value?.id === conv.id) ElMessage.success(`已上传 ${completeCount} 个附件`)
      if (completeCount) st.noteWorkspaceChange()
    } catch { /* 错误提示已由请求层统一弹出 */ }
    finally {
      st.uploading.value -= files.length
    }
  }

  async function removeAttachment(i: number) {
    const a = st.attachments.value[i]
    st.attachments.value.splice(i, 1)
    st.releaseAttachmentUrl(a?.previewUrl)
    if (st.currentConversation.value && a) {
      conversationApi.deleteFile(st.currentConversation.value.id, a.name).catch(() => {})
    }
  }

  function findPreviewTab(path: string) {
    return st.previewTabs.value.find((tab) => tab.path === path)
  }

  function patchPreviewTab(path: string, patch: Partial<PreviewState>) {
    const index = st.previewTabs.value.findIndex((tab) => tab.path === path)
    if (index < 0) return
    st.previewTabs.value[index] = { ...st.previewTabs.value[index], ...patch }
  }

  /** 激活已打开的预览页签 */
  function activatePreviewTab(path: string) {
    if (findPreviewTab(path)) st.activePreviewPath.value = path
  }

  /**
   * 打开右侧预览（path 为工作区相对路径；name 为展示名）。
   * 同一文件复用页签；不同文件追加页签，点击页签切换。
   */
  async function openPreview(path: string, name?: string, options: { force?: boolean } = {}) {
    const conv = st.currentConversation.value
    if (!conv || !path) return
    st.documentPreview.value = null
    st.browserPaneOpen.value = false
    // 工具历史会指向抽取副本。用户点击 Word 时直接查看原文件版式。
    const originalWord = /\.docx\.extracted\.txt$/i.test(path)
    const tabPath = originalWord ? path.slice(0, -'.extracted.txt'.length) : path
    let sourcePath = tabPath
    const display = (originalWord ? name?.replace(/\.extracted\.txt$/i, '') : name)
      || tabPath.replace(/\\/g, '/').split('/').filter(Boolean).pop() || tabPath
    const existing = findPreviewTab(tabPath)
    if (existing && !options.force) {
      st.activePreviewPath.value = tabPath
      return
    }
    if (existing) {
      if (existing.data?.objectUrl) URL.revokeObjectURL(existing.data.objectUrl)
      patchPreviewTab(tabPath, { name: display, loading: true, error: '', data: null })
    } else {
      st.previewTabs.value = [
        ...st.previewTabs.value,
        { name: display, path: tabPath, loading: true, error: '', data: null },
      ]
    }
    st.activePreviewPath.value = tabPath
    st.previewRequests.get(tabPath)?.abort()
    const controller = new AbortController()
    st.previewRequests.set(tabPath, controller)
    const sequence = (previewSequence.get(tabPath) || 0) + 1
    previewSequence.set(tabPath, sequence)
    const current = () => previewSequence.get(tabPath) === sequence && Boolean(findPreviewTab(tabPath))
    try {
      let meta = await conversationApi.filePreview(conv.id, sourcePath).catch((cause) => {
        if (!originalWord || cause?.response?.status !== 404) throw cause
        sourcePath = path
        return conversationApi.filePreview(conv.id, sourcePath)
      })
      if (!current()) return
      patchPreviewTab(tabPath, {
        name: meta.name || display, path: tabPath, data: meta,
      })
      const wordLayout = /\.docx$/i.test(meta.name) && meta.kind === 'office'
      let objectUrl: string | undefined
      let data: PreviewContent = { ...meta }
      if (wordLayout) {
        try {
          const blob = await conversationApi.filePreviewPdf(conv.id, sourcePath, controller.signal)
          if (!current()) return
          objectUrl = URL.createObjectURL(blob)
          data = { ...meta, kind: 'pdf', objectUrl }
        } catch (cause) {
          if (controller.signal.aborted || !current()) return
          // 版式转换失败时降级为可提取的文本内容，而不是只显示一条错误。
          const fallback = await conversationApi.filePreview(conv.id, sourcePath, false).catch(() => null)
          if (!current()) return
          if (!fallback) throw cause
          meta = fallback
          data = {
            ...fallback,
            kind: fallback.text ? 'text' : fallback.kind,
            notice: 'Word 版式预览暂不可用，已显示可提取的文本内容。',
          }
        }
      } else if (['image', 'pdf', 'audio', 'video'].includes(meta.kind)) {
        const blob = await conversationApi.fileBytes(conv.id, sourcePath)
        if (!current()) return
        objectUrl = URL.createObjectURL(blob)
        data = { ...meta, objectUrl }
      }
      patchPreviewTab(tabPath, {
        name: meta.name || display, path: tabPath,
        loading: false, error: '', data,
      })
    } catch (cause) {
      if (controller.signal.aborted || !current()) return
      const error = await filePreviewError(cause, '无法加载文件预览')
      if (!current()) return
      patchPreviewTab(tabPath, { loading: false, error })
    } finally {
      if (st.previewRequests.get(tabPath) === controller) st.previewRequests.delete(tabPath)
    }
  }

  /** 下载预览文件（默认当前页签，可指定路径） */
  async function downloadPreview(path?: string) {
    const conv = st.currentConversation.value
    const previewState = path ? findPreviewTab(path) : st.preview.value
    if (!conv || !previewState) return
    try {
      const blob = await conversationApi.fileBytes(conv.id, previewState.data?.path || previewState.path)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = previewState.name
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch {
      ElMessage.error('下载失败')
    }
  }

  /** 预览页签右键菜单动作 */
  async function previewTabAction(action: string, path: string) {
    const tab = findPreviewTab(path)
    if (action === 'reload') {
      if (tab) await openPreview(path, tab.name, { force: true })
    } else if (action === 'download') {
      await downloadPreview(path)
    } else if (action === 'copy-path') {
      try {
        await navigator.clipboard.writeText(path)
        ElMessage.success('已复制文件路径')
      } catch {
        ElMessage.error('复制失败')
      }
    } else if (action === 'close') {
      st.closePreviewTab(path)
    } else if (action === 'close-others') {
      st.closeOtherPreviewTabs(path)
    } else if (action === 'close-right') {
      st.closePreviewTabsRight(path)
    } else if (action === 'close-all') {
      st.closePreview()
    }
  }

  // ── 工作目录文件面板（清单刷新 / 开合 / 打包下载）──────────────────────────
  let fileListTimer: number | undefined
  const workspaceZipBusy = ref(false)

  /** 刷新工作区文件清单：immediate=立即拉取；否则 800ms 防抖（面板与预览均未打开时不请求） */
  async function refreshFileList(immediate = false) {
    const conv = st.currentConversation.value
    if (!conv) {
      st.fileList.value = []
      return
    }
    if (!immediate) {
      if (!st.filesPanelOpen.value && !st.previewTabs.value.length) return
      if (fileListTimer) clearTimeout(fileListTimer)
      fileListTimer = window.setTimeout(() => { void refreshFileList(true) }, 800)
      return
    }
    const openTabs = st.previewTabs.value.map((tab) => ({ path: tab.path, name: tab.name }))
    const previousByPath = new Map(st.fileList.value.map((item) => [item.path, item]))
    st.filesLoading.value = true
    st.filesError.value = ''
    try {
      const res = await conversationApi.fileList(conv.id)
      if (st.inactive.value || st.currentConversation.value?.id !== conv.id) return
      const files = res.files || []
      const nextByPath = new Map(files.map((item) => [item.path, item]))
      st.fileList.value = files
      st.filesTruncated.value = res.truncated === true
      // 已打开的预览文件被 Agent 改写时自动重载（大小 / 修改时间变化即视为变动）
      for (const tab of openTabs) {
        const previous = previousByPath.get(tab.path)
        const next = nextByPath.get(tab.path)
        if (next && (!previous || previous.size !== next.size || previous.mtime !== next.mtime)) {
          void openPreview(tab.path, tab.name, { force: true })
        }
      }
    } catch {
      if (st.inactive.value || st.currentConversation.value?.id !== conv.id) return
      st.filesError.value = '无法加载文件列表'
    } finally {
      if (st.currentConversation.value?.id === conv.id) st.filesLoading.value = false
    }
  }

  // 工具写入 / 会话切换等文件变动信号 → 防抖刷新（面板与预览均未打开时不请求）
  watch(() => st.workspaceVersion.value, () => { void refreshFileList() })

  function openFilesPanel() {
    st.browserPaneOpen.value = false
    st.filesPanelOpen.value = true
    void refreshFileList(true)
  }

  function closeFilesPanel() {
    st.filesPanelOpen.value = false
  }

  /** thread-head「文件」按钮：列表态再点关闭；预览态点击回列表 */
  function toggleFilesPanel() {
    if (st.filesPanelOpen.value && !st.previewTabs.value.length && !st.documentPreview.value) {
      closeFilesPanel()
    } else {
      openFilesPanel()
    }
  }

  /** 打包下载当前会话工作区文件（文件面板 ZIP） */
  async function downloadWorkspaceZip() {
    const conv = st.currentConversation.value
    if (!conv || workspaceZipBusy.value) return
    workspaceZipBusy.value = true
    try {
      const blob = await conversationApi.downloadWorkspaceZip(conv.id)
      await requireZipSignature(blob)
      saveBlob(blob, `workspace-${conv.id}.zip`)
    } catch {
      ElMessage.error('打包下载失败，请重试')
    } finally {
      workspaceZipBusy.value = false
    }
  }

  return {
    uploadAttachments, removeAttachment, openPreview, activatePreviewTab, downloadPreview,
    previewTabAction,
    refreshFileList, openFilesPanel, closeFilesPanel, toggleFilesPanel,
    downloadWorkspaceZip, workspaceZipBusy,
  }
}
