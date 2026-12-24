/**
 * FossilSafe API Client
 * Typed API methods with proper error handling and demo mode support
 */

// Types
export interface ApiResponse<T> {
    success: boolean
    data?: T
    error?: string
    code?: string
    detail?: string
}

export interface Job {
    id: number
    name: string
    status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | 'queued' | 'waiting_for_drive' | 'queued_waiting_media' | 'warning' | 'error' | 'paused' | 'aborted'
    type?: 'backup' | 'restore' | 'duplicate' | 'verify' | 'archive' | 'tape_wipe' | 'tape_format' | 'tape_move' | 'tape_export' | 'tape_import' | 'diagnostics_run' | 'library_force_unload' | string
    progress: number
    created_at: string
    started_at?: string
    completed_at?: string
    source_id?: string
    source_path?: string
    target_tape?: string
    tapes?: string[]
    bytes_written?: number
    files_written?: number
    bytes_per_second?: number
    files_per_second?: number
    compression?: string
    encryption?: 'none' | 'software' | 'hardware'
    encryption_password?: string
    job_type?: string
    archival_policy?: string
    confirm_archive_delete?: boolean
    eta_seconds?: number
    feeder_rate_bps?: number
    ingest_rate_bps?: number
    buffer_health?: number // 0.0 to 1.0
    tape_barcode?: string
    preflight_passed?: boolean
    pre_job_hook?: string
    post_job_hook?: string
    error?: string
    error_message?: string
    status_message?: string
}

export interface Tape {
    barcode: string
    alias?: string
    status: 'available' | 'in_use' | 'full' | 'error' | 'offline'
    location_type: 'slot' | 'drive' | 'mailslot'
    slot_number?: number
    drive_id?: string
    capacity_bytes?: number
    used_bytes?: number
    volume_name?: string
    ltfs_formatted?: boolean
    mount_count?: number
    error_count?: number
    read_count?: number
    trust_status?: 'trusted' | 'partial' | 'untrusted' | 'unknown'
    worm_lock?: boolean
    retention_expires_at?: string
    is_cleaning_tape?: boolean
    cleaning_remaining_uses?: number
}


export interface User {
    id: number
    username: string
    role: 'admin' | 'operator' | 'viewer'
    is_active: boolean
    has_2fa: boolean
    created_at: string
    last_login?: string
}

export interface BackupSet {
    id: string
    sources: string[]
    created_at: string
}

export interface Snapshot {
    id: number
    backup_set_id: string
    job_id: number
    manifest_path: string
    total_files: number
    total_bytes: number
    tape_map: Record<string, number>
    created_at: string
}

export interface SystemInfo {
    version?: string
    hostname?: string
    uptime?: number
    load_avg?: [number, number, number]
    hardware_available?: boolean
    hardware_reason?: string | null
    cpu_percent?: number
    ram_percent?: number
    memory_percent?: number
    cache_disk_percent?: number
    disk_percent?: number
    total_capacity_bytes?: number
    used_capacity_bytes?: number
    tapes_online?: number
    total_slots?: number
    mailslot_enabled?: boolean
    mailslot_count?: number
    drives?: { total: number; busy: number }
    jobs?: { active: number }
    library_info?: {
        name?: string
        model?: string
        vendor?: string
        drives?: number
        slots?: number
        drive_only?: boolean
        online?: boolean
        state?: string
        mailslot_enabled?: boolean
        mailslot_count?: number
    } | null
}

export interface Drive {
    id: string
    type: string
    serial?: string
    status: 'idle' | 'busy' | 'in_use' | 'error' | 'offline' | 'reading' | 'writing'
    current_tape?: string
    head_hours?: number
    cleaning_needed?: boolean
}

export interface VerificationReport {
    id?: number
    job_id?: number
    tape_barcode?: string
    files_checked?: number
    files_verified?: number
    files_unverified?: number
    files_missing?: number
    files_failed?: number
    bytes_checked?: number
    duration_seconds?: number
    failure_details?: Array<{ file?: string; reason?: string; error?: string; expected?: string; actual?: string }>
    created_at?: string
}

export interface RestoreJobRecord {
    id: number
    status: string
    destination?: string
    tapes?: string[] | string
    files_total?: number
    total_files?: number
    files_restored?: number
    started_at?: string
    completed_at?: string
    created_at?: string
    error?: string
    error_message?: string
    metadata?: Record<string, unknown> | string
}

export interface NotificationSettings {
    smtp?: { enabled?: boolean; host?: string; port?: number; user?: string; password?: string; encryption?: string }
    webhook?: { enabled?: boolean; webhook_url?: string; webhook_type?: string }
    snmp?: { enabled?: boolean; target_host?: string; port?: number; community?: string }
}

export interface ScheduleRecord {
    id: string | number
    name: string
    cron: string
    job_type?: string
    source_id?: string | number
    compression?: string
    enabled?: boolean
    last_run?: string
    next_run?: string
    archival_policy?: string
    confirm_archive_delete?: boolean
}

