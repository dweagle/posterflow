import client, { downloadFile, getData, postData } from './http'
import type {
  OverlayBorderChoice, OverlayDefinition, OverlayField, OverlayFont, OverlayImage, OverlayImageList, OverlayPlacement, OverlayRuleField, OverlayRuleValue,
  OverlayRunRequest, OverlaysConfig as SavedOverlaysConfig, OverlayTypeConfig, OverlayTypeInfo,
} from './generated/apiTypes'
import { api } from './typedApi'
import type { Narrowed, Plain } from './typedApi'

// The overlay types, their fields and the saved settings are the backend's own models: each one's fields are explained there
// (backend/api/overlay_models.py).
export type { OverlayBorderChoice, OverlayDefinition, OverlayField, OverlayFont, OverlayImage, OverlayImageList, OverlayPlacement, OverlayRuleField, OverlayRuleValue, OverlayTypeConfig, OverlayTypeInfo }

// One value of a condition. What an Arr instance or a media server holds may name it:
// that instance's tag, that server's label ('' or unset = any of them).
export interface OverlayRulePart {
  value: string | number
  instance?: string
}

export interface OverlayRule extends OverlayRulePart {
  field: string
  op: string
  // More values: the comparison holds when it holds for any one of them (a negative one,
  // "is not" or "does not contain", when it holds for none).
  also?: OverlayRulePart[]
  // A chart's region, as a two-letter country code ('' or unset = TMDB's own chart).
  region?: string
}

// One badge of a custom overlay. A poster gets the heaviest badge whose conditions it matches.
export interface OverlayBadgeRow {
  id: string
  name: string
  enabled: boolean
  text: string
  // The id of the uploaded picture ('' = none yet).
  image: string
  // Its own size: an image's width or a wording's text size, in px of a 1000x1500 poster. 0 = the overlay's.
  size?: number
  // A wording's own text color ('#RRGGBB', or '#RRGGBBAA' with an opacity). Unset = the overlay's.
  color?: string
  weight: number
  // 'all' or 'any' of the conditions must hold.
  match: string
  rules: OverlayRule[]
}

// What an overlay badges: posters (measured in 1000x1500) or episode cards (1920x1080).
export type OverlayCanvas = OverlayDefinition['canvas']

// The saved settings, as the page keeps and saves them.
export type OverlaysConfig = Plain<SavedOverlaysConfig>

export const getOverlayTypes = async () => api('GET /api/overlays/types')

export const getOverlaysConfig = async () => api('GET /api/overlays/config')

export const saveOverlaysConfig = async (config: OverlaysConfig) => api('POST /api/overlays/config', { body: config })

export const getOverlayFonts = async () => api('GET /api/overlays/fonts')


export const canvasOf = (overlay: { canvas?: OverlayCanvas } | null | undefined): OverlayCanvas => (overlay?.canvas === 'card' ? 'card' : 'poster')

export interface OverlayPreviewResult {
  blob: Blob
  // Badge rectangle in the canvas's own space (all zeros when nothing was drawn).
  rect: { x: number; y: number; w: number; h: number }
  text: string
  // The other layers that drew a badge, with their rectangles, so those can be dragged too.
  // `id` is the one the layer was sent with (its type when it had none).
  layers: { type: string; id: string; rect: { x: number; y: number; w: number; h: number } }[]
}

export type OverlayPreviewBase = 'plain' | 'bordered'

// Another enabled overlay drawn under the one being edited, so the preview shows where every badge sits.
export interface OverlayPreviewLayer {
  type: string
  variant: string
  placement: OverlayPlacement
  options: Record<string, unknown>
  // Tells the layers of one type apart (several custom overlays). Unset = the type's key.
  id?: string
  // The layer's name on its drag handle. Unset = its type's label.
  label?: string
}

export const fetchOverlayPreview = async (params: {
  type: string
  variant: string
  placement: OverlayPlacement
  options: Record<string, unknown>
  // false: the overlay being edited is switched off; only the other layers are drawn.
  enabled?: boolean
  // 'bordered' renders the sample poster through the saved border settings first.
  base?: OverlayPreviewBase
  // With 'bordered': the key of the holiday or border rule whose border the sample gets.
  border?: string
  // 'card' draws the sample episode card instead of the sample poster.
  canvas?: OverlayCanvas
  others?: OverlayPreviewLayer[]
}): Promise<OverlayPreviewResult> => {
  const resp = await client.post('/api/overlays/preview', params, { responseType: 'blob' })
  const raw = String(resp.headers?.['x-overlay-rect'] ?? '0,0,0,0')
  const [x, y, w, h] = raw.split(',').map((v) => parseInt(v, 10) || 0)
  // The badge's text arrives percent-encoded (a header carries plain ASCII only).
  const encoded = String(resp.headers?.['x-overlay-text'] ?? '')
  let text = encoded
  try { text = decodeURIComponent(encoded) } catch { /* not encoded: use it as it is */ }
  let layers: OverlayPreviewResult['layers'] = []
  try {
    const parsed = JSON.parse(String(resp.headers?.['x-overlay-layers'] ?? '[]')) as { type: string; id?: string; rect: number[] }[]
    layers = parsed.map((l) => ({ type: l.type, id: l.id || l.type, rect: { x: l.rect[0], y: l.rect[1], w: l.rect[2], h: l.rect[3] } }))
  } catch { /* an older server: nothing else to drag */ }
  return { blob: resp.data as Blob, rect: { x, y, w, h }, text, layers }
}

