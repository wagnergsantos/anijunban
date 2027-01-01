import { useEffect, useMemo, useRef, useState } from 'react'
import {
  RECOMMENDER_VERSION,
  buildTasteProfile,
  scoreRecommendations,
  resolveYear,
  isEligiblePlanningEntry,
  filterRecommendationGenres,
} from '../logic/recommender.js'
import { applyStreamingBoost, matchesUserSubscriptions } from '../logic/streaming.js'
import {
  buildRecommendationCacheKey,
  readRecommendationCache,
  writeRecommendationCache,
} from '../cache/recommendationCache.js'
import { mark, measure } from '../lib/perfMarks.js'

/**
 * Hook para rendering progressivo de recomendações.
 * 
 * Phase 1 (instantânea, <200ms): Score dos 15 primeiros animes
 * Phase 2 (background, ~1s): Score dos restantes + cache
 * 
 * Uso: const { recommendations, isLoadingMore } = useProgressiveRecommendationPipeline(...)
 */
const EMPTY_ARRAY = []
const EMPTY_OBJECT = {}

/**
 * Assinatura barata (O(N)) dos campos que afetam scoring/elegibilidade.
 * Permite estabilizar a referência de `entries` quando o consumidor recria o
 * array a cada render com o mesmo conteúdo — evita loop Phase 1 ↔ Phase 2.
 */
function buildEntriesSignature(list) {
  let sig = `${list.length}`
  for (const e of list) {
    const m = e?.media
    sig += `|${m?.id ?? e?.id}:${e?.status}:${e?.score ?? ''}:${e?.progress ?? ''}:${m?.averageScore ?? ''}:${m?.status ?? ''}:${e?.planningProviders?.length ?? 0}`
  }
  return sig
}

function enrichRecommendations(recs, sourcePlanningEntries) {
  const planningMap = new Map()
  for (const e of sourcePlanningEntries) {
    if (e.media?.id != null) planningMap.set(e.media.id, e)
    if (e.id != null) planningMap.set(e.id, e)
  }

  return recs.map((r) => {
    const match = planningMap.get(r.id)
    const seasonYear = r.seasonYear ?? match?.seasonYear ?? match?.media?.seasonYear
    const startDate = r.startDate ?? match?.startDate ?? match?.media?.startDate
    const year = resolveYear(r) ?? resolveYear(match)
    const status = r.status ?? match?.media?.status
    const titleObj = r.titleObj ?? match?.media?.title ?? match?.titleObj
    const title = r.title ?? match?.media?.title?.english ?? match?.media?.title?.romaji
    const streamingLinks = r.streamingLinks ?? match?.streamingLinks ?? match?.media?.streamingLinks
    const planningProviders = r.planningProviders ?? match?.planningProviders ?? []
    const sourceProviders = r.sourceProviders ?? match?.sourceProviders ?? []
    const providerUrls = r.providerUrls ?? match?.providerUrls ?? match?.media?.providerUrls ?? {}
    return {
      ...r,
      seasonYear,
      startDate,
      year,
      status,
      titleObj,
      title,
      streamingLinks,
      planningProviders,
      sourceProviders,
      providerUrls,
    }
  })
}

function computePhase1Base(planningList, profile, selectedFilterGenre, recommenderOptions) {
  if (!planningList || planningList.length === 0) return EMPTY_ARRAY
  mark('phase1:start')
  const firstBatch = planningList.slice(0, Math.min(100, planningList.length))
  let recs = scoreRecommendations(
    firstBatch,
    profile,
    selectedFilterGenre,
    recommenderOptions
  )
  recs = enrichRecommendations(recs, planningList)
  mark('phase1:end')
  measure('phase1', 'phase1:start', 'phase1:end')
  return recs
}

export const INITIAL_BATCH_SIZE = 15

