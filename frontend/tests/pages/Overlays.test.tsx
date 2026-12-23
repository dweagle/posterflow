import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Overlays from '../../src/pages/Overlays'
import type { OverlayDefinition, OverlayPlacement, OverlaysConfig } from '../../src/api/overlays'
import { pick, picker, pickerOptions } from '../utils/listPicker'

const mockShowToast = vi.fn()
const mockGetJob = vi.fn()
const mockGetOverlayTypes = vi.fn()
const mockGetOverlaysConfig = vi.fn()
const mockSaveOverlaysConfig = vi.fn()
const mockGetOverlayFonts = vi.fn()
const mockFetchOverlayPreview = vi.fn()
const mockRunOverlays = vi.fn()
const mockReadOverlayImport = vi.fn()
const mockImportOverlays = vi.fn()
const mockExportOverlays = vi.fn()
const mockGetOverlayExportOptions = vi.fn()
const mockRunTool = vi.fn()
const mockGetTools = vi.fn()

vi.mock('../../src/components/Toast', () => ({
  useToast: () => ({ showToast: mockShowToast }),
}))

vi.mock('../../src/api/client', () => ({
  getApiErrorMessage: () => 'api error',
  getJob: (...args: unknown[]) => mockGetJob(...args),
}))

vi.mock('../../src/api/tools', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/tools')>()),
  runTool: (...args: unknown[]) => mockRunTool(...args),
  getTools: (...args: unknown[]) => mockGetTools(...args),
}))

vi.mock('../../src/api/overlays', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/overlays')>('../../src/api/overlays')
  return {
    ...actual,
    getOverlayTypes: (...args: unknown[]) => mockGetOverlayTypes(...args),
    getOverlaysConfig: (...args: unknown[]) => mockGetOverlaysConfig(...args),
    saveOverlaysConfig: (...args: unknown[]) => mockSaveOverlaysConfig(...args),
    getOverlayFonts: (...args: unknown[]) => mockGetOverlayFonts(...args),
    fetchOverlayPreview: (...args: unknown[]) => mockFetchOverlayPreview(...args),
    runOverlays: (...args: unknown[]) => mockRunOverlays(...args),
    readOverlayImport: (...args: unknown[]) => mockReadOverlayImport(...args),
    importOverlays: (...args: unknown[]) => mockImportOverlays(...args),
    exportOverlays: (...args: unknown[]) => mockExportOverlays(...args),
    getOverlayExportOptions: (...args: unknown[]) => mockGetOverlayExportOptions(...args),
  }
})

const placement: OverlayPlacement = {
  horizontal_align: 'center',
  horizontal_offset: 0,
  vertical_align: 'top',
  vertical_offset: 35,
  font: 'RobotoCondensed-Variable',
  font_weight: 'SemiBold',
  font_size: 48,
  font_color: '#FFFFFF',
  letter_spacing: 6,
  stroke_width: 0,
  stroke_color: '#000000',
  back_enabled: true,
  back_style: 'solid',
  back_color: '#000000B3',
  back_padding: 22,
  back_radius: 30,
  back_line_color: '#00000000',
  back_line_width: 0,
  back_min_width: 0,
  back_max_width: 0,
  gradient_start: '#000000D9',
  gradient_mode: 'linear',
  gradient_angle: 90,
  gradient_spread: 60,
  gradient_band_offset: 0,
  gradient_band_height: 400,
  gradient_band_left: 0,
  gradient_band_right: 0,
  gradient_band_curve: 'linear',
}

const statusType = {
  key: 'status',
  label: 'Airing Status',
  description: 'AIRING / ENDED badges',
  order: 10,
  targets: ['movie', 'show', 'season'],  // as the real Airing Status type: movies get a New badge
  needs: ['tmdb'],
  hidden_placement: ['back_color'],
  schema: [
    { kind: 'number', key: 'new_days', label: 'New for (days)', min: 1, max: 365, section: 'Timing' },
    { kind: 'toggle', key: 'apply_to_seasons', label: 'Season posters too', section: 'Seasons', help: 'Also badge each season poster.' },
    { kind: 'toggle', key: 'show_dates', label: 'Show dates', section: 'Dates' },
    {
      kind: 'states',
      key: 'states',
      label: 'Statuses',
      items: [
        { key: 'airing', label: 'Airing', fields: [{ kind: 'text', key: 'text', label: 'Text' }, { kind: 'text', key: 'text_with_date', label: 'Text with date', depends_on: 'show_dates' }, { kind: 'color', key: 'back_color', label: 'Backdrop', alpha: true }], disabled_fields: [] },
        { key: 'ended', label: 'Ended', fields: [{ kind: 'text', key: 'text', label: 'Text' }, { kind: 'text', key: 'text_with_date', label: 'Text with date', depends_on: 'show_dates' }, { kind: 'color', key: 'back_color', label: 'Backdrop', alpha: true }], disabled_fields: ['text_with_date'] },
      ],
    },
  ],
  variants: [
    { key: 'airing', label: 'Airing', group: 'states', item: 'airing' },
    { key: 'ended', label: 'Ended', group: 'states', item: 'ended' },
  ],
  default_placement: placement,
  default_options: { new_days: 30, apply_to_seasons: false, show_dates: true, states: { airing: { enabled: true, text: 'AIRING', back_color: '#1E88E5E6' }, ended: { enabled: true, text: 'ENDED', back_color: '#424242E6' } } },
}

const ratingType = {
  key: 'rating',
  label: 'Rating',
  description: 'The score on a color-coded box',
  order: 20,
  targets: ['movie', 'show'],
  needs: [],
  hidden_placement: ['back_color'],
  schema: [
    { kind: 'select', key: 'source', label: 'Source', section: 'Source', options: [{ value: 'server_audience', label: 'Audience rating (Plex / Jellyfin)' }, { value: 'tmdb', label: 'TMDB score' }] },
    { kind: 'number', key: 'hide_below', label: 'Hide below', min: 0, max: 10, step: 0.1, section: 'Number' },
    { kind: 'toggle', key: 'tmdb_only', label: 'TMDB only', section: 'Source', show_when: { source: 'tmdb' } },
    {
      kind: 'states',
      key: 'tiers',
      label: 'Tiers',
      items: [
        { key: 'top', label: 'Top', fields: [{ kind: 'number', key: 'min', label: 'From', min: 0, max: 10, step: 0.1 }, { kind: 'color', key: 'back_color', label: 'Backdrop', alpha: true }] },
        { key: 'low', label: 'Low', fields: [{ kind: 'number', key: 'min', label: 'From', min: 0, max: 10, step: 0.1 }, { kind: 'color', key: 'back_color', label: 'Backdrop', alpha: true }] },
      ],
    },
  ],
  variants: [{ key: 'top', label: 'Top (9.2)', group: 'tiers', item: 'top' }, { key: 'low', label: 'Low (4.3)', group: 'tiers', item: 'low' }, { key: 'sample', label: 'Audience sample', option: 'source', labels: { server_audience: 'Audience sample', tmdb: 'TMDB sample' } }],
  default_placement: { ...placement, horizontal_align: 'right' as const, vertical_align: 'bottom' as const },
  default_options: { source: 'server_audience', hide_below: 0, tmdb_only: false, tiers: { top: { enabled: true, min: 9, back_color: '#0B6E0BFF' }, low: { enabled: true, min: 0, back_color: '#E23133FF' } } },
}

// Dropdowns on this page are ListPickers (see tests/utils/listPicker): opened to read or choose.
const stateLabels = () => pickerOptions('Preview State')
const pickState = (label: string) => pick('Preview State', label)

const baseConfig = (): OverlaysConfig => ({
  enabled: false,
  all_libraries: true,
  libraries: [],
  badge_server_posters: false,
  badge_server_cards: false,
  badge_video_frames: true,
  prune_plex_uploads: true,
  types: {
    status: { enabled: false, overlays: [{ name: 'Airing Status', enabled: true, all_libraries: true, libraries: [], borders: [], canvas: 'poster', placement: { ...placement }, options: JSON.parse(JSON.stringify(statusType.default_options)) }] },
    rating: { enabled: false, overlays: [{ name: 'Rating', enabled: true, all_libraries: true, libraries: [], borders: [], canvas: 'poster', placement: { ...ratingType.default_placement }, options: JSON.parse(JSON.stringify(ratingType.default_options)) }] },
  },
})

const renderPage = () => render(<MemoryRouter><Overlays /></MemoryRouter>)

