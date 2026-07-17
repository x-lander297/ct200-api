from pydantic import BaseModel
from typing import Optional
from datetime import datetime


# --- Node ---

class NodeBase(BaseModel):
    heading: str
    level: int
    body_text: str
    content_hash: str
    path: str
    parent_id: Optional[int] = None

class NodeOut(NodeBase):
    id: int
    version_id: int
    children: list["NodeOut"] = []

    model_config = {"from_attributes": True}

NodeOut.model_rebuild()


# --- Document / Version ---

class DocumentOut(BaseModel):
    id: int
    name: str
    created_at: datetime

    model_config = {"from_attributes": True}

class VersionOut(BaseModel):
    id: int
    document_id: int
    version_number: int
    ingested_at: datetime

    model_config = {"from_attributes": True}


# --- Diff ---

class NodeDiff(BaseModel):
    node_path: str
    changed: bool
    v1_text: Optional[str] = None
    v2_text: Optional[str] = None


# --- Selection ---

class SelectionNodeIn(BaseModel):
    node_id: int
    version_id: int

class SelectionIn(BaseModel):
    name: str
    nodes: list[SelectionNodeIn]

class SelectionNodeOut(BaseModel):
    node_id: int
    version_id: int
    text_snapshot: str
    hash_snapshot: str

    model_config = {"from_attributes": True}

class SelectionOut(BaseModel):
    id: int
    name: str
    created_at: datetime
    nodes: list[SelectionNodeOut] = []

    model_config = {"from_attributes": True}


# --- LLM / Generation ---

class TestCase(BaseModel):
    id: str
    title: str
    steps: list[str]
    expected_result: str

class GenerationOut(BaseModel):
    selection_id: int
    test_cases: list[TestCase]
    generated_at: datetime
    node_versions: list[dict]
    status: str


# --- Staleness ---

class StalenessEntry(BaseModel):
    node_id: int
    version_id: int
    stale: bool
    reason: Optional[str] = None

class RetrievalOut(BaseModel):
    selection_id: int
    test_cases: list[TestCase]
    generated_at: datetime
    staleness: list[StalenessEntry]
    any_stale: bool