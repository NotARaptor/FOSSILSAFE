"""Dedicated acceptance media. No formatting, recovery, inventory or force commands."""
import os
import re
import shutil
import subprocess
from pathlib import Path


def _get_verify_ltfs_device_release():
    from backend.tape_controller import verify_ltfs_device_release
    return verify_ltfs_device_release


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def parse_inventory(output):
    """Fail closed on unlabelled media, ambiguous tags and multi-drive changers."""
    slots, drives = {}, {}
    for raw in output.splitlines():
        line = raw.strip()
        if not line.startswith(('Storage Element ', 'Data Transfer Element ')):
            continue
        match = re.match(r'(Storage|Data Transfer) Element\s+(\d+)(?:\s+IMPORT/EXPORT)?\s*:\s*(Empty|Full)\b', line)
        require(match, "Unknown mtx element format")
        kind, number, state = match.groups()
        table = slots if kind == 'Storage' else drives
        number = int(number)
        require(number not in table, 'Duplicate element')
        barcode = None
        if state == 'Full':
            tags = re.findall(r'VolumeTag\s*=\s*([A-Za-z0-9_-]+)', line)
            require(len(tags) == 1, 'Missing or ambiguous barcode')
            barcode = tags[0]
            require('IMPORT/EXPORT' not in line, 'Occupied mailslot')
        table[number] = barcode
    require(set(drives) == {0} and slots, 'Expected exactly one drive and storage slots')
    labels = [v for v in [*slots.values(), drives[0]] if v]
    require(len(set(labels)) == len(labels), 'Duplicate cartridge')
    return slots, drives[0]


class Media:
    """Directory-backed rehearsal. The physical subclass implements the same interface."""
    drive_only_mode = False

    def __init__(self, base, slots, event):
        self.base, self.slots, self.event = base, slots, event
        self.loaded = None
        self.mounted = False
        self.readonly = True
        for label in slots:
            (base / label).mkdir(exist_ok=True)

    def guard(self, label, drive):
        require(drive == 0 and label in self.slots, "Cartridge or drive outside approval")

    def get_current_tape(self):
        return {'barcode': self.loaded} if self.loaded else None

    def _get_mounted_tape(self, drive=0):
        return self.loaded

    def load_tape(self, label, drive=0):
        self.guard(label, drive)
        require(self.loaded is None and not self.mounted, 'Drive occupied')
        self.loaded = label
        self.event('load', label)
        return True

    def mount_ltfs(self, label, drive=0):
        self.guard(label, drive)
        require(self.loaded == label and not self.mounted, 'Unsafe mount')
        self.mounted = True
        self.event('mount', label)
        return str(self.base / label)

    def _wait_for_release(self, mount):
        # FUSE detaches before LTFS finishes committing both indexes.
        verify_fn = _get_verify_ltfs_device_release()
        released, last_step, detail = verify_fn(
            str(mount),
            [self.device] if getattr(self, 'device', None) else [],
            timeout=600,
            fuser_bin=self.commands.get('fuser') if hasattr(self, 'commands') else None,
        )
        require(released, f'LTFS release check stalled at {last_step}: {detail}')

    def unmount_ltfs(self, mount_point=None, drive=0):
        self.guard(self.loaded, drive)
        require(self.mounted, 'Unexpected unmount')
        self.mounted = False
        self.event('unmount', self.loaded)
        return True

    def unload_tape(self, drive=0):
        self.guard(self.loaded, drive)
        require(not self.mounted, 'Refusing unload while mounted')
        self.event('unload', self.loaded)
        self.loaded = None
        return True

    def load_and_mount_tape(self, label):
        self.load_tape(label)
        return True, self.mount_ltfs(label)

    def unmount_tape(self, label):
        require(self.loaded == label, 'Unexpected cartridge during cleanup')
        return self.unmount_ltfs() and self.unload_tape()

    def idle(self):
        require(not self.mounted and not self.loaded, 'Drive cleanup incomplete')

    def shutdown_cleanup(self):
        """Perform supervised teardown without orphaning mounted filesystems."""
        if self.mounted:
            self.unmount_ltfs()
        if self.loaded:
            self.unload_tape()
        self.event('shutdown-cleanup', 'clean')


