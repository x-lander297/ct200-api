"""
Browse API routes for the CT-200 document tree.

Implements:
- GET /sections: list top-level sections (level 1) for a given version
- GET /nodes/{node_id}: get a specific node with its children and full text
- GET /search: search across headings and body text
- GET /nodes/{node_id}/diff: compare a node across two versions
"""

from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

from app.database import get_db
from app.models import Node
from app.versioning import (
    get_latest_version,
    get_version_by_number,
    get_node_by_id,
    diff_node_across_versions,
)
from app.schemas import NodeOut

router = APIRouter(prefix="/browse", tags=["browse"])

# Default document ID (only one document in this system)
DEFAULT_DOCUMENT_ID = 1


def _get_version_id(
    doc_id: int,
    version_number: Optional[int],
    db: Session
) -> int:
    """Resolve version number to a version ID. If version_number is None,
    return the latest version. Raises 404 if not found."""
    if version_number is None:
        version = get_latest_version(doc_id, db)
    else:
        version = get_version_by_number(doc_id, version_number, db)
    if not version:
        raise HTTPException(
            status_code=404,
            detail=f"Version {version_number or 'latest'} not found for document {doc_id}"
        )
    return version.id


def _node_to_out(node: Node, db: Session) -> NodeOut:
    """Recursively convert a Node model to NodeOut schema, including children."""
    children = db.query(Node).filter(Node.parent_id == node.id).order_by(Node.path).all()
    return NodeOut(
        id=node.id,
        version_id=node.version_id,
        heading=node.heading,
        level=node.level,
        body_text=node.body_text,
        content_hash=node.content_hash,
        path=node.path,
        parent_id=node.parent_id,
        children=[_node_to_out(child, db) for child in children],
    )


@router.get("/sections", response_model=List[NodeOut])
def list_sections(
    version: Optional[int] = None,
    doc_id: int = DEFAULT_DOCUMENT_ID,
    db: Session = Depends(get_db),
):
    """
    List all top‑level (level=1) sections for the given version.
    Returns each section with its full subtree of children.
    """
    version_id = _get_version_id(doc_id, version, db)
    top_nodes = (
        db.query(Node)
        .filter(Node.version_id == version_id, Node.level == 1)
        .order_by(Node.path)
        .all()
    )
    return [_node_to_out(node, db) for node in top_nodes]


@router.get("/nodes/{node_id}", response_model=NodeOut)
def get_node(
    node_id: int,
    db: Session = Depends(get_db),
):
    """
    Get a specific node by its ID, including its full subtree,
    body text, and content hash.
    """
    node = get_node_by_id(node_id, db)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return _node_to_out(node, db)


@router.get("/search", response_model=List[NodeOut])
def search_nodes(
    q: str = Query(..., description="Search term (case‑insensitive)"),
    version: Optional[int] = None,
    doc_id: int = DEFAULT_DOCUMENT_ID,
    db: Session = Depends(get_db),
):
    """
    Search across node headings and body text for the given version.
    Returns matching nodes with their subtrees.
    """
    # Reject empty search strings
    if not q or not q.strip():
        return []

    version_id = _get_version_id(doc_id, version, db)

    # Case‑insensitive search using SQLAlchemy func.lower()
    search_term = q.lower().strip()
    nodes = (
        db.query(Node)
        .filter(
            Node.version_id == version_id,
            or_(
                func.lower(Node.heading).contains(search_term),
                func.lower(Node.body_text).contains(search_term),
            )
        )
        .order_by(Node.path)
        .all()
    )
    return [_node_to_out(node, db) for node in nodes]


@router.get("/nodes/{node_id}/diff", response_model=dict)
def diff_node(
    node_id: int,
    version_a: int = Query(..., description="First version number"),
    version_b: int = Query(..., description="Second version number"),
    doc_id: int = DEFAULT_DOCUMENT_ID,
    db: Session = Depends(get_db),
):
    """
    Compare a node (by its ID) across two versions of the document.
    Returns a diff summary including status (UNCHANGED/MODIFIED/ADDED/REMOVED),
    hashes, and text excerpts.
    """
    node = get_node_by_id(node_id, db)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")

    # Ensure both versions exist
    va = get_version_by_number(doc_id, version_a, db)
    vb = get_version_by_number(doc_id, version_b, db)
    if not va or not vb:
        raise HTTPException(
            status_code=404,
            detail="One or both versions not found"
        )

    # Use the node's path to compare across versions
    path = node.path
    diff_result = diff_node_across_versions(doc_id, path, version_a, version_b, db)
    return diff_result