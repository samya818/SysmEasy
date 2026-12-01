"""Specialised LLM agents coordinated by the orchestrator (Agent 7).

- Agent 2 `elicitation` : builds / updates Input1, asks for missing information.
- Agent 3 `modeler`     : writes and repairs the SysML v2 model with Agent 4 checks.
- Agent 6 `reviewer`    : independent semantic review of the model against the source.

Agent 1 (PDF extraction), Agent 4 (ANTLR + structural rules) and Agent 5 (budgets)
are deterministic tools, not LLM agents.
"""
