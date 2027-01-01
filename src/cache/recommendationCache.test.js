import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import {
  fnv1a32,
  hashEntries,
  hashOptions,
  buildRecommendationCacheKey,
  readRecommendationCache,
  writeRecommendationCache,
  clearRecommendationCache,
  RECS_CACHE_TTL_MS,
  MAX_RECS_ENTRIES,
} from './recommendationCache.js'
import { IDB_CONFIG } from '../lib/storageKeys.js'

function createFakeRecsIndexedDB() {
  const stores = new Map()
  let currentVersion = 0

  const createObjectStoreInstance = (name) => {
    if (!stores.has(name)) {
      stores.set(name, new Map())
    }
    const map = stores.get(name)

    return {
      get(key) {
        const req = { result: undefined, onsuccess: null, onerror: null }
        queueMicrotask(() => {
          req.result = map.get(key)
          req.onsuccess?.({ target: req })
        })
        return req
      },
      put(record) {
        const req = { result: record.cacheKey, onsuccess: null, onerror: null }
        map.set(record.cacheKey, record)
        queueMicrotask(() => {
          req.onsuccess?.({ target: req })
        })
        return req
      },
      delete(key) {
        const req = { result: undefined, onsuccess: null, onerror: null }
        map.delete(key)
        queueMicrotask(() => {
          req.onsuccess?.({ target: req })
        })
        return req
      },
      clear() {
        const req = { result: undefined, onsuccess: null, onerror: null }
        map.clear()
        queueMicrotask(() => {
          req.onsuccess?.({ target: req })
        })
        return req
      },
      getAll() {
        const req = { result: [], onsuccess: null, onerror: null }
        queueMicrotask(() => {
          req.result = Array.from(map.values())
          req.onsuccess?.({ target: req })
        })
        return req
      },
    }
  }

  return {
    _stores: stores,
    open(_name, version = 1) {
      const req = {
        result: null,
        onupgradeneeded: null,
        onsuccess: null,
        onerror: null,
      }
      queueMicrotask(() => {
        const db = {
          objectStoreNames: {
            contains: (name) => stores.has(name),
          },
          createObjectStore: (name) => createObjectStoreInstance(name),
          transaction: () => ({
            objectStore: (name) => createObjectStoreInstance(name),
          }),
        }
        req.result = db
        if (version > currentVersion) {
          currentVersion = version
          req.onupgradeneeded?.({ target: req })
        }
        req.onsuccess?.({ target: req })
      })
      return req
    },
  }
}

