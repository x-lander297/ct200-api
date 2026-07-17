```markdown
# CT-200 Document API

Parses CardioTrack CT‑200 manual PDFs into a versioned tree, with browse, selection, LLM test‑case generation, and staleness detection.

## Tech Stack

- FastAPI, SQLAlchemy, SQLite (tree, versions, selections)
- MongoDB (LLM generation cache)
- PyMuPDF + Tesseract (PDF parsing with defensive OCR)
- Groq (llama‑3.1‑8b‑instant)
- pytest

---

## Setup

```bash
git clone <repo>
cd ct200-api
python -m venv venv
source venv/bin/activate      # or venv\Scripts\activate
pip install -r requirements.txt
```

Create `.env`:

```env
SQLITE_URL=sqlite:///./ct200.db
MONGO_URI=mongodb://localhost:27017/
MONGO_DB=ct200
GROQ_API_KEY=gsk_...
GROQ_MODEL=llama-3.1-8b-instant
CORS_ALLOWED_ORIGINS=*
```

Place PDFs in `data/`:

- `data/ct200_manual_v1.pdf`
- `data/ct200_manual_v2.pdf`

---

## Run

```bash
uvicorn app.main:app --reload
```

API docs: http://localhost:8000/docs

---

## Ingest Manuals

No HTTP endpoint – run once via script `scripts/ingest.py`:

```python
from app.database import SessionLocal
from app.versioning import create_document, ingest_version

db = SessionLocal()
doc = create_document("CT-200 Manual", db)
ingest_version("data/ct200_manual_v1.pdf", doc.id, 1, db)
ingest_version("data/ct200_manual_v2.pdf", doc.id, 2, db)
db.close()
```

This creates versions 1 and 2. Re‑run with a higher version number for new revisions.

---

## Test

```bash
pytest tests/ -v
```

---

## API Summary

| Endpoint | Description |
|----------|-------------|
| `GET /browse/sections?version=1` | List top‑level sections (default latest) |
| `GET /browse/nodes/{id}` | Get node with children, text, hash |
| `GET /browse/search?q=term` | Search headings/body |
| `GET /browse/nodes/{id}/diff?version_a=1&version_b=2` | Diff node between versions |
| `POST /selections` | Create named selection (`{name, nodes: [{node_id, version_id}]}`) |
| `GET /selections` | List selections |
| `GET /selections/{id}` | Get selection |
| `POST /generations` | Generate test cases (`{selection_id, force}`) |
| `GET /generations/{id}` | Get generation (no staleness) |
| `GET /retrieval/selection/{id}` | Get generation with staleness flags |
| `GET /retrieval/node/{id}` | All generations containing node, with staleness |

---

## Decision Log (Required)

1. **Most likely silent failure:** Path‑based version matching. If future renumbering changes paths, the same logical node appears as new. Mitigation: compare total node count / parent structure, or use fuzzy title matching.

2. **Simplicity over correctness:** Tables are folded into body text instead of structured rows. In production this would be inadequate for strict regulatory traceability.

3. **Unhandled input:** A PDF with no text layer and no Tesseract installed. System raises an error and rolls back the transaction, logging the failure – fails safe.

---

## Environment Variables

| Var | Default |
|-----|---------|
| `SQLITE_URL` | `sqlite:///./ct200.db` |
| `MONGO_URI` | `mongodb://localhost:27017/` |
| `MONGO_DB` | `ct200` |
| `GROQ_API_KEY` | (required) |
| `GROQ_MODEL` | `llama-3.1-8b-instant` |
| `CORS_ALLOWED_ORIGINS` | `*` |

---

## Design Notes

- Heading detection uses font size + bold + numeric prefix to separate table headers.
- Content hash = SHA‑256(`heading` + `\n` + `body_text`).
- Generation cache is invalidated if stored node hashes differ from current request snapshots.
- LLM retries up to 3 times with corrective prompts on malformed JSON.

---

**Assignment**: Tri9T AI Internship – complete code with incremental Git history.
```