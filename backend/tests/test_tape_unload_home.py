import os
import tempfile
import unittest
from unittest import mock

from backend.tape_controller import TapeLibraryController
from backend.tape.runner import CommandResult


class TapeUnloadHomeSlotTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_env = {k: os.environ.get(k) for k in ("FOSSILSAFE_DATA_DIR", "FOSSILSAFE_STATE_PATH")}
        os.environ["FOSSILSAFE_DATA_DIR"] = self._tmpdir.name
        os.environ["FOSSILSAFE_STATE_PATH"] = os.path.join(self._tmpdir.name, "state.json")

    def tearDown(self):
        for k, val in self._orig_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        self._tmpdir.cleanup()

    def test_unload_uses_home_slot_when_known(self):
        controller = TapeLibraryController(
            device="/dev/nst0",
            changer="/dev/sg1",
            config={},
            state={"tape": {"home_slots": {"0": {"slot": 5, "barcode": "TAPE1"}}}},
        )
        controller.drive_only_mode = False
        controller._set_mounted_tape(0, "TAPE1")
        controller._is_ltfs_mounted = mock.Mock(return_value=False)
        controller._run_mtx_command = mock.Mock(
            return_value=CommandResult(
                command=[],
                stdout="",
                stderr="",
                returncode=0,
                duration=0.1,
                timed_out=False,
            )
        )

        controller.unload_tape(drive=0)

        controller._run_mtx_command.assert_any_call(["unload", "5", "0"])
        self.assertNotIn(0, controller._home_slots)

    def test_unload_uses_drive_slot_order_when_configured(self):
        controller = TapeLibraryController(
            device="/dev/nst0",
            changer="/dev/sg1",
            config={"tape": {"mtx_unload_order": "drive_slot"}},
            state={"tape": {"home_slots": {"0": {"slot": 5, "barcode": "TAPE1"}}}},
        )
        controller.drive_only_mode = False
        controller._set_mounted_tape(0, "TAPE1")
        controller._is_ltfs_mounted = mock.Mock(return_value=False)
        controller._run_mtx_command = mock.Mock(
            return_value=CommandResult(
                command=[],
                stdout="",
                stderr="",
                returncode=0,
                duration=0.1,
                timed_out=False,
            )
        )

        controller.unload_tape(drive=0)

        controller._run_mtx_command.assert_any_call(["unload", "0", "5"])


if __name__ == "__main__":
    unittest.main()
