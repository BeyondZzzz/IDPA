from pathlib import Path
from zipfile import ZipFile
import xml.etree.ElementTree as ET

import pymupdf
from ebooklib import epub
import pytest

from convert_pdf import add_page, is_contents_page, READER_CSS
from pdf_layout import LayoutContext, breakable_text, line_text, page_lines
from pdf_quality import audit_epub
from pdf_regions import detect_regions, infer_grids, Region
from pdf_conversion import decode_bitmap, render_grid
from test_epub_compatibility import basic_layout


def archive_fragment(path, markup):
    with ZipFile(path, 'w') as archive:
        archive.writestr('content.xhtml', '<html><body><div id="pdf-page-1">'+markup+'</div></body></html>')


@pytest.mark.parametrize('scale', [.7, 1, 1.8])
def test_colored_prose_frame_remains_text_at_different_page_sizes(scale):
    document = pymupdf.open()
    page = document.new_page(width=500*scale, height=700*scale)
    page.draw_rect(tuple(v*scale for v in (50, 150, 450, 230)), fill=(.9, .96, .9))
    for y in (175, 195, 215):
        page.insert_text((60*scale, y*scale), 'An explanation inside a frame must remain readable text.', fontsize=11*scale)
    page.insert_text((50*scale, 260*scale), '2.1 Next section', fontsize=14*scale, fontname='hebo')
    layout = basic_layout(page_lines(page))
    layout.body_size *= scale
    layout.pages[0].update(width=500*scale, height=700*scale)
    regions = detect_regions(page, layout)
    assert [r.kind for r in regions] == ['callout']
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    root = ET.fromstring('<root>'+markup+'</root>')
    assert images == 0
    assert ''.join(root.itertext()).count('An explanation inside a frame') == 3
    assert root.find('h2') is not None


def test_white_background_rectangle_does_not_absorb_body_or_heading():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.draw_rect((-30, 100, 530, 500), fill=(1, 1, 1), color=None)
    page.insert_text((50, 140), 'Ordinary prose above the actual diagram.', fontsize=11)
    page.insert_text((50, 190), '2.1 Real heading', fontsize=14, fontname='hebo')
    for x in (60, 200, 340):
        page.draw_rect((x, 300, x+90, 360), fill=(.9, .9, .95))
        page.insert_text((x+8, 335), 'Label', fontsize=9)
    layout = basic_layout(page_lines(page))
    regions = detect_regions(page, layout)
    claimed = {i for region in regions for i in region.lines}
    assert 0 not in claimed and 1 not in claimed
    markup, _ = add_page(epub.EpubBook(), page, 1, [], layout)
    assert 'Ordinary prose above the actual diagram.' in ''.join(ET.fromstring('<root>'+markup+'</root>').itertext())
    assert 'Real heading' in markup


def test_unboxed_code_keeps_indentation():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((50, 150), 'def example():', fontsize=10, fontname='cour')
    page.insert_text((74, 165), 'return 1', fontsize=10, fontname='cour')
    layout = basic_layout(page_lines(page))
    markup, _ = add_page(epub.EpubBook(), page, 1, [], layout)
    code = ET.fromstring('<root>'+markup+'</root>').find('pre')
    assert code is not None
    assert '\n    return 1' in ''.join(code.itertext())


def test_matrix_ellipses_are_not_a_printed_directory():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for y in (150, 170, 190, 210):
        page.insert_text((50, y), '1 . . . 0 . . . 1 (2.1)', fontsize=11)
    assert not is_contents_page(page)


def test_margin_removal_uses_repetition_style_and_number_progression():
    document = pymupdf.open()
    for i in range(3):
        page = document.new_page(width=500, height=700)
        page.insert_text((50, 30), '2.1 Repeated label', fontsize=9)
        page.insert_text((50, 55), '2.1 Repeated label', fontsize=14, fontname='hebo')
        page.insert_text((50, 200), 'A body paragraph that must remain.', fontsize=11)
        page.insert_text((440, 675), str(20+i), fontsize=9)
    layout = LayoutContext(document, epub.EpubBook())
    for i, page in enumerate(layout.pages, 1):
        roles = {line_text(line): [] for line in page['lines']}
        for line in page['lines']:
            roles[line_text(line)].append(layout.typography(line, i)['role'])
        assert roles['2.1 Repeated label'] == ['running_header', 'heading']
        assert roles[str(19+i)] == ['running_footer']
        assert roles['A body paragraph that must remain.'] == ['body']


