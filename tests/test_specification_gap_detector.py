import pytest

from sysmeasy.contracts.gemini_tools_client import AgentTurnResponse
from sysmeasy.elicitation.specification_gap_detector import (
    SpecificationGapReviewError,
    review_specification,
)


class _FakeReviewClient:
    def __init__(self, response: AgentTurnResponse) -> None:
        self.response = response
        self.request = None

    def chat_with_tools(self, system_prompt, contents, tools=None, *, temperature=0.0):
        self.request = contents
        return self.response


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
        )
    )

    with pytest.raises(SpecificationGapReviewError, match="citation exacte"):
        review_specification(
            client,
            "Machine testing system.",
            clarification_answers=("I do not know the power.",),
        )
