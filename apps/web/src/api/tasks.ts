import http, { tokenStorage } from '@/api/http'
import type { Page } from '@/types/api'

export interface Task {
  task_no: string
  title: string
  project_name: string | null
  status: string
  creator_external_id: string
  updated_at: string
  token_used: number
  error_message: string | null
  snapshot_id: string | null
  solution_version: number
  can_operate: boolean
}

export interface TaskEvent {
  id: number
  created_at: string
  to_status: string
  payload: { open_questions?: string[]; comment?: string; supplement?: string; error?: string }
}

export const labels: Record<string, string> = {
  created: '待启动', context_loading: '加载代码', analyzing: '分析中', designing: '设计方案',
  pending_solution_approval: '待审批', approved: '方案已通过', blocked: '待补充',
  failed: '失败', cancelled: '已取消', completed: '已完成',
}

export interface ModelOption { tier: string; local: boolean; enabled: boolean }

export async function enabledModels() {
  return (await http.get<ModelOption[]>('/models')).data.filter(model => model.enabled && model.tier === 'high')
}

export async function listTasks(page: number, status: string) {
  return (await http.get<Page<Task>>('/tasks', { params: { page, status: status || undefined } })).data
}

export async function createTask(project: string, text: string, eventId: string) {
  return (await http.post<Task>('/tasks', {
    project_key: project, raw_input: text, title: text.split('\n')[0].slice(0, 120),
    description: text, source_channel: 'web', source_event_id: eventId,
  })).data
}

export async function changeTask(ref: string, action: 'start' | 'resume' | 'cancel', supplement?: string) {
  return (await http.post<Task>(`/tasks/${encodeURIComponent(ref)}/${action}`, supplement ? { supplement } : {})).data
}

export async function fetchTask(ref: string) {
  return (await http.get<Task>(`/tasks/${encodeURIComponent(ref)}`)).data
}

export async function fetchReport(ref: string) {
  const response = await http.get<{ markdown: string }>(`/tasks/${encodeURIComponent(ref)}/report`, {
    validateStatus: status => status === 200 || status === 404,
  })
  return response.status === 200 ? response.data.markdown : ''
}

// EventSource 不支持 Authorization 请求头。用 fetch 读取服务端固定的单行 JSON 帧。
export async function streamEvents(ref: string, cursor: number, signal: AbortSignal, receive: (event: TaskEvent) => void) {
  const response = await fetch(`/api/v1/tasks/${encodeURIComponent(ref)}/events?after_id=${cursor}`, {
    signal, headers: { Accept: 'text/event-stream', Authorization: `Bearer ${tokenStorage.get()}` },
  })
  if (!response.ok || !response.body) throw new Error('无法连接任务事件流')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let rest = ''
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read()
      if (done) break
      const frames = (rest + value).split('\n\n')
      rest = frames.pop() ?? ''
      for (const frame of frames) {
        const line = frame.split('\n').find(item => item.startsWith('data: '))
        if (line) receive(JSON.parse(line.slice(6)) as TaskEvent)
      }
    }
  } finally {
    await reader.cancel()
  }
}

export interface ApprovalRow { id: string; title: string; task_no: string; created_at: string }
export interface ApprovalDetail {
  approval: { id: string; solution_version: number; decision: string; comment: string | null }
  solution: { solution: {
    overview: string; approach: string; risk_level: string; rollback: string
    files_to_modify: { path: string; reason: string; change_type: string }[]
    steps: { order: number; action: string; target: string }[]
    impact: Record<string, string>; test_strategy: Record<string, string[]>
    risks: { item: string; mitigation: string }[]
  } }
  git: { branch: string; commit: string } | null
}

export async function listPending(offset: number) {
  return (await http.get<ApprovalRow[]>('/approvals/pending', { params: { offset, limit: 21 } })).data
}
export async function fetchApproval(id: string) {
  return (await http.get<ApprovalDetail>(`/approvals/${id}`)).data
}
export async function decide(id: string, action: 'approve' | 'reject', comment: string) {
  return (await http.post<{ decision: string }>(`/approvals/${id}/${action}`, { comment })).data
}
