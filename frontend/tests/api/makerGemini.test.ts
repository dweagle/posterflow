import { describe, expect, it } from 'vitest'
import {
  deleteKeptGeminiImage,
  geminiFileUrl,
  getGeminiPrompts,
  getKeptGeminiImages,
  keepGeminiImage,
  runGeminiImageEdit,
} from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

const REF = 'gemini:tmdb-550/poster-0123456789ab.jpg'
const tile = {
  ref: REF, role: 'poster', source: 'tvdb', season: 2, operation: 'remove_text', width: 2000, height: 3000,
  download_name: 'Fight Club (1999) {tmdb-550} - Season 2 - textless.jpg',
  url_full: '/api/maker-tools/gemini-image/file?ref=gemini%3Atmdb-550%2Fposter-0123456789ab.jpg',
  url_thumb: '/api/maker-tools/gemini-image/file?ref=gemini%3Atmdb-550%2Fposter-0123456789ab.jpg',
}

describe('what the Gemini image calls send', () => {
  it('asks for the built-in prompts', async () => {
    const prompts = { remove_text: { detailed: 'Long.', simple: 'Short.' }, extract_logo: { detailed: 'Long logo.', simple: 'Short logo.' } }
    requests.answer = prompts
    expect(await getGeminiPrompts()).toEqual(prompts)

    expect(requests.sent).toEqual([{ call: 'get /api/maker-tools/gemini-image/prompts', body: undefined }])
  })

  it('sends an edit with the title, the choices and a five minute limit', async () => {
    const result = {
      operation: 'remove_text', ref: REF, file_url: tile.url_full, image_base64: 'aGk=', mime_type: 'image/jpeg', width: 2000, height: 3000,
      output_width: 1365, output_height: 2048, model: 'gemini-nano-banana-3', image_size: '4K', elapsed_seconds: 12.3,
      filename: 'Fight Club (1999) {tmdb-550} {imdb-tt0137523} - Season 2 - textless.jpg',
    }
    requests.answer = result
    const item = { title: 'Fight Club', media_type: 'movie', year: '1999', tmdb_id: 550, tvdb_id: 9, imdb_id: 'tt0137523' }
    const choices = { operation: 'remove_text' as const, imageSize: '4K' as const, model: 'gemini-nano-banana-3' as const, prompt: 'No text.', season: 2, source: 'tvdb' as const }
    expect(await runGeminiImageEdit(item, '/p.jpg', 'poster', choices)).toEqual(result)

    expect(requests.sent).toEqual([{
      call: 'post /api/maker-tools/gemini-image',
      body: {
        path: '/p.jpg', operation: 'remove_text', role: 'poster', source: 'tvdb', image_size: '4K', model: 'gemini-nano-banana-3', prompt: 'No text.',
        title: 'Fight Club', media_type: 'movie', year: 1999, tmdb_id: 550, tvdb_id: 9, imdb_id: 'tt0137523', season: 2,
      },
      timeout: 300000,
    }])
  })

  it('leaves out of an edit what the title and the choices do not have', async () => {
    const item = { title: 'Dune', media_type: 'movie', year: null, tmdb_id: null, tvdb_id: null, imdb_id: null }
    await runGeminiImageEdit(item, 'https://img.example/b.jpg', 'background', { operation: 'extract_logo', imageSize: '2K', model: 'gemini-nano-banana-2.1', prompt: '', season: null, source: 'apple' })

    expect(requests.sent).toEqual([{
      call: 'post /api/maker-tools/gemini-image',
      body: {
        path: 'https://img.example/b.jpg', operation: 'extract_logo', role: 'background', source: 'apple', image_size: '2K', model: 'gemini-nano-banana-2.1',
        title: 'Dune', media_type: 'movie',
      },
      timeout: 300000,
    }])
  })

  it('keeps a result by its ref', async () => {
    requests.answer = tile
    expect(await keepGeminiImage(REF)).toEqual(tile)

    expect(requests.sent).toEqual([{ call: 'post /api/maker-tools/gemini-image/keep', body: { ref: REF } }])
  })

  it('asks for a title\'s kept results by its title and the ids it has', async () => {
    requests.answer = [tile]
    expect(await getKeptGeminiImages({ title: 'Fight Club & Co', tmdb_id: 550, tvdb_id: 9 })).toEqual([tile])
    await getKeptGeminiImages({ title: 'Dune: Part Two', tmdb_id: 693134 })
    await getKeptGeminiImages({ title: 'Educating', tmdb_id: null, tvdb_id: 252106 })
    await getKeptGeminiImages({ title: '', tmdb_id: 0, tvdb_id: 0 })

    expect(requests.sent).toEqual([
      { call: 'get /api/maker-tools/gemini-image/kept?title=Fight+Club+%26+Co&tmdb_id=550&tvdb_id=9', body: undefined },
      { call: 'get /api/maker-tools/gemini-image/kept?title=Dune%3A+Part+Two&tmdb_id=693134', body: undefined },
      { call: 'get /api/maker-tools/gemini-image/kept?title=Educating&tvdb_id=252106', body: undefined },
      { call: 'get /api/maker-tools/gemini-image/kept?title=', body: undefined },
    ])
  })

  it('removes a kept result by its ref', async () => {
    requests.answer = { deleted: true }
    expect(await deleteKeptGeminiImage(REF)).toEqual({ deleted: true })

    expect(requests.sent).toEqual([{ call: 'delete /api/maker-tools/gemini-image/kept?ref=gemini%3Atmdb-550%2Fposter-0123456789ab.jpg', body: undefined }])
  })

  it('writes the address of a result\'s file itself, as a view or as a download', () => {
    expect(geminiFileUrl(REF)).toBe('/api/maker-tools/gemini-image/file?ref=gemini%3Atmdb-550%2Fposter-0123456789ab.jpg')
    expect(geminiFileUrl(REF, true)).toBe('/api/maker-tools/gemini-image/file?ref=gemini%3Atmdb-550%2Fposter-0123456789ab.jpg&download=1')
  })
})
