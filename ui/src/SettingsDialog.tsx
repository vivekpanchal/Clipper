import { useEffect, useRef, useState } from 'react'
import { api, type Health, type Settings } from './api'

function validate(s: Settings): string | null {
  if (!s.llm.base_url.trim()) return 'Server URL is required.'
  if (!s.llm.model.trim()) return 'Pick or type a model name.'
  if (s.llm.provider === 'ollama' && s.llm.num_ctx < 2048) return 'Context window must be at least 2048.'
  const { min_s, target_s, max_s, count } = s.clips
  if (!(min_s >= 5 && min_s <= target_s && target_s <= max_s)) return 'Clip lengths must satisfy 5 ≤ min ≤ target ≤ max.'
  if (max_s > 180) return 'Maximum clip length is 180 seconds.'
  if (!(count >= 1 && count <= 20)) return 'Number of clips must be between 1 and 20.'
  return null
}

export default function SettingsDialog({ health, onClose }: { health: Health; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  // A snapshot of the opening settings, taken once: state (not a ref), since `dirty` reads it during render.
  const [initial] = useState<string>(() => JSON.stringify(health.settings))
  const [s, setS] = useState<Settings>(structuredClone(health.settings))
  const [apiKey, setApiKey] = useState('')
  const [keyStored, setKeyStored] = useState(false)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const set = <K extends keyof Settings>(k: K, patch: Partial<Settings[K]>) => {
    setMsg(null)
    setS((cur) => ({ ...cur, [k]: { ...cur[k], ...patch } }))
  }

  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal() }, [])
  useEffect(() => { api.keyStored().then((r) => setKeyStored(r.stored)).catch(() => {}) }, [])

  const problem = validate(s)
  const dirty = JSON.stringify(s) !== initial || apiKey.trim() !== ''
  const cloud = s.llm.provider !== 'ollama'
  const installed = health.llm.models
  const modelMissing = health.llm.ok && !cloud && !installed.includes(s.llm.model)

  const close = () => ref.current?.close()
  const save = async () => {
    if (problem) { setMsg({ kind: 'error', text: problem }); return }
    setSaving(true)
    try {
      await api.saveSettings(s)
      if (apiKey.trim()) await api.saveKey(apiKey.trim())
      close()
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not save: ${(e as Error).message}` })
    } finally {
      setSaving(false)
    }
  }

  const status = msg?.text ?? (dirty ? (problem ?? 'Unsaved changes') : '')
  const statusKind = msg?.kind ?? (dirty && problem ? 'error' : '')

  return (
    // closedby="closerequest": Esc closes, but a stray click outside will not discard edits.
    <dialog ref={ref} aria-labelledby="settings-title" onClose={onClose} {...({ closedby: 'closerequest' } as object)}>
      <div className="panel">
        <header className="dhead">
          <div>
            <h2 id="settings-title">Settings</h2>
            <small>Applies to the next run. Free disk: {health.free_gb} GB.</small>
          </div>
          <button type="button" className="ghost icon" aria-label="Close settings" onClick={close}>✕</button>
        </header>

        <fieldset>
          <legend>Language model</legend>
          <p className="hint">Picks the highlights and writes titles. Local models keep everything on this computer.</p>
          <label>Provider
            <select autoFocus value={s.llm.provider}
              onChange={(e) => set('llm', { provider: e.target.value, base_url: e.target.value === 'ollama' ? 'http://localhost:11434' : '' })}>
              <option value="ollama">Ollama (local)</option>
              <option value="openai_compat">OpenAI-compatible (LM Studio, llama.cpp, cloud)</option>
            </select>
          </label>
          <label>Server URL
            <input value={s.llm.base_url} onChange={(e) => set('llm', { base_url: e.target.value })}
              placeholder={cloud ? 'http://localhost:1234/v1' : 'http://localhost:11434'} />
          </label>
          <label>Model
            {!cloud && installed.length > 0 ? (
              <select value={s.llm.model} onChange={(e) => set('llm', { model: e.target.value })}>
                {!installed.includes(s.llm.model) && <option value={s.llm.model}>{s.llm.model} (not installed)</option>}
                {installed.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            ) : (
              <input value={s.llm.model} onChange={(e) => set('llm', { model: e.target.value })} placeholder="model name" />
            )}
          </label>
          {modelMissing && <p className="hint warn">This model is not installed. Run <code>ollama pull {s.llm.model}</code>.</p>}
          {!health.llm.ok && !cloud && <p className="hint warn">Cannot reach the model server right now.</p>}
          {cloud ? (
            <label>API key
              <input type="password" autoComplete="off" value={apiKey}
                onChange={(e) => { setMsg(null); setApiKey(e.target.value) }}
                placeholder={keyStored ? 'A key is stored. Type to replace it.' : 'Not needed for local servers'} />
              <small>Stored in the Windows credential manager, never in a file.</small>
            </label>
          ) : (
            <label>Context window (tokens)
              <input type="number" min={2048} step={1024} value={s.llm.num_ctx} onChange={(e) => set('llm', { num_ctx: +e.target.value })} />
            </label>
          )}
        </fieldset>

        <fieldset>
          <legend>Transcription</legend>
          <div className="row2">
            <label>Whisper model
              <select value={s.asr.model} onChange={(e) => set('asr', { model: e.target.value })}>
                {['large-v3-turbo', 'large-v3', 'medium', 'small', 'base'].map((m) => <option key={m}>{m}</option>)}
              </select>
            </label>
            <label>Spoken language
              <select value={s.asr.language ?? ''} onChange={(e) => set('asr', { language: e.target.value || null })}>
                <option value="">Auto-detect</option>
                <option value="en">English</option>
                <option value="hi">Hindi</option>
              </select>
            </label>
          </div>
        </fieldset>

        <fieldset>
          <legend>Clips</legend>
          <div className="grid4">
            <label>Min (s)<input type="number" min={5} value={s.clips.min_s} onChange={(e) => set('clips', { min_s: +e.target.value })} /></label>
            <label>Target (s)<input type="number" min={5} value={s.clips.target_s} onChange={(e) => set('clips', { target_s: +e.target.value })} /></label>
            <label>Max (s)<input type="number" max={180} value={s.clips.max_s} onChange={(e) => set('clips', { max_s: +e.target.value })} /></label>
            <label>How many<input type="number" min={1} max={20} value={s.clips.count} onChange={(e) => set('clips', { count: +e.target.value })} /></label>
          </div>
        </fieldset>

        <div className="dfoot">
          <span role="status" className={`msg ${statusKind}`}>{status}</span>
          <div className="actions">
            <button type="button" className="ghost" onClick={close}>{dirty ? 'Discard' : 'Close'}</button>
            <button type="button" disabled={!dirty || !!problem || saving} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
