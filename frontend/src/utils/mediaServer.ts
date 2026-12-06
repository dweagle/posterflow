import { getJellyfinLibraries, getPlexLibraries, getTofaLibraries, testJellyfin, testPlex, testTofa } from '../api/client'

export type MediaServerType = 'plex' | 'jellyfin' | 'tofa'

const TYPE_LABELS: Record<MediaServerType, string> = { plex: 'Plex', jellyfin: 'Jellyfin', tofa: 'Tofa' }

// The Server Type picker's options, in the order shown
export const MEDIA_SERVER_TYPES = (Object.keys(TYPE_LABELS) as MediaServerType[]).map(value => ({ value, label: TYPE_LABELS[value] }))

// Minimal structural shape — Settings and the Setup Wizard each declare their own ServerInstance
export interface MediaServerInstanceLike {
  url: string
  api_key: string
  type?: string
}

export const instanceServerType = (instance: { type?: string }): MediaServerType =>
  instance.type === 'jellyfin' || instance.type === 'tofa' ? instance.type : 'plex'

export const testMediaServerConnection = (instance: MediaServerInstanceLike) => {
  const type = instanceServerType(instance)
  if (type === 'jellyfin') return testJellyfin(instance.url, instance.api_key)
  if (type === 'tofa') return testTofa(instance.url, instance.api_key)
  return testPlex(instance.url, instance.api_key)
}

export const fetchMediaServerLibraries = (instance: MediaServerInstanceLike) => {
  const type = instanceServerType(instance)
  if (type === 'jellyfin') return getJellyfinLibraries(instance.url, instance.api_key)
  if (type === 'tofa') return getTofaLibraries(instance.url, instance.api_key)
  return getPlexLibraries(instance.url, instance.api_key)
}

// Swap a default-looking instance name ("Plex", "Jellyfin 2") to the newly selected
// type's default, numbered against the sibling names ("Jellyfin", then "Jellyfin 2", ...);
// user-entered names are left alone
export const defaultNameForType = (currentName: string, nextType: MediaServerType, takenNames: string[] = []): string => {
  const match = currentName.trim().match(/^(Plex|Jellyfin|Tofa)( \d+)?$/i)
  if (!match) return currentName
  const label = TYPE_LABELS[nextType]
  const taken = new Set(takenNames.map(name => name.trim().toLowerCase()))
  if (!taken.has(label.toLowerCase())) return label
  let n = 2
  while (taken.has(`${label.toLowerCase()} ${n}`)) n += 1
  return `${label} ${n}`
}

// An item's source is a media server ('plex'/'jellyfin'/'tofa') rather than an arr or a manual entry
export const isMediaServerSource = (source: string | null | undefined): boolean =>
  source === 'plex' || source === 'jellyfin' || source === 'tofa'

// "Matched" badge tooltips: the dynamic form when the item carries its source
// (a media server; absent = arr), the generic form where no source is plumbed
export const matchedByIdTooltip = (source: string | null | undefined): string =>
  isMediaServerSource(source)
    ? 'Matched from your media server metadata by id'
    : 'Matched from your Radarr/Sonarr metadata by id'

export const MATCHED_BY_ID_GENERIC = 'Matched by id from your Radarr/Sonarr or media-server metadata'

export const TOFA_KEY_HELP = 'Create one in Tofa under Settings → API keys. Choose Full admin or Metadata and artwork edits.'

// Card copy shared by SettingsMediaSection and SetupWizard so the two never drift
export const MEDIA_SERVER_COPY: Record<
  MediaServerType,
  { namePlaceholder: string; urlLabel: string; urlPlaceholder: string; keyLabel: string; missingFieldsToast: string }
> = {
  plex: {
    namePlaceholder: 'e.g., Plex Main, Plex 4K',
    urlLabel: 'Plex URL',
    urlPlaceholder: 'http://localhost:32400',
    keyLabel: 'Plex Token',
    missingFieldsToast: 'Please enter both URL and Token',
  },
  jellyfin: {
    namePlaceholder: 'e.g., Jellyfin Main',
    urlLabel: 'Jellyfin URL',
    urlPlaceholder: 'http://localhost:8096',
    keyLabel: 'API Key',
    missingFieldsToast: 'Please enter both URL and API Key',
  },
  tofa: {
    namePlaceholder: 'e.g., Tofa Main',
    urlLabel: 'Tofa URL',
    urlPlaceholder: 'http://localhost:33333',
    keyLabel: 'API Key',
    missingFieldsToast: 'Please enter both URL and API Key',
  },
}
