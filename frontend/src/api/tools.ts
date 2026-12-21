import type {
  ArrFilterOptions, ArrOptionCount, ArrRenameSettings, ArrTaggedItem, ArrTaggedItems, ArrTagsChanged, ArrTitle, ArrTitles, ArrUpgradeSettings, PlexImageResetSettings,
  PlexMetadataPathFound, PlexMetadataPathRefused, PlexMetadataPaths, PlexMetadataPathsSaved, ToolCatalog, ToolGroup, ToolInfo, ToolProfileSchema, ToolRunQueued,
} from './generated/apiTypes'
import { api } from './typedApi'

// Display names for the image kinds a cleanup or reset tool can be limited to.
export const KIND_LABELS: Record<string, string> = { poster: 'Posters', background: 'Backgrounds', logo: 'Logos', squareart: 'Square art', card: 'Episode cards' }

// Sonarr/Radarr rename and upgrade search settings, one set per instance. The backend's own lists say what each may hold.
export type { ArrRenameSettings, ArrUpgradeSettings }
export type ArrRenameScope = ArrRenameSettings['scope'] // tba: Sonarr only
export type ArrUpgradeMode = ArrUpgradeSettings['mode'] // all: every monitored item that is out; the others: that Wanted list
export type ArrUpgradeUnit = ArrUpgradeSettings['search_unit'] // Sonarr only
export type ArrUpgradeMonitored = ArrUpgradeSettings['monitored'] // Radarr only: Sonarr's own series and season searches refuse what is not monitored

// Settings as a page edits them, whichever tool they are for: the image kinds of a cleanup or reset (a reset may keep to
// Posterflow's own images), or the rename or upgrade search settings of one arr instance.
export type ToolSettings = Partial<PlexImageResetSettings> & Partial<ArrRenameSettings> & Partial<ArrUpgradeSettings>

// One named settings set of a tool. The Tools page edits one, a run or a schedule names one,
// and the default is what runs when none is named. An arr renamer or upgrader keeps a list of profiles,
// with a default of its own, for each instance: `instance` says whose a profile is (null for a tool with one list).
export type ToolProfile = ToolProfileSchema

// The profiles one list holds: the tool's own, or the ones of one instance.
export const profilesOf = (tool: Pick<ToolInfo, 'profiles'>, instance?: string | null): ToolProfile[] =>
  tool.profiles.filter((p) => (p.instance ?? null) === (instance ?? null))

// Does each instance of the tool keep profiles of its own?
export const hasInstanceProfiles = (tool: Pick<ToolInfo, 'profiles'>): boolean => tool.profiles.some((p) => p.instance != null)

// A tool with what its card shows, and one bundle of them per media server type with its configured servers.
export type { ToolGroup, ToolInfo }
export type ToolRunResult = ToolRunQueued

// What a tools schedule runs, for schedule cards: the tool's label, the one instance when the
// schedule is limited to it, the profile when its list has more than one (the stored one, or the
// default when none is stored or it is gone), and a dry-run mark. A schedule of every instance
// of an arr renamer names no profile: each instance runs its own default.
export function describeToolSchedule(jobConfig: string | null | undefined, tools: ToolInfo[]): string | null {
  try {
    const parsed = JSON.parse(String(jobConfig || '').trim() || '{}')
    const id = String(parsed?.tool_id || '')
    if (!id) return null
    const tool = tools.find((t) => t.id === id)
    const named = typeof parsed?.instance === 'string' && parsed.instance.trim() ? parsed.instance : null
    const profiles = tool && (named || !hasInstanceProfiles(tool)) ? profilesOf(tool, named && hasInstanceProfiles(tool) ? named : null) : []
    let profile = ''
    if (profiles.length > 1) {
      const chosen = profiles.find((p) => p.id === parsed?.profile_id) ?? profiles.find((p) => p.is_default) ?? profiles[0]
      profile = ` · ${chosen.name}`
    }
    const instance = named ? ` · ${named}` : ''
    return (tool?.label ?? id) + instance + profile + (parsed?.dry_run === true ? ' (dry run)' : '')
  } catch {
    return null
  }
}

