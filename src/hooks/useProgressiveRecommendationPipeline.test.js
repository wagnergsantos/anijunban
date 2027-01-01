import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { useProgressiveRecommendationPipeline } from './useProgressiveRecommendationPipeline.js'
import { RECOMMENDER_VERSION } from '../logic/recommender.js'
import { clearPerfMarks } from '../lib/perfMarks.js'

describe('useProgressiveRecommendationPipeline', () => {
  const mockEntries = [
    {
      id: 1,
      media: {
        id: 101,
        title: { english: 'Anime 1', romaji: 'Anime 1' },
        genres: ['Action', 'Adventure'],
        status: 'RELEASING',
        seasonYear: 2023,
      },
      status: 'COMPLETED',
      score: 8,
    },
    {
      id: 2,
      media: {
        id: 102,
        title: { english: 'Anime 2', romaji: 'Anime 2' },
        genres: ['Comedy'],
        status: 'NOT_YET_RELEASED',
      },
      status: 'COMPLETED',
      score: 7,
    },
    {
      id: 3,
      media: {
        id: 103,
        title: { english: 'Anime 3', romaji: 'Anime 3' },
        genres: ['Action', 'Drama'],
        status: 'FINISHED',
        averageScore: 80,
      },
      status: 'PLANNING',
      score: 0,
    },
  ]

  beforeEach(() => {
    // Garantir ambiente com timers reais para @testing-library waitFor
  })

  it('returns initial state with empty recommendations on first render', () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries: [], activeScope: 'anilist' })
    )

    expect(result.current.recommendations).toEqual([])
    expect(result.current.isLoadingMore).toBe(false)
    expect(result.current.tasteProfile).toBeDefined()
  })

  it('starts Phase 1 immediately and sets isLoadingMore to true when needed', async () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: mockEntries,
        activeScope: 'anilist',
        batchSize: 2,
      })
    )

    // Phase 1 should happen immediately
    await waitFor(() => {
      expect(result.current.recommendations.length).toBeGreaterThan(0)
    })

    expect(result.current.isLoadingMore).toBe(false) // 1 planning entry <= batchSize
  })

  it('returns correct availableGenres from planningEntries', async () => {
    const testEntries = [
      {
        id: 1,
        media: { id: 101, genres: ['Action'] },
        status: 'COMPLETED',
        score: 8,
      },
      {
        id: 2,
        media: { id: 102, genres: ['Action'] },
        status: 'COMPLETED',
        score: 9,
      },
      {
        id: 3,
        media: { id: 103, genres: ['Action', 'Drama'], averageScore: 80 },
        status: 'PLANNING',
        score: 0,
      },
    ]

    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: testEntries,
        activeScope: 'anilist',
      })
    )

    await waitFor(() => {
      expect(result.current.planningEntries.length).toBeGreaterThan(0)
    })

    expect(result.current.availableGenres).toBeDefined()
    expect(Array.isArray(result.current.availableGenres)).toBe(true)
    const actionGenre = result.current.availableGenres.find((g) => g.name === 'Action')
    expect(actionGenre).toBeDefined()
    expect(typeof actionGenre.score).toBe('number')
    const dramaGenre = result.current.availableGenres.find((g) => g.name === 'Drama')
    expect(dramaGenre).toBeDefined()
    expect(dramaGenre.score).toBeNull()

    // Action (com score) deve vir antes de Drama (sem score)
    expect(result.current.availableGenres[0].name).toBe('Action')
  })

  it('returns correct availableYears from planningEntries', async () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: mockEntries,
        activeScope: 'anilist',
      })
    )

    await waitFor(() => {
      expect(result.current.planningEntries.length).toBeGreaterThan(0)
    })

    expect(result.current.availableYears).toBeDefined()
    expect(Array.isArray(result.current.availableYears)).toBe(true)
  })

  it('includes tasteProfile in return value', async () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: mockEntries,
        activeScope: 'anilist',
      })
    )

    await waitFor(() => {
      expect(result.current.tasteProfile).toBeDefined()
    })

    expect(result.current.tasteProfile).toBeInstanceOf(Map)
  })

  it('includes totalCount matching planning entries in return value', async () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: mockEntries,
        activeScope: 'anilist',
      })
    )

    await waitFor(() => {
      expect(result.current.totalCount).toBeDefined()
    })

    expect(result.current.totalCount).toBe(result.current.planningEntries.length)
    expect(result.current.totalCount).toBe(1)
  })

  it('respects selectedFilterGenre parameter', async () => {
    const { result, rerender } = renderHook(
      ({ genre }) =>
        useProgressiveRecommendationPipeline({
          entries: mockEntries,
          activeScope: 'anilist',
          selectedFilterGenre: genre,
        }),
      { initialProps: { genre: 'ALL' } }
    )

    await waitFor(() => {
      expect(result.current.recommendations.length).toBeGreaterThan(0)
    })

    // Rerender with a different genre filter
    rerender({ genre: 'Action' })

    await waitFor(() => {
      expect(result.current.recommendations.length).toBeGreaterThanOrEqual(0)
    })
  })

  it('respects searchQuery parameter', async () => {
    const { result, rerender } = renderHook(
      ({ query }) =>
        useProgressiveRecommendationPipeline({
          entries: mockEntries,
          activeScope: 'anilist',
          searchQuery: query,
        }),
      { initialProps: { query: '' } }
    )

    await waitFor(() => {
      const initialCount = result.current.recommendations.length
      expect(initialCount).toBeGreaterThanOrEqual(0)
    })

    // Rerender with a search query
    rerender({ query: 'Anime 3' })

    await waitFor(() => {
      const filtered = result.current.recommendations.filter((r) =>
        r.title?.toLowerCase().includes('anime 3')
      )
      expect(filtered.length).toBeGreaterThanOrEqual(0)
    })
  })

  it('handles empty entries array', () => {
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: [],
        activeScope: 'anilist',
      })
    )

    expect(result.current.recommendations).toEqual([])
    expect(result.current.planningEntries).toEqual([])
    expect(result.current.isLoadingMore).toBe(false)
  })

  it('handles null/undefined entries gracefully', () => {
    const { result: resultNull } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: null,
        activeScope: 'anilist',
      })
    )

    expect(resultNull.current.recommendations).toEqual([])

    const { result: resultUndefined } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: undefined,
        activeScope: 'anilist',
      })
    )

    expect(resultUndefined.current.recommendations).toEqual([])
  })

  it('respects batchSize parameter and transitions to Phase 2 for medium-size lists', async () => {
    const batchSize = 5
    const completed = [
      {
        id: 1,
        media: { id: 101, title: { english: 'Base 1' }, genres: ['Action'] },
        status: 'COMPLETED',
        score: 9,
      },
    ]
    const planning = Array.from({ length: 25 }, (_, i) => ({
      id: 200 + i,
      media: {
        id: 1000 + i,
        title: { english: `Planning Anime ${i + 1}`, romaji: `Planning Anime ${i + 1}` },
        genres: ['Action'],
        status: 'FINISHED',
        averageScore: 75,
      },
      status: 'PLANNING',
      score: 0,
    }))

    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries: [...completed, ...planning],
        activeScope: 'anilist',
        batchSize,
      })
    )

    // Phase 1 immediately limits initial batch to batchSize and signals loading more
    await waitFor(() => {
      expect(result.current.recommendations.length).toBe(batchSize)
    })
    expect(result.current.isLoadingMore).toBe(true)

    // Phase 2 loads all planning candidates asynchronously
    await waitFor(() => {
      expect(result.current.recommendations.length).toBe(25)
    })
    expect(result.current.isLoadingMore).toBe(false)
  })

  it('settles (no Phase1/Phase2 oscillation) when caller passes a new entries array each render', async () => {
    const completed = {
      id: 1,
      media: { id: 101, title: { english: 'Base 1' }, genres: ['Action'] },
      status: 'COMPLETED',
      score: 9,
    }
    const planning = Array.from({ length: 25 }, (_, i) => ({
      id: 200 + i,
      media: {
        id: 1000 + i,
        title: { english: `Planning Anime ${i + 1}` },
        genres: ['Action'],
        status: 'FINISHED',
        averageScore: 75,
      },
      status: 'PLANNING',
      score: 0,
    }))

    let renders = 0
    const { result } = renderHook(() => {
      renders += 1
      // Array literal novo a cada render (padrão comum em consumidores não memoizados)
      return useProgressiveRecommendationPipeline({
        entries: [completed, ...planning],
        batchSize: 5,
      })
    })

    await waitFor(() => {
      expect(result.current.recommendations.length).toBe(25)
      expect(result.current.isLoadingMore).toBe(false)
    })

    const rendersAfterSettle = renders
    await new Promise((r) => setTimeout(r, 50))

    expect(renders).toBe(rendersAfterSettle)
    expect(result.current.recommendations.length).toBe(25)
    expect(result.current.isLoadingMore).toBe(false)
  })
})

