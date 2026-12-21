import { useEffect, useRef, useState } from 'react'
import { api, type Health, type LlmModels, type Preset, type Settings } from './api'

const OTHER = '__other__'
const LOCAL_HOSTS = ['localhost', '127.0.0.1', '[::1]', '0.0.0.0']

function isLocalUrl(url: string): boolean {
  try { return LOCAL_HOSTS.includes(new URL(url).hostname) } catch { return false }
}

function hostOf(url: string): string {
  try { return new URL(url).host } catch { return 'this server' }
}

// Same normalisation as the server's: a stored Custom key is only sent to the URL it was saved with.
function sameUrl(a: string, b: string): boolean {
  const norm = (x: string) => { try { const u = new URL(x.trim()); return `${u.protocol}//${u.host}${u.pathname.replace(/\/+$/, '')}` } catch { return x.trim() } }
  return norm(a) === norm(b)
}

const EDITABLE_URL = new Set(['ollama', 'lmstudio', 'custom'])

function validate(s: Settings): string | null {
  if (EDITABLE_URL.has(s.llm.provider) && !s.llm.base_url.trim()) return 'Server URL is required.'
  if (!s.llm.model.trim()) return 'Pick or type a model name.'
  if (s.llm.provider === 'ollama' && s.llm.num_ctx < 2048) return 'Context window must be at least 2048.'
  const { min_s, target_s, max_s, count } = s.clips
  if (!(min_s >= 5 && min_s <= target_s && target_s <= max_s)) return 'Clip lengths must satisfy 5 ≤ min ≤ target ≤ max.'
  if (max_s > 180) return 'Maximum clip length is 180 seconds.'
  if (!(count >= 1 && count <= 20)) return 'Number of clips must be between 1 and 20.'
  return null
}

