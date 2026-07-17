"""
LLM-powered test case generation API.

Implements:
- POST /generations: generate test cases for a selection
- GET /generations/{selection_id}: retrieve the latest generation for a selection
  (full staleness checking is in retrieval.py; this returns the raw generation)
"""

import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from pydantic import BaseModel

from app.database import get_db
from app.models import Selection, SelectionNode
from app.schemas import GenerationOut, TestCase
from app.llm import generate_test_cases, get_generation

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/generations", tags=["generations"])


class GenerationRequest(BaseModel):
    selection_id: int
    force: bool = False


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


@router.post("/", response_model=GenerationOut, status_code=status.HTTP_201_CREATED)
def create_generation(
    req: GenerationRequest,
    db: Session = Depends(get_db),
):
    """
    Generate test cases for a given selection.
    If a valid cached generation exists (same node snapshots), it is returned
    unless `force=True`.
    """
    # Validate selection exists
    selection = db.query(Selection).filter(Selection.id == req.selection_id).first()
    if not selection:
        raise HTTPException(status_code=404, detail="Selection not found")

    # Get selection nodes
    selection_nodes = db.query(SelectionNode).filter(
        SelectionNode.selection_id == selection.id
    ).order_by(SelectionNode.id).all()

    if not selection_nodes:
        raise HTTPException(
            status_code=400,
            detail="Selection has no nodes; cannot generate test cases"
        )

    # Build list of node+version pairs for the LLM
    node_version_pairs = [
        {"node_id": sn.node_id, "version_id": sn.version_id}
        for sn in selection_nodes
    ]

    try:
        result = generate_test_cases(
            selection_id=selection.id,
            node_version_pairs=node_version_pairs,
            db=db,
            force=req.force,
        )
    except Exception as e:
        logger.error(f"LLM generation failed for selection {req.selection_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to generate test cases."
        )

    return GenerationOut(
        selection_id=selection.id,
        test_cases=_convert_test_cases(result["test_cases"]),
        generated_at=result["generated_at"],
        node_versions=result["node_versions"],
        status=result["status"],
    )


@router.get("/{selection_id}", response_model=GenerationOut)
def get_generation_by_selection(
    selection_id: int,
    db: Session = Depends(get_db),
):
    """
    Retrieve the latest generation for a given selection.
    This returns the stored generation without staleness information.
    For staleness, use the retrieval endpoint.
    """
    # Validate selection exists
    selection = db.query(Selection).filter(Selection.id == selection_id).first()
    if not selection:
        raise HTTPException(status_code=404, detail="Selection not found")

    gen_doc = get_generation(selection_id)
    if not gen_doc:
        raise HTTPException(
            status_code=404,
            detail="No generation found for this selection"
        )

    return GenerationOut(
        selection_id=selection.id,
        test_cases=_convert_test_cases(gen_doc["test_cases"]),
        generated_at=gen_doc["generated_at"],
        node_versions=gen_doc["node_snapshots"],
        status=gen_doc["status"],
    )