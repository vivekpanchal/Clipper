import type { Slot } from './api'

export type Lines = Record<Slot, string>
export const SLOTS: Slot[] = ['intro', 'context', 'verdict']
/** The server stores each line with single spaces, so compare in that form. */
export const tidy = (s: string) => s.split(/\s+/).filter(Boolean).join(' ')