export const getTools = async (): Promise<ToolCatalog> => api('GET /api/tools')

// One movie or series of an arr instance, marked when it carries a tag of an arr tool (cycle, search or ignore).
export type RenameTagItem = ArrTaggedItem

// The instance's whole library, in title order, read from the arr each time.
export const getRenameTagged = async (toolId: string, instance: string, tag: string): Promise<ArrTaggedItems> =>
  api('GET /api/tools/{tool_id}/tagged', { path: { tool_id: toolId }, query: { instance, tag } })

// Puts the tag on the items in `add` and takes it off those in `remove`, in the arr.
export const saveRenameTagged = async (toolId: string, change: { instance: string; tag: string; add: number[]; remove: number[] }): Promise<ArrTagsChanged> =>
  api('PUT /api/tools/{tool_id}/tagged', { path: { tool_id: toolId }, body: change })

// One movie or series of an arr instance, by its title.
export type { ArrTitle }

// The instance's whole library in title order, read from the arr each time, to try a title filter against.
export const getArrTitles = async (toolId: string, instance: string): Promise<ArrTitles> =>
  api('GET /api/tools/{tool_id}/titles', { path: { tool_id: toolId }, query: { instance } })

// A tag or a quality profile of an arr instance, with how many of its items carry or use it.
export type ArrOption = ArrOptionCount

// What an instance has to pick a filter from, read from the arr each time.
export const getArrOptions = async (toolId: string, instance: string): Promise<ArrFilterOptions> =>
  api('GET /api/tools/{tool_id}/arr-options', { path: { tool_id: toolId }, query: { instance } })

// Plex Metadata folder per Plex server (as Posterflow sees it): needed by the Plex cleanup
// tool and used by the overlay engine to tidy a bundle after each badge.
export const getPlexMetadataPaths = async (): Promise<PlexMetadataPaths> => api('GET /api/tools/plex-metadata-paths')

export const savePlexMetadataPaths = async (paths: Record<string, string>): Promise<PlexMetadataPathsSaved> =>
  api('PUT /api/tools/plex-metadata-paths', { body: { paths } })

export const checkPlexMetadataPath = async (instance: string, path: string): Promise<PlexMetadataPathFound | PlexMetadataPathRefused> =>
  api('POST /api/tools/plex-metadata-paths/check', { body: { instance, path } })

// Profiles. A new one starts from the settings given (the tool's defaults when none), in the
// list of `instance` for a tool that keeps profiles per instance.
export const createToolProfile = async (toolId: string, name: string, settings?: ToolSettings, instance?: string): Promise<ToolProfile> =>
  api('POST /api/tools/{tool_id}/profiles', { path: { tool_id: toolId }, body: { name, ...(settings ? { settings } : {}), ...(instance ? { instance } : {}) } })

export const updateToolProfile = async (
  toolId: string,
  profileId: number,
  updates: { name?: string; settings?: ToolSettings; is_default?: boolean },
): Promise<ToolProfile> => api('PUT /api/tools/{tool_id}/profiles/{profile_id}', { path: { tool_id: toolId, profile_id: profileId }, body: updates })

export const deleteToolProfile = async (toolId: string, profileId: number): Promise<void> => {
  await api('DELETE /api/tools/{tool_id}/profiles/{profile_id}', { path: { tool_id: toolId, profile_id: profileId } })
}

// A run gets a profile's saved settings (the default profile when none is named), or settings
// of its own when a page passes them (the Overlays page cleans posters only). A run of every
// instance of an arr renamer names the profile of each one in `profiles`.
export const runTool = async (
  id: string,
  options: { dry_run?: boolean; confirm?: boolean; profile_id?: number; settings?: ToolSettings; instance?: string; profiles?: Record<string, number> } = {},
): Promise<ToolRunResult> => api('POST /api/tools/{tool_id}/run', { path: { tool_id: id }, body: options })
