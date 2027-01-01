export const DEFAULT_SITE_URL = 'https://animatch-app.pages.dev'
export const ADDITIONAL_DEFAULT_ORIGINS = Object.freeze([
  'https://anijunban.com',
  'https://www.anijunban.com',
])

export function normalizeOrigin(url) {
  return String(url || '').trim().replace(/\/+$/, '')
}

export function getSiteUrl(env = {}) {
  return normalizeOrigin(env?.VITE_SITE_URL || env?.SITE_URL || DEFAULT_SITE_URL) || DEFAULT_SITE_URL
}

export function getAllowedOrigins(env = {}) {
  const envOrigins = env?.ALLOWED_ORIGINS
  if (envOrigins) {
    const list = Array.isArray(envOrigins)
      ? envOrigins
      : String(envOrigins).split(',')
    const normalized = list.map(normalizeOrigin).filter(Boolean)
    if (normalized.length > 0) return normalized
  }
  return [...new Set([getSiteUrl(env), ...ADDITIONAL_DEFAULT_ORIGINS])]
}