export interface SourceItem {
    id: number
    name: string
    type?: string
    source_type?: string
    source_path?: string
    config?: Record<string, string | undefined>
    created_at?: string
}

export interface DiagnosticReportRecord {
    id: number
    timestamp: string
    created_at?: string
    overall?: string
    overall_status?: 'pass' | 'fail' | 'warning' | string
    status?: string
    summary: string
    checks?: Array<{ name: string; status: string; message: string }>
    report_json_path?: string
    report_text_path?: string
}

export interface LibraryRebuildSummary {
    tapes_scanned: number
    catalogs_found: number
    backup_sets: number
    total_files: number
    total_bytes: number
    discovery_token?: string
    trust_summary?: { trusted: number; partial: number; untrusted: number }
}

export interface CatalogFileRecord {
    id?: number
    filename?: string
    file_name?: string
    name?: string
    file_path?: string
    file_path_on_tape?: string
    file_size?: number
    size?: number
    size_readable?: string
    created_at?: string
    archived_at?: string
    job_id?: number
    backup_job_id?: number
    snapshot_id?: number
    tape_barcode?: string
    barcode?: string
    is_encrypted?: boolean
    checksum?: string
}

export interface TapeAlertRecord {
    alert_name?: string
    severity?: string
    message?: string
    created_at?: string
}

export interface WebhookRecord {
    id: number
    name: string
    url: string
    event_types: string[]
    created_at?: string
}

export interface GraphNode {
    id: string
    type: 'set' | 'snapshot' | 'tape'
    label: string
    trust?: 'verified' | 'online' | 'unknown' | 'partial' | 'untrusted'
    data?: Record<string, unknown>
}

export interface GraphEdge {
    id: string
    source: string
    target: string
    label?: string
}

export interface GraphData {
    nodes: GraphNode[]
    edges: GraphEdge[]
}

// API Client class
export class ApiClient {
    private baseUrl = ''

    private getToken(): string | null {
        try {
            return typeof localStorage !== 'undefined' ? localStorage.getItem('token') : null
        } catch {
            return null
        }
    }

    private extractErrorMessage(err: unknown, fallback: string): string {
        if (typeof err === 'string' && err) return err
        if (err && typeof err === 'object' && 'message' in err && typeof err.message === 'string' && err.message) {
            return err.message
        }
        return fallback
    }

    private async request<T>(
        endpoint: string,
        options: RequestInit = {}
    ): Promise<ApiResponse<T>> {
        const token = this.getToken()

        // Fetch CSRF token for state-changing requests
        let csrfToken: string | null = null
        if (options.method && ['POST', 'PUT', 'DELETE', 'PATCH'].includes(options.method)) {
            try {
                const csrfRes = await fetch('/api/csrf-token', { credentials: 'include' })
                const csrfData = await csrfRes.json()
                csrfToken = csrfData.csrf_token || csrfData.data?.csrf_token || null
            } catch {
                // Continue without CSRF token
            }
        }

        const headers: HeadersInit = {
            'Content-Type': 'application/json',
            ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
            ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {}),
            ...options.headers
        }

