import { useState } from 'react'
import { api, type Health, type Project } from './api'
import { fmt, isActive, STAGE_LABEL } from './format'

type Props = {
  projects: Project[] | null
  health: Health | null
  onOpen: (id: string) => void
  onError: (m: string) => void
  onSettings: () => void
}

export default function Dashboard({ projects, health, onOpen, onError, onSettings }: Props) {
  const list = projects ?? []
  const sum = (k: 'clip_count' | 'rendered_count') => list.reduce((n, p) => n + (p[k] ?? 0), 0)
  const stats = [
    ['Videos', list.length],
    ['Clips found', sum('clip_count')],
    ['Clips rendered', sum('rendered_count')],
    ['Processing now', list.filter(isActive).length],
  ] as const

  return (
    <div className="dash">
      <div className="phead">
        <h1>Dashboard</h1>
      </div>

      <Import onCreate={(p) => onOpen(p.id)} onError={onError} />

      <dl className="stats">
        {stats.map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd>{projects ? value : '–'}</dd></div>
        ))}
      </dl>

      <div className="dashcols">
        <section aria-labelledby="videos-h">
          <h2 id="videos-h">Your videos</h2>
          {!projects ? (
            <p className="empty">Loading…</p>
          ) : list.length === 0 ? (
            <p className="empty box">No videos yet. Paste a link or a file path above to create your first clips.</p>
          ) : (
            <ul className="vgrid">
              {list.map((p) => <VideoCard key={p.id} p={p} onOpen={onOpen} />)}
            </ul>
          )}
        </section>
        <SystemPanel health={health} onSettings={onSettings} />
      </div>
    </div>
  )
}

function Import({ onCreate, onError }: { onCreate: (p: Project) => void; onError: (m: string) => void }) {
  const [src, setSrc] = useState('')
  const [ok, setOk] = useState(false)
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try { const p = await api.create(src.trim(), ok); setSrc(''); onCreate(p) } catch (err) { onError((err as Error).message) } finally { setBusy(false) }
  }
  return (
    <form className="import" onSubmit={submit}>
      <label htmlFor="source">New video</label>
      <div className="importrow">
        <input id="source" autoComplete="off" placeholder="YouTube URL or C:\videos\talk.mp4" value={src} onChange={(e) => setSrc(e.target.value)} />
        <button type="submit" disabled={!src.trim() || !ok || busy}>{busy ? 'Starting…' : 'Create clips'}</button>
      </div>
      <label className="check"><input type="checkbox" checked={ok} onChange={(e) => setOk(e.target.checked)} /><span>I own this video or have permission to use it</span></label>
    </form>
  )
}

function VideoCard({ p, onOpen }: { p: Project; onOpen: (id: string) => void }) {
  const [broken, setBroken] = useState(false)
  // shortcut: the browser seeks the full source for each thumbnail, generate image files server-side once the list gets long
  const showFrame = p.path && p.duration_s && !broken
  return (
    <li>
      <button type="button" className="vcard" onClick={() => onOpen(p.id)}>
        <span className="thumb">
          {showFrame
            ? <video src={`/api/projects/${p.id}/source#t=${Math.round(p.duration_s! * 0.1)}`} preload="metadata" muted playsInline tabIndex={-1} aria-hidden="true" onError={() => setBroken(true)} />
            : <span className="nothumb">{isActive(p) ? 'Processing' : 'No preview'}</span>}
          {p.duration_s ? <span className="dur">{fmt(p.duration_s)}</span> : null}
        </span>
        <span className="vbody">
          <span className="vtitle">{p.title || p.id}</span>
          <span className="pmeta">
            <span className={`pill ${p.status}`}>{p.status}</span>
            <span>{isActive(p) ? `${STAGE_LABEL[p.stage] ?? p.stage} · ${Math.round(p.progress * 100)}%` : `${p.clip_count ?? 0} clips · ${p.rendered_count ?? 0} rendered`}</span>
          </span>
          {isActive(p)
            ? <progress max={1} value={p.progress} aria-label={`${p.title} progress`} />
            : <span className="vdate">Added {new Date(p.created_at).toLocaleDateString()}</span>}
        </span>
      </button>
    </li>
  )
}

function SystemPanel({ health, onSettings }: { health: Health | null; onSettings: () => void }) {
  const rows = health
    ? [
        ['Language model', !health.llm.ok ? (health.llm.error || 'Server offline') : health.llm.model_present ? health.settings.llm.model : `${health.settings.llm.model} not installed`, health.llm.ok && health.llm.model_present],
        ['Video encoder', !health.ffmpeg ? 'ffmpeg missing' : health.encoder === 'h264_nvenc' ? 'GPU (NVENC)' : 'CPU', health.ffmpeg],
        ['Transcription', health.settings.asr.model, true],
        ['Free disk', `${health.free_gb} GB`, health.free_gb >= 3],
        ['Clips per video', `${health.settings.clips.count}, about ${health.settings.clips.target_s} s each`, true],
      ] as const
    : []
  return (
    <aside className="system" aria-labelledby="system-h">
      <h2 id="system-h">This computer</h2>
      {!health && <p className="empty">Checking…</p>}
      <dl>
        {rows.map(([label, value, good]) => (
          <div key={label}><dt>{label}</dt><dd className={good ? '' : 'bad'}>{value}</dd></div>
        ))}
      </dl>
      <button type="button" className="ghost" disabled={!health} onClick={onSettings}>Change settings</button>
    </aside>
  )
}
