import type { Project } from './api'

export const STAGE_LABEL: Record<string, string> = {
  queued: 'Queued', preflight: 'Checking setup', ingest: 'Downloading video', audio: 'Extracting audio',
  asr: 'Transcribing speech', highlights: 'Finding highlights', done: 'Ready', cancelled: 'Cancelled', interrupted: 'Interrupted',
}
export const fmt = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`
export const isActive = (p: Project) => p.status === 'running' || p.status === 'queued'
