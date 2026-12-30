export type FeatureStatus =
    | 'implemented'
    | 'conditional'
    | 'experimental'
    | 'unavailable';

export type ManualSectionGroup =
    | 'Foundations'
    | 'Operations'
    | 'Backup & Recovery'
    | 'Administration & Platform';

export interface ManualOption {
    name: string;
    defaultVal: string;
    notes: string;
}

export interface ManualCodeExample {
    label: string;
    code: string;
}

export interface ManualSubsection {
    id: string;
    title: string;
    status: FeatureStatus;
    whereToFind: string;
    purpose: string;
    prerequisites?: string[];
    permissions: string;
    options?: ManualOption[];
    procedure?: string[];
    expectedResult: string;
    risks?: string[];
    limitations?: string[];
    failureRecovery?: string[];
    codeExamples?: ManualCodeExample[];
    relatedSections?: string[];
}

export interface ManualSection {
    id: string;
    group: ManualSectionGroup;
    title: string;
    shortTitle: string;
    summary: string;
    icon: string;
    routePaths: string[];
    keywords: string[];
    subsections: ManualSubsection[];
}

export const FEATURE_STATUS_META: Record<
    FeatureStatus,
    { label: string; description: string; badgeClass: string }
> = {
    implemented: {
        label: 'Implemented',
        description: 'Supported and active in the current appliance release.',
        badgeClass: 'bg-primary/15 text-primary border-primary/30',
    },
    conditional: {
        label: 'Conditional',
        description: 'Requires specific hardware, setup configuration, or source type.',
        badgeClass: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
    },
    experimental: {
        label: 'Experimental',
        description: 'Early capability subject to hardware variance or workflow constraints.',
        badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    },
    unavailable: {
        label: 'Unavailable (Alpha)',
        description: 'Not enabled or returns HTTP 501 / stub response in this alpha build.',
        badgeClass: 'bg-zinc-800 text-[#a1a1aa] border-[#3f3f46]',
    },
};

export const MANUAL_GROUPS: ManualSectionGroup[] = [
    'Foundations',
    'Operations',
    'Backup & Recovery',
    'Administration & Platform',
];

