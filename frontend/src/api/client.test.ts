import { setTokenProvider } from './auth'
import {
  ApiError,
  clearConversation,
  createStory,
  interrupt,
  isTransientError,
  listLore,
  listModels,
  PROMPT_TIMEOUT,
  listPresets,
  listStories,
  readLore,
  react,
  readScript,
  sendPrompt,
  setModel,
  setReviewModel,
  undoLastTurn,
} from './client'

interface Call {
  url: string
  method: string
  headers: Record<string, string>
  body: unknown
}

function mockFetch(respond: () => Response): Call[] {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      calls.push({
        url,
        method: init.method ?? 'GET',
        headers: init.headers as Record<string, string>,
        body: typeof init.body === 'string' ? JSON.parse(init.body) : undefined,
      })
      return respond()
    })
  )
  return calls
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

afterEach(() => {
  vi.unstubAllGlobals()
  setTokenProvider(null)
})

describe('API client', () => {
  it('lists stories', async () => {
    const calls = mockFetch(() => json({ stories: ['a'], active: 'a' }))
    expect(await listStories()).toEqual({ stories: ['a'], active: 'a' })
    expect(calls[0]).toMatchObject({ url: '/api/stories', method: 'GET' })
  })

  it('creates a story', async () => {
    const calls = mockFetch(() => json({ name: 'tale' }, 201))
    expect(await createStory('tale')).toEqual({ name: 'tale' })
    expect(calls[0]).toMatchObject({ url: '/api/stories', method: 'POST', body: { name: 'tale' } })
  })

  it('creates a story of a chosen kind, or of the default kind', async () => {
    const calls = mockFetch(() => json({ name: 'tale' }, 201))
    await createStory('tale', 'mystery')
    await createStory('tale')
    expect(calls.map((call) => call.body)).toEqual([
      { name: 'tale', preset: 'mystery' },
      { name: 'tale', preset: null },
    ])
  })

  it('lists the kinds of story', async () => {
    const presets = [{ id: 'default', title: 'Story', description: 'Any story.' }]
    const calls = mockFetch(() => json({ presets }))
    expect(await listPresets()).toEqual({ presets })
    expect(calls[0]).toMatchObject({ url: '/api/presets', method: 'GET' })
  })

  it('lists models from the configured provider', async () => {
    const body = {
      provider: 'openrouter',
      models: [{ id: 'openrouter:anthropic/claude-sonnet-4.5', label: 'Anthropic: Claude Sonnet 4.5', provider: 'openrouter', context_length: 200000 }],
      error: null,
    }
    const calls = mockFetch(() => json(body))
    expect(await listModels()).toEqual(body)
    expect(calls[0]).toMatchObject({ url: '/api/models', method: 'GET' })
  })

  it('reads a sealed lore file by path, keeping the slash', async () => {
    const calls = mockFetch(() => json({ filename: 'sealed/vera ok.md', text: '' }))
    await readLore('a tale', 'sealed/vera ok.md')
    expect(calls[0]?.url).toBe('/api/stories/a%20tale/lore/sealed/vera%20ok.md')
  })

  it('sends a prompt, interrupts, sets the models and clears, on the right routes', async () => {
    const calls = mockFetch(() => new Response(null, { status: 204 }))
    await sendPrompt('a tale', 'Hello')
    await interrupt('a tale')
    await setModel('a tale', 'muse-2')
    await setReviewModel('a tale', 'critic-1')
    await setReviewModel('a tale', null)
    await clearConversation('a tale')
    expect(calls.map(({ url, method, body }) => ({ url, method, body }))).toEqual([
      { url: '/api/stories/a%20tale/prompts', method: 'POST', body: { text: 'Hello' } },
      { url: '/api/stories/a%20tale/interrupt', method: 'POST', body: undefined },
      { url: '/api/stories/a%20tale/model', method: 'PUT', body: { model_name: 'muse-2' } },
      { url: '/api/stories/a%20tale/review-model', method: 'PUT', body: { model_name: 'critic-1' } },
      { url: '/api/stories/a%20tale/review-model', method: 'PUT', body: { model_name: null } },
      { url: '/api/stories/a%20tale/clear', method: 'POST', body: undefined },
    ])
  })

  it('sends the id of a prompt, so the server takes a retried prompt once', async () => {
    const calls = mockFetch(() => json({}, 202))
    await sendPrompt('tale', 'Hello', 'p-1')
    expect(calls[0]?.body).toEqual({ text: 'Hello', prompt_id: 'p-1' })
  })

  it('gives up on a prompt the server does not answer in time, as an error a retry may fix', async () => {
    vi.useFakeTimers()
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(
          (_url: string, init: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
            })
        )
      )
      const sent = sendPrompt('tale', 'Hello', 'p-1').catch((caught: unknown) => caught)
      await vi.advanceTimersByTimeAsync(PROMPT_TIMEOUT)
      const error = await sent
      expect(error).toMatchObject({ status: 0, message: 'The server did not answer in time.' })
      expect(isTransientError(error)).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('tells errors a retry may fix from those it cannot', () => {
    for (const status of [0, 408, 429, 500, 502, 503, 504]) {
      expect(isTransientError(new ApiError(status, 'x')), String(status)).toBe(true)
    }
    for (const status of [400, 401, 403, 404, 409, 422]) {
      expect(isTransientError(new ApiError(status, 'x')), String(status)).toBe(false)
    }
    expect(isTransientError(new Error('x'))).toBe(false)
  })

  it('undoes the last turn and reports whether anything was undone', async () => {
    const calls = mockFetch(() => json({ undone: false }))
    expect(await undoLastTurn('tale')).toEqual({ undone: false })
    expect(calls[0]).toMatchObject({ url: '/api/stories/tale/undo', method: 'POST' })
  })

  it('sends a reaction to the writer\'s latest turn', async () => {
    const calls = mockFetch(() => json({ accepted: true }, 202))
    await react('a tale', 'flat')
    expect(calls[0]).toMatchObject({
      url: '/api/stories/a%20tale/reactions',
      method: 'POST',
      body: { reaction: 'flat' },
    })
  })

  it('reads the script and the lore, encoding every name', async () => {
    const calls = mockFetch(() => json({ text: '', files: [], filename: 'x' }))
    await readScript('a/b')
    await listLore('a/b')
    await readLore('a/b', 'the station?.md')
    expect(calls.map((call) => call.url)).toEqual([
      '/api/stories/a%2Fb/script',
      '/api/stories/a%2Fb/lore',
      '/api/stories/a%2Fb/lore/the%20station%3F.md',
    ])
  })

  it('sends the session token when there is one', async () => {
    setTokenProvider(async () => 'token-1')
    const calls = mockFetch(() => json({ stories: [], active: null }))
    await listStories()
    expect(calls[0]?.headers.Authorization).toBe('Bearer token-1')
  })

  it('sends no token when there is no provider or the provider has none', async () => {
    const calls = mockFetch(() => json({ stories: [], active: null }))
    await listStories()
    setTokenProvider(async () => null)
    await listStories()
    expect(calls[0]?.headers.Authorization).toBeUndefined()
    expect(calls[1]?.headers.Authorization).toBeUndefined()
  })

  it('raises the detail the server gave, with the status', async () => {
    mockFetch(() => json({ detail: 'That name is taken.' }, 400))
    await expect(createStory('tale')).rejects.toMatchObject({
      name: 'ApiError',
      status: 400,
      message: 'That name is taken.',
    })
  })

  it('joins validation messages when the detail is a list', async () => {
    mockFetch(() => json({ detail: [{ msg: 'Too short' }, { msg: 'Bad characters' }] }, 422))
    await expect(createStory('x')).rejects.toThrow('Too short; Bad characters')
  })

  it('still raises something readable when the body is not JSON', async () => {
    mockFetch(() => new Response('Bad gateway', { status: 502 }))
    const error = await listStories().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).message).toBe('The server answered 502.')
  })

  it('raises an error when the server cannot be reached', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await expect(listStories()).rejects.toMatchObject({ status: 0, message: 'Could not reach the server.' })
  })

  it('normalizes a token provider failure to a transient ApiError', async () => {
    setTokenProvider(async () => {
      throw new Error('Clerk unreachable')
    })
    const error = await listStories().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 0, message: 'Could not reach the server.' })
    expect(isTransientError(error)).toBe(true)
  })

  it('times out ordinary requests after DEFAULT_TIMEOUT', async () => {
    vi.useFakeTimers()
    try {
      vi.stubGlobal(
        'fetch',
        vi.fn(
          (_url: string, init: RequestInit) =>
            new Promise<Response>((_resolve, reject) => {
              init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
            })
        )
      )
      const pending = listStories().catch((caught: unknown) => caught)
      await vi.advanceTimersByTimeAsync(15_000)
      const error = await pending
      expect(error).toMatchObject({ status: 0, message: 'The server did not answer in time.' })
      expect(isTransientError(error)).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })
})
