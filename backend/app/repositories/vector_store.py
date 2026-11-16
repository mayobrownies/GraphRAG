"""
Qdrant
Create the collection with the embedding size passed in by the caller, upsert chunk vectors with a payload
(doc_id, chunk_id, page, account, text), search filtered by account, doc ids and optionally chunk ids, and delete by doc id
Point ids are uuid5 of the chunk id (Qdrant only accepts UUIDs or ints), so inserting a chunk again overwrites its point
That doesn't remove chunks a new version of the PDF no longer has, so re-indexing still deletes the doc id first
"""

from dataclasses import dataclass
from uuid import UUID, uuid5

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    UpdateStatus,
    VectorParams,
)

# Fixed forever: a different namespace gives every chunk a new id, orphaning the points already stored
POINT_NAMESPACE = UUID("5edd2974-d8ab-4e23-bdb1-d09f59189824")


def point_id(chunk_id: str) -> str:
    # The same chunk always gets the same point id
    return str(uuid5(POINT_NAMESPACE, chunk_id))


@dataclass
class ChunkVector:
    doc_id: str
    chunk_id: str
    account: str
    page: int
    text: str
    vector: list[float]


@dataclass
class SearchResult:
    id: str
    score: float
    doc_id: str
    chunk_id: str
    page: int
    text: str


@dataclass
class VectorStore:
    client: AsyncQdrantClient
    collection: str

    async def create_collection(self, vector_size: int) -> bool:
        if await self.client.collection_exists(self.collection):
            # Qdrant can't resize a collection, so stop at startup instead of failing on the first insert
            info = await self.client.get_collection(self.collection)
            existing_size = info.config.params.vectors.size
            if existing_size != vector_size:
                raise ValueError(
                    f"Qdrant collection '{self.collection}' has vectors of size {existing_size}, "
                    f"but the embedding size is {vector_size}"
                )
            return False
        await self.client.create_collection(
            collection_name=self.collection,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
        )
        for key in ("doc_id", "account"):
            await self.client.create_payload_index(
                collection_name=self.collection,
                field_name=key,
                field_schema=PayloadSchemaType.KEYWORD,
            )
        return True

    async def insert(self, chunks: list[ChunkVector]) -> list[str]:
        if not chunks:
            return []
        ids = [point_id(chunk.chunk_id) for chunk in chunks]
        points = [
            PointStruct(
                id=point_id,
                vector=chunk.vector,
                payload={
                    "doc_id": chunk.doc_id,
                    "chunk_id": chunk.chunk_id,
                    "page": chunk.page,
                    "account": chunk.account,
                    "text": chunk.text,
                },
            )
            for point_id, chunk in zip(ids, chunks)
        ]
        await self.client.upsert(collection_name=self.collection, points=points, wait=True)
        return ids

    async def delete(self, doc_id: str) -> bool:
        result = await self.client.delete(
            collection_name=self.collection,
            points_selector=FilterSelector(
                filter=Filter(must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))])
            ),
            wait=True,
        )
        return result.status == UpdateStatus.COMPLETED

    async def search(
        self, query_vector: list[float], account: str, doc_ids: list[str], limit: int,
        chunk_ids: list[str] | None = None,
    ) -> list[SearchResult]:
        # Never search without a doc filter, so results stay within the allowed documents
        # The account filter is a second check, in case a caller ever passes another user's doc id
        # chunk_ids ranks only those chunks, such as the ones behind graph edges
        if not doc_ids or chunk_ids == []:
            return []
        conditions = [
            FieldCondition(key="account", match=MatchValue(value=account)),
            FieldCondition(key="doc_id", match=MatchAny(any=doc_ids)),
        ]
        if chunk_ids:
            conditions.append(FieldCondition(key="chunk_id", match=MatchAny(any=chunk_ids)))
        response = await self.client.query_points(
            collection_name=self.collection,
            query=query_vector,
            query_filter=Filter(must=conditions),
            limit=limit,
            with_payload=True,
        )
        return [
            SearchResult(
                id=str(point.id),
                score=point.score,
                doc_id=point.payload["doc_id"],
                chunk_id=point.payload["chunk_id"],
                page=point.payload["page"],
                text=point.payload["text"],
            )
            for point in response.points
        ]
