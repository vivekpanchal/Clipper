export type Render = { id: string; status: string; error: string | null; path: string | null; start_s: number; end_s: number; created_at?: string; stale: boolean }
export type Slot = 'intro' | 'context' | 'verdict'
/** The user's own spoken lines. `file` is set once a line is recorded; `dur` is its length in seconds. */
export type Commentary = { at_s: number | null; lines: Record<Slot, { text: string; file: string | null; dur: number }> }
export type CommentaryPatch = { at_s?: number | null; lines?: Partial<Record<Slot, string>> }
export type VoiceLanguage = 'en' | 'hi' | 'source'
export type RenderOptions = { style: string; captions: boolean; hook: boolean; voice: boolean }
/** unknown: Clipper sent the post but couldn't confirm it; it may exist, so it is never offered as a plain Retry. */
export type PublishStatus = 'sending' | 'scheduled' | 'posted' | 'inbox' | 'failed' | 'unknown'
export type PublishErrorCode = 'auth' | 'no_key' | 'no_consent' | 'key_elsewhere' | 'unreachable' | 'bad_url' | 'invalid_url' | 'timeout'
  | 'rate_limited' | 'server_error' | 'upload_failed' | 'rejected' | 'schedule_passed' | 'interrupted' | 'unknown'
export type Publish = {
  id: string; channel_id: string; channel_name: string; provider: string; status: PublishStatus; visibility: string | null
  scheduled_at: string | null; error: { code: PublishErrorCode; message: string } | null; created_at: string; finished_at: string | null
}
export type Candidate = {
  id: string; project_id: string; start_s: number; end_s: number; title: string; category: string; why: string
  hook: string; thumb_text: string; shorts_description: string; reels_caption: string; hashtags: string[]
  scores: { rubric?: Record<string, number> | null; note?: string | null; fallback?: boolean }
  final_score: number; rank: number; state: string; renders: Render[]; latest_render: Render | null; publishes: Publish[]
  commentary: Commentary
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
  publish: { ready: boolean }
}
export type YoutubeVisibility = 'private' | 'unlisted' | 'public'
export type TiktokPrivacy = 'SELF_ONLY' | 'MUTUAL_FOLLOW_FRIENDS' | 'FOLLOWER_OF_CREATOR' | 'PUBLIC_TO_EVERYONE'
export type TiktokMethod = 'UPLOAD' | 'DIRECT_POST'
export type PublishOptions = {
  youtube: { visibility: YoutubeVisibility; made_for_kids: boolean }
  tiktok: { privacy: TiktokPrivacy; method: TiktokMethod }
  instagram: { post_type: 'post' | 'story' }
}
export type PublishSettings = { mode: 'self' | 'cloud'; base_url: string; consented: boolean; defaults: PublishOptions; last_channels: string[] }
export type Settings = {
  llm: { provider: string; base_url: string; model: string; num_ctx: number; timeout_s: number; consented: string[] }
  asr: { model: string; device: string; compute_type: string; language: string | null }
  clips: { min_s: number; target_s: number; max_s: number; count: number; under_60: boolean }
  render: { encoder: string; cq: number; preset: string }
  publish: PublishSettings
}
export type Channel = { id: string; provider: string; name: string; profile: string | null; disabled: boolean; supported: boolean }
export type ChannelList = { ok: boolean; channels: Channel[]; error: { code: PublishErrorCode; message: string } | null }
export type Platform = 'youtube' | 'tiktok' | 'instagram' | 'facebook'
export type PublishTexts = { youtube?: { title: string; description: string }; tiktok?: { caption: string }; instagram?: { caption: string }; facebook?: { caption: string } }
export type PublishRequest = {
  render_id: string; channels: string[]; when: { type: 'now' } | { type: 'schedule'; at: string }; texts: PublishTexts; settings: PublishOptions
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
  patchCandidate: (id: string, p: Partial<Omit<Candidate, 'commentary'>> & { commentary?: CommentaryPatch }) => req<Candidate>(`/api/candidates/${id}`, { method: 'PATCH', ...body(p) }),
  render: (id: string, o: RenderOptions) => req<{ render_id: string }>(`/api/candidates/${id}/render`, { method: 'POST', ...body(o) }),
  draftCommentary: (id: string, language: VoiceLanguage) =>
    req<{ lines: Record<Slot, string> }>(`/api/candidates/${id}/commentary/draft`, { method: 'POST', ...body({ language }) }),
  saveVoice: (id: string, slot: Slot, audio: Blob) =>
    req<Candidate>(`/api/candidates/${id}/voice/${slot}`, { method: 'PUT', body: audio, headers: { 'Content-Type': audio.type || 'application/octet-stream' } }),
  removeVoice: (id: string, slot: Slot) => req<Candidate>(`/api/candidates/${id}/voice/${slot}`, { method: 'DELETE' }),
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
  publishKey: () => req<{ saved: boolean; base_url: string | null }>('/api/publish/key'),
  savePublishKey: (key: string, base_url: string) => req<{ stored: boolean }>('/api/publish/key', { method: 'PUT', ...body({ key, base_url }) }),
  removePublishKey: () => req<void>('/api/publish/key', { method: 'DELETE' }),
  testPublish: (base_url: string) => req<ChannelList>('/api/publish/test', { method: 'POST', ...body({ base_url }) }),
  publishChannels: () => req<ChannelList>('/api/publish/channels'),
  publish: (cid: string, p: PublishRequest) => req<{ publish_ids: string[] }>(`/api/candidates/${cid}/publish`, { method: 'POST', ...body(p) }),
  retryPublish: (id: string, postAgain = false) =>
    req<{ publish_ids: string[] }>(`/api/publishes/${id}/retry`, { method: 'POST', ...body({ post_again: postAgain }) }),
  settings: () => req<Settings>('/api/settings'),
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
