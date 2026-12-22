import type { Channel, Platform, PublishOptions, PublishSettings } from './api'

export const CLOUD_URL = 'https://api.postiz.com/public/v1'
export const CLOUD_APP = 'https://platform.postiz.com'
export const API_PATH = '/api/public/v1'
export const KEY_HELP = 'https://docs.postiz.com/public-api/introduction'
export const SIGNUP = 'https://postiz.com'

export const PLATFORMS: Platform[] = ['youtube', 'tiktok', 'instagram', 'facebook']
export const PLATFORM_LABEL: Record<Platform, string> = { youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram', facebook: 'Facebook' }
const PROVIDER_PLATFORM: Record<string, Platform> = {
  youtube: 'youtube', tiktok: 'tiktok', instagram: 'instagram', 'instagram-standalone': 'instagram', facebook: 'facebook',
}
export const platformOf = (provider: string): Platform | null => PROVIDER_PLATFORM[provider] ?? null
/** "YouTube" for a supported platform; any other Postiz provider id capitalised ("x" -> "X", "linkedin-page" -> "Linkedin page"). */
export const providerLabel = (provider: string) => {
  const p = platformOf(provider)
  if (p) return PLATFORM_LABEL[p]
  const words = provider.replace(/[-_]+/g, ' ').trim()
  return words ? words[0].toUpperCase() + words.slice(1) : provider
}
/** Instagram and Facebook have no private option: say so before the box is ticked. */
export const ALWAYS_PUBLIC: Platform[] = ['instagram', 'facebook']

export const VISIBILITY_LABEL: Record<PublishOptions['youtube']['visibility'], string> = { private: 'Private', unlisted: 'Unlisted', public: 'Public' }
export const PRIVACY_LABEL: Record<PublishOptions['tiktok']['privacy'], string> = {
  SELF_ONLY: 'Only me', MUTUAL_FOLLOW_FRIENDS: 'Friends', FOLLOWER_OF_CREATOR: 'Followers', PUBLIC_TO_EVERYONE: 'Everyone',
}
export const METHOD_LABEL: Record<PublishOptions['tiktok']['method'], string> = { UPLOAD: 'Send to inbox', DIRECT_POST: 'Post directly' }
export const POST_TYPE_LABEL: Record<PublishOptions['instagram']['post_type'], string> = { post: 'Reel', story: 'Story' }

const LABEL = /^(?!-)[a-z0-9_-]{1,63}(?<!-)$/
const IPV4 = /^\d{1,3}(\.\d{1,3}){3}$/

/** Same rule as the server: keep scheme, host and port, drop any path, append /api/public/v1. Null if not a web address
 *  (spaces, %-escapes in the host, or no real host name). */
export function normalizeSelfUrl(raw: string): string | null {
  let v = raw.trim()
  if (!v || /\s/.test(v)) return null
  if (!v.includes('://')) v = `http://${v}`
  const authority = v.split('://', 2)[1].split(/[/?#]/, 1)[0]
  if (authority.includes('%')) return null
  try {
    const u = new URL(v)
    if (!['http:', 'https:'].includes(u.protocol) || !u.hostname) return null
    const host = u.hostname.replace(/\.$/, '')
    const ok = host.startsWith('[') || IPV4.test(host) || host.split('.').every((l) => LABEL.test(l))
    if (!ok) return null
    return `${u.protocol}//${u.host}${API_PATH}`
  } catch {
    return null
  }
}

export function effectiveUrl(p: PublishSettings): string | null {
  return p.mode === 'cloud' ? CLOUD_URL : normalizeSelfUrl(p.base_url)
}

/** Where the user connects accounts: the Postiz web app. */
export function appUrl(p: PublishSettings): string {
  if (p.mode === 'cloud') return CLOUD_APP
  try { return new URL(p.base_url).origin } catch { return 'http://localhost:4007' }
}

export function hostOf(url: string): string {
  try { return new URL(url).host } catch { return url }
}

export function sameUrl(a: string, b: string): boolean {
  const norm = (x: string) => { try { const u = new URL(x.trim()); return `${u.protocol}//${u.host}${u.pathname.replace(/\/+$/, '')}` } catch { return x.trim() } }
  return norm(a) === norm(b)
}

export function optionsSummary(o: PublishOptions): string {
  return [
    `YouTube ${VISIBILITY_LABEL[o.youtube.visibility].toLowerCase()}${o.youtube.made_for_kids ? ', made for kids' : ''}`,
    `TikTok ${PRIVACY_LABEL[o.tiktok.privacy].toLowerCase()}, ${o.tiktok.method === 'UPLOAD' ? 'to inbox' : 'posted directly'}`,
    `Instagram ${POST_TYPE_LABEL[o.instagram.post_type]}`,
  ].join(' · ')
}

/** Characters as people count them (code points), so Hindi and emoji are not over-counted. */
export const codePoints = (s: string) => [...s].length

export function supportedChannels(list: Channel[]): Channel[] {
  return list.filter((c) => c.supported && !c.disabled)
}
