"""
LLM-powered test case generation for CT-200 manual.

Design decisions (see approach doc for full justification):

- Provider: Groq (free tier).  Model and API key read from environment.
  GROQ_API_KEY, GROQ_MODEL (default: llama-3.1-8b-instant).

- Prompt design: structured JSON output is requested in the system prompt.
  The model is asked to return a JSON array of test case objects.  We do NOT
  use `response_format` because it forces a top-level object; instead we
  accept a direct array and handle malformed responses with retries.

- Retry strategy: up to 3 attempts.  On failure (non-JSON, missing fields,
  or malformed structure), the failing response is fed back into a
  corrective prompt.  The actual number of attempts used is stored for
  auditing.

- Cache validation: stored generations are keyed by selection_id, but on
  retrieval we also compare the stored node snapshots (node_id, version_id,
  hash) against the current request's snapshots.  If they match, the cache
  is returned; otherwise, a fresh generation is performed.

- Storage: MongoDB (local or Atlas) is used to store generations, linked to
  the selection ID and a snapshot of the node versions.  This allows
  staleness detection later.

- Staleness: when retrieving a generation, we compare the stored node hashes
  against the current hashes of the same node+version.  If any hash differs,
  the generation is flagged as stale.
"""

import json
import os
import logging
import re
from typing import List, Dict, Optional, Any
from datetime import datetime, timezone
import pymongo
from groq import Groq
from sqlalchemy.orm import Session

from app.versioning import get_node_by_id

# Configure logging
logger = logging.getLogger(__name__)

# Environment variables
MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017/")
MONGO_DB = os.getenv("MONGO_DB", "ct200")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")
PROMPT_VERSION = "1.0"  # for tracking prompt changes

# MongoDB connection with timeout
try:
    mongo_client = pymongo.MongoClient(
        MONGO_URI,
        serverSelectionTimeoutMS=5000  # 5 seconds timeout
    )
    # Force a connection test
    mongo_client.admin.command('ping')
    mongo_db = mongo_client[MONGO_DB]
    generations_collection = mongo_db["generations"]
    generations_collection.create_index("selection_id", unique=False)
except Exception as e:
    logger.warning(f"Could not connect to MongoDB: {e}. Generation storage will fail.")
    mongo_db = None
    generations_collection = None

# Groq client
if not GROQ_API_KEY:
    logger.warning("GROQ_API_KEY not set; LLM calls will fail.")
try:
    groq_client = Groq(api_key=GROQ_API_KEY)
except Exception as e:
    logger.error(f"Failed to initialize Groq client: {e}")
    groq_client = None

# Prompt templates
SYSTEM_PROMPT = (
    "You are a quality assurance engineer for a medical device. "
    "Your task is to generate test case ideas from sections of a device manual.\n\n"
    "For the provided document text, generate 3 to 5 test cases. "
    "Each test case must be a JSON object with the following fields:\n"
    '- "id": a unique string identifier (e.g., "TC-001")\n'
    '- "title": a short descriptive title\n'
    '- "steps": an array of strings, each describing a step\n'
    '- "expected_result": a string describing the expected outcome\n\n'
    "Return ONLY a JSON array of these objects. Do not include any additional text or explanation. "
    "If the document text does not contain enough information to generate meaningful test cases, "
    "return an empty array ([])."
)

def _make_user_prompt(nodes_text: str) -> str:
    return f"Document text from selected sections:\n\n{nodes_text}\n\nGenerate test cases."

def _strip_markdown_fences(text: str) -> str:
    """Remove ```json ... ``` or ``` ... ``` blocks if present."""
    # Look for code fences with optional language specifier
    pattern = r"```(?:json)?\s*(.*?)```"
    matches = re.findall(pattern, text, re.DOTALL)
    if matches:
        # Return the content of the first fence (usually the whole thing)
        return matches[0].strip()
    return text

