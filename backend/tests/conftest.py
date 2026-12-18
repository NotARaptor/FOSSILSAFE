"""Keep test audit signing separate from the appliance key."""
import pytest


@pytest.fixture(autouse=True)
def isolated_audit_key(tmp_path):
    # A test may call monkeypatch.undo() between simulated filesystem races.
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", str(tmp_path / "test-audit.pem"))
        yield
