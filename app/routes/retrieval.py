"""
Retrieval API routes with staleness checking.

Implements:
- GET /retrieval/selection/{selection_id}: get generation for a selection
  with per-node staleness information.
- GET /retrieval/node/{node_id}: get all generations that include a specific
  node, each with staleness information.
"""

import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Selection, Node
from app.schemas import RetrievalOut, StalenessEntry, TestCase
from app.llm import get_generation, check_staleness, generations_collection

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/retrieval", tags=["retrieval"])


def _convert_test_cases(test_cases: List[dict]) -> List[TestCase]:
    """Convert a list of test-case dicts to TestCase Pydantic objects."""
    return [
        TestCase(
            id=tc["id"],
            title=tc["title"],
            steps=tc["steps"],
            expected_result=tc["expected_result"],
        )
        for tc in test_cases
    ]


def _build_retrieval_out(gen_doc: dict, db: Session) -> RetrievalOut:
    """Convert a generation document to RetrievalOut with staleness computed."""
    # Compute staleness
    staleness_entries = check_staleness(gen_doc, db)
    # Sort for deterministic order
    staleness_entries.sort(key=lambda e: (e["node_id"], e["version_id"]))

    any_stale = any(entry["stale"] for entry in staleness_entries)

    return RetrievalOut(
        selection_id=gen_doc["selection_id"],
        test_cases=_convert_test_cases(gen_doc["test_cases"]),
        generated_at=gen_doc["generated_at"],
        staleness=[
            StalenessEntry(
                node_id=entry["node_id"],
                version_id=entry["version_id"],
                stale=entry["stale"],
                reason=entry.get("reason"),
            )
            for entry in staleness_entries
        ],
        any_stale=any_stale,
    )


@router.get("/selection/{selection_id}", response_model=RetrievalOut)
def get_generation_with_staleness_by_selection(
    selection_id: int,
    db: Session = Depends(get_db),
) -> RetrievalOut:
    """
    Retrieve the latest generation for a selection, including staleness
    information for each node in the generation snapshot.
    """
    # Validate selection exists
    selection = db.query(Selection).filter(Selection.id == selection_id).first()
    if not selection:
        raise HTTPException(status_code=404, detail="Selection not found")

    if generations_collection is None:
        raise HTTPException(
            status_code=503,
            detail="MongoDB not available; cannot retrieve generations"
        )

    gen_doc = get_generation(selection_id)
    if not gen_doc:
        raise HTTPException(
            status_code=404,
            detail="No generation found for this selection"
        )

    return _build_retrieval_out(gen_doc, db)


@router.get("/node/{node_id}", response_model=List[RetrievalOut])
def get_generations_with_staleness_by_node(
    node_id: int,
    db: Session = Depends(get_db),
) -> List[RetrievalOut]:
    """
    Retrieve all generations that include the given node in their snapshot,
    each with staleness information.
    """
    # Validate node exists
    node = db.query(Node).filter(Node.id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")

    if generations_collection is None:
        raise HTTPException(
            status_code=503,
            detail="MongoDB not available; cannot retrieve generations"
        )

    # Query MongoDB for generations where node_snapshots contains node_id
    cursor = generations_collection.find(
        {"node_snapshots.node_id": node_id}
    ).sort("generated_at", -1)

    docs = list(cursor)
    if not docs:
        raise HTTPException(
            status_code=404,
            detail=f"No generations found containing node {node_id}"
        )

    # Build response for each generation, skip any that fail
    results = []
    for doc in docs:
        try:
            results.append(_build_retrieval_out(doc, db))
        except Exception as e:
            logger.exception(f"Error building RetrievalOut for document {doc.get('_id')}")
            continue

    if not results:
        # All documents failed processing; return 500
        raise HTTPException(
            status_code=500,
            detail="Failed to process generation documents."
        )

    return results