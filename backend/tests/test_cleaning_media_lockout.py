from unittest.mock import Mock, patch
import pytest
from backend.utils.validation import is_cleaning_media, validate_data_tape_eligibility
from backend.terminal_console import ConsoleApp
from backend.tape_controller import TapeLibraryController, TapeLoadError
from backend.routes import jobs
from flask import Flask


@pytest.mark.parametrize("record", [
    {"barcode":"CLN119CU"}, {"barcode":" cln999 "}, {"barcode":"999cu"},
    {"barcode":"X001L6","is_cleaning_tape":1}, {"barcode":"X001L6","type":"Cleaning"},
    {"barcode":"X001L6","is_cleaning":True}, {"barcode":"X001L6","media_type":"cleaning"},
])
def test_cleaning_excluded_from_all_pickers_and_mixed_jobs(record):
    db = Mock()
    db.get_tape.side_effect = lambda key: record if key == record["barcode"] else None
    ordinary = {"barcode":"HDT041L6","status":"available"}
    assert is_cleaning_media(record) and not is_cleaning_media(ordinary)
    app = ConsoleApp(Mock(), Mock(), {"role":"admin","username":"tester"}, {})
    app.call = Mock(return_value={"tapes":[record,ordinary]})
    app.choose = Mock(return_value=[0])
    assert app.tapes() == ["HDT041L6"]
    assert len(app.choose.call_args.args[1]) == 1
    app.call.return_value = {"tapes":[record]}
    with pytest.raises(ValueError,match="Cleaning media"):
        app.tapes()
    for operation in ("backup","archive","verification","restore","schedule"):
        ok, reason = validate_data_tape_eligibility(["HDT041L6",record["barcode"]],db,operation)
        assert not ok and "Cleaning" in reason
    controller = Mock(db=db)
    with pytest.raises(TapeLoadError):
        TapeLibraryController.load_tape(controller,record["barcode"])
    controller._load_cartridge.assert_not_called()


@pytest.mark.parametrize("handler",[jobs.create_job,jobs.run_preflight,jobs.dry_run])
def test_block_before_job_dispatch(handler):
    import inspect
    app = Flask(__name__)
    app.db = Mock()
    app.db.get_tape.return_value = None
    app.job_service = Mock()
    with app.test_request_context("/",method="POST",json={"tapes":["HDT041L6","CLN119CU"]}):
        result = app.make_response(inspect.unwrap(handler)())
        assert result.status_code == 400
        assert "Cleaning" in result.get_data(as_text=True)
    assert not app.job_service.mock_calls
