import { describe, expect, it } from 'vitest'
import {
  clearCommunityCache, getClaimIndex, getCommunityListItems, getCommunityListOwners, getCommunityRequestCount, getCommunityRequests, getFulfilledRequestStyles,
  getMyCommunityRequestCounts, storeDiscordIdentity, submitCommunityListItems, submitCommunityRequest,
} from '../../src/api/community'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the community calls send', () => {
  it('reads the open request count and my own counts', async () => {
    requests.answer = { count: 7 }
    expect(await getCommunityRequestCount()).toEqual({ count: 7 })
    requests.answer = { pending: 2, in_progress: 1 }
    expect(await getMyCommunityRequestCounts('42 & co')).toEqual({ pending: 2, in_progress: 1 })

    expect(requests.sent).toEqual([
      { call: 'get /api/community/requests/count', body: undefined },
      { call: 'get /api/community/requests/my-counts?discord_id=42+%26+co', body: undefined },
    ])
  })

  it('reads requests with the filters handed over, or none', async () => {
    requests.answer = { requests: [{ id: 'a' }] }
    expect(await getCommunityRequests()).toEqual({ requests: [{ id: 'a' }] })
    await getCommunityRequests({ status: 'in_progress', claimed_by_discord_id: '42', limit: 200 })

    expect(requests.sent).toEqual([
      { call: 'get /api/community/requests', body: undefined },
      { call: 'get /api/community/requests?status=in_progress&claimed_by_discord_id=42&limit=200', body: undefined },
    ])
  })

  it('sends a request as it was filled in', async () => {
    requests.answer = { status: 'created', request_id: 'a' }
    const request = { tmdb_id: 603, media_type: 'movie', title: 'The Matrix', year: 1999, style_tags: ['CL2K Style'], discord_token: 'signed' }
    expect(await submitCommunityRequest(request)).toEqual({ status: 'created', request_id: 'a' })

    expect(requests.sent).toEqual([{ call: 'post /api/community/requests', body: request }])
  })

  it('asks which styles a title was already made in', async () => {
    requests.answer = { styles: ['', 'CL2K'] }
    expect(await getFulfilledRequestStyles({ media_type: 'season', tmdb_id: 603, season_number: 2 })).toEqual({ styles: ['', 'CL2K'] })
    await getFulfilledRequestStyles({ media_type: 'movie', title: 'Own Film' })

    expect(requests.sent).toEqual([
      { call: 'get /api/community/requests/fulfilled-styles?media_type=season&tmdb_id=603&season_number=2', body: undefined },
      { call: 'get /api/community/requests/fulfilled-styles?media_type=movie&title=Own+Film', body: undefined },
    ])
  })

  it('hands the Discord login over to be kept', async () => {
    requests.answer = { ok: true }
    expect(await storeDiscordIdentity('42', 'maker', 'signed')).toEqual({ ok: true })
    await storeDiscordIdentity('42')

    expect(requests.sent).toEqual([
      { call: 'post /api/community/identity', body: { discord_user_id: '42', discord_username: 'maker', discord_token: 'signed' } },
      { call: 'post /api/community/identity', body: { discord_user_id: '42' } },
    ])
  })

  it('reads list items and the people wanting them with the filters handed over, or none', async () => {
    requests.answer = { items: [], total: 0 }
    expect(await getCommunityListItems()).toEqual({ items: [], total: 0 })
    await getCommunityListItems({ status: 'all', search: 'dune', offset: 50 })
    requests.answer = { owners: [{ id: '1', name: 'Ann', count: 2 }] }
    expect(await getCommunityListOwners()).toEqual({ owners: [{ id: '1', name: 'Ann', count: 2 }] })
    await getCommunityListOwners({ status: 'fulfilled', media_type: 'show' })

    expect(requests.sent).toEqual([
      { call: 'get /api/community/lists', body: undefined },
      { call: 'get /api/community/lists?status=all&search=dune&offset=50', body: undefined },
      { call: 'get /api/community/lists/owners', body: undefined },
      { call: 'get /api/community/lists/owners?status=fulfilled&media_type=show', body: undefined },
    ])
  })

  it('publishes list items as they were picked', async () => {
    requests.answer = { inserted: 1, skipped: 0 }
    const list = { items: [{ media_type: 'movie', title: 'Dune', tmdb_id: 438631 }], discord_token: 'signed' }
    expect(await submitCommunityListItems(list)).toEqual({ inserted: 1, skipped: 0 })

    expect(requests.sent).toEqual([{ call: 'post /api/community/lists', body: list }])
  })

  it('reads the claim index and drops the kept reads with nothing else', async () => {
    requests.answer = { requests: [], list_items: [] }
    expect(await getClaimIndex()).toEqual({ requests: [], list_items: [] })
    requests.answer = { ok: true }
    expect(await clearCommunityCache()).toEqual({ ok: true })

    expect(requests.sent).toEqual([
      { call: 'get /api/community/claim-index', body: undefined },
      { call: 'post /api/community/cache/clear', body: undefined },
    ])
  })
})
