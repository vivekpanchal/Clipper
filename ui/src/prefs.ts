import { useState } from 'react'

/** Preference kept in localStorage; storage can be blocked, so every access is guarded. */
export function usePref<T extends string>(key: string, initial: T, allowed: readonly T[]): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    try { const s = localStorage.getItem(key) as T | null; return s && allowed.includes(s) ? s : initial } catch { return initial }
  })
  const set = (next: T) => { setV(next); try { localStorage.setItem(key, next) } catch { /* ignore */ } }
  return [v, set]
}
