"""
Unit tests for the CT-200 PDF parser.
"""

import pytest
from pathlib import Path
from app.parser import parse_pdf, normalize_text, compute_content_hash


DATA_DIR = Path(__file__).parent.parent / "data"
V1_PATH = DATA_DIR / "ct200_manual_v1.pdf"
V2_PATH = DATA_DIR / "ct200_manual_v2.pdf"


@pytest.fixture(scope="module")
def parsed_v1():
    if not V1_PATH.exists():
        pytest.skip(f"V1 PDF not found at {V1_PATH}")
    return parse_pdf(str(V1_PATH))


@pytest.fixture(scope="module")
def parsed_v2():
    if not V2_PATH.exists():
        pytest.skip(f"V2 PDF not found at {V2_PATH}")
    return parse_pdf(str(V2_PATH))


def test_heading_levels(parsed_v1):
    overview = next((n for n in parsed_v1 if n.heading == "Device Overview"), None)
    assert overview is not None
    assert overview.level == 1

    intended = next((n for n in parsed_v1 if n.heading == "Intended Use"), None)
    assert intended is not None
    assert intended.level == 2

    battery = next((n for n in parsed_v1 if n.heading == "Battery Life Under Typical Use"), None)
    assert battery is not None
    assert battery.level == 3


def test_table_headers_not_headings(parsed_v1):
    headings = {n.heading for n in parsed_v1}
    assert "Parameter" not in headings
    assert "Value" not in headings
    assert "Code" not in headings
    assert "Meaning" not in headings
    assert "Device Behavior" not in headings


def test_duplicate_heading_text(parsed_v1):
    error_code_nodes = [n for n in parsed_v1 if n.heading == "Error Codes"]
    assert len(error_code_nodes) == 2
    paths = {n.path for n in error_code_nodes}
    assert len(paths) == 2

    node_map = {n.temp_id: n for n in parsed_v1}
    for node in error_code_nodes:
        parent = node_map.get(node.parent_temp_id)
        assert parent is not None
        if node.path.startswith("4"):
            assert parent.heading == "Alarms and Safety Behavior"
        elif node.path.startswith("7"):
            assert parent.heading == "Troubleshooting"
        else:
            pytest.fail(f"Unexpected path: {node.path}")


def test_parent_child_relationships(parsed_v1):
    temp_ids = {n.temp_id for n in parsed_v1}
    node_map = {n.temp_id: n for n in parsed_v1}
    for node in parsed_v1:
        if node.parent_temp_id is None:
            assert node.level == 1
        else:
            assert node.parent_temp_id in temp_ids
            parent = node_map[node.parent_temp_id]
            assert parent.level == node.level - 1


def test_body_text_accumulation(parsed_v1):
    overview = next((n for n in parsed_v1 if n.heading == "Device Overview"), None)
    assert overview is not None
    body = overview.body_text.replace('\n', ' ')
    assert "oscillometric" in body.lower()
    assert "systolic" in body.lower()
    assert "200 readings" in body


def test_table_extraction(parsed_v1):
    general_spec = next((n for n in parsed_v1 if n.heading == "General Specifications"), None)
    assert general_spec is not None
    # Check that at least one row of the table is present
    assert "Pressure range" in general_spec.body_text
    assert "0–299 mmHg" in general_spec.body_text


def test_normalize_text_ligatures_and_hyphens():
    # Ligature U+FB01 -> "fi"
    text = "Speciﬁcation"
    norm = normalize_text(text)
    assert norm == "Specification"

    # Non‑breaking hyphen U+2011 -> ASCII hyphen
    text = "Non\u2011breaking"
    norm = normalize_text(text)
    assert norm == "Non-breaking"

    # Also handle U+2010 (hyphen) -> ASCII hyphen
    text = "Non\u2010breaking"
    norm = normalize_text(text)
    assert norm == "Non-breaking"


def test_content_hash_stability(parsed_v1):
    for node in parsed_v1:
        recomputed = compute_content_hash(node.heading + "\n" + node.body_text)
        assert node.content_hash == recomputed


def test_version_2_differences(parsed_v1, parsed_v2):
    bat_v1 = next((n for n in parsed_v1 if n.heading == "Battery Life Under Typical Use"), None)
    assert bat_v1 is not None
    assert "300 measurement cycles" in bat_v1.body_text
    assert "15%" in bat_v1.body_text

    bat_v2 = next((n for n in parsed_v2 if n.heading == "Battery Life Under Typical Use"), None)
    assert bat_v2 is not None
    assert "250 measurement cycles" in bat_v2.body_text
    assert "10%" in bat_v2.body_text

    error_codes_v2 = [n for n in parsed_v2 if n.heading == "Error Codes"]
    e6_present = any("E6" in n.body_text for n in error_codes_v2)
    assert e6_present, "E6 should appear in v2 Error Codes"


def test_empty_body_text(parsed_v1):
    for node in parsed_v1:
        assert node.body_text is not None


def test_whitespace_normalization(parsed_v1):
    for node in parsed_v1:
        if node.body_text:
            assert not node.body_text.startswith("\n")
            assert not node.body_text.endswith("\n")
            assert node.body_text == node.body_text.strip()


def test_node_count_sanity(parsed_v1, parsed_v2):
    assert len(parsed_v1) > 10
    assert len(parsed_v1) < 100
    assert len(parsed_v2) > 10
    assert len(parsed_v2) < 100