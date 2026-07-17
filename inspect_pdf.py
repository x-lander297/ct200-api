import pdfplumber

with pdfplumber.open("data/ct200_manual_v1.pdf") as pdf:
    print(f"Total pages: {len(pdf.pages)}")
    for page_num in range(min(5, len(pdf.pages))):
        page = pdf.pages[page_num]
        print(f"\n--- PAGE {page_num + 1} ---")
        words = page.extract_words(extra_attrs=["size", "fontname"])
        for w in words[:30]:
            print(f"  size={w.get('size',0):.1f}  font={w.get('fontname','')}  text={w['text']}")