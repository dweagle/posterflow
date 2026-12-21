import { describe, expect, it } from 'vitest'
import { getAssetUploadInstanceMap, saveAssetUploadInstanceMap } from '../../src/api/assetUpload'
import {
  getAppriseNotificationConfig,
  getArtworkGdriveStoragePath,
  getBackupStorage,
  getDiscordNotificationConfig,
  getGdriveStoragePath,
  getPlexLibraryConfigs,
  getSettings,
  getTimezones,
  revealSensitiveSetting,
  saveAppriseNotificationConfig,
  saveArtworkGdriveStoragePath,
  saveBackupStorage,
  saveDiscordNotificationConfig,
  saveGdriveStoragePath,
  savePlexLibraryConfig,
  saveSettings,
  testAppriseNotification,
  testDiscordNotification,
} from '../../src/api/settings'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const DISCORD_FEATURE = {
  enabled: true, on_success: true, on_error: true, include_summary: true, include_details: false,
  webhook_url: '', mention: '<@7>', mention_on_error: true, mention_on_success: false, mention_on_info: true,
}
const DISCORD = {
  enabled: true, webhook_url: '***masked***', mention: '<@&5>', mention_on_error: true, mention_on_success: false, mention_on_info: true,
  features: { sync: DISCORD_FEATURE },
}
const APPRISE = {
  enabled: true, urls: 'json://a/x',
  features: { sync: { enabled: true, on_success: true, on_error: false, include_summary: true, include_details: true, urls: '', tags: 'urgent' } },
}

describe('what the settings calls send', () => {
  it('reads and saves settings by name', async () => {
    requests.answer = { poster_destination: 'remote:posters' }
    expect(await getSettings()).toEqual(requests.answer)
    requests.answer = ['UTC', 'America/New_York']
    expect(await getTimezones()).toEqual(requests.answer)
    requests.answer = { message: 'Settings saved', count: 2 }
    expect(await saveSettings({ poster_destination: 'remote:posters', timezone: 'UTC' })).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/', body: undefined },
      { call: 'get /api/settings/timezones', body: undefined },
      { call: 'post /api/settings/bulk', body: { poster_destination: 'remote:posters', timezone: 'UTC' } },
    ])
  })

  it('asks for a hidden value with the request as it was handed over', async () => {
    requests.answer = { setting_key: 'tmdb_api_key', field: null, instance_name: null, value: 'real-key' }
    expect(await revealSensitiveSetting({ setting_key: 'tmdb_api_key' })).toEqual(requests.answer)
    await revealSensitiveSetting({ setting_key: 'plex_instances', field: 'api_key', instance_name: 'Plex', index: 0 })

    expect(requests.sent).toEqual([
      { call: 'post /api/settings/reveal', body: { setting_key: 'tmdb_api_key' } },
      { call: 'post /api/settings/reveal', body: { setting_key: 'plex_instances', field: 'api_key', instance_name: 'Plex', index: 0 } },
    ])
  })

  it('reads, saves and tests the Discord settings', async () => {
    requests.answer = { ...DISCORD, features: {} }
    expect(await getDiscordNotificationConfig()).toEqual(requests.answer)
    requests.answer = { message: 'Discord notification settings saved' }
    expect(await saveDiscordNotificationConfig(DISCORD)).toEqual(requests.answer)
    requests.answer = { success: true, message: 'Discord test notification sent successfully' }
    expect(await testDiscordNotification(DISCORD)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/notifications/discord', body: undefined },
      { call: 'post /api/settings/notifications/discord', body: DISCORD },
      { call: 'post /api/settings/notifications/discord/test', body: DISCORD },
    ])
  })

  it('reads, saves and tests the Apprise settings', async () => {
    requests.answer = { ...APPRISE, features: {} }
    expect(await getAppriseNotificationConfig()).toEqual(requests.answer)
    requests.answer = { message: 'Apprise notification settings saved' }
    expect(await saveAppriseNotificationConfig(APPRISE)).toEqual(requests.answer)
    requests.answer = { success: true, message: 'Apprise test notification sent to 1 service' }
    expect(await testAppriseNotification(APPRISE)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/notifications/apprise', body: undefined },
      { call: 'post /api/settings/notifications/apprise', body: APPRISE },
      { call: 'post /api/settings/notifications/apprise/test', body: APPRISE },
    ])
  })

  it('reads the saved libraries and saves one server\'s', async () => {
    const config = { instance_name: 'plex', libraries: [{ title: 'Movies', key: 1, type: 'movie' as const, enabled: true }, { title: 'Shows', key: 'b2', type: 'show' as const, enabled: false }] }
    requests.answer = { configs: [config] }
    expect(await getPlexLibraryConfigs()).toEqual(requests.answer)
    requests.answer = { message: 'Library configuration saved', instance: 'plex' }
    expect(await savePlexLibraryConfig(config)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/plex-libraries', body: undefined },
      { call: 'post /api/settings/plex-libraries', body: config },
    ])
  })

  it('reads the upload routing map and saves it whole', async () => {
    const map = { 'Radarr-4K': [{ plex_instance: 'Main', library_key: '3' }] }
    requests.answer = { map }
    expect(await getAssetUploadInstanceMap()).toEqual(requests.answer)
    requests.answer = { message: 'Instance routing map saved', map }
    expect(await saveAssetUploadInstanceMap(map)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/asset-upload-instance-map', body: undefined },
      { call: 'post /api/settings/asset-upload-instance-map', body: { map } },
    ])
  })

  it('reads and saves the poster, artwork and backup folders', async () => {
    requests.answer = { path: '', default_path: '/config/posters/gdrive', is_docker: true }
    expect(await getGdriveStoragePath()).toEqual(requests.answer)
    expect(await getArtworkGdriveStoragePath()).toEqual(requests.answer)
    requests.answer = { path: '/data/posters' }
    expect(await saveGdriveStoragePath('/data/posters')).toEqual(requests.answer)
    expect(await saveArtworkGdriveStoragePath('/data/artwork')).toEqual(requests.answer)
    requests.answer = { path: '', retention: 7, default_path: '/config/backups', is_docker: true }
    expect(await getBackupStorage()).toEqual(requests.answer)
    requests.answer = { path: '/data/backups', retention: 3, default_path: '/config/backups' }
    expect(await saveBackupStorage('/data/backups', 3)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/settings/gdrive-storage', body: undefined },
      { call: 'get /api/settings/artwork-gdrive-storage', body: undefined },
      { call: 'post /api/settings/gdrive-storage', body: { path: '/data/posters' } },
      { call: 'post /api/settings/artwork-gdrive-storage', body: { path: '/data/artwork' } },
      { call: 'get /api/settings/backup-storage', body: undefined },
      { call: 'post /api/settings/backup-storage', body: { path: '/data/backups', retention: 3 } },
    ])
  })
})
