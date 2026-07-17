"""
CT-200 manual parser.

Design decisions (see approach doc for full justification):

- Text-layer extraction via PyMuPDF is primary. Both provided manuals are
  100% text-layer (0 raster images on any page in either PDF) -- OCR is a
  defensive fallback for pages/regions that lack a text layer, but on this
  specific input it is dead code that never actually fires. That's stated
  explicitly rather than left to be discovered.

- Heading levels come from font metadata, NOT from how many dot-segments
  are in the section number. Confirmed in both manuals: "2.1.1.1 Battery
  Life..." renders at the same size (11.0, Bold) as ordinary level-3
  headings like "3.2 Cuff Inflation Sequence" -- there is no visual level 4.
  Trusting the numbering string as depth would invent a level that doesn't
  exist in the document's actual typography.

- "Bold + size 11.0" alone is NOT sufficient to detect level-3 headings --
  table header cells (e.g. "Parameter" / "Value", "Code" / "Meaning" /
  "Device Behavior") use the identical font/size. A heading additionally
  requires a leading numeric pattern ("N", "N.N", "N.N.N..."). Anything
  bold/11.0 without that prefix is treated as body/table content, never a
  heading node.

- Tables are extracted separately (PyMuPDF find_tables) and folded into the
  body_text of the nearest enclosing heading as a serialized block, rather
  than becoming their own nodes. find_tables() over-detects on this
  document (spurious sub-cell "tables" from the vector-drawn cell borders),
  so results are filtered down to maximal (non-nested) bounding boxes only.
  This is a deliberate simplicity-over-completeness call: parsing tables
  into per-row child nodes was judged not worth the time budget, and is
  named as such in the decision log.

- Ligature codepoints (U+FB01 "fi", U+FB02 "fl") appear in this document's
  embedded font ("Specifications" -> "Speciﬁcations") and will silently
  break substring search unless normalized. NFKC normalization is applied
  to all extracted text before it's stored.

- U+2011 (non-breaking hyphen) appears throughout the body text and falls
  back to a different embedded font (NotoSerif-Regular) than the
  surrounding NimbusSans text purely because NimbusSans has no glyph for
  it. NFKC does not decompose U+2011 to a plain "-", so it's remapped
  explicitly. This confirms (and narrows) the "Noto Serif = skip, not a
  heading" rule from the original font inventory: 100% of NotoSerif spans
  in this document are this one character, so filtering by font name alone
  happens to be safe here, but the codepoint check is the more principled
  and portable rule and is what's actually used below.

- Headings are NOT guaranteed to appear in physical order: "3.4 Auto
  Shutoff" appears on the page *before* "3.3 Result Display and
  Classification" in both v1 and v2. This parser preserves physical
  (reading) order for siblings rather than sorting by parsed section
  number -- silently re-sorting would hide a real authoring anomaly in the
  source document instead of surfacing it. Consumers get the section
  number as a separate field if they want to sort or flag mismatches.
"""

import re
import unicodedata
import hashlib
from dataclasses import dataclass, field
from typing import Optional

import fitz  # PyMuPDF

try:
    import pytesseract
    from PIL import Image
    import io
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False


TITLE_SIZE = 22.0            # document title -- always skipped
LEVEL1_SIZE = 16.5           # "1. Device Overview"
LEVEL2_SIZE = 12.9           # "1.1 Intended Use"
LEVEL3_SIZE = 11.0           # "3.2 Cuff Inflation Sequence" -- same size as
                            # body text and table headers; needs the
                            # numeric-prefix check below to disambiguate

HEADING_NUMBER_RE = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+(.+)$")
# Page is considered to have no usable text layer if it has fewer than this
# many non-whitespace characters. Chosen well below the ~800-1600 char
# range seen on every real page of both manuals, so it won't misfire on a
# short-but-real page.
MIN_TEXT_LAYER_CHARS = 20

# Minimum fraction of an image's area that must be free of any overlapping
# text span before that region is treated as "needs OCR" (e.g. a diagram
# with a baked-in caption). Not exercised on the provided manuals (no
# images present), but kept explicit rather than a magic 0/1 threshold.
IMAGE_TEXT_OVERLAP_THRESHOLD = 0.1


@dataclass
class ParsedNode:
    temp_id: int
    parent_temp_id: Optional[int]
    heading: str
    level: int
    section_number: Optional[str]   # raw "2.1.1.1" label; NOT used for depth
    body_text: str = ""
    content_hash: str = ""
    path: str = ""
    extraction_method: str = "text_layer"  # "text_layer" | "ocr_page" | "ocr_region"
    page_number: int = 0


def normalize_text(text: str) -> str:
    """NFKC-normalize (fixes ligatures like U+FB01 'fi') and remap the
    non-breaking hyphen to a plain '-' so search/hashing/display all see
    consistent characters regardless of which fallback font rendered them."""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2010", "-").replace("\u2011", "-")
    return text


