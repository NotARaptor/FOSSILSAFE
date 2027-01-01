
import os
import pytest

from backend.tape.vtl import VirtualTapeController

@pytest.fixture
def vtl_env(tmp_path, monkeypatch):
    monkeypatch.setenv('VTL_ROOT', str(tmp_path))
    monkeypatch.setenv('VTL_DRIVES', '2')
    monkeypatch.setenv('VTL_SLOTS', '10')
    monkeypatch.setenv('VTL_DRIVE_ONLY', '0')
    monkeypatch.delenv('VTL_MEDIA_SUFFIX', raising=False)

def test_vtl_initialization(vtl_env):
    vtl = VirtualTapeController()
    vtl.initialize()
    inventory = vtl.scan_library('fast')
    assert [item['generation'] for item in inventory if item['type'] == 'slot'] == [
        'LTO-5', 'LTO-6', 'LTO-7', 'LTO-8', 'LTO-9',
    ]


def test_vtl_seeds_configured_media_and_reuses_existing_inventory(vtl_env, monkeypatch):
    monkeypatch.setenv('VTL_SLOTS', '2')
    monkeypatch.setenv('VTL_MEDIA_SUFFIX', 'L9')
    vtl = VirtualTapeController()
    slots = [item['barcode'] for item in vtl.scan_library() if item['type'] == 'slot']
    assert slots == ['VTL001L9', 'VTL002L9']

    monkeypatch.setenv('VTL_MEDIA_SUFFIX', 'L5')
    vtl = VirtualTapeController()
    assert [item['barcode'] for item in vtl.scan_library() if item['type'] == 'slot'] == slots

def test_vtl_lifecycle(vtl_env):
    vtl = VirtualTapeController()
    vtl.initialize()
    
    # Get a tape
    inventory = vtl.scan_barcodes()
    # Find a slot with a barcode
    tape = next((i for i in inventory if i['type'] == 'slot' and i.get('barcode')), None)
    assert tape is not None, "No tapes found in VTL"
    
    barcode = tape['barcode']
    print(f"Testing with tape {barcode}")
    
    # Load
    print("Loading tape...")
    vtl.load_tape(barcode, drive=0)
    inventory = vtl.scan_barcodes()
    drive_item = next(i for i in inventory if i['type'] == 'drive' and i['drive_index'] == 0)
    assert drive_item['barcode'] == barcode
    
    # Format
    print("Formatting tape...")
    vtl.format_tape(drive=0, label="TEST01")
    
    # Mount
    print("Mounting tape...")
    mount_point = vtl.mount_ltfs(barcode, drive=0)
    assert os.path.exists(mount_point)
    assert os.path.islink(mount_point) or os.path.isdir(mount_point)
    
    # Write file
    print("Writing verification file...")
    test_file = os.path.join(mount_point, "test.txt")
    with open(test_file, 'w') as f:
        f.write("Hello VTL")
    
    assert os.path.exists(test_file)
    with open(test_file, 'r') as f:
        content = f.read()
    assert content == "Hello VTL"
    
    # Unmount
    print("Unmounting tape...")
    vtl.unmount_ltfs(drive=0)
    
    # Unload
    print("Unloading tape...")
    vtl.unload_tape(drive=0)
    inventory = vtl.scan_barcodes()
    drive_item = next(i for i in inventory if i['type'] == 'drive' and i['drive_index'] == 0)
    assert drive_item.get('barcode') is None
    
    print("VTL Lifecycle Test Passed")
