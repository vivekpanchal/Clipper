import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, type Candidate, type Health, type Project } from './api'
import CopyButton from './CopyButton'
import SettingsDialog from './SettingsDialog'

const STEPS = [
  { key: 'ingest', label: 'Download' },
  { key: 'audio', label: 'Audio' },
  { key: 'asr', label: 'Transcribe' },
  { key: 'highlights', label: 'Highlights' },
] as const
const STAGE_LABEL: Record<string, string> = {
  queued: 'Queued', preflight: 'Checking setup', ingest: 'Downloading video', audio: 'Extracting audio',
  asr: 'Transcribing speech', highlights: 'Finding highlights', done: 'Ready', cancelled: 'Cancelled', interrupted: 'Interrupted',
}
const RUBRIC_LABEL: Record<string, string> = { hook: 'Hook', standalone: 'Stands alone', payoff: 'Payoff', interest: 'Interest', density: 'Tightness' }
const fmt = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`
const isActive = (p: Project) => p.status === 'running' || p.status === 'queued'

/** Preference kept in localStorage; storage can be blocked, so every access is guarded. */
function usePref<T extends string>(key: string, initial: T, allowed: readonly T[]): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    try { const s = localStorage.getItem(key) as T | null; return s && allowed.includes(s) ? s : initial } catch { return initial }
  })
  const set = (next: T) => { setV(next); try { localStorage.setItem(key, next) } catch { /* ignore */ } }
  return [v, set]
}

function usePolling(fn: () => Promise<void>, ms: number) {
  useEffect(() => {
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => { try { await fn() } catch { /* transient */ } if (live) timer = setTimeout(tick, ms) }
    tick()
    return () => { live = false; clearTimeout(timer) }
  }, [fn, ms])
}

export default function App() {
  const [projects, setProjects] = useState<Project[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [detail, setDetail] = useState<Project | null>(null)
  const [health, setHealth] = useState<Health | null>(null)
  const [showSettings, setShowSettings] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    setProjects(await api.projects())
    if (selected) setDetail(await api.project(selected))
  }, [selected])
  usePolling(refresh, 1500)
  const loadHealth = useCallback(async () => setHealth(await api.health()), [])
  usePolling(loadHealth, 15000)

  const guard = async (fn: () => Promise<unknown>) => {
    setError(null)
    try { await fn(); await refresh() } catch (e) { setError((e as Error).message) }
  }
  const llmOk = !!health?.llm.ok && !!health?.llm.model_present

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">Clipper</div>
        <div className="badges">
          <span className={`badge ${health?.ffmpeg ? 'ok' : 'bad'}`}>{health?.ffmpeg ? `ffmpeg · ${health.encoder === 'h264_nvenc' ? 'GPU encode' : 'CPU encode'}` : 'ffmpeg missing'}</span>
          <span className={`badge ${llmOk ? 'ok' : 'bad'}`}>
            {!health ? 'Checking…' : !health.llm.ok ? 'Model server offline' : health.llm.model_present ? health.settings.llm.model : `Model "${health.settings.llm.model}" not installed`}
          </span>
          <button className="ghost" onClick={() => setShowSettings(true)}>Settings</button>
        </div>
      </header>
      {error && <div className="banner error top" role="alert" onClick={() => setError(null)}>{error} <small>(click to dismiss)</small></div>}
      <div className="layout">
        <aside aria-label="Projects">
          <Import onCreate={(p) => { setSelected(p.id); setDetail(null) }} onError={setError} />
          <ul className="projects">
            {projects.map((p) => (
              <li key={p.id}>
                <button className="item" aria-current={p.id === selected} onClick={() => { setSelected(p.id); setDetail(null) }}>
                  <div className="ptitle">{p.title || p.id}</div>
                  <div className="pmeta"><span className={`pill ${p.status}`}>{p.status}</span><span>{STAGE_LABEL[p.stage] ?? p.stage}</span></div>
                  {isActive(p) && <progress max={1} value={p.progress} aria-label={`${p.title} progress`} />}
                </button>
              </li>
            ))}
            {projects.length === 0 && <li className="empty">Nothing here yet.</li>}
          </ul>
        </aside>
        <main>
          {detail ? (
            <ProjectView p={detail} guard={guard} onDeleted={() => { setSelected(null); setDetail(null) }} />
          ) : selected ? (
            <p className="empty">Loading…</p>
          ) : (
            <section className="hero">
              <h2>Turn a long video into Shorts and Reels</h2>
              <ol>
                <li>Paste a YouTube link or a video file path on the left.</li>
                <li>Confirm you own it or have permission to use it.</li>
                <li>Review the highlights it finds, render, and export.</li>
              </ol>
              <small>Everything runs on this computer with your local model.</small>
            </section>
          )}
        </main>
      </div>
      {showSettings && health && <SettingsDialog health={health} onClose={() => { setShowSettings(false); loadHealth() }} />}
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
      <h2>New project</h2>
      <input aria-label="YouTube URL or video file path" autoComplete="off" placeholder="YouTube URL or C:\videos\talk.mp4" value={src} onChange={(e) => setSrc(e.target.value)} />
      <label className="check"><input type="checkbox" checked={ok} onChange={(e) => setOk(e.target.checked)} /><span>I own this video or have permission to use it</span></label>
      <button type="submit" disabled={!src.trim() || !ok || busy}>{busy ? 'Starting…' : 'Create clips'}</button>
    </form>
  )
}

function Stepper({ p }: { p: Project }) {
  const failedAt = p.status === 'failed' ? p.error?.stage : null
  const cur = STEPS.findIndex((s) => s.key === p.stage)
  return (
    <ol className="steps" aria-label="Pipeline progress">
      {STEPS.map((s, i) => {
        const state = p.status === 'ready' ? 'done' : failedAt === s.key ? 'failed' : cur > i ? 'done' : cur === i && isActive(p) ? 'active' : 'todo'
        return <li key={s.key} className={state} aria-current={state === 'active' ? 'step' : undefined}><b>{s.label}</b></li>
      })}
    </ol>
  )
}

type View = 'list' | 'grid'
type Sort = 'rank' | 'time'

function ProjectView({ p, guard, onDeleted }: { p: Project; guard: (f: () => Promise<unknown>) => Promise<void>; onDeleted: () => void }) {
  const running = isActive(p)
  const cands = p.candidates ?? []
  const anyDone = cands.some((c) => c.latest_render?.status === 'done')
  const [view, setView] = usePref<View>('clipper.view', 'list', ['list', 'grid'])
  const [sort, setSort] = usePref<Sort>('clipper.sort', 'rank', ['rank', 'time'])
  const [hideSkipped, setHideSkipped] = useState(false)
  const skipped = cands.filter((c) => c.state === 'rejected').length
  const shown = useMemo(() => {
    const a = hideSkipped ? cands.filter((c) => c.state !== 'rejected') : [...cands]
    return a.sort(sort === 'time' ? (x, y) => x.start_s - y.start_s : (x, y) => x.rank - y.rank)
  }, [cands, sort, hideSkipped])

  return (
    <div>
      <div className="phead">
        <div>
          <h2>{p.title}</h2>
          <div className="pmeta">
            <span className={`pill ${p.status}`}>{p.status}</span>
            {p.duration_s ? <span>{fmt(p.duration_s)} long</span> : null}
            {p.language ? <span>language: {p.language}</span> : null}
          </div>
        </div>
        <div className="actions">
          {running && <button className="ghost" onClick={() => guard(() => api.cancel(p.id))}>Cancel</button>}
          {!running && <button className="ghost" onClick={() => guard(() => api.retry(p.id))}>Re-run</button>}
          {!running && p.status === 'ready' && <button className="ghost" onClick={() => guard(() => api.retry(p.id, 'asr'))}>Re-transcribe</button>}
          {anyDone && <button onClick={() => guard(() => api.exportZip(p.id))}>Export ZIP</button>}
          {!running && <button className="ghost danger" onClick={() => { if (confirm('Delete this project and its files?')) guard(async () => { await api.remove(p.id); onDeleted() }) }}>Delete</button>}
        </div>
      </div>
      <Stepper p={p} />
      <div className="runstatus" role="status">
        {running ? (<><progress max={1} value={p.progress} aria-label="Overall progress" style={{ maxInlineSize: 360 }} /><span>{STAGE_LABEL[p.stage] ?? p.stage} · {Math.round(p.progress * 100)}%</span></>) : p.status === 'ready' ? `${cands.length} clips ready to review` : null}
      </div>
      {p.error && <div className="banner error" role="alert"><b>{STAGE_LABEL[p.error.stage] ?? p.error.stage} failed.</b> {p.error.message}</div>}

      {cands.length > 0 && (
        <>
          <div className="viewbar">
            <div role="group" aria-label="Layout" className="seg">
              <button type="button" aria-pressed={view === 'list'} onClick={() => setView('list')}>
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 6h16M4 12h16M4 18h16" /></svg>List
              </button>
              <button type="button" aria-pressed={view === 'grid'} onClick={() => setView('grid')}>
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"><rect x="4" y="4" width="7" height="7" rx="1" /><rect x="13" y="4" width="7" height="7" rx="1" /><rect x="4" y="13" width="7" height="7" rx="1" /><rect x="13" y="13" width="7" height="7" rx="1" /></svg>Grid
              </button>
            </div>
            <label className="inline">Sort by
              <select value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
                <option value="rank">Best first (rank)</option>
                <option value="time">Order in video</option>
              </select>
            </label>
            {skipped > 0 && <label className="check inline"><input type="checkbox" checked={hideSkipped} onChange={(e) => setHideSkipped(e.target.checked)} /><span>Hide skipped ({skipped})</span></label>}
            <span className="count" role="status">{shown.length} of {cands.length} shown</span>
          </div>
          <div className={`cands ${view}`}>{shown.map((c) => <CandidateCard key={c.id} c={c} view={view} guard={guard} />)}</div>
        </>
      )}
      <details className="log"><summary>Activity log</summary>
        {(p.events ?? []).map((e, i) => <div key={i} className={`ev ${e.level}`}>{e.ts.slice(11, 19)} {e.message}</div>)}
      </details>
    </div>
  )
}

function RubricBars({ rub }: { rub: Record<string, number> }) {
  return (
    <ul className="rubric" aria-label="Score breakdown">
      {Object.entries(rub).map(([k, v]) => (
        <li key={k}>
          <span>{RUBRIC_LABEL[k] ?? k}</span>
          <span className="bar5" aria-hidden="true"><i style={{ inlineSize: `${v * 20}%` }} /></span>
          <b>{v}/5</b>
        </li>
      ))}
    </ul>
  )
}

function CandidateCard({ c, view, guard }: { c: Candidate; view: View; guard: (f: () => Promise<unknown>) => Promise<void> }) {
  const [start, setStart] = useState(c.start_s)
  const [end, setEnd] = useState(c.end_s)
  const [title, setTitle] = useState(c.title)
  const [style, setStyle] = useState('pop')
  const [captions, setCaptions] = useState(true)
  useEffect(() => { setStart(c.start_s); setEnd(c.end_s); setTitle(c.title) }, [c.start_s, c.end_s, c.title])
  const dirty = start !== c.start_s || end !== c.end_s || title !== c.title
  const r = c.latest_render
  const busy = r?.status === 'queued' || r?.status === 'running'
  const rub = c.scores.rubric
  const pct = Math.round(c.final_score * 100)
  const skipped = c.state === 'rejected'
  const tags = c.hashtags.join(' ')
  const everything = [title, '', c.shorts_description, '', tags].join('\n').trim()
  const src = useMemo(() => `/api/projects/${c.project_id}/source#t=${start},${end}`, [c.project_id, start, end])

  const details = (
    <>
      {c.why && <p className="why">{c.why}</p>}
      {c.hook && <p className="hook">“{c.hook}”</p>}
      {rub && <RubricBars rub={rub} />}
      {c.scores.note && <small>Judge: {c.scores.note}</small>}
      <div className="times">
        <label>Start (s)<input type="number" step="0.1" value={start} onChange={(e) => setStart(+e.target.value)} /></label>
        <label>End (s)<input type="number" step="0.1" value={end} onChange={(e) => setEnd(+e.target.value)} /></label>
        {dirty && <button className="ghost" onClick={() => guard(() => api.patchCandidate(c.id, { start_s: start, end_s: end, title }))}>Save changes</button>}
      </div>
      <details><summary>Source preview and trim check</summary><video key={src} src={src} controls preload="metadata" /></details>
      <details open={view === 'list'}><summary>Publish copy</summary>
        <div className="copyblocks">
          <CopyBlock label="Title" what="title" text={title} />
          <CopyBlock label="Shorts description" what="Shorts description" text={c.shorts_description} />
          <CopyBlock label="Reel caption" what="Reel caption" text={c.reels_caption} />
          <CopyBlock label="Hashtags" what="hashtags" text={tags} />
          <CopyBlock label="Thumbnail text" what="thumbnail text" text={c.thumb_text} />
          <div><CopyButton text={everything} what="title, description and hashtags" short="Copy all (title + description + tags)" /></div>
        </div>
      </details>
    </>
  )

  return (
    <section className={`card ${c.state}`} aria-label={`Clip ${c.rank}: ${c.title}`}>
      <article>
        <div className="cardhead">
          <span className={`rank ${c.rank <= 3 ? `r${c.rank}` : ''}`} title={`Ranked ${c.rank} by overall score`}>#{c.rank}</span>
          <span className={`score ${pct >= 65 ? '' : pct >= 45 ? 'mid' : 'low'}`} title="Overall score: rubric 70%, ranking 15%, delivery 15%">{pct}</span>
          {c.rank === 1 && !skipped && <span className="toppick">Top pick</span>}
          {skipped && <span className="cat">Skipped</span>}
          <span className="cat">{c.category}</span>
          <span>{fmt(start)}–{fmt(end)} · {Math.round(end - start)}s</span>
        </div>
        <div className="cbody">
          <div className="media">
            {r?.status === 'done'
              ? <video key={r.id} src={`/api/renders/${r.id}/file`} controls preload="metadata" className="out" aria-label="Rendered vertical clip" />
              : <div className={`ph ${busy ? 'busy' : ''}`}>{busy ? 'Rendering…' : 'Not rendered yet'}</div>}
            {r?.status === 'failed' && <div className="banner error" role="alert">{r.error}</div>}
          </div>
          <div className="info">
            <input className="title" aria-label="Clip title" value={title} onChange={(e) => setTitle(e.target.value)} />
            <div className="quickcopy">
              <CopyButton text={title} what="title" short="Title" />
              <CopyButton text={c.shorts_description} what="description" short="Description" />
              <CopyButton text={tags} what="hashtags" short="Tags" />
            </div>
            {view === 'grid' ? <details className="more"><summary>Details and edit</summary>{details}</details> : details}
            <div className="renderrow">
              <select aria-label="Caption style" value={style} onChange={(e) => setStyle(e.target.value)}><option value="pop">Pop captions</option><option value="clean">Clean captions</option><option value="boxed">Boxed captions</option></select>
              <label className="check"><input type="checkbox" checked={captions} onChange={(e) => setCaptions(e.target.checked)} /><span>Captions</span></label>
              <button disabled={busy || dirty} onClick={() => guard(() => api.render(c.id, style, captions))}>{r?.status === 'done' ? 'Re-render' : 'Render'}</button>
              {r?.status === 'done' && <a className="btn ghost" href={`/api/renders/${r.id}/file?download=true`}>Download</a>}
              <button className="ghost" onClick={() => guard(() => api.patchCandidate(c.id, { state: skipped ? 'proposed' : 'rejected' }))}>{skipped ? 'Restore' : 'Skip'}</button>
            </div>
            {dirty && <small>Save your edits before rendering.</small>}
          </div>
        </div>
      </article>
    </section>
  )
}

function CopyBlock({ label, what, text }: { label: string; what: string; text: string }) {
  return (
    <div className="copyblock">
      <div className="copyhead"><b>{label}</b><CopyButton text={text} what={what} /></div>
      <p className="copytext">{text || <small>Nothing generated yet.</small>}</p>
    </div>
  )
}
