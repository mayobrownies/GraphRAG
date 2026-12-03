"""Async Neo4j storage for the paper graph and the entity graph extracted from each paper's chunks.

(:Paper)-[:HAS_CHUNK]->(:KGChunk)-[:MENTIONS]->(:KGEntity), and relation edges between entities
(USES, EXTENDS, ...) that carry the account, doc_id, chunk_id and page of the chunk they came from.
Both graphs share the Paper revision, so one fence stops a replaced or deleted job writing either.
Reads trust the given doc_ids, so callers must pass only authorized, ready ones.
"""
from dataclasses import dataclass
import re

from neo4j import AsyncDriver, AsyncGraphDatabase, Query

from app.graph_schema import MIN_WEIGHT, RELATIONS, GraphChunk, Paper, normalize_name, required_text

# Relation labels are a fixed allowlist, so they are the only text placed into Cypher
RELATION_TYPES = "|".join(relation.upper() for relation in RELATIONS)

CONSTRAINTS = (
    "CREATE CONSTRAINT paper_doc_id IF NOT EXISTS FOR (p:Paper) REQUIRE p.doc_id IS UNIQUE",
    "CREATE CONSTRAINT paper_graph_lock IF NOT EXISTS FOR (l:PaperGraphLock) REQUIRE l.name IS UNIQUE",
    "CREATE CONSTRAINT kg_entity_id IF NOT EXISTS FOR (e:KGEntity) REQUIRE e.entity_id IS UNIQUE",
    "CREATE CONSTRAINT kg_chunk_key IF NOT EXISTS FOR (c:KGChunk) REQUIRE c.key IS UNIQUE",
    # Keyword index over entity names, as in the GraphRAG tutorial, to find the entities a question names
    "CREATE FULLTEXT INDEX kg_entity_name IF NOT EXISTS FOR (e:KGEntity) ON EACH [e.name]",
)


class StaleGraphWrite(ValueError):
    """The document was replaced or deleted after this job started."""


