import { describe, expect, it } from 'vitest'
import { pendingFilesToShow } from '../../src/utils/idarrPendingFiles'
import { imdbTitlePageUrl, tvdbSeriesPageUrl } from '../../src/utils/searchLinks'

const POSTER = 'Mr. Squiggle and Friends {tvdb-284338}.jpg'
const seasons = (count: number) => Array.from({ length: count }, (_, i) => `Mr. Squiggle and Friends {tvdb-284338} - Season ${1959 + i}.jpg`)

describe('the files a pending title shows in the resolve popup', () => {
  it("puts the title's own poster first, though its seasons sort before it by name", () => {
    expect(pendingFilesToShow([...seasons(2), POSTER])).toEqual({ shown: [POSTER, ...seasons(2)], more: 0 })
  })

  it('shows a few and counts the rest', () => {
    expect(pendingFilesToShow([...seasons(42), POSTER])).toEqual({ shown: [POSTER, ...seasons(2)], more: 40 })
  })

  it('shows them all once the list is opened', () => {
    expect(pendingFilesToShow([...seasons(42), POSTER], Infinity)).toEqual({ shown: [POSTER, ...seasons(42)], more: 0 })
  })

  it('lists a name once, and nothing for a title with no files', () => {
    expect(pendingFilesToShow([POSTER, POSTER, ''])).toEqual({ shown: [POSTER], more: 0 })
    expect(pendingFilesToShow(null)).toEqual({ shown: [], more: 0 })
  })
})

describe('the pages a file id links to', () => {
  it('opens the show on TheTVDB and the title on IMDb', () => {
    expect(tvdbSeriesPageUrl(284338)).toBe('https://thetvdb.com/dereferrer/series/284338')
    expect(imdbTitlePageUrl('tt0285751')).toBe('https://www.imdb.com/title/tt0285751/')
  })
})
