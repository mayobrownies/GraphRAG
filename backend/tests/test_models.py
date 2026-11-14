from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.models import Models, _build_agents


class RecordingChatModel(BaseChatModel):
    # Stands in for ChatOllama: saves the messages of each call so tests can see what the model received
    calls: list[list[str]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "recording"

    # Extra call options (such as format) of each call
    options: list[dict] = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append([message.text for message in messages])
        self.options.append(kwargs)
        reply = AIMessage(content=f"reply {len(self.calls)}")
        return ChatResult(generations=[ChatGeneration(message=reply)])


@pytest.fixture
def llm():
    return RecordingChatModel()


@pytest.fixture
def models(llm):
    agent, memory_agent = _build_agents(llm, InMemorySaver())
    client = AsyncMock()
    client.embed.return_value = SimpleNamespace(embeddings=[[0.1, 0.2]])
    return Models(
        client=client,
        embedding_model="embed-test",
        embedding_dimensions=1024,
        agent=agent,
        memory_agent=memory_agent,
        llm=llm,
    )


async def test_same_thread_remembers_earlier_messages(models, llm):
    assert await models.chat("first", thread_id="a") == "reply 1"
    await models.chat("second", thread_id="a")
    assert llm.calls[1] == ["first", "reply 1", "second"]


async def test_different_threads_do_not_share_history(models, llm):
    await models.chat("first", thread_id="a")
    await models.chat("other", thread_id="b")
    assert llm.calls[1] == ["other"]


async def test_chat_without_thread_keeps_nothing(models, llm):
    await models.chat("first")
    await models.chat("second")
    assert llm.calls == [["first"], ["second"]]


async def test_schema_call_sends_the_schema_as_format_and_keeps_nothing(models, llm):
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    assert await models.chat("first", schema=schema) == "reply 1"
    await models.chat("second", schema=schema)
    assert llm.calls == [["first"], ["second"]]
    assert llm.options[0]["format"] == schema


async def test_schema_call_rejects_a_thread_id(models, llm):
    with pytest.raises(ValueError):
        await models.chat("first", thread_id="a", schema={"type": "object"})
    assert llm.calls == []


async def test_embed_sends_truncate_false(models):
    await models.embed(["a", "b"])
    models.client.embed.assert_awaited_once_with(
        model="embed-test",
        input=["a", "b"],
        truncate=False,
        dimensions=1024,
    )


@pytest.mark.parametrize("text", ["", ["a", "  "]])
async def test_embed_rejects_empty_input(models, text):
    with pytest.raises(ValueError):
        await models.embed(text)
    models.client.embed.assert_not_awaited()
