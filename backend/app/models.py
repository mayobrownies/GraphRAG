"""
Qwen through Ollama: a LangChain agent for chat (extraction and answer generation) and the Ollama client for embeddings (chunks and queries)
Model names and the Ollama URL come from config (OLLAMA_LLM_MODEL, OLLAMA_EMBED_MODEL, OLLAMA_BASE_URL)
Two agents share one chat model. Calls with a thread_id use the one with checkpointer memory
Calls without a thread_id keep nothing, so extraction and the benchmark can't be affected by earlier answers
The same embedding model must be used for chunks and queries
truncate=False makes Ollama raise on text longer than the embedding model's context, so keep the chunk size below it
LangChain's OllamaEmbeddings can't send truncate=False, so embeddings use the Ollama client directly
Shared data types (DocumentRecord, Response, ...) are in schemas.py
"""

from dataclasses import dataclass
from typing import Self

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_ollama import ChatOllama
from langgraph.checkpoint.base import BaseCheckpointSaver
from ollama import AsyncClient


def _build_agents(llm: BaseChatModel, checkpointer: BaseCheckpointSaver) -> tuple[Runnable, Runnable]:
    return (
        create_agent(llm, tools=[]),
        create_agent(llm, tools=[], checkpointer=checkpointer),
    )


@dataclass
class Models:
    client: AsyncClient
    embedding_model: str
    embedding_dimensions: int
    agent: Runnable
    memory_agent: Runnable

    @classmethod
    def create(
        cls,
        base_url: str,
        chat_model: str,
        embedding_model: str,
        embedding_dimensions: int,
        checkpointer: BaseCheckpointSaver,
    ) -> Self:
        agent, memory_agent = _build_agents(ChatOllama(model=chat_model, base_url=base_url), checkpointer)
        return cls(
            client=AsyncClient(host=base_url),
            embedding_model=embedding_model,
            embedding_dimensions=embedding_dimensions,
            agent=agent,
            memory_agent=memory_agent,
        )

    async def chat(self, prompt: str, thread_id: str | None = None) -> str:
        if not prompt.strip():
            raise ValueError("A non-empty prompt is required.")
        agent = self.memory_agent if thread_id else self.agent
        config = {"configurable": {"thread_id": thread_id}} if thread_id else None
        result = await agent.ainvoke({"messages": [{"role": "user", "content": prompt}]}, config)
        return result["messages"][-1].text

    async def embed(self, text: str | list[str]) -> list[list[float]]:
        inputs = [text] if isinstance(text, str) else text
        if not inputs or any(not item.strip() for item in inputs):
            raise ValueError("Embedding inputs must contain non-empty text.")
        response = await self.client.embed(
            model=self.embedding_model,
            input=inputs,
            truncate=False,
            dimensions=self.embedding_dimensions,
        )
        return response.embeddings
