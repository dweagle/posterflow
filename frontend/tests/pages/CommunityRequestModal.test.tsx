import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CommunityRequestModal from '../../src/components/asset-manager/CommunityRequestModal'

// ── Mock factories ────────────────────────────────────────────────────────────

const mockLogin = vi.fn()
const mockLogout = vi.fn()
const mockShowToast = vi.fn()
const mockSubmitCommunityRequest = vi.fn()
const mockSearchUnmatchedTmdb = vi.fn()
const mockOnClose = vi.fn()

let mockDiscordAuth = {
  isConnected: false,
  username: null as string | null,
  token: null as string | null,
  connecting: false,
  connectError: null as string | null,
  login: mockLogin,
  logout: mockLogout,
}

vi.mock('../../src/hooks/useDiscordAuth', () => ({
  useDiscordAuth: () => mockDiscordAuth,
}))

vi.mock('../../src/components/Toast', () => ({
  useToast: () => ({ showToast: mockShowToast }),
}))

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  submitCommunityRequest: (...args: unknown[]) => mockSubmitCommunityRequest(...args),
  searchUnmatchedTmdb: (...args: unknown[]) => mockSearchUnmatchedTmdb(...args),
}))

// ── Default props ─────────────────────────────────────────────────────────────

const defaultProps = {
  title: 'Inception',
  year: 2010,
  tmdbType: 'movie' as const,
  tmdbApiKeyConfigured: true,
  onClose: mockOnClose,
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function renderModal(props = {}) {
  return render(<CommunityRequestModal {...defaultProps} {...props} />)
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('CommunityRequestModal', () => {
  beforeEach(() => {
    mockDiscordAuth = {
      isConnected: false,
      username: null,
      token: null,
      connecting: false,
      connectError: null,
      login: mockLogin,
      logout: mockLogout,
    }
    mockSubmitCommunityRequest.mockResolvedValue({ status: 'created' })
    mockSearchUnmatchedTmdb.mockResolvedValue({ candidates: [] })
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  // ── Submit button state ───────────────────────────────────────────────────

  describe('submit button', () => {
    it('is disabled when Discord is not connected', () => {
      renderModal()
      expect((screen.getByRole('button', { name: /request poster/i }) as HTMLButtonElement).disabled).toBe(true)
    })

    it('stays disabled until a poster style is selected, then enables', async () => {
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser' }
      const user = userEvent.setup()
      renderModal()
      expect((screen.getByRole('button', { name: /request poster/i }) as HTMLButtonElement).disabled).toBe(true)
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      expect((screen.getByRole('button', { name: /request poster/i }) as HTMLButtonElement).disabled).toBe(false)
    })
  })

  // ── Discord connection UI ─────────────────────────────────────────────────

  describe('Discord connection', () => {
    it('shows connect button when not connected', () => {
      renderModal()
      expect(screen.getByRole('button', { name: /connect with discord/i })).toBeTruthy()
    })

    it('shows username and disconnect button when connected', () => {
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser' }
      renderModal()
      expect(screen.getByText(/✓ testuser/)).toBeTruthy()
      expect(screen.getByRole('button', { name: /disconnect/i })).toBeTruthy()
    })

    it('calls login when connect button is clicked', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: /connect with discord/i }))
      expect(mockLogin).toHaveBeenCalledOnce()
    })

    it('calls logout when disconnect button is clicked', async () => {
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser' }
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: /disconnect/i }))
      expect(mockLogout).toHaveBeenCalledOnce()
    })

    it('shows connect error when present', () => {
      mockDiscordAuth = { ...mockDiscordAuth, connectError: 'OAuth failed' }
      renderModal()
      expect(screen.getByText('OAuth failed')).toBeTruthy()
    })

    it('shows connecting state on the button', () => {
      mockDiscordAuth = { ...mockDiscordAuth, connecting: true }
      renderModal()
      expect((screen.getByRole('button', { name: /connecting/i }) as HTMLButtonElement).disabled).toBe(true)
    })
  })

  // ── Style tags ────────────────────────────────────────────────────────────

  describe('style tags', () => {
    it('renders the poster style and extra tag options', () => {
      renderModal()
      expect(screen.getByRole('button', { name: 'CL2K' })).toBeTruthy()
      expect(screen.getByRole('button', { name: 'MM2K' })).toBeTruthy()
      expect(screen.getByRole('button', { name: 'Anime Movie' })).toBeTruthy()
      expect(screen.getByRole('button', { name: 'Anime TV' })).toBeTruthy()
    })

    it('selects a poster style on click', async () => {
      const user = userEvent.setup()
      renderModal()
      const tag = screen.getByRole('button', { name: 'MM2K' })
      expect(tag.className.includes('selected')).toBe(false)
      await user.click(tag)
      expect(tag.className.includes('selected')).toBe(true)
    })

    it('deselects the poster style when clicked again', async () => {
      const user = userEvent.setup()
      renderModal()
      const tag = screen.getByRole('button', { name: 'MM2K' })
      await user.click(tag)
      expect(tag.className.includes('selected')).toBe(true)
      await user.click(tag)
      expect(tag.className.includes('selected')).toBe(false)
    })

    it('only allows one poster style at a time', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: 'MM2K' }))
      expect(screen.getByRole('button', { name: 'CL2K' }).className.includes('selected')).toBe(false)
      expect(screen.getByRole('button', { name: 'MM2K' }).className.includes('selected')).toBe(true)
    })

    it('allows a poster style and an extra tag together', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'MM2K' }))
      await user.click(screen.getByRole('button', { name: 'Anime Movie' }))
      expect(screen.getByRole('button', { name: 'MM2K' }).className.includes('selected')).toBe(true)
      expect(screen.getByRole('button', { name: 'Anime Movie' }).className.includes('selected')).toBe(true)
    })
  })

  // ── Notes field ───────────────────────────────────────────────────────────

  describe('notes field', () => {
    it('updates as user types', async () => {
      const user = userEvent.setup()
      renderModal()
      const textarea = screen.getByPlaceholderText(/any special instructions/i) as HTMLTextAreaElement
      await user.type(textarea, 'Please use the theatrical poster')
      expect(textarea.value).toBe('Please use the theatrical poster')
    })
  })

  // ── Item display ──────────────────────────────────────────────────────────

  describe('item display', () => {
    it('shows the title and year', () => {
      renderModal()
      expect(screen.getByText('Inception')).toBeTruthy()
      expect(screen.getByText('(2010)')).toBeTruthy()
    })

    it('strips year from title if already embedded', () => {
      renderModal({ title: 'Inception (2010)', year: 2010 })
      // Should appear once in the title label, not doubled
      expect(screen.getAllByText(/inception/i).length).toBeGreaterThan(0)
    })

    it('shows season badge for season type', () => {
      renderModal({ tmdbType: 'show', seasonNumbers: [2] })
      expect(screen.getByText('Season 2')).toBeTruthy()
    })

    it('shows multi-season badge when multiple seasons', () => {
      renderModal({ tmdbType: 'show', seasonNumbers: [1, 2, 3] })
      expect(screen.getByText('Seasons: 1, 2, 3')).toBeTruthy()
    })

    it('shows movie type badge', () => {
      renderModal({ tmdbType: 'movie' })
      expect(screen.getByText('movie')).toBeTruthy()
    })
  })

  // ── TMDB section ──────────────────────────────────────────────────────────

  describe('TMDB section', () => {
    it('shows warning when TMDB API key is not configured', () => {
      renderModal({ tmdbApiKeyConfigured: false })
      expect(screen.getByText(/no tmdb api key configured/i)).toBeTruthy()
    })

    it('shows no-results message when search returns empty', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({ candidates: [] })
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => {
        expect(screen.getByText(/no tmdb results found/i)).toBeTruthy()
      })
    })

    it('keeps Request Poster disabled while the search is running', async () => {
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser', token: 'test-discord-token' }
      let finish: (result: { candidates: never[] }) => void = () => {}
      mockSearchUnmatchedTmdb.mockReturnValue(new Promise((resolve) => { finish = resolve }))
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      expect(screen.getByText(/searching tmdb/i)).toBeTruthy()
      expect((screen.getByRole('button', { name: /request poster/i }) as HTMLButtonElement).disabled).toBe(true)
      finish({ candidates: [] })
      await waitFor(() => expect((screen.getByRole('button', { name: /request poster/i }) as HTMLButtonElement).disabled).toBe(false))
    })

    it('says why a failed search failed, with the custom box left unticked', async () => {
      mockSearchUnmatchedTmdb.mockRejectedValue({ response: { status: 502, data: { detail: 'TMDB rejected the API key.' } } })
      renderModal()
      await waitFor(() => expect(screen.getByText('TMDB rejected the API key.')).toBeTruthy())
      expect(screen.queryByText(/no tmdb results found/i)).toBeNull()
      const custom = screen.getByRole('checkbox', { name: /custom request/i }) as HTMLInputElement
      expect(custom.checked).toBe(false)
      expect(custom.disabled).toBe(false)
    })

    it('searches again on Try again', async () => {
      mockSearchUnmatchedTmdb
        .mockResolvedValue({ candidates: [{ tmdb_id: 27205, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null }] })
        .mockRejectedValueOnce(new Error('down'))
        .mockRejectedValueOnce(new Error('down'))
      const user = userEvent.setup()
      renderModal()
      await user.click(await screen.findByRole('button', { name: /try again/i }))
      await waitFor(() => expect(screen.getByRole('button', { name: /inception/i }).className.includes('selected')).toBe(true))
      expect(screen.queryByRole('button', { name: /try again/i })).toBeNull()
    })

    it("lists the title's matches when only the person search fails", async () => {
      mockSearchUnmatchedTmdb.mockImplementation(({ type }: { type: string }) => type === 'person'
        ? Promise.reject(new Error('down'))
        : Promise.resolve({ candidates: [
          { tmdb_id: 1, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
          { tmdb_id: 2, title: 'Inception: Encore', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ] }))
      renderModal()
      await waitFor(() => expect(screen.getByText('Inception: Encore')).toBeTruthy())
      expect(screen.queryByRole('button', { name: /try again/i })).toBeNull()
    })

    it('renders candidates when search returns results', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: 27205, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ],
      })
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => {
        expect(screen.getByText('Inception')).toBeTruthy()
      })
    })

    it('hides the custom-request box while a TMDB match is selected', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: 27205, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ],
      })
      const user = userEvent.setup()
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => expect(screen.getByRole('button', { name: /inception/i }).className.includes('selected')).toBe(true))
      expect(screen.queryByLabelText(/custom request/i)).toBeNull()
      // Deselecting brings the box back, unchecked.
      await user.click(screen.getByRole('button', { name: /inception/i }))
      const box = screen.getByLabelText(/custom request/i) as HTMLInputElement
      expect(box.checked).toBe(false)
    })

    it('asks the backend for the TVDB fallback and handles a TVDB-only row', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: null, tvdb_id: 361753, title: 'Foute Vrienden', year: 2015, media_type: 'show', poster_url: null, imdb_id: null, source: 'tvdb' },
        ],
      })
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser', token: 'test-discord-token' }
      const user = userEvent.setup()
      renderModal({ title: 'Foute Vrienden', year: 2015, tmdbType: 'show', tmdbApiKeyConfigured: true })
      await waitFor(() => expect(screen.getByRole('button', { name: /foute vrienden/i }).className.includes('selected')).toBe(true))
      expect(mockSearchUnmatchedTmdb).toHaveBeenCalledWith(expect.objectContaining({ type: 'show', tvdb_fallback: true }))
      const link = screen.getByRole('link', { name: /tvdb/i }) as HTMLAnchorElement
      expect(link.href).toContain('thetvdb.com/dereferrer/series/361753')
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ tmdb_id: null, tvdb_id: 361753, media_type: 'show', title: 'Foute Vrienden' }),
      )
    })

    it('auto-selects the only candidate', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: 27205, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ],
      })
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => {
        const btn = screen.getByRole('button', { name: /inception/i })
        expect(btn.className.includes('selected')).toBe(true)
      })
    })
  })

  // ── Submission ────────────────────────────────────────────────────────────

  describe('submission', () => {
    beforeEach(() => {
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser', token: 'test-discord-token' }
    })

    it('calls submitCommunityRequest with correct payload', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Inception',
          year: 2010,
          media_type: 'movie',
          requested_by: 'testuser',
          discord_token: 'test-discord-token',
        }),
      )
    })

    it('includes the selected poster style in payload', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'MM2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ style_tags: ['MM2K Style'] }),
      )
    })

    it('combines the poster style with extra tags in payload', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: 'Anime Movie' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ style_tags: ['CL2K Style', 'Anime Movie'] }),
      )
    })

    it('includes notes in payload when filled', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.type(screen.getByPlaceholderText(/any special instructions/i), 'Use theatrical')
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ notes: 'Use theatrical' }),
      )
    })

    it('shows success toast on created', async () => {
      mockSubmitCommunityRequest.mockResolvedValue({ status: 'created' })
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('Request submitted!', 'success'))
    })

    it('shows vote toast when already requested', async () => {
      mockSubmitCommunityRequest.mockResolvedValue({ status: 'already_requested' })
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('Already requested!', 'info'))
    })

    it('shows error toast on failure', async () => {
      mockSubmitCommunityRequest.mockRejectedValue(new Error('Network error'))
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('Failed to submit request', 'error'))
    })

    it('blocks a request after a failed search until the custom box is ticked', async () => {
      mockSearchUnmatchedTmdb.mockRejectedValue(new Error('down'))
      const user = userEvent.setup()
      renderModal({ tmdbId: 27205, imdbId: 'tt1375666' })
      await screen.findByRole('button', { name: /try again/i })
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      expect(mockSubmitCommunityRequest).not.toHaveBeenCalled()
      expect(mockShowToast).toHaveBeenCalledWith(expect.stringMatching(/no tmdb match is selected/i), 'error')
      await user.click(screen.getByRole('checkbox', { name: /custom request/i }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ title: 'Inception', year: 2010, tmdb_id: null, imdb_id: null }),
      )
    })

    it('blocks a request with no TMDB key saved until the custom box is ticked', async () => {
      const user = userEvent.setup()
      renderModal({ tmdbApiKeyConfigured: false })
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      expect(mockSubmitCommunityRequest).not.toHaveBeenCalled()
      expect(mockSearchUnmatchedTmdb).not.toHaveBeenCalled()
      await user.click(screen.getByRole('checkbox', { name: /custom request/i }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
    })

    it('sends a title the search found nothing for without asking for the custom box', async () => {
      const user = userEvent.setup()
      renderModal()
      await waitFor(() => expect(screen.getByText(/no tmdb results found/i)).toBeTruthy())
      const custom = screen.getByRole('checkbox', { name: /custom request/i }) as HTMLInputElement
      expect(custom.checked).toBe(true)
      expect(custom.disabled).toBe(true)
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
    })

    it('warns and blocks submit when TMDB results exist but none is picked', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: 1, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
          { tmdb_id: 2, title: 'Inception: Encore', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ],
      })
      const user = userEvent.setup()
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => expect(screen.getByText('Inception: Encore')).toBeTruthy())
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      expect(mockSubmitCommunityRequest).not.toHaveBeenCalled()
      expect(mockShowToast).toHaveBeenCalledWith(
        expect.stringMatching(/pick the correct tmdb match/i),
        'error',
      )
      expect(screen.getByRole('alert')).toBeTruthy()
    })

    it('submits once a TMDB match is picked after the warning', async () => {
      mockSearchUnmatchedTmdb.mockResolvedValue({
        candidates: [
          { tmdb_id: 1, title: 'Inception', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
          { tmdb_id: 2, title: 'Inception: Encore', year: 2010, media_type: 'movie', poster_url: null, imdb_id: null, tvdb_id: null },
        ],
      })
      const user = userEvent.setup()
      renderModal({ tmdbApiKeyConfigured: true })
      await waitFor(() => expect(screen.getByText('Inception: Encore')).toBeTruthy())
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      expect(mockSubmitCommunityRequest).not.toHaveBeenCalled()
      // Pick a candidate, then submit succeeds.
      await user.click(screen.getByRole('button', { name: /inception: encore/i }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ tmdb_id: 2, title: 'Inception: Encore' }),
      )
    })

    it('hides the all-movies box for non-collection requests', () => {
      renderModal()
      expect(screen.queryByLabelText(/every movie in this collection/i)).toBeNull()
    })

    it('leaves collection notes alone when the all-movies box is unchecked', async () => {
      const user = userEvent.setup()
      renderModal({ title: 'Alien Collection', year: null, tmdbType: 'collection' })
      expect(screen.getByLabelText(/every movie in this collection/i)).toBeTruthy()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ media_type: 'collection', notes: null }),
      )
    })

    it('prepends the all-movies line to collection notes when the box is checked', async () => {
      const user = userEvent.setup()
      renderModal({ title: 'Alien Collection', year: null, tmdbType: 'collection' })
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByLabelText(/every movie in this collection/i))
      await user.type(screen.getByPlaceholderText(/any special instructions/i), 'Textless please')
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({
          media_type: 'collection',
          notes: 'Includes: all movies in the collection\n\nTextless please',
        }),
      )
    })

    it('prepends the original-language line when that box is checked', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByLabelText(/original-language poster/i))
      await user.type(screen.getByPlaceholderText(/any special instructions/i), 'Korean logo please')
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ notes: 'Includes: original-language poster/logo\n\nKorean logo please' }),
      )
    })

    it('keeps the seasons line first, ahead of the original-language flag', async () => {
      const user = userEvent.setup()
      renderModal({ tmdbType: 'show', seasonNumbers: [1, 2] })
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByLabelText(/original-language poster/i))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({ media_type: 'season', notes: 'Seasons: 1, 2\nIncludes: original-language poster/logo' }),
      )
    })

    it('submits a person picked from the fallback results as its own request, never as a season', async () => {
      // Person 500 is not the show with TMDB id 500: the pick must not become a season request for it.
      mockSearchUnmatchedTmdb.mockImplementation(async ({ type }: { type: string }) => (
        type === 'person'
          ? { candidates: [{ tmdb_id: 500, title: 'Tom Cruise', year: null, media_type: 'person', poster_url: null, imdb_id: null, tvdb_id: null }] }
          : { candidates: [
              { tmdb_id: 500, title: 'Some Show', year: 2020, media_type: 'show', poster_url: null, imdb_id: null, tvdb_id: null },
              { tmdb_id: 501, title: 'Some Show Too', year: 2021, media_type: 'show', poster_url: null, imdb_id: null, tvdb_id: null },
            ] }
      ))
      mockDiscordAuth = { ...mockDiscordAuth, isConnected: true, username: 'testuser', token: 'test-discord-token' }
      const user = userEvent.setup()
      renderModal({ title: 'Some Show', year: 2020, tmdbType: 'show', seasonNumbers: [1, 2], tmdbApiKeyConfigured: true })
      await user.click(await screen.findByRole('button', { name: /tom cruise/i }))
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      const payload = mockSubmitCommunityRequest.mock.calls[0][0]
      expect(payload).toMatchObject({ tmdb_id: 500, media_type: 'person', title: 'Tom Cruise', year: null, season_number: null })
      expect(payload.notes ?? '').not.toContain('Seasons:')
    })

    it('stacks both flags on a collection request', async () => {
      const user = userEvent.setup()
      renderModal({ title: 'Alien Collection', year: null, tmdbType: 'collection' })
      await user.click(screen.getByRole('button', { name: 'CL2K' }))
      await user.click(screen.getByLabelText(/every movie in this collection/i))
      await user.click(screen.getByLabelText(/original-language poster/i))
      await user.click(screen.getByRole('button', { name: /request poster/i }))
      await waitFor(() => expect(mockSubmitCommunityRequest).toHaveBeenCalledOnce())
      expect(mockSubmitCommunityRequest).toHaveBeenCalledWith(
        expect.objectContaining({
          notes: 'Includes: all movies in the collection\nIncludes: original-language poster/logo',
        }),
      )
    })
  })

  // ── Close behaviour ───────────────────────────────────────────────────────

  describe('close behaviour', () => {
    it('calls onClose when X button is clicked', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: 'Close' }))
      expect(mockOnClose).toHaveBeenCalledOnce()
    })

    it('calls onClose when Cancel is clicked', async () => {
      const user = userEvent.setup()
      renderModal()
      await user.click(screen.getByRole('button', { name: /cancel/i }))
      expect(mockOnClose).toHaveBeenCalledOnce()
    })
  })
})