        try {
            const res = await fetch(`${this.baseUrl}${endpoint}`, {
                ...options,
                headers,
                credentials: 'include'
            })

            let data: {
                error?: string | { message?: string; code?: string };
                code?: string;
                detail?: string;
                message?: string;
                data?: unknown;
                success?: boolean;
                [key: string]: unknown;
            };
            const contentType = res.headers?.get?.("content-type") || "";
            if (contentType.includes("application/json")) {
                try {
                    data = await res.json();
                } catch {
                    data = { error: "FossilSafe backend is starting up or temporarily unavailable. This can take 15-30 seconds during boot. Please wait..." };
                }
            } else {
                const text = await res.text();
                if (res.status === 502 || res.status === 503 || res.status === 504 || text.includes("<html")) {
                    data = { error: "FossilSafe backend is starting up or temporarily unavailable. This can take 15-30 seconds during boot. Please wait..." };
                } else if (res.status === 404) {
                    data = { error: "API endpoint not found." };
                } else {
                    data = { error: `Unexpected response status: ${res.status}` };
                }
            }

            if (!res.ok) {
                // Determine if this is an auth failure
                if (res.status === 401) {
                    const isAuthEntry = endpoint.startsWith('/api/auth/login') || endpoint.startsWith('/api/auth/setup') || endpoint.startsWith('/api/auth/2fa/verify');
                    if (!isAuthEntry) {
                        localStorage.removeItem('token');
                        if (typeof window !== 'undefined') {
                            window.dispatchEvent(new CustomEvent('fossilsafe:unauthorized'));
                        }
                    }
                    return { success: false, error: this.extractErrorMessage(data.error, 'Session expired') };
                }

                return {
                    success: false,
                    error: this.extractErrorMessage(data.error, 'Request failed'),
                    code: typeof data.code === 'string' ? data.code : undefined,
                    detail: typeof data.detail === 'string' ? data.detail : undefined
                }
            }

            // Normalize response to always have success and string error property
            if (data && typeof data === 'object' && 'success' in data && typeof data.success === 'boolean') {
                const { success, error, code, detail, data: nestedData, ...rest } = data;
                const normalizedError =
                    typeof error === 'object' && error !== null
                        ? (error.message || JSON.stringify(error))
                        : error;
                const normalizedCode =
                    code || (typeof error === 'object' && error !== null ? error.code : undefined);
                return {
                    success,
                    error: normalizedError,
                    code: normalizedCode,
                    detail,
                    data: nestedData || (Object.keys(rest).length > 0 ? rest : undefined)
                } as ApiResponse<T>;
            }
            return { success: true, data } as ApiResponse<T>;
        } catch (error) {
            return {
                success: false,
                error: error instanceof Error ? error.message : 'Network error'
            }
        }
    }

    async get<T>(endpoint: string, options: RequestInit = {}) {
        return this.request<T>(endpoint, { ...options, method: 'GET' })
    }

    async post<T>(endpoint: string, body?: unknown, options: RequestInit = {}) {
        return this.request<T>(endpoint, {
            ...options,
            method: 'POST',
            body: body ? JSON.stringify(body) : undefined
        })
    }

    async put<T>(endpoint: string, body?: unknown, options: RequestInit = {}) {
        return this.request<T>(endpoint, {
            ...options,
            method: 'PUT',
            body: body ? JSON.stringify(body) : undefined
        })
    }

    async delete<T>(endpoint: string, options: RequestInit = {}) {
        return this.request<T>(endpoint, { ...options, method: 'DELETE' })
    }

    // Auth
    async getSetupStatus() {
        return this.request<{ setup_required: boolean; setup_mode?: 'secure' | 'relaxed' }>('/api/auth/setup-status')
    }

    async login(username: string, password: string, totpCode?: string) {
        const res = await this.request<{ token: string; username: string; role: string; id: number; has_2fa: boolean }>(
            '/api/auth/login',
            {
                method: 'POST',
                body: JSON.stringify({ username, password, totp_code: totpCode })
            }
        )
        if (res.success && res.data?.token) {
            localStorage.setItem('token', res.data.token)
        }
        return res
    }

    async setup(data: { username: string; password: string; api_key?: string }) {
        return this.request<{ token: string; username: string; role: string; has_2fa: boolean }>('/api/auth/setup', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async setup2FA() {
        return this.request<{ secret: string; provisioning_uri: string }>('/api/auth/2fa/setup', {
            method: 'POST'
        })
    }

    async enable2FA(secret: string, code: string) {
        return this.request<{ message: string }>('/api/auth/2fa/enable', {
            method: 'POST',
            body: JSON.stringify({ secret, code })
        })
    }

    async verify2FA(code: string) {
        return this.request<{ token?: string; user: { id: number; username: string; role: string; has_2fa: boolean }; has_2fa: boolean }>(
            '/api/auth/2fa/verify',
            {
                method: 'POST',
                body: JSON.stringify({ code, totp_code: code })
            }
        )
    }

    async getMe() {
        return this.request<User>('/api/auth/me')
    }

    async getUsers() {
        return this.request<{ users: User[] }>('/api/auth/users')
    }

    async createUser(userData: { username: string; password: string; role: 'admin' | 'operator' | 'viewer'; permissions?: string[] }) {
        return this.request<{ user_id: number }>('/api/auth/users', {
            method: 'POST',
            body: JSON.stringify(userData)
        })
    }

    async deleteUser(userId: number) {
        return this.request<void>(`/api/auth/users/${userId}`, { method: 'DELETE' })
    }

    async disable2FA(userId?: number) {
        const endpoint = userId ? `/api/auth/users/${userId}/disable-2fa` : '/api/auth/2fa/disable'
        return this.request<{ message: string }>(endpoint, { method: 'POST' })
    }

    async getNotificationSettings() {
        return this.request<{ settings: NotificationSettings }>(`/api/notifications/settings`)
    }

    async updateNotificationSettings(settings: NotificationSettings) {
        return this.request<void>(`/api/notifications/settings`, {
            method: 'POST',
            body: JSON.stringify(settings)
        })
    }

    async testNotification(provider: 'smtp' | 'webhook' | 'snmp') {
        return this.request<{ message: string }>(`/api/notifications/test`, {
            method: 'POST',
            body: JSON.stringify({ provider })
        })
    }

    // SSO/OIDC
    async getSSOConfig() {
        return this.request<{
            enabled: boolean;
            issuer: string;
            client_id: string;
            client_secret: string;
            redirect_uri?: string;
            provider_name?: string;
        }>('/api/auth/sso/config')
    }

    async updateSSOConfig(config: {
        enabled: boolean;
        issuer: string;
        client_id: string;
        client_secret: string;
    }) {
        return this.request<{ message: string; config: Record<string, unknown> }>('/api/auth/sso/config', {
            method: 'POST',
            body: JSON.stringify(config)
        })
    }


    // Jobs
    async getJobs(limit = 100, offset = 0, status?: 'active' | 'history' | 'all') {
        const params = new URLSearchParams({ limit: String(limit), offset: String(offset) })
        if (status && status !== 'all') {
            params.set('status', status)
        }
        return this.request<{
            jobs: Job[]
            total?: number
            counts?: { active: number; history: number; all: number }
            limit?: number
            offset?: number
        }>(`/api/jobs?${params.toString()}`)
    }

    async getSystemMounts() {
        return this.request<{ mounts: { id: string; name: string; path: string; type: string }[] }>('/api/system/mounts')
    }

    async getJob(jobId: number, logLimit?: number) {
        const query = logLimit ? `?log_limit=${encodeURIComponent(String(logLimit))}` : ''
        return this.request<{ job: Job; logs: Array<string | { timestamp?: string; level?: string; message?: string }> }>(`/api/jobs/${jobId}${query}`)
    }

    async cancelJob(jobId: number) {
        return this.request<void>(`/api/jobs/${jobId}/cancel`, { method: 'POST' })
    }

    async createJob(jobData: Partial<Job>) {
        return this.request<{ job_id: number }>('/api/jobs', {
            method: 'POST',
            body: JSON.stringify(jobData)
        })
    }

    async runPreflight(jobData: Partial<Job>) {
        return this.request<{
            result?: {
                valid?: boolean
                errors?: string[]
                message?: string
            }
        }>('/api/jobs/preflight', {
            method: 'POST',
            body: JSON.stringify(jobData)
        })
    }

    async getHooks() {
        return this.request<{ pre: Array<Record<string, unknown> & { name: string }>; post: Array<Record<string, unknown> & { name: string }> }>('/api/jobs/hooks')
    }

    async runDryRun(jobData: Partial<Job>) {
        return this.request<{
            result: {
                valid: boolean
                errors?: string[]
                message?: string
                estimates?: {
                    sufficient_tapes?: boolean
                    available_tapes?: number
                    tapes_needed_compressed?: number
                    total_size?: number
                    total_bytes?: number
                    detected_generation?: string
                }
            }
        }>('/api/jobs/dryrun', {
            method: 'POST',
            body: JSON.stringify(jobData)
        })
    }

    // Schedules
    async getSchedules() {
        return this.request<{ schedules: ScheduleRecord[] }>('/api/schedules')
    }

    async createSchedule(scheduleData: Partial<ScheduleRecord> & Record<string, unknown>) {
        return this.request<{ schedule_id: string }>('/api/schedules', {
            method: 'POST',
            body: JSON.stringify(scheduleData)
        })
    }

    async deleteSchedule(scheduleId: string) {
        return this.request<void>(`/api/schedules/${scheduleId}`, { method: 'DELETE' })
    }

    async updateSchedule(scheduleId: string | number, scheduleData: Partial<ScheduleRecord> & Record<string, unknown>) {
        return this.request<{ message: string }>(`/api/schedules/${scheduleId}`, {
            method: 'PUT',
            body: JSON.stringify(scheduleData)
        })
    }

    // Tapes
    async getTapes() {
        const res = await this.request<{ tapes: Array<Tape & { slot?: number }> }>('/api/tapes')
        if (res.success && res.data?.tapes) {
            res.data.tapes = res.data.tapes.map((t) => ({
                ...t,
                // Only map slot→slot_number for tapes physically in a slot.
                // Drive tapes keep slot_number undefined so they don't appear in the matrix.
                slot_number: t.location_type === 'drive'
                    ? undefined
                    : (t.slot_number ?? t.slot ?? undefined),
            }))
        }
        return res as ApiResponse<{ tapes: Tape[] }>
    }

    async importTape() {
        return this.request<{ message: string }>('/api/tapes/import', {
            method: 'POST'
        })
    }

    async exportTape(barcode: string) {
        return this.request<{ message: string }>(`/api/tapes/${barcode}/export`, {
            method: 'POST'
        })
    }

    async scanLibrary(mode: 'fast' | 'deep' = 'fast') {
        return this.request<{ tapes: Tape[] }>('/api/tapes/scan', {
            method: 'POST',
            body: JSON.stringify({ mode })
        })
    }

    async updateTapeAlias(barcode: string, alias: string | null) {
        return this.request<{ alias: string | null }>(`/api/tapes/${barcode}/alias`, {
            method: 'POST',
            body: JSON.stringify({ alias })
        })
    }

    async getTapeDetails(barcode: string) {
        return this.request<{ tape: Tape }>(`/api/tapes/${barcode}`)
    }

    async loadTape(barcode: string, drive = 0) {
        return this.request<{ message: string }>(`/api/library/load/${barcode}?drive=${drive}`, { method: 'POST' })
    }

    async unloadTape(drive = 0) {
        return this.request<{ message: string }>('/api/library/unload', {
            method: 'POST',
            body: JSON.stringify({ drive })
        })
    }

    async moveTape(source: Record<string, unknown>, destination: Record<string, unknown>) {
        return this.request<{ job_id: number }>('/api/tape/move', {
            method: 'POST',
            body: JSON.stringify({ source, destination })
        })
    }

    async wipeTape(barcode: string, drive = 0, erase_mode: 'quick' | 'format' | 'secure' = 'quick') {
        return this.request<{ job_id: number }>(`/api/tapes/${barcode}/wipe`, {
            method: 'POST',
            body: JSON.stringify({ confirmation: barcode, drive, erase_mode })
        })
    }

    async formatTape(barcode: string, drive = 0) {
        return this.request<{ job_id: number }>(`/api/tapes/${barcode}/format`, {
            method: 'POST',
            body: JSON.stringify({ drive, confirmation: barcode })
        })
    }

    async lockTape(barcode: string, expiresAt: string) {
        return this.request<{ message: string }>(`/api/tapes/${barcode}/lock`, {
            method: 'POST',
            body: JSON.stringify({ expires_at: expiresAt })
        })
    }

    async getTapeManifest(barcode: string) {
        return this.request<{ manifest: { is_cleaning_media?: boolean; files?: CatalogFileRecord[] } }>(`/api/tapes/${barcode}/manifest`)
    }

    async getTapeAlerts(barcode: string, limit = 50) {
        return this.request<{ alerts: TapeAlertRecord[] }>(`/api/tapes/${barcode}/alerts?limit=${limit}`)
    }

    async getCalibrationInfo() {
        return this.request<{
            potential_logical_paths: string[],
            physical_drive_count: number,
            inventory: Array<Tape & { slot?: number }>,
            current_mapping: Record<string, string>
        }>('/api/library/calibration/info')
    }

    async identifyCalibrationDrive(mtxIndex: number, barcode: string) {
        return this.request<{ logical_path: string }>('/api/library/calibration/identify', {
            method: 'POST',
            body: JSON.stringify({ mtx_index: mtxIndex, barcode })
        })
    }

    async saveCalibrationMapping(mapping: Record<string, string>) {
        return this.request<{ success: boolean }>('/api/library/calibration/save', {
            method: 'POST',
            body: JSON.stringify({ mapping })
        })
    }

    async autoAliasTapes(overwrite = false) {
        return this.request<{ count: number }>('/api/tapes/auto-alias', {
            method: 'POST',
            body: JSON.stringify({ overwrite })
        })
    }

    async cleanDrive(driveId = 0) {
        return this.request<{ success: boolean; message: string }>('/api/drive/clean', {
            method: 'POST',
            body: JSON.stringify({ drive_id: driveId })
        })
    }

    // Restore
    async initiateRestore(data: {
        files: (string | { id?: number; file_path: string })[];
        destination: string;
        tape_barcode?: string;
        restoreType?: 'file' | 'system';
        confirm?: boolean;
        overwrite?: boolean;
        encryption_password?: string;
        simulation_mode?: boolean;
    }) {
        return this.request<{ restore_id: number; required_tapes: string[] }>('/api/restore/start', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async confirmTape(restoreId: number, barcode: string) {
        return this.request('/api/restore/' + restoreId + '/confirm-tape', {
            method: 'POST',
            body: JSON.stringify({ tape_barcode: barcode })
        })
    }

    async verifyTape(barcode: string, encryptionPassword?: string) {
        return this.request<{ verified?: boolean; verified_count?: number; failed_count?: number; message?: string; summary_text?: string }>('/api/restore/verify-tape', {
            method: 'POST',
            body: JSON.stringify({ barcode, encryption_password: encryptionPassword })
        })
    }

    async getRestoreJobs(limit = 50) {
        return this.request<{ jobs: RestoreJobRecord[] }>(`/api/restore/jobs?limit=${limit}`)
    }

    async getVerificationReports(limit = 50) {
        const res = await this.request<VerificationReport[] | { reports?: VerificationReport[] }>(`/api/verification/reports?limit=${limit}`)
        if (res.success && res.data) {
            const list = Array.isArray(res.data) ? res.data : (res.data.reports || [])
            return { success: true as const, data: list }
        }
        return { success: false as const, error: res.error, data: [] as VerificationReport[] }
    }

    // Audit
    async getAuditLog(limit = 100, offset = 0) {
        return this.request<{ entries: Array<{ id?: number; created_at?: string; timestamp?: string; username: string; action: string; detail: string; details?: string; message?: string }>; limit?: number; offset?: number }>(
            `/api/audit?limit=${limit}&offset=${offset}`
        )
    }

    async verifyAuditChain() {
        return this.request<{ valid: boolean; total_entries: number; verified: number; legacy_entries: number; checkpoint_verified?: boolean; empty?: boolean; first_invalid_id?: number; error?: string }>('/api/audit/verify')
    }

    async getComplianceStats() {
        return this.request<Record<string, unknown>>('/api/audit/compliance-stats')
    }

    async getComplianceReport() {
        return this.request<Record<string, unknown>>('/api/audit/compliance-report')
    }

    // Logs
    async getLogs(params: { level?: string; category?: string; limit?: number; offset?: number; since_id?: string }) {
        const searchParams = new URLSearchParams()
        Object.entries(params).forEach(([k, v]) => {
            if (v !== undefined && v !== null) searchParams.set(k, String(v))
        })
        return this.request<{ logs?: unknown[] }>(`/api/logs?${searchParams.toString()}`)
    }

    async logFrontendError(data: { level: string; message: string; category?: string; details?: unknown }) {
        return this.request<void>('/api/frontend/log', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async cleanupLogs(retentionDays = 30) {
        return this.request<{ deleted_count: number }>('/api/logs/cleanup', {
            method: 'POST',
            body: JSON.stringify({ retention_days: retentionDays })
        })
    }

    async getLogStats() {
        return this.request<Record<string, unknown>>('/api/logs/stats')
    }

    // Dashboard / System Status
    async getHealth() {
        return this.request<{ status: string; version: string; uptime?: number }>('/api/healthz')
    }

    async getDriveHealth() {
        return this.request<{
            drives: Array<{
                id: string;
                type: string;
                serial?: string;
                status: 'idle' | 'busy' | 'in_use' | 'error' | 'offline' | 'reading' | 'writing';
                current_tape?: string;
                head_hours?: number;
                cleaning_needed?: boolean;
            }>
        }>('/api/drive/health')
    }

    async getPredictiveDriveHealth() {
        return this.request<{
            data?: Record<string, {
                drive_id: string;
                device_path?: string;
                score: number;
                status: 'healthy' | 'degraded' | 'critical' | 'unknown';
                alert_stats?: { critical: number; warning: number; info: number; total: number };
                period_days?: number;
                updated_at?: string;
            }>
        }>('/api/system/health/drives')
    }

    async getSystemStats() {
        return this.request<SystemInfo>('/api/system/stats')
    }

    async getMailSlotConfig() {
        return this.request<{
            enabled: boolean;
            auto_detect: boolean;
            manual_index?: number;
        }>('/api/system/mailslots')
    }

    async updateMailSlotConfig(config: {
        enabled?: boolean;
        auto_detect?: boolean;
        manual_index?: number | null;
    }) {
        return this.request<{ message: string }>('/api/system/mailslots', {
            method: 'POST',
            body: JSON.stringify(config)
        })
    }

    // KMS
    async getKMSConfig() {
        return this.request<{
            type: 'local' | 'vault';
            vault_addr: string;
            mount_path: string;
            vault_token_configured: boolean;
        }>('/api/kms/config')
    }

    async updateKMSConfig(config: { type: 'local' | 'vault'; vault_addr?: string; mount_path?: string; vault_token?: string }) {
        return this.request<{ message: string }>('/api/kms/config', {
            method: 'POST',
            body: JSON.stringify(config)
        })
    }

    async rotateKmsKey() {
        return this.request<{ message: string }>('/api/kms/rotate', {
            method: 'POST'
        })
    }

    // Streaming
    async getStreamingConfig() {
        return this.request<{
            enabled: boolean;
            max_queue_size_gb: number;
            max_queue_files: number;
            producer_threads: number;
            staging_dir: string;
        }>('/api/system/streaming')
    }

    async updateStreamingConfig(config: { enabled: boolean; max_queue_size_gb: number; max_queue_files: number; producer_threads: number }) {
        return this.request<{ message: string }>('/api/system/streaming', {
            method: 'POST',
            body: JSON.stringify(config)
        })
    }

    async getSystemInfo() {
        return this.request<{
            version: string;
            hostname: string;
            uptime: number;
            load_avg: [number, number, number];
            hardware_available: boolean;
            hardware_reason: string | null;
        }>('/api/system/info')
    }

    async getSSHPublicKey() {
        return this.request<{ success: boolean; public_key: string }>('/api/system/ssh-key')
    }

    // Catalog & Files
    async searchFiles(params: { query?: string; job_id?: number; tape_barcode?: string; extension?: string; limit?: number; offset?: number }) {
        return this.request<{ files: CatalogFileRecord[]; total: number; count?: number; limit: number; offset: number; has_more?: boolean }>('/api/files/search', {
            method: 'POST',
            body: JSON.stringify(params)
        })
    }

    async getFilesByTape(barcode: string) {
        return this.request<{ files: CatalogFileRecord[]; count: number }>(`/api/files/by-tape/${barcode}`)
    }

    async getFilesByJob(jobId: number) {
        return this.request<{ files: CatalogFileRecord[]; count: number }>(`/api/files/by-job/${jobId}`)
    }

    async exportCatalog(tapeBarcode: string) {
        return this.request<{ message: string }>('/api/catalog/export', {
            method: 'POST',
            body: JSON.stringify({ tape_barcode: tapeBarcode })
        })
    }

    async importCatalog(tapeBarcode: string) {
        return this.request<{ message: string; catalog_info: { backup_sets?: number; total_files?: number; [key: string]: unknown } }>('/api/catalog/import', {
            method: 'POST',
            body: JSON.stringify({ tape_barcode: tapeBarcode })
        })
    }
    async importCatalogFile(catalog: Record<string, unknown>, allowUntrusted = false) {
        return this.request<{ message: string; catalog_info: { backup_sets?: number; total_files?: number; [key: string]: unknown } }>('/api/catalog/import-file', {
            method: 'POST',
            body: JSON.stringify({ catalog, allow_untrusted: allowUntrusted })
        })
    }
    async syncCatalog() {
        return this.request<{ message: string; results: string[] }>('/api/catalog/sync', {
            method: 'POST'
        })
    }

    // Disaster Recovery
    async scanTapeForCatalog(tapeBarcode: string) {
        return this.request<{ catalog: Record<string, unknown>; catalogs?: Array<Record<string, unknown>>; trust_level: string; verification_message: string; discovery_token?: string }>('/api/recovery/scan-tape', {
            method: 'POST',
            body: JSON.stringify({ tape_barcode: tapeBarcode })
        })
    }

    async importScannedCatalog(discoveryToken: string) {
        return this.request<{ files_imported: number; created?: number; matched?: number; rejected?: number; incomplete?: number; message?: string }>('/api/recovery/import', {
            method: 'POST',
            body: JSON.stringify({ discovery_token: discoveryToken })
        })
    }

    async startEmergencyDump(tapeBarcode: string, destination: string) {
        return this.request<{ job_id: number; message?: string }>('/api/recovery/emergency-dump', {
            method: 'POST',
            body: JSON.stringify({ barcode: tapeBarcode, destination })
        })
    }

    async rebuildCatalog(params: { tape_barcodes?: string[]; scan_all?: boolean }) {
        return this.request<Partial<LibraryRebuildSummary> & { summary?: LibraryRebuildSummary; discovery_token?: string; message?: string }>('/api/recovery/rebuild', {
            method: 'POST',
            body: JSON.stringify(params)
        })
    }

    async getRecoveryStatus() {
        return this.request<{ status: string; catalogs_discovered?: number; trust_results?: Record<string, unknown> }>('/api/recovery/status')
    }

    async getExternalCatalogBackups() {
        return this.request<{ backups: Array<Record<string, unknown>> }>('/api/catalog/external-backups')
    }

    // Sources
    async getSources() {
        return this.request<{ sources: SourceItem[] }>('/api/sources')
    }

    async createSource(data: { name: string; type: string; config: Record<string, unknown> }) {
        return this.request<{ message: string }>('/api/sources', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async deleteSource(sourceId: number) {
        return this.request<void>(`/api/sources/${sourceId}`, { method: 'DELETE' })
    }

    async testSourceConnection(data: { name: string; type: string; config: Record<string, unknown> }) {
        return this.request<{ message: string }>('/api/sources/test', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async estimatePathSize(path: string) {
        return this.request<{ total_size: number; file_count: number }>('/api/files/estimate-size', {
            method: 'POST',
            body: JSON.stringify({ path })
        })
    }

    async checkTapeCapacity(requiredBytes: number, tapes: string[]) {
        return this.request<{
            result: {
                sufficient: boolean;
                total_available: number;
                tapes: Array<Record<string, unknown>>;
                shortage: number;
            }
        }>('/api/tapes/capacity-check', {
            method: 'POST',
            body: JSON.stringify({ required_bytes: requiredBytes, tapes: tapes })
        })
    }

    // Diagnostics
    async runDiagnostics() {
        return this.request<{ message: string; job_id: number }>('/api/diagnostics/run', { method: 'POST' })
    }

    async getDiagnosticsHealth() {
        return this.request<{ overall?: string; timestamp?: string; checks?: Array<{ name: string; status: string; message?: string }> }>('/api/diagnostics/health')
    }

    async getDiagnosticsReports(limit = 20) {
        return this.request<{ reports: DiagnosticReportRecord[] }>(`/api/diagnostics/reports?limit=${limit}`)
    }

    async deleteDiagnosticsReport(reportId: number) {
        return this.request<{ message: string }>(`/api/diagnostics/reports/${reportId}`, { method: 'DELETE' })
    }

    async generateSupportBundle() {
        return this.request<{ message: string; bundle_path: string }>('/api/diagnostics/bundle', { method: 'POST' })
    }

    async downloadBlob(endpoint: string, fallbackFilename: string): Promise<{ success: boolean; error?: string }> {
        const token = localStorage.getItem('token')
        try {
            const url = endpoint.startsWith('http') ? endpoint : `${this.baseUrl}${endpoint}`
            const res = await fetch(url, {
                method: 'GET',
                credentials: 'include',
                headers: token ? { 'Authorization': `Bearer ${token}` } : {},
            })
            if (res.status === 401) {
                localStorage.removeItem('token')
                window.dispatchEvent(new CustomEvent('fossilsafe:unauthorized'))
                return { success: false, error: 'Session expired' }
            }
            if (!res.ok) {
                let errMsg = `Download failed (${res.status})`
                try {
                    const errJson = await res.json()
                    errMsg = errJson.error?.message || errJson.error || errMsg
                } catch {
                    // Non-JSON error body
                }
                return { success: false, error: errMsg }
            }
            const blob = await res.blob()
            const disp = res.headers.get('content-disposition') || ''
            const match = disp.match(/filename="?([^";]+)"?/i)
            const filename = match?.[1] || fallbackFilename
            const objectUrl = URL.createObjectURL(blob)
            const a = document.createElement('a')
            a.href = objectUrl
            a.download = filename
            document.body.appendChild(a)
            a.click()
            a.remove()
            setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
            return { success: true }
        } catch (err) {
            return { success: false, error: err instanceof Error ? err.message : 'Download failed' }
        }
    }

    getSupportBundleUrl(path: string) {
        return `${this.baseUrl}/api/diagnostics/bundle/download?path=${encodeURIComponent(path)}`
    }

    async getDiagnosticsReportDownloadUrl(reportId: number, kind: 'json' | 'text' = 'json') {
        return `${this.baseUrl}/api/diagnostics/reports/${reportId}/download?kind=${kind}`
    }

    // Libraries
    async listLibraries() {
        return this.request<{ data: { id: string; display_name: string; is_default: boolean }[] }>('/api/system/libraries')
    }

    // Audit History
    async getAuditVerificationHistory(limit = 50) {
        return this.request<{ history: Array<{ id?: number; timestamp?: string; verified_at?: string; valid: boolean; total_entries: number; verified_count?: number; error_message?: string }> }>(`/api/audit/verification-history?limit=${limit}`)
    }

    // KMS Status
    async getKMSStatus() {
        return this.request<{
            type: string;
            available: boolean;
            vault_addr?: string;
            mount_path?: string;
            key_store_path?: string;
            key_count?: number;
            error?: string;
        }>('/api/kms/status')
    }

    // Webhooks
    async getWebhooks() {
        return this.request<{ webhooks: WebhookRecord[] }>('/api/webhooks')
    }

    async createWebhook(data: { url: string; name?: string; event_types?: string[]; secret?: string }) {
        return this.request<{ id: number }>('/api/webhooks', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async deleteWebhook(id: number) {
        return this.request<void>(`/api/webhooks/${id}`, { method: 'DELETE' })
    }

    async testWebhook(data: { url: string; secret?: string }) {
        return this.request<{ status: number; success: boolean; response: string }>('/api/webhooks/test', {
            method: 'POST',
            body: JSON.stringify(data)
        })
    }

    async getBackupSets() {
        return this.request<{ backup_sets: BackupSet[] }>('/api/backup-sets')
    }

    async getBackupSetDetails(id: string) {
        return this.request<{ backup_set: BackupSet; snapshots: Snapshot[] }>(`/api/backup-sets/${id}`)
    }

    async getBackupSetGraph(id: string) {
        return this.request<{ graph: GraphData }>(`/api/backup-sets/${id}/graph`)
    }

    async getLibraryReconciliation() {
        return this.request<{
            reconciliation: {
                db_only?: Array<{ barcode: string; db_slot?: number | null }>;
                library_only?: Array<{ barcode: string; library_slot?: number | null }>;
                slot_mismatch?: Array<{ barcode: string; db_slot?: number | null; library_slot?: number | null }>;
                matched?: string[];
                unknown_drives?: Array<{ drive?: number | null; source_slot?: number | null }>;
                drive_release_blocks?: Record<string, {
                    drive?: number;
                    barcode?: string | null;
                    last_confirmed_step?: string;
                    error?: string;
                    next_action?: string;
                    timestamp?: string;
                }>;
                needs_reconciliation?: boolean;
            };
        }>('/api/library/reconcile')
    }

    async clearDriveReleaseBlock(drive: number, expectedBarcode?: string) {
        const action: Record<string, unknown> = { type: 'clear_drive_block', drive }
        if (expectedBarcode) action.expected_barcode = expectedBarcode
        return this.request<{
            results: Array<{ drive: number; expected_barcode?: string | null; action: string; success: boolean; message?: string }>
        }>('/api/library/reconcile', {
            method: 'POST',
            body: JSON.stringify({ actions: [action] }),
        })
    }
}

export const api = new ApiClient()
