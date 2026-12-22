import { describe, expect, it } from 'vitest'
import {
  deleteOverlayImage,
  fetchOverlayImage,
  getOverlayExportOptions,
  getOverlayFonts,
  getOverlayImages,
  getOverlayTypes,
  getOverlaysConfig,
  getRuleValues,
  runOverlays,
  saveOverlaysConfig,
} from '../../src/api/overlays'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const PLACEMENT = {
  horizontal_align: 'center', horizontal_offset: 0, vertical_align: 'top', vertical_offset: 35, font: 'RobotoCondensed-Variable',
  font_weight: 'SemiBold', font_size: 48, font_color: '#FFFFFF', letter_spacing: 6, stroke_width: 0, stroke_color: '#000000',
  back_enabled: true, back_style: 'solid', back_color: '#000000B3', back_padding: 15, back_min_width: 0, back_max_width: 0, back_radius: 15,
  back_line_color: '#FFFFFFFF', back_line_width: 0, gradient_start: '#0000008C', gradient_mode: 'center', gradient_angle: 90,
  gradient_spread: 20, gradient_band_offset: 0, gradient_band_height: 150, gradient_band_left: 0, gradient_band_right: 0,
  gradient_band_curve: 'linear',
} as const
const CONFIG = {
  enabled: true, all_libraries: false, libraries: ['Plex:1'], badge_server_posters: false, badge_server_cards: false,
  badge_video_frames: true, prune_plex_uploads: true,
  types: {
    status: {
      enabled: true,
      overlays: [{ name: 'Status', enabled: true, all_libraries: true, libraries: [], borders: [], canvas: 'poster' as const, placement: PLACEMENT, options: { new_days: 7 } }],
    },
  },
}

describe('what the overlays calls send', () => {
  it('reads the types, the settings, the fonts and what an export can carry', async () => {
    requests.answer = { types: [] }
    expect(await getOverlayTypes()).toEqual(requests.answer)
    requests.answer = { config: CONFIG, has_tmdb_key: true, library_configs: [], badged_count: 2, borders: [], server_types: { Plex: 'plex' } }
    expect(await getOverlaysConfig()).toEqual(requests.answer)
    requests.answer = { fonts: [{ id: 'LiberationSans-Regular', label: 'Liberation Sans', source: 'bundled', weights: [] }] }
    expect(await getOverlayFonts()).toEqual(requests.answer)
    requests.answer = { images: { streaming: 2 } }
    expect(await getOverlayExportOptions()).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/overlays/types', body: undefined },
      { call: 'get /api/overlays/config', body: undefined },
      { call: 'get /api/overlays/fonts', body: undefined },
      { call: 'get /api/overlays/export/options', body: undefined },
    ])
  })

  it('saves the settings as they were handed over', async () => {
    requests.answer = { success: true, config: CONFIG, badged_count: 2 }
    expect(await saveOverlaysConfig(CONFIG)).toEqual(requests.answer)

    expect(requests.sent).toEqual([{ call: 'post /api/overlays/config', body: CONFIG }])
  })

  it('starts a run with its mode, or with nothing named', async () => {
    requests.answer = { success: true, job_id: 7, message: 'Overlays run queued. Monitor progress via job status.' }
    expect(await runOverlays()).toEqual(requests.answer)
    await runOverlays({ dry_run: true, mode: 'full' })
    await runOverlays({ mode: 'restore' })

    expect(requests.sent).toEqual([
      { call: 'post /api/overlays/run', body: {} },
      { call: 'post /api/overlays/run', body: { dry_run: true, mode: 'full' } },
      { call: 'post /api/overlays/run', body: { mode: 'restore' } },
    ])
  })

  it('names the image set only when one is given', async () => {
    requests.answer = { type: 'streaming', set: 'white', set_label: 'White', fallback_label: 'White', noun: 'logo', folder: '/config/overlays/streaming/white', images: [] }
    expect(await getOverlayImages('streaming')).toEqual(requests.answer)
    await getOverlayImages('my type', 'color')
    await getOverlayImages('streaming', '')
    requests.answer = { success: true, type: 'streaming', key: 'disney+', set: 'color', custom: false }
    expect(await deleteOverlayImage('streaming', 'disney+', 'color')).toEqual(requests.answer)
    await deleteOverlayImage('streaming', 'netflix')
    requests.answer = 'png bytes'
    expect(await fetchOverlayImage('streaming', 'disney+', 'color')).toBe('png bytes')
    await fetchOverlayImage('streaming', 'netflix')

    expect(requests.sent).toEqual([
      { call: 'get /api/overlays/images/streaming', body: undefined },
      { call: 'get /api/overlays/images/my%20type?set=color', body: undefined },
      { call: 'get /api/overlays/images/streaming', body: undefined },
      { call: 'delete /api/overlays/images/streaming/disney%2B?set=color', body: undefined },
      { call: 'delete /api/overlays/images/streaming/netflix', body: undefined },
      { call: 'get /api/overlays/images/streaming/disney%2B?set=color', body: undefined },
      { call: 'get /api/overlays/images/streaming/netflix', body: undefined },
    ])
  })

  it('asks for a condition\'s values with the libraries and the search it has', async () => {
    requests.answer = { field: 'genre', values: [{ value: 'Action', label: 'Action', note: 'Plex', instance: 'Plex' }], unreachable: [] }
    expect(await getRuleValues('genre')).toEqual(requests.answer)
    await getRuleValues('genre', { libraries: ['Plex:1', 'Jelly:abc'], q: '' })
    await getRuleValues('genre', { libraries: [] })
    await getRuleValues('tmdb_keyword', { q: 'based on' })
    await getRuleValues('my field', { libraries: ['Plex:1'], q: 'a&b' })

    expect(requests.sent).toEqual([
      { call: 'get /api/overlays/rule-values/genre', body: undefined },
      { call: 'get /api/overlays/rule-values/genre?libraries=Plex%3A1%2CJelly%3Aabc', body: undefined },
      { call: 'get /api/overlays/rule-values/genre', body: undefined },
      { call: 'get /api/overlays/rule-values/tmdb_keyword?q=based+on', body: undefined },
      { call: 'get /api/overlays/rule-values/my%20field?libraries=Plex%3A1&q=a%26b', body: undefined },
    ])
  })
})
