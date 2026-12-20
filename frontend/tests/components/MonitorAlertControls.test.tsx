import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import MonitorAlertControls from '../../src/components/maker-tools/MonitorAlertControls'
import type { MonitorAlert } from '../../src/api/client'

afterEach(cleanup)

const CHOICES = [{ days: 7, on: '2026-07-13' }, { days: 3, on: '2026-07-17' }, { days: 1, on: '2026-07-19' }]
const alertIn = (state: MonitorAlert['state'], remind_on = '', remind_choices = CHOICES): MonitorAlert => ({ state, remind_on, remind_choices })

describe('MonitorAlertControls', () => {
  it('offers the reminder days the backend lists and sends the one picked', () => {
    const onChange = vi.fn()
    render(<MonitorAlertControls alert={alertIn('on')} busy={false} onChange={onChange} />)

    expect(screen.queryByRole('menu')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Remind later/ }))
    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual(['A week beforeJul 13', '3 days beforeJul 17', 'The day beforeJul 19'])

    fireEvent.click(screen.getByRole('menuitem', { name: /3 days before/ }))
    expect(onChange).toHaveBeenCalledWith('later', 3)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('dismisses in one click', () => {
    const onChange = vi.fn()
    render(<MonitorAlertControls alert={alertIn('on')} busy={false} onChange={onChange} />)

    fireEvent.click(screen.getByRole('button', { name: /Dismiss/ }))
    expect(onChange).toHaveBeenCalledWith('dismiss')
  })

  it('leaves out Remind later once every reminder day has passed', () => {
    render(<MonitorAlertControls alert={alertIn('on', '', [])} busy={false} onChange={vi.fn()} />)

    expect(screen.queryByRole('button', { name: /Remind later/ })).toBeNull()
    expect(screen.getByRole('button', { name: /Dismiss/ })).toBeTruthy()
  })

  it('shows a quiet premiere with its state and only Restore', () => {
    const onChange = vi.fn()
    const { rerender } = render(<MonitorAlertControls alert={alertIn('later', '2026-07-13')} busy={false} onChange={onChange} />)
    expect(screen.getByText(/Reminds Jul 13/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Dismiss/ })).toBeNull()

    rerender(<MonitorAlertControls alert={alertIn('dismissed')} busy={false} onChange={onChange} />)
    expect(screen.getByText('Dismissed')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Restore/ }))
    expect(onChange).toHaveBeenCalledWith('restore')
  })

  it('closes the choices on Escape', () => {
    render(<MonitorAlertControls alert={alertIn('on')} busy={false} onChange={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: /Remind later/ }))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
  })
})
