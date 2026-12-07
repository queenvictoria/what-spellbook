import { apiBase, readCharacter } from '@/lib/browserSettings'

import type {
  Answer,
  Book,
  Character,
  CharacterEntry,
  CharacterImport,
  CharacterParse,
  ContextAction,
  ContextInstall,
  InstalledContext,
  IndexStatus,
  ContextProvenance,
  ClassContext,
  ClassContextFile,
  Conversation,
  ConversationKind,
  ConversationSummary,
  Generation,
  Health,
  IonasFile,
  IonasSection,
  LicenceSource,
  RunBooks,
  RunSummary,
  SearchFacetsResponse,
  SearchParams,
  SearchResult,
  ModelCatalog,
  Settings,
  SettingsPatch,
  Spell,
  SrdDocument,
  SrdSection,
} from './types'

/**
 * An error carrying the status code, because the code is what callers act on:
 * 404 "no such run" is a normal outcome to show as an empty state, 503 "model down" is
 * something to retry. The message alone cannot be distinguished.
 */
export class ApiError extends Error {
  readonly status: number
  readonly providerError: string | null

  constructor(status: number, message: string, providerError: string | null = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.providerError = providerError
  }

  /** A 4xx that retrying cannot fix, so the UI should say so rather than offer a retry. */
  get isPermanent() {
    return this.status >= 400 && this.status < 500
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  // Resolved per request rather than once at module load, so changing the API base in
  // Settings takes effect on the next call instead of needing a reload. It is a
  // localStorage read, which is synchronous and cheap.
  const base = apiBase()
  let response: Response
  try {
    const headers = new Headers(init?.headers)
    if (!(typeof FormData !== 'undefined' && init?.body instanceof FormData)) {
      headers.set('Content-Type', 'application/json')
    }
    response = await fetch(`${base}${path}`, {
      ...init,
      headers,
    })
  } catch {
    // fetch only rejects on a transport failure, and "the backend is not running" is
    // the overwhelmingly likely cause in development. Saying so saves a debugging loop.
    throw new ApiError(0, `Could not reach the API at ${base}. Is it running?`)
  }

  if (!response.ok) {
    const parsed = await errorDetails(response)
    throw new ApiError(response.status, parsed.message, parsed.providerError)
  }
  // 204 and friends carry no body.
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

/** FastAPI puts the message in `detail`; preserve the raw provider error separately. */
async function errorDetails(response: Response): Promise<{ message: string; providerError: string | null }> {
  const body = await response.text()
  try {
    const parsed = JSON.parse(body)
    const value = parsed?.detail ?? parsed
    if (typeof value === 'string') return { message: value, providerError: null }
    // A validation error is a list of locations and messages; join the messages, since
    // that is the only part a user can act on.
    if (Array.isArray(value)) {
      return { message: value.map((item) => item?.msg ?? JSON.stringify(item)).join('; '), providerError: null }
    }
    if (value && typeof value === 'object') {
      return {
        message: typeof value.message === 'string' ? value.message : JSON.stringify(value),
        providerError: typeof value.provider_error === 'string' ? value.provider_error : null,
      }
    }
    return { message: JSON.stringify(value), providerError: null }
  } catch {
    return { message: body || `Request failed with ${response.status}`, providerError: null }
  }
}

const query = (params: Record<string, string | undefined>) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, value)
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  health: () => request<Health>('/api/health'),

  /**
   * Every third-party source and the attribution it requires.
   *
   * Returned in full, including sources that are not installed, so a licensing screen can
   * say "not installed" rather than silently omitting a row. Filter on `present` when only
   * the obligations that actually apply are wanted.
   */
  licensing: () => request<LicenceSource[]>('/api/licensing'),

  characters: () => request<CharacterEntry[]>('/api/characters'),

  character: (name?: string) =>
    request<Character>(`/api/character${query({
      name: name ?? readCharacter() ?? undefined,
    })}`),

  importCharacter: (sheet: CharacterImport) =>
    request<CharacterEntry>('/api/characters', {
      method: 'POST',
      body: JSON.stringify(sheet),
    }),

