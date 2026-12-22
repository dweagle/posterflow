import { describe, expect, it } from 'vitest'
import { getAvailableScripts, getHooks, getScriptLogging, saveHooks, setScriptLogging } from '../../src/api/scripts'
import { recordRequests } from './sentRequests'

const HOOK = { enabled: true, script: 'notify.sh', run_when: 'scheduled', trigger_on: 'failure' } as const

const requests = recordRequests()
const calls = () => requests.sent.map((sent) => sent.call)
const bodies = () => requests.sent.map((sent) => sent.body)

describe('what the script calls send', () => {
  it('reads the scripts and the hooks, and saves the hooks it is given', async () => {
    const scripts = { scripts: ['notify.sh'], scripts_dir: '/config/scripts' }
    requests.answer = scripts
    expect(await getAvailableScripts()).toEqual(scripts)

    const settings = { hooks: { sync_one: { ...HOOK, label: 'Poster Drive Sync (One Drive)' } }, scripts_dir: '/config/scripts' }
    requests.answer = settings
    expect(await getHooks()).toEqual(settings)

    const saved = { message: 'Hooks saved', hooks: { sync_one: HOOK } }
    requests.answer = saved
    expect(await saveHooks({ sync_one: HOOK })).toEqual(saved)

    expect(calls()).toEqual(['get /api/scripts/available', 'get /api/scripts/hooks', 'put /api/scripts/hooks'])
    expect(bodies()).toEqual([undefined, undefined, { hooks: { sync_one: HOOK } }])
  })

  it('reads and switches the logging of script output', async () => {
    requests.answer = { enabled: true }
    expect(await getScriptLogging()).toEqual({ enabled: true })

    requests.answer = { enabled: false }
    expect(await setScriptLogging(false)).toEqual({ enabled: false })
    await setScriptLogging(true)

    expect(calls()).toEqual(['get /api/scripts/logging', 'put /api/scripts/logging', 'put /api/scripts/logging'])
    expect(bodies()).toEqual([undefined, { enabled: false }, { enabled: true }])
  })
})
