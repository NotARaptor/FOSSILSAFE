import { describe, it, expect, vi, beforeEach } from 'vitest'
import { api } from './api'

global.fetch = vi.fn()

function mockJsonResponse(body: unknown, ok = true) {
    return {
        ok,
        status: ok ? 200 : 400,
        headers: new Headers({ 'content-type': 'application/json' }),
        json: () => Promise.resolve(body),
    }
}

describe('ApiClient', () => {
    beforeEach(() => {
        vi.clearAllMocks()
        api.clearCsrfToken()
        const localStorageMock = (() => {
            let store: Record<string, string> = {}
            return {
                getItem: vi.fn((key: string) => store[key] || null),
                setItem: vi.fn((key: string, value: string) => {
                    store[key] = value.toString()
                }),
                clear: vi.fn(() => {
                    store = {}
                }),
                removeItem: vi.fn((key: string) => {
                    delete store[key]
                })
            }
        })()
        Object.defineProperty(global, 'localStorage', { value: localStorageMock })
    })

    describe('cleanupLogs', () => {
        it('should call cleanup endpoint with retention days', async () => {
            vi.mocked(fetch)
                .mockResolvedValueOnce(mockJsonResponse({ csrf_token: 'csrf-1' }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, deleted_count: 50 }) as unknown as Response)

            const result = await api.cleanupLogs(30)
            expect(result.success).toBe(true)
            expect(result.data?.deleted_count).toBe(50)

            expect(fetch).toHaveBeenCalledWith('/api/csrf-token', expect.any(Object))
            expect(fetch).toHaveBeenCalledWith('/api/logs/cleanup', expect.objectContaining({
                method: 'POST',
                body: JSON.stringify({ retention_days: 30 })
            }))
        })
    })

    describe('unloadTape', () => {
        it('should call unload endpoint', async () => {
            vi.mocked(fetch)
                .mockResolvedValueOnce(mockJsonResponse({ csrf_token: 'csrf-2' }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, message: 'Unload started' }) as unknown as Response)

            const result = await api.unloadTape(0)
            expect(result.success).toBe(true)
            expect(fetch).toHaveBeenCalledWith('/api/library/unload', expect.objectContaining({
                method: 'POST',
                body: JSON.stringify({ drive: 0 })
            }))
        })
    })

    describe('wipeTape', () => {
        it('should call wipe endpoint for specified barcode', async () => {
            vi.mocked(fetch)
                .mockResolvedValueOnce(mockJsonResponse({ csrf_token: 'csrf-3' }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, job_id: 123 }) as unknown as Response)

            const result = await api.wipeTape('TAPE01', 0)
            expect(result.success).toBe(true)
            expect(result.data?.job_id).toBe(123)
            expect(fetch).toHaveBeenCalledWith('/api/tapes/TAPE01/wipe', expect.objectContaining({
                method: 'POST',
                body: JSON.stringify({ confirmation: 'TAPE01', drive: 0, erase_mode: 'quick' })
            }))
        })
    })

    describe('getTapes deduplication and new R2/R3 endpoints', () => {
        it('deduplicates concurrent in-flight getTapes requests', async () => {
            let resolveFetch!: (res: Response) => void
            vi.mocked(fetch).mockImplementationOnce(
                () => new Promise<Response>((resolve) => { resolveFetch = resolve })
            )

            const p1 = api.getTapes()
            const p2 = api.getTapes()
            expect(fetch).toHaveBeenCalledTimes(1)

            resolveFetch(mockJsonResponse({
                success: true,
                tapes: [{ barcode: 'A001L6', status: 'available', location_type: 'slot', slot: 2 }]
            }) as unknown as Response)

            const [r1, r2] = await Promise.all([p1, p2])
            expect(r1.success).toBe(true)
            expect(r2.data?.tapes[0].slot_number).toBe(2)

            vi.mocked(fetch).mockResolvedValueOnce(
                mockJsonResponse({ success: true, tapes: [] }) as unknown as Response
            )
            await api.getTapes()
            expect(fetch).toHaveBeenCalledTimes(2)
        })

        it('calls maintenance, config import, reclaim, force-unload, and paginated restore endpoints', async () => {
            vi.mocked(fetch)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, windows: [] }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ csrf_token: 'csrf-4' }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, window_id: 9 }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, imported: ['settings'] }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, candidates: [{ barcode: 'T1', utilization_percent: 12 }] }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, job_id: 44 }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, job_id: 55 }) as unknown as Response)
                .mockResolvedValueOnce(mockJsonResponse({ success: true, jobs: [], total: 10, limit: 25, offset: 25 }) as unknown as Response)

            const winList = await api.getMaintenanceWindows()
            expect(winList.success).toBe(true)

            const addWin = await api.addMaintenanceWindow({ name: 'Nightly', start_time: '01:00', end_time: '03:00', recurring: true, days: [0] })
            expect(addWin.data?.window_id).toBe(9)

            const imp = await api.importConfig({ version: '1.0', settings: {} })
            expect(imp.data?.imported).toEqual(['settings'])

            const cand = await api.getReclaimCandidates(40, 20)
            expect(cand.data?.candidates[0].barcode).toBe('T1')

            const reclaim = await api.startReclaimJob(['T1'], 'T2')
            expect(reclaim.data?.job_id).toBe(44)

            const force = await api.forceUnloadTape(0, 3)
            expect(force.data?.job_id).toBe(55)

            const rst = await api.getRestoreJobs(25, 25)
            expect(rst.data?.total).toBe(10)
            expect(fetch).toHaveBeenLastCalledWith('/api/restore/jobs?limit=25&offset=25', expect.any(Object))
        })
    })
})
