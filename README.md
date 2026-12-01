# SysmEasy

AI-driven pipeline for generating and evolving SysML v2 models from natural-language specifications.

**ENSAM Meknès — IATD 4th year — 2026**  
*Samya Loukili & Kenza El Khaniri*

---

## Overview

SysmEasy is a multi-agent assistant that turns a natural-language specification (text or PDF)
into a checked SysML v2 model, diagrams and a PDF report. The web chat (`/api/chat`) runs:

| Agent | Kind | Role | Code |
|---|---|---|---|
| A1 | deterministic tool | PDF text extraction (PyMuPDF) | `sysmeasy/extraction/` |
| A2 | LLM gate + LLM agent | gap review with exact source quotes, then Input1 construction; asks the user instead of guessing | `elicitation/specification_gap_detector.py`, `agents/elicitation.py` |
| A3 | LLM agent (tool loop) | writes and repairs the SysML v2 model until A4 accepts it | `agents/modeler.py` |
| A4 | deterministic tool | ANTLR4 grammar + structural rules (hierarchy, isolated parts, port direction/type, one flow per input port, states reachable, transitions present) + traceability + numeric provenance | `validation/antlr_compiler.py`, `verification/semantic_checks.py`, `verification/numeric_provenance.py` |
| A5 | deterministic tool | mass / power / autonomy budget; unknown value => `incomplet`, never 0 | `contracts/agent_session.py` (`compute_physics`), `verification/physics_calculator.py` |
| A6 | LLM agent | independent semantic review, cites the element and REQ id, sends issues back to A3 | `agents/reviewer.py` |
| A7 | LLM agent (orchestrator) | calls A2, A3, A6 and the tools, decides the next step, lucid stop | `contracts/agent_session.py` |

The PDF report is refused by code (not only by prompt) while A4 reports an error or A6 is not `conforme`.
Diagrams (BDD hierarchy, requirements, IBD with ports, state machine, activity, budgets) are drawn only
from the SysML text; a failed rendering is reported, never replaced by a placeholder.

`/api/run-pipeline` is the former fixed-order pipeline (no agents), kept for API compatibility.


## Repository layout

```
sysmeasy/
├── sysmeasy/
│   ├── agents/           # A2 elicitation, A3 modeler, A6 reviewer (LLM tool loops)
│   ├── contracts/        # Input1 schema, JCS seal, Gemini client, agent loop, A7 session
│   ├── extraction/       # A1 — PDF and text ingestion
│   ├── elicitation/      # A2 gap review, legacy NL parser
│   ├── generation/       # legacy template generation and LLM repair
│   ├── validation/       # A4 — generated SysML v2 ANTLR4 parser
│   ├── verification/     # A4 structural rules, numeric provenance, A5 budgets
│   ├── orchestrator/     # hash-chained audit logger
│   └── methodology/      # diagram selection and PlantUML rendering
├── examples/             # Reference payloads & specifications
├── tests/                # Automated test suite (offline, fake LLM client)
├── static/               # Web application assets
├── templates/            # SysML v2 Jinja2 reference templates (legacy pipeline)
├── server.py             # FastAPI web application server
└── pyproject.toml
```

The A4 parser is generated from
[daltskin/sysml-v2-grammar](https://github.com/daltskin/sysml-v2-grammar)
v2026.09.1, derived from the OMG SysML v2/KerML textual grammar. The ANTLR
Python runtime is pinned to 4.13.2 to match the generated sources. This stage
validates syntax; semantic validation remains in the separate verification
stages.

---

## Quick start

```bash
# Install in editable mode (Python 3.11+)
pip install -e ".[dev]"

# Run the full test suite
pytest tests/ -v

# Verify audit chain integrity
python scripts/verify_audit_chain.py

# Start the web interface
uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

### Gemini API Key Configuration

Each user must provide their own Gemini API key (`.env` is excluded from Git):
- **Via the web UI**: open `http://127.0.0.1:8000`, click the **Clé API Gemini** button in the right sidebar, paste your key, and save.
- **Via `.env`**: create a `.env` file at the project root containing `GEMINI_API_KEY=your_key_here`.

---

## Tests

| Test file | What it covers |
|---|---|
| `test_rfc8785_conformance.py` | JCS canonical serialization against RFC 8785 Appendix vectors |
| `test_input1_hash.py` | INPUT 1 v1.0 and v1.1 deterministic hash values |
| `test_physics_sensitivity.py` | 340 W budget, DoD sweep, autonomy ≥ 90 min |
| `test_physics_vs_llm.py` | M5 catches arithmetic errors the LLM would propagate |
| `test_semantic_checks.py` | A4 structural rules (isolated part, shared input port, missing transitions…) |
| `test_agent_session.py` | multi-agent flow and finalization gate with a fake LLM client |
| `test_reproducibility.py` | Deterministic re-hash and v1.0→v1.1 chain integrity |

All tests must pass before any merge to `main`.

---

## Reference hashes (INPUT 1 — Rover use case)

| Artifact | JCS SHA-256 |
|---|---|
| `rover_v1.0.input1.json` | `1c8d8832059300e063a676c9b8b9475fca923d1ccee7527ec368f051afc43871` |
| `rover_v1.1.input1.json` | `9157a8d34a07a958fd822f97b25254beeb1aaa69ac529792bbcf68cf557cb22c` |
| `rover_audit_trace.json` | trace\_sha256 `051f71f567bab710ededdd6efda5974e8273b689c1413905f13c7f1ae29a4296` |

These values are asserted in the test suite and must not change.
