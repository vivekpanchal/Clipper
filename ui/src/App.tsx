import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, type Candidate, type Health, type Project, type Publish } from './api'
import CommentaryPanel from './CommentaryPanel'
import { SLOTS, tidy, type Lines } from './commentary'
import CopyButton from './CopyButton'
import Dashboard from './Dashboard'
import { fmt, isActive, STAGE_LABEL } from './format'
import { usePref } from './prefs'
import PublishDialog from './PublishDialog'
import { providerLabel } from './publishing'
import SettingsDialog from './SettingsDialog'

const STEPS = [
  { key: 'ingest', label: 'Download' },
  { key: 'audio', label: 'Audio' },
  { key: 'asr', label: 'Transcribe' },
  { key: 'highlights', label: 'Highlights' },
] as const
const RUBRIC_LABEL: Record<string, string> = { hook: 'Hook', standalone: 'Stands alone', payoff: 'Payoff', interest: 'Interest', density: 'Tightness' }

function usePolling(fn: () => Promise<void>, ms: number) {
  useEffect(() => {
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => { try { await fn() } catch { /* transient */ } if (live) timer = setTimeout(tick, ms) }
    tick()
    return () => { live = false; clearTimeout(timer) }
  }, [fn, ms])
}

/** The open project lives in the URL hash, so reload and the Back button keep working. */
function useRoute(): [string | null, (id: string | null) => void] {
  const read = () => window.location.hash.slice(1) || null
  const [id, setId] = useState(read)
  useEffect(() => {
    const on = () => setId(read())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return [id, (next) => { window.location.hash = next ?? '' }]
}

export default function App() {
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [selected, setSelected] = useRoute()
  const [detail, setDetail] = useState<Project | null>(null)
  const [health, setHealth] = useState<Health | null>(null)
  const [showSettings, setShowSettings] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Publish dialog for one clip; setupFor: the clip whose Publish opened Settings because Postiz is not set up yet.
  const [publishFor, setPublishFor] = useState<string | null>(null)
  const [setupFor, setSetupFor] = useState<string | null>(null)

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
  const current = detail && detail.id === selected ? detail : null
  const missing = selected !== null && projects !== null && !projects.some((p) => p.id === selected)

  return (
    <div className="app">
      <nav className="side" aria-label="Main">
        <a className="brand" href="#">Clipper</a>
        <a className="navlink" href="#" aria-current={selected ? undefined : 'page'}>Dashboard</a>
        <div className="sidelist">
          <h2>Videos</h2>
          <ul>
            {(projects ?? []).map((p) => (
              <li key={p.id}>
                <a className="navlink" href={`#${p.id}`} aria-current={p.id === selected ? 'page' : undefined} title={p.title}>
                  <span className={`dot ${p.status}`} aria-hidden="true" />
                  <span className="ptitle">{p.title || p.id}</span>
                  <span className="sr">, {p.status}</span>
                </a>
              </li>
            ))}
          </ul>
        </div>
        <div className="sidefoot">
          <span className={`badge ${!health ? '' : llmOk && health.ffmpeg ? 'ok' : 'bad'}`}>
            {!health ? 'Checking…' : llmOk && health.ffmpeg ? 'Ready to clip' : !health.ffmpeg ? 'ffmpeg missing' : !health.llm.ok ? (health.llm.error || 'Model server offline') : 'Model not installed'}
          </span>
          <button type="button" className="ghost" onClick={() => setShowSettings(true)} disabled={!health}>Settings</button>
        </div>
      </nav>
      <main>
        {error && <div className="banner error dismiss" role="alert"><span>{error}</span><button type="button" className="ghost" onClick={() => setError(null)}>Dismiss</button></div>}
        {!selected || missing ? (
          <Dashboard projects={projects} health={health} onOpen={setSelected} onError={setError} onSettings={() => setShowSettings(true)} />
        ) : current ? (
          <ProjectView key={current.id} p={current} guard={guard} under60={health?.settings.clips.under_60 ?? false} onDeleted={() => setSelected(null)}
            publishFor={publishFor} onPublishClose={() => setPublishFor(null)}
            onPublish={(cid) => { if (health?.publish.ready) setPublishFor(cid); else { setSetupFor(cid); setShowSettings(true) } }} />
        ) : (
          <p className="empty">Loading…</p>
        )}
      </main>
      {showSettings && health && (
        <SettingsDialog health={health} focus={setupFor ? 'publish' : undefined}
          onPublishReady={() => setPublishFor(setupFor)}
          onClose={() => { setShowSettings(false); setSetupFor(null); loadHealth() }} />
      )}
    </div>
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

type Guard = (f: () => Promise<unknown>) => Promise<void>
type PublishProps = { publishFor: string | null; onPublish: (cid: string) => void; onPublishClose: () => void }

function ProjectView({ p, guard, under60, onDeleted, publishFor, onPublish, onPublishClose }: { p: Project; guard: Guard; under60: boolean; onDeleted: () => void } & PublishProps) {
  const running = isActive(p)
  const cands = p.candidates ?? []
  const anyDone = cands.some((c) => c.latest_render?.status === 'done')
  const [view, setView] = usePref<View>('clipper.view', 'list', ['list', 'grid'])
  const [sort, setSort] = usePref<Sort>('clipper.sort', 'rank', ['rank', 'time'])
  const [hideSkipped, setHideSkipped] = useState(false)
  const skipped = cands.filter((c) => c.state === 'rejected').length
  // `cands` is a fresh array every render (derived from props), so useMemo would never hit anyway: just compute it.
  const shown = (hideSkipped ? cands.filter((c) => c.state !== 'rejected') : [...cands])
    .sort(sort === 'time' ? (x, y) => x.start_s - y.start_s : (x, y) => x.rank - y.rank)
  const rerun = (from?: string) => {
    if (cands.length && !confirm('Re-running replaces all clips. Your edits, voice recordings and rendered videos for them will be deleted. Continue?')) return
    guard(() => api.retry(p.id, from))
  }

  return (
    <div>
      <div className="phead">
        <div>
          <a className="back" href="#">← Dashboard</a>
          <h1>{p.title}</h1>
          <div className="pmeta">
            <span className={`pill ${p.status}`}>{p.status}</span>
            {p.duration_s ? <span>{fmt(p.duration_s)} long</span> : null}
            {p.language ? <span>language: {p.language}</span> : null}
          </div>
        </div>
        <div className="actions">
          {running && <button className="ghost" onClick={() => guard(() => api.cancel(p.id))}>Cancel</button>}
          {!running && <button className="ghost" onClick={() => rerun()}>Re-run</button>}
          {!running && p.status === 'ready' && <button className="ghost" onClick={() => rerun('asr')}>Re-transcribe</button>}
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
          <div className={`cands ${view}`}>
            {shown.map((c) => <CandidateCard key={`${c.id}:${c.start_s}:${c.end_s}:${c.title}`} c={c} view={view} guard={guard} under60={under60}
              publishing={publishFor === c.id} onPublish={() => onPublish(c.id)} onPublishClose={onPublishClose} />)}
          </div>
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

type CardProps = { c: Candidate; view: View; guard: Guard; under60: boolean; publishing: boolean; onPublish: () => void; onPublishClose: () => void }

function CandidateCard({ c, view, guard, under60, publishing, onPublish, onPublishClose }: CardProps) {
  // Local edits are reset by remounting (see the `key` passed from the parent) rather than an effect:
  // React is the "external system" owner of start_s/end_s/title here, so syncing them in should just be initial state.
  const [start, setStart] = useState(c.start_s)
  const [end, setEnd] = useState(c.end_s)
  const [title, setTitle] = useState(c.title)
  const [style, setStyle] = useState('pop')
  const [captions, setCaptions] = useState(true)
  const [hook, setHook] = useState(c.hook ?? '')
  const [showHook, setShowHook] = useState(true)
  const [useVoice, setUseVoice] = useState(true)
  const saved = c.commentary
  const [lines, setLines] = useState<Lines>({ intro: saved.lines.intro.text, context: saved.lines.context.text, verdict: saved.lines.verdict.text })
  const [pauseAt, setPauseAt] = useState<number | null>(saved.at_s)
  const commentaryDirty = pauseAt !== saved.at_s || SLOTS.some((k) => tidy(lines[k]) !== saved.lines[k].text)
  const dirty = start !== c.start_s || end !== c.end_s || title !== c.title || hook !== (c.hook ?? '') || commentaryDirty
  const save = () => guard(() => api.patchCandidate(c.id, { start_s: start, end_s: end, title, hook, commentary: { at_s: pauseAt, lines } }))
  const recorded = SLOTS.filter((k) => saved.lines[k].file)
  // Matches the server: each recorded line is followed by a short breath.
  const total = end - start + (useVoice ? recorded.reduce((t, k) => t + saved.lines[k].dur + 0.25, 0) : 0)
  const tooLong = under60 && total > 59.5
  const render = () => guard(() => api.render(c.id, { style, captions, hook: showHook, voice: useVoice }))
  const r = c.latest_render
  const busy = r?.status === 'queued' || r?.status === 'running'
  // Publishing uses the newest finished render; it is stale when the clip, its hook or its commentary changed since.
  const done = c.renders.find((x) => x.status === 'done') ?? null
  const stale = !!done && done.stale
  const publishBlock = !done ? 'Render this clip to publish it.' : dirty ? 'Save your edits before publishing.' : null
  const rub = c.scores.rubric
  const pct = Math.round(c.final_score * 100)
  const skipped = c.state === 'rejected'
  const tags = c.hashtags.join(' ')
  const everything = [title, '', c.shorts_description, '', tags].join('\n').trim()
  const src = useMemo(() => `/api/projects/${c.project_id}/source#t=${start},${end}`, [c.project_id, start, end])

  const details = (
    <>
      {c.why && <p className="why">{c.why}</p>}
      <label>On-screen hook
        <input value={hook} maxLength={90} placeholder="Shown at the top for the first 3 seconds" onChange={(e) => setHook(e.target.value)} />
      </label>
      {rub && <RubricBars rub={rub} />}
      {c.scores.note && <small>Judge: {c.scores.note}</small>}
      <div className="times">
        <label>Start (s)<input type="number" step="0.1" value={start} onChange={(e) => setStart(+e.target.value)} /></label>
        <label>End (s)<input type="number" step="0.1" value={end} onChange={(e) => setEnd(+e.target.value)} /></label>
      </div>
      <CommentaryPanel c={c} lines={lines} pauseAt={pauseAt} start={start} end={end} guard={guard} onLines={setLines} onPauseAt={setPauseAt} />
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
              <label className="check"><input type="checkbox" checked={showHook && !!hook.trim()} disabled={!hook.trim()} onChange={(e) => setShowHook(e.target.checked)} /><span>Hook</span></label>
              {recorded.length > 0 && <label className="check"><input type="checkbox" checked={useVoice} onChange={(e) => setUseVoice(e.target.checked)} /><span>My commentary</span></label>}
              <button className={done ? 'ghost' : ''} disabled={busy || dirty || tooLong} onClick={render}>{r?.status === 'done' ? 'Re-render' : 'Render'}</button>
              {r?.status === 'done' && <a className="btn ghost" href={`/api/renders/${r.id}/file?download=true`}>Download</a>}
              <button type="button" className={done ? '' : 'ghost'} disabled={!!publishBlock} aria-describedby={publishBlock ? `pubwhy-${c.id}` : undefined} onClick={onPublish}>Publish…</button>
              <button className="ghost" onClick={() => guard(() => api.patchCandidate(c.id, { state: skipped ? 'proposed' : 'rejected' }))}>{skipped ? 'Restore' : 'Skip'}</button>
            </div>
            {dirty && <div className="saverow"><button type="button" onClick={save}>Save changes</button><small>Save your edits before rendering.</small></div>}
            {recorded.length > 0 && <small>Finished length: {total.toFixed(1)} s{useVoice ? ' with your commentary' : ''}.</small>}
            {tooLong && <p className="msg warn" role="status">This Short would be {total.toFixed(1)} seconds. Trim the clip{useVoice && recorded.length > 0 ? ' or shorten your commentary' : ''} to get under 60.</p>}
            {publishBlock && <small id={`pubwhy-${c.id}`}>{publishBlock}</small>}
            {c.publishes.length > 0 && (
              <ul className="pubchips" aria-label="Publishing">
                {c.publishes.map((p) => <PubChip key={p.id} p={p} onRetry={(again) => guard(() => api.retryPublish(p.id, again))} />)}
              </ul>
            )}
          </div>
        </div>
      </article>
      {publishing && done && (
        <PublishDialog c={c} render={done} stale={stale} onClose={onPublishClose} onSent={() => guard(async () => {})}
          onRerender={render} />
      )}
    </section>
  )
}

function PubChip({ p, onRetry }: { p: Publish; onRetry: (postAgain: boolean) => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const who = `${providerLabel(p.provider)} · ${p.channel_name}`
  // Postiz accepting a post is not the platform publishing it, so "Sent to Postiz", never "Posted".
  const text = p.status === 'sending' ? 'Sending…'
    : p.status === 'scheduled' ? `Scheduled for ${p.scheduled_at ? new Date(p.scheduled_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : ''}`
    : p.status === 'inbox' ? 'In TikTok inbox · open the TikTok app to finish posting'
    : p.status === 'posted' ? `Sent to Postiz${p.visibility ? ` · ${p.visibility}` : ''}`
    : p.status === 'unknown' ? "Clipper couldn't confirm this post. Check Postiz before posting again."
    : `Failed: ${p.error?.message ?? 'unknown reason'}`
  const tone = p.status === 'sending' ? 'accent' : p.status === 'scheduled' ? 'muted' : p.status === 'failed' ? 'bad' : p.status === 'unknown' ? 'warn' : 'ok'
  // A passed schedule needs a new time from the Publish dialog, not a Retry.
  const canRetry = p.status === 'failed' && p.error?.code !== 'schedule_passed'
  const run = async (again: boolean) => {
    setBusy(true)
    try { await onRetry(again) } finally { setBusy(false); setConfirming(false) }
  }
  return (
    <li className={`pubchip ${tone}`} title={`${who}: ${text}`}>
      <b className="pubwho">{who}</b>
      <span>{text}</span>
      {canRetry && (
        <button type="button" className="ghost" disabled={busy} aria-label={`Retry ${who}`} onClick={() => run(false)}>{busy ? 'Retrying…' : 'Retry'}</button>
      )}
      {p.status === 'unknown' && !confirming && (
        <button type="button" className="ghost" disabled={busy} onClick={() => setConfirming(true)}>Post again anyway</button>
      )}
      {p.status === 'unknown' && confirming && (
        <span className="pubconfirm" role="group" aria-label={`Post again to ${who}`}>
          <span>If Postiz already has this post, a second copy goes out.</span>
          <button type="button" className="danger" disabled={busy} autoFocus onClick={() => run(true)}>{busy ? 'Sending…' : 'Post again'}</button>
          <button type="button" className="ghost" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
        </span>
      )}
    </li>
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
