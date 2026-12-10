import { describe, expect, it } from 'vitest'
import { formatJobTitle, formatJobType } from '../../src/api/client'

describe('job titles', () => {
  it('names a job by its label', () => {
    expect(formatJobType('asset_renamer')).toBe('Asset Renamer')
    expect(formatJobTitle({ job_type: 'workflow' })).toBe('Workflow')
  })

  it('names what a sync run ran on', () => {
    expect(formatJobTitle({ job_type: 'sync_one', target: 'My Drive' })).toBe('Poster Drive Sync: My Drive')
    expect(formatJobTitle({ job_type: 'sync_all', target: 'all 3 drives' })).toBe('Poster Drive Sync: all 3 drives')
    expect(formatJobTitle({ job_type: 'artwork_sync', target: 'My Art' })).toBe('Artwork Drive Sync: My Art')
  })

  it('keeps the full label of a sync run saved without a target', () => {
    expect(formatJobTitle({ job_type: 'sync_all', target: null })).toBe('Poster Drive Sync (All)')
  })

  it('shows a name it does not know as it is', () => {
    expect(formatJobTitle({ job_type: 'Rename' })).toBe('Rename')
  })
})