def _validate_test_cases(data: Any) -> List[Dict]:
    """
    Validate that data is a list of test case dicts with required fields.
    Raises ValueError on invalid structure.
    """
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array")
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Each item must be a dictionary")
        if "id" not in item or not isinstance(item["id"], str):
            raise ValueError("Missing or invalid 'id' (string)")
        if "title" not in item or not isinstance(item["title"], str):
            raise ValueError("Missing or invalid 'title' (string)")
        if "steps" not in item or not isinstance(item["steps"], list):
            raise ValueError("Missing or invalid 'steps' (array)")
        for step in item["steps"]:
            if not isinstance(step, str):
                raise ValueError("Each step must be a string")
        if "expected_result" not in item or not isinstance(item["expected_result"], str):
            raise ValueError("Missing or invalid 'expected_result' (string)")
    return data

def _call_llm_with_retry(prompt: str, max_retries: int = 3) -> tuple[List[Dict], int]:
    """
    Call Groq LLM with retries and validation.
    Returns (test_cases, attempts_used).
    """
    if not groq_client:
        raise RuntimeError("Groq client not initialized")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    for attempt in range(1, max_retries + 1):
        try:
            response = groq_client.chat.completions.create(
                model=GROQ_MODEL,
                messages=messages,
                temperature=0.3,
                max_tokens=2048,
            )
            content = response.choices[0].message.content
            # Strip markdown fences
            clean_content = _strip_markdown_fences(content)
            # Parse JSON
            data = json.loads(clean_content)
            # Ensure it's an array; if it's a single object, wrap it
            if isinstance(data, dict):
                # Could be {"test_cases": [...]} or a single test case
                if "test_cases" in data and isinstance(data["test_cases"], list):
                    data = data["test_cases"]
                elif "id" in data:
                    data = [data]
                else:
                    raise ValueError("Response is a dict but not a test case object or wrapper")
            # Now validate
            validated = _validate_test_cases(data)
            return validated, attempt
        except Exception as e:
            logger.warning(f"LLM attempt {attempt} failed: {e}")
            if attempt == max_retries:
                raise RuntimeError(f"Failed to generate valid test cases after {max_retries} attempts") from e
            # Append corrective instruction
            corrective = (
                f"The previous response was invalid: {e}. "
                "Please respond with a valid JSON array of test case objects. "
                "Do not include any extra text, and do not wrap the array in an object."
            )
            messages.append({"role": "assistant", "content": content if attempt > 1 else ""})
            messages.append({"role": "user", "content": corrective})
    # Should never reach here
    raise RuntimeError("Max retries exceeded")

def reconstruct_selection_text(node_version_pairs: List[Dict], db: Session) -> str:
    """
    Given a list of dicts with node_id and version_id, retrieve the nodes
    and concatenate their heading and body text in order.
    """
    texts = []
    for pair in node_version_pairs:
        node = get_node_by_id(pair["node_id"], db)
        if not node:
            continue
        if node.version_id != pair["version_id"]:
            logger.warning(f"Node {pair['node_id']} version mismatch")
        heading = node.heading
        body = node.body_text
        if heading:
            texts.append(f"{heading}\n{body}")
        else:
            texts.append(body)
    return "\n\n".join(texts)

def _build_snapshots(node_version_pairs: List[Dict], db: Session) -> List[Dict]:
    """Retrieve current node data and return a list of snapshot dicts."""
    snapshots = []
    for pair in node_version_pairs:
        node = get_node_by_id(pair["node_id"], db)
        if node:
            snapshots.append({
                "node_id": node.id,
                "version_id": node.version_id,
                "hash": node.content_hash,
                "text": node.body_text
            })
        else:
            snapshots.append({
                "node_id": pair["node_id"],
                "version_id": pair["version_id"],
                "hash": None,
                "text": None
            })
    return snapshots

def _snapshots_match(stored: List[Dict], current: List[Dict]) -> bool:
    """
    Compare two snapshot lists for equality (ignoring 'text' field).
    Order matters and is assumed to be consistent.
    """
    if len(stored) != len(current):
        return False
    for s, c in zip(stored, current):
        if s.get("node_id") != c.get("node_id"):
            return False
        if s.get("version_id") != c.get("version_id"):
            return False
        if s.get("hash") != c.get("hash"):
            return False
    return True

