import http from '@/api/http'
import type { Page } from '@/types/api'
import type {
  ConfigVersion,
  ContextStatus,
  Project,
  ProjectMember,
  ProjectRole,
  ReviewDecision,
  SyncResult,
} from '@/types/project'

export interface ProjectListParams {
  page?: number
  page_size?: number
  status?: string
  keyword?: string
}

export interface ReviewPayload {
  version: number
  decision: ReviewDecision
  comment?: string
}

export interface MemberPayload {
  external_id: string
  role: ProjectRole
  name?: string
  scopes?: Record<string, unknown>
}

export async function listProjects(params: ProjectListParams = {}): Promise<Page<Project>> {
  const { data } = await http.get<Page<Project>>('/projects', { params })
  return data
}

export async function registerProject(projectYaml: string): Promise<Project> {
  const { data } = await http.post<Project>('/projects', { project_yaml: projectYaml })
  return data
}

export async function fetchProject(projectId: string): Promise<Project> {
  const { data } = await http.get<Project>(`/projects/${projectId}`)
  return data
}

export async function submitProjectConfig(
  projectId: string,
  projectYaml: string,
): Promise<ConfigVersion> {
  const { data } = await http.put<ConfigVersion>(`/projects/${projectId}`, {
    project_yaml: projectYaml,
  })
  return data
}

export async function reviewProjectConfig(
  projectId: string,
  payload: ReviewPayload,
): Promise<Project> {
  const { data } = await http.post<Project>(`/projects/${projectId}/review`, payload)
  return data
}

export async function listConfigVersions(projectId: string): Promise<ConfigVersion[]> {
  const { data } = await http.get<ConfigVersion[]>(`/projects/${projectId}/config-versions`)
  return data
}

export async function syncProject(projectId: string): Promise<SyncResult> {
  const { data } = await http.post<SyncResult>(`/projects/${projectId}/sync`)
  return data
}

export async function reindexProject(projectId: string): Promise<SyncResult> {
  const { data } = await http.post<SyncResult>(`/projects/${projectId}/context/reindex`)
  return data
}

export async function fetchContextStatus(projectId: string): Promise<ContextStatus> {
  const { data } = await http.get<ContextStatus>(`/projects/${projectId}/context`)
  return data
}

export async function listMembers(projectId: string): Promise<ProjectMember[]> {
  const { data } = await http.get<ProjectMember[]>(`/projects/${projectId}/members`)
  return data
}

export async function addMember(projectId: string, payload: MemberPayload): Promise<ProjectMember> {
  const { data } = await http.post<ProjectMember>(`/projects/${projectId}/members`, payload)
  return data
}