def test_content_gate_rejects_missing_changed_and_duplicate_units(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((50, 150), 'ABC body text', fontsize=11)
    layout = basic_layout(page_lines(page))
    markup = layout.source_line(layout.pages[0]['lines'][0], 1)
    path = tmp_path/'candidate.epub'
    archive_fragment(path, markup)
    assert audit_epub(path, layout, [1])['status'] == 'passed'
    archive_fragment(path, '')
    assert any(e['kind'] == 'missing_source_unit' for e in audit_epub(path, layout, [1])['errors'])
    archive_fragment(path, markup.replace('ABC', 'ACB'))
    assert any(e['kind'] == 'text_reordered' for e in audit_epub(path, layout, [1])['errors'])
    archive_fragment(path, markup+markup)
    assert any(e['kind'] == 'duplicated_source_unit' for e in audit_epub(path, layout, [1])['errors'])


def test_content_gate_rejects_an_image_claiming_a_partly_cropped_line(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((50, 150), 'An important source line', fontsize=11)
    layout = basic_layout(page_lines(page))
    path = tmp_path/'candidate.epub'
    archive_fragment(path, '<img data-source-lines="p1-l0" data-pdf-bbox="50 145 70 150"/>')
    assert any(e['kind'] == 'partial_image_coverage' for e in audit_epub(path, layout, [1])['errors'])


def test_multi_column_table_keeps_cells_and_source_units(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for row in range(6):
        for column, x in enumerate((50, 210, 370)):
            page.insert_text((x, 150+row*20), f'R{row}C{column}', fontsize=10)
    layout = basic_layout(page_lines(page))
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    root = ET.fromstring('<root>'+markup+'</root>')
    tables = list(root.iter('table'))
    assert images == 0 and len(tables) == 6
    assert all(len(table.find('tr')) == 3 for table in tables)
    assert 'tbody' not in markup
    path = tmp_path/'candidate.epub'
    archive_fragment(path, markup)
    assert audit_epub(path, layout, [1])['status'] == 'passed'


def test_bitmap_inside_diagram_is_not_output_again_as_a_separate_image():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for x in (60, 200, 340):
        page.draw_rect((x, 300, x+90, 360), fill=(.9, .9, .95))
        page.insert_text((x+8, 335), 'Label', fontsize=9)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 100, 100), False)
    pixmap.clear_with(80)
    page.insert_image((80, 302, 100, 322), stream=pixmap.tobytes('png'))
    layout = basic_layout(page_lines(page))
    markup, count = add_page(epub.EpubBook(), page, 1, [], layout)
    assert count == 1
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert image.get('data-source-images').startswith('p1-i')


def test_high_resolution_small_image_keeps_pdf_display_size():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 400, 900), False)
    pixmap.clear_with(100)
    page.insert_image((50, 100, 90, 190), stream=pixmap.tobytes('png'))
    layout = basic_layout(page_lines(page))
    markup, count = add_page(epub.EpubBook(), page, 1, [], layout)
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert count == 1
    assert 'width:48.0000pt;' in image.get('style')


def test_repeated_prominent_titles_are_not_deleted_as_running_headers():
    document = pymupdf.open()
    for _ in range(3):
        page = document.new_page(width=500, height=700)
        page.insert_text((180, 30), 'Chapter title', fontsize=17, fontname='hebo')
        for y in (150, 180, 210):
            page.insert_text((50, y), 'A full body paragraph supplies the normal font size.', fontsize=11)
    layout = LayoutContext(document, epub.EpubBook())
    for n, page in enumerate(layout.pages, 1):
        assert layout.typography(page['lines'][0], n)['role'] == 'heading'