describe('recommendationCache', () => {
  let fakeIdb

  beforeEach(() => {
    localStorage.clear()
    fakeIdb = createFakeRecsIndexedDB()
    vi.stubGlobal('indexedDB', fakeIdb)
    if (typeof window !== 'undefined') {
      window.indexedDB = fakeIdb
    }
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    if (typeof window !== 'undefined') {
      delete window.indexedDB
    }
  })

  it('gera hash FNV-1a 32-bit determinístico', () => {
    expect(fnv1a32('anijunban')).toBe(fnv1a32('anijunban'))
    expect(fnv1a32('anijunban')).toMatch(/^[0-9a-f]{8}$/)
    expect(fnv1a32('a')).not.toBe(fnv1a32('b'))
  })

  it('gera chave independente da ordem de entries e sem PII', () => {
    const e1 = { media: { id: 10 }, status: 'COMPLETED', score: 9, progress: 12, user: 'secret_name' }
    const e2 = { media: { id: 20 }, status: 'PLANNING', score: 0, progress: 0 }

    const keyA = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: [e1, e2],
      recommenderVersion: 1,
      recommenderOptions: { a: 1, b: 2 },
      genre: 'ALL',
    })
    const keyB = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: [e2, e1],
      recommenderVersion: 1,
      recommenderOptions: { b: 2, a: 1 },
      genre: 'ALL',
    })

    expect(keyA).toBe(keyB)
    expect(keyA).not.toContain('secret_name')
    expect(keyA.startsWith('recs:anilist:')).toBe(true)
  })

  it('invalida chave quando lista, score, progress, versão, opções ou gênero mudam', () => {
    const baseEntries = [{ media: { id: 10 }, status: 'COMPLETED', score: 8, progress: 10 }]
    const baseKey = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: baseEntries,
      recommenderVersion: 1,
      recommenderOptions: {},
      genre: 'ALL',
    })

    const addedEntryKey = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: [...baseEntries, { media: { id: 11 }, status: 'PLANNING', score: 0, progress: 0 }],
      recommenderVersion: 1,
      recommenderOptions: {},
      genre: 'ALL',
    })
    const bumpedVersionKey = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: baseEntries,
      recommenderVersion: 2,
      recommenderOptions: {},
      genre: 'ALL',
    })
    const changedProgressKey = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: [{ media: { id: 10 }, status: 'COMPLETED', score: 8, progress: 11 }],
      recommenderVersion: 1,
      recommenderOptions: {},
      genre: 'ALL',
    })
    const changedGenreKey = buildRecommendationCacheKey({
      scope: 'anilist',
      entries: baseEntries,
      recommenderVersion: 1,
      recommenderOptions: {},
      genre: 'Action',
    })

    expect(addedEntryKey).not.toBe(baseKey)
    expect(bumpedVersionKey).not.toBe(baseKey)
    expect(changedProgressKey).not.toBe(baseKey)
    expect(changedGenreKey).not.toBe(baseKey)
    expect(hashEntries(baseEntries)).not.toBe(hashEntries([]))
    expect(hashOptions({ x: 1 })).not.toBe(hashOptions({ x: 2 }))
  })

  it('grava e lê recomendações do IndexedDB sem gravar espelho em localStorage', async () => {
    const key = 'recs:anilist:12345678:1:abcdef01:ALL'
    const payload = [{ id: 101, title: 'Anime A', predictedScore: 9.2 }]
    const setItemSpy = vi.spyOn(localStorage, 'setItem')

    const ok = await writeRecommendationCache(key, payload)
    expect(ok).toBe(true)
    expect(setItemSpy).not.toHaveBeenCalled()
    expect(localStorage.getItem(key)).toBeNull()

    const cached = await readRecommendationCache(key)
    expect(cached).not.toBeNull()
    expect(cached.value).toEqual(payload)
  })

  it('retorna null quando entrada excede TTL de 24h', async () => {
    const key = 'recs:anilist:expired:1:00000000:ALL'
    const expiredTs = Date.now() - RECS_CACHE_TTL_MS - 1000
    await writeRecommendationCache(key, [{ id: 1 }], { timestamp: expiredTs })

    const cached = await readRecommendationCache(key)
    expect(cached).toBeNull()
  })

  it('aplica eviction LRU mantendo no máximo MAX_RECS_ENTRIES (5)', async () => {
    const baseTime = Date.now() - 10_000
    for (let i = 0; i <= MAX_RECS_ENTRIES; i++) {
      await writeRecommendationCache(`recs:key-${i}`, [{ id: i }], {
        timestamp: baseTime + i * 1000,
      })
    }

    expect(fakeIdb._stores.get(IDB_CONFIG.RECS_STORE).size).toBe(MAX_RECS_ENTRIES)
    expect(await readRecommendationCache('recs:key-0')).toBeNull()
    expect(await readRecommendationCache(`recs:key-${MAX_RECS_ENTRIES}`)).not.toBeNull()
  })

  it('limpa store com clearRecommendationCache', async () => {
    const key = 'recs:anilist:clear:1:00000000:ALL'
    await writeRecommendationCache(key, [{ id: 5 }])
    await clearRecommendationCache()
    expect(await readRecommendationCache(key)).toBeNull()
  })

  it('faz fallback transparente sem erro quando IndexedDB não está disponível ou falha', async () => {
    vi.stubGlobal('indexedDB', undefined)
    if (typeof window !== 'undefined') {
      delete window.indexedDB
    }

    expect(await writeRecommendationCache('recs:k', [{ id: 1 }])).toBe(false)
    expect(await readRecommendationCache('recs:k')).toBeNull()
    await expect(clearRecommendationCache()).resolves.toBeUndefined()

    const failingIdb = {
      open() {
        const req = { onupgradeneeded: null, onsuccess: null, onerror: null }
        queueMicrotask(() => req.onerror?.(new Error('IDB blocked')))
        return req
      },
    }
    vi.stubGlobal('indexedDB', failingIdb)
    if (typeof window !== 'undefined') {
      window.indexedDB = failingIdb
    }

    expect(await writeRecommendationCache('recs:k', [{ id: 1 }])).toBe(false)
    expect(await readRecommendationCache('recs:k')).toBeNull()
  })
})
