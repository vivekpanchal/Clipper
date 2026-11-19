import { useEffect, useRef, useState } from 'react'

// VoiceOver skips a message identical to the previous one from the same live region; a trailing no-break space makes it differ.
let lastMessage = ''

function legacyCopy(text: string): boolean {
  const field = Object.assign(document.createElement('textarea'), { value: text })
  field.setAttribute('readonly', '')
  field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0'
  document.body.append(field)
  field.select()
  try { return document.execCommand('copy') } finally { field.remove() }
}

async function write(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    // navigator.clipboard is missing outside secure contexts or when permission is denied
    if (!legacyCopy(text)) throw new Error('Copy failed')
  }
}

const Icon = ({ done }: { done: boolean }) => (
  <svg className="ico" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    {done ? <path d="M5 12.5l4.5 4.5L19 7.5" /> : (<><rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h9" /></>)}
  </svg>
)

type Props = { text: string; what: string; short?: string; disabled?: boolean }

/** Copies `text`. The accessible name is "Copy <what>"; the bubble is the live region and sits outside the button. */
export default function CopyButton({ text, what, short, disabled }: Props) {
  const [state, setState] = useState<'idle' | 'ok' | 'fail'>('idle')
  const [tip, setTip] = useState('')
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])

  const onClick = async () => {
    if (!text) return
    clearTimeout(timer.current) // repeat clicks restart the timer instead of stacking
    let ok = true
    try { await write(text) } catch { ok = false }
    let message = ok ? 'Copied' : 'Copy failed'
    if (message === lastMessage) message += ' '
    lastMessage = message
    setState(ok ? 'ok' : 'fail')
    setTip(message)
    timer.current = setTimeout(() => { setState('idle'); setTip('') }, 2000)
  }

  return (
    <span className="copy">
      <button type="button" className="ghost copy-button" onClick={onClick} aria-disabled={disabled || !text || undefined}
        data-copied={state === 'ok' ? '' : undefined} data-failed={state === 'fail' ? '' : undefined}>
        <Icon done={state === 'ok'} />
        {short ? <><span className="sr">Copy </span>{short}</> : <>Copy<span className="sr"> {what}</span></>}
      </button>
      <span className="tip" role="status">{tip}</span>
    </span>
  )
}