function YoutubeSignIn() {
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  useEffect(() => { api.youtubeSignIn().then((r) => setSaved(r.saved)).catch((e) => setMsg({ kind: 'error', text: (e as Error).message })) }, [])

  const run = async (job: () => Promise<unknown>, now: boolean, text: string) => {
    setBusy(true)
    setMsg(null)
    try {
      await job()
      setSaved(now)
      setMsg({ kind: 'ok', text })
    } catch (e) {
      setMsg({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  return (
    <fieldset>
      <legend>YouTube sign-in</legend>
      <p className="hint">Optional. Lets Clipper download age-restricted videos. Used only when YouTube asks for a sign-in.</p>
      {saved && (
        <div className="keyrow">
          <span className="keysaved">Sign-in saved</span>
          <button type="button" className="ghost danger" disabled={busy} onClick={() => run(api.removeYoutubeSignIn, false, 'Sign-in removed.')}>Remove</button>
        </div>
      )}
      <label>{saved ? 'Replace with a new cookies.txt' : 'cookies.txt file'}
        <input type="file" accept=".txt" disabled={busy} onChange={(e) => {
          const f = e.target.files?.[0]
          e.target.value = ''  // so the same file can be picked again
          if (f) run(async () => api.saveYoutubeSignIn(await f.text()), true, 'Saved. Retry the video now.')
        }} />
      </label>
      <p className="hint">
        Sign in to youtube.com in a private window, export that tab's cookies with a cookies.txt browser extension, then close the window.
        The file works like a password: Clipper keeps only its YouTube part, on this computer. YouTube may restrict accounts used for downloading, so use a spare one.
      </p>
      <span role="status" className={`msg ${msg?.kind ?? ''}`}>{msg?.text ?? ''}</span>
    </fieldset>
  )
}

export default function SettingsDialog({ health, onClose }: { health: Health; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  // A snapshot of the opening settings, taken once: state (not a ref), since `dirty` reads it during render.
  const [initial] = useState<string>(() => JSON.stringify(health.settings))
  const [s, setS] = useState<Settings>(() => structuredClone(health.settings))
  const [presets, setPresets] = useState<Preset[]>([])
  const [keys, setKeys] = useState<Record<string, boolean>>({})
  const [apiKey, setApiKey] = useState('')
  const [replacing, setReplacing] = useState(false)
  const [keyBusy, setKeyBusy] = useState(false)
  const [models, setModels] = useState<(LlmModels & { for: string }) | null>(null)
  const [freeOnly, setFreeOnly] = useState(true)
  const [typing, setTyping] = useState(false)
  const [test, setTest] = useState<{ kind: 'ok' | 'error' | ''; text: string } | null>(null)
  const [testing, setTesting] = useState(false)
  // What each provider had when last selected in this dialog, so switching away and back loses nothing.
  const remembered = useRef<Record<string, { base_url: string; model: string }>>({})
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const set = <K extends keyof Settings>(k: K, patch: Partial<Settings[K]>) => {
    setMsg(null)
    setS((cur) => ({ ...cur, [k]: { ...cur[k], ...patch } }))
  }
  const setLlm = (patch: Partial<Settings['llm']>) => { setTest(null); set('llm', patch) }

  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal() }, [])
  useEffect(() => {
    api.presets().then(setPresets).catch((e) => setMsg({ kind: 'error', text: `Could not load providers: ${(e as Error).message}` }))
    api.llmKeys().then(setKeys).catch(() => {})
  }, [])

  const provider = s.llm.provider
  const preset = presets.find((p) => p.id === provider)
  const label = preset?.label ?? provider
  const editableUrl = EDITABLE_URL.has(provider)
  const baseUrl = editableUrl ? s.llm.base_url : (preset?.base_url ?? '')
  const acceptsKey = !!preset && !preset.local
  const keySaved = !!keys[provider]
  const pasted = apiKey.trim()
  const needsConsent = !!preset && !preset.local && (provider !== 'custom' || (!!baseUrl.trim() && !isLocalUrl(baseUrl)))
  const consented = s.llm.consented.includes(provider)
  const keyMissing = !!preset?.needs_key && !keySaved && !pasted
  const savedUrl = (JSON.parse(initial) as Settings).llm.base_url
  // Custom with a saved key: list only from the saved address, since the key is not sent to any other.
  const customUrlUnsaved = provider === 'custom' && keySaved && !sameUrl(baseUrl, savedUrl)
  const canListModels = !!preset && !!baseUrl.trim() && (!preset.needs_key || keySaved) && !customUrlUnsaved

  // Model list: reloads when the provider, URL or saved key changes. URL edits are debounced.
  const listKey = `${provider}|${baseUrl}|${keySaved}`
  useEffect(() => {
    if (!canListModels) return
    const ctl = new AbortController()
    const t = setTimeout(() => {
      api.llmModels(provider, baseUrl, ctl.signal)
        .then((r) => setModels({ ...r, for: listKey }))
        .catch((e) => { if (!ctl.signal.aborted) setModels({ models: [], error: { code: 'unreachable', message: (e as Error).message }, for: listKey }) })
    }, editableUrl ? 500 : 0)
    return () => { clearTimeout(t); ctl.abort() }
  }, [listKey, canListModels, provider, baseUrl, editableUrl])

  const list = models?.for === listKey ? models : null
  const loadingModels = canListModels && !list
  const listed = list?.models ?? []
  const recommended = preset?.recommended_model ?? listed[0]?.id ?? null

  // The recommended model (or the first listed one) is preselected while none is chosen.
  const model = s.llm.model || recommended || ''

  const pickProvider = (id: string) => {
    const p = presets.find((x) => x.id === id)
    if (!p) return
    remembered.current[provider] = { base_url: s.llm.base_url, model: s.llm.model }
    const init = (JSON.parse(initial) as Settings).llm
    const back = remembered.current[id] ?? (init.provider === id ? { base_url: init.base_url, model: init.model } : null)
    setApiKey('')
    setReplacing(false)
    setTyping(false)
    setLlm({ provider: id, base_url: back?.base_url ?? p.base_url, model: back?.model ?? p.recommended_model ?? '' })
  }

  const toggleConsent = (on: boolean) =>
    setLlm({ consented: on ? [...s.llm.consented.filter((c) => c !== provider), provider] : s.llm.consented.filter((c) => c !== provider) })

  const storeKey = async (): Promise<boolean> => {
    if (!pasted) return true
    setKeyBusy(true)
    try {
      await api.saveKey(provider, pasted)
      setKeys((k) => ({ ...k, [provider]: true }))
      setApiKey('')
      setReplacing(false)
      return true
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not save the key: ${(e as Error).message}` })
      return false
    } finally {
      setKeyBusy(false)
    }
  }

  const removeKey = async () => {
    setKeyBusy(true)
    setTest(null)
    try {
      await api.removeKey(provider)
      setKeys((k) => ({ ...k, [provider]: false }))
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not remove the key: ${(e as Error).message}` })
    } finally {
      setKeyBusy(false)
    }
  }

  const runTest = async () => {
    setTesting(true)
    setTest({ kind: '', text: 'Testing…' })
    if (!(await storeKey())) { setTest(null); setTesting(false); return }
    try {
      const r = await api.testLlm(provider, baseUrl, model.trim())
      setTest(r.ok ? { kind: 'ok', text: `Connected. ${label} answered in ${r.seconds.toFixed(1)} s.` } : { kind: 'error', text: r.error?.message ?? 'The test failed.' })
    } catch (e) {
      setTest({ kind: 'error', text: (e as Error).message })
    } finally {
      setTesting(false)
    }
  }

  const problem = validate({ ...s, llm: { ...s.llm, model } })
  const dirty = JSON.stringify(s) !== initial || pasted !== ''
  const blocker = problem ?? (needsConsent && !consented ? `Confirm that transcripts may be sent to ${provider === 'custom' ? hostOf(baseUrl) : label}.` : keyMissing ? `Add your ${label} API key.` : null)

  const close = () => ref.current?.close()
  const save = async () => {
    if (blocker) { setMsg({ kind: 'error', text: blocker }); return }
    setSaving(true)
    try {
      if (!(await storeKey())) return
      const out = structuredClone(s)
      if (!editableUrl) out.llm.base_url = baseUrl
      out.llm.model = model.trim()
      await api.saveSettings(out)
      close()
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not save: ${(e as Error).message}` })
    } finally {
      setSaving(false)
    }
  }

  const status = msg?.text ?? (dirty ? (blocker ?? 'Unsaved changes') : '')
  const statusKind = msg?.kind ?? (dirty && blocker ? 'error' : '')

  // Model options: the provider's list (OpenRouter: free ones only, if chosen), plus the current and recommended model.
  const shown = provider === 'openrouter' && freeOnly ? listed.filter((m) => m.free) : listed
  const ids = shown.map((m) => m.id)
  for (const extra of [recommended, model]) if (extra && !ids.includes(extra)) ids.unshift(extra)
  const useSelect = !typing && listed.length > 0
  const installedMissing = provider === 'ollama' && !!list && !list.error && !listed.some((m) => m.id === model) && !!model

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
            <select autoFocus value={provider} onChange={(e) => pickProvider(e.target.value)} disabled={!presets.length}>
              {!preset && <option value={provider}>{provider}</option>}
              {presets.map((p) => <option key={p.id} value={p.id}>{p.local ? `${p.label} (on this computer)` : p.label}</option>)}
            </select>
          </label>

          {needsConsent && (
            <label className="check consent">
              <input type="checkbox" checked={consented} onChange={(e) => toggleConsent(e.target.checked)} />
              <span>Transcripts are sent to {provider === 'custom' ? hostOf(baseUrl) : label} to pick highlights. I understand.</span>
            </label>
          )}

          {editableUrl ? (
            <label>Server URL
              <input value={s.llm.base_url} onChange={(e) => setLlm({ base_url: e.target.value })}
                placeholder={preset?.base_url || 'http://localhost:8080/v1'} spellCheck={false} />
            </label>
          ) : (
            <div className="field">
              <span className="flabel">Server URL</span>
              <span className="rotext">{baseUrl}</span>
            </div>
          )}

          {acceptsKey && (
            <div className="field">
              {keySaved && !replacing ? (
                <>
                  <span className="flabel">API key</span>
                  <div className="keyrow">
                    <span className="keysaved">Key saved</span>
                    <button type="button" className="ghost" disabled={keyBusy} onClick={() => { setReplacing(true); setTest(null) }}>Replace</button>
                    <button type="button" className="ghost danger" disabled={keyBusy} onClick={removeKey}>Remove</button>
                  </div>
                </>
              ) : (
                <>
                  <label htmlFor="llm-key" className="flabel">API key{preset?.needs_key ? '' : ' (optional)'}</label>
                  <div className="keyrow">
                    <input id="llm-key" type="password" autoComplete="off" spellCheck={false} value={apiKey}
                      onChange={(e) => { setMsg(null); setTest(null); setApiKey(e.target.value) }} placeholder={`Paste your ${label} key`} />
                    <button type="button" className="ghost" disabled={!pasted || keyBusy} onClick={() => { setTest(null); storeKey() }}>Save key</button>
                    {replacing && <button type="button" className="ghost" onClick={() => { setReplacing(false); setApiKey('') }}>Cancel</button>}
                  </div>
                </>
              )}
              <small>
                Stored in your system's credential store, never in a file.
                {preset?.key_url && <> <a href={preset.key_url} target="_blank" rel="noreferrer">Get a key</a></>}
              </small>
            </div>
          )}

          <label htmlFor={useSelect ? 'llm-model' : 'llm-model-text'} className="flabel">Model</label>
          {useSelect && (
            <select id="llm-model" className="modelsel" title={model} value={model}
              onChange={(e) => {
                if (e.target.value === OTHER) { setTyping(true); return }
                setLlm({ model: e.target.value })
              }}>
              {ids.map((id) => <option key={id} value={id} title={id}>{id === recommended ? `${id} (recommended)` : id}</option>)}
              <option value={OTHER}>Other (type a name)…</option>
            </select>
          )}
          {!useSelect && (
            <div className="keyrow">
              <input id="llm-model-text" value={model} onChange={(e) => setLlm({ model: e.target.value })} placeholder="model name" spellCheck={false} />
              {typing && listed.length > 0 && <button type="button" className="ghost" onClick={() => setTyping(false)}>Show list</button>}
            </div>
          )}
          {provider === 'openrouter' && listed.length > 0 && !typing && (
            <label className="check">
              <input type="checkbox" checked={freeOnly} onChange={(e) => setFreeOnly(e.target.checked)} />
              <span>Show free models only</span>
            </label>
          )}
          {loadingModels && <p className="hint">Loading models…</p>}
          {list?.error && <p className="hint warn">{list.error.message} You can still type a model name.</p>}
          {acceptsKey && preset?.needs_key && !keySaved && <p className="hint warn">No API key saved. Clipper can't pick highlights until you add one.</p>}
          {!canListModels && preset?.needs_key && !keySaved && <p className="hint">Save your key to see the {label} model list.</p>}
          {customUrlUnsaved && !!baseUrl.trim() && <p className="hint">Save to load the model list from this address. Your key is only sent to the saved server URL.</p>}
          {installedMissing && <p className="hint warn">This model is not installed. Run <code>ollama pull {model}</code>.</p>}

          {provider === 'ollama' && (
            <label>Context window (tokens)
              <input type="number" min={2048} step={1024} value={s.llm.num_ctx} onChange={(e) => set('llm', { num_ctx: +e.target.value })} />
            </label>
          )}

          <div className="testrow">
            <button type="button" className="ghost" onClick={runTest}
              disabled={testing || keyBusy || !model.trim() || !baseUrl.trim() || keyMissing}>Test connection</button>
            <span role="status" className={`msg ${test?.kind ?? ''}`}>{test?.text ?? ''}</span>
          </div>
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

        <YoutubeSignIn />

        <div className="dfoot">
          <div className="footmsg">
            <span role="status" className={`msg ${statusKind}`}>{status}</span>
            {acceptsKey && <small>API keys are saved immediately.</small>}
          </div>
          <div className="actions">
            <button type="button" className="ghost" onClick={close}>{dirty ? 'Discard' : 'Close'}</button>
            <button type="button" disabled={!dirty || !!blocker || saving || keyBusy} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