def test_image_only_pages_are_not_certified_as_textually_complete(tmp_path):
    layout = basic_layout([])
    layout.pages[0]['images'] = [{'index': 0, 'bbox': [0, 0, 500, 700]}]
    path = tmp_path/'candidate.epub'
    archive_fragment(path, '')
    result = audit_epub(path, layout, [1])
    assert any(error['kind'] == 'no_extractable_text' for error in result['errors'])


def test_merged_adjacent_table_cells_are_split_by_character_positions(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for row in range(7):
        values = ('Name', 'Type', 'Size', 'Owner', 'Year') if row == 0 else (
            f'Item{row}', 'General' if row % 2 else 'Web', '8GB', 'Example', '2025')
        for x, text in zip((50, 150, 191.5, 300, 400), values):
            page.insert_text((x, 150+row*20), text, fontsize=10)
    layout = basic_layout(page_lines(page))
    markup, _ = add_page(epub.EpubBook(), page, 1, [], layout)
    root = ET.fromstring('<root>'+markup+'</root>')
    rows = list(root.iter('tr'))
    assert len(rows) == 7
    assert all(len(row) == 5 for row in rows)
    assert ''.join(rows[1][1].itertext()) == 'General'
    assert ''.join(rows[1][2].itertext()) == '8GB'
    path = tmp_path/'candidate.epub'
    archive_fragment(path, markup)
    assert audit_epub(path, layout, [1])['status'] == 'passed'


def test_word_break_markup_does_not_insert_spaces_or_invisible_characters():
    for text in ['stage3_gather_16bit_weights_on_model_save',
                 "input_ids.append(torch.tensor(example['input_ids']))", '”，“']:
        root = ET.fromstring('<root>'+breakable_text(text, True)+'</root>')
        assert ''.join(root.itertext()) == text
        assert all(image.get('width') == '0' and image.get('alt') == '' for image in root.iter('img'))
        assert '\u200b' not in ''.join(root.itertext())


def test_disconnected_output_icons_and_labels_stay_with_the_diagram():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for x in (60, 200, 340):
        page.draw_rect((x, 300, x+90, 340), fill=(.9, .9, .95))
        page.insert_text((x+8, 325), 'Node', fontsize=9)
    page.insert_text((210, 361), 'Output', fontsize=9)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 20, 20), False)
    pixmap.clear_with(100)
    page.insert_image((120, 350, 128, 358), stream=pixmap.tobytes('png'))
    page.insert_text((50, 410), 'The normal paragraph below must remain outside the diagram.', fontsize=11)
    layout = basic_layout(page_lines(page))
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    assert images == 1
    root = ET.fromstring('<root>'+markup+'</root>')
    assert 'Output' not in ''.join(root.itertext())
    assert 'normal paragraph below' in ''.join(root.itertext())


def test_pdf_soft_mask_is_preserved_when_extracting_a_bitmap():
    document = pymupdf.open()
    page = document.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 10, 10), True)
    for x in range(10):
        for y in range(10):
            pixmap.set_pixel(x, y, (0, 0, 0, 0))
    for x in range(3, 7):
        for y in range(3, 7):
            pixmap.set_pixel(x, y, (255, 0, 0, 255))
    page.insert_image((50, 100, 150, 200), stream=pixmap.tobytes('png'))
    block = next(b for b in page.get_text('dict')['blocks'] if b['type'] == 1)
    assert block.get('mask')
    decoded = decode_bitmap(block)
    assert decoded.alpha
    assert decoded.pixel(0, 0)[-1] == 0
    assert decoded.pixel(5, 5)[-1] == 255