export const MANUAL_SECTIONS: ManualSection[] = [
    {
        id: 'getting-started',
        group: 'Foundations',
        title: 'Getting Started & Initial Onboarding',
        shortTitle: 'Getting Started',
        summary: 'Initial administrator setup, hardware detection, sign-in, two-factor authentication, and SSO.',
        icon: 'download',
        routePaths: ['/setup', '/login'],
        keywords: ['setup', 'onboarding', 'wizard', 'login', 'password', '2fa', 'totp', 'sso', 'oidc', 'drive-only', 'library', 'lockout'],
        subsections: [
            {
                id: 'first-run-wizard',
                title: 'First-Run Onboarding (Initial Setup)',
                status: 'implemented',
                whereToFind: 'Displayed automatically on initial access (`https://<host>`) before any user account exists',
                purpose: 'Creates the first Administrator user, checks detected tape hardware, optionally selects Library vs. Drive-Only mode, and initializes blank cartridges.',
                prerequisites: ['Fresh appliance database containing zero user accounts (`GET /api/auth/setup-status` reports setup required).'],
                permissions: 'Open before initial account creation when `setup_mode` is `relaxed`; requires the `api_key` from `/etc/fossilsafe/config.json` when `setup_mode` is `secure`.',
                options: [
                    { name: 'Admin Credentials', defaultVal: 'Minimum 8-char password', notes: 'Stored using Argon2id password hashing.' },
                    { name: 'Library vs. Drive-Only', defaultVal: 'Auto-detected', notes: 'Selects robotic changer operation or standalone manual-load drive operation.' },
                    { name: 'Initial Tape Formatting', defaultVal: 'Optional', notes: 'Formats selected cartridges with LTFS during onboarding (can be skipped and performed later by an Admin).' },
                ],
                procedure: [
                    'Verify `setup_mode` (`relaxed` or `secure`) and enter the appliance API key if prompted.',
                    'Create the initial Administrator username and strong password (and enroll TOTP 2FA unless Disaster Recovery setup mode is selected).',
                    'Review detected changer/drives and complete onboarding.',
                ],
                expectedResult: 'The administrator account is created, an authenticated session begins, and the Dashboard loads.',
                limitations: [
                    'The completion toggle that offers a guided onboarding tour is stored locally in the browser and does not launch an interactive tour yet.',
                ],
                failureRecovery: [
                    'If drives appear offline during initial setup, finish creating the admin user, enter the UI, and verify device paths in `Settings` -> `Maintenance` -> `Library Configuration`.',
                ],
                relatedSections: ['dashboard', 'settings'],
            },
            {
                id: 'login-auth',
                title: 'Sign-In, 2FA, OIDC/SSO & Lockouts',
                status: 'implemented',
                whereToFind: 'Sign-in screen (`FossilSafe` login prompt when unauthenticated)',
                purpose: 'Authenticates operators with a local username/password (+ optional 6-digit TOTP authenticator code) or via an organization OIDC identity provider with ID token validation.',
                prerequisites: ['An existing local account, or an enabled OIDC provider configured under `Settings` -> `SSO/OIDC`.'],
                permissions: 'Public sign-in screen. Enforces 5 failed login, 2FA, or API key attempts within 5 minutes -> 15-minute HTTP `429` lockout.',
                procedure: [
                    'Enter your local username and password (plus 6-digit TOTP code if 2FA is active on your account).',
                    'Or select the SSO sign-in option to authenticate through your OIDC provider (accounts with native TOTP enabled complete a 6-digit verification step via `POST /api/auth/2fa/verify` before API access unlocks).',
                ],
                expectedResult: 'Creates an `HttpOnly` 24-hour session cookie (`session_token`) and opens the Dashboard.',
                failureRecovery: [
                    'After 5 failed attempts, wait 15 minutes for the in-memory lockout window to expire (or restart `fossilsafe.service` from the host). If a password or 2FA device is lost, an `Admin` can disable 2FA or recreate access from `Settings` -> `Users`.',
                ],
                relatedSections: ['settings'],
            },
        ],
    },
    {
        id: 'dashboard',
        group: 'Foundations',
        title: 'Dashboard, Library Matrix & Indicators',
        shortTitle: 'Dashboard',
        summary: 'Live library telemetry, visual slot/drive matrix, staging disk health, throughput monitor, slide-out Tape Details drawer, and header status indicators.',
        icon: 'grid_view',
        routePaths: ['/'],
        keywords: ['dashboard', 'matrix', 'slot', 'kpi', 'metrics', 'staging', 'throughput', 'ticker', 'status pill', 'tape details', 'library selector', 'demo mode', 'activity', 'event log'],
        subsections: [
            {
                id: 'dashboard-kpis-matrix',
                title: 'Telemetry Cards, Library Matrix & Header Indicators',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Dashboard` (`/`)',
                purpose: 'Displays cartridge counts, archive capacity, staging disk usage, feeder vs. tape write throughput, active job progress, and a clickable map of robotic slots and drives.',
                prerequisites: ['Authenticated session (`Viewer`, `Operator`, or `Admin`).'],
                permissions: 'Viewing requires `Viewer` or higher; quick actions inside the drawer enforce `Operator` or `Admin` roles depending on the action.',
                options: [
                    { name: 'Header Status Pill', defaultVal: 'Auto-refreshed (15s)', notes: '`System Online` (green), `Minor Issues` (amber degraded), or `System Offline` (red).' },
                    { name: 'Footer System Ticker', defaultVal: 'Scrolling', notes: 'Shows Uptime, CPU Load, Drives Busy, Tape Count, Used Storage, Active Jobs, and Cleaning status, with a `Pause` / `Play` toggle.' },
                    { name: 'Library Matrix Indicators', defaultVal: 'Live state', notes: '`Online` (green), `Busy` (amber), `Error` (red), `Empty` (muted gray), and WORM Lock protection indicator.' },
                ],
                procedure: [
                    'Check the header status pill and Staging Health card before starting large backups.',
                    'Click any occupied slot or drive in `Library Matrix` to inspect the cartridge in the right-hand `Tape Details` drawer (`Restore`, `Unload`, `Export`, `Lock`, `Erase`), or select multiple slots on `Dashboard` to open the bottom `Bulk Actions Bar` (`Format`, `Erase`).',
                ],
                expectedResult: 'Single selection opens the `Tape Details` drawer with cartridge barcode, alias, Archive ID, used capacity, `Object Manifest`, `Predictive Reliability`, WORM lock status, and permitted actions; multi-slot selection activates the bottom `Bulk Actions Bar`.',
                limitations: [
                    'When multiple libraries are defined in `config.json`, `Equipment` displays an `Active Library` single-context indicator (`read-only`); multi-library runtime switching is not active in this alpha build.',
                    'When `Demo Mode` is enabled (`Settings` -> `General`), the UI displays synthetic metrics instead of live hardware telemetry. Disable `Demo Mode` before real operations.',
                ],
                relatedSections: ['tapes', 'equipment', 'jobs'],
            },
            {
                id: 'tape-details-drawer',
                title: 'Slide-Out Tape Details Drawer & Dashboard Bulk Actions',
                status: 'implemented',
                whereToFind: 'Single cartridge: click a slot in `Dashboard` (`Library Matrix`) or any row in `Tapes` (`Tape Details` drawer) | Multi-slot bulk actions: select slots in `Dashboard` (`Library Matrix`) -> bottom `Bulk Actions Bar` (`Format` / `Erase`)',
                purpose: 'Provides single-cartridge actions (`Restore`, `Unload`, `Export`, `Lock`, `Erase`, `Object Manifest`, and `Predictive Reliability`) in the `Tape Details` drawer, and multi-cartridge `Format` / `Erase` actions via the `Dashboard` bottom `Bulk Actions Bar`.',
                prerequisites: ['Occupied tape slot with an identified cartridge barcode.'],
                permissions: 'View (`Viewer+`); `Unload` / `Export` (`Operator+`); `Lock` (WORM), `Erase`, and `Bulk Actions Bar` `Format` / `Erase` (`Admin` required).',
                procedure: [
                    'For one tape, click a slot or table row to open the right-hand `Tape Details` drawer (`Restore`, `Unload`, `Export`, `Lock`, `Erase`).',
                    'For multiple tapes on `Dashboard`, select slots in `Library Matrix` and use the bottom `Bulk Actions Bar` (`Format` or `Erase`).',
                    'Type the exact barcode (or `BULK_FORMAT` / `BULK_WIPE`) when prompted to confirm destructive `Format` or `Erase` actions (`Admin` only).',
                ],
                expectedResult: 'Commands queue or execute immediately with status notifications and live updates.',
                risks: ['`Format` (`mkltfs`) and `Wipe` (`quick`, `format`, `secure`) erase access to existing cartridge data on unlocked tapes.'],
                relatedSections: ['tapes', 'restore'],
            },
            {
                id: 'recent-activity-stream',
                title: 'Recent Activity & Real-Time Updates',
                status: 'implemented',
                whereToFind: '`Dashboard` -> `Recent Activity` table + live Socket.IO event connection',
                purpose: 'Displays recent jobs, scan updates, hardware events, and operational warnings streamed live to the browser.',
                prerequisites: ['Active WebSocket/polling connection with an authenticated session token.'],
                permissions: '`Viewer` or higher.',
                expectedResult: 'Table rows and progress bars update automatically as jobs run or complete.',
                failureRecovery: ['If real-time updates stop refreshing after network interruption or idle expiry, reload the page or re-sign in; check `journalctl -u fossilsafe` on the host if the header status pill shows `System Offline`.'],
                relatedSections: ['diagnostics', 'cli-api-ops'],
            },
        ],
    },
    {
        id: 'equipment',
        group: 'Operations',
        title: 'Equipment, Drives, Changers & Calibration',
        shortTitle: 'Equipment',
        summary: 'Physical drives and media changers, manual mount/unmount, permanent WORM lock, drive slot calibration, Drive-Only mode, TapeAlerts, and udev naming.',
        icon: 'inventory_2',
        routePaths: ['/equipment'],
        keywords: ['equipment', 'drive', 'changer', 'library', 'calibration', 'calibrate', 'mount', 'unmount', 'worm', 'drive-only', 'sg_logs', 'tapealerts', 'udev', 'cleaning'],
        subsections: [
            {
                id: 'drives-changer-controls',
                title: 'Physical Drives & Media Changers',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Equipment` (`/equipment` — `Equipment Topology`)',
                purpose: 'Displays `Physical Drives` (`DRV-*`) and `Media Changers` (`LIB-*`), loaded barcodes, `sg_logs` TapeAlert health, manual Unmount, and Permanent WORM lock.',
                prerequisites: ['Persistent udev device symlinks (`/dev/fossilsafe-changer`, `/dev/fossilsafe-drive-nst`, `/dev/fossilsafe-drive-sg`) or configured SCSI paths.'],
                permissions: 'View (`Viewer+`); Unmount / Drive Clean (`Operator+`); Apply Permanent WORM Lock (`Admin` required).',
                procedure: [
                    'Inspect drive idle/busy state and cleaning indicators before running maintenance.',
                    'Use `Unmount` and confirm in the dialog to return a mounted cartridge back to its home storage slot.',
                    'Apply Permanent WORM Lock (Admin only) only after confirming retention compliance needs.',
                ],
                expectedResult: 'Hardware cards reflect live SCSI status (`mtx`/`mt`) and TapeAlert 30-day health scores (`<50` critical, `<85` degraded, `>=85` healthy).',
                risks: [
                    'Applying a WORM retention lock prevents formatting, wiping, or reclaiming that cartridge until retention expires.',
                ],
                limitations: [
                    'Predictive TapeAlert log pages (`0x2E`) vary by drive manufacturer and SAS controller pass-through behavior.',
                ],
                failureRecovery: [
                    'If a tape remains in a drive after an interrupted operation, inspect resource locks under `Settings` -> `Maintenance` or run `Force Unload` (Admin) after verifying no worker is still writing.',
                ],
                relatedSections: ['tapes', 'diagnostics'],
            },
            {
                id: 'calibration-wizard',
                title: 'Calibrate Drive Map (Multi-Drive Slot Correlation)',
                status: 'conditional',
                whereToFind: '`Equipment` -> `Calibrate Drive Map`',
                purpose: 'Matches Linux `/dev/nst*` drive device nodes to robotic changer `Data Transfer Element` indices so multi-drive libraries never address the wrong drive.',
                prerequisites: ['Robotic library attached (unavailable in Drive-Only mode), no active jobs, at least one scratch cartridge available.'],
                permissions: '`Admin` required (`/api/library/calibration/*`).',
                procedure: [
                    'Open `Calibrate Drive Map` on the Equipment page.',
                    'Confirm the library is idle and run the guided probe sequence that loads a tape and identifies the corresponding `/dev/nst*` device.',
                    'Save the verified mapping to configuration and restart `fossilsafe.service` to apply.',
                ],
                expectedResult: 'Verified physical-to-logical drive indices persist under `tape.drive_devices` / `tape.drive_mapping`.',
                risks: ['Moves a physical cartridge into drives during calibration; do not run while external tape tools access the changer.'],
                relatedSections: ['tapes', 'settings'],
            },
            {
                id: 'drive-only-mode',
                title: 'Standalone Drive-Only Mode',
                status: 'conditional',
                whereToFind: '`Equipment` / Initial Setup / `Tape Details` & Restore media prompts',
                purpose: 'Supports standalone LTO drives without a robotic changer by prompting the operator to insert and eject cartridges manually.',
                prerequisites: ['Drive-Only mode enabled in configuration (`tape.drive_only: true`) or no robotic changer detected.'],
                permissions: '`Operator` or `Admin`.',
                procedure: [
                    'Physically insert the requested tape cartridge into the LTO drive.',
                    'Confirm the inserted cartridge barcode when prompted in the UI.',
                    'Eject media only after the operation completes and unload/eject confirmation finishes.',
                ],
                expectedResult: 'Backups and restores execute without issuing `mtx` library robot commands.',
                limitations: ['Multi-tape workflows require manual operator swaps between volumes.'],
                relatedSections: ['tapes', 'restore'],
            },
        ],
    },
    {
        id: 'tapes',
        group: 'Operations',
        title: 'Tape Inventory, Scanning, Formatting, Wiping & LTFS',
        shortTitle: 'Tape Inventory',
        summary: 'Cartridge states, Scan Library (`fast`), REST Deep Scan, Admin-only LTFS formatting and Erase modes (`quick`, `format`, `secure`), cleaning tapes, reclamation, and LTFS portability limits.',
        icon: 'hard_drive',
        routePaths: ['/tapes'],
        keywords: ['tapes', 'inventory', 'scan', 'scan library', 'fast scan', 'deep scan', 'format', 'mkltfs', 'wipe', 'erase', 'erase_mode', 'quick', 'rewind', 'weof', 'secure', 'cleaning', 'worm', 'portability', 'ltfs', 'reclaim', 'duplicate', 'export'],
        subsections: [
            {
                id: 'inventory-scans',
                title: 'Tape States, Fast Scan Library & REST Deep Scan',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Tapes` (`/tapes`) -> `Scan Library` button (toolbar also includes `Clean`, `Import Tape`, `Refresh`, and Drive-Only `MANUAL BARCODE` + `Load`)',
                purpose: 'Synchronizes the FossilSafe SQLite inventory with physical changer slots and drives and manages cartridge barcode loading or cleaning.',
                prerequisites: ['Robotic changer idle with no active backup, restore, format, or wipe job running (or Drive-Only `MANUAL BARCODE` entered before `Load`).'],
                permissions: '`Operator` or `Admin`.',
                options: [
                    { name: 'Scan Library (`mode=fast`)', defaultVal: '~2-5s (UI button)', notes: 'Triggered by the single `Scan Library` button on `Tapes` (`POST /api/library/scan` with `mode=fast`). Runs `mtx status` to update slot and drive occupancy quickly.' },
                    { name: 'Deep Scan (`mode=deep`)', defaultVal: 'Cooldown guarded (REST API)', notes: 'API-only (`POST /api/library/scan` with `mode=deep`); no separate button exists on the `Tapes` page. Runs `mtx inventory` + `mtx status`, enforced by `tape.deep_scan_interval_seconds` cooldown (HTTP `429`) and active-task locks (HTTP `409`).' },
                ],
                expectedResult: 'Tape table updates with cartridge barcode, alias, slot location, status (`available`, `in_use`, `empty`, `cleaning`, `error`), capacity used/total, and format state.',
                limitations: [
                    'The `Tapes` page exposes one `Scan Library` button (`fast` mode); invoke Deep Scan (`mode=deep`) directly via the REST API when a full barcode inventory pass (`mtx inventory`) is needed.',
                ],
                failureRecovery: [
                    'If a Deep Scan REST call returns HTTP `409`, wait for active tape jobs or maintenance tasks to finish; if HTTP `429`, use `Scan Library` (`fast`) or wait until the cooldown interval elapses.',
                    'If an unload or unmount fails to confirm LTFS daemon exit and zero open device handles (`fuser`/`/proc`), the drive is latched in `drive_release_blocked` state (refusing subsequent load, mount, or unload without forced `umount -f`). Confirm the drive is idle manually and reconcile via `Equipment` (`Reconcile & Clear Release Block`), `fsafe-cli tape clear-drive-block`, or `POST /api/library/reconcile` (`admin` required) before retrying.',
                ],
                relatedSections: ['equipment', 'dashboard'],
            },
            {
                id: 'formatting-wiping',
                title: 'LTFS Formatting, Erase & Wipe Modes (`quick`, `format`, `secure`)',
                status: 'implemented',
                whereToFind: 'Single tape: `Tapes` (`/tapes`) or `Dashboard` -> click tape -> `Tape Details` drawer (`Erase`) | Bulk selection: `Dashboard` (`/`) -> select slots in `Library Matrix` -> bottom `Bulk Actions Bar` (`Format` / `Erase`)',
                purpose: 'Formats unlocked cartridges with LTFS (`mkltfs`) or erases media using `quick`, `format`, or `secure` mode.',
                prerequisites: ['Target cartridge must not have an active WORM lock, must not be a cleaning cartridge (`CLN*` / `*CU`), and must not be reserved by an active job.'],
                permissions: '`Admin` required for both single (`Tape Details` -> `Erase`) and bulk (`Dashboard` `Bulk Actions Bar` `Format` / `Erase`) operations. Typed confirmation is required (`<barcode>` for single tape; `BULK_FORMAT` or `BULK_WIPE` for bulk operations).',
                options: [
                    { name: 'quick (Quick Erase)', defaultVal: 'Default (~5s)', notes: 'Runs `mt rewind` followed by `mt weof` to write an end-of-file/EOD mark at beginning of tape. Removes logical filesystem access quickly; magnetic blocks beyond EOD are not overwritten.' },
                    { name: 'format (Reformat LTFS)', defaultVal: '~30-90s', notes: 'Runs `mkltfs` to write a fresh LTFS index so the cartridge can be mounted immediately for new jobs.' },
                    { name: 'secure (Secure Erase)', defaultVal: 'Several hours (default timeout 7200s)', notes: 'Issues `mt erase` to run a drive-level full-media erase while polling `sg_requests --progress` every 15s (timeout controlled by `tape.erase_timeout_seconds`). Time depends on LTO generation and drive speed.' },
                ],
                procedure: [
                    'For a single cartridge, open `Tapes` or `Dashboard`, click the cartridge to open `Tape Details`, and click `Erase` (or on `Dashboard`, select multiple cartridges in `Library Matrix` and click `Format` or `Erase` in the bottom `Bulk Actions Bar`).',
                    'Choose Quick Erase (`quick`), Reformat (LTFS) (`format`), or Secure Erase (`secure`).',
                    'Type the exact barcode (or `BULK_WIPE` / `BULK_FORMAT`) in the confirmation box before submitting.',
                ],
                expectedResult: 'A background job executes the requested erase/format and updates cartridge status and formatted flags in inventory.',
                risks: [
                    'WARNING: Format and Wipe operations destroy access to existing data on the cartridge and cannot be undone once started.',
                    'Sanitization compliance note: `secure` runs the drive hardware `mt erase` command across the tape, not an independent cryptographic audit; verify whether your compliance standard requires physical degaussing or destruction prior to disposal.',
                ],
                limitations: [
                    'Always verify your selected barcode list carefully before running bulk wipe operations.',
                ],
                relatedSections: ['tapes', 'equipment'],
            },
            {
                id: 'ltfs-portability-worm-cleaning',
                title: 'LTFS Portability, WORM Protection, Cleaning & Reclamation',
                status: 'implemented',
                whereToFind: '`Tapes` inventory badges, `Queue New Job` options, and `Equipment`',
                purpose: 'Explains when cartridges can be mounted directly on other systems, how WORM and cleaning cartridges are guarded, and how manual space reclamation works.',
                prerequisites: ['LTO-5+ drive for LTFS; WORM media for WORM locks; free destination cartridge for duplication or reclamation.'],
                permissions: 'Inventory viewing (`Viewer+`); WORM Lock and Space Reclaim start (`Admin` required); single-tape Import/Export/Load/Unload/Alias (`Operator+`).',
                options: [
                    { name: 'Independent recovery', defaultVal: 'Standard LTFS jobs', notes: 'Mount read-only. Older tapes may lack these files. Verify signed job catalogs with a separately trusted key. Open FOSSILSAFE_README.txt, select a run in FOSSILSAFE_MANIFEST.csv and copy each stored path. FOSSILSAFE_CHECKSUMS.sha256 checks the stored bytes. Verify decoded files against original_sha256. Older tapes may lack these files.' },
                    { name: 'Uncompressed + Unencrypted (`none` / `none`)', defaultVal: 'Standard LTFS', notes: 'Directly readable by standard Linux/macOS/Windows LTFS drivers on other servers.' },
                    { name: 'Compressed (`zstd` / `gzip` / `lz4`)', defaultVal: 'Decompression needed', notes: 'Requires matching decompression tools on external systems or restore through FossilSafe.' },
                    { name: 'Software Encrypted (`FSLTO02\\0`)', defaultVal: 'FossilSafe encrypted format', notes: 'Chunked AES-256-GCM + Scrypt format; external OS LTFS drivers can see the file container only and cannot read plaintext without FossilSafe or compatible decryption using the exact passphrase.' },
                ],
                expectedResult: 'Operators select format options matching offsite portability needs while cleaning and WORM cartridges stay protected from accidental overwrite.',
                risks: [
                    'Direct copying requires compatible LTFS support and plain payloads. Drive encryption requires the original key. Keep a trusted signing public key separately.',
                    'Forgetting a job software encryption passphrase makes encrypted payloads unrecoverable.',
                ],
                limitations: [
                    'Cleaning cartridges stay visible in inventory for maintenance. Data selectors exclude them. Remove any cleaners from older schedules before re-enabling them. Data jobs, calibration, formatting and wiping reject cleaning media.',
                    'Space reclamation copies low-utilization tapes onto a single target tape in drive `0` under `RECLAIM/<barcode>/` (`Admin` only) and does not erase source cartridges automatically.',
                ],
                relatedSections: ['jobs', 'restore', 'recovery'],
            },
        ],
    },
    {
        id: 'jobs',
        group: 'Backup & Recovery',
        title: 'Creating Backup Jobs, Modes, Policies & Hooks',
        shortTitle: 'Backup Jobs',
        summary: 'Job statuses, Queue New Job steps, Backup vs. Archive vs. planned Move semantics, source support, mandatory preflight, compression, encryption, spanning, and hooks.',
        icon: 'list_alt',
        routePaths: ['/jobs'],
        keywords: ['job', 'jobs', 'create', 'queue new job', 'backup', 'archive', 'move', 'delete', 'retention', 'preflight', 'dry-run', 'smb', 'local', 'nfs', 'browser upload', 'compression', 'zstd', 'gzip', 'lz4', 'encryption', 'aes-256-gcm', 'scrypt', 'hardware encryption', 'stenc', 'spanning', 'hooks', 'streaming', 'staging', 'health_check', 'abort', 'cancel', 'warning'],
        subsections: [
            {
                id: 'archive-vs-backup-vs-move',
                title: 'Backup vs. Archive vs. Intended Move Semantics (Deletion Disabled)',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Jobs` (`/jobs`) -> `Queue New Job` (Step 1) and `Schedules` -> `Create` / `Edit Schedule`',
                purpose: 'Clarifies what happens to source files for each job type so operators know why Archive retains source files.',
                prerequisites: ['Supported source (`smb`, `local`, `nfs`, or direct browser upload).'],
                permissions: '`Operator` or `Admin`. Archive jobs require checking the explicit Archive Policy Confirmation box.',
                options: [
                    { name: 'Backup (`backup`)', defaultVal: 'Default (Keep Source)', notes: 'Copies files to LTFS tape (`full` or `incremental`). Source files remain untouched.' },
                    { name: 'Archive (`archive`)', defaultVal: 'Source Retained', notes: 'The wizard requires verification and policy confirmation. Automatic source deletion is disabled. A retention warning means the source was kept. Restore to a separate location and compare against current files before any manual cleanup.' },
                    { name: 'Move *(Planned Future Mode)*', defaultVal: 'Unavailable', notes: 'Automated post-verification deletion is NOT active in this release. Do not rely on Archive jobs to automatically free source disk space.' },
                    { name: 'Health Check (`health_check`)', defaultVal: 'Requires prior job ID', notes: 'Re-validates integrity for an existing completed backup job.' },
                ],
                procedure: [
                    'Choose `Backup (Copy)` for standard recurring backups, or `Archive (Verified Retention)` when verified archival tracking is required.',
                    'Read and check `Archive Policy Confirmation` before submitting an Archive job.',
                    'When an Archive job completes with status `warning`, review job logs and verified restore checks before manually deleting source files.',
                ],
                expectedResult: 'Source data is copied and verified on tape without risking silent data loss from concurrent source edits.',
                risks: [
                    'Why automatic deletion is disabled: another user or application could overwrite, rename, or hold open a source file between backup read and tape verification (even preserving file size or timestamp). Unlinking after verification could destroy newer changes that never reached tape.',
                ],
                relatedSections: ['schedules', 'restore'],
            },
            {
                id: 'source-compatibility',
                title: 'Supported Sources, Direct Paths & Browser Uploads',
                status: 'conditional',
                whereToFind: '`Jobs` -> `Queue New Job` (Step 2) and `Settings` -> `Sources`',
                purpose: 'Selects a configured backup source, a direct local/SMB path, or files uploaded directly from the web browser (`//browser/...`).',
                prerequisites: ['Configured saved source passing connectivity checks, or direct path accessible from the appliance.'],
                permissions: '`Operator` or `Admin`.',
                options: [
                    { name: 'SMB / CIFS (`smb`)', defaultVal: 'Implemented', notes: 'Supported for manual jobs, API jobs, and recurring cron schedules.' },
                    { name: 'Local Directory (`local`)', defaultVal: 'Implemented', notes: 'Supported for manual jobs, API jobs, and recurring cron schedules.' },
                    { name: 'NFS Export (`nfs`)', defaultVal: 'Implemented', notes: 'Requires `nfs-common` on the host; mounts read-only under `/mnt/fossilsafe/nfs/`. Supported for manual jobs, API jobs, and recurring cron schedules.' },
                    { name: 'Browser Upload (`//browser/<session>`)', defaultVal: '16 MiB chunks', notes: 'Uploads local workstation files in chunks into appliance staging before writing to tape.' },
                    { name: 'SSH / Rsync / S3 / B2', defaultVal: 'Implemented (manual/API)', notes: 'Supported in `JobService` and `BackupEngine`: `ssh`/`rsync` require admin-verified host-key pinning (`/api/sources/ssh-host-keys*`), and `s3`/`b2` render ephemeral `0600` `rclone.conf` files removed after each job. Recurring schedules for these types return HTTP `501`.' },
                ],
                expectedResult: 'Source files are enumerated and staged or streamed cleanly into the job pipeline.',
                limitations: [
                    'Browser uploads enforce staging disk free-space checks (HTTP `507` if disk space is insufficient) and a `16 MiB` per-request upload chunk limit.',
                ],
                relatedSections: ['schedules', 'settings'],
            },
            {
                id: 'wizard-options-preflight',
                title: 'Modes, Compression, Encryption, Spanning, Hooks & Preflight',
                status: 'conditional',
                whereToFind: '`Jobs` -> `Queue New Job` (Steps 3-6) and `Jobs Management` (`Active`, `All`, `History` tabs)',
                purpose: 'Configures target tapes, backup mode, compression, software encryption, staging/streaming, hook scripts, and mandatory first-run preflight checks.',
                prerequisites: ['Initialized online LTFS tape(s) and sufficient staging capacity unless direct streaming is enabled.'],
                permissions: '`Operator` or `Admin`.',
                options: [
                    { name: 'Job Statuses', defaultVal: 'Lifecycle', notes: '`queued`, `waiting_for_drive`, `running`, `paused`, `cancel_requested`, `completed`, `warning`, `completed_with_errors`, `failed`, `cancelled`.' },
                    { name: 'Backup Mode', defaultVal: 'full', notes: '`full` writes all selected files; `incremental` computes SHA-256 checksums and copies only new or changed files relative to prior cataloged snapshots.' },
                    { name: 'Compression', defaultVal: 'none', notes: '`none` (standard OS-readable LTFS), `zstd`, `gzip`, or `lz4`.' },
                    { name: 'Encryption', defaultVal: 'none', notes: '`none`, `software` (zero-knowledge chunked AES-256-GCM + Scrypt; `FSLTO02\\0` / streaming `FSLTO03\\0`; passphrase kept in memory only), or `hardware` (LTO-4+ native drive encryption via `stenc`, conditional on installed `stenc` and compatible drive).' },
                    { name: 'Duplication (`duplicate`)', defaultVal: 'false', notes: 'Writes an independent A/B secondary copy (simultaneous dual-drive when two compatible drives are available, otherwise sequential two-pass) with matching compression/encryption codecs and signed v2 catalogs.' },
                    { name: 'Pre/Post Hooks', defaultVal: 'None', notes: 'Runs administrator-placed executable scripts from `/etc/fossilsafe/hooks.d/`.' },
                ],
                procedure: [
                    'Select target cartridge(s), drive index, compression, and optional software encryption passphrase (store the passphrase safely offline — it is never written to disk).',
                    'Run the mandatory `Preflight` check on brand-new job names to validate tape space, source access, and drive availability.',
                    'Confirm and start the job; monitor progress, feeder/ingest throughput, ETA, and logs on the `Jobs` page.',
                ],
                expectedResult: 'The job queues and runs asynchronously until reaching `completed` (or `warning` if Archive retention or non-fatal warnings occurred).',
                risks: [
                    'Losing the software encryption passphrase leaves encrypted backups permanently unrecoverable.',
                    'Use LTFS for whole-file spanning. Each file must fit a cartridge. Raw multi-volume tar is experimental and requires separate media.',
                ],
                failureRecovery: [
                    'If a job fails or is aborted, inspect its timeline/logs under `Jobs` -> `History`, check resource locks under `Settings` -> `Maintenance`, and unmount stuck tapes in `Equipment` if needed.',
                ],
                relatedSections: ['tapes', 'restore', 'backup-sets'],
            },
        ],
    },
    {
        id: 'backup-sets',
        group: 'Backup & Recovery',
        title: 'Tape Set Visualization, Snapshots & Retention',
        shortTitle: 'Backup Sets',
        summary: 'Logical backup set topology view, full/incremental snapshot dependency tracking, and current automated GFS retention status.',
        icon: 'account_tree',
        routePaths: ['/backup-sets'],
        keywords: ['backup sets', 'tape set visualization', 'snapshots', 'topology', 'incremental', 'full', 'retention', 'gfs', 'pruning', 'expiration'],
        subsections: [
            {
                id: 'topology-snapshots',
                title: 'Topology Graph & Snapshot History',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Backup Sets` (`/backup-sets` — `Tape Set Visualization`) -> `Topology` and `Snapshots` tabs',
                purpose: 'Visualizes logical backup sets, full baseline vs. incremental snapshot chains, and which tape barcodes hold each snapshot.',
                prerequisites: ['At least one completed backup or archive job in the catalog.'],
                permissions: 'Read-only (`Viewer`, `Operator`, or `Admin`). No delete action exists on this page.',
                procedure: [
                    'Select a logical set from the `Logical_Sets` list.',
                    'Switch between `Topology` (visual tape/snapshot diagram) and `Snapshots` (detailed job list; click any snapshot for summary details).',
                ],
                expectedResult: 'You can identify every tape cartridge required for a point-in-time incremental restore before mounting media.',
                limitations: [
                    'Automated GFS snapshot expiration and automatic tape pruning are not executed automatically; `/api/retention/evaluate` evaluates policies in dry-run mode by default.',
                ],
                relatedSections: ['jobs', 'restore', 'tapes'],
            },
        ],
    },
    {
        id: 'schedules',
        group: 'Backup & Recovery',
        title: 'Automated Scheduling & 6-Field UTC Cron',
        shortTitle: 'Schedules',
        summary: 'Recurring backup schedules, strict 6-field UTC cron expressions, SMB-only restriction, and fail-closed Archive confirmations.',
        icon: 'calendar_month',
        routePaths: ['/schedules'],
        keywords: ['schedule', 'schedules', 'cron', 'utc', '6-field', 'apscheduler', 'smb', 'archive', 'create schedule', 'edit schedule'],
        subsections: [
            {
                id: 'cron-schedules',
                title: 'Creating & Editing Recurring Schedules',
                status: 'conditional',
                whereToFind: 'Left navigation rail -> `Schedules` (`/schedules`) -> `Create Schedule` or edit an existing row',
                purpose: 'Schedules recurring full or incremental Backup/Archive runs automatically in UTC.',
                prerequisites: ['At least one configured **SMB (`smb`)**, **local (`local`)**, or **NFS (`nfs`)** source and initialized LTFS tapes.'],
                permissions: '`Operator` or `Admin`.',
                options: [
                    { name: 'Cron Expression', defaultVal: '6-field UTC (required)', notes: 'Format: `second minute hour day month day_of_week` (e.g. `0 0 2 * * 0` = Sundays 02:00:00 UTC). Standard 5-field cron expressions are rejected.' },
                    { name: 'Allowed Sources', defaultVal: 'SMB, local, NFS', notes: 'Other source types (`s3`, `ssh`, `rsync`, `b2`) are disabled in the schedule form and return HTTP `501` at the API.' },
                    { name: 'Bandwidth Limit (MiB/s)', defaultVal: 'Unlimited (blank)', notes: 'Optional cap between `1` and `10000` MiB/s applied to payload encoding and LTFS tape writes.' },
                    { name: 'Archive Schedule Notice', defaultVal: 'Explicit checkbox', notes: 'Requires confirming Archive policy (re-confirmation required in Edit Schedule if changing the target source). Source deletion remains disabled.' },
                ],
                procedure: [
                    'Click `Create Schedule`, enter a schedule name, choose `Backup` or `Archive`, and select an SMB, local, or NFS source.',
                    'Choose Daily, Weekly, or enter a custom 6-field UTC cron expression (verify the UTC preview).',
                    'Optionally set a bandwidth limit in MiB/s.',
                    'For Archive schedules, check the `Archive Policy & Fail-Closed Retention` acknowledgment and save.',
                ],
                expectedResult: 'The schedule appears enabled with its next UTC run timestamp (`Enable/Disable`, `Edit`, and `Delete` controls available per row).',
                limitations: [
                    'All schedules execute in UTC regardless of browser timezone.',
                    'Remote `ssh`, `rsync`, `s3`, and `b2` sources return HTTP `501`.',
                ],
                failureRecovery: [
                    'If a scheduled run misses its window or fails due to a busy drive, check `Jobs` -> `History` and verify drives are idle and SMB credentials remain valid under `Settings` -> `Sources`.',
                ],
                codeExamples: [
                    {
                        label: '6-field UTC cron examples',
                        code: '0 0 2 * * *     # Daily at 02:00:00 UTC\n0 30 3 * * 1-5  # Weekdays at 03:30:00 UTC\n0 0 0 1 * *     # Monthly on the 1st at 00:00:00 UTC',
                    },
                ],
                relatedSections: ['jobs', 'backup-sets'],
            },
        ],
    },
    {
        id: 'restore',
        group: 'Backup & Recovery',
        title: 'File Search, Selective Restore & Verification',
        shortTitle: 'Restore & Verify',
        summary: 'Catalog search, multi-tape selective file recovery, destination conflict rules, end-to-end simulation verification, and verification limitations.',
        icon: 'settings_backup_restore',
        routePaths: ['/restore'],
        keywords: ['restore', 'search', 'selective', 'destination', 'conflict', 'overwrite', 'simulation', 'verify', 'verification', 'system restore', '501', 'passphrase'],
        subsections: [
            {
                id: 'search-selective-restore',
                title: 'Catalog File Search & Selective Multi-Tape Restore',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Restore` (`/restore`) OR `Restore` button in `Dashboard` / `Tapes` `Tape Details` drawer',
                purpose: 'Searches cataloged files across cartridges and restores selected files/directories to an allowed destination path or runs an end-to-end read-back verification (`Run Simulation`).',
                prerequisites: ['Files indexed in the catalog (from backups or catalog rebuild/import), target cartridge(s) online in library or ready for manual Drive-Only swap.'],
                permissions: 'File search (`Viewer+`); initiating restore or `Verify Tape` (`Operator` or `Admin`).',
                options: [
                    { name: 'Destination Path', defaultVal: '/restore (or USB/allowed path)', notes: 'Must be an allowed non-system directory (system roots such as `/`, `/etc`, `/bin`, `/usr`, `/var` are blocked).' },
                    { name: 'Overwrite Existing', defaultVal: 'false', notes: 'Controls whether destination files with matching names may be overwritten.' },
                    { name: 'Simulation Mode (`Run Simulation`)', defaultVal: 'false', notes: 'Mounts tape, decrypts/decompresses files, and verifies SHA-256 integrity without writing anything to destination disk.' },
                    { name: 'Encryption Passphrase', defaultVal: 'Optional', notes: 'Required whenever restoring or verifying software-encrypted (`FSLTO02\\0`) snapshots.' },
                ],
                procedure: [
                    'Search files by filename, path filter, tape barcode, or snapshot.',
                    'Select desired files, choose a safe destination folder, enter the encryption passphrase if applicable, and open the restore summary dialog.',
                    'Click `Initiate Restore` (or `Run Simulation` for non-destructive read-back + `DR Verification Report`); insert media manually if the `Media Insertion Required` prompt appears in Drive-Only mode.',
                ],
                expectedResult: 'Selected files are restored intact to the destination directory (or verified cleanly with a `DR Verification Report` when `Run Simulation` is used).',
                limitations: [
                    'Encrypted bare-metal Recovery Kit export and restore are available via `POST /api/recovery/kit/export` (interactive admin session) and `POST /api/restore/start` with `restoreType: "system"`, `recovery_kit_path`, and `passphrase`.',
                    'End-to-end verification (both Restore `Run Simulation` and background tape verification `/api/verification/start`) decrypts (`FSLTO02\\0` and optional streaming `FSLTO03\\0`) and decompresses (`zstd`/`gzip`/`lz4`) staged files before SHA-256 comparison; supply `encryption_password` when verifying encrypted backups.',
                ],
                failureRecovery: [
                    'If decryption or checksum validation fails during restore, verify the exact software encryption passphrase and confirm all cartridges spanning the backup set are available.',
                ],
                relatedSections: ['tapes', 'recovery', 'backup-sets'],
            },
        ],
    },
    {
        id: 'recovery',
        group: 'Backup & Recovery',
        title: 'Disaster Recovery, Catalog Rebuild & Emergency Dump',
        shortTitle: 'Disaster Recovery',
        summary: 'Recovery checklist, catalog rebuild from LTFS tapes, external DR catalog export/import, cloud catalog sync, and database-free Emergency Dump.',
        icon: 'medical_services',
        routePaths: ['/recovery'],
        keywords: ['recovery', 'disaster recovery', 'dr', 'catalog rebuild', 'rebuild catalog', 'external catalog', 'emergency dump', 'ed25519', 'appliance.pub', 'cloud sync', 'checklist'],
        subsections: [
            {
                id: 'catalog-rebuild-dr',
                title: 'Rebuild Catalog & Import External Catalog',
                status: 'conditional',
                whereToFind: 'Left navigation rail -> `Disaster Recovery` (`/recovery`) -> `Rebuild Catalog` and `Import External Catalog`',
                purpose: 'Reconstructs the file catalog from LTFS tape manifests or restores a previously exported catalog/configuration bundle onto an appliance.',
                prerequisites: ['Original cartridges inserted in the library/drive, plus original `/var/lib/fossilsafe/keys/appliance.pub` public key if verifying signatures on a replacement appliance.'],
                permissions: '`Admin` required (`POST /api/recovery/*`, `/api/catalog/*`); viewing recovery status requires `Viewer+`.',
                procedure: [
                    'Review the `Recovery Checklist` panel on the Disaster Recovery page.',
                    'If you have an exported `.json` / archive DR catalog backup (local or synced), run `Import External Catalog` first.',
                    'Scan all cartridges from the same run with `Rebuild Catalog` (which binds the staged review to a session `discovery_token` required at import). Check the final signed volume list and include earlier tapes for unchanged incremental files. Resolve missing volumes before importing.',
                    'Import the verified catalogs, restore to a new directory and compare file counts and SHA-256 with your source manifest.',
                ],
                expectedResult: 'Imported files, parent tape/job metadata (with offline placeholder records where needed), and backup sets become searchable under `Restore` and `Backup Sets` with foreign-key integrity preserved.',
                limitations: [
                    'Verify the original public key independently before recovery. A valid signature on one legacy tape cannot prove that the set is complete.',
                    'Export an encrypted bare-metal Recovery Kit (`POST /api/recovery/kit/export`, interactive admin session required) before major upgrades; restore via `restoreType: "system"` supplying `recovery_kit_path` and `passphrase`.',
                    'Additional operational controls: Autopilot (`Settings` -> `Automation`), External Media (`Equipment`), Scoped API Keys & TOTP Recovery Codes (`Settings` -> `General` / `Users`), GFS Retention (`/api/retention/{status,evaluate}`), Shamir split-key escrow (`/api/kms/escrow/*`), and read-only Hardware Probe (`/api/diagnostics/hardware-probe` / `fsafe-cli system probe`). Automatic Move source deletion remains disabled by default (`allow_verified_move = false`).',
                ],
                relatedSections: ['restore', 'settings'],
            },
            {
                id: 'emergency-dump',
                title: 'Emergency Dump (Direct Database-Bypass Recovery)',
                status: 'implemented',
                whereToFind: '`Disaster Recovery` (`/recovery`) -> `Emergency Dump`',
                purpose: 'Copies raw files directly from a mounted LTFS tape to a local recovery directory without depending on the SQLite catalog database.',
                prerequisites: ['Target cartridge available in changer/drive and local recovery directory with enough free disk space.'],
                permissions: '`Admin` required (`/api/recovery/emergency-dump`).',
                expectedResult: 'Files on the LTFS volume are copied directly to the destination directory as a background job.',
                limitations: [
                    'Files written with compression (`zstd`/`gzip`/`lz4`) or software encryption (`FSLTO02\\0`) retain those wrappers when dumped directly and require corresponding decompression/decryption tooling or passphrase restore.',
                ],
                relatedSections: ['tapes', 'restore'],
            },
        ],
    },
    {
        id: 'diagnostics',
        group: 'Operations',
        title: 'Self-Tests, Support Bundles & Troubleshooting',
        shortTitle: 'Self-Test & Diagnostics',
        summary: 'Hardware & SMB self-tests, diagnostic report history, Support Bundle download, host systemd logs, and troubleshooting steps.',
        icon: 'content_paste_search',
        routePaths: ['/self-test'],
        keywords: ['self-test', 'selftest', 'diagnostics', 'health checks', 'support bundle', 'logs', 'journalctl', 'troubleshooting', 'smb test'],
        subsections: [
            {
                id: 'selftest-page-bundles',
                title: 'Appliance Self-Test, Health Checks & Support Bundles',
                status: 'implemented',
                whereToFind: 'Left navigation rail -> `Self-Test` (`/self-test` — `Execute Full Self-Test`, `Refresh`, `Current Health`, `Diagnostic History`) and `Settings` -> `Diagnostics` (`Initialize Deep Hardware Probe`, `Collect Support Bundle`)',
                purpose: 'Runs hardware, SCSI/LTFS binary checksum, compression, and SMB connectivity diagnostics and builds downloadable Support Bundles for offline troubleshooting.',
                prerequisites: ['Attached drive/changer hardware for SCSI tests; valid SMB target for SMB self-tests.'],
                permissions: 'Run diagnostics (`Operator` or `Admin`); view/download reports (`Viewer+`); delete reports and run `Collect Support Bundle` (`Admin` required).',
                procedure: [
                    'Open `Self-Test` and click `Execute Full Self-Test` (or open `Settings` -> `Diagnostics` and click `Initialize Deep Hardware Probe`).',
                    'Monitor `Current Health` and `Diagnostic History` as live Socket.IO `job_update` events or automatic status polling complete (click `Refresh` any time for an immediate check).',
                    'As an `Admin`, open `Settings` -> `Diagnostics`, click `Collect Support Bundle`, and then click `Download` (or `Clear` after retrieval).',
                ],
                expectedResult: 'Diagnostic reports record pass/warn/fail results under `Current Health` / `Diagnostic History`, and Support Bundles package sanitized logs and configuration diagnostics.',
                failureRecovery: [
                    'On the Linux host, inspect `sudo journalctl -u fossilsafe -n 200 --no-pager` and `/var/log/fossilsafe/` to examine `mtx`/`mt`/`ltfs` error details (`tape_cmd` entries).',
                    'Note: Do not run `ltfsck` (even `-l`) assuming it is strictly read-only on mounted or forensically preserved media, as some LTFS implementations can rewrite index generations. Monitor `/tmp/ltfs_*.dmp` dump accumulation before long multi-tape runs.',
                ],
                relatedSections: ['equipment', 'settings', 'cli-api-ops'],
            },
        ],
    },
    {
        id: 'settings',
        group: 'Administration & Platform',
        title: 'Settings, Users, Security, KMS, Webhooks & Maintenance',
        shortTitle: 'Settings & Admin',
        summary: 'All Settings tabs: General (Demo Mode/Info), Sources, Users/RBAC/2FA, SSO/OIDC, Notifications, Automation (Webhooks/Hooks), Audit Log, Diagnostics, and Maintenance/KMS/Logs.',
        icon: 'settings',
        routePaths: ['/settings'],
        keywords: ['settings', 'general', 'demo mode', 'sources', 'users', 'rbac', 'admin', 'operator', 'viewer', '2fa', 'sso', 'oidc', 'notifications', 'smtp', 'snmp', 'webhooks', 'automation', 'hooks', 'audit', 'compliance', 'maintenance', 'kms', 'vault', 'performance', 'config export', 'log cleanup'],
        subsections: [
            {
                id: 'settings-general-sources',
                title: 'General Tab (Demo Mode / Info) & Sources Tab',
                status: 'conditional',
                whereToFind: '`Settings` (`/settings`) -> `General` and `Settings` -> `Sources`',
                purpose: 'Toggles UI Demo Mode, displays appliance host info, and manages backup source credentials (encrypted at rest using Fernet).',
                prerequisites: ['For network sources: network reachability and valid credentials (`FOSSILSAFE_SKIP_SOURCE_TEST=1` disables live test in dev/test).'],
                permissions: 'Adding, deleting, or testing saved sources requires `Admin`; reading sanitized lists requires `Viewer+`.',
                expectedResult: 'Saved `smb`, `local`, and `nfs` sources pass connectivity tests and appear in job creation.',
                limitations: [
                    'Saved `smb`, `local`, `nfs`, `ssh`, `rsync`, `s3`, and `b2` source definitions can be configured in `Settings` -> `Sources`. `ssh`/`rsync` require admin-verified host-key pinning, and `s3`/`b2` render ephemeral `0600` `rclone.conf` files removed after each job. Recurring schedules currently support `smb`, `local`, and `nfs` (other source types return HTTP `501` on schedules).',
                ],
                relatedSections: ['jobs', 'schedules'],
            },
            {
                id: 'settings-users-sso',
                title: 'Users Tab (RBAC / 2FA) & SSO/OIDC Tab',
                status: 'conditional',
                whereToFind: '`Settings` -> `Users` and `Settings` -> `SSO/OIDC`',
                purpose: 'Creates/edits/deletes users (`admin`, `operator`, `viewer`), resets or disables user 2FA, and configures OIDC Single Sign-On.',
                prerequisites: ['OIDC HTTPS issuer URL, Client ID, Client Secret, and callback `/api/auth/sso/callback`.'],
                permissions: '`Admin` required for all user management and SSO configuration changes.',
                options: [
                    { name: 'admin', defaultVal: 'Full control', notes: 'Users, SSO, sources, format/wipe/WORM lock, reclaim, calibration, recovery, support bundles, KMS, audit, settings, log cleanup.' },
                    { name: 'operator', defaultVal: 'Operational tasks', notes: 'Scans, single-tape load/unload/move/export/alias, drive clean, jobs, schedules, selective restores, diagnostics run, uploads.' },
                    { name: 'viewer', defaultVal: 'Read-only', notes: 'Dashboard, inventory/manifests, jobs, schedules, backup sets, file search, diagnostic reports, recovery status.' },
                ],
                expectedResult: 'Role updates revoke old sessions immediately and enforce updated RBAC checks across UI and API.',
                limitations: [
                    'Every authenticated role (`admin`, `operator`, `viewer`) can enroll personal TOTP 2FA (`POST /api/auth/2fa/setup`) and verify 2FA after SSO login (`POST /api/auth/2fa/verify`).',
                    'Ensure strict HTTPS TLS between the appliance and your OIDC identity provider.',
                ],
                relatedSections: ['getting-started'],
            },
            {
                id: 'settings-notifications-webhooks',
                title: 'Notifications (SMTP/SNMP) & Automation (Webhooks/Hooks)',
                status: 'implemented',
                whereToFind: '`Settings` -> `Notifications` and `Settings` -> `Automation`',
                purpose: 'Configures outbound SMTP email alerts, SNMP traps, SSRF-validated HMAC-SHA256 webhooks, and lists executable hook scripts in `/etc/fossilsafe/hooks.d/`.',
                prerequisites: ['Network access to SMTP/SNMP/HTTPS endpoints; executable scripts owned by root in `/etc/fossilsafe/hooks.d/`.'],
                permissions: '`Admin` required for notification/webhook configuration and delivery tests; listing available job hooks requires `Operator+`.',
                expectedResult: 'Job completion, failures, and TapeAlerts trigger test/live SMTP, SNMP, or HMAC-signed webhook payloads (`X-FossilSafe-Signature`).',
                relatedSections: ['jobs', 'cli-api-ops'],
            },
            {
                id: 'settings-audit',
                title: 'Audit Log Tab & Compliance Reporting',
                status: 'implemented',
                whereToFind: '`Settings` -> `Audit Log`',
                purpose: 'Inspect and export audit events, check hash links and signatures, and review compliance summaries.',
                prerequisites: ['Audit chain initialized in SQLite.'],
                permissions: '`Admin` required for viewing, verifying (`Verify Chain`), and exporting audit/compliance data.',
                expectedResult: '`Verify Chain` reports detected mismatches. New records protect IP addresses and row IDs. The signed checkpoint checks for missing final entries. Preserve the matching checkpoint and database together. Compare with protected off-appliance exports.',
                relatedSections: ['cli-api-ops'],
            },
            {
                id: 'settings-maintenance-kms',
                title: 'Maintenance Tab: Catalog, Library Config, Logs, KMS & Tuning',
                status: 'conditional',
                whereToFind: '`Settings` -> `Maintenance` (`System Logs`, `Key Management`, `Streaming Pipeline`, `Library Configuration`)',
                purpose: 'Exports DR catalogs, edits drive/changer paths and timeouts, runs manual one-shot log cleanup, adjusts streaming/buffer tuning, imports/exports config JSON, and configures KMS (Local or HashiCorp Vault).',
                prerequisites: ['Idle library and zero running jobs before editing Library Configuration or importing configuration.'],
                permissions: '`Admin` required for all Maintenance mutations.',
                expectedResult: 'Validated configuration updates save atomically, KMS configuration tests connectivity before saving Vault settings, and catalog DR exports download cleanly.',
                risks: [
                    'Importing a configuration JSON file (`POST /api/config/import`) replaces matching SQLite settings, schedules, tape aliases, and maintenance windows.',
                    'Running `Manual Log Cleanup (One-Shot)` or `Clear System Logs` permanently removes matching database log entries.',
                ],
                limitations: [
                    '**Manual Log Cleanup (One-Shot):** Choosing a day window deletes logs older than the selected threshold immediately upon confirmation rather than scheduling recurring log rotation; cancelling resets the menu.',
                    '**KMS & Hardware Encryption:** Job-level software encryption (`FSLTO02\\0` / streaming `FSLTO03\\0`) works independently of KMS. Enabling HashiCorp Vault displays an `Unverified` status until saved and verified against `/api/kms/status`; LTO hardware encryption uses host `stenc` (`Settings` -> `Hardware LTO Encryption Keys`) and requires an LTO-4+ drive.',
                ],
                relatedSections: ['tapes', 'recovery', 'cli-api-ops'],
            },
        ],
    },
    {
        id: 'cli-api-ops',
        group: 'Administration & Platform',
        title: 'CLI (`fsafe-cli`), REST API, Socket.IO, Metrics & Upgrades',
        shortTitle: 'CLI, API & Ops',
        summary: 'Command-line utilities (`fsafe-cli`, `diag.py`, `fossilsafe-rotate-key`), API authentication & CSRF, OpenAPI contract, Prometheus metrics, upgrades, and uninstall.',
        icon: 'terminal',
        routePaths: ['/cli-api'],
        keywords: ['cli', 'fsafe-cli', 'api', 'openapi', 'rest', 'x-api-key', 'csrf', 'socketio', 'prometheus', 'metrics', 'upgrade', 'rollback', 'uninstall', 'rotate-key'],
        subsections: [
            {
                id: 'cli-reference',
                title: 'Verified `fsafe-cli` & Host Utilities',
                status: 'implemented',
                whereToFind: 'Appliance shell (`/usr/local/bin/fsafe-cli`, `/opt/fossilsafe/backend/diag.py`, `/usr/local/bin/fossilsafe-rotate-key`) and `docs/CLI.md`',
                purpose: 'Run `fsafe-cli` to sign in and open the terminal console. Use arrows and Enter to choose workflows, Space to select files or tapes, Esc to return and Q to exit. Press ? on a menu item or F1 in a field for help. Esc cancels an unfinished form. Use `fsafe-cli dashboard` for monitoring only.',
                prerequisites: ['Sign in with a web username, password and authenticator code if required. Press Enter at the username prompt for hidden API key entry. Scripts use `FOSSILSAFE_API_KEY`.'],
                permissions: 'Mirrors REST API RBAC roles; global `api_key` acts as synthetic `Admin`.',
                codeExamples: [
                    {
                        label: 'Verified fsafe-cli commands',
                        code: 'fsafe-cli --help\nfsafe-cli system health\nfsafe-cli system status\nfsafe-cli system diag run --type full\nfsafe-cli tape list\nfsafe-cli tape reclaim-candidates\nfsafe-cli maintenance list\nfsafe-cli config export --output cfg.json\nfsafe-cli verify start TAPE01\nfsafe-cli schedule list\nfsafe-cli autopilot status\nfsafe-cli media list\nfsafe-cli user list\nfsafe-cli job list\nfsafe-cli kms status\nfsafe-cli audit verify\nfsafe-cli audit history\nfsafe-cli settings show',
                    },
                ],
                expectedResult: 'The console opens a role-specific overview. Named commands print results and exit. App uptime measures the age of the API process.',
                limitations: [
                    'Scoped API key management requires an interactive admin web session and is intentionally not exposed in `fsafe-cli`.',
                    'Verify subcommands via `fsafe-cli --help`: `fsafe-cli job create`, `tape barcodes`, `tape ltfs-generations`, `tape ltfs-rollback`, `job retry-copy`, `verify ascmhl`, `media search`, `reports`, `hw-keys`, and `move` are supported; positional `fsafe-cli tape unmount 0` is not implemented (use `fsafe-cli tape unload --drive 0`).',
                ],
                relatedSections: ['getting-started', 'diagnostics'],
            },
            {
                id: 'rest-api-metrics',
                title: 'REST API Auth, Socket.IO & Prometheus Metrics',
                status: 'implemented',
                whereToFind: '`docs/API.md`, `backend/openapi.json`, `docs/SOCKETIO.md`, `/api/system/metrics/prometheus`',
                purpose: 'Integrates automation scripts and monitoring dashboards using standard REST endpoints and Socket.IO updates.',
                prerequisites: ['HTTPS/loopback access plus valid `X-API-Key`, `Authorization: Bearer`, or `session_token` + `X-CSRFToken`.'],
                permissions: 'Endpoint-specific (`Public`, `Viewer`, `Operator`, or `Admin`).',
                options: [
                    { name: 'X-API-Key / BearerAuth', defaultVal: 'Recommended for scripts', notes: 'Authenticates requests without requiring an `X-CSRFToken` header.' },
                    { name: 'SessionCookie + X-CSRFToken', defaultVal: 'Used by Web UI', notes: 'Fetch token from `GET /api/csrf-token` before mutating cookie-authenticated requests.' },
                    { name: 'Prometheus Metrics', defaultVal: '/api/system/metrics/prometheus', notes: 'Emits `fossilsafe_info`, `fossilsafe_tapes_total` (`online`/`offline`/`error`), `fossilsafe_jobs_total`, `fossilsafe_data_written_bytes`, `fossilsafe_ltfs_dumps_count`, `fossilsafe_ltfs_dumps_bytes`, and `fossilsafe_api_latency_seconds`.' },
                ],
                expectedResult: 'Endpoints return consistent JSON envelopes (`success`, `request_id`, `data`) and standard `ErrorEnvelope` structures on 4xx/5xx responses.',
                relatedSections: ['getting-started', 'settings'],
            },
            {
                id: 'upgrades-uninstall',
                title: 'Upgrades, Rollback & Uninstall',
                status: 'implemented',
                whereToFind: '`docs/INSTALL.md`, `scripts/install.sh`, `scripts/uninstall.sh`',
                purpose: 'Upgrades appliance binaries while keeping database and config intact, or removes runtime services.',
                prerequisites: ['Stop active jobs. Keep a verified offline copy of the database, matching audit checkpoint, signing key and configuration.'],
                permissions: 'Linux root or `sudo`.',
                expectedResult: 'Rollback verifies the database and matching signed audit checkpoint. If verification fails, keep services stopped and preserve the snapshot. Run `fsafe-cli audit verify` after recovery.',
                limitations: [
                    '`scripts/uninstall.sh` prompts interactively without a `--help` option and intentionally retains `/var/www/fossilsafe`, `/var/backups/fossilsafe`, `/etc/fossilsafe/{certs,hooks.d,audit_key.pem}`, `/var/log/fossilsafe`, and source-built LTFS binaries.',
                ],
                relatedSections: ['getting-started'],
            },
        ],
    },
    {
        id: 'reference-status',
        group: 'Administration & Platform',
        title: 'Feature Status, Archive Semantics & Shortcuts',
        shortTitle: 'Reference & Status',
        summary: 'Summary of Backup vs. Archive vs. intended Move behavior and global keyboard navigation shortcuts.',
        icon: 'checklist',
        routePaths: [],
        keywords: ['status', 'matrix', 'alpha', 'limitations', 'unavailable', 'experimental', 'shortcuts', 'keyboard', 'archive', 'backup', 'move'],
        subsections: [
            {
                id: 'semantics-matrix-ref',
                title: 'Backup vs. Archive vs. Intended Move Summary',
                status: 'implemented',
                whereToFind: '`Jobs` -> `Queue New Job` and `Schedules` -> `Create` / `Edit Schedule`',
                purpose: 'Quick comparison of source handling so operators never expect Archive jobs to remove source data automatically.',
                prerequisites: ['None.'],
                permissions: 'All authenticated users.',
                options: [
                    { name: 'Backup', defaultVal: 'Copy + Keep Source', notes: 'Full or incremental LTFS copy; source untouched.' },
                    { name: 'Archive', defaultVal: 'Copy + Verify + Retain', notes: 'The wizard requires verification. A refused deletion produces a retention warning. API archives with no deletion policy use the configured verification setting. Both keep the source.' },
                    { name: 'Move *(Planned)*', defaultVal: 'Unavailable', notes: 'Planned for a future release after atomic identity and quarantine prerequisites are built; not enabled here.' },
                ],
                expectedResult: 'Clear distinction between protected copies, verified retention archives, and unimplemented Move deletion.',
                relatedSections: ['jobs', 'schedules'],
            },
            {
                id: 'keyboard-shortcuts',
                title: 'Operator Manual & Navigation Keyboard Shortcuts',
                status: 'implemented',
                whereToFind: 'Global navigation shell and Operator Manual dialog',
                purpose: 'Supports full keyboard operation across desktop and dialog views.',
                prerequisites: ['Focus not inside an input, textarea, or select element.'],
                permissions: 'All authenticated users.',
                options: [
                    { name: '?', defaultVal: 'Global shortcut', notes: 'Opens the Operator Manual directly to the section matching the current page.' },
                    { name: 'Tab / Shift+Tab', defaultVal: 'Sidebar rail', notes: 'Focuses navigation buttons and displays unclipped floating tooltips outside the 64px rail.' },
                    { name: '/', defaultVal: 'Inside Manual', notes: 'Focuses the Operator Manual search box.' },
                    { name: 'Escape', defaultVal: 'Dialogs', notes: 'Closes open dialogs cleanly and restores keyboard focus.' },
                ],
                expectedResult: 'Predictable keyboard navigation without clipped tooltips or horizontal rail scrollbars.',
                relatedSections: ['getting-started', 'dashboard'],
            },
        ],
    },
];
