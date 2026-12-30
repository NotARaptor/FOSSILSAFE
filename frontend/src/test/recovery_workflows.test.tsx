import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import RecoveryPage from '../pages/RecoveryPage'
import RecoveryChecklist from '../components/recovery/RecoveryChecklist'
import CatalogRebuildWizard from '../components/recovery/CatalogRebuildWizard'
import EmergencyDumpModal from '../components/recovery/EmergencyDumpModal'
import ExternalCatalogImportModal from '../components/recovery/ExternalCatalogImportModal'
import { api, Job, Tape } from '../lib/api'
import { isEligibleDataTape } from '../lib/media'

vi.mock('../lib/demoModeData', () => ({
  useDemoMode: () => ({ isDemoMode: false }),
}))

const TAPES = [
  { barcode: 'HDA044L6', alias: 'MainSet', status: 'available' as const, location_type: 'slot' as const },
  { barcode: 'CLN119CU', alias: 'Cleaner', status: 'available' as const, location_type: 'slot' as const, is_cleaning_tape: true },
  { barcode: '', status: 'offline' as const, location_type: 'drive' as const, is_placeholder: true } as unknown as Tape,
]

describe('Disaster Recovery safe workflows and honest readiness checks', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: TAPES } })
    vi.spyOn(api, 'getDiagnosticsHealth').mockResolvedValue({
      success: true,
      data: {
        timestamp: '2026-12-16T12:00:00Z',
        overall: 'pass',
        checks: [{ name: 'Database', status: 'pass', message: 'Accessible' }],
      },
    })
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
      success: true,
      data: {
        drives: [{ id: '0', type: 'LTO-6', status: 'idle', cleaning_needed: false }],
      },
    })
    vi.spyOn(api, 'getPredictiveDriveHealth').mockResolvedValue({
      success: true,
      data: {
        data: {
          '0': { drive_id: '0', score: 0, status: 'critical', alert_stats: { critical: 57, warning: 0, info: 0, total: 57 } },
        },
      },
    })
  })

  it('RecoveryChecklist reports critical 30-day drive alerts honestly and does not auto-run hardware scan', async () => {
    const scanSpy = vi.spyOn(api, 'scanLibrary').mockResolvedValue({ success: true, data: { tapes: [] } })
    render(<RecoveryChecklist />)

    await waitFor(() => {
      expect(screen.getByText(/30d health 0% \(critical, 57 critical \/ 0 warning\)/i)).toBeInTheDocument()
    })
    expect(scanSpy).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Run Check' })).toBeInTheDocument()
    expect(screen.queryByText(/System Ready for Recovery/i)).not.toBeInTheDocument()
  })

  it('RecoveryPage marks Full System Restore unavailable and excludes cleaning tapes from wizards', async () => {
    render(
      <MemoryRouter>
        <RecoveryPage />
      </MemoryRouter>
    )

    await waitFor(() => expect(screen.getByText('Full System Restore')).toBeInTheDocument())
    expect(screen.getByText('Unavailable')).toBeInTheDocument()
    expect(screen.getByText(/Bare-metal appliance rollback is not supported/i)).toBeInTheDocument()

    // Open Rebuild Catalog modal and confirm CLN119CU is excluded
    fireEvent.click(screen.getByRole('button', { name: /Rebuild Catalog/i }))
    expect(screen.getByRole('option', { name: /HDA044L6/ })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /CLN119CU/ })).not.toBeInTheDocument()
  })

  it('CatalogRebuildWizard reviews discovered catalogs and commits via importScannedCatalog with discovery_token', async () => {
    vi.spyOn(api, 'scanTapeForCatalog').mockResolvedValue({
      success: true,
      data: {
        catalog: { job_id: 42, backup_set_id: 'set-1', total_files: 12, total_bytes: 2048, _trust_level: 'trusted' },
        catalogs: [{ job_id: 42, backup_set_id: 'set-1', total_files: 12, total_bytes: 2048, _trust_level: 'trusted' }],
        trust_level: 'trusted',
        verification_message: 'Verified 1 catalog(s)',
        discovery_token: 'tok-scan-42',
      },
    })
    const importSpy = vi.spyOn(api, 'importScannedCatalog').mockResolvedValue({
      success: true,
      data: { files_imported: 12 },
    })

    render(<CatalogRebuildWizard isOpen={true} onClose={vi.fn()} tapes={TAPES} />)
    fireEvent.change(screen.getByLabelText(/Data Tape Barcode/i), { target: { value: 'HDA044L6' } })
    fireEvent.click(screen.getByRole('button', { name: 'Start Scan' }))

    await waitFor(() => expect(screen.getByText(/JOB-42 · Set set-1/i)).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Import to Catalog' }))

    await waitFor(() => expect(importSpy).toHaveBeenCalledWith('tok-scan-42'))
    expect(screen.getByText(/Imported 12 files into the catalog database/i)).toBeInTheDocument()
  })

  it('CatalogRebuildWizard blocks import when scan response omits discovery_token', async () => {
    vi.spyOn(api, 'scanTapeForCatalog').mockResolvedValue({
      success: true,
      data: {
        catalog: { job_id: 42, backup_set_id: 'set-1', total_files: 12, total_bytes: 2048, _trust_level: 'trusted' },
        catalogs: [{ job_id: 42, backup_set_id: 'set-1', total_files: 12, total_bytes: 2048, _trust_level: 'trusted' }],
        trust_level: 'trusted',
        verification_message: 'Verified 1 catalog(s)',
      },
    })
    const importSpy = vi.spyOn(api, 'importScannedCatalog')

    render(<CatalogRebuildWizard isOpen={true} onClose={vi.fn()} tapes={TAPES} />)
    fireEvent.change(screen.getByLabelText(/Data Tape Barcode/i), { target: { value: 'HDA044L6' } })
    fireEvent.click(screen.getByRole('button', { name: 'Start Scan' }))

    await waitFor(() => expect(screen.getByText(/did not return a discovery token/i)).toBeInTheDocument())
    expect(importSpy).not.toHaveBeenCalled()
  })

  it('EmergencyDumpModal sends canonical barcode/destination payload and polls job status to completion', async () => {
    const dumpSpy = vi.spyOn(api, 'startEmergencyDump').mockResolvedValue({
      success: true,
      data: { job_id: 777 },
    })
    vi.spyOn(api, 'getJob').mockResolvedValue({
      success: true,
      data: {
        job: { id: 777, name: 'Dump', status: 'completed', progress: 100, created_at: '2026-12-16T12:00:00Z' } satisfies Job,
        logs: ['Dump complete'],
      },
    })

    render(<EmergencyDumpModal isOpen={true} onClose={vi.fn()} tapes={TAPES} />)
    expect(screen.queryByRole('option', { name: /CLN119CU/ })).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Select Source Tape/i), { target: { value: 'HDA044L6' } })
    fireEvent.click(screen.getByRole('button', { name: /Review Dump/i }))
    fireEvent.click(screen.getByRole('button', { name: /Start Dump/i }))

    await waitFor(() => expect(dumpSpy).toHaveBeenCalledWith('HDA044L6', '/var/lib/fossilsafe/restore/emergency_dump'))
    await waitFor(() => expect(screen.getByText('Dump Completed')).toBeInTheDocument())
  })

  it('ExternalCatalogImportModal defaults to tape and supports real JSON file upload import', async () => {
    const fileImportSpy = vi.spyOn(api, 'importCatalogFile').mockResolvedValue({
      success: true,
      data: { message: 'Imported JSON catalog', catalog_info: { backup_sets: 1, total_files: 3 } },
    })

    render(<ExternalCatalogImportModal isOpen={true} onClose={vi.fn()} tapes={TAPES} />)
    expect(screen.getByLabelText(/Recovery Data Tape/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Catalog JSON File/i }))
    const input = screen.getByLabelText(/Select external catalog JSON file/i) as HTMLInputElement
    const jsonFile = new File(
      [JSON.stringify({ backup_sets: [{ backup_set_id: 's1', files: [] }] })],
      'catalog.json',
      { type: 'application/json' }
    )
    fireEvent.change(input, { target: { files: [jsonFile] } })

    await waitFor(() => expect(screen.getByText('catalog.json')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Start Import' }))

    await waitFor(() => expect(fileImportSpy).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Import Complete')).toBeInTheDocument()
  })

  it('supports recovery mode tape eligibility, allowUntrusted opt-in, and independent RecoveryChecklist execution on partial failure', async () => {
    expect(isEligibleDataTape({ barcode: 'FOREIGN01', status: 'available', used_bytes: 0, ltfs_formatted: false }, 'recovery')).toBe(true)
    expect(isEligibleDataTape({ barcode: 'WORM01', status: 'read_only', worm_lock: true }, 'recovery')).toBe(true)
    expect(isEligibleDataTape({ barcode: 'CLN001CU', status: 'available', is_cleaning_tape: true }, 'recovery')).toBe(false)
    expect(isEligibleDataTape({ barcode: 'ERR01', status: 'error' }, 'recovery')).toBe(false)

    // allowUntrusted opt-in defaults to false and forwards true when checked
    const importTapeSpy = vi.spyOn(api, 'importCatalog').mockResolvedValue({
      success: true,
      data: { message: 'Imported untrusted catalog', catalog_info: { backup_sets: 1, total_files: 2 } },
    })
    render(<ExternalCatalogImportModal isOpen={true} onClose={vi.fn()} tapes={TAPES} />)
    fireEvent.change(screen.getByLabelText(/Recovery Data Tape/i), { target: { value: 'HDA044L6' } })
    const untrustedBox = screen.getByRole('checkbox', { name: /Allow untrusted \/ unsigned catalog/i }) as HTMLInputElement
    expect(untrustedBox.checked).toBe(false)
    fireEvent.click(untrustedBox)
    fireEvent.click(screen.getByRole('button', { name: 'Start Import' }))
    await waitFor(() => expect(importTapeSpy).toHaveBeenCalledWith('HDA044L6', true))

    // Partial failure in step 0 must not prevent steps 1 and 2 from executing
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: false, error: 'Inventory query timed out' })
    render(<RecoveryChecklist />)
    await waitFor(() => {
      expect(screen.getByText(/Inventory query timed out/i)).toBeInTheDocument()
      expect(screen.getByText(/Database: Accessible/i)).toBeInTheDocument()
      expect(screen.getByText(/30d health 0% \(critical/i)).toBeInTheDocument()
      expect(screen.getByText(/Proceed With Caution/i)).toBeInTheDocument()
    })
  })
})