describe('Overlays', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:preview'), revokeObjectURL: vi.fn() })
    Object.defineProperty(HTMLImageElement.prototype, 'clientWidth', { configurable: true, get: () => 500 })
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType] })
    mockGetOverlaysConfig.mockResolvedValue({ config: baseConfig(), has_tmdb_key: true, library_configs: [], badged_count: 0 })
    mockRunTool.mockImplementation(async (id: string) => ({ success: true, job_id: id === 'plex_cleanup' ? 11 : 12, message: 'queued' }))
    mockGetTools.mockResolvedValue({ groups: [
      { id: 'plex', label: 'Plex', instances: ['plex'], tools: [{ id: 'plex_reset_posters', label: 'Reset Plex posters', available: true }] },
      { id: 'jellyfin', label: 'Jellyfin', instances: [], tools: [{ id: 'jellyfin_reset_posters', label: 'Reset Jellyfin posters', available: false }] },
    ] })
    mockGetOverlayFonts.mockResolvedValue({ fonts: [
      { id: 'RobotoCondensed-Variable', label: 'Roboto Condensed', source: 'bundled', weights: ['Regular', 'SemiBold', 'Bold'] },
      { id: 'LiberationSans-Regular', label: 'Liberation Sans', source: 'bundled', weights: [] },
    ] })
    mockSaveOverlaysConfig.mockImplementation(async (config: unknown) => ({ success: true, config, badged_count: 0 }))
    mockGetJob.mockResolvedValue({ id: 7, status: 'completed', message: 'Overlays complete: 3 restored', error: null })
    mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 300, y: 35, w: 400, h: 80 }, text: 'AIRING' })
    mockRunOverlays.mockResolvedValue({ success: true, job_id: 7, message: 'queued' })
    mockGetOverlayExportOptions.mockResolvedValue({ images: {} })
    mockExportOverlays.mockResolvedValue(undefined)
  })

  afterEach(() => {
    cleanup()
  })

  it('lists overlay types, enables one, and saves the config', async () => {
    const user = userEvent.setup()
    renderPage()
    expect(await screen.findByRole('heading', { level: 2, name: 'Airing Status' })).toBeTruthy()
    expect(screen.getByText('Overlays are OFF')).toBeTruthy()
    // Every status sets its own backdrop, so the shared backdrop color is hidden for this type.
    expect(screen.queryByLabelText('Color')).toBeNull()
    expect(screen.getByLabelText('Default text color')).toBeTruthy()

    await user.click(screen.getByLabelText('Overlays are OFF'))
    await user.click(screen.getByLabelText('Airing Status off'))
    // Toolbar, the card's head and its foot all offer the Save + Cancel pair.
    expect(screen.getAllByRole('button', { name: /^Save$/ })).toHaveLength(3)
    expect(screen.getAllByRole('button', { name: /^Cancel$/ })).toHaveLength(3)
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[2])

    await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
    const saved = mockSaveOverlaysConfig.mock.calls[0][0]
    expect(saved.enabled).toBe(true)
    expect(saved.types.status.enabled).toBe(true)
    expect(mockShowToast).toHaveBeenCalledWith('Overlay settings saved', 'success')
  })

  it('renders the preview for the selected state and moves the badge by dragging', async () => {
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalled())
    expect(mockFetchOverlayPreview.mock.calls[0][0]).toMatchObject({ type: 'status', variant: 'airing' })

    const handle = await screen.findByRole('slider', { name: /Badge position/ })
    fireEvent.load(screen.getByAltText(/Overlay preview/))
    fireEvent.pointerDown(handle, { clientX: 0, clientY: 0, pointerId: 1 })
    expect(document.activeElement).toBe(handle)  // a click focuses the handle so arrow keys work
    fireEvent.pointerMove(handle, { clientX: 50, clientY: 20, pointerId: 1 })
    fireEvent.pointerUp(handle, { clientX: 50, clientY: 20, pointerId: 1 })

    // 500px wide image → 0.5 px per reference px: dx 50 → 100, dy 20 → 40.
    // Centered badge (w 400) at x 300 moved to 400 → offset 100; top-aligned y 35 → 75.
    await waitFor(() => {
      const last = mockFetchOverlayPreview.mock.calls.at(-1)?.[0]
      expect(last.placement.horizontal_offset).toBe(100)
      expect(last.placement.vertical_offset).toBe(75)
    })

    // Shift+arrow nudges 10 reference px from the current offsets, and repeats accumulate
    // even though the (mocked, static) preview never reports a new badge rect.
    fireEvent.keyDown(screen.getByRole('slider', { name: /Badge position/ }), { key: 'ArrowRight', shiftKey: true })
    fireEvent.keyDown(screen.getByRole('slider', { name: /Badge position/ }), { key: 'ArrowRight', shiftKey: true })
    fireEvent.keyDown(screen.getByRole('slider', { name: /Badge position/ }), { key: 'ArrowUp' })
    await waitFor(() => {
      const last = mockFetchOverlayPreview.mock.calls.at(-1)?.[0]
      expect(last.placement.horizontal_offset).toBe(120)
      expect(last.placement.vertical_offset).toBe(74)
    })
  })

  it('snaps a nearby drag onto the center line / edge margin and re-anchors the alignment', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const handle = await screen.findByRole('slider', { name: /Badge position/ })
    fireEvent.load(screen.getByAltText(/Overlay preview/))
    // Badge (x 300, w 400) is already centered; 5px right and 5px up at 0.5 scale is
    // 10 / 10 reference px — inside the snap distance of the center line and top margin.
    fireEvent.pointerDown(handle, { clientX: 0, clientY: 0, pointerId: 1 })
    fireEvent.pointerMove(handle, { clientX: 5, clientY: -5, pointerId: 1 })
    fireEvent.pointerUp(handle, { clientX: 5, clientY: -5, pointerId: 1 })
    await waitFor(() => {
      const last = mockFetchOverlayPreview.mock.calls.at(-1)?.[0]
      expect(last.placement).toMatchObject({ horizontal_align: 'center', horizontal_offset: 0, vertical_align: 'top', vertical_offset: 35 })
    })

    // The anchor grid pins the badge to an edge pair with the same margin.
    await user.click(screen.getByRole('button', { name: 'Bottom right' }))
    await waitFor(() => {
      const last = mockFetchOverlayPreview.mock.calls.at(-1)?.[0]
      expect(last.placement).toMatchObject({ horizontal_align: 'right', horizontal_offset: 35, vertical_align: 'bottom', vertical_offset: 35 })
    })
  })

  it('switches preview state and edits an option field', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    pickState('Ended')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].variant).toBe('ended'))

    // The shared cards, the type's sections as their own cards, and the statuses as one table.
    for (const name of ['Preview', 'Position', 'Text', 'Backdrop', 'Timing', 'Dates', 'Statuses']) {
      expect(screen.getByRole('heading', { level: 3, name })).toBeTruthy()
    }
    const endedText = screen.getByLabelText('Ended Text')
    await user.clear(endedText)
    await user.type(endedText, 'FINISHED')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.states.ended.text).toBe('FINISHED'))
    expect(screen.getByRole('row', { name: /Ended/ })).toBeTruthy()
    // A status that never carries a date has its dated text locked; a dated one keeps it editable.
    expect((screen.getByLabelText('Ended Text with date') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByLabelText('Airing Text with date') as HTMLInputElement).disabled).toBe(false)
    expect((screen.getByLabelText('Ended Backdrop') as HTMLInputElement).disabled).toBe(false)
    // Backdrop off locks the Backdrop tab's fields and every status's backdrop color.
    expect((screen.getByLabelText('Padding') as HTMLInputElement).disabled).toBe(false)
    await user.click(screen.getByLabelText('Backdrop on'))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.back_enabled).toBe(false))
    expect((screen.getByLabelText('Padding') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByLabelText('Ended Backdrop') as HTMLInputElement).disabled).toBe(true)
    await user.click(screen.getByLabelText('Ended on'))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.states.ended.enabled).toBe(false))
    // A state switched off leaves the preview list; the pick falls back to one that is on.
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].variant).toBe('airing'))
    expect(picker('Preview State').textContent).toBe('Airing')
    expect(stateLabels()).toEqual(['Airing'])
  })

  it('shows a second overlay type as its own tab with decimal tier thresholds', async () => {
    const user = userEvent.setup()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, ratingType] })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('tab', { name: /Rating/ }))
    await screen.findByRole('heading', { level: 2, name: 'Rating' })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({ type: 'rating', variant: 'top' }))
    expect(screen.getByLabelText('Source')).toBeTruthy()
    const from = screen.getByLabelText('Top From') as HTMLInputElement
    expect(from.step).toBe('0.1')
    fireEvent.change(from, { target: { value: '8.5' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.tiers.top.min).toBe(8.5))
    fireEvent.change(screen.getByLabelText('Hide below'), { target: { value: '6.5' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.hide_below).toBe(6.5))
  })

  it('draws the other enabled overlays under the one being edited', async () => {
    const user = userEvent.setup()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, ratingType] })
    const cfg = baseConfig()
    cfg.types.status.enabled = true
    cfg.types.rating.enabled = true
    mockGetOverlaysConfig.mockResolvedValue({ config: cfg, has_tmdb_key: true, library_configs: [], badged_count: 0 })
    mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 300, y: 35, w: 400, h: 80 }, text: 'AIRING', layers: [{ type: 'rating', rect: { x: 665, y: 1365, w: 300, h: 100 } }] })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    // Editing status: the rating badge is drawn underneath, in the rating tab's own placement.
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].others).toEqual([
      expect.objectContaining({ type: 'rating', variant: 'top', placement: expect.objectContaining({ horizontal_align: 'right' }) }),
    ]))
    // The rating badge has a handle of its own: a nudge on it changes the rating overlay, not the status one.
    const ratingHandle = await screen.findByRole('slider', { name: /Rating position/ })
    fireEvent.load(screen.getByAltText(/Overlay preview/))
    fireEvent.keyDown(ratingHandle, { key: 'ArrowLeft', shiftKey: true })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({
      type: 'status', placement: expect.objectContaining({ horizontal_offset: 0 }),
      others: [expect.objectContaining({ type: 'rating', placement: expect.objectContaining({ horizontal_align: 'right', horizontal_offset: 10 }) })],  // right-aligned: left grows the offset
    }))
    // Switch tabs: now the status badge is the context layer.
    await user.click(screen.getByRole('tab', { name: /Rating/ }))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({ type: 'rating', others: [expect.objectContaining({ type: 'status', variant: 'airing' })] }))
    // Turn status off: it leaves the rating preview.
    await user.click(screen.getByLabelText('Airing Status on'))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].others).toEqual([]))
  })

  it('cancels unsaved edits back to the saved settings', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const cancels = screen.getAllByRole('button', { name: /^Cancel$/ }) as HTMLButtonElement[]
    expect(cancels.every((b) => b.disabled)).toBe(true)  // nothing to cancel yet
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalledTimes(1))  // the saved settings, rendered once
    fireEvent.change(screen.getByLabelText('Padding'), { target: { value: '99' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.back_padding).toBe(99))
    expect(cancels.every((b) => !b.disabled)).toBe(true)
    const rendered = mockFetchOverlayPreview.mock.calls.length
    await user.click(cancels[1])
    expect((screen.getByLabelText('Padding') as HTMLInputElement).value).toBe('22')
    // The saved settings were rendered when the page opened: that preview comes back from the cache, no new request.
    await new Promise((r) => setTimeout(r, 450))
    expect(mockFetchOverlayPreview).toHaveBeenCalledTimes(rendered)
    expect(cancels.every((b) => b.disabled)).toBe(true)
    expect(mockSaveOverlaysConfig).not.toHaveBeenCalled()
  })

  it('puts one status\u2019s colors back to the type defaults', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const reset = screen.getByRole('button', { name: 'Ended default colors' }) as HTMLButtonElement
    expect(reset.disabled).toBe(true)  // already at defaults
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalledTimes(1))  // the defaults, rendered once
    const ended = screen.getByLabelText('Ended Backdrop')
    await user.clear(ended)
    await user.type(ended, '#112233FF')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.states.ended.back_color).toBe('#112233FF'))
    expect(reset.disabled).toBe(false)
    const rendered = mockFetchOverlayPreview.mock.calls.length
    await user.click(reset)
    expect((screen.getByLabelText('Ended Backdrop') as HTMLInputElement).value).toBe('#424242E6')
    // Text and the on/off state are left alone.
    expect((screen.getByLabelText('Ended Text') as HTMLInputElement).value).toBe('ENDED')
    // Back at the defaults the page opened with: that preview comes back from the cache, no new request.
    await new Promise((r) => setTimeout(r, 450))
    expect(mockFetchOverlayPreview).toHaveBeenCalledTimes(rendered)
  })

  it('only lets a saved, enabled config run and queues the job', async () => {
    const user = userEvent.setup()
    mockGetOverlaysConfig.mockResolvedValue({ config: { ...baseConfig(), enabled: true, types: { status: { ...baseConfig().types.status, enabled: true } } }, has_tmdb_key: true, library_configs: [], badged_count: 3 })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const apply = screen.getByRole('button', { name: /Apply Changes/ })
    expect((apply as HTMLButtonElement).disabled).toBe(false)
    await user.click(apply)
    await waitFor(() => expect(mockRunOverlays).toHaveBeenCalledWith({ mode: 'incremental' }))
    expect(mockShowToast).toHaveBeenCalledWith('Overlays Run started (Job ID: 7)', 'success')
    // Rebuild All re-uploads every badge: its own mode, so the engine cannot skip identical ones.
    await waitFor(() => expect((screen.getByRole('button', { name: /Rebuild All/ }) as HTMLButtonElement).disabled).toBe(false))
    await user.click(screen.getByRole('button', { name: /Rebuild All/ }))
    await waitFor(() => expect(mockRunOverlays).toHaveBeenCalledWith({ mode: 'rebuild' }))
    expect(mockShowToast).toHaveBeenCalledWith('Rebuild All started (Job ID: 7)', 'success')
    // Remove Overlays is available while ON too, as an explicit restore run.
    await waitFor(() => expect((screen.getByRole('button', { name: 'Remove All (3)' }) as HTMLButtonElement).disabled).toBe(false))  // the count of badged items
    await user.click(screen.getByRole('button', { name: 'Remove All (3)' }))
    await waitFor(() => expect(mockRunOverlays).toHaveBeenCalledWith({ mode: 'restore' }))

    await user.click(screen.getByLabelText('Overlays are ON'))
    // Off + unsaved: the run button becomes "Remove Overlays" but waits for a save…
    const remove = screen.getByRole('button', { name: 'Remove All (3)' }) as HTMLButtonElement
    expect(remove.disabled).toBe(true)
    // …saving "off" changes nothing on the servers by itself…
    mockSaveOverlaysConfig.mockImplementationOnce(async (config: unknown) => ({ success: true, config, badged_count: 3 }))
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('Overlay settings saved', 'success'))
    expect(mockRunOverlays).toHaveBeenCalledTimes(3)  // apply, rebuild, remove: saving queued nothing
    // …the button does, and once its job finishes the count refreshes from the server.
    mockShowToast.mockClear()
    mockGetOverlaysConfig.mockResolvedValue({ config: { ...baseConfig(), enabled: false, types: { status: { ...baseConfig().types.status, enabled: true } } }, has_tmdb_key: true, library_configs: [], badged_count: 0 })
    await user.click(screen.getByRole('button', { name: 'Remove All (3)' }))
    await waitFor(() => expect(mockRunOverlays).toHaveBeenLastCalledWith({ mode: 'restore' }))
    await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('Remove Overlays finished: Overlays complete: 3 restored', 'success'))
    expect((screen.getByRole('button', { name: 'Remove All' }) as HTMLButtonElement).disabled).toBe(true)  // 0 badged now: no count
  })

  it('previews on the bordered poster by default and can switch to the plain one', async () => {
    localStorage.removeItem('posterflow.overlays.previewBase')
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalled())
    expect(mockFetchOverlayPreview.mock.calls[0][0].base).toBe('bordered')
    expect((screen.getByLabelText('Use my border settings') as HTMLInputElement).checked).toBe(true)
    await user.click(screen.getByLabelText('Use my border settings'))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].base).toBe('plain'))
    expect(localStorage.getItem('posterflow.overlays.previewBase')).toBe('plain')
  })

  it('keeps a saved plain-poster choice', async () => {
    localStorage.setItem('posterflow.overlays.previewBase', 'plain')
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalled())
    expect(mockFetchOverlayPreview.mock.calls[0][0].base).toBe('plain')
    expect((screen.getByLabelText('Use my border settings') as HTMLInputElement).checked).toBe(false)
    localStorage.removeItem('posterflow.overlays.previewBase')
  })

  it('switches the backdrop style between solid, gradient box and edge band', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    // Solid: box fields, no fade fields.
    expect(screen.getByLabelText('Padding')).toBeTruthy()
    expect(screen.queryByLabelText('Fade color')).toBeNull()
    // Gradient box: fade color + angle, and the box fields stay.
    pick('Style', 'Gradient box')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.back_style).toBe('gradient'))
    expect(screen.getByLabelText('Fade color')).toBeTruthy()
    expect(screen.getByLabelText('Padding')).toBeTruthy()
    expect(screen.queryByLabelText('Height')).toBeNull()
    fireEvent.change(screen.getByLabelText('Angle'), { target: { value: '180' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.gradient_angle).toBe(180))
    // From the centre out: the angle goes; spread takes its place.
    pick('Direction', 'From center')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.gradient_mode).toBe('center'))
    expect(screen.queryByLabelText('Angle')).toBeNull()
    fireEvent.change(screen.getByLabelText('Spread'), { target: { value: '40' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.gradient_spread).toBe(40))
    // Band: no box, so the box fields go and the top offset/height/side-inset fields appear.
    pick('Style', 'Edge band')
    expect(screen.getByLabelText('Height')).toBeTruthy()
    expect(screen.queryByLabelText('Padding')).toBeNull()
    // The band can fade in a straight line or ease out softly.
    expect(pickerOptions('Fade')).toEqual(['Linear', 'Soft'])
    pick('Fade', 'Soft')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.gradient_band_curve).toBe('soft'))
    fireEvent.change(screen.getByLabelText('Height'), { target: { value: '300' } })
    fireEvent.change(screen.getByLabelText('From left'), { target: { value: '150' } })
    fireEvent.change(screen.getByLabelText('From top'), { target: { value: '80' } })
    expect(screen.queryByLabelText('Edge')).toBeNull()  // the band always sits at the top
    await waitFor(() => {
      const last = mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement
      expect(last.gradient_band_height).toBe(300)
      expect(last.gradient_band_left).toBe(150)
      expect(last.gradient_band_offset).toBe(80)
    })
    // The one switch turns everything off.
    await user.click(screen.getByLabelText('Backdrop on'))
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.back_enabled).toBe(false))
    expect((screen.getByLabelText('Height') as HTMLInputElement).disabled).toBe(true)
  })

  it('disables the weight control for a font without variable weights', async () => {
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    expect(picker('Weight').disabled).toBe(false)
    expect(pickerOptions('Weight')).toEqual(['Font default', 'Regular', 'SemiBold', 'Bold'])
    pick('Font', /Liberation Sans/)
    expect(picker('Weight').disabled).toBe(true)
    expect(picker('Weight').textContent).toBe('Not a variable font')
  })

  it('lets libraries be narrowed and saves the selection', async () => {
    const user = userEvent.setup()
    mockGetOverlaysConfig.mockResolvedValue({
      config: baseConfig(), has_tmdb_key: true, badged_count: 0,
      library_configs: [{ instance_name: 'plex', libraries: [
        { key: '1', title: 'Movies', type: 'movie', enabled: true },
        { key: '2', title: 'TV', type: 'show', enabled: true },
      ] }],
    })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('button', { name: /Libraries: all \(2\)/ }))
    const grid = () => within(screen.getByRole('region', { name: 'Libraries' }))  // the page-wide picker, not an overlay's
    // "All" on → every library shows ticked.
    const all = screen.getByLabelText('All enabled movie and TV libraries') as HTMLInputElement
    expect(all.checked).toBe(true)
    expect((grid().getByLabelText(/^TV/) as HTMLInputElement).checked).toBe(true)
    expect((grid().getByLabelText(/^Movies/) as HTMLInputElement).checked).toBe(true)
    // Unticking one drops "All" and keeps the other.
    await user.click(grid().getByLabelText(/^TV/))
    expect(all.checked).toBe(false)
    expect((grid().getByLabelText(/^Movies/) as HTMLInputElement).checked).toBe(true)
    expect(screen.getByRole('button', { name: /Libraries: 1 of 2/ })).toBeTruthy()
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig.mock.calls[0][0]).toMatchObject({ all_libraries: false, libraries: ['plex:1'] }))
    // Ticking the last one back turns "All" on again; unticking "All" clears everything.
    await user.click(grid().getByLabelText(/^TV/))
    expect(all.checked).toBe(true)
    await user.click(all)
    expect(screen.getByRole('button', { name: /Libraries: none/ })).toBeTruthy()
    expect((grid().getByLabelText(/^Movies/) as HTMLInputElement).checked).toBe(false)
  })

  it('runs the Plex cleanup tool, and the poster reset tool after a confirmation', async () => {
    const user = userEvent.setup()
    mockGetOverlaysConfig.mockResolvedValue({ config: baseConfig(), has_tmdb_key: true, library_configs: [], badged_count: 0 })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('button', { name: /Clean Up Plex/ }))
    await waitFor(() => expect(mockRunTool).toHaveBeenCalledWith('plex_cleanup', { settings: { kinds: ['poster', 'card'] } }))
    expect(mockShowToast).toHaveBeenCalledWith('Plex Cleanup started (Job ID: 11)', 'success')
    await user.click(screen.getByRole('button', { name: /Reset Posters/ }))
    expect(mockRunTool).toHaveBeenCalledTimes(1)  // needs the confirmation first
    await user.click(screen.getByRole('button', { name: 'Yes, reset them' }))
    await waitFor(() => expect(mockRunTool).toHaveBeenLastCalledWith('plex_reset_posters', { confirm: true, settings: { kinds: ['poster'] } }))
    expect(mockShowToast).toHaveBeenCalledWith('Reset Plex posters started (Job ID: 12)', 'success')
    expect(mockRunTool).not.toHaveBeenCalledWith('jellyfin_reset_posters', expect.anything())  // no Jellyfin server
  })

  it('offers badging items with no Posterflow poster as an opt-in that is saved with the settings', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const box = screen.getByLabelText('Badge items with no Posterflow poster') as HTMLInputElement
    expect(box.checked).toBe(false)  // off unless asked for
    await user.click(box)
    expect(box.checked).toBe(true)
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig.mock.calls[0][0]).toMatchObject({ badge_server_posters: true }))
  })

  it('has the same switch for episode cards, off unless asked for, saved on its own', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const box = screen.getByLabelText('Badge episodes with no Posterflow card') as HTMLInputElement
    expect(box.checked).toBe(false)
    await user.click(box)
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig.mock.calls[0][0]).toMatchObject({ badge_server_cards: true, badge_server_posters: false }))
  })

  it('badges video frames unless switched off, a choice open only while episodes with no card are badged', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const frames = screen.getByLabelText('Badge video frames too') as HTMLInputElement
    expect(frames.checked).toBe(true)
    expect(frames.disabled).toBe(true)  // nothing to choose while the server's cards are left alone
    await user.click(screen.getByLabelText('Badge episodes with no Posterflow card'))
    expect(frames.disabled).toBe(false)
    await user.click(frames)
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig.mock.calls[0][0]).toMatchObject({ badge_server_cards: true, badge_video_frames: false }))
  })

  it('cleans up Plex uploads after badging unless switched off, and saves the choice', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const box = screen.getByLabelText('Clean up Plex uploads after badging') as HTMLInputElement
    expect(box.checked).toBe(true)
    await user.click(box)
    expect(box.checked).toBe(false)
    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig.mock.calls[0][0]).toMatchObject({ prune_plex_uploads: false }))
  })

  it('gives the season toggle its own Seasons card among the second-row settings', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const group = screen.getByRole('group', { name: 'Overlay name and libraries' })
    expect(within(group).queryByLabelText('Season posters too')).toBeNull()
    const card = screen.getByRole('heading', { level: 3, name: 'Seasons' }).closest('.overlay-panel') as HTMLElement
    expect(card.className).toContain('overlay-settings-panel')  // a second-row card
    const box = within(card).getByLabelText('Season posters too') as HTMLInputElement
    expect(screen.getAllByLabelText('Season posters too')).toHaveLength(1)  // nowhere else on the page
    expect(box.checked).toBe(false)
    await user.click(box)
    expect((within(card).getByLabelText('Season posters too') as HTMLInputElement).checked).toBe(true)
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.apply_to_seasons).toBe(true))
  })

  it('relabels a preview state that follows an option, and drops it when the value has no label', async () => {
    const user = userEvent.setup()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, ratingType] })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('tab', { name: /Rating/ }))
    await screen.findByRole('heading', { level: 2, name: 'Rating' })
    expect(stateLabels()).toEqual(['Top (9.2)', 'Low (4.3)', 'Audience sample'])
    pick('Source', 'TMDB score')
    expect(await screen.findByLabelText('TMDB only')).toBeTruthy()  // the option change has landed
    expect(stateLabels()).toEqual(['Top (9.2)', 'Low (4.3)', 'TMDB sample'])
    // Pick it, then switch the option to a value with no label: the entry goes and the pick falls back.
    pickState('TMDB sample')
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].variant).toBe('sample'))
    fireEvent.change(screen.getByLabelText('Hide below'), { target: { value: '1' } })  // any edit keeps the page live
    pick('Source', 'Audience rating (Plex / Jellyfin)')
    await waitFor(() => expect(screen.queryByLabelText('TMDB only')).toBeNull())
    expect(stateLabels()).toEqual(['Top (9.2)', 'Low (4.3)', 'Audience sample'])
  })

  it('lists a preview state for a kind of server only while the overlay covers such a server', async () => {
    const user = userEvent.setup()
    const logo = (kind: string, name: string) => ({ key: `fallback:${kind}`, label: `No service (${name})`, option: 'fallback', labels: { server: `No service (${name})` }, server: kind })
    const streamingType = {
      ...statusType, key: 'streaming', label: 'Streaming',
      schema: [{ kind: 'select', key: 'fallback', label: 'On no service', section: 'Availability', options: [{ value: 'server', label: 'The media server\u2019s logo' }, { value: 'plex', label: 'The Plex logo' }] }],
      variants: [
        { key: 'netflix', label: 'Netflix' },
        { key: 'fallback', label: 'No service', option: 'fallback', labels: { plex: 'No service (Plex)' } },
        logo('plex', 'Plex'), logo('jellyfin', 'Jellyfin'), logo('tofa', 'Tofa'),
      ],
      default_options: { fallback: 'server' },
    }
    const cfg = baseConfig()
    cfg.types.streaming = { enabled: false, overlays: [{ name: 'Streaming', enabled: true, all_libraries: true, libraries: [], borders: [], canvas: 'poster', placement: { ...placement }, options: { fallback: 'server' } }] }
    const libraryConfigs = [
      { instance_name: 'main', libraries: [{ key: '1', title: 'Movies', type: 'movie', enabled: true }] },
      { instance_name: 'second', libraries: [{ key: 'm1', title: 'Films', type: 'movie', enabled: true }] },
    ]
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, streamingType] })
    mockGetOverlaysConfig.mockResolvedValue({ config: cfg, has_tmdb_key: true, library_configs: libraryConfigs, badged_count: 0, server_types: { main: 'plex', second: 'tofa' } })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('tab', { name: /Streaming/ }))
    await screen.findByRole('heading', { level: 2, name: 'Streaming' })
    // The server's own logo: one state per kind of server that has a library, none for Jellyfin.
    expect(stateLabels()).toEqual(['Netflix', 'No service (Plex)', 'No service (Tofa)'])
    pick('On no service', 'The Plex logo')
    await waitFor(() => expect(picker('On no service').textContent).toBe('The Plex logo'))
    expect(stateLabels()).toEqual(['Netflix', 'No service (Plex)'])
  })

  it('shows a field only while the option it depends on holds the right value', async () => {
    const user = userEvent.setup()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, ratingType] })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('tab', { name: /Rating/ }))
    await screen.findByRole('heading', { level: 2, name: 'Rating' })
    expect(screen.queryByLabelText('TMDB only')).toBeNull()  // the source is not TMDB yet
    pick('Source', 'TMDB score')
    expect(await screen.findByLabelText('TMDB only')).toBeTruthy()
    pick('Source', 'Audience rating (Plex / Jellyfin)')
    await waitFor(() => expect(screen.queryByLabelText('TMDB only')).toBeNull())
  })

  it('greys out the position and backdrop cards while the type says another overlay places the badge', async () => {
    const user = userEvent.setup()
    const note = 'Same line as Resolution is on. The Resolution overlay sets the position and backdrop of this badge.'
    const audioType = {
      key: 'audio', label: 'Audio', description: 'The audio codec', order: 60, targets: ['movie', 'show', 'season'], needs: [], hidden_placement: ['text'],
      placement_lock: { when: { badge_style: ['lettering'], same_line: true }, note },
      schema: [
        { kind: 'select', key: 'badge_style', label: 'Style', section: 'Badge', options: [{ value: 'compact', label: 'Compact' }, { value: 'lettering', label: 'Lettering' }] },
        { kind: 'toggle', key: 'same_line', label: 'Same line as Resolution', section: 'Badge', show_when: { badge_style: ['lettering'] } },
      ],
      variants: [{ key: 'dtsx', label: 'DTS:X' }],
      default_placement: placement,
      default_options: { badge_style: 'compact', same_line: false },
    }
    const config = baseConfig()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, audioType] })
    mockGetOverlaysConfig.mockResolvedValue({
      config: { ...config, types: { ...config.types, audio: { enabled: true, overlays: [{ name: 'Audio', enabled: true, all_libraries: true, libraries: [], borders: [], placement: { ...placement }, options: { badge_style: 'lettering', same_line: false } }] } } },
      has_tmdb_key: true, library_configs: [], badged_count: 0,
    })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    await user.click(screen.getByRole('tab', { name: /Audio/ }))
    await screen.findByRole('heading', { level: 2, name: 'Audio' })
    const offset = () => screen.getByLabelText('Horizontal offset') as HTMLInputElement
    const backdrop = () => screen.getByLabelText(/^Backdrop o(n|ff)$/) as HTMLInputElement
    expect(offset().disabled).toBe(false)
    expect(screen.queryByText(note)).toBeNull()
    await user.click(screen.getByLabelText('Same line as Resolution'))
    await waitFor(() => expect(offset().disabled).toBe(true))
    expect(backdrop().disabled).toBe(true)
    expect(screen.getByText(note)).toBeTruthy()
    await user.click(screen.getByLabelText('Same line as Resolution'))  // off again: the cards come back
    await waitFor(() => expect(offset().disabled).toBe(false))
    expect(backdrop().disabled).toBe(false)
    expect(screen.queryByText(note)).toBeNull()
  })

  it('shows the Text card only while the type\u2019s options call for text, with the Style picker staying at the top of the middle card', async () => {
    const user = userEvent.setup()
    const scenesType = {
      key: 'mediastinger', label: 'Credits Scenes', description: 'A scene during or after the credits', order: 70, targets: ['movie'], needs: [],
      hidden_placement: [],
      hidden_placement_when: { text: { badge_style: ['icon'] } },
      schema: [
        { kind: 'select', key: 'badge_style', label: 'Style', section: 'Badge', in_text_card: true, options: [{ value: 'icon', label: 'S icon' }, { value: 'text', label: 'Text' }] },
        { kind: 'number', key: 'badge_scale', label: 'Badge size (%)', section: 'Badge', min: 10, max: 400, show_when: { badge_style: ['icon'] } },
      ],
      variants: [{ key: 'post', label: 'Post credits' }],
      default_placement: placement,
      default_options: { badge_style: 'icon', badge_scale: 100 },
    }
    const config = baseConfig()
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, scenesType] })
    mockGetOverlaysConfig.mockResolvedValue({
      config: { ...config, types: { ...config.types, mediastinger: { enabled: true, overlays: [{ name: 'Credits Scenes', enabled: true, all_libraries: true, libraries: [], borders: [], placement: { ...placement }, options: { badge_style: 'icon', badge_scale: 100 } }] } } },
      has_tmdb_key: true, library_configs: [], badged_count: 0,
    })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    expect(document.querySelector('.overlay-panel-lead')).toBeNull()  // a type with no field of its own in the Text card has no top row for one
    await user.click(screen.getByRole('tab', { name: /Credits Scenes/ }))
    await screen.findByRole('heading', { level: 2, name: 'Credits Scenes' })
    // The Backdrop card has a Style picker too: this is the type's own, wherever it is drawn.
    const style = () => document.getElementById('ov-mediastinger-badge_style') as HTMLButtonElement
    const cardOf = (el: HTMLElement) => el.closest('.overlay-panel') as HTMLElement
    const pickStyle = (label: string) => {
      fireEvent.click(style())
      fireEvent.click(within(document.getElementById(style().getAttribute('aria-controls') ?? '') as HTMLElement).getByRole('option', { name: label }))
    }
    const firstField = (card: HTMLElement) => (card.querySelector('.overlay-panel-grid') as HTMLElement).firstElementChild as HTMLElement
    // An image style: no Text card; the Style picker leads the type's Badge card in the first row.
    expect(screen.queryByRole('heading', { level: 3, name: 'Text' })).toBeNull()
    expect(cardOf(style()).querySelector('h3')?.textContent).toBe('Badge')
    expect(cardOf(style()).classList.contains('overlay-settings-panel')).toBe(false)
    expect(firstField(cardOf(style())).contains(style())).toBe(true)
    expect(screen.getByLabelText('Badge size (%)')).toBeTruthy()

    pickStyle('Text')
    await waitFor(() => expect(screen.getByRole('heading', { level: 3, name: 'Text' })).toBeTruthy())
    // The Text card took the Badge card's place, and the Style picker leads it: it did not go down a row.
    expect(cardOf(style()).querySelector('h3')?.textContent).toBe('Text')
    expect(firstField(cardOf(style())).contains(style())).toBe(true)
    expect(style().dataset.value).toBe('text')
    // It has the top row to itself, so Font and Weight keep their places side by side under it.
    const cells = Array.from((cardOf(style()).querySelector('.overlay-panel-grid') as HTMLElement).children) as HTMLElement[]
    expect(cells[0].className).toBe('overlay-panel-lead')
    expect(cells[0].children).toHaveLength(1)
    expect(cells[1].contains(document.getElementById('pl-font'))).toBe(true)
    expect(cells[2].contains(document.getElementById('pl-font_weight'))).toBe(true)
    expect(document.getElementById('pl-font')).toBeTruthy()
    expect(document.getElementById('pl-stroke_width')).toBeTruthy()  // the letter outline closes the card, as on every type that draws text
    expect(screen.queryByRole('heading', { level: 3, name: 'Badge' })).toBeNull()  // nothing left for a card of its own
    expect(document.querySelectorAll('.overlay-settings-panel')).toHaveLength(0)

    pickStyle('S icon')
    await waitFor(() => expect(screen.queryByRole('heading', { level: 3, name: 'Text' })).toBeNull())
    expect(cardOf(style()).querySelector('h3')?.textContent).toBe('Badge')
    expect(firstField(cardOf(style())).contains(style())).toBe(true)
  })

  it('offers an overlay only the libraries of the kind its type badges', async () => {
    const user = userEvent.setup()
    const libraryConfigs = [{ instance_name: 'srv', libraries: [
      { key: '1', title: 'Movies', type: 'movie', enabled: true },
      { key: '2', title: 'TV Shows', type: 'show', enabled: true },
    ] }]
    const editionType = { ...statusType, key: 'edition', label: 'Edition', targets: ['movie'] }
    const showsOnly = { ...ratingType, key: 'shows', label: 'Shows Only', targets: ['show', 'season'] }
    mockGetOverlayTypes.mockResolvedValue({ types: [statusType, editionType, showsOnly] })
    const cfg = baseConfig()
    cfg.types.edition = JSON.parse(JSON.stringify(cfg.types.status))
    cfg.types.shows = JSON.parse(JSON.stringify(cfg.types.rating))
    mockGetOverlaysConfig.mockResolvedValue({ config: cfg, has_tmdb_key: true, library_configs: libraryConfigs, badged_count: 0 })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const panel = () => screen.getByRole('group', { name: 'Overlay name and libraries' })
    // Airing Status badges movies, shows and seasons: both libraries.
    expect(within(panel()).getByLabelText(/Movies/)).toBeTruthy()
    expect(within(panel()).getByLabelText(/TV Shows/)).toBeTruthy()
    // A movies-only type lists the movie library alone; a shows-only one the TV library alone.
    await user.click(screen.getByRole('tab', { name: /Edition/ }))
    expect(within(panel()).getByLabelText(/Movies/)).toBeTruthy()
    expect(within(panel()).queryByLabelText(/TV Shows/)).toBeNull()
    await user.click(screen.getByRole('tab', { name: /Shows Only/ }))
    expect(within(panel()).queryByLabelText(/Movies/)).toBeNull()
    expect(within(panel()).getByLabelText(/TV Shows/)).toBeTruthy()
  })

  it('adds named overlays per type, each for all libraries or a picked set', async () => {
    const user = userEvent.setup()
    const libraryConfigs = [{ instance_name: 'srv', libraries: [
      { key: '1', title: 'Movies', type: 'movie', enabled: true },
      { key: '2', title: 'TV Shows', type: 'show', enabled: true },
    ] }]
    mockGetOverlaysConfig.mockResolvedValue({ config: baseConfig(), has_tmdb_key: true, library_configs: libraryConfigs, badged_count: 0 })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const panel = () => screen.getByRole('group', { name: 'Overlay name and libraries' })
    const overlayTabs = () => within(screen.getByRole('tablist', { name: 'Airing Status overlays' }))
    expect(overlayTabs().getByRole('tab', { name: 'Airing Status', selected: true })).toBeTruthy()  // the config's one overlay
    expect((within(panel()).getByLabelText('All libraries') as HTMLInputElement).checked).toBe(true)
    // The libraries stay in view while All is on: shown as covered, not pickable.
    expect((within(panel()).getByLabelText(/Movies/) as HTMLInputElement).disabled).toBe(true)
    expect((within(panel()).getByLabelText(/Movies/) as HTMLInputElement).checked).toBe(true)

    await user.click(screen.getByRole('button', { name: /Add Overlay/ }))
    expect(overlayTabs().getByRole('tab', { name: 'Airing Status 2', selected: true })).toBeTruthy()
    await user.clear(within(panel()).getByLabelText('Name'))
    await user.type(within(panel()).getByLabelText('Name'), 'TV only')
    expect(overlayTabs().getByRole('tab', { name: 'TV only' })).toBeTruthy()
    await user.click(within(panel()).getByLabelText('All libraries'))
    await user.click(within(panel()).getByLabelText(/TV Shows/))
    // Edits on this tab change this overlay only.
    fireEvent.change(screen.getByLabelText('New for (days)'), { target: { value: '7' } })
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options.new_days).toBe(7))
    await user.click(overlayTabs().getByRole('tab', { name: 'Airing Status' }))
    expect((screen.getByLabelText('New for (days)') as HTMLInputElement).value).toBe('30')
    // A library one overlay names is not offered to another.
    await user.click(screen.getByRole('button', { name: /Add Overlay/ }))
    await user.click(within(panel()).getByLabelText('All libraries'))
    expect((within(panel()).getByLabelText(/TV Shows/) as HTMLInputElement).disabled).toBe(true)
    await user.click(screen.getByRole('button', { name: 'Remove Overlay' }))
    expect(overlayTabs().queryByRole('tab', { name: 'Airing Status 3' })).toBeNull()
    // Each overlay has its own switch; off keeps it (and its library claims) but applies nothing.
    await user.click(screen.getByLabelText('TV only on'))
    expect(screen.getByLabelText('TV only off')).toBeTruthy()
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].enabled).toBe(false))  // the preview drops it
    expect(await screen.findByText(/Switched off/)).toBeTruthy()

    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
    const saved = mockSaveOverlaysConfig.mock.calls[0][0]
    expect(saved.types.status.overlays).toHaveLength(2)
    expect(saved.types.status.overlays[1]).toMatchObject({ name: 'TV only', enabled: false, all_libraries: false, libraries: ['srv:2'] })
    expect(saved.types.status.overlays[0].enabled).toBe(true)
    expect(saved.types.status.overlays[1].options.new_days).toBe(7)
    expect(saved.types.status.overlays[0].options.new_days).toBe(30)
  })

  it('links an overlay to holidays and border rules of the Border Replacer', async () => {
    const user = userEvent.setup()
    localStorage.removeItem('posterflow.overlays.previewBase')
    const libraryConfigs = [{ instance_name: 'srv', libraries: [{ key: '2', title: 'TV Shows', type: 'show', enabled: true }] }]
    const borders = [
      { key: 'holiday:Winter', kind: 'holiday', name: 'Winter', detail: '12/01 to 12/31' },
      { key: 'rule:Classics', kind: 'rule', name: 'Classics', detail: 'label Old' },
    ]
    const cfg = baseConfig()
    const normal = { ...cfg.types.status.overlays[0], all_libraries: false, libraries: ['srv:2'] }
    cfg.types.status = { enabled: true, overlays: [normal, { ...normal, name: 'Old link', all_libraries: true, libraries: [], borders: ['holiday:Summer'] }] }
    mockGetOverlaysConfig.mockResolvedValue({ config: { ...cfg, enabled: true }, has_tmdb_key: true, library_configs: libraryConfigs, badged_count: 0, borders })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const panel = () => screen.getByRole('group', { name: 'Overlay name and libraries' })
    const overlayTabs = () => within(screen.getByRole('tablist', { name: 'Airing Status overlays' }))
    const box = (name: RegExp | string) => within(panel()).getByLabelText(name) as HTMLInputElement
    // The normal overlay has no link: it is previewed on the saved border settings as they are.
    expect(box(/Winter/).checked).toBe(false)
    expect(within(panel()).getByText(/Tick a holiday or border rule/)).toBeTruthy()
    await waitFor(() => expect(mockFetchOverlayPreview).toHaveBeenCalled())
    expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].border).toBeUndefined()

    await user.click(screen.getByRole('button', { name: /Add Overlay/ }))
    await user.click(box(/Winter/))
    await user.click(box(/Classics/))
    expect(within(panel()).getByText(/in place of your normal Airing Status overlay/)).toBeTruthy()
    expect(overlayTabs().getByLabelText('Airing Status 3: linked to Winter, Classics')).toBeTruthy()
    // The preview puts the sample poster in the first linked border.
    await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].border).toBe('holiday:Winter'))
    expect(screen.getByLabelText('Use my border settings: Winter')).toBeTruthy()
    // A linked overlay may name a library the normal overlay names.
    await user.click(box('All libraries'))
    expect(box(/TV Shows/).disabled).toBe(false)
    await user.click(box(/TV Shows/))
    expect(box(/TV Shows/).checked).toBe(true)
    // Without its links it is a normal overlay again: the library stays with the one that named it first.
    await user.click(box(/Winter/))
    await user.click(box(/Classics/))
    expect(box(/TV Shows/).checked).toBe(false)
    expect(box(/TV Shows/).disabled).toBe(true)
    await user.click(box(/Classics/))
    await user.click(box(/TV Shows/))

    // A link to a holiday that is gone from the Border Replacer is shown, and can be dropped.
    await user.click(overlayTabs().getByRole('tab', { name: 'Old link' }))
    expect(within(panel()).getByText('Removed')).toBeTruthy()
    await user.click(box(/Summer/))
    expect(within(panel()).queryByLabelText(/Summer/)).toBeNull()

    await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
    await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
    const saved = mockSaveOverlaysConfig.mock.calls[0][0].types.status.overlays
    expect(saved.map((o: { borders: string[] }) => o.borders)).toEqual([[], [], ['rule:Classics']])
    expect(saved[2]).toMatchObject({ all_libraries: false, libraries: ['srv:2'] })
  })

  it('shows an empty state for a type without overlays', async () => {
    const user = userEvent.setup()
    const cfg = baseConfig()
    cfg.types.status.overlays = []
    mockGetOverlaysConfig.mockResolvedValue({ config: cfg, has_tmdb_key: true, library_configs: [], badged_count: 0 })
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
    const overlayTabs = () => within(screen.getByRole('tablist', { name: 'Airing Status overlays' }))
    expect(screen.getByText(/No Airing Status overlays yet/)).toBeTruthy()
    expect(screen.queryByRole('slider', { name: /Badge position/ })).toBeNull()
    await user.click(screen.getByRole('button', { name: /Add Overlay/ }))
    expect(overlayTabs().getByRole('tab', { name: 'Airing Status', selected: true })).toBeTruthy()
    expect(await screen.findByRole('slider', { name: /Badge position/ })).toBeTruthy()
  })

  describe('card overlays', () => {
    const libraryConfigs = [{ instance_name: 'srv', libraries: [
      { key: '1', title: 'Movies', type: 'movie', enabled: true },
      { key: '2', title: 'TV Shows', type: 'show', enabled: true },
    ] }]
    // A type that badges posters and episode cards: a card overlay has its own fields and starting placement.
    const cardRating = {
      ...ratingType,
      targets: ['movie', 'show', 'season', 'episode'],
      canvases: ['poster', 'card'],
      schema: [...ratingType.schema, { kind: 'toggle', key: 'apply_to_seasons', label: 'Season posters too', section: 'Seasons' }],
      card_schema: [
        { kind: 'select', key: 'source', label: 'Source', section: 'Source', options: [{ value: 'server_audience', label: 'Audience rating (Plex / Jellyfin)' }] },
        { kind: 'number', key: 'hide_below', label: 'Hide below', min: 0, max: 10, step: 0.1, section: 'Number' },
      ],
      card_placement: { ...ratingType.default_placement, horizontal_align: 'left', horizontal_offset: 35, vertical_offset: 35 },
    }
    const episodeInfo = {
      ...statusType, key: 'episode_info', label: 'Episode Info', targets: ['episode'], canvases: ['card'], needs: [],
      schema: [],
      card_schema: [
        { kind: 'select', key: 'number', label: 'Format', section: 'Episode number', show_when: { custom: 'false' }, options: [{ value: 's00e00', label: 'S02E05' }, { value: 'none', label: 'No number' }] },
        { kind: 'text', key: 'text', label: 'Wording', section: 'Episode number', show_when: { custom: 'true' } },
        { kind: 'toggle', key: 'custom', label: 'Custom wording', section: 'Episode number' },
        { kind: 'toggle', key: 'capitals', label: 'All capitals', section: 'Episode number', in_text_card: 'cell' },
        { kind: 'select', key: 'name', label: 'Position', section: 'Episode name', disabled_when: { custom: 'true' }, disabled_help: 'Custom wording is on',
          options: [{ value: 'off', label: 'Not shown' }, { value: 'after', label: 'After the number' }, { value: 'below', label: 'Below the number' }] },
        { kind: 'select', key: 'separator', label: 'Between them', section: 'Episode name', disabled_when: { custom: 'true' }, show_when: { name: ['after', 'before'], number: ['s00e00'] }, options: [{ value: 'dot', label: 'Dot ( · )' }] },
        { kind: 'number', key: 'name_gap', label: 'Spacing', section: 'Episode name', min: -100, max: 300, disabled_when: { custom: 'true' }, show_when: { name: ['after', 'before', 'below'] } },
        { kind: 'pair', key: 'name_length', label: 'Long names', section: 'Episode name', compact: true, show_when: { name: ['after', 'before', 'below'] }, pair: [
          { kind: 'number', key: 'name_split', label: 'Split at', min: 0, max: 120, disabled_when: { custom: 'true' } },
          { kind: 'number', key: 'name_limit', label: 'Cut at', min: 0, max: 120, disabled_when: { custom: 'true' } },
        ] },
        { kind: 'toggle', key: 'specials', label: 'Specials too', section: 'Specials' },
      ],
      card_placement: { ...placement, horizontal_align: 'right', vertical_align: 'bottom' },
      variants: [{ key: 'episode', label: 'An episode' }],
      default_options: { number: 's00e00', name: 'off', separator: 'dot', name_gap: 0, name_split: 30, name_limit: 0, capitals: false, specials: true, custom: false, text: 'S<<season_number0>>E<<episode_number0>>' },
    }
    const cardConfig = () => {
      const cfg = baseConfig()
      cfg.types.rating.overlays[0] = { ...cfg.types.rating.overlays[0], all_libraries: false, libraries: ['srv:2'] }
      return { ...cfg, types: { ...cfg.types, episode_info: { enabled: false, overlays: [] } } }
    }
    const openRating = async (user: ReturnType<typeof userEvent.setup>) => {
      mockGetOverlayTypes.mockResolvedValue({ types: [statusType, cardRating, episodeInfo] })
      mockGetOverlaysConfig.mockResolvedValue({ config: cardConfig(), has_tmdb_key: true, library_configs: libraryConfigs, badged_count: 0 })
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
      await user.click(screen.getByRole('tab', { name: /Rating/ }))
    }
    const panel = () => screen.getByRole('group', { name: 'Overlay name and libraries' })

    it('adds a card overlay with its own fields, placement and TV libraries', async () => {
      const user = userEvent.setup()
      await openRating(user)
      // The poster overlay: the poster's fields, both kinds of library, a border link.
      expect(screen.getByLabelText('Season posters too')).toBeTruthy()
      expect(within(panel()).getByLabelText(/Movies/)).toBeTruthy()
      expect(within(panel()).getByText('Border Link')).toBeTruthy()
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({ type: 'rating', canvas: 'poster' }))

      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))
      const overlayTabs = within(screen.getByRole('tablist', { name: 'Rating overlays' }))
      expect(overlayTabs.getByRole('tab', { name: 'Rating Cards', selected: true })).toBeTruthy()
      expect(overlayTabs.getByLabelText('Rating Cards: badges episode cards')).toBeTruthy()
      // A card overlay: the card's fields, TV libraries only, nothing to link a border to.
      expect(screen.queryByLabelText('Season posters too')).toBeNull()
      expect(screen.getByLabelText('Hide below')).toBeTruthy()
      expect(within(panel()).queryByLabelText(/Movies/)).toBeNull()
      expect(within(panel()).queryByText('Border Link')).toBeNull()
      expect(within(panel()).getByText(/Badges the episode cards of every selected TV library/)).toBeTruthy()
      // It is previewed on the sample card, from the type's card placement, with no poster overlay drawn under it.
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({ type: 'rating', canvas: 'card', base: 'plain', others: [] }))
      expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.horizontal_align).toBe('left')
      expect(screen.getByText('Sample episode card')).toBeTruthy()
      expect(screen.queryByLabelText(/Use my border settings/)).toBeNull()
      expect(screen.getByText('Offsets are pixels on a 1920×1080 card.')).toBeTruthy()
      // The TV library the poster overlay names is still free for a card overlay.
      await user.click(within(panel()).getByLabelText('All libraries'))
      const tv = within(panel()).getByLabelText(/TV Shows/) as HTMLInputElement
      expect(tv.disabled).toBe(false)
      await user.click(tv)

      await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
      await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
      const [poster, card] = mockSaveOverlaysConfig.mock.calls[0][0].types.rating.overlays
      expect(poster.canvas).toBe('poster')
      expect(card).toMatchObject({ name: 'Rating Cards', canvas: 'card', all_libraries: false, libraries: ['srv:2'], borders: [] })
    })

    it('drags a card badge in the card\u2019s own space', async () => {
      const user = userEvent.setup()
      await openRating(user)
      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))
      mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 35, y: 965, w: 200, h: 80 }, text: '8.4' })
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].canvas).toBe('card'))
      const handle = await screen.findByRole('slider', { name: /Badge position/ })
      fireEvent.load(screen.getByAltText(/Overlay preview/))
      // A 500px wide image is 500/1920 of the card: 250px across is 960 reference px.
      fireEvent.pointerDown(handle, { clientX: 0, clientY: 0, pointerId: 1, altKey: true })
      fireEvent.pointerMove(handle, { clientX: 250, clientY: 0, pointerId: 1, altKey: true })
      fireEvent.pointerUp(handle, { clientX: 250, clientY: 0, pointerId: 1, altKey: true })
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement.horizontal_offset).toBe(995))  // left aligned: 35 + 960
    })

    it('shows where Jellyfin\u2019s episode list cuts a card, on a card overlay that reaches a Jellyfin library', async () => {
      const user = userEvent.setup()
      const both = [...libraryConfigs, { instance_name: 'jelly', libraries: [{ key: 'tv', title: 'Jelly TV', type: 'show', enabled: true }] }]
      mockGetOverlayTypes.mockResolvedValue({ types: [statusType, cardRating, episodeInfo] })
      mockGetOverlaysConfig.mockResolvedValue({ config: cardConfig(), has_tmdb_key: true, library_configs: both, badged_count: 0, server_types: { srv: 'plex', jelly: 'jellyfin' } })
      mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 35, y: 35, w: 300, h: 100 }, text: '8.4' })
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
      await user.click(screen.getByRole('tab', { name: /Rating/ }))
      const lines = () => document.querySelectorAll('.overlay-crop-line')
      // A poster overlay: a poster is not cropped.
      expect(screen.queryByText(/Jellyfin\u2019s episode list shows only the middle of a card/)).toBeNull()
      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))
      expect(await screen.findByText(/Jellyfin\u2019s episode list shows only the middle of a card/)).toBeTruthy()
      await screen.findByRole('slider', { name: /Badge position/ })
      fireEvent.load(screen.getByAltText(/Overlay preview/))
      // 500px wide for 1920: the dashed pair at 150 px from each side, the dotted pair at 218.
      await waitFor(() => expect(lines()).toHaveLength(4))
      const at = Array.from(lines()).map((el) => Math.round(parseFloat((el as HTMLElement).style.left) * 1920 / 500))
      expect(at).toEqual([150, 1770, 218, 1702])
      expect(Array.from(lines()).map((el) => el.classList.contains('faint'))).toEqual([false, false, true, true])

      // Dragged to about there, the badge snaps just inside the dashed line: left aligned, 150 + the usual margin.
      const handle = screen.getByRole('slider', { name: /Badge position/ })
      fireEvent.pointerDown(handle, { clientX: 0, clientY: 0, pointerId: 1 })
      fireEvent.pointerMove(handle, { clientX: 40, clientY: 0, pointerId: 1 })   // 40px is 154 reference px: x 35 to 189, by the anchor at 185
      fireEvent.pointerUp(handle, { clientX: 40, clientY: 0, pointerId: 1 })
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].placement).toMatchObject({ horizontal_align: 'left', horizontal_offset: 185 }))

      // Named for the Plex library alone, it reaches no Jellyfin card: no lines, no note.
      await user.click(within(panel()).getByLabelText('All libraries'))
      await user.click(within(panel()).getByLabelText(/TV Shows/))
      await waitFor(() => expect(lines()).toHaveLength(0))
      expect(screen.queryByText(/Jellyfin\u2019s episode list/)).toBeNull()
      await user.click(within(panel()).getByLabelText(/Jelly TV/))
      await waitFor(() => expect(lines()).toHaveLength(4))
    })

    it('lets a card overlay that reaches Jellyfin say its badges stay where they were put', async () => {
      const user = userEvent.setup()
      const both = [...libraryConfigs, { instance_name: 'jelly', libraries: [{ key: 'tv', title: 'Jelly TV', type: 'show', enabled: true }] }]
      mockGetOverlayTypes.mockResolvedValue({ types: [statusType, cardRating, episodeInfo] })
      mockGetOverlaysConfig.mockResolvedValue({ config: cardConfig(), has_tmdb_key: true, library_configs: both, badged_count: 0, server_types: { srv: 'plex', jelly: 'jellyfin' } })
      mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 35, y: 35, w: 300, h: 100 }, text: '8.4' })
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
      await user.click(screen.getByRole('tab', { name: /Rating/ }))
      const box = () => screen.queryByLabelText('Move badges inside the dotted lines on Jellyfin') as HTMLInputElement | null
      // A poster overlay has no such box: a poster is not cropped.
      expect(box()).toBeNull()
      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))
      // A new card overlay is moved in, as before: the box starts ticked and the note says what that does.
      await screen.findByText(/Jellyfin\u2019s episode list shows only the middle of a card/)
      expect(box()?.checked).toBe(true)
      expect(screen.getByText(/Posterflow moves this overlay\u2019s badges in so they stay 35 px inside the dotted lines/)).toBeTruthy()
      await user.click(box()!)
      expect(box()?.checked).toBe(false)
      expect(screen.getByText(/this overlay\u2019s badges stay where you put them on Jellyfin too/)).toBeTruthy()
      expect(screen.queryByText(/Posterflow moves this overlay\u2019s badges in/)).toBeNull()

      await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
      await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
      const [poster, card] = mockSaveOverlaysConfig.mock.calls[0][0].types.rating.overlays
      expect(card).toMatchObject({ canvas: 'card', keep_in_crop: false })
      expect(poster).not.toHaveProperty('keep_in_crop')

      // Named for the Plex library alone, it reaches no Jellyfin card: the box goes with the note.
      await user.click(within(panel()).getByLabelText('All libraries'))
      await user.click(within(panel()).getByLabelText(/TV Shows/))
      await waitFor(() => expect(box()).toBeNull())
    })

    it('offers only card overlays on a type that badges cards alone', async () => {
      const user = userEvent.setup()
      await openRating(user)
      await user.click(screen.getByRole('tab', { name: /Episode Info/ }))
      expect(screen.queryByRole('button', { name: /Add Overlay/ })).toBeNull()
      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))
      const overlayTabs = within(screen.getByRole('tablist', { name: 'Episode Info overlays' }))
      expect(overlayTabs.getByRole('tab', { name: 'Episode Info', selected: true })).toBeTruthy()   // no "Cards" in the name: it badges nothing else
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0]).toMatchObject({ type: 'episode_info', canvas: 'card' }))
    })

    it('sets an episode badge up from choices, with the wording box only when asked for', async () => {
      const user = userEvent.setup()
      await openRating(user)
      await user.click(screen.getByRole('tab', { name: /Episode Info/ }))
      await user.click(screen.getByRole('button', { name: /Add Card Overlay/ }))

      // Three boxes: the number, the name, the specials.
      const box = (title: string) => screen.getByRole('heading', { level: 3, name: title }).closest('.overlay-panel') as HTMLElement
      expect(within(box('Episode number')).getByLabelText('Format', { selector: 'button' })).toBeTruthy()
      expect(within(box('Episode name')).getByLabelText('Position', { selector: 'button' })).toBeTruthy()
      expect(within(box('Specials')).getByRole('checkbox', { name: 'Specials too' })).toBeTruthy()
      // All capitals is text styling: it sits in the Text box, right after the text color, and is not in the number's box.
      expect(within(box('Text')).getByRole('checkbox', { name: 'All capitals' })).toBeTruthy()
      expect(box('Text').querySelector('.overlay-panel-lead')).toBeNull()
      expect(document.getElementById('pl-font_color')?.closest('.field-group')?.nextElementSibling?.contains(screen.getByRole('checkbox', { name: 'All capitals' }))).toBe(true)
      expect(within(box('Episode number')).queryByRole('checkbox', { name: 'All capitals' })).toBeNull()
      await user.click(screen.getByRole('checkbox', { name: 'All capitals' }))
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options).toMatchObject({ capitals: true }))

      // The number is picked, not typed: no wording box, and no separator while there is no name.
      expect(pickerOptions('Format')).toEqual(['S02E05', 'No number'])
      expect(screen.queryByLabelText('Wording')).toBeNull()
      expect(screen.queryByLabelText('Between them')).toBeNull()

      pick('Position', 'After the number')
      expect(picker('Between them')).toBeTruthy()
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options).toMatchObject({ number: 's00e00', name: 'after' }))
      pick('Position', 'Below the number')
      expect(screen.queryByLabelText('Between them')).toBeNull()                    // a name on its own line has nothing to stand between
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options).toMatchObject({ name: 'below' }))

      // The spacing takes a negative number, and an emptied field goes back to 0, not to its lowest value.
      const spacing = screen.getByLabelText('Spacing') as HTMLInputElement
      await user.clear(spacing)
      await user.type(spacing, '-15')
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options).toMatchObject({ name_gap: -15 }))
      await user.clear(spacing)
      await user.tab()
      expect(spacing.value).toBe('0')

      // Where a long name splits and where it is cut: two small numbers in one cell.
      const splitAt = screen.getByLabelText('Split at') as HTMLInputElement
      const cutAt = screen.getByLabelText('Cut at') as HTMLInputElement
      expect(splitAt.value).toBe('30')
      expect(cutAt.value).toBe('0')
      expect(splitAt.closest('.overlay-field-pair.compact')).toBe(cutAt.closest('.overlay-field-pair.compact'))
      expect(splitAt.closest('.overlay-field-pair.compact')).not.toBeNull()
      await user.clear(splitAt)
      await user.type(splitAt, '12')
      await waitFor(() => expect(mockFetchOverlayPreview.mock.calls.at(-1)?.[0].options).toMatchObject({ name_split: 12 }))

      // Custom wording swaps the format for the box; the name's settings stay, grayed out.
      await user.click(screen.getByRole('checkbox', { name: 'Custom wording' }))
      expect((screen.getByLabelText('Wording') as HTMLInputElement).value).toBe('S<<season_number0>>E<<episode_number0>>')
      expect(screen.queryByLabelText('Format')).toBeNull()
      expect(picker('Position').disabled).toBe(true)
      expect((screen.getByLabelText('Split at') as HTMLInputElement).disabled).toBe(true)
    })
  })

  it('warns when a TMDB-backed overlay is enabled without a key', async () => {
    mockGetOverlaysConfig.mockResolvedValue({ config: { ...baseConfig(), enabled: true, types: { status: { ...baseConfig().types.status, enabled: true } } }, has_tmdb_key: false, library_configs: [], badged_count: 0 })
    renderPage()
    expect(await screen.findByText(/Add a TMDB API key/)).toBeTruthy()
  })

  describe('custom overlays', () => {
    const customType = {
      key: 'custom',
      label: 'Custom',
      description: 'Your own text or images on the posters that match your conditions.',
      order: 90,
      targets: ['movie', 'show', 'season'],
      needs: [],
      hidden_placement: [],
      hidden_placement_when: { text: { badge: 'image' } },
      multi: true,
      group_options: { group: 'group', weight: 'weight' },
      schema: [
        { kind: 'select', key: 'badge', label: 'Badge', section: 'Badge', in_text_card: true, options: [{ value: 'text', label: 'Text' }, { value: 'image', label: 'Image' }] },
        { kind: 'number', key: 'image_width', label: 'Image width', section: 'Badge', min: 10, max: 1000, show_when: { badge: 'image' } },
        { kind: 'toggles', key: 'posters', label: 'Posters', section: 'Applies to', toggles: [{ key: 'movies', label: 'Movies' }, { key: 'shows', label: 'Shows' }] },
        { kind: 'pair', key: 'group_weight', label: 'Group and weight', section: 'Applies to', pair: [
          { kind: 'text', key: 'group', label: 'Group' },
          { kind: 'number', key: 'weight', label: 'Weight', min: 0, max: 9999, disabled_when: { group: '' }, disabled_help: 'Set a group first' },
        ] },
        { kind: 'toggle', key: 'apply_to_seasons', label: 'Season posters too', section: 'Seasons' },
        {
          kind: 'badges', key: 'badges', label: 'Badges', kind_option: 'badge', max: 30,
          modes: [{ value: 'all', label: 'All of them' }, { value: 'any', label: 'Any of them' }],
          fields: [
            { key: 'label', label: 'Label or tag', group: 'Media server', kind: 'tag', ops: [{ value: 'is', label: 'is' }, { value: 'is_not', label: 'is not' }], options: [] },
            { key: 'released', label: 'Released', group: 'Item', kind: 'days', ops: [{ value: 'within', label: 'in the last' }, { value: 'older', label: 'more than' }], options: [] },
            { key: 'tmdb_genre', label: 'TMDB genre', group: 'TMDB', kind: 'tag', ops: [{ value: 'is', label: 'is' }, { value: 'is_not', label: 'is not' }], options: [], needs: ['tmdb', 'details'] },
          ],
        },
      ],
      variants: [{ key: '00000001', label: 'Badge 1' }],
      default_placement: { ...placement, vertical_align: 'bottom' as const },
      default_options: { badge: 'text', image_width: 200, movies: true, shows: true, apply_to_seasons: false, group: '', weight: 0,
        badges: [{ id: '00000001', name: 'Badge 1', enabled: true, text: 'CUSTOM', image: '', weight: 0, match: 'all', rules: [] }] },
    }
    const badge = (id: string, name: string, extra: Record<string, unknown> = {}) =>
      ({ id, name, enabled: true, text: name.toUpperCase(), image: '', weight: 0, match: 'all', rules: [] as unknown[], ...extra })
    // An overlay with one badge that says the overlay's name, unless it is given badges of its own.
    const customOverlay = (name: string, extra: Partial<OverlayDefinition> = {}, badges = [badge('00000001', 'Badge 1', { text: name.toUpperCase() })]): OverlayDefinition => ({
      name, enabled: true, all_libraries: true, libraries: [], borders: [], canvas: 'poster', placement: { ...customType.default_placement },
      options: { ...JSON.parse(JSON.stringify(customType.default_options)), badges }, ...extra,
    })
    const libraryConfigs = [{ instance_name: 'srv', libraries: [
      { key: '1', title: 'Movies', type: 'movie', enabled: true },
      { key: '2', title: 'TV Shows', type: 'show', enabled: true },
    ] }]
    const load = (overlays: ReturnType<typeof customOverlay>[], statusOn = false, hasKey = true) => {
      const cfg = baseConfig()
      cfg.types.custom = { enabled: true, overlays }
      cfg.types.status.enabled = statusOn
      mockGetOverlayTypes.mockResolvedValue({ types: [statusType, customType] })
      mockGetOverlaysConfig.mockResolvedValue({ config: cfg, has_tmdb_key: hasKey, library_configs: libraryConfigs, badged_count: 0 })
    }
    const openCustom = async (user: ReturnType<typeof userEvent.setup>) => {
      renderPage()
      await user.click(await screen.findByRole('tab', { name: 'Custom' }))
      await screen.findByRole('heading', { level: 2, name: 'Custom' })
    }
    const panel = () => screen.getByRole('group', { name: 'Overlay name and libraries' })
    const lastPreview = () => mockFetchOverlayPreview.mock.calls.at(-1)?.[0]
    const save = async (user: ReturnType<typeof userEvent.setup>) => {
      await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
      await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
      return mockSaveOverlaysConfig.mock.calls[0][0].types.custom.overlays
    }

    it('lets several custom overlays name the same library', async () => {
      const user = userEvent.setup()
      load([customOverlay('New', { all_libraries: false, libraries: ['srv:1'] }), customOverlay('Kids')])
      await openCustom(user)
      await user.click(within(screen.getByRole('tablist', { name: 'Custom overlays' })).getByRole('tab', { name: 'Kids' }))
      expect(within(panel()).getByText('Applies to every selected library.')).toBeTruthy()
      await user.click(within(panel()).getByLabelText('All libraries'))
      const movies = within(panel()).getByLabelText(/Movies/) as HTMLInputElement
      expect(movies.disabled).toBe(false)  // New names it too: custom badges share a library
      await user.click(movies)
      const saved = await save(user)
      expect(saved.map((o: { libraries: string[] }) => o.libraries)).toEqual([['srv:1'], ['srv:1']])
    })

    it('holds several badges in one overlay, each with its own wording, weight and conditions', async () => {
      const user = userEvent.setup()
      load([customOverlay('Top 10', {}, [badge('0000000a', 'Netflix', { weight: 60 }), badge('0000000b', 'Disney', { weight: 50 })])])
      await openCustom(user)
      // The preview states are the overlay's badges, and the first one is open.
      expect(stateLabels()).toEqual(['Netflix', 'Disney'])
      await waitFor(() => expect(lastPreview()).toMatchObject({ type: 'custom', variant: '0000000a' }))
      expect(screen.getByRole('heading', { name: 'Conditions: Netflix' })).toBeTruthy()
      // Opening another badge's conditions previews that badge, and the other way round.
      fireEvent.click(screen.getByRole('button', { name: /^Disney conditions/ }))
      await waitFor(() => expect(lastPreview().variant).toBe('0000000b'))
      fireEvent.click(screen.getByRole('button', { name: /Add Condition/ }))
      pick('Condition 1', 'Released')
      fireEvent.change(screen.getByLabelText('Condition 1 value'), { target: { value: '45' } })
      pickState('Netflix')
      expect(await screen.findByRole('heading', { name: 'Conditions: Netflix' })).toBeTruthy()
      fireEvent.change(screen.getByLabelText('Netflix text'), { target: { value: 'N' } })
      fireEvent.click(screen.getByRole('button', { name: /Add Badge/ }))
      expect(stateLabels()).toEqual(['Netflix', 'Disney', 'Badge 3'])
      const saved = await save(user)
      expect(saved).toHaveLength(1)
      expect(saved[0].options.badges.map((r: { name: string; text: string; weight: number }) => [r.name, r.text, r.weight])).toEqual([['Netflix', 'N', 60], ['Disney', 'DISNEY', 50], ['Badge 3', '', 0]])
      expect(saved[0].options.badges[1].rules).toEqual([{ field: 'released', op: 'within', value: 45 }])
      expect(saved[0].options.badges[0].rules).toEqual([])
    })

    it('keeps the Badge picker at the top of the Text card, and swaps that card for the image settings', async () => {
      const user = userEvent.setup()
      load([customOverlay('New')])
      await openCustom(user)
      const textCard = screen.getByRole('heading', { name: 'Text' }).closest('.overlay-panel') as HTMLElement
      expect(within(textCard).getByLabelText('Badge')).toBeTruthy()
      expect(within(textCard).getByLabelText('Font')).toBeTruthy()
      expect(within(textCard).getByLabelText('Outline width')).toBeTruthy()  // a custom badge takes a letter outline like any other text
      expect(textCard.querySelector('#pl-stroke_color')).toBeTruthy()
      expect(screen.queryByRole('heading', { name: 'Badge' })).toBeNull()
      expect(screen.getByLabelText('Movies')).toBeTruthy()
      expect(screen.getByRole('heading', { name: 'Seasons' })).toBeTruthy()
      expect((screen.getByLabelText('Badge 1 text') as HTMLInputElement).value).toBe('NEW')  // the wording sits in the badge's row
      pick('Badge', 'Image')
      expect(screen.queryByRole('heading', { name: 'Text' })).toBeNull()
      const badgeCard = screen.getByRole('heading', { name: 'Badge' }).parentElement as HTMLElement
      expect(within(badgeCard).getByLabelText('Image width')).toBeTruthy()
      expect(screen.queryByLabelText('Badge 1 text')).toBeNull()
      expect(screen.getByRole('button', { name: 'Upload Badge 1 image' })).toBeTruthy()
    })

    it('takes a weight once the overlay is in a group and shows it on the tab', async () => {
      const user = userEvent.setup()
      load([customOverlay('Netflix'), customOverlay('Disney')])
      await openCustom(user)
      const tabs = () => screen.getByRole('tablist', { name: 'Custom overlays' })
      // The Text card has a Weight of its own (the font's), and so has each badge: this one sits beside Group.
      const applies = () => screen.getByRole('heading', { name: 'Applies to' }).parentElement as HTMLElement
      const weight = () => within(applies()).getByLabelText('Weight') as HTMLInputElement
      expect(weight().disabled).toBe(true)  // a weight means nothing outside a group
      expect(within(tabs()).queryByLabelText(/weight/)).toBeNull()
      await user.type(screen.getByLabelText('Group'), 'top10')
      expect(weight().disabled).toBe(false)
      expect(within(tabs()).getByLabelText('Netflix: group top10, weight 0')).toBeTruthy()
      fireEvent.change(weight(), { target: { value: '60' } })
      expect(within(tabs()).getByLabelText('Netflix: group top10, weight 60').textContent?.trim()).toBe('60')
      expect(within(tabs()).getByRole('tab', { name: 'Netflix' })).toBeTruthy()  // the tab keeps its own name
      expect(within(tabs()).queryByLabelText(/^Disney: group/)).toBeNull()
      const saved = await save(user)
      expect(saved[0].options).toMatchObject({ group: 'top10', weight: 60 })
    })

    it('asks for a TMDB key only while a condition reads TMDB', async () => {
      const user = userEvent.setup()
      load([customOverlay('New')], false, false)
      await openCustom(user)
      expect(screen.queryByText(/Add a TMDB API key/)).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: /Add Condition/ }))
      pick('Condition 1', 'TMDB genre')
      expect(await screen.findByText(/Add a TMDB API key/)).toBeTruthy()
      fireEvent.click(screen.getByLabelText('Badge 1 on'))  // a badge that is off asks TMDB nothing
      await waitFor(() => expect(screen.queryByText(/Add a TMDB API key/)).toBeNull())
    })

    it('draws the other custom overlays in the preview, each with its own handle', async () => {
      const user = userEvent.setup()
      load([customOverlay('New'), customOverlay('Kids'), customOverlay('Off', { enabled: false }), customOverlay('TV only', { all_libraries: false, libraries: ['srv:2'] })], true)
      mockFetchOverlayPreview.mockResolvedValue({ blob: new Blob(['x']), rect: { x: 300, y: 1385, w: 400, h: 80 }, text: 'NEW', layers: [{ type: 'custom', id: 'custom:1', rect: { x: 100, y: 100, w: 200, h: 80 } }] })
      await openCustom(user)
      // Editing New (all libraries): the status badge, and Kids. Not the one switched off, nor the one for another library.
      await waitFor(() => expect(lastPreview()).toMatchObject({ type: 'custom', options: expect.objectContaining({ badges: [expect.objectContaining({ text: 'NEW' })] }) }))
      const others = () => lastPreview().others
      expect(others()).toEqual([
        expect.objectContaining({ type: 'status' }),
        // No badge is named for another custom overlay: the server draws its heaviest.
        expect.objectContaining({ type: 'custom', id: 'custom:1', label: 'Kids', variant: '', options: expect.objectContaining({ badges: [expect.objectContaining({ text: 'KIDS' })] }) }),
      ])
      const handle = await screen.findByRole('slider', { name: /Kids position/ })
      fireEvent.load(screen.getByAltText(/Overlay preview/))
      fireEvent.keyDown(handle, { key: 'ArrowRight', shiftKey: true })
      await waitFor(() => expect(others()[1].placement.horizontal_offset).toBe(10))
      expect(lastPreview().placement.horizontal_offset).toBe(0)  // the edited overlay stayed put
      // The overlay for the TV library sees the all-libraries ones beside it.
      await user.click(within(screen.getByRole('tablist', { name: 'Custom overlays' })).getByRole('tab', { name: 'TV only' }))
      await waitFor(() => expect(others().map((o: { id?: string }) => o.id)).toEqual([undefined, 'custom:0', 'custom:1']))
    })
  })

  describe('export and import', () => {
    const exportButton = () => screen.getByRole('button', { name: 'Export' }) as HTMLButtonElement
    const importFile = (file: File) => fireEvent.change(screen.getByLabelText('Overlay file to import'), { target: { files: [file] } })
    const zip = new File(['zip'], 'shared.zip', { type: 'application/zip' })
    const imported = (name: string) => ({ name, enabled: false, all_libraries: true, libraries: [], borders: [], placement: { ...placement }, options: JSON.parse(JSON.stringify(statusType.default_options)) })

    it('exports the saved settings: the buttons sit before Reset to Defaults and Export waits for a save', async () => {
      const user = userEvent.setup()
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
      const actions = screen.getByRole('button', { name: /Reset to Defaults/ }).parentElement as HTMLElement
      expect(within(actions).getAllByRole('button').slice(0, 3).map((b) => b.textContent?.trim())).toEqual(['Export', 'Import', 'Reset to Defaults'])

      await user.click(exportButton())
      const dialog = await screen.findByRole('dialog', { name: 'Export Overlays' })
      expect((within(dialog).getByRole('checkbox', { name: /^Airing Status/ }) as HTMLInputElement).checked).toBe(true)  // the overlay being edited
      await user.click(within(dialog).getByRole('button', { name: 'Export 1 Overlay' }))
      await waitFor(() => expect(mockExportOverlays).toHaveBeenCalledWith([{ type: 'status', index: 0 }], []))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Export Overlays' })).toBeNull())
      expect(mockShowToast).toHaveBeenCalledWith('1 overlay exported', 'success')

      await user.click(screen.getByLabelText('Overlays are OFF'))
      expect(exportButton().disabled).toBe(true)
      expect(exportButton().title).toBe('Save first. An export is made from the saved settings.')
    })

    it('adds imported overlays as new tabs, switched off and unsaved', async () => {
      const user = userEvent.setup()
      mockReadOverlayImport.mockResolvedValue({ file: 'shared.zip', unknown: 0, images: [], overlays: [
        { index: 0, type: 'status', type_label: 'Airing Status', name: 'Airing Status', badges: null, images: 0, missing_images: 0, notes: [] },
        { index: 1, type: 'status', type_label: 'Airing Status', name: 'Theirs', badges: null, images: 0, missing_images: 0, notes: ['The font Fancy is not installed here. The default font is drawn.'] },
      ] })
      mockImportOverlays.mockResolvedValue({ success: true, images: {}, overlays: [{ type: 'status', overlay: imported('Airing Status') }, { type: 'status', overlay: imported('Theirs') }, { type: 'gone', overlay: imported('Unknown') }] })
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })

      importFile(zip)
      const dialog = await screen.findByRole('dialog', { name: 'Import Overlays' })
      expect(mockReadOverlayImport).toHaveBeenCalledWith(zip)
      expect(within(dialog).getByText(/The font Fancy is not installed here/)).toBeTruthy()
      await user.click(within(dialog).getByRole('button', { name: 'Import 2 Overlays' }))
      await waitFor(() => expect(mockImportOverlays).toHaveBeenCalledWith(zip, [0, 1], []))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Import Overlays' })).toBeNull())

      // A name already taken gets a number; the first imported overlay is the one shown.
      const tabs = within(screen.getByRole('tablist', { name: 'Airing Status overlays' }))
      expect(tabs.getAllByRole('tab').map((t) => t.textContent)).toEqual(['Airing Status', 'Airing Status (2)', 'Theirs'])
      expect(tabs.getByRole('tab', { name: 'Airing Status (2)' }).getAttribute('aria-selected')).toBe('true')
      expect(screen.getByLabelText('Airing Status (2) off')).toBeTruthy()
      expect(screen.getByLabelText('Theirs off')).toBeTruthy()
      expect(mockShowToast).toHaveBeenCalledWith('2 overlays imported, switched off and not saved yet', 'success')
      expect(exportButton().disabled).toBe(true)  // unsaved now

      await user.click(screen.getAllByRole('button', { name: /^Save$/ })[0])
      await waitFor(() => expect(mockSaveOverlaysConfig).toHaveBeenCalledTimes(1))
      const saved = mockSaveOverlaysConfig.mock.calls[0][0].types.status.overlays
      expect(saved.map((o: { name: string; enabled: boolean }) => [o.name, o.enabled])).toEqual([['Airing Status', true], ['Airing Status (2)', false], ['Theirs', false]])
    })

    it('says so when a file cannot be read or holds nothing to import', async () => {
      mockReadOverlayImport.mockRejectedValueOnce(new Error('bad'))
      renderPage()
      await screen.findByRole('heading', { level: 2, name: 'Airing Status' })
      importFile(zip)
      await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('api error', 'error'))
      mockReadOverlayImport.mockResolvedValueOnce({ file: 'shared.zip', unknown: 2, images: [], overlays: [] })
      importFile(zip)
      await waitFor(() => expect(mockShowToast).toHaveBeenCalledWith('That file holds nothing this version can import', 'error'))
      expect(screen.queryByRole('dialog', { name: 'Import Overlays' })).toBeNull()
    })
  })
})
