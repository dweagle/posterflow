import { describe, expect, it } from 'vitest'
import {
  checkPlexMetadataPath, createToolProfile, deleteToolProfile, describeToolSchedule, getArrOptions, getArrTitles, getPlexMetadataPaths, getRenameTagged, getTools,
  runTool, savePlexMetadataPaths, saveRenameTagged, updateToolProfile, type ToolInfo,
} from '../../src/api/tools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

const tool = (id: string, label: string, profiles: ToolInfo['profiles']): ToolInfo => ({
  id, label, description: '', job_type: 'tools', group: 'plex', confirm: null, destructive: false, dry_run: true, kinds: [], run_label: 'Run', per_instance: false, instances: ['plex-1'], available: true, reason: '',
  active_job: null, profiles, defaults: null,
})
// An Arr renamer profile's settings. The schedule line reads none of them
const renameSettings = {
  count: 100, batch: false, tag_name: 'renamed', ignore_tag: '', scope: 'files' as const, max_renames: 0, scan_to_limit: false,
  ignore_case: false, ignore_punctuation: false, allow_irregular: false, hold_tba: false, refresh_first: false, title_filter: '',
  notify: false, notify_all: false,
}
const tools: ToolInfo[] = [
  tool('plex_reset', 'Reset Plex images', [
    { id: 1, name: 'Default', instance: null, is_default: true, settings: { kinds: ['poster'] } },
    { id: 2, name: 'Logos', instance: null, is_default: false, settings: { kinds: ['logo'] } },
  ]),
  tool('plex_cleanup', 'Clean up Plex uploads', [{ id: 3, name: 'Default', instance: null, is_default: true, settings: { kinds: ['poster'] } }]),
  // An arr renamer: every instance has profiles of its own.
  { ...tool('radarr_rename', 'Rename Radarr files', [
    { id: 5, name: 'Default', instance: 'Radarr', is_default: true, settings: renameSettings },
    { id: 6, name: 'Default', instance: 'Radarr 4k', is_default: true, settings: renameSettings },
    { id: 7, name: 'Slow', instance: 'Radarr 4k', is_default: false, settings: renameSettings },
  ]), group: 'radarr', per_instance: true, instances: ['Radarr', 'Radarr 4k'] },
]

describe('describeToolSchedule', () => {
  it('names the tool, the profile when the tool has several, and a dry run', () => {
    expect(describeToolSchedule('{"tool_id":"plex_reset","dry_run":false,"profile_id":2}', tools)).toBe('Reset Plex images · Logos')
    expect(describeToolSchedule('{"tool_id":"plex_reset","dry_run":true}', tools)).toBe('Reset Plex images · Default (dry run)')  // none stored: the default runs
    expect(describeToolSchedule('{"tool_id":"plex_reset","profile_id":99}', tools)).toBe('Reset Plex images · Default')  // gone: the default runs
    expect(describeToolSchedule('{"tool_id":"plex_cleanup","profile_id":3}', tools)).toBe('Clean up Plex uploads')  // one profile: nothing to tell apart
    expect(describeToolSchedule('{"tool_id":"plex_cleanup","instance":"plex-4k","dry_run":true}', tools)).toBe('Clean up Plex uploads · plex-4k (dry run)')  // limited to one instance
  })

  it('names the instance and then its profile for a tool that keeps profiles per instance', () => {
    expect(describeToolSchedule('{"tool_id":"radarr_rename","instance":"Radarr 4k","profile_id":7}', tools)).toBe('Rename Radarr files · Radarr 4k · Slow')
    expect(describeToolSchedule('{"tool_id":"radarr_rename","instance":"Radarr 4k"}', tools)).toBe('Rename Radarr files · Radarr 4k · Default')  // none stored: its default
    expect(describeToolSchedule('{"tool_id":"radarr_rename","instance":"Radarr","dry_run":true}', tools)).toBe('Rename Radarr files · Radarr (dry run)')  // one profile there
    expect(describeToolSchedule('{"tool_id":"radarr_rename"}', tools)).toBe('Rename Radarr files')  // every instance, each its own default
  })

  it('falls back to the raw id and gives up on broken or empty config', () => {
    expect(describeToolSchedule('{"tool_id":"gone"}', tools)).toBe('gone')
    expect(describeToolSchedule(null, tools)).toBeNull()
    expect(describeToolSchedule('not json', tools)).toBeNull()
  })
})

