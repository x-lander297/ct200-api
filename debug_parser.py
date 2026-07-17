import fitz

doc = fitz.open("data/ct200_manual_v1.pdf")
page = doc[0]  # first page
text = page.get_text("dict")

for block in text["blocks"]:
    if "lines" not in block:
        continue
    for line in block["lines"]:
        for span in line["spans"]:
            print(f"text: {span['text']!r}, size: {span['size']}, font: {span['font']}, bold: {'Bold' in span['font']}")