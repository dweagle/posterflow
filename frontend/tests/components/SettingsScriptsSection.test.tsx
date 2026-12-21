import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import SettingsScriptsSection from '../../src/components/settings/SettingsScriptsSection'
import { saveHooks } from '../../src/api/scripts'

const hook = (label: string) => ({ enabled: false, script: '', run_when: 'always', trigger_on: 'always', label })

vi.mock('../../src/api/scripts', () => ({
  getHooks: vi.fn(async () => ({
    hooks: { sync_all: hook('Poster Drive Sync (All)'), overlays: hook('Overlays'), a_new_job: hook('A New Job') },
    scripts_dir: '/config/scripts',
  })),
  getAvailableScripts: vi.fn(async () => ({ scripts: ['notify.sh'], scripts_dir: '/config/scripts' })),
  getScriptLogging: vi.fn(async () => ({ enabled: true })),
  setScriptLogging: vi.fn(),
  saveHooks: vi.fn(async () => ({ message: 'ok' })),
}))

describe('SettingsScriptsSection', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows a row for every hook the backend sends, in its order', async () => {
    const { container } = render(<SettingsScriptsSection showToast={() => {}} />)
    await screen.findByText('Overlays')
    const labels = [...container.querySelectorAll('.scripts-job-label')].map((el) => el.textContent)
    expect(labels).toEqual(['Poster Drive Sync (All)', 'Overlays', 'A New Job'])
  })

  it('lists the same choices in the two dropdowns of every row', async () => {
    const { container } = render(<SettingsScriptsSection showToast={() => {}} />)
    await screen.findByText('Overlays')
    const choices = (select: Element) => [...select.querySelectorAll('option')].map((option) => [option.value, option.textContent])
    const rows = [...container.querySelectorAll('.scripts-table-row:not(.scripts-table-row--header)')]
    expect(rows).toHaveLength(3)
    for (const row of rows) {
      const [, runWhen, triggerOn] = row.querySelectorAll('select')
      expect(choices(runWhen)).toEqual([['always', 'Always'], ['scheduled', 'Scheduled only'], ['manual', 'Manual only']])
      expect(choices(triggerOn)).toEqual([['always', 'Always'], ['success', 'Success only'], ['failure', 'Failure only']])
    }
  })

  it('saves every hook it shows', async () => {
    const { container } = render(<SettingsScriptsSection showToast={() => {}} />)
    await screen.findByText('Overlays')
    fireEvent.click(container.querySelectorAll('.scripts-table-row input[type="checkbox"]')[1])
    fireEvent.click(screen.getByTitle('Save the edits on this page'))
    await waitFor(() => expect(saveHooks).toHaveBeenCalledTimes(1))
    const sent = vi.mocked(saveHooks).mock.calls[0][0]
    expect(Object.keys(sent)).toEqual(['sync_all', 'overlays', 'a_new_job'])
    expect(sent.overlays).toEqual({ enabled: true, script: '', run_when: 'always', trigger_on: 'always' })
  })
})
