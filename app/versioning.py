"""
Versioning logic for CT-200 manual.

Design decisions (see approach doc for full justification):

- Nodes are stored per version; there is no logical_id column.  Instead,
  matching across versions is done at query time using the node's `path`
  (e.g. "1/1.1/1.1.1").  This is a deliberate choice: it keeps the data
  model simple and relies on the fact that section numbering is stable
  across the two provided manuals.  If a future version reorganises
  headings completely, path‑based matching will fail, and that failure mode
  is explicitly handled (diff will show all nodes as changed/removed).

- Content hash is computed as SHA‑256 of heading + "\n" + body_text.
  This is used for staleness detection: if two nodes with the same path
  have different hashes, the node is considered changed.

- When ingesting a new version, no attempt is made to link nodes to
  previous versions at storage time; every version gets its own set of
  Node records.  This makes the system robust against partial re‑ingests
  and allows full historical reconstruction.

- The parser's `ParsedNode` objects have temporary IDs and parent_temp_id.
  These are mapped to actual DB IDs after insertion, using a two‑pass
  insert / update strategy.
"""

from typing import List, Dict, Optional
from sqlalchemy.orm import Session

from app.models import Document, DocumentVersion, Node
from app.parser import parse_pdf, ParsedNode


def create_document(name: str, db: Session) -> Document:
    """Create a new document entry.  If a document with the same name
    already exists, it is returned (idempotent)."""
    existing = db.query(Document).filter(Document.name == name).first()
    if existing:
        return existing
    doc = Document(name=name)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def ingest_version(
    file_path: str,
    document_id: int,
    version_number: int,
    db: Session
) -> int:
    """
    Parse the PDF at `file_path`, build a tree of nodes, and store them
    as a new version of the given document.

    Returns the id of the newly created DocumentVersion.

    Raises ValueError if a version with this number already exists for
    the document, or if the PDF cannot be parsed.
    """
    try:
        # Ensure document exists
        doc = db.query(Document).filter(Document.id == document_id).first()
        if not doc:
            raise ValueError(f"Document with id {document_id} not found")

        # Check version uniqueness
        existing_version = get_version_by_number(document_id, version_number, db)
        if existing_version:
            raise ValueError(
                f"Version {version_number} already exists for document {document_id}"
            )

        # Parse the PDF into a list of ParsedNode objects
        parsed_nodes = parse_pdf(file_path)
        if not parsed_nodes:
            raise ValueError("No nodes extracted from PDF; check parser logic")

        # Create the version record
        version = DocumentVersion(
            document_id=document_id,
            version_number=version_number
        )
        db.add(version)
        db.flush()  # get version.id without committing

        # ----- Step 1: Insert all nodes without parent_id -----
        # We'll store a mapping from temp_id to actual Node instance (or id)
        temp_to_node: Dict[int, Node] = {}

        for pnode in parsed_nodes:
            node = Node(
                version_id=version.id,
                heading=pnode.heading,
                level=pnode.level,
                body_text=pnode.body_text,
                content_hash=pnode.content_hash,
                path=pnode.path,
                parent_id=None,  # will be updated in step 2
            )
            db.add(node)
            # We'll flush once after the loop
            temp_to_node[pnode.temp_id] = node

        # Flush to get all node IDs so we can set parent_id
        db.flush()

        # ----- Step 2: Update parent_id using temp_to_node -----
        for pnode in parsed_nodes:
            if pnode.parent_temp_id is not None:
                parent_node = temp_to_node.get(pnode.parent_temp_id)
                if parent_node is None:
                    # This should not happen if parser produces consistent temp IDs
                    raise RuntimeError(
                        f"Parent temp_id {pnode.parent_temp_id} not found for node {pnode.temp_id}"
                    )
                child_node = temp_to_node[pnode.temp_id]
                child_node.parent_id = parent_node.id

        db.commit()
        db.refresh(version)
        return version.id

    except Exception:
        db.rollback()
        raise


def get_latest_version(document_id: int, db: Session) -> Optional[DocumentVersion]:
    """Return the most recent version (by version_number) for a document."""
    return db.query(DocumentVersion).filter(
        DocumentVersion.document_id == document_id
    ).order_by(DocumentVersion.version_number.desc()).first()


def get_node_by_id(node_id: int, db: Session) -> Optional[Node]:
    return db.query(Node).filter(Node.id == node_id).first()