  parseCharacterPdf: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<CharacterParse>('/api/characters/parse-pdf', {
      method: 'POST',
      body,
    })
  },

  askCharacter: (question: string, character?: string, threadId?: string) =>
    request<Answer>(
      `/api/character/ask${query({
        question,
        character: character ?? readCharacter() ?? undefined,
        thread_id: threadId,
      })}`,
    ),

  sheetKeys: () => request<string[]>('/api/sheet-keys'),

  /** Generate, or replay the stored run for the same scenario, character and book count. */
  scenario: (scenario: string, character?: string) =>
    request<Generation>(`/api/scenario${query({
      character: character ?? readCharacter() ?? undefined,
    })}`, {
      method: 'POST',
      body: JSON.stringify({
        scenario,
        character: character ?? readCharacter() ?? undefined,
      }),
    }),

  /** The cached run for a scenario, or null. A miss is normal, not an error. */
  cached: (scenario: string, character?: string) =>
    request<Generation | null>(`/api/cached${query({
      scenario,
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * Refine a previous answer.
   *
   * Answers with a `Generation`, not an `Answer`: a refinement re-scribes the books, and the
   * route declares `response_model=GenerationSchema`. This mirror said `Answer` while the
   * route said otherwise, which read as fine only because `Generation` happens to carry an
   * `answer` field - so a caller rendering the prose worked and nobody noticed the badge had
   * no `source` to show.
   */
  ask: (scenario: string, question: string, character?: string, threadId?: string) =>
    request<Generation>(`/api/ask${query({
      scenario,
      character: character ?? readCharacter() ?? undefined,
    })}`, {
      method: 'POST',
      body: JSON.stringify({
        question,
        character: character ?? readCharacter() ?? undefined,
        thread_id: threadId,
      }),
    }),

  rules: (question: string, threadId?: string, character?: string) =>
    request<Answer>(`/api/rules${query({
      question,
      thread_id: threadId,
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * Explain a phrase selected from a book's prose.
   *
   * `selected_text`, not `selectedText`: FastAPI names the parameter and the query key
   * comes from it, so the camelCase spelling 422'd on every request.
   *
   * `context` is the sentence the selection came from, which the backend threads into the
   * prompt so the model can read "2 beams" as the *Eldritch Blast* beams. A 404 means the
   * SRD does not discuss the selection at all, which is a normal outcome to show.
   */
  rulesContextual: (
    selectedText: string,
    context?: string,
    documents: string[] = [],
    threadId?: string,
    character?: string,
  ) => {
    const params = new URLSearchParams({ selected_text: selectedText })
    if (context) params.set('context', context)
    if (threadId) params.set('thread_id', threadId)
    const selectedCharacter = character ?? readCharacter()
    if (selectedCharacter) params.set('character', selectedCharacter)
    // Repeated, not comma-joined: the backend declares it as a list query parameter, and a
    // joined value would resolve as one document named "Thorn Whip, Repelling Blast".
    for (const document of documents) params.append('document', document)
    return request<Answer>(`/api/rules/contextual?${params.toString()}`)
  },

  /**
   * One spell's own text. A 404 means neither the SRD nor the corpus has that name.
   *
   * `character` decides the `scaling` note — "2 beams (L5)" is only true of a level 5
   * Warlock — so it is passed through rather than left to the server's default. Omit it
   * and the server's configured character is used.
   */
  spell: (name: string, character?: string) =>
    request<Spell>(`/api/spell${query({
      name,
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * One Eldritch Invocation's rules.
   *
   * Separate from `spell` because an invocation is a class feature, not a spell, and the
   * 2024 SRD does not publish them - the text comes from our own class context.
   */
  invocation: (name: string, character?: string) =>
    request<Spell>(`/api/invocation${query({
      name,
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * Every name the prose may mention, used to decide which mentions to link.
   *
   * Spells and invocations together: the books name both in the same sentence, and the
   * caller resolves each name against `spell` and falls back to `invocation`.
   */
  spells: () => request<string[]>('/api/spells'),

  /**
   * Every vendored SRD file, with its headings nested — the Rules screen's table of
   * contents.
   *
   * Sent whole rather than per file because it is small (seven files, ~1280 headings, no
   * text) and a screen that had to ask seven times to draw one list would show it filling
   * in. The text is a separate request, so drawing the tree costs nothing.
   */
  srd: () => request<SrdDocument[]>('/api/srd'),

  /**
   * One section of one SRD file, as renderable Markdown.
   *
   * Omit `slug` for the whole document, which is what a click on the file name asks for.
   * Deterministic, like `spell`: the text is read from the file, so it cannot paraphrase a
   * rule.
   */
  srdSection: (name: string, slug?: string) =>
    request<SrdSection>(
      `/api/srd/${encodeURIComponent(name)}${query({ slug })}`,
    ),

  /**
   * Every class context file, without its text — the list of what exists.
   *
   * These are the files spliced into a prompt as `=== CHARACTER CONTEXT ===`. They are not
   * SRD text, so they are a separate call and a separate type: a summary of a class must
   * not be able to wear the quotation badge.
   */
  classContextFiles: () => request<ClassContextFile[]>('/api/class-context'),

  /**
   * One class context file, as renderable Markdown.
   *
   * `path` is the repo-relative path the list gave, e.g.
   * `context/classes/warlock/subclass/celestial.md`. Deterministic, like `srdSection`: the
   * text is read from the file, so this cannot paraphrase.
   */
  classContext: (path: string) =>
    request<ClassContext>(
      `/api/class-context/${path
        .split('/')
        .map(encodeURIComponent)
        .join('/')}`,
    ),

  /**
   * Every file of the optional rulebook source, without text.
   *
   * An **empty list means the source is not installed**, which is a normal answer rather
   * than a failure — the folder is optional, and a checkout without it loses no feature. The
   * caller renders nothing for an empty list; there is nothing to report and nothing to fix.
   */
  ionasFiles: () => request<IonasFile[]>('/api/ionas'),

  /**
   * One rule from the optional rulebook, by name.
   *
   * `source` is always `ionas-politis`. This is a third-party scan of the 2024 books, not
   * the SRD, so the card must not wear the SRD's quotation badge.
   */
  ionasRule: (name: string) =>
    request<IonasSection>(`/api/ionas/${encodeURIComponent(name)}`),

  history: (character?: string) =>
    request<RunSummary[]>(`/api/history${query({
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * Every stored ask/chat conversation, newest first.
   *
   * A conversation is a thread: the questions asked and the answers given, in order.
   * Listed rather than the individual answers because a follow-up is only meaningful
   * beside the question it followed.
   */
  conversations: (kind?: ConversationKind, character?: string) =>
    request<ConversationSummary[]>(
      `/api/conversations${query({
        kind,
        character: character ?? readCharacter() ?? undefined,
      })}`,
    ),

  /** One stored conversation, every turn in order. */
  conversation: (reference: string, character?: string) =>
    request<Conversation>(
      `/api/conversations/${encodeURIComponent(reference)}${query({
        character: character ?? readCharacter() ?? undefined,
      })}`,
    ),

  /**
   * Search the vector index directly.
   *
   * The diagnostic surface, not the recommender: it can return a spell the character could
   * never pick, on purpose. `class` is repeated rather than comma-joined because the
   * backend declares it as a list query parameter, and a joined value would resolve as one
   * class named "Wizard, Bard".
   */
  search: (params: SearchParams) => {
    const search = new URLSearchParams()
    if (params.query) search.set('query', params.query)
    if (params.mode) search.set('mode', params.mode)
    if (params.limit !== undefined) search.set('limit', String(params.limit))
    if (params.offset !== undefined) search.set('offset', String(params.offset))
    for (const name of params.classes ?? []) search.append('class', name)
    if (params.school) search.set('school', params.school)
    if (params.level_min !== undefined)
      search.set('level_min', String(params.level_min))
    if (params.level_max !== undefined)
      search.set('level_max', String(params.level_max))
    if (params.ritual !== undefined) search.set('ritual', String(params.ritual))
    if (params.spells_only !== undefined)
      search.set('spells_only', String(params.spells_only))
    if (params.all_terms !== undefined)
      search.set('all_terms', String(params.all_terms))
    if (params.doc_type) search.set('doc_type', params.doc_type)
    return request<SearchResult>(`/api/search?${search.toString()}`)
  },

  /** Every class, school and level the index holds, with counts. */
  searchFacets: () => request<SearchFacetsResponse>('/api/search/facets'),
  run: (id: string, character?: string) =>
    request<RunBooks>(`/api/runs/${encodeURIComponent(id)}${query({
      character: character ?? readCharacter() ?? undefined,
    })}`),

  /**
   * The model settings, for the settings page.
   *
   * The API key comes back masked, never in full — it is the credential the *server* uses,
   * so the response is not a way to read it out of the backend.
   */
  models: (provider?: string, search?: string) =>
    request<ModelCatalog[]>(`/api/models${query({ provider, q: search })}`),
  settings: () => request<Settings>('/api/settings'),

  /**
   * Save any of the settings, leaving the rest untouched.
   *
   * Only the supplied fields are written, so a form that changed one box does not have to
   * resend the others. Saving rebuilds the backend's model client, so the next request uses
   * the new value.
   */
  saveSettings: (patch: SettingsPatch) =>
    request<Settings>('/api/settings', { method: 'PUT', body: JSON.stringify(patch) }),

  previewContextProvenance: (url: string) =>
    request<ContextProvenance>('/api/context/provenance-preview', {
      method: 'POST',
      body: JSON.stringify({ url }),
    }),
  installContextUrl: (url: string, provenance: string) =>
    request<ContextInstall>('/api/context/install-url', {
      method: 'POST',
      body: JSON.stringify({ url, provenance }),
    }),
  installContext: (archive: File, provenance: File) => {
    const body = new FormData()
    body.append('archive', archive)
    body.append('provenance', provenance)
    return request<ContextInstall>('/api/context/install', { method: 'POST', body })
  },
  installedContexts: () => request<InstalledContext[]>('/api/context/installed'),
  deleteContext: (source: string) =>
    request<ContextAction>(`/api/context/${encodeURIComponent(source)}`, { method: 'DELETE' }),
  updateSrd: () =>
    request<ContextAction>('/api/context/srd/update', { method: 'POST' }),
  indexStatus: () => request<IndexStatus>('/api/context/index'),
  startIndex: () => request<IndexStatus>('/api/context/index', { method: 'POST' }),

  rate: (
    id: string,
    body: { score: number; book?: string; notes?: string; outcome?: string },
  ) =>
    request<Book[]>(`/api/runs/${encodeURIComponent(id)}/rate${query({
      character: readCharacter() ?? undefined,
    })}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}
