import { describe, expect, it } from 'vitest'
import {
  getJellyfinLibraries,
  getPlexLibraries,
  getTofaLibraries,
  testJellyfin,
  testPlex,
  testRadarr,
  testSonarr,
  testTofa,
} from '../../src/api/settings'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the connection tests and the library lists send', () => {
  it('tests a media server with its address and key', async () => {
    const tested = { success: true, message: 'Connected to Plex: Den', version: '1.41.0' }
    requests.answer = tested
    expect(await testPlex('http://plex.local', 'plex-key')).toEqual(tested)
    await testJellyfin('http://jf.local', 'jf-key')
    await testTofa('http://tofa.local', 'tofa-key')

    expect(requests.sent).toEqual([
      { call: 'post /api/test/plex', body: { url: 'http://plex.local', token: 'plex-key' } },
      { call: 'post /api/test/jellyfin', body: { url: 'http://jf.local', token: 'jf-key' } },
      { call: 'post /api/test/tofa', body: { url: 'http://tofa.local', token: 'tofa-key' } },
    ])
  })

  it('tests Sonarr and Radarr with their address and key', async () => {
    const tested = { success: true, message: 'Connected to Sonarr v4.0.10', version: '4.0.10' }
    requests.answer = tested
    expect(await testSonarr('http://sonarr.local', 'sonarr-key')).toEqual(tested)
    await testRadarr('http://radarr.local', 'radarr-key')

    expect(requests.sent).toEqual([
      { call: 'post /api/test/sonarr', body: { url: 'http://sonarr.local', api_key: 'sonarr-key' } },
      { call: 'post /api/test/radarr', body: { url: 'http://radarr.local', api_key: 'radarr-key' } },
    ])
  })

  it('lists the libraries of a media server', async () => {
    const found = {
      success: true,
      libraries: [
        { title: 'Movies', key: 1, type: 'movie', enabled: true },
        { title: 'Shows', key: 'b2', type: 'show', enabled: true },
      ],
    }
    requests.answer = found
    expect(await getPlexLibraries('http://plex.local', 'plex-key')).toEqual(found)
    await getJellyfinLibraries('http://jf.local', 'jf-key')
    await getTofaLibraries('http://tofa.local', 'tofa-key')

    expect(requests.sent).toEqual([
      { call: 'post /api/test/plex/libraries', body: { url: 'http://plex.local', token: 'plex-key' } },
      { call: 'post /api/test/jellyfin/libraries', body: { url: 'http://jf.local', token: 'jf-key' } },
      { call: 'post /api/test/tofa/libraries', body: { url: 'http://tofa.local', token: 'tofa-key' } },
    ])
  })
})
