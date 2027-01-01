import { openDatabase } from './idbCache.js'
import { IDB_CONFIG } from '../lib/storageKeys.js'
import { RECOMMENDER_VERSION } from '../logic/recommender.js'

const RECS_STORE = IDB_CONFIG.RECS_STORE

export const RECS_CACHE_TTL_MS = 24 * 60 * 60 * 1000
export const MAX_RECS_ENTRIES = 5

/**
 * Hash FNV-1a 32-bit determinístico (hex 8 chars).
 * @param {string} str
 * @returns {string}
 */
export function fnv1a32(str) {
  let hash = 0x811c9dc5
  const input = String(str ?? '')
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return (hash >>> 0).toString(16).padStart(8, '0')
}

function canonicalStringify(value) {
  if (value === null || value === undefined) return '{}'
  if (typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalStringify(item)).join(',')}]`
  }
  const keys = Object.keys(value)
    .filter((k) => value[k] !== undefined)
    .sort()
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalStringify(value[k])}`).join(',')}}`
}

/**
 * Hash estável da lista de entradas (sem username/PII) ordenado por assinatura.
 * @param {Array} entries
 * @returns {string}
 */
export function hashEntries(entries = []) {
  if (!Array.isArray(entries) || entries.length === 0) {
    return fnv1a32('')
  }
  const tokens = entries.map((e) => {
    const mediaId = e?.media?.id ?? e?.id ?? ''
    const status = e?.status ?? ''
    const score = e?.score ?? ''
    const progress = e?.progress ?? ''
    return `${mediaId}:${status}:${score}:${progress}`
  })
  tokens.sort()
  return fnv1a32(tokens.join('|'))
}

/**
 * Hash estável de opções do motor de recomendação.
 * @param {Record<string, unknown>} options
 * @returns {string}
 */
export function hashOptions(options = {}) {
  return fnv1a32(canonicalStringify(options))
}

/**
 * Monta chave única de cache de recomendações.
 * @param {{ scope?: string, entries?: Array, recommenderVersion?: number, recommenderOptions?: Record<string, unknown>, genre?: string }} params
 * @returns {string}
 */
export function buildRecommendationCacheKey({
  scope = 'anilist',
  entries = [],
  recommenderVersion = RECOMMENDER_VERSION,
  recommenderOptions = {},
  genre = 'ALL',
} = {}) {
  const normScope = String(scope || 'anilist').trim().toLowerCase()
  const normGenre = String(genre || 'ALL').trim()
  const eHash = hashEntries(entries)
  const oHash = hashOptions(recommenderOptions)
  return `recs:${normScope}:${eHash}:${recommenderVersion}:${oHash}:${normGenre}`
}

/**
 * Lê base pontuada do object store `recommendations` no IndexedDB.
 * Retorna `null` se expirada (>= ttlMs), inexistente ou se IDB estiver indisponível.
 *
 * @param {string} cacheKey
 * @param {number} [ttlMs=RECS_CACHE_TTL_MS]
 * @returns {Promise<{ value: Array, timestamp: number } | null>}
 */
export async function readRecommendationCache(cacheKey, ttlMs = RECS_CACHE_TTL_MS) {
  if (!cacheKey) return null
  const db = await openDatabase()
  if (!db || !db.objectStoreNames?.contains?.(RECS_STORE)) {
    return null
  }

  return new Promise((resolve) => {
    try {
      const tx = db.transaction(RECS_STORE, 'readonly')
      const store = tx.objectStore(RECS_STORE)
      const req = store.get(cacheKey)
      req.onsuccess = () => {
        const record = req.result
        if (
          !record ||
          typeof record.timestamp !== 'number' ||
          !Array.isArray(record.value)
        ) {
          resolve(null)
          return
        }
        if (Date.now() - record.timestamp >= ttlMs) {
          resolve(null)
          return
        }
        resolve({
          value: record.value,
          timestamp: record.timestamp,
        })
      }
      req.onerror = () => resolve(null)
    } catch {
      resolve(null)
    }
  })
}

/**
 * Grava base pontuada no object store `recommendations` com eviction LRU (máx. MAX_RECS_ENTRIES).
 * Nunca espelha em localStorage.
 *
 * @param {string} cacheKey
 * @param {Array} recommendations
 * @param {{ timestamp?: number }} [meta]
 * @returns {Promise<boolean>}
 */
export async function writeRecommendationCache(cacheKey, recommendations, meta = {}) {
  if (!cacheKey || !Array.isArray(recommendations)) return false
  const db = await openDatabase()
  if (!db || !db.objectStoreNames?.contains?.(RECS_STORE)) {
    return false
  }

  const timestamp = typeof meta.timestamp === 'number' ? meta.timestamp : Date.now()

  return new Promise((resolve) => {
    try {
      const tx = db.transaction(RECS_STORE, 'readwrite')
      const store = tx.objectStore(RECS_STORE)

      store.put({
        cacheKey,
        value: recommendations,
        timestamp,
      })

      const getAllReq = typeof store.getAll === 'function' ? store.getAll() : null
      if (getAllReq) {
        getAllReq.onsuccess = () => {
          const allRecords = Array.isArray(getAllReq.result) ? getAllReq.result : []
          if (allRecords.length > MAX_RECS_ENTRIES) {
            const sorted = [...allRecords].sort(
              (a, b) => (a.timestamp || 0) - (b.timestamp || 0)
            )
            const toDelete = sorted.slice(0, allRecords.length - MAX_RECS_ENTRIES)
            for (const item of toDelete) {
              if (item?.cacheKey) {
                store.delete(item.cacheKey)
              }
            }
          }
          resolve(true)
        }
        getAllReq.onerror = () => resolve(true)
      } else {
        resolve(true)
      }
    } catch {
      resolve(false)
    }
  })
}

/**
 * Limpa todas as entradas da store `recommendations`.
 * @returns {Promise<void>}
 */
export async function clearRecommendationCache() {
  const db = await openDatabase()
  if (!db || !db.objectStoreNames?.contains?.(RECS_STORE)) return

  await new Promise((resolve) => {
    try {
      const tx = db.transaction(RECS_STORE, 'readwrite')
      const store = tx.objectStore(RECS_STORE)
      if (typeof store.clear === 'function') {
        const req = store.clear()
        req.onsuccess = () => resolve()
        req.onerror = () => resolve()
      } else if (typeof store.getAll === 'function') {
        const getAllReq = store.getAll()
        getAllReq.onsuccess = () => {
          const allRecords = Array.isArray(getAllReq.result) ? getAllReq.result : []
          for (const item of allRecords) {
            if (item?.cacheKey) {
              store.delete(item.cacheKey)
            }
          }
          resolve()
        }
        getAllReq.onerror = () => resolve()
      } else {
        resolve()
      }
    } catch {
      resolve()
    }
  })
}
