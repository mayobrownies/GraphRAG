import json
from unittest.mock import AsyncMock

import pytest

from app.models import Models
from app.schemas.groups import PaperNode
from app.services.generation import (
    DRAFT_SCHEMA, GraphHop, InvalidGenerationResponse, RetrievedPassage, generate_answer,
)


def passage(doc_id="a", chunk_id="c1", *, text="The trial enrolled 40 adults.", via=None):
    return RetrievedPassage(
        doc_id=doc_id, doc_name=f"Paper {doc_id}", chunk_id=chunk_id, page=4, text=text, via=via,
    )


def model_output(support, *claims):
    return json.dumps({
        "support": support,
        "claims": [{"text": text, "evidence_ids": ids} for text, ids in claims],
    })


@pytest.fixture
def models():
    return AsyncMock(spec=Models)


@pytest.mark.parametrize("passages", [[], [passage(text="  ")]])
async def test_no_usable_passages_skips_chat(models, passages):
    result = await generate_answer(models, "How many participants?", passages)
    models.chat.assert_not_called()
    assert result.no_context and result.support == "none"
    assert result.sources == []
    assert result.graph.model_dump() == {"nodes": [], "edges": [], "paths": []}


async def test_uses_real_page_and_cites_in_display_order_without_memory(models):
    models.chat.return_value = model_output(
        "full", ("The follow-up was 12 weeks.", ["E2"]), ("The trial enrolled 40 adults.", ["E1", "E1"]),
    )
    result = await generate_answer(
        models, "How many participants and how long?", [passage(), passage("b", text="Follow-up was 12 weeks.")],
    )
    assert result.answer == "The follow-up was 12 weeks. [1]\n\nThe trial enrolled 40 adults. [2]"
    assert [(s.doc_id, s.chunk_id, s.page, s.origin) for s in result.sources] == [
        ("b", "c1", 4, "vector"), ("a", "c1", 4, "vector"),
    ]
    assert result.support == "full" and not result.no_context
    assert result.graph.paths == []
    # No thread_id (no memory), and the reply is constrained to the draft's JSON schema
    assert models.chat.await_args.kwargs == {"schema": DRAFT_SCHEMA}


async def test_partial_answer_returns_only_graph_paths_that_led_to_cited_passages(models):
    seed = PaperNode(doc_id="seed", name="Seed paper")
    via = GraphHop(seed=seed, weight=0.83)
    models.chat.return_value = "```json\n" + model_output("partial", ("The trial enrolled 40 adults.", ["E2", "E3"])) + "\n```"
    result = await generate_answer(models, "Who enrolled and what was the outcome?", [
        passage("seed"), passage("a", via=via), passage("a", "c2", via=via), passage("unused", via=via),
    ])
    assert result.support == "partial" and not result.no_context
    assert [s.origin for s in result.sources] == ["graph", "graph"]
    assert [n.doc_id for n in result.graph.nodes] == ["seed", "a"]
    assert [p.nodes for p in result.graph.paths] == [["seed", "a"]]
    assert result.graph.edges[0].weight == pytest.approx(0.83)


async def test_unanswerable_question_does_not_return_unrelated_citations(models):
    models.chat.return_value = model_output("none")
    result = await generate_answer(models, "What was the outcome?", [passage()])
    models.chat.assert_awaited_once()
    assert result.no_context and result.support == "none" and result.sources == []


async def test_discards_claims_with_fabricated_citations_and_marks_answer_partial(models):
    models.chat.return_value = model_output(
        "full", ("The trial enrolled 40 adults.", ["E1"]),
        ("The trial lasted 20 years.", ["E1", "E99"]),
        ("The trial cured diabetes [999].", ["E1"]),
    )
    result = await generate_answer(models, "What did the trial find?", [passage()])
    assert result.answer == "The trial enrolled 40 adults. [1]"
    assert result.support == "partial" and len(result.sources) == 1


@pytest.mark.parametrize("raw", [
    "A guess without JSON",
    model_output("none", ("The trial enrolled 40 adults.", ["E1"])),
    model_output("full"),
    model_output("full", ("A guess.", ["E99"])),
])
async def test_unusable_model_response_is_an_error_not_an_answer(models, raw):
    models.chat.return_value = raw
    with pytest.raises(InvalidGenerationResponse):
        await generate_answer(models, "How many participants?", [passage()])


async def test_prompt_keeps_ranked_evidence_bounded_and_deduplicated(models):
    models.chat.return_value = model_output("full", ("The trial enrolled 40 adults.", ["E1"]))
    passages = [passage(), passage(text="Duplicate"), *(passage(str(i), text="x" * 5_000) for i in range(20))]
    await generate_answer(models, "How many participants?", passages)
    raw = models.chat.await_args.args[0].split("below.\n", 1)[1]
    payload = json.loads(raw[raw.index('{"question"'):])
    assert payload["question"] == "How many participants?"
    assert [row["paper"] for row in payload["passages"]] == ["Paper a", *(f"Paper {i}" for i in range(6))]
    assert all(len(row["text"]) <= 1_800 for row in payload["passages"])


async def test_long_snippet_is_cut_at_a_space_and_marked(models):
    models.chat.return_value = model_output("full", ("Claim.", ["E1"]))
    result = await generate_answer(models, "Question?", [passage(text="word " * 500)])
    snippet = result.sources[0].snippet
    assert len(snippet) <= 1_800
    assert snippet.endswith("word…")
