import xml.etree.ElementTree as ET

import pymupdf
from ebooklib import epub

from convert_pdf import add_page, figure_region, line_separator
from pdf_layout import code_regions, page_lines
from test_epub_compatibility import basic_layout


def text_line(text, x, y, width, size=10, bold=False, mono=False):
    box = (x, y, x+width, y+size)
    return {"bbox": box, "spans": [{"text": text, "bbox": box,
            "origin": (x, y+size*.8), "size": size,
            "flags": (16 if bold else 0) | (8 if mono else 0),
            "font": "Courier" if mono else "Helvetica", "color": 0}]}


def test_geometry_distinguishes_centered_chapter_left_section_and_running_header():
    body = [text_line("An ordinary line of prose.", 50, 100+i*20, 400) for i in range(6)]
    layout = basic_layout(body)
    layout.running_headers = {"6.5Training"}
    header = text_line("6.5 Training", 350, 25, 100)
    section = text_line("6.5 Training", 50, 300, 140, 13, bold=True)
    chapter = text_line("Chapter Six", 180, 65, 140, 16, bold=True)
    subsection = text_line("6.5.1 Configuration", 50, 350, 160, 11, bold=True)
    assert layout.typography(header, 1)["role"] == "running_header"
    assert layout.typography(section, 1)["alignment"] == "left"
    assert layout.typography(section, 1)["level"] == 2
    assert layout.typography(chapter, 1)["alignment"] == "center"
    assert layout.typography(subsection, 1)["level"] == 3
    layout.running_header_styles = {("6.5Training", 10, False)}
    section["bbox"] = (50, 20, 190, 33)
    assert layout.typography(section, 1)["role"] == "heading"


def test_wrapped_identifiers_do_not_gain_a_space_but_ordinary_words_do():
    left = text_line("nproc_per_nod", 50, 100, 90, mono=True)
    right = text_line("e", 50, 120, 7, mono=True)
    assert line_separator(left, right, False) == ""
    assert line_separator(left, right, True) == " "
    left["spans"][0]["flags"] = right["spans"][0]["flags"] = 0
    assert line_separator(left, right, False) == " "


def test_centered_title_survives_ragged_right_prose():
    body = [text_line('A short paragraph line.', 50, 100+i*20, 260) for i in range(6)]
    layout = basic_layout(body)
    title = text_line('Contributors', 180, 65, 140, 16, bold=True)
    assert layout.typography(title, 1)['alignment'] == 'center'


def test_code_panel_keeps_text_and_does_not_absorb_the_paragraph_below():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.draw_rect((60, 120, 440, 610), fill=(.94, .97, .99), color=None)
    for i, y in enumerate((145, 170, 590), 1):
        page.insert_text((50, y), str(i), fontsize=6)
        page.insert_text((70, y), f"value_{i} = {i}", fontname="cour", fontsize=9)
    # A numbered empty code line has no text inside the panel's rectangle.
    page.insert_text((50, 605), "4", fontsize=6)
    page.insert_text((50, 630), "The following prose must remain selectable text.", fontsize=11)
    page.insert_text((350, 35), "6.5 Training", fontsize=10)
    page.insert_text((50, 85), "6.5 Training", fontsize=14, fontname="hebo")
    layout = basic_layout(page_lines(page))
    layout.running_headers = {"6.5Training"}
    book = epub.EpubBook()
    assert len(code_regions(page)) == 1
    assert figure_region(page) is None
    markup, images = add_page(book, page, 1, [], layout)
    root = ET.fromstring("<root>"+markup+"</root>")
    assert images == 0
    assert len(list(root.iter("pre"))) == 1
    assert len(list(root.iter("aside"))) == 0
    assert "value_3 = 3" in "".join(root.itertext())
    assert "The following prose must remain selectable text." in "".join(root.itertext())
    assert "".join(root.itertext()).count("6.5 Training") == 1
    assert root.find("h2").get("style") == "text-align:left"


def test_diagram_padding_does_not_cover_a_short_following_heading():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.draw_rect((50, 100, 450, 300), fill=(.95, .95, .95))
    page.insert_text((60, 325), "1.2 Next section", fontsize=14, fontname="hebo")
    next_heading = page_lines(page)[0]
    region = figure_region(page)
    assert region is None or region.y1 < next_heading["bbox"][1]
