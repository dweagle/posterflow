import type { ComponentProps } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import FlowTab from '../../src/components/asset-manager/FlowTab'
import type { FlowConfig } from '../../src/api/client'

const mockGetOverlaysConfig = vi.fn()

vi.mock('../../src/api/overlays', () => ({
  getOverlaysConfig: (...args: unknown[]) => mockGetOverlaysConfig(...args),
}))

/**
 * The Sync Drives step covers two separate drive types. Artwork lives in its own table
 * with its own sync job, so before this the workflow synced poster drives only and then
 * organized artwork from whatever a manual sync last left on disk.
 */

const flowConfig = (
  sync: Partial<FlowConfig['sync_drives']> = {},
  detect: Partial<FlowConfig['detect_unmatched']> = {},
): FlowConfig =>
  ({
    idarr: { enabled: false, stop_on_error: false, scope_indices: [], sync_after_run: false },
    sync_drives: { enabled: true, stop_on_error: true, posters: true, artwork: true, ...sync },
    rename_assets: { enabled: true, stop_on_error: true },
    detect_unmatched: { enabled: true, stop_on_error: true, ...detect },
    border_replacer: { enabled: false, stop_on_error: true },
    asset_upload: { enabled: false, stop_on_error: false },
    cleanup_assets: { enabled: true, delete_unknown: false },
  }) as FlowConfig

function renderTab(overrides: Partial<ComponentProps<typeof FlowTab>> = {}) {
  const props: ComponentProps<typeof FlowTab> = {
    workflows: [],
    selectedWorkflowId: null,
    workflowName: '',
    flowConfig: flowConfig(),
    flowResult: null,
    hasUnsavedFlowChanges: false,
    saving: false,
    flowRunning: false,
    idarrSyncTargets: [],
    idarrShowInWorkflow: false,
    idarrScopeError: false,
    onSelectWorkflow: vi.fn(),
    onChangeWorkflowName: vi.fn(),
    onCreateWorkflow: vi.fn(),
    onDeleteWorkflow: vi.fn(),
    onSaveFlowConfig: vi.fn(),
    onCancelFlowConfig: vi.fn(),
    onRunFlow: vi.fn(),
    onChangeFlowConfig: vi.fn(),
    onChangeIdarrFlowConfig: vi.fn(),
    onToggleIdarrScope: vi.fn(),
    ...overrides,
  }
  render(
    <MemoryRouter>
      <FlowTab {...props} />
    </MemoryRouter>,
  )
  return props
}

describe('Workflow Sync Drives step', () => {
  beforeEach(() => {
    mockGetOverlaysConfig.mockResolvedValue({ config: { enabled: false, types: {} } })
  })

  afterEach(() => {
    cleanup()
  })

  it('offers a checkbox per drive type', () => {
    renderTab()

    expect(screen.getByLabelText(/Sync poster drives/i)).toBeTruthy()
    expect(screen.getByLabelText(/Sync artwork drives/i)).toBeTruthy()
  })

  it('reflects the saved selection', () => {
    renderTab({ flowConfig: flowConfig({ posters: true, artwork: false }) })

    expect((screen.getByLabelText(/Sync poster drives/i) as HTMLInputElement).checked).toBe(true)
    expect((screen.getByLabelText(/Sync artwork drives/i) as HTMLInputElement).checked).toBe(false)
  })

  it('reports each drive type independently', async () => {
    const user = userEvent.setup()
    const props = renderTab()

    await user.click(screen.getByLabelText(/Sync artwork drives/i))
    expect(props.onChangeFlowConfig).toHaveBeenCalledWith('sync_drives', 'artwork', false)

    await user.click(screen.getByLabelText(/Sync poster drives/i))
    expect(props.onChangeFlowConfig).toHaveBeenCalledWith('sync_drives', 'posters', false)
  })

  it('hides the drive-type choices when the step is off', () => {
    renderTab({ flowConfig: flowConfig({ enabled: false }) })

    expect(screen.queryByLabelText(/Sync poster drives/i)).toBeNull()
    expect(screen.queryByLabelText(/Sync artwork drives/i)).toBeNull()
  })
})

describe('Workflow Detect Unmatched step', () => {
  afterEach(() => {
    cleanup()
  })

  it('has no per-asset-type choices — one pass covers posters and artwork', () => {
    renderTab()

    expect(screen.getByText('Detect Unmatched Assets')).toBeTruthy()
    expect(screen.queryByLabelText(/Detect unmatched posters/i)).toBeNull()
    expect(screen.queryByLabelText(/Detect unmatched artwork/i)).toBeNull()
  })
})

describe('Workflow Asset Upload step', () => {
  afterEach(() => {
    cleanup()
  })

  it('names overlays in its title while they are switched on', async () => {
    mockGetOverlaysConfig.mockResolvedValue({ config: { enabled: true, types: { status: { enabled: true } } } })
    renderTab()
    await waitFor(() => expect(screen.getByText('Asset Upload + Overlays')).toBeTruthy())
  })

  it('stays plain while overlays are off or no type is enabled', async () => {
    mockGetOverlaysConfig.mockResolvedValue({ config: { enabled: true, types: { status: { enabled: false } } } })
    renderTab()
    await waitFor(() => expect(mockGetOverlaysConfig).toHaveBeenCalled())
    expect(screen.getByText('Asset Upload')).toBeTruthy()
    expect(screen.queryByText('Asset Upload + Overlays')).toBeNull()
  })
})

describe('Workflow status', () => {
  beforeEach(() => {
    mockGetOverlaysConfig.mockResolvedValue({ config: { enabled: false, types: {} } })
  })

  afterEach(() => {
    cleanup()
  })

  it('shows nothing before a run is started', () => {
    renderTab()

    expect(screen.queryByText('Workflow Status')).toBeNull()
  })

  it('names the job a started run was queued as', () => {
    renderTab({ flowResult: { success: true, job_id: 41, status: 'pending', message: 'Workflow queued in background.' } })

    expect(screen.getByText('Workflow Status')).toBeTruthy()
    expect(screen.getByText('Workflow queued in background.')).toBeTruthy()
    expect(screen.getByText('Job ID: 41 • Monitor progress in Job Logs')).toBeTruthy()
  })
})