def compute_content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line_text_and_style(line: dict) -> tuple[str, float, bool]:
    """Concatenate a line's spans into text, and report its dominant font
    size / whether it's bold. A line is only a heading candidate if ALL its
    spans agree in size and boldness -- mixed-style lines are body text."""
    parts = []
    sizes = set()
    bold_flags = set()
    for span in line["spans"]:
        parts.append(span["text"])
        sizes.add(round(span["size"], 1))
        bold_flags.add("Bold" in span["font"])
    text = normalize_text("".join(parts)).strip()
    size = sizes.pop() if len(sizes) == 1 else 0.0
    is_bold = bold_flags == {True}
    return text, size, is_bold


def _classify_line(text: str, size: float, is_bold: bool) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Return (level, section_number, heading_text) if this line is a
    genuine heading, else (None, None, None). Table headers are excluded
    here by requiring the numeric-prefix match, not by font alone."""
    if not text or size == TITLE_SIZE:
        return None, None, None

    match = HEADING_NUMBER_RE.match(text)
    if not match:
        return None, None, None

    # Use tolerance for font size variations
    if is_bold:
        # Level 1: ~16.5 (tolerance ±1.0)
        if 15.5 <= size <= 17.5:
            return 1, match.group(1), match.group(2)
        # Level 2: ~12.9 (tolerance ±0.5)
        if 12.4 <= size <= 13.4:
            return 2, match.group(1), match.group(2)
        # Level 3: ~11.0 (tolerance ±0.5)
        if 10.5 <= size <= 11.5:
            # Also require numeric prefix (already matched)
            return 3, match.group(1), match.group(2)
        # Debug: print bold lines with numeric prefix that weren't matched
    if is_bold and match:
        print(f"DEBUG: Unmatched bold heading: size={size}, text={text!r}")

    return None, None, None

'''
    if size == LEVEL1_SIZE and is_bold and match:
        return 1, match.group(1), match.group(2)
    if size == LEVEL2_SIZE and is_bold and match:
        return 2, match.group(1), match.group(2)
    if size == LEVEL3_SIZE and is_bold and match:
        # This is the size that collides with table header cells
        # ("Parameter", "Code", "Meaning" ...). The numeric-prefix
        # requirement is what keeps those out.
        return 3, match.group(1), match.group(2)

    return None, None, None
'''

def _rect_area(rect: fitz.Rect) -> float:
    return max(0.0, rect.width) * max(0.0, rect.height)


def _maximal_table_bboxes(page: fitz.Page) -> list[fitz.Rect]:
    """find_tables() over-detects on this document -- every real table also
    produces several spurious sub-cell 'tables' whose bbox is fully nested
    inside the real one. Keep only bboxes not contained in a larger one."""
    try:
        found = page.find_tables()
    except Exception:
        return []

    rects = [fitz.Rect(t.bbox) for t in found.tables]
    maximal = []
    for r in rects:
        if not any(other != r and other.contains(r) for other in rects):
            maximal.append(r)
    return maximal


def _extract_table_text(page: fitz.Page, bbox: fitz.Rect) -> str:
    try:
        found = page.find_tables(clip=bbox)
        for t in found.tables:
            rows = t.extract()
            lines = [" | ".join((cell or "").strip() for cell in row) for row in rows]
            return normalize_text("\n".join(lines))
    except Exception:
        pass
    return ""


def _ocr_pixmap(pix: "fitz.Pixmap") -> str:
    if not OCR_AVAILABLE:
        raise RuntimeError(
            "OCR fallback was triggered but pytesseract/PIL are not installed. "
            "Install with: pip install pytesseract Pillow, and ensure the "
            "tesseract binary is on PATH."
        )
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    return normalize_text(pytesseract.image_to_string(img))


def _needs_page_ocr(page: fitz.Page) -> bool:
    return len(page.get_text().strip()) < MIN_TEXT_LAYER_CHARS


def _image_regions_needing_ocr(page: fitz.Page, text_spans_bboxes: list[fitz.Rect]) -> list[fitz.Rect]:
    """Region-level fallback: a page can have a real text layer overall but
    still contain an image (e.g. a diagram) whose caption is baked into the
    pixels. Not exercised by the current manuals (neither has any embedded
    images), but kept functional rather than stubbed out."""
    needing_ocr = []
    for img in page.get_images(full=True):
        xref = img[0]
        for bbox in page.get_image_rects(xref):
            img_area = _rect_area(bbox)
            if img_area == 0:
                continue
            overlap = sum(_rect_area(bbox & t) for t in text_spans_bboxes)
            if overlap / img_area < IMAGE_TEXT_OVERLAP_THRESHOLD:
                needing_ocr.append(bbox)
    return needing_ocr


def parse_pdf(path: str) -> list[ParsedNode]:
    doc = fitz.open(path)
    nodes: list[ParsedNode] = []

    # stack[i] holds the temp_id of the current open ancestor at level i+1
    stack: dict[int, int] = {}
    current_body_lines: list[str] = []
    current_node_idx: Optional[int] = None
    temp_id_counter = 0

    def close_current_node():
        if current_node_idx is not None:
            body = normalize_text("\n".join(current_body_lines).strip())
            nodes[current_node_idx].body_text = body
            nodes[current_node_idx].content_hash = compute_content_hash(
                nodes[current_node_idx].heading + "\n" + body
            )

    for page_index, page in enumerate(doc):
        page_number = page_index + 1

        if _needs_page_ocr(page):
            # Whole-page OCR fallback. Font metadata doesn't exist for OCR
            # text, so real heading/level detection isn't possible here --
            # this is stored as a single flagged node under whatever
            # heading was open, rather than pretending to reconstruct
            # structure the OCR output can't support. That limitation is
            # intentional and should be called out in the approach doc if
            # it ever actually triggers.
            pix = page.get_pixmap(dpi=300)
            ocr_text = _ocr_pixmap(pix)
            if current_node_idx is not None:
                current_body_lines.append(f"[OCR page {page_number}, unstructured]\n{ocr_text}")
            else:
                temp_id_counter += 1
                nodes.append(ParsedNode(
                    temp_id=temp_id_counter,
                    parent_temp_id=None,
                    heading=f"[OCR content, page {page_number}]",
                    level=1,
                    section_number=None,
                    body_text=normalize_text(ocr_text),
                    content_hash=compute_content_hash(ocr_text),
                    path=f"ocr-p{page_number}",
                    extraction_method="ocr_page",
                    page_number=page_number,
                ))
            continue

        table_bboxes = _maximal_table_bboxes(page)
        table_texts = {bbox: _extract_table_text(page, bbox) for bbox in table_bboxes}
        consumed_table_bboxes = set()

        page_dict = page.get_text("dict")
        all_line_bboxes = []
        for block in page_dict["blocks"]:
            if "lines" not in block:
                continue
            for line in block["lines"]:
                all_line_bboxes.append(fitz.Rect(line["bbox"]))

        for bbox in _image_regions_needing_ocr(page, all_line_bboxes):
            pix = page.get_pixmap(dpi=300, clip=bbox)
            region_text = _ocr_pixmap(pix)
            temp_id_counter += 1
            parent = current_node_idx and nodes[current_node_idx].temp_id
            nodes.append(ParsedNode(
                temp_id=temp_id_counter,
                parent_temp_id=parent,
                heading="[Figure, OCR]",
                level=(nodes[current_node_idx].level + 1) if current_node_idx is not None else 1,
                section_number=None,
                body_text=region_text,
                content_hash=compute_content_hash(region_text),
                path=f"{nodes[current_node_idx].path}/figure" if current_node_idx is not None else f"figure-p{page_number}",
                extraction_method="ocr_region",
                page_number=page_number,
            ))

        for block in page_dict["blocks"]:
            if "lines" not in block:
                continue
            for line in block["lines"]:
                line_rect = fitz.Rect(line["bbox"])

                # Skip lines that fall inside an already-extracted table --
                # otherwise the raw jumbled cell text would be duplicated
                # into the surrounding paragraph body as well.
                inside_table = None
                for tbbox in table_bboxes:
                    if tbbox.contains(line_rect) or (tbbox & line_rect).get_area() > 0.5 * line_rect.get_area():
                        inside_table = tbbox
                        break
                if inside_table is not None:
                    if inside_table not in consumed_table_bboxes:
                        consumed_table_bboxes.add(inside_table)
                        if current_node_idx is not None:
                            current_body_lines.append(table_texts[inside_table])
                        # If a table appears before any heading has been
                        # seen (shouldn't happen in this doc, but defensive):
                        # the table text is simply dropped with nowhere to
                        # attach it. Documented as a known limitation.
                    continue

                text, size, is_bold = _line_text_and_style(line)
                if not text:
                    continue

                level, section_number, heading_text = _classify_line(text, size, is_bold)

                if level is None:
                    current_body_lines.append(text)
                    continue

                # New heading encountered: close off the previous node's
                # accumulated body text, then open a new one.
                close_current_node()
                current_body_lines = []

                parent_temp_id = stack.get(level - 1) if level > 1 else None
                # Clear any deeper stack levels -- a new level-2 heading
                # invalidates whatever level-3 was previously open, etc.
                for lvl in list(stack.keys()):
                    if lvl >= level:
                        del stack[lvl]

                temp_id_counter += 1
                parent_path = None
                for n in nodes:
                    if n.temp_id == parent_temp_id:
                        parent_path = n.path
                        break
                path = f"{parent_path}/{section_number}" if parent_path else section_number

                nodes.append(ParsedNode(
                    temp_id=temp_id_counter,
                    parent_temp_id=parent_temp_id,
                    heading=heading_text,
                    level=level,
                    section_number=section_number,
                    path=path,
                    page_number=page_number,
                ))
                current_node_idx = len(nodes) - 1
                stack[level] = temp_id_counter

    close_current_node()
    doc.close()
    return nodes


if __name__ == "__main__":
    import sys
    import json

    target = sys.argv[1] if len(sys.argv) > 1 else "data/ct200_manual_v1.pdf"
    parsed = parse_pdf(target)
    for n in parsed:
        print(f"[{n.level}] {n.section_number or ''} {n.heading}  (path={n.path}, parent={n.parent_temp_id}, method={n.extraction_method})")
        preview = n.body_text[:80].replace("\n", " ")
        print(f"      -> {preview!r}")