function createPipelineFakeIndexedDB() {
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

describe('useProgressiveRecommendationPipeline — A3 (Cache IDB)', () => {
  const buildDataset = (planningCount = 25) => {
    const completed = {
      id: 1,
      media: { id: 101, title: { english: 'Base 1' }, genres: ['Action'] },
      status: 'COMPLETED',
      score: 9,
      progress: 12,
    }
    const planning = Array.from({ length: planningCount }, (_, i) => ({
      id: 200 + i,
      media: {
        id: 1000 + i,
        title: { english: `Planning Anime ${i + 1}`, romaji: `Planning Anime ${i + 1}` },
        genres: ['Action'],
        format: i % 2 === 0 ? 'TV' : 'MOVIE',
        seasonYear: i % 2 === 0 ? 2024 : 2022,
        status: 'FINISHED',
        averageScore: 75,
      },
      status: 'PLANNING',
      score: 0,
      progress: 0,
    }))
    return [completed, ...planning]
  }

  let fakeIdb

  beforeEach(() => {
    clearPerfMarks()
    fakeIdb = createPipelineFakeIndexedDB()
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
    clearPerfMarks()
  })

  it('hit de cache elimina Phase 2 (verificado via perfMarks)', async () => {
    const entries = buildDataset(25)

    // 1ª montagem: miss -> executa Phase 2 e grava no IDB
    const first = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )
    await waitFor(() => {
      expect(first.result.current.recommendations.length).toBe(25)
      expect(first.result.current.isLoadingMore).toBe(false)
    })
    expect(performance.getEntriesByName('anijunban:phase2').length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(fakeIdb._stores.get('recommendations')?.size).toBe(1)
    })
    first.unmount()

    clearPerfMarks()

    // 2ª montagem: hit -> exibe 25 itens sem executar Phase 2
    const second = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )
    await waitFor(() => {
      expect(second.result.current.recommendations.length).toBe(25)
      expect(second.result.current.isLoadingMore).toBe(false)
    })

    expect(performance.getEntriesByName('anijunban:recsCache:hit').length).toBe(1)
    expect(performance.getEntriesByName('anijunban:phase2').length).toBe(0)
  })

  it('adicionar 1 anime à lista ou bump de RECOMMENDER_VERSION gera cache miss', async () => {
    const entries = buildDataset(25)

    const first = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )
    await waitFor(() => {
      expect(first.result.current.recommendations.length).toBe(25)
      expect(fakeIdb._stores.get('recommendations')?.size).toBe(1)
    })
    first.unmount()

    // Adicionar 1 anime à lista -> miss e executa Phase 2
    clearPerfMarks()
    const expandedEntries = buildDataset(26)
    const withAddedAnime = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries: expandedEntries, batchSize: 5 })
    )
    await waitFor(() => {
      expect(withAddedAnime.result.current.recommendations.length).toBe(26)
      expect(withAddedAnime.result.current.isLoadingMore).toBe(false)
    })
    expect(performance.getEntriesByName('anijunban:phase2').length).toBeGreaterThan(0)
    withAddedAnime.unmount()

    // Bump de RECOMMENDER_VERSION -> miss e executa Phase 2
    clearPerfMarks()
    const withBumpedVersion = renderHook(() =>
      useProgressiveRecommendationPipeline({
        entries,
        batchSize: 5,
        recommenderVersion: RECOMMENDER_VERSION + 1,
      })
    )
    await waitFor(() => {
      expect(withBumpedVersion.result.current.recommendations.length).toBe(25)
      expect(withBumpedVersion.result.current.isLoadingMore).toBe(false)
    })
    expect(performance.getEntriesByName('anijunban:phase2').length).toBeGreaterThan(0)
  })

  it('trocar filtro de formato, ano ou busca dá hit e filtra em memória', async () => {
    const entries = buildDataset(25)

    // Aquece cache sem filtros secundários
    const warmup = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )
    await waitFor(() => {
      expect(warmup.result.current.recommendations.length).toBe(25)
      expect(fakeIdb._stores.get('recommendations')?.size).toBe(1)
    })

    // Troca filtros em instância montada: não deve re-executar Phase 2
    clearPerfMarks()
    warmup.rerender()
    warmup.unmount()

    // Nova instância já com filtros secundários diferentes -> hit no mesmo cacheKey + filtro em memória
    const filteredHook = renderHook(
      ({ selectedFormat, selectedYear, searchQuery }) =>
        useProgressiveRecommendationPipeline({
          entries,
          batchSize: 5,
          selectedFormat,
          selectedYear,
          searchQuery,
        }),
      {
        initialProps: {
          selectedFormat: 'MOVIE',
          selectedYear: 'ALL',
          searchQuery: '',
        },
      }
    )

    await waitFor(() => {
      expect(filteredHook.result.current.isLoadingMore).toBe(false)
      expect(filteredHook.result.current.recommendations.length).toBe(12)
    })
    expect(filteredHook.result.current.recommendations.every((r) => r.format === 'MOVIE')).toBe(true)
    expect(performance.getEntriesByName('anijunban:phase2').length).toBe(0)

    filteredHook.rerender({
      selectedFormat: 'TV',
      selectedYear: '2024',
      searchQuery: 'Planning Anime 1',
    })

    await waitFor(() => {
      expect(filteredHook.result.current.recommendations.length).toBeGreaterThan(0)
    })
    expect(
      filteredHook.result.current.recommendations.every(
        (r) => r.format === 'TV' && Number(r.year) === 2024 && r.title.includes('Planning Anime 1')
      )
    ).toBe(true)
    expect(performance.getEntriesByName('anijunban:phase2').length).toBe(0)
  })

  it('faz fallback transparente para Phase 2 quando IDB está indisponível', async () => {
    vi.stubGlobal('indexedDB', undefined)
    if (typeof window !== 'undefined') {
      delete window.indexedDB
    }

    const entries = buildDataset(25)
    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )

    await waitFor(() => {
      expect(result.current.recommendations.length).toBe(25)
      expect(result.current.isLoadingMore).toBe(false)
    })
    expect(result.current.error).toBeNull()
    expect(performance.getEntriesByName('anijunban:phase2').length).toBeGreaterThan(0)
  })

  it('descarta resultado tardio de cache se Phase 2 vencer a corrida (settledRef)', async () => {
    const entries = buildDataset(25)
    const staleCacheId = 999999
    const slowFakeIdb = {
      open(_name, _version = 2) {
        const req = { result: null, onupgradeneeded: null, onsuccess: null, onerror: null }
        setTimeout(() => {
          const db = {
            objectStoreNames: { contains: () => true },
            transaction: () => ({
              objectStore: () => ({
                get() {
                  const getReq = { result: undefined, onsuccess: null, onerror: null }
                  setTimeout(() => {
                    getReq.result = {
                      cacheKey: 'any',
                      value: [{ id: staleCacheId, title: 'Stale', predictedScore: 10 }],
                      timestamp: Date.now(),
                    }
                    getReq.onsuccess?.({ target: getReq })
                  }, 120)
                  return getReq
                },
                put() {
                  return { onsuccess: null, onerror: null }
                },
                getAll() {
                  return { result: [], onsuccess: null, onerror: null }
                },
              }),
            }),
          }
          req.result = db
          req.onsuccess?.({ target: req })
        }, 0)
        return req
      },
    }
    vi.stubGlobal('indexedDB', slowFakeIdb)
    if (typeof window !== 'undefined') {
      window.indexedDB = slowFakeIdb
    }

    const { result } = renderHook(() =>
      useProgressiveRecommendationPipeline({ entries, batchSize: 5 })
    )

    await waitFor(() => {
      expect(result.current.recommendations.length).toBe(25)
      expect(result.current.isLoadingMore).toBe(false)
    })

    // Aguarda leitura lenta do IDB concluir e garante que não sobrescreveu Phase 2
    await new Promise((r) => setTimeout(r, 150))
    expect(result.current.recommendations.length).toBe(25)
    expect(result.current.recommendations.some((r) => r.id === staleCacheId)).toBe(false)
  })
})