def test_numbered_formula_crop_stops_before_a_separate_diagram():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((50, 100), 'This ordinary paragraph supplies a clear upper boundary.', fontsize=11)
    page.insert_text((160, 150), 'x + y = z', fontsize=11)
    page.insert_text((420, 150), '(2.1)', fontsize=11)
    for x in (60, 200, 340):
        page.draw_rect((x, 220, x+90, 280), fill=(.9, .9, .95))
        page.insert_text((x+8, 255), 'Node', fontsize=9)
    page.insert_text((50, 360), 'This ordinary paragraph supplies a clear lower boundary.', fontsize=11)
    layout = basic_layout(page_lines(page))
    regions = detect_regions(page, layout)
    figure = next(r for r in regions if r.kind == 'figure')
    formula = next(r for r in regions if r.kind == 'formula')
    assert formula.rect.y1 < figure.rect.y0


def test_tiny_bullet_bitmap_is_kept_inline_with_its_text():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 5, 5), False)
    pixmap.clear_with(50)
    page.insert_image((50, 150, 54, 154), stream=pixmap.tobytes('png'))
    page.insert_text((60, 156), 'A list entry with a raster bullet must remain one paragraph.', fontsize=11)
    layout = basic_layout(page_lines(page))
    markup, _ = add_page(epub.EpubBook(), page, 1, [], layout)
    root = ET.fromstring('<root>'+markup+'</root>')
    assert root.find('p/img') is not None
    assert not list(root.iter('table'))


def test_vector_only_illustration_is_emitted_without_any_text_labels():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for x in (60, 200, 340):
        page.draw_rect((x, 150, x+90, 230), fill=(.9, .9, .95))
    layout = basic_layout([])
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    assert images == 1
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert image.get('data-region-kind') == 'figure'


def test_nearby_labels_choose_the_nearest_of_two_diagrams():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for y in (100, 180):
        for x in (60, 200, 340):
            page.draw_rect((x, y, x+90, y+40), fill=(.9, .9, .95))
            page.insert_text((x+8, y+25), 'Node', fontsize=9)
    page.insert_text((80, 160), 'Top label', fontsize=8)
    page.insert_text((80, 173), 'Bottom label', fontsize=8)
    layout = basic_layout(page_lines(page))
    figures = [r for r in detect_regions(page, layout) if r.kind == 'figure']
    assert len(figures) == 2
    top = next(i for i, l in enumerate(layout.pages[0]['lines']) if line_text(l) == 'Top label')
    bottom = next(i for i, l in enumerate(layout.pages[0]['lines']) if line_text(l) == 'Bottom label')
    assert top in figures[0].lines and bottom in figures[1].lines
    assert (figures[0].rect & figures[1].rect).get_area() == 0


def test_adjacent_raster_panels_keep_their_shared_band():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 80, 60), False)
    pixmap.clear_with(100)
    for x in (100, 190):
        page.insert_image((x, 100, x+80, 160), stream=pixmap.tobytes('png'))
    layout = basic_layout([])
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    assert images == 1
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert len(image.get('data-source-images').split()) == 2


def test_adjacent_vector_and_bitmap_panels_are_one_illustration():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for x in (50, 95, 140):
        page.draw_rect((x, 100, x+40, 160), fill=(.9, .9, .95))
        page.insert_text((x+5, 130), 'Node', fontsize=8)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 50, 60), False)
    pixmap.clear_with(100)
    page.insert_image((195, 100, 245, 160), stream=pixmap.tobytes('png'))
    layout = basic_layout(page_lines(page))
    markup, images = add_page(epub.EpubBook(), page, 1, [], layout)
    assert images == 1
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert image.get('data-source-images').startswith('p1-i')


def test_last_painted_dark_panel_keeps_white_text_visible():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.draw_rect((50, 130, 450, 170), fill=(1, 1, 1), color=None)
    page.draw_rect((50, 130, 450, 170), fill=(0, .4, .2), color=None)
    page.insert_text((60, 155), 'A white heading on a dark coloured panel must remain visible.', fontsize=11, color=(1, 1, 1))
    layout = basic_layout(page_lines(page))
    regions = detect_regions(page, layout)
    panel = next(r for r in regions if r.kind == 'callout')
    assert panel.background == panel.border
    assert panel.background != '#ffffff'


