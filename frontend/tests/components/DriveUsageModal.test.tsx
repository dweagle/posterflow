import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import DriveUsageModal from '../../src/components/poster-manager/DriveUsageModal'
import { useArtworkUsageData } from '../../src/hooks/usePosterUsageData'
import type { FallbackItem, PosterStatsItems, PosterStyleStats } from '../../src/api/posterManager'

const getPosterOverrides = vi.fn()
const savePosterOverride = vi.fn()
const deletePosterOverride = vi.fn()

vi.mock('../../src/api/posterManager', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/posterManager')>()),
  getPosterOverrides: (...args: unknown[]) => getPosterOverrides(...args),
  savePosterOverride: (...args: unknown[]) => savePosterOverride(...args),
  deletePosterOverride: (...args: unknown[]) => deletePosterOverride(...args),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('../../src/components/PosterDriveSearchModal', () => ({ default: () => null }))

const drive = { drive_id: 'art-b', name: 'Art B', count: 4, outranked: 2 }
const piece = (slot: string, file: string): FallbackItem => ({ title: 'Loki', year: 2021, type: 'show', tmdb_id: 9, slot, file })
const used = [
  piece('logo', '/b/logos/Loki.png'),
  piece('S01E02', '/b/cards/Loki - S01E02.jpg'),
  piece('S01E10', '/b/cards/Loki - S01E10.jpg'),
  piece('S02E01', '/b/cards/Loki - S02E01.jpg'),
]
const notUsed = [piece('S03E01', '/b/cards/Loki - S03E01.jpg'), piece('S03E02', '/b/cards/Loki - S03E02.jpg')]

const open = (view: { items?: FallbackItem[]; outrankedItems?: FallbackItem[] } = {}) =>
  render(
    <DriveUsageModal
      drive={drive}
      items={view.items ?? used}
      outrankedItems={view.outrankedItems ?? notUsed}
      overrideDomain="artwork"
      noun="artwork"
      onClose={vi.fn()}
      onDownload={vi.fn()}
    />
  )

describe('DriveUsageModal episode cards', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows a show\'s cards as one badge per season and steps through them by episode', async () => {
    getPosterOverrides.mockResolvedValue([])
    const user = userEvent.setup()
    open()

    // One row for the show: its logo, then a badge per season of cards, never one per card.
    expect(screen.getByRole('button', { name: 'Logo' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'S01 cards (2)' })).toBeTruthy()
    expect(screen.queryByText('S01E02')).toBeNull()

    await user.click(screen.getByRole('button', { name: 'S02 cards (1)' }))
    expect(await screen.findByText(/Loki \(2021\) - Card S02E01/)).toBeTruthy()
    expect(screen.getByText('4 / 4')).toBeTruthy()

    // The Cards filter leaves the logo out and starts at the show's first card; episode 10 comes after episode 2.
    await user.click(screen.getByRole('button', { name: 'Cards' }))
    expect(screen.getByText('1 / 3')).toBeTruthy()
    expect(screen.getByText(/Card S01E02/)).toBeTruthy()
    await user.click(screen.getByTitle('Next'))
    expect(screen.getByText(/Card S01E10/)).toBeTruthy()
    await user.click(screen.getByTitle('Next'))
    expect(screen.getByText(/Card S02E01/)).toBeTruthy()
    // A used card offers no pin here.
    expect(screen.queryByRole('button', { name: /Use this card/ })).toBeNull()
  })

  it('pins a card the season rule left out, and takes the pin off again', async () => {
    getPosterOverrides.mockResolvedValue([])
    savePosterOverride.mockImplementation(async (input: object) => ({ id: 7, ...input }))
    deletePosterOverride.mockResolvedValue(undefined)
    const user = userEvent.setup()
    open({ items: [] })

    await user.click(await screen.findByRole('button', { name: 'S03 cards (2)' }))
    await user.click(screen.getByRole('button', { name: 'Use this card' }))

    await waitFor(() => expect(savePosterOverride).toHaveBeenCalledWith(expect.objectContaining({
      media_type: 'show', tmdb_id: 9, title: 'Loki', domain: 'artwork', scope: 'slot',
      slot: 'S03E01', drive_id: 'art-b', file: '/b/cards/Loki - S03E01.jpg',
    })))
    await user.click(await screen.findByRole('button', { name: /Using this card - Remove/ }))
    await waitFor(() => expect(deletePosterOverride).toHaveBeenCalledWith(7))
  })

  it('compares a season of cards drive by drive and pins one from the other drive', async () => {
    getPosterOverrides.mockResolvedValue([])
    savePosterOverride.mockImplementation(async (input: object) => ({ id: 9, ...input }))
    const a = (slot: string) => piece(slot, `/a/cards/Loki - ${slot}.jpg`)
    const b = (slot: string) => piece(slot, `/b/cards/Loki - ${slot}.jpg`)
    const stats = { artwork_drive_usage: [{ drive_id: 'art-a', name: 'Art A', count: 3, outranked: 0 }, { drive_id: 'art-b', name: 'Art B', count: 0, outranked: 4 }] } as unknown as PosterStyleStats
    const lists = {
      artwork_drive_items: { 'art-a': [a('S01E01'), a('S01E02'), a('S02E01')] },
      artwork_drive_outranked: { 'art-b': [b('S01E01'), b('S01E02'), b('S01E03'), b('S02E01')] },
    } as unknown as PosterStatsItems

    function Harness() {
      const usage = useArtworkUsageData(stats, lists)
      return (
        <DriveUsageModal
          drive={usage.driveUsage[1]}
          items={usage.itemsForDrive('art-b')}
          outrankedItems={usage.outrankedForDrive('art-b')}
          compareForItem={usage.compareForItem}
          availableCountFor={usage.availableCountFor}
          cardSlotsFor={usage.cardSlotsFor}
          overrideDomain="artwork"
          noun="artwork file"
          onClose={vi.fn()}
          onDownload={vi.fn()}
        />
      )
    }
    const user = userEvent.setup()
    const { container } = render(<Harness />)

    // Two drives offer a card for the same episode, so the row can be compared.
    await user.click(await screen.findByRole('button', { name: '2' }))
    expect(await screen.findByText(/Loki \(2021\) - S01 cards/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Cards' }).className).toContain('active')
    // A row with cards only offers no piece tabs, just Cards and the seasons.
    const chips = [...document.querySelectorAll('.drive-usage-compare-slots button')].map((b) => b.textContent)
    expect(chips).toEqual(['Cards', 'S01', 'S02'])

    // One column per drive, one row per episode of the season; a card a drive lacks reads "not offered".
    const columns = [...container.querySelectorAll('.drive-usage-compare-setcol')]
    expect(columns.map((c) => c.querySelector('.drive-usage-compare-label')?.textContent)).toEqual(['Art A', 'Art B'])
    expect(columns.map((c) => c.querySelectorAll('.drive-usage-compare-piece').length)).toEqual([3, 3])
    expect(columns[0].textContent).toContain('E01 · in use')
    expect(columns[0].textContent).toContain('not offered')
    expect(columns[1].textContent).not.toContain('in use')

    await user.click(screen.getByRole('button', { name: "Use Art B's card for S01E03" }))
    await waitFor(() => expect(savePosterOverride).toHaveBeenCalledWith(expect.objectContaining({
      domain: 'artwork', scope: 'slot', slot: 'S01E03', drive_id: 'art-b', file: '/b/cards/Loki - S01E03.jpg',
    })))
    expect(await screen.findByRole('button', { name: "Stop using Art B's card for S01E03" })).toBeTruthy()

    // The other season is one click away.
    await user.click(screen.getByRole('button', { name: 'S02' }))
    expect(await screen.findByText(/Loki \(2021\) - S02 cards/)).toBeTruthy()
    expect(container.querySelectorAll('.drive-usage-compare-setcol .drive-usage-compare-piece').length).toBe(2)
  })
})
