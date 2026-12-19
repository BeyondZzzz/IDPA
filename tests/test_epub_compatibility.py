from io import BytesIO
import xml.etree.ElementTree as ET

import pymupdf
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen

from convert_pdf import render_contents_page, group_sections, rewrite_directory_links, READER_CSS
from pdf_layout import LayoutContext
from test_pdf_layout import make_line


def basic_layout(lines):
    layout = LayoutContext.__new__(LayoutContext)
    layout.pages = [{"lines": lines, "width": 500, "height": 700}]
    layout.fonts = {}
    layout.char_maps = {}
    layout.body_size = 10
    layout.heading_titles = set()
    layout.running_headers = set()
    return layout


def test_pair_rows_keep_cells_together_without_tbody_or_absolute_boxes():
    lines = []
    for i in range(8):
        for text, x in ((f"x{i}", 30), (f"Definition for variable {i}", 150)):
            line = make_line(text, x, 50 + i * 24)
            line["spans"][0].update(font="Helvetica", flags=0, origin=(x, 60 + i * 24))
            lines.append(line)
    markup = basic_layout(lines).pair_table(1)
    root = ET.fromstring("<root>" + markup + "</root>")
    tables = list(root.iter("table"))
    assert len(tables) == 8
    assert all(table[0].tag == "tr" and len(table[0]) == 2 for table in tables)
    assert "position:absolute" not in markup
    assert "tbody" not in markup


def test_dense_table_type_does_not_expand_with_accessibility_body_font():
    values = ['GPT-3','China','175B','Pre Layer','Learned','GELU','96','2048','12288']
    row = '<table class="data-grid"><tr>'+''.join('<td>'+v+'</td>' for v in values)+'</tr></table>'
    for body_font in (12,18):
        source = '<html><head><style>'+READER_CSS.decode()+'</style></head><body>'+row+'</body></html>'
        document = pymupdf.open(stream=source.encode(),filetype='html')
        document.layout(width=390,height=700,fontsize=body_font)
        spans = [span for block in document[0].get_text('dict')['blocks'] if block['type']==0
                 for line in block['lines'] for span in line['spans']]
        assert spans and max(span['size'] for span in spans) <= 10
        # Neighbouring cells on the same baseline must not print over each other.
        spans.sort(key=lambda s:(round(s['origin'][1],1),s['bbox'][0]))
        for a,b in zip(spans,spans[1:]):
            if abs(a['origin'][1]-b['origin'][1]) < 1:
                assert a['bbox'][2] <= b['bbox'][0]+.5


def test_printed_directory_keeps_title_number_and_links_in_one_row():
    span = {"font": "Helvetica", "size": 10, "flags": 0}
    entries = [{"title": "1.2 Sample chapter", "printed_page": 12,
                "level": 1, "anchor": "chapter-12", "style": span, "number_style": span}]
    page = type("Page", (), {"number": 0})()
    markup = render_contents_page(page, entries, basic_layout([]))
    root = ET.fromstring("<root>" + markup + "</root>")
    row = next(root.iter("tr"))
    assert ["".join(cell.itertext()) for cell in row] == ["1.2 Sample chapter", "12"]
    assert [link.get("href") for link in row.iter("a")] == ["#chapter-12"] * 2
    assert "tbody" not in markup


def test_repacked_cff_is_accepted_by_freetype_as_opentype():
    builder = FontBuilder(1000, isTTF=False)
    builder.setupGlyphOrder([".notdef", "A"])
    builder.setupCharacterMap({65: "A"})
    builder.setupHorizontalMetrics({".notdef": (600, 0), "A": (600, 0)})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    glyphs = {}
    for name in (".notdef", "A"):
        pen = T2CharStringPen(600, None)
        pen.moveTo((0, 0))
        pen.lineTo((300, 700))
        pen.lineTo((600, 0))
        pen.closePath()
        glyphs[name] = pen.getCharString()
    builder.setupCFF("Test", {}, glyphs, {})
    cff_data = builder.font["CFF "].compile(builder.font)
    document = type("PDF", (), {"xref_get_key": lambda *args: ("null", "null")})()
    packed, _ = LayoutContext._open_type(cff_data, document, 1, "TestOutput")
    assert packed[:4] == b"OTTO"
    font = pymupdf.Font(fontbuffer=packed)
    assert font.has_glyph(65) > 0


def test_title_only_divider_does_not_consume_an_epub_chapter():
    fragments = [
        '<div id="p1"><h1 class="section-start">Earlier chapter</h1><p>Body.</p></div>',
        '<div id="p2"><h1 class="section-start">Part II</h1><h1>Foundations</h1></div>',
        '<div id="p3"><h1 class="section-start">Chapter 4</h1><p>Opening paragraph.</p></div>',
        '<div id="p4"><p>Continuation.</p></div>',
        '<div id="p5"><h1 class="section-start">Chapter 5</h1><p>New body.</p></div>',
    ]
    sections = group_sections([1, 2, 3, 4, 5], fragments)
    assert [s["pages"] for s in sections] == [[1], [2, 3, 4], [5]]
    assert [f for s in sections for f in s["fragments"]] == fragments


def test_spine_boundaries_do_not_add_another_css_forced_page():
    assert b"page-break-before: always" not in READER_CSS
    assert b"break-before: page" not in READER_CSS


def test_directory_fallback_rewrites_the_original_link_not_only_navigation():
    entries = [{"anchor": "pdf-page-79", "original_anchor": "toc-052"}]
    content = '<a href="#toc-052">Section title</a><a href="#toc-052">65</a>'
    result = rewrite_directory_links(content, entries, {"pdf-page-79": "section-005.xhtml"})
    assert "#toc-052" not in result
    assert result.count('href="section-005.xhtml#pdf-page-79"') == 2


def test_invisible_wrap_boundaries_do_not_turn_a_divider_into_a_separate_chapter():
    fragments = [
        '<div><h1 class="section-start">Part I<img class="layout-break" width="0" height="0" alt=""/> Foundations</h1></div>',
        '<div><h1 class="section-start">Chapter One</h1><p>Opening paragraph.</p></div>',
    ]
    assert [s['pages'] for s in group_sections([1, 2], fragments)] == [[1, 2]]
