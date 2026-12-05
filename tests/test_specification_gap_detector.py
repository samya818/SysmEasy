import pytest

from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse
from sysmeasy.elicitation.specification_gap_detector import (
    SpecificationGapReviewError,
    review_specification,
)


class _FakeReviewClient:
    def __init__(self, *responses: AgentTurnResponse) -> None:
        self.responses = list(responses)
        self.request = None
        self.requests = []

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        self.request = contents
        self.requests.append(contents)
        return self.responses.pop(0)


def test_review_returns_structured_gaps_and_keeps_source_as_data():
    client = _FakeReviewClient(
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[{"topic":"Power budget","reason":"Required for the requested calculation.",'
                '"question":"What is the nominal power?",'
                '"source_evidence":"System spec: machine communicates with controller."}],'
                '"non_blocking_gaps":[{"gap":"The operating temperature is unspecified.",'
                '"source_evidence":"System spec: machine communicates with controller."}],'
                '"approved_assumptions":[]}'
            )
        )
    )

    result = review_specification(
        client,
        "System spec: machine communicates with controller.",
    )

    assert result.blocking_gaps[0]["topic"] == "Power budget"
    assert result.non_blocking_gaps == (
        "The operating temperature is unspecified. (extrait source : « System spec: machine communicates with controller. »)",
    )
    assert client.request is not None
    assert client.request[0]["role"] == "user"


def test_review_rejects_assumption_without_exact_user_approval():
    client = _FakeReviewClient(
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[],"non_blocking_gaps":[],'
                '"approved_assumptions":[{"assumption":"Use 1200 W.",'
                '"user_approval_quote":"Use a reasonable default."}]}'
            )
        ),
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[],"non_blocking_gaps":[],'
                '"approved_assumptions":[{"assumption":"Use 1200 W.",'
                '"user_approval_quote":"Use a reasonable default."}]}'
            )
        )
    )

    result = review_specification(
        client,
        "Machine testing system.",
        clarification_answers=("I do not know the power.",),
    )
    assert result.approved_assumptions == ()
    assert len(client.requests) == 2


def test_review_drops_gaps_whose_citation_stays_unverifiable_after_retry():
    bad = (
        '{"blocking_gaps":[{"topic":"Brake","reason":"Safety.","question":"Brake pedal?",'
        '"source_evidence":"press the brake pedal"}],'
        '"non_blocking_gaps":[{"gap":"Unknown ratio.","source_evidence":"Machine testing"}],'
        '"approved_assumptions":[]}'
    )
    client = _FakeReviewClient(AgentTurnResponse(text=bad), AgentTurnResponse(text=bad))

    result = review_specification(client, "Machine testing system.")

    assert result.blocking_gaps == ()
    assert result.non_blocking_gaps == ("Unknown ratio. (extrait source : « Machine testing »)",)


def test_review_tolerates_control_characters_and_surrounding_prose():
    text = 'Voici la revue :\n{"blocking_gaps":[],"non_blocking_gaps":[{"gap":"a\tb","source_evidence":"Machine"}],' \
           '"approved_assumptions":[]}\nFin.'
    client = _FakeReviewClient(AgentTurnResponse(text=text))

    result = review_specification(client, "Machine testing system.")

    assert len(result.non_blocking_gaps) == 1
    assert len(client.requests) == 1


def test_review_prompt_keeps_the_source_abstraction_level():
    from sysmeasy.elicitation.specification_gap_detector import _SYSTEM_PROMPT

    assert "niveau d'abstraction" in _SYSTEM_PROMPT
    assert "symbolique" in _SYSTEM_PROMPT


def test_review_accepts_verbatim_evidence_across_whitespace_variations():
    client = _FakeReviewClient(
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[{"topic":"Temperature","reason":"Needed for safety.",'
                '"question":"What is the limit?",'
                '"source_evidence":"temperature threshold is unknown."}],'
                '"non_blocking_gaps":[],"approved_assumptions":[]}'
            )
        )
    )

    result = review_specification(client, "The temperature\nthreshold is unknown.")

    assert result.blocking_gaps[0]["source_evidence"] == "temperature threshold is unknown."
    assert len(client.requests) == 1


def test_review_retries_invalid_source_evidence_once():
    client = _FakeReviewClient(
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[{"topic":"Speed","reason":"Needed for sizing.",'
                '"question":"What is the maximum speed?",'
                '"source_evidence":"maximum operating speed"}],'
                '"non_blocking_gaps":[],"approved_assumptions":[]}'
            )
        ),
        AgentTurnResponse(
            text=(
                '{"blocking_gaps":[{"topic":"Speed","reason":"Needed for sizing.",'
                '"question":"What is the maximum speed?",'
                '"source_evidence":"3 600 tr/min"}],'
                '"non_blocking_gaps":[],"approved_assumptions":[]}'
            )
        ),
    )

    result = review_specification(client, "La vitesse maximale est de 3 600 tr/min.")

    assert result.blocking_gaps[0]["source_evidence"] == "3 600 tr/min"
    assert len(client.requests) == 2


def test_review_retries_invalid_json_once():
    client = _FakeReviewClient(
        AgentTurnResponse(text="This response is not JSON."),
        AgentTurnResponse(
            text='{"blocking_gaps":[],"non_blocking_gaps":[],"approved_assumptions":[]}'
        ),
    )

    result = review_specification(client, "Machine testing system.")

    assert result.blocking_gaps == ()
    assert len(client.requests) == 2


def test_review_rejects_json_still_invalid_after_one_retry():
    client = _FakeReviewClient(
        AgentTurnResponse(text="This response is not JSON."),
        AgentTurnResponse(text="Still not JSON."),
    )

    with pytest.raises(SpecificationGapReviewError, match="après une tentative de correction"):
        review_specification(client, "Machine testing system.")

    assert len(client.requests) == 2
