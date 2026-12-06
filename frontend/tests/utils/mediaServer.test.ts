import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  testPlex: vi.fn(), testJellyfin: vi.fn(), testTofa: vi.fn(),
  getPlexLibraries: vi.fn(), getJellyfinLibraries: vi.fn(), getTofaLibraries: vi.fn(),
}))
vi.mock('../../src/api/client', () => api)

import {
  MEDIA_SERVER_COPY, MEDIA_SERVER_TYPES, defaultNameForType, fetchMediaServerLibraries,
  instanceServerType, isMediaServerSource, matchedByIdTooltip, testMediaServerConnection,
} from '../../src/utils/mediaServer'

beforeEach(() => Object.values(api).forEach(fn => fn.mockReset()))

describe('media server types', () => {
  it('reads the three types and treats anything else as Plex', () => {
    expect(['plex', 'jellyfin', 'tofa', undefined, 'emby'].map(type => instanceServerType({ type }))).toEqual(['plex', 'jellyfin', 'tofa', 'plex', 'plex'])
    expect(MEDIA_SERVER_TYPES).toEqual([{ value: 'plex', label: 'Plex' }, { value: 'jellyfin', label: 'Jellyfin' }, { value: 'tofa', label: 'Tofa' }])
    expect(MEDIA_SERVER_COPY.tofa.urlLabel).toBe('Tofa URL')
  })

  it('tests and lists each type through its own route', () => {
    const tofa = { url: 'http://t', api_key: 'k', type: 'tofa' }
    testMediaServerConnection(tofa)
    fetchMediaServerLibraries(tofa)
    expect(api.testTofa).toHaveBeenCalledWith('http://t', 'k')
    expect(api.getTofaLibraries).toHaveBeenCalledWith('http://t', 'k')
    testMediaServerConnection({ url: 'http://j', api_key: 'k', type: 'jellyfin' })
    fetchMediaServerLibraries({ url: 'http://p', api_key: 'k' })
    expect(api.testJellyfin).toHaveBeenCalledTimes(1)
    expect(api.getPlexLibraries).toHaveBeenCalledTimes(1)
    expect(api.testPlex).not.toHaveBeenCalled()
  })

  it('swaps default names between all three types', () => {
    expect(defaultNameForType('Plex', 'tofa')).toBe('Tofa')
    expect(defaultNameForType('Tofa 2', 'plex', ['Plex'])).toBe('Plex 2')
    expect(defaultNameForType('Tofa', 'tofa', ['Tofa'])).toBe('Tofa 2')
    expect(defaultNameForType('Den', 'tofa')).toBe('Den')
  })

  it('counts a Tofa item as coming from a media server', () => {
    expect(['plex', 'jellyfin', 'tofa'].every(isMediaServerSource)).toBe(true)
    expect([null, undefined, 'manual', 'radarr'].some(isMediaServerSource)).toBe(false)
    expect(matchedByIdTooltip('tofa')).toBe('Matched from your media server metadata by id')
  })
})
