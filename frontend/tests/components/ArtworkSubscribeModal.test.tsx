import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import ArtworkSubscribeModal from '../../src/components/ArtworkSubscribeModal'

afterEach(() => { cleanup() })

describe('ArtworkSubscribeModal', () => {
  it('offers episode cards as a folder of their own, switched off until picked', () => {
    const onConfirm = vi.fn()
    render(<ArtworkSubscribeModal driveName="MakerA" askPriority={false} onCancel={() => {}} onConfirm={onConfirm} />)

    const cards = screen.getByLabelText(/Episode Cards/) as HTMLInputElement
    expect(cards.checked).toBe(false)
    expect(screen.getByText('cards/')).toBeTruthy()
    expect((screen.getByLabelText(/Logos/) as HTMLInputElement).checked).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Subscribe' }))
    expect(onConfirm).toHaveBeenLastCalledWith(['logo', 'background', 'squareart'], true, false)

    fireEvent.click(cards)
    fireEvent.click(screen.getByRole('button', { name: 'Subscribe' }))
    expect(onConfirm).toHaveBeenLastCalledWith(['logo', 'background', 'squareart', 'card'], true, false)
  })
})
