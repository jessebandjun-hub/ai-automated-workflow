export interface Project {
  project_id: string
  name: string
  description: string | null
  repo_provider: string
  repository_url: string
  default_branch: string
  protected_branches: string[]
  tech_stack: Record<string, unknown>
  commands: Record<string, string>
  context: Record<string, unknown>
  permissions: Record<string, boolean>
  limits: Record<string, number>
  privacy_level: string
  config_version: number
  config_status: string
  status: string
  pending_version: number | null
  roles: string[]
}

export interface ConfigVersion {
  version: number
  review_decision: string
  submitted_by: string | null
  reviewed_by: string | null
  review_comment: string | null
  created_at: string
  reviewed_at: string | null
  project_yaml: string
  config: Record<string, unknown>
}

export interface ProjectMember {
  user_id: string
  external_id: string
  name: string
  email: string | null
  role: string
  scopes: Record<string, unknown>
  created_at: string
}

export interface SyncResult {
  project_id: string
  sync_id: string
  branch: string
  commit: string
  full: boolean
  changed_files: number
  index_status: string
}

export interface IndexStatus {
  index_type: string
  version: string
  branch: string
  commit: string
  status: string
  attempt: number
  stats: Record<string, unknown>
  error_message: string | null
  started_at: string | null
  finished_at: string | null
}

export interface ContextStatus {
  project_id: string
  branch: string
  indexes: IndexStatus[]
  document_count: number
  last_synced_at: string | null
  sync: { id: string; status: string } | null
}

export type ReviewDecision = 'approve' | 'reject'

export type ProjectRole = 'maintainer' | 'approver' | 'developer' | 'viewer'