def test_content_gate_rejects_white_text_without_its_background(tmp_path):
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((50, 150), 'Visible source title', fontsize=11, color=(1, 1, 1))
    layout = basic_layout(page_lines(page))
    path = tmp_path/'candidate.epub'
    archive_fragment(path, layout.source_line(layout.pages[0]['lines'][0], 1))
    assert any(e['kind'] == 'low_contrast_text' for e in audit_epub(path, layout, [1])['errors'])


def test_floating_panel_label_renders_on_its_background_in_one_line():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.draw_rect((50, 150, 450, 240), color=(0, .6, .2), fill=(.95, 1, .95))
    page.draw_rect((50, 140, 160, 158), color=None, fill=(0, .6, .2))
    page.insert_text((58, 153), 'RECOMMEND', fontsize=11, color=(1, 1, 1))
    for y in (180, 200, 220):
        page.insert_text((60, y), 'This is a long line of prose that is kept as real text.', fontsize=11)
    layout = basic_layout(page_lines(page))
    markup, _ = add_page(epub.EpubBook(), page, 1, [], layout)
    html = '<html><head><style>'+READER_CSS.decode()+'</style></head><body>'+markup+'</body></html>'
    rendered = pymupdf.open(stream=html.encode(), filetype='html')
    rendered.layout(width=390, height=700, fontsize=18)
    matches = rendered[0].search_for('RECOMMEND')
    assert len(matches) == 1
    box = matches[0]
    assert box.width > box.height*3  # No min-content collapse to one letter per line.
    pixels = rendered[0].get_pixmap(clip=box, alpha=False)
    rgb = list(zip(*[iter(pixels.samples)]*3))
    assert sum(g > r+50 and g > b+40 for r, g, b in rgb) > len(rgb)*.35


def test_unmapped_pair_symbol_keeps_visible_local_ink():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    for i in range(8):
        page.insert_text((50, 100+i*30), f'x{i}', fontsize=11)
        page.insert_text((200, 100+i*30), f'Meaning of variable number {i}', fontsize=11)
    lines = page_lines(page)
    lines[0]['spans'][0]['text'] = '\x01'
    layout = basic_layout(lines)
    book = epub.EpubBook()
    markup = layout.pair_table(1, book, page)
    image = ET.fromstring('<root>'+markup+'</root>').find('.//img')
    assert image is not None
    item = next(item for item in book.get_items() if item.file_name == image.get('src'))
    pixels = pymupdf.Pixmap(item.content)
    assert pixels.width > 0 and pixels.height > 0
    assert pixels.alpha and any(pixels.samples[3::4])
    assert 'width:' in image.get('style') and 'height:' in image.get('style')


def test_spanning_labels_in_pdf_block_order_do_not_detach_earlier_table_rows():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((70, 160), 'A', fontsize=9)
    for row in range(8):
        for column, x in enumerate((100, 200, 300, 400)):
            page.insert_text((x, 100+row*15), f'R{row}C{column}', fontsize=9)
    lines = page_lines(page)
    # Preserve the legal extraction order with the spanning group label first.
    lines.sort(key=lambda line: (line_text(line) != 'A', line['bbox'][1], line['bbox'][0]))
    tables = infer_grids(lines, set(), 10, 500)
    assert len(tables) == 1
    assert set(tables[0].lines) == set(range(len(lines)))


def test_unequal_column_widths_keep_short_values_in_their_source_column():
    document = pymupdf.open()
    page = document.new_page(width=500, height=700)
    page.insert_text((55, 100), 'P3', fontsize=10)
    lines = page_lines(page)
    region = Region('table', pymupdf.Rect(0, 85, 500, 110), [0],
                    rows=[[(0,1,1)]], columns=[10,30,60])
    markup = render_grid(page, region, lines, basic_layout(lines))
    cells = ET.fromstring('<root>'+markup+'</root>').findall('.//td')
    assert [''.join(cell.itertext()) for cell in cells] == ['', 'P3', '']
