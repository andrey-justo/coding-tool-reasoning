import copy

from src.experiments import verification_preflight
from src.models.swe_config import VerificationConfig


def test_dependency_failure_is_shared_but_profile_change_and_ttl_invalidate(tmp_path, monkeypatch):
    calls = []
    gate = {
        "build": {"status": "fail"}, "test": {"status": "not-run"},
        "failure_category": "dependency_tls",
    }

    class Tool:
        def __init__(self, registry, *, verification_config):
            assert verification_config.build_recovery_policy == "disabled"

        def execute(self, *args, **kwargs):
            calls.append(args)
            return copy.deepcopy(gate)

    monkeypatch.setattr(verification_preflight, "VerifyTestabilityGateTool", Tool)
    monkeypatch.setattr(
        verification_preflight, "_fingerprint", lambda repo, base, cfg: cfg.environment_revision or "initial"
    )
    clock = [1000.0]
    monkeypatch.setattr(verification_preflight.time, "time", lambda: clock[0])
    config = VerificationConfig(preflight_cache_dir=str(tmp_path))
    first = verification_preflight.run_baseline_preflight(tmp_path, "a" * 40, config)
    second = verification_preflight.run_baseline_preflight(tmp_path, "a" * 40, config)
    assert first["status"] == second["status"] == "blocked"
    assert second["shared_preflight"] is True
    assert len(calls) == 1
    config.environment_revision = "network-fixed"
    verification_preflight.run_baseline_preflight(tmp_path, "a" * 40, config)
    assert len(calls) == 2
    clock[0] += 301
    verification_preflight.run_baseline_preflight(tmp_path, "a" * 40, config)
    assert len(calls) == 3


def test_genuine_compile_failure_is_not_shared_as_a_dependency_block(tmp_path, monkeypatch):
    calls = []

    class Tool:
        def __init__(self, *args, **kwargs):
            pass

        def execute(self, *args, **kwargs):
            calls.append(args)
            return {"build": {"status": "fail"}, "failure_category": "compilation"}

    monkeypatch.setattr(verification_preflight, "VerifyTestabilityGateTool", Tool)
    monkeypatch.setattr(verification_preflight, "_fingerprint", lambda *args: "same")
    config = VerificationConfig(preflight_cache_dir=str(tmp_path))
    for _ in range(2):
        verification_preflight.run_baseline_preflight(tmp_path, "a" * 40, config)
    assert len(calls) == 2


def test_corrupt_or_unwritable_cache_does_not_replace_actual_verification(tmp_path, monkeypatch, caplog):
    calls = []

    class Tool:
        def __init__(self, *args, **kwargs):
            pass

        def execute(self, *args, **kwargs):
            calls.append(args)
            return {"build": {"status": "fail"}, "failure_category": "dependency_tls"}

    monkeypatch.setattr(verification_preflight, "VerifyTestabilityGateTool", Tool)
    monkeypatch.setattr(verification_preflight, "_fingerprint", lambda *args: "same")
    (tmp_path / "same.json").write_text("truncated cache")

    def unwritable(*args):
        raise PermissionError("Cache is read-only.")

    monkeypatch.setattr(verification_preflight, "write_json_atomic", unwritable)
    result = verification_preflight.run_baseline_preflight(
        tmp_path, "a" * 40, VerificationConfig(preflight_cache_dir=str(tmp_path))
    )
    assert result["status"] == "blocked"
    assert result["shared_preflight"] is False
    assert len(calls) == 1
    assert "Invalid dependency cache" in caplog.text
    assert "Cannot persist disposable" in caplog.text