export function useProgressiveRecommendationPipeline({
  entries = EMPTY_ARRAY,
  activeScope = 'anilist',
  selectedFilterGenre = 'ALL',
  searchQuery = '',
  selectedFormat = 'ALL',
  selectedYear = 'ALL',
  selectedBadge = 'ALL',
  streamingBoost = false,
  subscriptions = EMPTY_ARRAY,
  isStreamingOnly = false,
  isSeasonOnly = false,
  currentYear = new Date().getFullYear(),
  recommenderOptions = EMPTY_OBJECT,
  recommenderVersion = RECOMMENDER_VERSION,
  batchSize = INITIAL_BATCH_SIZE,
  onLoadComplete = null,
} = EMPTY_OBJECT) {
  const stableEntriesRef = useRef({ signature: '0', value: EMPTY_ARRAY })
  const safeEntries = useMemo(() => {
    if (!Array.isArray(entries) || entries.length === 0) {
      stableEntriesRef.current = { signature: '0', value: EMPTY_ARRAY }
      return EMPTY_ARRAY
    }
    const signature = buildEntriesSignature(entries)
    if (signature === stableEntriesRef.current.signature) {
      return stableEntriesRef.current.value
    }
    stableEntriesRef.current = { signature, value: entries }
    return entries
  }, [entries])

  // Callback via ref: consumidor pode passar função inline sem re-disparar o pipeline
  const onLoadCompleteRef = useRef(onLoadComplete)
  useEffect(() => {
    onLoadCompleteRef.current = onLoadComplete
  }, [onLoadComplete])

  const tasteProfile = useMemo(() => {
    return buildTasteProfile(safeEntries, { ...recommenderOptions, useStatusProxy: 'auto' })
  }, [safeEntries, recommenderOptions])

  const planningEntries = useMemo(() => {
    if (safeEntries.length === 0) return EMPTY_ARRAY
    const filtered = safeEntries.filter((entry) => isEligiblePlanningEntry(entry, tasteProfile))
    return filtered.length === 0 ? EMPTY_ARRAY : filtered
  }, [safeEntries, tasteProfile])

  const availableGenres = useMemo(() => {
    const genreCounts = new Map()
    for (const entry of planningEntries) {
      const genres = filterRecommendationGenres(entry.genres || entry.media?.genres || [])
      for (const genre of genres) {
        if (genre) {
          genreCounts.set(genre, (genreCounts.get(genre) || 0) + 1)
        }
      }
    }
    return Array.from(genreCounts.entries())
      .map(([name, count]) => {
        const stats = tasteProfile?.get?.(name)
        const score =
          typeof stats?.adjustedAverage === 'number'
            ? stats.adjustedAverage
            : typeof stats?.average === 'number'
              ? stats.average
              : null
        return { name, count, score }
      })
      .sort((a, b) => {
        const scoreA = typeof a.score === 'number' ? a.score : -1
        const scoreB = typeof b.score === 'number' ? b.score : -1
        if (scoreB !== scoreA) {
          return scoreB - scoreA
        }
        if (b.count !== a.count) {
          return b.count - a.count
        }
        return a.name.localeCompare(b.name)
      })
  }, [planningEntries, tasteProfile])

  const availableYears = useMemo(() => {
    const set = new Set()
    for (const entry of planningEntries) {
      const year = resolveYear(entry)
      if (year != null) set.add(Number(year))
    }
    return Array.from(set).sort((a, b) => b - a)
  }, [planningEntries])

  // Função auxiliar para aplicar filtros em memória sobre a base pontuada
  const applyFilters = useMemo(
    () =>
      (recs) => {
        let filtered = [...recs]

        if (streamingBoost) {
          filtered = applyStreamingBoost(filtered, subscriptions)
        }

        if (isStreamingOnly) {
          filtered = filtered.filter((r) => matchesUserSubscriptions(r, subscriptions))
        }

        if (searchQuery.trim()) {
          const q = searchQuery.toLowerCase().trim()
          filtered = filtered.filter((r) => r.title && r.title.toLowerCase().includes(q))
        }

        if (selectedFormat !== 'ALL') {
          filtered = filtered.filter((r) => r.format === selectedFormat)
        }

        if (selectedYear !== 'ALL') {
          if (selectedYear === 'NONE') {
            filtered = filtered.filter((r) => !resolveYear(r))
          } else {
            filtered = filtered.filter((r) => resolveYear(r) == selectedYear)
          }
        }

        if (selectedBadge !== 'ALL') {
          filtered = filtered.filter((r) => r.badges && r.badges.includes(selectedBadge))
        }

        if (isSeasonOnly) {
          filtered = filtered.filter((rec) => {
            const isCurrentYear = Number(rec.year) === currentYear
            const status = rec.status || rec.media?.status
            const isReleasing = status === 'RELEASING'
            return isCurrentYear || isReleasing
          })
        }

        // Sort: when streamingBoost is enabled, prioritizes boosted anime first
        filtered.sort((a, b) => {
          if (streamingBoost) {
            const aBoost = a.hasStreamingBoost ? 1 : 0
            const bBoost = b.hasStreamingBoost ? 1 : 0
            if (bBoost !== aBoost) {
              return bBoost - aBoost
            }
          }
          if (b.predictedScore !== a.predictedScore) {
            return (b.predictedScore || 0) - (a.predictedScore || 0)
          }
          return (b.communityScore || 0) - (a.communityScore || 0)
        })

        return filtered
      },
    [
      streamingBoost,
      subscriptions,
      isStreamingOnly,
      searchQuery,
      selectedFormat,
      selectedYear,
      selectedBadge,
      isSeasonOnly,
      currentYear,
    ]
  )

  const applyFiltersRef = useRef(applyFilters)
  applyFiltersRef.current = applyFilters

  const cacheKey = useMemo(
    () =>
      buildRecommendationCacheKey({
        scope: activeScope,
        entries: safeEntries,
        recommenderVersion,
        recommenderOptions,
        genre: selectedFilterGenre,
      }),
    [activeScope, safeEntries, recommenderVersion, recommenderOptions, selectedFilterGenre]
  )

  // Base pontuada enriquecida (sem filtros secundários nem boosts voláteis)
  const initialPhase1Ref = useRef(null)
  const [baseState, setBaseState] = useState(() => {
    if (!planningEntries || planningEntries.length === 0) {
      return { items: EMPTY_ARRAY, isPartial: false }
    }
    const items = computePhase1Base(
      planningEntries,
      tasteProfile,
      selectedFilterGenre,
      recommenderOptions
    )
    const isPartial =
      planningEntries.length > batchSize ||
      planningEntries.length > Math.min(100, planningEntries.length)
    initialPhase1Ref.current = { key: cacheKey, items }
    return { items, isPartial }
  })

  const [isLoadingMore, setIsLoadingMore] = useState(() =>
    planningEntries.length > batchSize ||
    planningEntries.length > Math.min(100, planningEntries.length)
  )
  const [error, setError] = useState(null)
  const timeoutRef = useRef(null)
  const settledRef = useRef(false)

  const recommendations = useMemo(() => {
    if (!baseState.items || baseState.items.length === 0) return EMPTY_ARRAY
    const filtered = applyFilters(baseState.items)
    return baseState.isPartial ? filtered.slice(0, batchSize) : filtered
  }, [baseState, applyFilters, batchSize])

  // Phase 1 + Cache IDB + Phase 2: Progressive scoring
  useEffect(() => {
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current)
    }

    if (!planningEntries || planningEntries.length === 0) {
      setBaseState((prev) =>
        prev.items.length === 0 && !prev.isPartial ? prev : { items: EMPTY_ARRAY, isPartial: false }
      )
      setIsLoadingMore((prev) => (prev ? false : prev))
      return
    }

    let cancelled = false
    settledRef.current = false

    try {
      const firstBatchSize = Math.min(100, planningEntries.length)
      const hasMoreToLoad =
        planningEntries.length > batchSize || planningEntries.length > firstBatchSize

      let phase1Base
      if (initialPhase1Ref.current && initialPhase1Ref.current.key === cacheKey) {
        phase1Base = initialPhase1Ref.current.items
        initialPhase1Ref.current = null
      } else {
        initialPhase1Ref.current = null
        phase1Base = computePhase1Base(
          planningEntries,
          tasteProfile,
          selectedFilterGenre,
          recommenderOptions
        )
        setBaseState({ items: phase1Base, isPartial: hasMoreToLoad })
      }

      setIsLoadingMore((prev) => (prev !== hasMoreToLoad ? hasMoreToLoad : prev))
      setError(null)

      if (!hasMoreToLoad) {
        onLoadCompleteRef.current?.(applyFiltersRef.current(phase1Base))
      } else {
        const runPhase2 = () => {
          if (cancelled || settledRef.current) return
          try {
            mark('phase2:start')
            let phase2Base = scoreRecommendations(
              planningEntries,
              tasteProfile,
              selectedFilterGenre,
              recommenderOptions
            )
            phase2Base = enrichRecommendations(phase2Base, planningEntries)
            mark('phase2:end')
            measure('phase2', 'phase2:start', 'phase2:end')

            settledRef.current = true
            setBaseState({ items: phase2Base, isPartial: false })
            setIsLoadingMore(false)
            onLoadCompleteRef.current?.(applyFiltersRef.current(phase2Base))
            writeRecommendationCache(cacheKey, phase2Base).catch(() => {})
          } catch (err) {
            console.error('Error in Phase 2 (background scoring):', err)
            setError(err)
            setIsLoadingMore(false)
          }
        }

        // Fallback de corrida: se IDB demorar/travar, Phase 2 assume sem bloquear UI
        timeoutRef.current = setTimeout(runPhase2, 50)

        readRecommendationCache(cacheKey)
          .then((cached) => {
            if (cancelled || settledRef.current) return
            if (cached && Array.isArray(cached.value)) {
              clearTimeout(timeoutRef.current)
              settledRef.current = true
              mark('recsCache:hit')
              setBaseState({ items: cached.value, isPartial: false })
              setIsLoadingMore(false)
              onLoadCompleteRef.current?.(applyFiltersRef.current(cached.value))
            } else {
              clearTimeout(timeoutRef.current)
              timeoutRef.current = setTimeout(runPhase2, 0)
            }
          })
          .catch(() => {
            if (!cancelled && !settledRef.current) {
              clearTimeout(timeoutRef.current)
              timeoutRef.current = setTimeout(runPhase2, 0)
            }
          })
      }
    } catch (err) {
      console.error('Error in Phase 1 (initial scoring):', err)
      setError(err)
      setIsLoadingMore(false)
    }

    return () => {
      cancelled = true
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current)
      }
    }
  }, [
    safeEntries,
    planningEntries,
    tasteProfile,
    selectedFilterGenre,
    activeScope,
    recommenderOptions,
    recommenderVersion,
    batchSize,
    cacheKey,
  ])

  return {
    tasteProfile,
    planningEntries,
    availableGenres,
    availableYears,
    recommendations,
    isLoadingMore,
    error,
    totalCount: planningEntries.length,
  }
}

export default useProgressiveRecommendationPipeline