def get_nodes_by_version(version_id: int, db: Session) -> List[Node]:
    return db.query(Node).filter(
        Node.version_id == version_id
    ).order_by(Node.id).all()


def get_node_by_path_and_version(path: str, version_id: int, db: Session) -> Optional[Node]:
    return db.query(Node).filter(
        Node.path == path,
        Node.version_id == version_id
    ).first()


def get_latest_node_by_path(document_id: int, path: str, db: Session) -> Optional[Node]:
    """Get the node with the given path from the latest version of the document."""
    latest = get_latest_version(document_id, db)
    if not latest:
        return None
    return get_node_by_path_and_version(path, latest.id, db)


def get_version_by_number(document_id: int, version_number: int, db: Session) -> Optional[DocumentVersion]:
    return db.query(DocumentVersion).filter(
        DocumentVersion.document_id == document_id,
        DocumentVersion.version_number == version_number
    ).first()


def diff_node_across_versions(
    document_id: int,
    path: str,
    version_a: int,
    version_b: int,
    db: Session
) -> Dict:
    """
    Compare a specific node (by path) between two version numbers.
    Returns a dict with:
        - 'changed': bool
        - 'status': 'UNCHANGED' | 'MODIFIED' | 'ADDED' | 'REMOVED'
        - 'heading': str or None
        - 'hash_a': str or None
        - 'hash_b': str or None
        - 'text_a': str or None
        - 'text_b': str or None
    If one of the versions does not contain the path, the corresponding
    fields are None.
    """
    va = get_version_by_number(document_id, version_a, db)
    vb = get_version_by_number(document_id, version_b, db)
    if not va or not vb:
        raise ValueError("One or both versions not found")

    node_a = get_node_by_path_and_version(path, va.id, db)
    node_b = get_node_by_path_and_version(path, vb.id, db)

    status = "UNCHANGED"
    changed = False
    hash_a = node_a.content_hash if node_a else None
    hash_b = node_b.content_hash if node_b else None
    heading = None

    if node_a and node_b:
        heading = node_a.heading
        if hash_a != hash_b:
            status = "MODIFIED"
            changed = True
    elif node_a and not node_b:
        heading = node_a.heading
        status = "REMOVED"
        changed = True
    elif node_b and not node_a:
        heading = node_b.heading
        status = "ADDED"
        changed = True
    # else neither exists (should not happen if path came from union)

    return {
        "path": path,
        "heading": heading,
        "status": status,
        "changed": changed,
        "hash_a": hash_a,
        "hash_b": hash_b,
        "text_a": node_a.body_text if node_a else None,
        "text_b": node_b.body_text if node_b else None,
    }


def diff_all_nodes_between_versions(
    document_id: int,
    version_a: int,
    version_b: int,
    db: Session
) -> List[Dict]:
    """
    Return a list of diff entries for every path that appears in either version.
    Each entry has:
        - 'path'
        - 'heading'
        - 'status': 'UNCHANGED' | 'MODIFIED' | 'ADDED' | 'REMOVED'
        - 'changed': bool
        - 'hash_a', 'hash_b', 'text_a', 'text_b'
    """
    va = get_version_by_number(document_id, version_a, db)
    vb = get_version_by_number(document_id, version_b, db)
    if not va or not vb:
        raise ValueError("One or both versions not found")

    nodes_a = {n.path: n for n in get_nodes_by_version(va.id, db)}
    nodes_b = {n.path: n for n in get_nodes_by_version(vb.id, db)}
    all_paths = set(nodes_a.keys()) | set(nodes_b.keys())

    result = []
    for path in sorted(all_paths):
        na = nodes_a.get(path)
        nb = nodes_b.get(path)
        changed = False
        status = "UNCHANGED"
        heading = None

        if na and nb:
            heading = na.heading
            if na.content_hash != nb.content_hash:
                status = "MODIFIED"
                changed = True
        elif na and not nb:
            heading = na.heading
            status = "REMOVED"
            changed = True
        elif nb and not na:
            heading = nb.heading
            status = "ADDED"
            changed = True
        # else both None (impossible)

        result.append({
            "path": path,
            "heading": heading,
            "status": status,
            "changed": changed,
            "hash_a": na.content_hash if na else None,
            "hash_b": nb.content_hash if nb else None,
            "text_a": na.body_text if na else None,
            "text_b": nb.body_text if nb else None,
        })
    return result