@dataclass
class GraphStore:
    driver: AsyncDriver
    database: str = "neo4j"
    query_timeout: float = 15.0

    @classmethod
    def connect(cls, uri: str, username: str, password: str, database: str = "neo4j"):
        for name, value in (("uri", uri), ("username", username), ("password", password), ("database", database)):
            required_text(value, name)
        return cls(AsyncGraphDatabase.driver(
            uri, auth=(username, password), connection_timeout=10,
            connection_acquisition_timeout=15, max_transaction_retry_time=15,
            # Traversal names every allowed relation type, and Neo4j warns on each query about types no paper
            # has produced yet, such as the biomedical ones in an AI-only library
            notifications_disabled_classifications=["UNRECOGNIZED"],
        ), database)

    async def close(self):
        await self.driver.close()

    async def verify_connection(self):
        await self.driver.verify_connectivity()
        async with self.driver.session(database=self.database) as session:
            await (await session.run(Query("RETURN 1 AS ok", timeout=self.query_timeout))).consume()

    async def create_constraints(self):
        async with self.driver.session(database=self.database) as session:
            for query in CONSTRAINTS:
                await (await session.run(Query(query, timeout=self.query_timeout))).consume()

    async def _run(self, tx, query, /, **params):
        result = await tx.run(query, **params)
        return await result.data()

    async def _read(self, query, /, **params):
        async with self.driver.session(database=self.database, default_access_mode="READ") as session:
            async def run(tx):
                return await self._run(tx, query, **params)
            run.timeout = self.query_timeout
            return await session.execute_read(run)

    async def _write(self, callback):
        callback.timeout = self.query_timeout
        async with self.driver.session(database=self.database) as session:
            return await session.execute_write(callback)

    @staticmethod
    def _scope(doc_ids, field="doc_id"):
        return sorted({required_text(doc_id, field) for doc_id in doc_ids})

    @staticmethod
    def _limit(value, field="limit"):
        if type(value) is not int or not 1 <= value <= 200:
            raise ValueError(f"{field} must be between 1 and 200")

    async def _lock(self, tx, account):
        # Serializes one account's paper writes so papers added at the same time still link to each other.
        await self._run(tx, "MERGE (l:PaperGraphLock {name:$account}) SET l.writes=coalesce(l.writes,0)+1", account=account)

    async def _remove_edges(self, tx, doc_id):
        await self._run(tx, "MATCH (:Paper {doc_id:$doc_id})-[r:ASSOCIATED_WITH]-() DELETE r", doc_id=doc_id)

    async def _remove_entities(self, tx, account, doc_id):
        # Relation edges and chunks belong to one paper; an entity goes only when no chunk mentions it,
        # so entities shared with the account's other papers stay
        await self._run(tx, f"MATCH ()-[r:{RELATION_TYPES}]->() WHERE r.account=$account AND r.doc_id=$doc_id DELETE r",
                        account=account, doc_id=doc_id)
        await self._run(tx, "MATCH (c:KGChunk {account:$account, doc_id:$doc_id}) DETACH DELETE c",
                        account=account, doc_id=doc_id)
        await self._run(tx, """
            MATCH (e:KGEntity {account:$account}) WHERE NOT EXISTS { MATCH (:KGChunk)-[:MENTIONS]->(e) }
            DETACH DELETE e
        """, account=account)

    async def begin_document(self, account: str, doc_id: str) -> int:
        """Start a new revision and clear the paper's old embedding, edges and entity data."""
        required_text(account, "account")
        self._scope([doc_id])
        async def begin(tx):
            await self._lock(tx, account)
            rows = await self._run(tx, """
                MERGE (p:Paper {doc_id:$doc_id})
                ON CREATE SET p.revision=0
                SET p.revision=p.revision+1, p.active=true, p.account=$account
                REMOVE p.embedding
                RETURN p.revision AS revision
            """, account=account, doc_id=doc_id)
            await self._remove_edges(tx, doc_id)
            await self._remove_entities(tx, account, doc_id)
            return rows[0]["revision"]
        return await self._write(begin)

    async def add_paper(self, account: str, revision: int, paper: Paper, min_weight: float = MIN_WEIGHT) -> list[dict]:
        """Store the embedding and link the paper to every active paper of the same account at or above min_weight."""
        required_text(account, "account")
        if type(revision) is not int or revision < 1:
            raise ValueError("revision must be a positive integer")
        if type(min_weight) not in (int, float) or not -1 <= min_weight <= 1:
            raise ValueError("min_weight must be between -1 and 1")
        async def insert(tx):
            await self._lock(tx, account)
            rows = await self._run(tx, """
                MATCH (p:Paper {doc_id:$doc_id})
                WHERE p.active=true AND p.revision=$revision AND p.account=$account
                SET p.name=$name, p.search_name=$search_name, p.embedding=$embedding
                RETURN p.doc_id AS doc_id
            """, doc_id=paper.doc_id, revision=revision, account=account, name=paper.name,
                search_name=normalize_name(paper.name), embedding=list(paper.embedding))
            if not rows:
                raise StaleGraphWrite("Document revision is no longer active")
            await self._remove_edges(tx, paper.doc_id)
            # vector.similarity.cosine is scaled to [0, 1]; convert back to [-1, 1].
            return await self._run(tx, """
                MATCH (p:Paper {doc_id:$doc_id}), (o:Paper {account:$account})
                WHERE o.active=true AND o.embedding IS NOT NULL AND o.doc_id<>p.doc_id
                WITH p, o, 2*vector.similarity.cosine(p.embedding, o.embedding)-1 AS weight
                WHERE weight >= $min_weight
                CREATE (p)-[:ASSOCIATED_WITH {weight:weight}]->(o)
                RETURN o.doc_id AS doc_id, weight
                ORDER BY weight DESC, doc_id
            """, doc_id=paper.doc_id, account=account, min_weight=min_weight)
        return await self._write(insert)

    async def add_chunk(self, account: str, revision: int, chunk: GraphChunk) -> None:
        """Store one chunk's entities and relations under the paper's current revision."""
        required_text(account, "account")
        if type(revision) is not int or revision < 1:
            raise ValueError("revision must be a positive integer")
        key = f"{chunk.doc_id}/{chunk.chunk_id}"
        entities = [
            {"entity_id": e.id_for(account), "name": e.name, "key": e.key, "type": e.type} for e in chunk.entities
        ]
        by_relation: dict[str, list[dict]] = {}
        for r in chunk.relations:
            by_relation.setdefault(r.relation, []).append(
                {"source": r.source.id_for(account), "target": r.target.id_for(account)}
            )
        async def insert(tx):
            # The same lock as add_paper, so a paper's removal can't delete an entity this chunk is about to mention
            await self._lock(tx, account)
            rows = await self._run(tx, """
                MATCH (p:Paper {doc_id:$doc_id})
                WHERE p.active=true AND p.revision=$revision AND p.account=$account
                CREATE (p)-[:HAS_CHUNK]->(:KGChunk {key:$key, account:$account, doc_id:$doc_id,
                    chunk_id:$chunk_id, page:$page})
                RETURN p.doc_id AS doc_id
            """, doc_id=chunk.doc_id, revision=revision, account=account, key=key,
                chunk_id=chunk.chunk_id, page=chunk.page)
            if not rows:
                raise StaleGraphWrite("Document revision is no longer active")
            # The first name seen for an entity is the one shown; the key is what merges papers
            await self._run(tx, """
                MATCH (c:KGChunk {key:$key})
                UNWIND $entities AS item
                MERGE (e:KGEntity {entity_id:item.entity_id})
                ON CREATE SET e.account=$account, e.name=item.name, e.key=item.key, e.type=item.type
                MERGE (c)-[:MENTIONS]->(e)
            """, key=key, entities=entities, account=account)
            for relation, pairs in by_relation.items():
                # relation passed graph_schema's allowlist, so it is one of RELATION_TYPES
                await self._run(tx, f"""
                    UNWIND $pairs AS pair
                    MATCH (a:KGEntity {{entity_id:pair.source, account:$account}}),
                          (b:KGEntity {{entity_id:pair.target, account:$account}})
                    CREATE (a)-[:{relation.upper()} {{account:$account, doc_id:$doc_id,
                        chunk_id:$chunk_id, page:$page}}]->(b)
                """, pairs=pairs, account=account, doc_id=chunk.doc_id, chunk_id=chunk.chunk_id, page=chunk.page)
        await self._write(insert)

    async def delete_document(self, account: str, doc_id: str):
        """Leave a tombstone so a late job cannot recreate the paper."""
        required_text(account, "account")
        self._scope([doc_id])
        async def delete(tx):
            await self._lock(tx, account)
            await self._run(tx, """
                MERGE (p:Paper {doc_id:$doc_id})
                ON CREATE SET p.revision=0, p.account=$account
                SET p.revision=p.revision+1, p.active=false
                REMOVE p.embedding, p.name, p.search_name
            """, account=account, doc_id=doc_id)
            await self._remove_edges(tx, doc_id)
            await self._remove_entities(tx, account, doc_id)
        await self._write(delete)

    async def graph(self, doc_ids: list[str], text: str = "", limit: int = 50, per_paper: int = 5) -> dict:
        """Selected papers whose names contain text, with each one's strongest links among them."""
        docs = self._scope(doc_ids)
        self._limit(limit)
        self._limit(per_paper, "per_paper")
        if not docs:
            return {"nodes": [], "edges": []}
        nodes = await self._read("""
            MATCH (p:Paper)
            WHERE p.doc_id IN $doc_ids AND p.active=true AND p.embedding IS NOT NULL
                AND p.search_name CONTAINS $text
            RETURN p.doc_id AS doc_id, p.name AS name
            ORDER BY name, doc_id LIMIT $limit
        """, doc_ids=docs, text=normalize_name(text) if text.strip() else "", limit=limit)
        ids = [node["doc_id"] for node in nodes]
        if not ids:
            return {"nodes": [], "edges": []}
        edges = await self._read("""
            MATCH (p:Paper)-[r:ASSOCIATED_WITH]-(o:Paper)
            WHERE p.doc_id IN $ids AND o.doc_id IN $ids
            WITH p, r, o ORDER BY r.weight DESC, o.doc_id
            WITH p, collect(r)[..$per_paper] AS strongest
            UNWIND strongest AS r
            WITH DISTINCT r
            RETURN startNode(r).doc_id AS source, endNode(r).doc_id AS target, r.weight AS weight
            ORDER BY weight DESC, source, target
        """, ids=ids, per_paper=per_paper)
        return {"nodes": nodes, "edges": edges}

    async def traverse(self, account: str, doc_ids: list[str], entity_ids: list[str],
                       hops: int = 2, limit: int = 20, per_branch: int = 5) -> list[dict]:
        """Paths of 1 to hops relation edges from the seeds: those joining two seeds first, shortest first, then
        those linking two papers. Each (seed, first hop) branch keeps at most per_branch paths.
        Every edge must come from a selected paper."""
        required_text(account, "account")
        docs = self._scope(doc_ids)
        seeds = self._scope(entity_ids, "entity_id")
        self._limit(limit)
        self._limit(per_branch, "per_branch")
        if hops not in (1, 2) or type(hops) is not int:
            raise ValueError("hops must be 1 or 2")
        if not docs or not seeds:
            return []
        # Only the validated hop count and the fixed relation types enter the template. Paths joining two seeds
        # rank first and shortest first, so "BERT uses Transformer" beats "BERT uses Adam; Transformer uses Adam"
        # for a question naming both. A path through a seed is dropped: its two halves are paths of their own.
        # A path joining two seeds is kept from one end only. Paths that link papers rank next: a seed such as
        # BERT has over 20 one-hop paths inside its own paper. The branch cap stops one hub taking every slot:
        # by name order alone all 20 paths were "BERT uses Adam; ...", none via Transformer
        rank = ("ends DESC, CASE WHEN ends THEN length(p) ELSE 0 END, papers DESC, length(p),"
                " [n IN nodes(p) | n.key], [r IN relationships(p) | r.chunk_id]")
        return await self._read(f"""
            MATCH p=(seed:KGEntity {{account:$account}})-[:{RELATION_TYPES}*1..{hops}]-(reached:KGEntity)
            WHERE seed.entity_id IN $seeds
                AND all(r IN relationships(p) WHERE r.account=$account AND r.doc_id IN $doc_ids)
                AND all(n IN nodes(p) WHERE single(m IN nodes(p) WHERE m=n))
                AND none(n IN nodes(p)[1..-1] WHERE n.entity_id IN $seeds)
                AND NOT (reached.entity_id IN $seeds AND reached.entity_id < seed.entity_id)
            WITH p, seed, nodes(p)[1] AS first, reached.entity_id IN $seeds AS ends,
                size(reduce(papers = [], r IN relationships(p) |
                    CASE WHEN r.doc_id IN papers THEN papers ELSE papers + r.doc_id END)) AS papers
            ORDER BY {rank}
            WITH seed, first, collect({{p:p, ends:ends, papers:papers}})[..$per_branch] AS kept
            UNWIND kept AS k
            WITH k.p AS p, k.ends AS ends, k.papers AS papers
            ORDER BY {rank} LIMIT $limit
            RETURN [n IN nodes(p) | {{id:n.entity_id, name:n.name, type:n.type}}] AS nodes,
                [r IN relationships(p) | {{source:startNode(r).entity_id, target:endNode(r).entity_id,
                    relation:toLower(type(r)), doc_id:r.doc_id, chunk_id:r.chunk_id, page:r.page}}] AS rels
        """, account=account, doc_ids=docs, seeds=seeds, limit=limit, per_branch=per_branch)

    async def entities_named(self, account: str, doc_ids: list[str], question: str, limit: int = 50) -> list[dict]:
        """Entities of the selected papers whose names share a word with the question, from the full-text index."""
        required_text(account, "account")
        docs = self._scope(doc_ids)
        self._limit(limit)
        # Only lowercase word characters reach Lucene, so the question can't add operators or change the query
        words = list(dict.fromkeys(word.lower() for word in re.findall(r"\w+", question)))[:200]
        if not docs or not words:
            return []
        return await self._read("""
            CALL db.index.fulltext.queryNodes('kg_entity_name', $terms, {limit:$limit}) YIELD node
            WHERE node.account=$account AND EXISTS {
                MATCH (c:KGChunk)-[:MENTIONS]->(node) WHERE c.account=$account AND c.doc_id IN $doc_ids
            }
            RETURN node.entity_id AS id, node.key AS key
        """, terms=" OR ".join(words), account=account, doc_ids=docs, limit=limit)

    async def chunk_entities(self, account: str, doc_ids: list[str], chunk_ids: list[str]) -> list[str]:
        """Ids of the entities the given chunks of the selected papers mention."""
        required_text(account, "account")
        docs = self._scope(doc_ids)
        chunks = self._scope(chunk_ids, "chunk_id")
        if not docs or not chunks:
            return []
        rows = await self._read("""
            MATCH (c:KGChunk {account:$account})-[:MENTIONS]->(e:KGEntity)
            WHERE c.doc_id IN $doc_ids AND c.chunk_id IN $chunk_ids
            RETURN DISTINCT e.entity_id AS id ORDER BY id
        """, account=account, doc_ids=docs, chunk_ids=chunks)
        return [row["id"] for row in rows]
