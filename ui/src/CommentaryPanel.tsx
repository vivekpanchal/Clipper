import { useEffect, useRef, useState } from 'react'
import { api, type Candidate, type Slot, type VoiceLanguage } from './api'
import { SLOTS, type Lines } from './commentary'
import { usePref } from './prefs'

const LABEL: Record<Slot, { name: string; when: string; hint: string }> = {
  intro: { name: 'Intro', when: 'before the clip', hint: 'Why should someone keep watching?' },
  context: { name: 'Context', when: 'while the clip pauses', hint: 'What would viewers miss without you?' },
  verdict: { name: 'Verdict', when: 'after the clip', hint: 'Do you agree? What should they do with it?' },
}
const MAX_S = 30

type Props = {
  c: Candidate; lines: Lines; pauseAt: number | null; start: number; end: number
  guard: (f: () => Promise<unknown>) => Promise<void>
  onLines: (l: Lines) => void; onPauseAt: (s: number | null) => void
}

export default function CommentaryPanel({ c, lines, pauseAt, start, end, guard, onLines, onPauseAt }: Props) {
  const [language, setLanguage] = usePref<VoiceLanguage>('clipper.voiceLanguage', 'en', ['en', 'hi', 'source'])
  const [drafting, setDrafting] = useState(false)
  const [active, setActive] = useState<Slot | null>(null) // one microphone, so one line records at a time
  const count = SLOTS.filter((k) => c.commentary.lines[k].file).length

  const draft = async () => {
    if (SLOTS.some((k) => lines[k].trim()) && !confirm('Replace the lines you have now with a new draft? Your recordings stay.')) return
    setDrafting(true)
    await guard(async () => onLines((await api.draftCommentary(c.id, language)).lines))
    setDrafting(false)
  }

  return (
    <details className="commentary">
      <summary>My commentary{count > 0 && <small> · {count} of 3 recorded</small>}</summary>
      <p className="hint">Adding your own take is what makes a clip more than a repost. The clip pauses while you speak. Record any or all of the lines.</p>
      <div className="draftrow">
        <label>Language
          <select value={language} onChange={(e) => setLanguage(e.target.value as VoiceLanguage)}>
            <option value="en">English</option><option value="hi">Hindi</option><option value="source">Same as the video</option>
          </select>
        </label>
        <button type="button" className="ghost" disabled={drafting} onClick={draft}>{drafting ? 'Drafting…' : 'Draft lines for me'}</button>
      </div>
      <p className="hint">A draft is only a start. Check its facts and say it your way.</p>
      {SLOTS.map((k) => (
        <Line key={k} c={c} slot={k} text={lines[k]} guard={guard} blocked={active !== null && active !== k}
          onActive={(on) => setActive(on ? k : null)} onText={(t) => onLines({ ...lines, [k]: t })} />
      ))}
      <label className="pauseat">Pause the clip at (s)
        <input type="number" step="0.1" min={start + 1} max={end - 1} value={pauseAt ?? ''} placeholder="Auto"
          onChange={(e) => onPauseAt(e.target.value === '' ? null : +e.target.value)} />
        <small>Leave empty to pause at the sentence nearest the middle.</small>
      </label>
    </details>
  )
}

type LineProps = {
  c: Candidate; slot: Slot; text: string; blocked: boolean; guard: Props['guard']
  onActive: (on: boolean) => void; onText: (t: string) => void
}

function Line({ c, slot, text, blocked, guard, onActive, onText }: LineProps) {
  const { name, when, hint } = LABEL[slot]
  const saved = c.commentary.lines[slot]
  const [state, setState] = useState<'idle' | 'asking' | 'recording' | 'saving'>('idle')
  const [secs, setSecs] = useState(0)
  const [problem, setProblem] = useState<string | null>(null)
  const rec = useRef<MediaRecorder | null>(null)
  const gone = useRef(false)

  useEffect(() => {
    gone.current = false
    return () => { // leaving the page must release the microphone, and drops the unfinished take
      gone.current = true
      if (rec.current?.state === 'recording') rec.current.stop()
    }
  }, [])
  useEffect(() => {
    if (state !== 'recording') return
    const began = Date.now()
    const t = setInterval(() => {
      const s = (Date.now() - began) / 1000
      setSecs(s)
      if (s >= MAX_S - 0.5 && rec.current?.state === 'recording') rec.current.stop()
    }, 200)
    return () => clearInterval(t)
  }, [state])

  const upload = async (audio: Blob) => {
    setState('saving')
    await guard(async () => {
      await api.patchCandidate(c.id, { commentary: { lines: { [slot]: text } } }) // the captions show this text
      await api.saveVoice(c.id, slot, audio)
    })
    setState('idle')
  }
  // The recorder outlives the render that started it; the text may have been edited while recording.
  const latest = useRef(upload)
  useEffect(() => { latest.current = upload })

  const record = async () => {
    setProblem(null)
    setState('asking')
    onActive(true)
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch (e) {
      setProblem((e as Error).name === 'NotFoundError' ? 'No microphone was found.' : 'Clipper needs permission to use the microphone. Allow it in the address bar, then try again.')
      setState('idle')
      onActive(false)
      return
    }
    if (gone.current) { stream.getTracks().forEach((t) => t.stop()); return }
    const chunks: Blob[] = []
    const m = new MediaRecorder(stream)
    rec.current = m
    m.ondataavailable = (e) => chunks.push(e.data)
    m.onstop = () => {
      stream.getTracks().forEach((t) => t.stop())
      if (gone.current) return
      onActive(false)
      void latest.current(new Blob(chunks, { type: m.mimeType }))
    }
    m.start()
    setSecs(0)
    setState('recording')
  }

  const id = `line-${c.id}-${slot}`
  return (
    <div className="voiceline">
      <label htmlFor={id}><b>{name}</b> <small>{when}</small></label>
      <textarea id={id} rows={2} maxLength={300} value={text} placeholder={hint} onChange={(e) => onText(e.target.value)} />
      <div className="voicerow">
        {state === 'recording'
          ? <button type="button" className="danger" onClick={() => rec.current?.stop()}>Stop <span aria-hidden="true">· {secs.toFixed(0)} s</span></button>
          : <button type="button" className="ghost" disabled={state !== 'idle' || blocked} aria-label={`${saved.file ? 'Record again' : 'Record'}: ${name}`} onClick={record}>
              {state === 'asking' ? 'Waiting for microphone…' : state === 'saving' ? 'Saving…' : saved.file ? 'Record again' : 'Record'}
            </button>}
        <label className={`btn ghost filebtn ${state !== 'idle' ? 'off' : ''}`}>Use a file<span className="sr"> for {name}</span>
          <input type="file" accept="audio/*" className="sr" disabled={state !== 'idle'} onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void upload(f) }} />
        </label>
        {saved.file && state === 'idle' && (
          <>
            <audio controls preload="none" src={`/api/candidates/${c.id}/voice/${slot}?v=${saved.file}`} aria-label={`${name} recording`} />
            <small>{saved.dur.toFixed(1)} s</small>
            <button type="button" className="ghost" aria-label={`Remove ${name} recording`} onClick={() => guard(() => api.removeVoice(c.id, slot))}>Remove</button>
          </>
        )}
      </div>
      <span role="status" className="sr">{state === 'recording' ? `Recording ${name}` : state === 'saving' ? 'Saving recording' : ''}</span>
      {problem && <p className="msg error" role="alert">{problem}</p>}
    </div>
  )
}
