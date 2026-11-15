"""
Chat and embedding models through Ollama: a LangChain agent for chat (answer generation) and the Ollama client for embeddings (chunks and queries)
Model names and the Ollama URL come from config (OLLAMA_LLM_MODEL, OLLAMA_EMBED_MODEL, OLLAMA_BASE_URL)
Chat calls keep no history, so one answer can't affect the next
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
from ollama import AsyncClient


@dataclass
class Models:
    client: AsyncClient
    embedding_model: str
    embedding_dimensions: int
    agent: Runnable
    # The chat model itself, for calls with a JSON schema; the agent can't pass one per call
    llm: BaseChatModel | None = None

    @classmethod
    def create(
        cls,
        base_url: str,
        chat_model: str,
        embedding_model: str,
        embedding_dimensions: int,
    ) -> Self:
        # reasoning=False turns off the model's thinking mode. Left on, Qwen spent its whole output budget
        # thinking and ran into the context limit before writing the JSON answer, so every query failed
        llm = ChatOllama(model=chat_model, base_url=base_url, reasoning=False)
        return cls(
            client=AsyncClient(host=base_url),
            embedding_model=embedding_model,
            embedding_dimensions=embedding_dimensions,
            agent=create_agent(llm, tools=[]),
            llm=llm,
        )

    async def chat(self, prompt: str, schema: dict | None = None) -> str:
        # schema: a JSON schema the reply must match. Ollama constrains decoding to it (structured outputs),
        # so a small model can't add or drop keys
        if not prompt.strip():
            raise ValueError("A non-empty prompt is required.")
        if schema is not None:
            reply = await self.llm.ainvoke([{"role": "user", "content": prompt}], format=schema)
            return reply.text
        result = await self.agent.ainvoke({"messages": [{"role": "user", "content": prompt}]})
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
