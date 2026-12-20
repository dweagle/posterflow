import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import PendingFileNames from '../../src/components/IDarr/PendingFileNames'

const POSTER = 'Mr. Squiggle and Friends {tvdb-284338}.jpg'
const seasons = (count: number) => Array.from({ length: count }, (_, i) => `Mr. Squiggle and Friends {tvdb-284338} - Season ${1959 + i}.jpg`)

const shownNames = () => screen.getAllByRole('listitem').map((item) => item.textContent).filter((text) => text?.endsWith('.jpg'))

describe("a pending title's file names", () => {
  afterEach(() => {
    cleanup()
  })

  it('shows a few, and a link that counts the rest', () => {
    render(<PendingFileNames names={[...seasons(42), POSTER]} />)

    expect(shownNames()).toEqual([POSTER, ...seasons(2)])
    expect(screen.getByRole('button', { name: '+40 more' }).getAttribute('aria-expanded')).toBe('false')
  })

  it('opens to every name on a click of the link, and closes again on the next', async () => {
    const user = userEvent.setup()
    render(<PendingFileNames names={[...seasons(42), POSTER]} />)

    await user.click(screen.getByRole('button', { name: '+40 more' }))

    expect(shownNames()).toEqual([POSTER, ...seasons(42)])
    expect(screen.getByRole('button', { name: 'Show less' }).getAttribute('aria-expanded')).toBe('true')

    await user.click(screen.getByRole('button', { name: 'Show less' }))

    expect(shownNames()).toEqual([POSTER, ...seasons(2)])
    expect(screen.getByRole('button', { name: '+40 more' })).toBeTruthy()
  })

  it('has no link when every name already shows', () => {
    render(<PendingFileNames names={[POSTER, ...seasons(2)]} />)

    expect(shownNames()).toHaveLength(3)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('shows nothing for a title with no files', () => {
    const { container } = render(<PendingFileNames names={[]} />)

    expect(container.innerHTML).toBe('')
  })
})
