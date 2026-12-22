import { useEffect, useRef, useState } from 'react'
import { api, type Channel, type Health, type LlmModels, type Preset, type PublishSettings, type Settings } from './api'
import {
  appUrl, CLOUD_URL, effectiveUrl, hostOf as postizHost, KEY_HELP, METHOD_LABEL, normalizeSelfUrl, POST_TYPE_LABEL, PRIVACY_LABEL,
  providerLabel, sameUrl as samePostizUrl, SIGNUP, VISIBILITY_LABEL,
} from './publishing'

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


type PublishingProps = {
  value: PublishSettings
  onChange: (patch: Partial<PublishSettings>) => void
  setup: boolean
  onConnected: () => void
}

/** Settings > Publishing: Postiz address, key, connection test, connected accounts and per-platform defaults. */
function Publishing({ value: p, onChange, setup, onConnected }: PublishingProps) {
  const box = useRef<HTMLFieldSetElement>(null)
  const keyInput = useRef<HTMLInputElement>(null)
  const [saved, setSaved] = useState<{ saved: boolean; base_url: string | null } | null>(null)
  const [apiKey, setApiKey] = useState('')
  const [replacing, setReplacing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [test, setTest] = useState<{ kind: 'ok' | 'error' | ''; text: string } | null>(null)
  const [channels, setChannels] = useState<Channel[] | null>(null)
  const base = effectiveUrl(p)
  const keyHere = !!saved?.saved && !!saved.base_url && !!base && samePostizUrl(saved.base_url, base)
  const keyElsewhere = !!saved?.saved && !keyHere
  const pasted = apiKey.trim()
  const showInput = !keyHere || replacing

  useEffect(() => { api.publishKey().then(setSaved).catch(() => setSaved({ saved: false, base_url: null })) }, [])
  useEffect(() => {
    if (!setup) return
    box.current?.scrollIntoView({ block: 'start' })
    keyInput.current?.focus()
  }, [setup, saved])

  const listChannels = async (url: string, announce: boolean) => {
    const r = await api.testPublish(url)
    if (!r.ok) { setChannels(null); setTest({ kind: 'error', text: r.error?.message ?? 'The test failed.' }); return false }
    setChannels(r.channels)
    if (announce) {
      setTest(r.channels.length
        ? { kind: 'ok', text: `Connected. ${r.channels.length} ${r.channels.length === 1 ? 'account' : 'accounts'} found.` }
        : { kind: 'error', text: 'Connected, but no accounts are linked in Postiz yet. Connect them in Postiz, then press Refresh.' })
    }
    return r.channels.length > 0
  }

  // Accounts are listed when the dialog opens, if a key is saved for this address.
  const listedFor = useRef<string | null>(null)
  useEffect(() => {
    if (!keyHere || !base || listedFor.current === base) return
    listedFor.current = base
    listChannels(base, false).catch(() => {})
  }, [keyHere, base])

  const storeKey = async (): Promise<boolean> => {
    if (!pasted) return true
    if (!base) { setTest({ kind: 'error', text: "That isn't a web address. Example: https://postiz.example.com" }); return false }
    try {
      await api.savePublishKey(pasted, base)
      setSaved({ saved: true, base_url: base })
      setApiKey('')
      setReplacing(false)
      return true
    } catch (e) {
      setTest({ kind: 'error', text: `Could not save the key: ${(e as Error).message}` })
      return false
    }
  }

  const runTest = async () => {
    if (!base) { setTest({ kind: 'error', text: "That isn't a web address. Example: https://postiz.example.com" }); return }
    setBusy(true)
    setTest({ kind: '', text: 'Testing…' })
    try {
      if (!(await storeKey())) return
      const ok = await listChannels(base, true)
      if (ok && setup) {
        if (!p.consented) { setTest({ kind: 'error', text: 'Tick the box in Settings > Publishing to allow uploads to Postiz.' }); return }
        onConnected()
      }
    } catch (e) {
      setTest({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  const removeKey = async () => {
    setBusy(true)
    try {
      await api.removePublishKey()
      setSaved({ saved: false, base_url: null })
      setChannels(null)
      setTest(null)
      listedFor.current = null
    } catch (e) {
      setTest({ kind: 'error', text: `Could not remove the key: ${(e as Error).message}` })
    } finally {
      setBusy(false)
    }
  }

  const d = p.defaults
  const setDefaults = <K extends keyof PublishSettings['defaults']>(k: K, patch: Partial<PublishSettings['defaults'][K]>) =>
    onChange({ defaults: { ...d, [k]: { ...d[k], ...patch } } })

  return (
    <fieldset ref={box} id="settings-publishing">
      <legend>Publishing</legend>
      {setup && (
        <p className="hint">
          Postiz posts your clips to TikTok, YouTube, Instagram and Facebook. <a href={SIGNUP} target="_blank" rel="noreferrer">Sign up or self-host it free.</a>
        </p>
      )}
      <label>Postiz
        <select value={p.mode} onChange={(e) => { setTest(null); onChange({ mode: e.target.value as PublishSettings['mode'] }) }}>
          <option value="self">Self-hosted</option>
          <option value="cloud">Postiz Cloud</option>
        </select>
      </label>
      {p.mode === 'cloud' ? (
        <div className="field">
          <span className="flabel">Postiz address</span>
          <span className="rotext">{CLOUD_URL}</span>
        </div>
      ) : (
        <label>Postiz address
          <input value={p.base_url} spellCheck={false} placeholder="https://postiz.example.com" aria-invalid={!base && p.base_url.trim() !== ''}
            onChange={(e) => { setTest(null); onChange({ base_url: e.target.value }) }}
            onBlur={() => { const n = normalizeSelfUrl(p.base_url); if (n && n !== p.base_url) onChange({ base_url: n }) }} />
        </label>
      )}
      {p.mode === 'self' && <p className="hint">Postiz running in Docker on this computer is at http://localhost:4007.</p>}
      {p.mode === 'self' && !base && p.base_url.trim() !== '' && <p className="hint warn" role="alert">That isn't a web address. Example: https://postiz.example.com</p>}

      <div className="field">
        {!showInput ? (
          <>
            <span className="flabel">API key</span>
            <div className="keyrow">
              <span className="keysaved">Key saved</span>
              <button type="button" className="ghost" disabled={busy} onClick={() => { setReplacing(true); setTest(null) }}>Replace</button>
              <button type="button" className="ghost danger" disabled={busy} onClick={removeKey}>Remove</button>
            </div>
          </>
        ) : (
          <>
            <label htmlFor="postiz-key" className="flabel">API key</label>
            <div className="keyrow">
              <input id="postiz-key" ref={keyInput} type="password" autoComplete="off" spellCheck={false} value={apiKey}
                onChange={(e) => { setTest(null); setApiKey(e.target.value) }} placeholder="Paste your Postiz key" />
              <button type="button" className="ghost" disabled={!pasted || busy} onClick={() => { setTest(null); storeKey() }}>Save key</button>
              {replacing && <button type="button" className="ghost" onClick={() => { setReplacing(false); setApiKey('') }}>Cancel</button>}
              {keyElsewhere && !replacing && <button type="button" className="ghost danger" disabled={busy} onClick={removeKey}>Remove</button>}
            </div>
          </>
        )}
        <small>
          Stored in your system's credential store, and only sent to the Postiz address it was saved with.{' '}
          <a href={KEY_HELP} target="_blank" rel="noreferrer">Where do I find my API key?</a>
        </small>
        {keyElsewhere && saved?.base_url && (
          <p className="hint warn">Your saved key is for {postizHost(saved.base_url)}. Save a key for this address.</p>
        )}
      </div>

      <div className="testrow">
        <button type="button" className="ghost" onClick={runTest} disabled={busy || !base || (!keyHere && !pasted)}>Test connection</button>
        <span role="status" className={`msg ${test?.kind ?? ''}`}>{test?.text ?? ''}</span>
      </div>

      {channels && channels.length > 0 && (
        <>
          <ul className="chanlist" aria-label="Connected accounts">
            {channels.map((c) => (
              <li key={c.id} className={c.disabled || !c.supported ? 'dim' : ''}>
                <span className="pinit" aria-hidden="true">{providerLabel(c.provider).slice(0, 1).toUpperCase()}</span>
                <span className="cname" title={c.name}>{c.name}</span>
                <span className="cplat">{providerLabel(c.provider)}{c.disabled ? ' · Disabled in Postiz' : !c.supported ? ' · Not supported yet' : ''}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {keyHere && base && (
        <div className="keyrow chanactions">
          <button type="button" className="ghost" disabled={busy} onClick={() => { setTest(null); listChannels(base, true).catch((e) => setTest({ kind: 'error', text: (e as Error).message })) }}>Refresh</button>
          <a href={appUrl(p)} target="_blank" rel="noreferrer">Connect more accounts in Postiz</a>
        </div>
      )}

      <div className="row2">
        <label>YouTube visibility
          <select value={d.youtube.visibility} onChange={(e) => setDefaults('youtube', { visibility: e.target.value as PublishSettings['defaults']['youtube']['visibility'] })}>
            {Object.entries(VISIBILITY_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label>Made for kids
          <select value={d.youtube.made_for_kids ? 'yes' : 'no'} onChange={(e) => setDefaults('youtube', { made_for_kids: e.target.value === 'yes' })}>
            <option value="no">No</option>
            <option value="yes">Yes</option>
          </select>
        </label>
        <label>TikTok privacy
          <select value={d.tiktok.privacy} onChange={(e) => setDefaults('tiktok', { privacy: e.target.value as PublishSettings['defaults']['tiktok']['privacy'] })}>
            {Object.entries(PRIVACY_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label>TikTok method
          <select value={d.tiktok.method} onChange={(e) => setDefaults('tiktok', { method: e.target.value as PublishSettings['defaults']['tiktok']['method'] })}>
            {Object.entries(METHOD_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label>Instagram
          <select value={d.instagram.post_type} onChange={(e) => setDefaults('instagram', { post_type: e.target.value as PublishSettings['defaults']['instagram']['post_type'] })}>
            {Object.entries(POST_TYPE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
      </div>
      <p className="hint">Facebook posts go to Pages.</p>

      <label className="check consent">
        <input type="checkbox" checked={p.consented} onChange={(e) => onChange({ consented: e.target.checked })} />
        <span>Videos and captions are uploaded to Postiz, which posts them for you. I understand.</span>
      </label>
    </fieldset>
  )
}

type DialogProps = { health: Health; onClose: () => void; focus?: 'publish'; onPublishReady?: () => void }

export default function SettingsDialog({ health, onClose, focus, onPublishReady }: DialogProps) {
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

  const problem = validate({ ...s, llm: { ...s.llm, model } }) ?? (effectiveUrl(s.publish) ? null : 'Enter your Postiz address, for example http://localhost:4007.')
  const dirty = JSON.stringify(s) !== initial || pasted !== ''
  const blocker = problem ?? (needsConsent && !consented ? `Confirm that transcripts may be sent to ${provider === 'custom' ? hostOf(baseUrl) : label}.` : keyMissing ? `Add your ${label} API key.` : null)

  const close = () => ref.current?.close()
  const save = async (): Promise<boolean> => {
    if (blocker) { setMsg({ kind: 'error', text: blocker }); return false }
    setSaving(true)
    try {
      if (!(await storeKey())) return false
      const out = structuredClone(s)
      if (!editableUrl) out.llm.base_url = baseUrl
      out.llm.model = model.trim()
      if (out.publish.mode === 'self') out.publish.base_url = normalizeSelfUrl(out.publish.base_url) ?? out.publish.base_url
      await api.saveSettings(out)
      close()
      return true
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not save: ${(e as Error).message}` })
      return false
    } finally {
      setSaving(false)
    }
  }

  const publishConnected = async () => {
    if (!blocker) { if (await save()) onPublishReady?.(); return }
    try {
      // Only the publishing part is saved here, so an unfinished change elsewhere cannot block publishing.
      const out = { ...s.publish, base_url: s.publish.mode === 'self' ? (normalizeSelfUrl(s.publish.base_url) ?? s.publish.base_url) : s.publish.base_url }
      await api.saveSettings({ publish: out })
      close()
      onPublishReady?.()
    } catch (e) {
      setMsg({ kind: 'error', text: `Could not save: ${(e as Error).message}` })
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
            <select autoFocus={focus !== 'publish'} value={provider} onChange={(e) => pickProvider(e.target.value)} disabled={!presets.length}>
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
          <label className="check"><input type="checkbox" checked={s.clips.under_60} onChange={(e) => set('clips', { under_60: e.target.checked })} /><span>Keep every clip under 60 seconds<br /><small>YouTube blocks a longer Short worldwide if it gets a copyright claim. Your commentary counts towards the length.</small></span></label>
        </fieldset>

        <Publishing value={s.publish} onChange={(patch) => set('publish', patch)} setup={focus === 'publish'} onConnected={publishConnected} />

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
