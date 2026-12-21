export type Render = { id: string; status: string; error: string | null; path: string | null; start_s: number; end_s: number }
export type Candidate = {
  id: string; project_id: string; start_s: number; end_s: number; title: string; category: string; why: string
  hook: string; thumb_text: string; shorts_description: string; reels_caption: string; hashtags: string[]
  scores: { rubric?: Record<string, number> | null; note?: string | null; fallback?: boolean }
  final_score: number; rank: number; state: string; renders: Render[]; latest_render: Render | null
}
export type Project = {
  id: string; title: string; url: string | null; path: string | null; status: string; stage: string; progress: number
  error: { stage: string; code: string; message: string } | null; duration_s: number | null; language: string | null
  created_at: string; clip_count?: number; rendered_count?: number; candidates?: Candidate[]; events?: { ts: string; level: string; message: string }[]
}
export type Health = {
  ffmpeg: boolean; encoder: string | null; free_gb: number
  llm: { ok: boolean; models: string[]; error: string | null; model_present: boolean }
  settings: Settings
}
export type Settings = {
  llm: { provider: string; base_url: string; model: string; num_ctx: number; timeout_s: number; consented: string[] }
  asr: { model: string; device: string; compute_type: string; language: string | null }
  clips: { min_s: number; target_s: number; max_s: number; count: number }
  render: { encoder: string; cq: number; preset: string }
}
export type Preset = {
  id: string; label: string; base_url: string; local: boolean; needs_key: boolean; key_url: string | null; recommended_model: string | null
}
export type LlmErrorCode = 'auth' | 'no_credits' | 'rate_limited' | 'model_not_found' | 'bad_url' | 'invalid_url' | 'unreachable' | 'timeout' | 'bad_output' | 'server_error' | 'bad_request'
export type LlmError = { code: LlmErrorCode; message: string }
export type LlmModels = { models: { id: string; free: boolean }[]; error: LlmError | null }
export type LlmTest = { ok: boolean; seconds: number; error: LlmError | null }

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...init })
  if (!r.ok) {
    let msg = r.statusText
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail) } catch { /* keep status text */ }
    throw new Error(msg)
  }
  return r.status === 204 ? (undefined as T) : r.json()
}
const body = (o: unknown) => ({ body: JSON.stringify(o) })

export const api = {
  health: () => req<Health>('/api/health'),
  projects: () => req<Project[]>('/api/projects'),
  project: (id: string) => req<Project>(`/api/projects/${id}`),
  create: (source: string, attested: boolean) => req<Project>('/api/projects', { method: 'POST', ...body({ source, attested }) }),
  retry: (id: string, from_stage?: string) => req(`/api/projects/${id}/retry`, { method: 'POST', ...body({ from_stage: from_stage ?? null }) }),
  cancel: (id: string) => req(`/api/projects/${id}/cancel`, { method: 'POST' }),
  remove: (id: string) => req<void>(`/api/projects/${id}`, { method: 'DELETE' }),
  patchCandidate: (id: string, p: Partial<Candidate>) => req<Candidate>(`/api/candidates/${id}`, { method: 'PATCH', ...body(p) }),
  render: (id: string, style: string, captions: boolean) => req<{ render_id: string }>(`/api/candidates/${id}/render`, { method: 'POST', ...body({ style, captions }) }),
  presets: () => req<Preset[]>('/api/llm/presets'),
  llmKeys: () => req<Record<string, boolean>>('/api/llm/keys'),
  saveKey: (provider: string, key: string) => req<{ stored: boolean }>(`/api/llm/keys/${provider}`, { method: 'PUT', ...body({ key }) }),
  removeKey: (provider: string) => req<void>(`/api/llm/keys/${provider}`, { method: 'DELETE' }),
  llmModels: (provider: string, base_url: string, signal?: AbortSignal) =>
    req<LlmModels>(`/api/llm/models?${new URLSearchParams({ provider, base_url })}`, { signal }),
  testLlm: (provider: string, base_url: string, model: string) =>
    req<LlmTest>('/api/llm/test', { method: 'POST', ...body({ provider, base_url, model }) }),
  youtubeSignIn: () => req<{ saved: boolean }>('/api/youtube/cookies'),
  saveYoutubeSignIn: (text: string) => req<{ saved: boolean }>('/api/youtube/cookies', { method: 'PUT', ...body({ text }) }),
  removeYoutubeSignIn: () => req<void>('/api/youtube/cookies', { method: 'DELETE' }),
  saveSettings: (p: Partial<Settings>) => req<Settings>('/api/settings', { method: 'PUT', ...body(p) }),
  exportZip: async (pid: string, ids?: string[]) => {
    const r = await fetch(`/api/projects/${pid}/export`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ candidate_ids: ids ?? null }) })
    if (!r.ok) { const j = await r.json().catch(() => ({ detail: r.statusText })); throw new Error(j.detail) }
    const blob = await r.blob()
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `clips_${pid}.zip`
    a.click()
    URL.revokeObjectURL(a.href)
  },
}
