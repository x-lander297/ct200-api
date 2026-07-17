"""
Selection API routes.

Implements:
- POST /selections: create a new named selection from node+version pairs
- GET /selections: list all selections
- GET /selections/{selection_id}: retrieve a specific selection with its nodes
"""

from typing import List, Set, Tuple
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Selection, SelectionNode, Node
from app.schemas import SelectionIn, SelectionOut, SelectionNodeOut

router = APIRouter(prefix="/selections", tags=["selections"])


@router.post("/", response_model=SelectionOut, status_code=status.HTTP_201_CREATED)
def create_selection(
    payload: SelectionIn,
    db: Session = Depends(get_db),
):
    """
    Create a new named selection.
    Each node reference must include a valid node_id and version_id.
    The system stores a snapshot of the node's text and hash at creation time.
    """
    # Reject empty selections
    if not payload.nodes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Selection must contain at least one node"
        )

    # Validate and deduplicate node+version pairs
    seen: Set[Tuple[int, int]] = set()
    validated_nodes = []
    for item in payload.nodes:
        key = (item.node_id, item.version_id)
        if key in seen:
            continue  # deduplicate silently
        seen.add(key)
        node = db.query(Node).filter(
            Node.id == item.node_id,
            Node.version_id == item.version_id
        ).first()
        if not node:
            raise HTTPException(
                status_code=404,
                detail=f"Node {item.node_id} version {item.version_id} not found"
            )
        validated_nodes.append((item, node))

    try:
        # Create the selection record
        selection = Selection(name=payload.name)
        db.add(selection)
        db.flush()  # get selection.id

        # Create selection nodes with snapshots from the validated nodes
        for item, node in validated_nodes:
            selection_node = SelectionNode(
                selection_id=selection.id,
                node_id=node.id,
                version_id=node.version_id,
                text_snapshot=node.body_text,
                hash_snapshot=node.content_hash,
            )
            db.add(selection_node)

        db.commit()
        db.refresh(selection)

        return _selection_to_out(selection, db)

    except Exception:
        db.rollback()
        raise


@router.get("/", response_model=List[SelectionOut])
def list_selections(
    db: Session = Depends(get_db),
):
    """List all selections, each with their node snapshots."""
    selections = db.query(Selection).order_by(Selection.created_at.desc()).all()
    return [_selection_to_out(sel, db) for sel in selections]


@router.get("/{selection_id}", response_model=SelectionOut)
def get_selection(
    selection_id: int,
    db: Session = Depends(get_db),
):
    """Retrieve a specific selection by ID."""
    selection = db.query(Selection).filter(Selection.id == selection_id).first()
    if not selection:
        raise HTTPException(status_code=404, detail="Selection not found")
    return _selection_to_out(selection, db)


def _selection_to_out(selection: Selection, db: Session) -> SelectionOut:
    """Convert a Selection model to SelectionOut schema."""
    # Load selection nodes, ordered by ID for deterministic output
    selection_nodes = db.query(SelectionNode).filter(
        SelectionNode.selection_id == selection.id
    ).order_by(SelectionNode.id).all()

    node_outs = [
        SelectionNodeOut(
            node_id=sn.node_id,
            version_id=sn.version_id,
            text_snapshot=sn.text_snapshot,
            hash_snapshot=sn.hash_snapshot,
        )
        for sn in selection_nodes
    ]
    return SelectionOut(
        id=selection.id,
        name=selection.name,
        created_at=selection.created_at,
        nodes=node_outs,
    )