export const STORAGE_KEYS = Object.freeze({
  SETTINGS: 'anijunban_settings',
  USERNAME: 'anijunban_username',
  PROVIDER: 'anijunban_provider',
  RECENT_USERS: 'anijunban_recent_users',
  SEARCH_HISTORY: 'anijunban_search_history',
  THEME: 'anijunban_theme',
  LANG: 'anijunban_lang',
  VIEW_MODE: 'anijunban_view_mode',
  RECOMMENDATION_VIEW: 'anijunban_rec_view',
  SUBSCRIPTIONS: 'anijunban_subscriptions',
  STREAMING_BOOST: 'anijunban_streaming_boost',
  GENRE_SORT_MODE: 'anijunban_genre_sort_mode',
  CACHE_INDEX: 'anijunban_cache_index',
})

export const CACHE_PREFIXES = Object.freeze({
  ANILIST: 'anijunban_cache_',
  KITSU: 'anijunban_kitsu_cache_',
  MAL: 'anijunban_mal_cache_',
  ENSEMBLE: 'anijunban_ensemble_cache_',
})

export const IDB_CONFIG = Object.freeze({
  DB_NAME: 'anijunban_db',
  STORE_NAME: 'anime_lists',
  RECS_STORE: 'recommendations',
})

export const KNOWN_LOCAL_STORAGE_KEYS = Object.freeze(Object.values(STORAGE_KEYS))