// mode 'restore' uploads every badged item's clean poster again, whether overlays are on or off.
export const runOverlays = async (options?: Narrowed<OverlayRunRequest, { mode?: 'full' | 'incremental' | 'rebuild' | 'restore' }>) =>
  api('POST /api/overlays/run', { body: options ?? {} })

// ── image badges (one PNG per key, per set; a custom file replaces the bundled one) ──

// A type names its own sets (white/color, compact/standard, or a single default one). With no
// set given the server uses the type's first set.
export type OverlayImageSet = string

const setParams = (set?: OverlayImageSet) => (set ? { set } : {})

export const getOverlayImages = async (type: string, set?: OverlayImageSet) =>
  api('GET /api/overlays/images/{type_key}', { path: { type_key: type }, query: { set: set || undefined } })

export const fetchOverlayImage = async (type: string, key: string, set?: OverlayImageSet): Promise<Blob> =>
  getData<Blob>(`/api/overlays/images/${encodeURIComponent(type)}/${encodeURIComponent(key)}`, { params: setParams(set), responseType: 'blob' })

export const uploadOverlayImage = async (type: string, key: string, file: File, set?: OverlayImageSet): Promise<{ success: boolean; type: string; key: string; set: OverlayImageSet; custom: boolean; width: number; height: number }> => {
  const formData = new FormData()
  formData.append('file', file)
  return postData(`/api/overlays/images/${encodeURIComponent(type)}/${encodeURIComponent(key)}`, formData, { params: setParams(set), headers: { 'Content-Type': 'multipart/form-data' } })
}

export const deleteOverlayImage = async (type: string, key: string, set?: OverlayImageSet) =>
  api('DELETE /api/overlays/images/{type_key}/{key}', { path: { type_key: type, key }, query: { set: set || undefined } })

// ── a custom overlay's own picture: every upload gets a new id, which the overlay's option holds ──

export const uploadCustomBadge = async (file: File): Promise<{ success: boolean; id: string; width: number; height: number }> => {
  const formData = new FormData()
  formData.append('file', file)
  return postData('/api/overlays/badges', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
}

export const fetchCustomBadge = async (id: string): Promise<Blob> => {
  const resp = await client.get(`/api/overlays/badges/${encodeURIComponent(id)}`, { responseType: 'blob' })
  return resp.data as Blob
}

// The values there are to pick from for a condition's field: the Arrs' tags instance by
// instance, what the given libraries ("instance:key") hold, TMDB's lists, or TMDB's keywords
// that fit `q`. `unreachable` names the sources that did not answer.
export const getRuleValues = async (field: string, ask: { libraries?: string[]; q?: string } = {}) =>
  api('GET /api/overlays/rule-values/{field}', { path: { field }, query: { libraries: ask.libraries?.length ? ask.libraries.join(',') : undefined, q: ask.q || undefined } })

// ── sharing overlays: an export is one zip that another Posterflow reads back ──

// What can go along with the overlays: per type, how many of its images the user replaced.
export const getOverlayExportOptions = async () => api('GET /api/overlays/export/options')

// Download the saved overlays picked (their place in the settings), with the replaced images of `imageTypes`.
export const exportOverlays = async (picks: { type: string; index: number }[], imageTypes: string[] = []): Promise<void> => {
  const params = new URLSearchParams({ overlays: picks.map((p) => `${p.type}:${p.index}`).join(',') })
  if (imageTypes.length) params.set('images', imageTypes.join(','))
  await downloadFile(`/api/overlays/export?${params.toString()}`, { fallbackName: 'posterflow-overlays.zip' })
}

export interface OverlayImportItem {
  index: number  // its place in the file
  type: string
  type_label: string
  name: string
  badges: number | null  // a custom overlay's badges; null for the other types
  images: number
  missing_images: number
  notes: string[]
}

// A built-in type's replaced images that the file carries; `replaces` = how many the user also replaced here.
export interface OverlayImportImages {
  type: string
  label: string
  noun: string
  count: number
  replaces: number
}

export interface OverlayImportContents {
  file: string
  overlays: OverlayImportItem[]
  images: OverlayImportImages[]
  unknown: number  // overlays this version cannot read (a type it does not have)
}

export interface OverlayImportResult {
  success: boolean
  overlays: { type: string; overlay: OverlayDefinition }[]
  images: Record<string, number>
}

const fileForm = (file: File, fields: Record<string, string> = {}) => {
  const formData = new FormData()
  formData.append('file', file)
  Object.entries(fields).forEach(([key, value]) => formData.append(key, value))
  return formData
}

// What a file holds. Nothing is stored.
export const readOverlayImport = async (file: File): Promise<OverlayImportContents> =>
  postData('/api/overlays/import/read', fileForm(file), { headers: { 'Content-Type': 'multipart/form-data' } })

// The overlays picked come back switched off, for the page to add and save. The images of `imageTypes` are stored at once.
export const importOverlays = async (file: File, picks: number[], imageTypes: string[] = []): Promise<OverlayImportResult> =>
  postData('/api/overlays/import', fileForm(file, { overlays: picks.join(','), images: imageTypes.join(',') }), { headers: { 'Content-Type': 'multipart/form-data' } })
