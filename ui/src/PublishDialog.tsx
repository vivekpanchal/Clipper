import { useEffect, useMemo, useRef, useState } from 'react'
import { api, type Candidate, type Channel, type ChannelList, type Platform, type PublishOptions, type PublishTexts, type Render } from './api'
import {
  ALWAYS_PUBLIC, codePoints, METHOD_LABEL, optionsSummary, platformOf, PLATFORM_LABEL, PLATFORMS, POST_TYPE_LABEL, PRIVACY_LABEL, supportedChannels, VISIBILITY_LABEL,
} from './publishing'

const TITLE_MAX = 100
const AHEAD_MS = 5 * 60 * 1000
const SENT = new Set(['posted', 'inbox'])
const shortDate = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })

type Props = {
  c: Candidate
  render: Render
  stale: boolean
  onClose: () => void
  onSent: () => void
  onRerender: () => void
}

/** datetime-local value for a Date, in the browser's time zone. */
function localInput(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

export default function PublishDialog({ c, render, stale, onClose, onSent, onRerender }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const tags = c.hashtags.join(' ')
  const withTags = (text: string) => [text, tags].filter((x) => x && x.trim()).join('\n\n')
  const fullTitle = c.title ?? ''
  const titleCut = codePoints(fullTitle) > TITLE_MAX
  const [list, setList] = useState<ChannelList | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [opts, setOpts] = useState<PublishOptions | null>(null)
  const [whenType, setWhenType] = useState<'now' | 'schedule'>('now')
  const [at, setAt] = useState(() => localInput(new Date(Date.now() + 60 * 60 * 1000)))
  const [title, setTitle] = useState(() => [...fullTitle].slice(0, TITLE_MAX).join(''))
  const [description, setDescription] = useState(() => withTags(c.shorts_description))
  const [captions, setCaptions] = useState<Record<'tiktok' | 'instagram' | 'facebook', string>>(() => {
    const cap = withTags(c.reels_caption)
    return { tiktok: cap, instagram: cap, facebook: cap }
  })
  const [sending, setSending] = useState(false)
  const [confirmAgain, setConfirmAgain] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal() }, [])

  const fetchAll = () => Promise.all([api.publishChannels(), api.settings()]).then(([l, s]) => {
    setList(l)
    setOpts((cur) => cur ?? structuredClone(s.publish.defaults))
    // Remembered channels that are gone or disabled are dropped silently.
    const ok = new Set(supportedChannels(l.channels).map((x) => x.id))
    setSelected((cur) => (cur.length ? cur : s.publish.last_channels.filter((id) => prior.get(id)?.status !== 'unknown')).filter((id) => ok.has(id)))
  }, (e: Error) => setLoadError(e.message))
  useEffect(() => { fetchAll() }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  const load = () => { setList(null); setLoadError(null); fetchAll() }
  // The clock for "at least 5 minutes from now", refreshed while the dialog is open.
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 15000); return () => clearInterval(t) }, [])

  const channels = useMemo(() => (list?.ok ? supportedChannels(list.channels) : []), [list])
  const byPlatform = PLATFORMS.map((p) => [p, channels.filter((x) => platformOf(x.provider) === p)] as const).filter(([, xs]) => xs.length)
  const chosen = channels.filter((x) => selected.includes(x.id))
  const platforms = PLATFORMS.filter((p) => chosen.some((x) => platformOf(x.provider) === p))
  // What each channel already has from this clip: sent (or in the TikTok inbox), scheduled, or not confirmed.
  const prior = new Map(c.publishes.map((p) => [p.channel_id, p]))
  const priorNote = (id: string): string | null => {
    const p = prior.get(id)
    if (!p) return null
    if (SENT.has(p.status)) return `Already posted ${shortDate(p.finished_at ?? p.created_at)}`
    if (p.status === 'scheduled') return `Scheduled ${shortDate(p.scheduled_at ?? p.created_at)}`
    if (p.status === 'unknown') return 'Not confirmed · check Postiz'
    if (p.status === 'sending') return 'Sending now'
    return null
  }
  const reposts = chosen.filter((x) => ['posted', 'inbox', 'scheduled'].includes(prior.get(x.id)?.status ?? '')).length
  const unconfirmed = chosen.filter((x) => prior.get(x.id)?.status === 'unknown').length
  const inFlight = chosen.some((x) => prior.get(x.id)?.status === 'sending')
  const n = chosen.length

  const titleLen = codePoints(title.trim())
  const atDate = whenType === 'schedule' ? new Date(at) : null
  const tooSoon = !!atDate && (Number.isNaN(atDate.getTime()) || atDate.getTime() < now + AHEAD_MS)
  const titleBad = platforms.includes('youtube') && (titleLen < 2 || titleLen > TITLE_MAX)
  const problem = !n ? 'Select a channel' : inFlight ? 'Wait until the current send to this account finishes.' : unconfirmed > 0 && !confirmAgain ? 'Confirm you checked Postiz first.' : titleBad ? 'The YouTube title needs 2 to 100 characters.' : tooSoon ? 'Pick a time at least 5 minutes from now.' : null
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone

  const toggle = (id: string, on: boolean) => { setError(null); setSelected((cur) => (on ? [...cur.filter((x) => x !== id), id] : cur.filter((x) => x !== id))) }
  const setOpt = <K extends keyof PublishOptions>(k: K, patch: Partial<PublishOptions[K]>) => setOpts((cur) => (cur ? { ...cur, [k]: { ...cur[k], ...patch } } : cur))

  const visibility = (p: Platform): string => {
    if (!opts) return ''
    if (p === 'youtube') return `YouTube ${VISIBILITY_LABEL[opts.youtube.visibility].toLowerCase()}`
    if (p === 'tiktok') return opts.tiktok.method === 'UPLOAD' ? 'TikTok inbox (you finish posting in the app)' : `TikTok ${PRIVACY_LABEL[opts.tiktok.privacy].toLowerCase()}`
    if (p === 'instagram') return `Instagram ${POST_TYPE_LABEL[opts.instagram.post_type]}, public`
    return 'Facebook Page, public'
  }

  const submit = async () => {
    if (problem || !opts) return
    setSending(true)
    setError(null)
    const texts: PublishTexts = {}
    if (platforms.includes('youtube')) texts.youtube = { title: title.trim(), description }
    for (const p of ['tiktok', 'instagram', 'facebook'] as const) if (platforms.includes(p)) texts[p] = { caption: captions[p] }
    try {
      await api.publish(c.id, {
        render_id: render.id, channels: chosen.map((x) => x.id), texts, settings: opts,
        when: whenType === 'schedule' && atDate ? { type: 'schedule', at: atDate.toISOString() } : { type: 'now' },
      })
      onSent()
      ref.current?.close()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSending(false)
    }
  }

  const label = sending ? 'Sending…' : !n ? 'Select a channel' : whenType === 'schedule' ? `Schedule for ${plural(n, 'channel', 'channels')}` : `Publish to ${plural(n, 'channel', 'channels')}`

  return (
    <dialog ref={ref} className="pubdialog" aria-labelledby={`pub-title-${c.id}`} onClose={onClose} {...({ closedby: 'closerequest' } as object)}>
      <div className="panel">
        <header className="dhead">
          <h2 id={`pub-title-${c.id}`}>Publish clip #{c.rank}</h2>
          <button type="button" className="ghost icon" aria-label="Close" onClick={() => ref.current?.close()}>✕</button>
        </header>

        <div className="pubbody">
        {stale && (
          <div className="banner warn" role="status">
            <span>This video is older than your last edit.</span>{' '}
            <button type="button" className="ghost" onClick={() => { onRerender(); ref.current?.close() }}>Re-render</button>
          </div>
        )}

        <fieldset>
          <legend>Channels</legend>
          {loadError ? (
            <div className="keyrow"><span className="msg error">{loadError}</span><button type="button" className="ghost" onClick={load}>Try again</button></div>
          ) : !list ? (
            <p className="hint" role="status">Loading accounts…</p>
          ) : !list.ok ? (
            <div className="keyrow"><span className="msg error">{list.error?.message}</span><button type="button" className="ghost" onClick={load}>Try again</button></div>
          ) : channels.length === 0 ? (
            <p className="hint">Connected, but no accounts are linked in Postiz yet. Connect them in Postiz, then press Refresh.</p>
          ) : (
            byPlatform.map(([p, xs]) => (
              <fieldset key={p} className="chgroup">
                <legend>{PLATFORM_LABEL[p]}</legend>
                {xs.map((x: Channel) => {
                  const note = priorNote(x.id)
                  return (
                    <label key={x.id} className="check chan">
                      <input type="checkbox" checked={selected.includes(x.id)} onChange={(e) => toggle(x.id, e.target.checked)} />
                      <span className="cname" title={x.name}>{x.name}</span>
                      {ALWAYS_PUBLIC.includes(p) && <span className="pill public">Public</span>}
                      {note && <span className="hint warn">{note}</span>}
                    </label>
                  )
                })}
              </fieldset>
            ))
          )}
        </fieldset>

        <fieldset>
          <legend>When</legend>
          <div className="whenrow">
            <label className="check inline"><input type="radio" name={`when-${c.id}`} checked={whenType === 'now'} onChange={() => setWhenType('now')} /><span>Now</span></label>
            <label className="check inline"><input type="radio" name={`when-${c.id}`} checked={whenType === 'schedule'} onChange={() => setWhenType('schedule')} /><span>Schedule</span></label>
          </div>
          {whenType === 'schedule' && (
            <>
              <label>Date and time
                <input type="datetime-local" value={at} min={localInput(new Date(now + AHEAD_MS))} onChange={(e) => setAt(e.target.value)} />
              </label>
              <p className="hint">Your time zone: {zone}</p>
              {tooSoon && <p className="hint warn">Pick a time at least 5 minutes from now.</p>}
            </>
          )}
        </fieldset>

        {platforms.length > 0 && (
          <fieldset>
            <legend>Text</legend>
            {platforms.includes('youtube') && (
              <>
                <label htmlFor={`yt-title-${c.id}`} className="flabel">YouTube title</label>
                <input id={`yt-title-${c.id}`} value={title} onChange={(e) => setTitle(e.target.value)} aria-describedby={`yt-count-${c.id}`} />
                <small id={`yt-count-${c.id}`} className={titleLen > TITLE_MAX || titleLen < 2 ? 'msg error' : ''}>
                  {titleLen}/{TITLE_MAX}{titleCut ? ' · Shortened to 100 characters. Check the ending.' : ''}
                </small>
                <label>YouTube description
                  <textarea rows={4} value={description} onChange={(e) => setDescription(e.target.value)} />
                </label>
              </>
            )}
            {(['tiktok', 'instagram', 'facebook'] as const).filter((p) => platforms.includes(p)).map((p) => (
              <label key={p}>{PLATFORM_LABEL[p]} caption
                <textarea rows={3} value={captions[p]} onChange={(e) => setCaptions((cur) => ({ ...cur, [p]: e.target.value }))} />
              </label>
            ))}
          </fieldset>
        )}

        {opts && (
          <details className="pubopts">
            <summary>Options <small>{optionsSummary(opts)}</small></summary>
            <div className="row2">
              <label>YouTube visibility
                <select value={opts.youtube.visibility} onChange={(e) => setOpt('youtube', { visibility: e.target.value as PublishOptions['youtube']['visibility'] })}>
                  {Object.entries(VISIBILITY_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label>Made for kids
                <select value={opts.youtube.made_for_kids ? 'yes' : 'no'} onChange={(e) => setOpt('youtube', { made_for_kids: e.target.value === 'yes' })}>
                  <option value="no">No</option><option value="yes">Yes</option>
                </select>
              </label>
              <label>TikTok privacy
                <select value={opts.tiktok.privacy} onChange={(e) => setOpt('tiktok', { privacy: e.target.value as PublishOptions['tiktok']['privacy'] })}>
                  {Object.entries(PRIVACY_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label>TikTok method
                <select value={opts.tiktok.method} onChange={(e) => setOpt('tiktok', { method: e.target.value as PublishOptions['tiktok']['method'] })}>
                  {Object.entries(METHOD_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label>Instagram
                <select value={opts.instagram.post_type} onChange={(e) => setOpt('instagram', { post_type: e.target.value as PublishOptions['instagram']['post_type'] })}>
                  {Object.entries(POST_TYPE_LABEL).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
            </div>
          </details>
        )}

        <p className="hint">Only publish clips you have the right to share.</p>
        </div>

        <div className="dfoot">
          <div className="footmsg">
            {error && <span role="alert" className="msg error">{error}</span>}
            {!error && reposts > 0 && (
              <span className="msg warn">{reposts === 1 ? '1 channel already has' : `${reposts} channels already have`} this clip. Publishing again posts a second copy.</span>
            )}
            {!error && unconfirmed > 0 && (
              <label className="check msg warn">
                <input type="checkbox" checked={confirmAgain} onChange={(e) => setConfirmAgain(e.target.checked)} />
                {unconfirmed === 1 ? '1 channel' : `${unconfirmed} channels`} may already have this clip. I checked Postiz; post again.
              </label>
            )}
            {platforms.length > 0 && <small>{platforms.map(visibility).join(' · ')}</small>}
            {problem && n > 0 && <span role="status" className="msg error">{problem}</span>}
          </div>
          <div className="actions">
            <button type="button" className="ghost" onClick={() => ref.current?.close()}>Cancel</button>
            <button type="button" disabled={!!problem || sending || !opts} onClick={submit}>{label}</button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
