"""JCS sealing of Input1 and hash-chained audit trace."""

import copy
import json
from pathlib import Path

import pytest

from sysmeasy.contracts.jcs_seal import ContractSealError, verify_sealed_input1
from sysmeasy.orchestrator.audit_logger import AuditChainError, AuditLogger


def _load_rover_v10() -> dict:
    root = Path(__file__).resolve().parent.parent
    return json.loads((root / "examples" / "rover_v1.0.input1.json").read_text(encoding="utf-8"))


def test_untouched_input1_seal_verifies():
    verify_sealed_input1(_load_rover_v10())


def test_tampered_input1_raises_e07():
    payload = copy.deepcopy(_load_rover_v10())
    payload["content"]["components"][0]["mass_kg"] = 999.0
    with pytest.raises(ContractSealError) as exc_info:
        verify_sealed_input1(payload)
    assert exc_info.value.code == "E-07"


def test_audit_trace_verifies_and_detects_tampering():
    logger = AuditLogger()
    for agent in ("Agent 2", "Agent 3", "Agent 6"):
        logger.record(agent, f"{agent} done")
    trace = logger.to_trace("rover-v1.0")
    assert AuditLogger.verify_trace(trace) == trace["trace_sha256"]

    tampered = copy.deepcopy(trace)
    tampered["steps"][1]["payload_summary"] = "tampered"
    with pytest.raises(AuditChainError) as exc_info:
        AuditLogger.verify_trace(tampered)
    assert exc_info.value.code == "E-12"
