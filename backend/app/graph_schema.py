"""Inputs for the paper graph (one Paper node per document) and the entity graph extracted from its chunks.

No model output reaches Cypher unless it has passed this module's fixed allowlist.
"""
from dataclasses import dataclass
import json
import math
import re
import unicodedata
from uuid import NAMESPACE_URL, uuid5

# Lowest cosine similarity stored as an edge. Tune once real paper embeddings exist.
MIN_WEIGHT = 0.3

# A method is any model, architecture, or technique, so the Transformer gets the same type in every paper
ENTITY_TYPES = ("method", "dataset", "task", "gene", "protein", "pathway", "disease")
# relation: (allowed source types, allowed target types). Every allowed pair is one source with one target
RELATION_RULES = {
    "uses": ({"method"}, {"method", "dataset"}),
    "extends": ({"method"}, {"method"}),
    "evaluated_on": ({"method"}, {"dataset", "task"}),
    "outperforms": ({"method"}, {"method"}),
    "encodes": ({"gene"}, {"protein"}),
    "part_of": ({"gene", "protein"}, {"pathway"}),
    "inhibits": ({"gene", "protein"}, {"protein", "pathway"}),
    "causes": ({"gene", "protein", "pathway", "disease"}, {"disease"}),
}
RELATIONS = tuple(RELATION_RULES)


def required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def normalize_name(name: str) -> str:
    required_text(name, "name")
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def entity_key(name: str) -> str:
    # Entities from different papers merge when type and key match, so "the Transformer" and
    # "Multi-Head Attention" must meet "Transformer" and "multi-head attention" from another paper
    text = " ".join(unicodedata.normalize("NFKC", name).casefold().replace("-", " ").split())
    return re.sub(r"^(the|a|an) ", "", text.strip(" .,;:()[]{}\"'"))


def stable_id(*parts: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=False)))


def relation_allowed(source_type: str, relation: str, target_type: str) -> bool:
    sources, targets = RELATION_RULES.get(relation, ((), ()))
    return source_type in sources and target_type in targets


@dataclass(frozen=True)
class Paper:
    doc_id: str
    name: str
    embedding: tuple[float, ...]

    def __post_init__(self):
        required_text(self.doc_id, "doc_id")
        normalize_name(self.name)
        values = tuple(self.embedding)
        if not values or any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
            raise ValueError("embedding must be a non-empty list of finite numbers")
        object.__setattr__(self, "embedding", values)


@dataclass(frozen=True)
class Entity:
    name: str
    type: str

    def __post_init__(self):
        if not entity_key(required_text(self.name, "name")):
            raise ValueError("name must contain more than punctuation and articles")
        if self.type not in ENTITY_TYPES:
            raise ValueError(f"Unsupported entity type: {self.type}")

    @property
    def key(self) -> str:
        return entity_key(self.name)

    def id_for(self, account: str) -> str:
        return stable_id("kg-entity-v1", required_text(account, "account"), self.type, self.key)


@dataclass(frozen=True)
class Relation:
    source: Entity
    relation: str
    target: Entity

    def __post_init__(self):
        if not relation_allowed(self.source.type, self.relation, self.target.type):
            raise ValueError(f"Unsupported relation: {self.source.type} {self.relation} {self.target.type}")


@dataclass(frozen=True)
class GraphChunk:
    """One chunk's accepted extraction, tied to the chunk it came from so citations keep working."""
    doc_id: str
    chunk_id: str
    page: int
    entities: tuple[Entity, ...] = ()
    relations: tuple[Relation, ...] = ()

    def __post_init__(self):
        required_text(self.doc_id, "doc_id")
        required_text(self.chunk_id, "chunk_id")
        if type(self.page) is not int or self.page < 1:
            raise ValueError("page must be a positive integer")
        declared = set(self.entities)
        if any(r.source not in declared or r.target not in declared for r in self.relations):
            raise ValueError("Relation endpoints must be declared in the same chunk")
