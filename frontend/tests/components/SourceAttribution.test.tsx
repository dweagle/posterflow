import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import SourceAttribution from '../../src/components/SourceAttribution'

describe('SourceAttribution', () => {
  afterEach(() => {
    cleanup()
  })

  it.each([
    ['tmdb', 'TMDB', 'https://www.themoviedb.org'],
    ['tvdb', 'TheTVDB', 'https://www.thetvdb.com'],
    ['fanart', 'fanart.tv', 'https://fanart.tv'],
  ] as const)("links the %s logo to the provider's own site", (source, name, href) => {
    render(<SourceAttribution source={source} />)

    expect(screen.getByRole('link', { name }).getAttribute('href')).toBe(href)
  })
})
