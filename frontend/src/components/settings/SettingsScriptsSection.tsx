import { useCallback, useEffect, useState } from 'react'
import { FileCode, RefreshCw } from 'lucide-react'
import { getAvailableScripts, getHooks, saveHooks, getScriptLogging, setScriptLogging, type HookConfig } from '../../api/scripts'
import './SettingsScriptsSection.css'
import SaveActions from '../SaveActions'

type ToastType = 'success' | 'error' | 'info'

interface SettingsScriptsSectionProps {
  showToast: (message: string, type?: ToastType) => void
}

type HooksState = Record<string, HookConfig>

// The words for every choice the backend takes, in the order the dropdowns list them
const RUN_WHEN_LABELS: Record<HookConfig['run_when'], string> = {
  always: 'Always',
  scheduled: 'Scheduled only',
  manual: 'Manual only',
}
const TRIGGER_ON_LABELS: Record<HookConfig['trigger_on'], string> = {
  always: 'Always',
  success: 'Success only',
  failure: 'Failure only',
}

function SettingsScriptsSection({ showToast }: SettingsScriptsSectionProps) {
  const [hooks, setHooks] = useState<HooksState>({})
  const [savedHooks, setSavedHooks] = useState<HooksState>({})
  const [scriptsDir, setScriptsDir] = useState('/config/scripts')
  const [availableScripts, setAvailableScripts] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [refreshingScripts, setRefreshingScripts] = useState(false)
  const [scriptLoggingEnabled, setScriptLoggingEnabled] = useState(true)
  const [togglingLogging, setTogglingLogging] = useState(false)

  const fetchAll = useCallback(async () => {
    setLoading(true)
    try {
      const [hooksRes, scriptsRes, loggingRes] = await Promise.all([getHooks(), getAvailableScripts(), getScriptLogging()])
      setHooks(hooksRes.hooks)
      setSavedHooks(hooksRes.hooks)
      setScriptsDir(hooksRes.scripts_dir)
      setAvailableScripts(scriptsRes.scripts)
      setScriptLoggingEnabled(loggingRes.enabled)
    } catch {
      showToast('Failed to load scripts configuration', 'error')
    } finally {
      setLoading(false)
    }
  }, [showToast])

  useEffect(() => {
    fetchAll()
  }, [fetchAll])

  const refreshScripts = async () => {
    setRefreshingScripts(true)
    try {
      const res = await getAvailableScripts()
      setAvailableScripts(res.scripts)
      showToast(`Found ${res.scripts.length} script(s)`, 'info')
    } catch {
      showToast('Failed to refresh scripts list', 'error')
    } finally {
      setRefreshingScripts(false)
    }
  }

  const updateHook = (key: string, field: keyof HookConfig, value: string | boolean) => {
    setHooks((prev) => ({
      ...prev,
      [key]: { ...prev[key], [field]: value },
    }))
  }

  const handleToggleLogging = async (enabled: boolean) => {
    setScriptLoggingEnabled(enabled) // optimistic update — prevents controlled-input flash
    setTogglingLogging(true)
    try {
      await setScriptLogging(enabled)
      showToast(`Script logging ${enabled ? 'enabled' : 'disabled'}`, 'success')
    } catch {
      setScriptLoggingEnabled(!enabled) // revert on failure
      showToast('Failed to update script logging setting', 'error')
    } finally {
      setTogglingLogging(false)
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const payload: Record<string, Omit<HookConfig, 'label'>> = {}
      for (const [key, hook] of Object.entries(hooks)) {
        const { label: _label, ...rest } = hook
        payload[key] = rest
      }
      await saveHooks(payload)
      setSavedHooks(hooks)
      showToast('Scripts configuration saved', 'success')
    } catch {
      showToast('Failed to save scripts configuration', 'error')
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <div className="scripts-loading">
        <span>Loading scripts configuration…</span>
      </div>
    )
  }

  return (
    <div className="scripts-section">
      <div className="scripts-info-banner">
        <FileCode size={16} className="scripts-info-icon" />
        <div>
          <p>
            Place executable scripts in <code>{scriptsDir}</code>. They will appear in the
            dropdowns below. Scripts receive three environment variables:
          </p>
          <ul>
            <li><code>POSTERFLOW_JOB</code> — hook key (e.g. <code>workflow</code>)</li>
            <li><code>POSTERFLOW_STATUS</code> — <code>success</code> or <code>failure</code></li>
            <li><code>POSTERFLOW_TRIGGERED_BY</code> — <code>manual</code> or <code>scheduled</code></li>
          </ul>
          <p className="scripts-info-note">
            Scripts must be executable (<code>chmod +x</code>). They are run with a 60-second timeout
            and never block or fail the parent job.
          </p>
        </div>
      </div>

      <div className="scripts-table-header">
        <h3>Post-Job Hooks</h3>
        <div className="scripts-table-header-actions">
          <div className="scripts-logging-toggle">
            <span className="scripts-logging-label">Show script output in PosterFlow logs</span>
            <label className="toggle-switch" title={scriptLoggingEnabled ? 'Script output shown in logs' : 'Script output hidden from logs'}>
              <input
                type="checkbox"
                checked={scriptLoggingEnabled}
                disabled={togglingLogging}
                onChange={(e) => handleToggleLogging(e.target.checked)}
              />
              <span className="toggle-slider" />
            </label>
          </div>
          <button
            className="scripts-refresh-btn"
            onClick={refreshScripts}
            disabled={refreshingScripts}
            title="Refresh script list from disk"
          >
            <RefreshCw size={14} className={refreshingScripts ? 'spinning' : ''} />
            Refresh
          </button>
        </div>
      </div>

      {availableScripts.length === 0 && (
        <div className="scripts-empty-notice">
          No scripts found in <code>{scriptsDir}</code>. Place your scripts there and click Refresh.
        </div>
      )}

      <div className="scripts-table">
        <div className="scripts-table-row scripts-table-row--header">
          <span>Job</span>
          <span>Enabled</span>
          <span>Script</span>
          <span>Run When</span>
          <span>Trigger On</span>
        </div>

        {/* One row per hook the backend sends, in its order */}
        {Object.entries(hooks).map(([key, hook]) => {
          return (
            <div key={key} className={`scripts-table-row ${hook.enabled ? 'scripts-table-row--active' : ''}`}>
              <span className="scripts-job-label">{hook.label ?? key}</span>

              <span className="scripts-toggle-cell">
                <label className="toggle-switch">
                  <input
                    type="checkbox"
                    checked={hook.enabled}
                    onChange={(e) => updateHook(key, 'enabled', e.target.checked)}
                  />
                  <span className="toggle-slider" />
                </label>
              </span>

              <span>
                <select
                  className="scripts-select"
                  value={hook.script}
                  onChange={(e) => updateHook(key, 'script', e.target.value)}
                  disabled={!hook.enabled}
                >
                  <option value="">— none —</option>
                  {availableScripts.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </span>

              <span>
                <select
                  className="scripts-select"
                  value={hook.run_when}
                  onChange={(e) => updateHook(key, 'run_when', e.target.value)}
                  disabled={!hook.enabled}
                >
                  {Object.entries(RUN_WHEN_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </span>

              <span>
                <select
                  className="scripts-select"
                  value={hook.trigger_on}
                  onChange={(e) => updateHook(key, 'trigger_on', e.target.value)}
                  disabled={!hook.enabled}
                >
                  {Object.entries(TRIGGER_ON_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </span>
            </div>
          )
        })}
      </div>

      <div className="scripts-footer">
        <SaveActions
          dirty={JSON.stringify(hooks) !== JSON.stringify(savedHooks)}
          saving={saving}
          onSave={handleSave}
          onCancel={() => setHooks(savedHooks)}
        />
      </div>
    </div>
  )
}

export default SettingsScriptsSection