def generate_test_cases(
    selection_id: int,
    node_version_pairs: List[Dict],
    db: Session,
    force: bool = False
) -> Dict:
    """
    Generate test cases for a selection.  If a cached generation exists and
    its snapshot matches the current request, return it (unless force=True).
    Otherwise, call LLM, store, and return.
    """
    if generations_collection is None:
        raise RuntimeError("MongoDB not available; cannot store generations")

    # Build current snapshots
    current_snapshots = _build_snapshots(node_version_pairs, db)

    # Check cache
    if not force:
        cached = generations_collection.find_one({"selection_id": selection_id})
        if cached:
            stored_snapshots = cached.get("node_snapshots", [])
            if _snapshots_match(stored_snapshots, current_snapshots):
                return {
                    "test_cases": cached["test_cases"],
                    "generated_at": cached["generated_at"],
                    "node_versions": stored_snapshots,
                    "status": cached.get("status", "success"),
                    "cached": True
                }

    # Not cached or force: generate
    text = reconstruct_selection_text(node_version_pairs, db)
    if not text.strip():
        raise ValueError("No text content found for the selected nodes")

    prompt = _make_user_prompt(text)

    try:
        test_cases, attempts_used = _call_llm_with_retry(prompt, max_retries=3)
        status = "success"
    except Exception as e:
        logger.error(f"LLM generation failed: {e}")
        test_cases = []
        status = "failed"
        attempts_used = 3  # We attempted 3 times before failing

    now = datetime.now(timezone.utc)  # store native datetime

    doc = {
        "selection_id": selection_id,
        "node_snapshots": current_snapshots,
        "test_cases": test_cases,
        "generated_at": now,
        "status": status,
        "retries_used": attempts_used,
        "model": GROQ_MODEL,
        "prompt_version": PROMPT_VERSION,
    }

    # Store/update
    try:
        generations_collection.update_one(
            {"selection_id": selection_id},
            {"$set": doc},
            upsert=True
        )
    except Exception as e:
        logger.error(f"Failed to store generation in MongoDB: {e}")
        # Continue anyway; we can still return the result

    return {
        "test_cases": test_cases,
        "generated_at": now,
        "node_versions": current_snapshots,
        "status": status,
        "cached": False
    }

def get_generation(selection_id: int) -> Optional[Dict]:
    """Retrieve a generation from the store by selection_id."""
    if generations_collection is None:
        return None
    doc = generations_collection.find_one({"selection_id": selection_id})
    if doc:
        # Convert datetime to ISO string for API response if needed, but return as-is
        # The caller may need to serialize, but we'll keep it native.
        return {
            "selection_id": doc["selection_id"],
            "node_snapshots": doc["node_snapshots"],
            "test_cases": doc["test_cases"],
            "generated_at": doc["generated_at"],
            "status": doc.get("status", "success")
        }
    return None

def check_staleness(generation_doc: Dict, db: Session) -> List[Dict]:
    """
    Given a generation document (from MongoDB), compare stored node hashes
    with current hashes for each node+version.  Return a list of staleness
    entries: node_id, version_id, stale, reason.
    """
    staleness_entries = []
    for snapshot in generation_doc.get("node_snapshots", []):
        node_id = snapshot["node_id"]
        version_id = snapshot["version_id"]
        stored_hash = snapshot["hash"]
        node = get_node_by_id(node_id, db)
        if not node:
            staleness_entries.append({
                "node_id": node_id,
                "version_id": version_id,
                "stale": True,
                "reason": "Node no longer exists"
            })
            continue
        current_hash = node.content_hash
        if current_hash != stored_hash:
            staleness_entries.append({
                "node_id": node_id,
                "version_id": version_id,
                "stale": True,
                "reason": "Content hash changed"
            })
        else:
            staleness_entries.append({
                "node_id": node_id,
                "version_id": version_id,
                "stale": False,
                "reason": None
            })
    return staleness_entries