describe('what the tools calls send', () => {
  it('reads the tools with nothing else', async () => {
    requests.answer = { groups: [{ id: 'plex' }] }
    expect(await getTools()).toEqual({ groups: [{ id: 'plex' }] })

    expect(requests.sent).toEqual([{ call: 'get /api/tools', body: undefined }])
  })

  it('runs a tool with the options handed over, or none', async () => {
    requests.answer = { success: true, job_id: 4, message: 'Reset Plex images queued.' }
    expect(await runTool('plex_reset_posters')).toEqual({ success: true, job_id: 4, message: 'Reset Plex images queued.' })
    await runTool('plex_cleanup', { dry_run: true, settings: { kinds: ['poster'] } })
    await runTool('radarr_rename', { confirm: true, instance: 'Radarr 4k', profile_id: 7 })
    await runTool('radarr_rename', { confirm: true, profiles: { Radarr: 5, 'Radarr 4k': 7 } })

    expect(requests.sent).toEqual([
      { call: 'post /api/tools/plex_reset_posters/run', body: {} },
      { call: 'post /api/tools/plex_cleanup/run', body: { dry_run: true, settings: { kinds: ['poster'] } } },
      { call: 'post /api/tools/radarr_rename/run', body: { confirm: true, instance: 'Radarr 4k', profile_id: 7 } },
      { call: 'post /api/tools/radarr_rename/run', body: { confirm: true, profiles: { Radarr: 5, 'Radarr 4k': 7 } } },
    ])
  })

  it('makes a profile with its name, and its settings and instance only when given', async () => {
    requests.answer = { id: 9, name: 'Slow' }
    expect(await createToolProfile('plex_cleanup', 'Slow')).toEqual({ id: 9, name: 'Slow' })
    await createToolProfile('radarr_rename', 'Slow', { count: 3 }, 'Radarr 4k')

    expect(requests.sent).toEqual([
      { call: 'post /api/tools/plex_cleanup/profiles', body: { name: 'Slow' } },
      { call: 'post /api/tools/radarr_rename/profiles', body: { name: 'Slow', settings: { count: 3 }, instance: 'Radarr 4k' } },
    ])
  })

  it('changes a profile with only the fields handed over, and deletes one with nothing else', async () => {
    requests.answer = { id: 9, name: 'Art only' }
    expect(await updateToolProfile('plex_reset_posters', 9, { name: 'Art only' })).toEqual({ id: 9, name: 'Art only' })
    await updateToolProfile('plex_reset_posters', 9, { settings: { kinds: ['logo'], posterflow_only: true }, is_default: true })
    requests.answer = { success: true }
    expect(await deleteToolProfile('plex_reset_posters', 9)).toBeUndefined()

    expect(requests.sent).toEqual([
      { call: 'put /api/tools/plex_reset_posters/profiles/9', body: { name: 'Art only' } },
      { call: 'put /api/tools/plex_reset_posters/profiles/9', body: { settings: { kinds: ['logo'], posterflow_only: true }, is_default: true } },
      { call: 'delete /api/tools/plex_reset_posters/profiles/9', body: undefined },
    ])
  })

  it('reads and changes the items carrying a tag by instance and tag', async () => {
    requests.answer = { instance: 'Radarr 4k', tag: 'rename-ignore', items: [] }
    expect(await getRenameTagged('radarr_rename', 'Radarr 4k', 'rename-ignore')).toEqual({ instance: 'Radarr 4k', tag: 'rename-ignore', items: [] })
    requests.answer = { success: true, added: 1, removed: 2 }
    expect(await saveRenameTagged('radarr_rename', { instance: 'Radarr 4k', tag: 'rename-ignore', add: [3], remove: [1, 2] })).toEqual({ success: true, added: 1, removed: 2 })

    expect(requests.sent).toEqual([
      { call: 'get /api/tools/radarr_rename/tagged?instance=Radarr+4k&tag=rename-ignore', body: undefined },
      { call: 'put /api/tools/radarr_rename/tagged', body: { instance: 'Radarr 4k', tag: 'rename-ignore', add: [3], remove: [1, 2] } },
    ])
  })

  it('reads an instance\'s titles and filter choices by instance', async () => {
    requests.answer = { instance: 'Sonarr & Co', items: [] }
    expect(await getArrTitles('sonarr_upgrade', 'Sonarr & Co')).toEqual({ instance: 'Sonarr & Co', items: [] })
    requests.answer = { instance: 'Sonarr & Co', tags: [], quality_profiles: [] }
    expect(await getArrOptions('sonarr_upgrade', 'Sonarr & Co')).toEqual({ instance: 'Sonarr & Co', tags: [], quality_profiles: [] })

    expect(requests.sent).toEqual([
      { call: 'get /api/tools/sonarr_upgrade/titles?instance=Sonarr+%26+Co', body: undefined },
      { call: 'get /api/tools/sonarr_upgrade/arr-options?instance=Sonarr+%26+Co', body: undefined },
    ])
  })

  it('reads, saves and checks the Plex Metadata folders', async () => {
    requests.answer = { instances: ['plex-1'], paths: {} }
    expect(await getPlexMetadataPaths()).toEqual({ instances: ['plex-1'], paths: {} })
    requests.answer = { success: true, paths: { 'plex-1': '/meta' } }
    expect(await savePlexMetadataPaths({ 'plex-1': '/meta/' })).toEqual({ success: true, paths: { 'plex-1': '/meta' } })
    requests.answer = { ok: true, reason: 'Found the Metadata folder.', verified_title: null }
    expect(await checkPlexMetadataPath('plex-1', '/meta')).toEqual({ ok: true, reason: 'Found the Metadata folder.', verified_title: null })

    expect(requests.sent).toEqual([
      { call: 'get /api/tools/plex-metadata-paths', body: undefined },
      { call: 'put /api/tools/plex-metadata-paths', body: { paths: { 'plex-1': '/meta/' } } },
      { call: 'post /api/tools/plex-metadata-paths/check', body: { instance: 'plex-1', path: '/meta' } },
    ])
  })
})