class Physical(Media):
    """One drive and two empty, preformatted cartridges in an isolated partition."""
    changer = '/dev/fossilsafe-changer'
    device = '/dev/fossilsafe-drive-sg'

    def __init__(self, base, slots, event, inventory):
        self.inventory = inventory
        super().__init__(base, slots, event)
        self.fault = False
        self.commands = {}
        for cmd in ('mtx', 'ltfs', 'umount', 'systemctl', 'fuser', 'sg_turs'):
            path = shutil.which(cmd, path='/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin')
            require(path, f'Missing {cmd}')
            self.commands[cmd] = path
        self.devices = [self.changer, self.device, '/dev/fossilsafe-drive-nst']
        self.identities = [Path(p).resolve(strict=True) for p in self.devices]
        require(len(set(self.identities)) == 3 and all(p.is_char_device() for p in self.identities),
                'Invalid device mapping')
        self.idle()

    def command(self, name, *args, timeout=60):
        proc = subprocess.run([self.commands[name], *args], capture_output=True, text=True,
                              timeout=timeout, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'})
        require(proc.returncode == 0, f'{name} failed ({proc.returncode}). Inspect hardware before recovery.')
        return proc.stdout + '\n' + proc.stderr

    def check(self, expected):
        self._check_devices(expected)
        self.fault = True
        self._check_inventory(expected)
        self.fault = False

    def _check_devices(self, expected):
        require(not self.fault, 'Hardware interlock latched')
        require([Path(p).resolve(strict=True) for p in self.devices] == self.identities, 'Device changed')
        state = self.command('systemctl', 'show', '-p', 'ActiveState', '--value', 'fossilsafe.service')
        require(state.strip() == 'inactive', 'Exclusive offline maintenance required')
    def _check_inventory(self, expected):
        slots, current = parse_inventory(self.command('mtx', '-f', self.changer, 'status'))
        require(current == expected and all(home in slots for home in self.slots.values()), 'Drive or slot mismatch')
        observed = {tag: n for n, tag in slots.items() if tag}
        require(observed == {tag: n for tag, n in self.inventory.items() if tag != expected},
                'Inventory differs from frozen preflight map')
        self.event('inventory', dict(loaded=current, slots=observed))

    def idle(self):
        super().idle()
        self.check(None)
        busy = subprocess.run([self.commands['fuser'], *self.devices], capture_output=True, timeout=10)
        require(busy.returncode == 1 and not busy.stderr and not busy.stdout, 'Device busy or status unknown')

    def load_tape(self, label, drive=0):
        self.guard(label, drive)
        self.idle()
        self.fault = True
        self.command('mtx', '-f', self.changer, 'load', str(self.slots[label]), '0', timeout=300)
        self.fault = False
        self.check(label)
        return super().load_tape(label, drive)

    def mount_ltfs(self, label, drive=0):
        from backend.tape_controller import confirm_ltfs_ready, parse_ltfs_volume_label
        from backend.tape.runner import TapeCommandRunner
        self.guard(label, drive)
        self.check(label)
        mount = self.base / label
        require(self.loaded == label and not self.mounted and not mount.is_mount()
                and not mount.is_symlink() and not any(mount.iterdir()), 'Mount point not empty')
        self.fault = True
        confirm_ltfs_ready(TapeCommandRunner(), self.device)
        args = ['-o', 'ro'] if self.readonly else []
        output = self.command('ltfs', str(mount), '-o', 'devname=' + self.device, *args, timeout=600)
        detected = parse_ltfs_volume_label(output)
        require(mount.is_mount() and detected in (label, label[:6]), 'Unverified LTFS identity')
        if self.readonly:
            require(os.statvfs(mount).f_flag & os.ST_RDONLY, 'Read-only mount required')
        self.fault = False
        self.check(label)
        return super().mount_ltfs(label, drive)

    def _wait_for_release(self, mount):
        # FUSE detaches before LTFS finishes committing both indexes.
        verify_fn = _get_verify_ltfs_device_release()
        released, last_step, detail = verify_fn(
            str(mount),
            self.devices,
            timeout=600,
            fuser_bin=self.commands['fuser'],
            require_fuser=True,
        )
        require(released, f'LTFS release check stalled at {last_step}: {detail}')

    def unmount_ltfs(self, mount_point=None, drive=0):
        self.guard(self.loaded, drive)
        self.check(self.loaded)
        mount = self.base / self.loaded
        require(self.mounted and mount.is_mount(), 'LTFS disappeared')
        self.fault = True
        self.command('umount', str(mount), timeout=600)
        require(not mount.is_mount(), 'LTFS still mounted')
        self._wait_for_release(mount)
        self.fault = False
        return super().unmount_ltfs(mount_point, drive)

    def unload_tape(self, drive=0):
        self.guard(self.loaded, drive)
        self.check(self.loaded)
        require(not self.mounted and not (self.base / self.loaded).is_mount(), 'Still mounted')
        self.fault = True
        self.command('mtx', '-f', self.changer, 'unload', str(self.slots[self.loaded]), '0', timeout=300)
        self.fault = False
        self.check(None)
        return super().unload_tape(drive)

    def shutdown_cleanup(self):
        """Wait for supervised LTFS unmount/flush and device release on shutdown without forced unmount."""
        mounted_dirs = [
            p for p in (self.base.iterdir() if getattr(self, 'base', None) and self.base.exists() else [])
            if p.is_dir() and p.is_mount()
        ]
        if self.fault:
            self.event('shutdown-cleanup-blocked', {
                'loaded': self.loaded,
                'mounted': self.mounted,
                'active_mounts': [str(p) for p in mounted_dirs],
            })
            raise RuntimeError('Supervised shutdown refused while drive fault latched; inspect mount/drive manually')
        if self.mounted:
            self.unmount_ltfs()
        elif mounted_dirs:
            for mount in mounted_dirs:
                self.fault = True
                self.command('umount', str(mount), timeout=600)
                require(not mount.is_mount(), 'LTFS still mounted during shutdown cleanup')
                self._wait_for_release(mount)
                self.fault = False
        if self.loaded and not self.fault:
            self.unload_tape()
        self.event('shutdown-cleanup', 'clean')

