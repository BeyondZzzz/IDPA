"""Render classified regions without dropping a whole intersecting text block."""
import re
from statistics import median

import pymupdf
from ebooklib import epub

from pdf_layout import line_text, line_separator
from pdf_regions import detect_regions, contained
from pdf_quality import FIGURE_WIDTH_LIMIT


def decode_bitmap(block):
    """Preserve PDF soft masks instead of emitting their black RGB backing."""
    pixmap = pymupdf.Pixmap(block['image'])
    if pixmap.colorspace != pymupdf.csRGB:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    if block.get('mask'):
        if pixmap.alpha:
            pixmap = pymupdf.Pixmap(pixmap, 0)
        pixmap = pymupdf.Pixmap(pixmap, pymupdf.Pixmap(block['mask']))
    return pixmap


class Flow:
    def __init__(self, page, layout, anchors, in_panel=False):
        self.page, self.layout, self.anchors = page, layout, anchors
        self.in_panel = in_panel
        self.output = []
        self.paragraph = ""
        self.previous = None
        self.indented = False
        self.major_started = False
        body = [l for l in layout.pages[page.number]["lines"]
                if l["bbox"][2]-l["bbox"][0] > page.rect.width*.45
                and abs(max(s["size"] for s in l["spans"])-layout.body_size) < layout.body_size*.15]
        self.left = median(l["bbox"][0] for l in body) if body else page.rect.width*.11

    def flush(self):
        if self.paragraph:
            kind = "indented" if self.indented else "continuation"
            self.output.append(f'<p class="{kind}">{self.paragraph}</p>')
            self.paragraph = ""
        self.previous = None

    def feed(self, line):
        text = line_text(line).strip()
        if not text:
            return
        features = self.layout.typography(line, self.page.number+1)
        if features["role"] in ("running_header", "running_footer"):
            return
        anchor = self.anchors.pop(re.sub(r"\s+", "", text), None)
        if anchor:
            self.flush()
            self.output.append(f'<span id="{anchor}"></span>')
        markup = getattr(self.layout, 'inline_image_markup', {}).get(self.layout.source_id(line, self.page.number+1), '')
        markup += self.layout.source_line(line, self.page.number+1)
        if features["role"] == "heading":
            self.flush()
            tag = f'h{features["level"]}'
            attributes = ' class="section-start"' if tag == "h1" and not self.major_started and not self.in_panel else ""
            if tag == "h1":
                self.major_started = True
            self.output.append(f'<{tag}{attributes} style="text-align:{features["alignment"]}">{markup}</{tag}>')
            return
        size = features["font_size"]
        baseline = max(line["spans"], key=lambda s:s["size"])["origin"][1]
        prior_baseline = max(self.previous["spans"], key=lambda s:s["size"])["origin"][1] if self.previous else None
        same_row = prior_baseline is not None and abs(baseline-prior_baseline) < size*.45
        if (not same_row and features['alignment'] in ('center', 'right')
                and line['bbox'][2]-line['bbox'][0] < self.page.rect.width*.6):
            self.flush()
            self.output.append(f'<p style="text-align:{features["alignment"]};text-indent:0">{markup}</p>')
            return
        indentation = line["bbox"][0]-self.left
        starts = not same_row and size*.85 < indentation < self.page.rect.width*.22
        gap = prior_baseline is not None and baseline-prior_baseline > size*2.4
        numbered = bool(re.match(r"^(?:[•●▪]|\d+[.)、])\s*", text)) and not same_row
        if self.paragraph and (starts or gap or numbered):
            self.flush()
        if not self.paragraph:
            self.indented = starts and not self.in_panel
            self.paragraph = markup
        else:
            self.paragraph += line_separator(self.previous, line, same_row)+markup
        self.previous = line

    def take(self):
        self.flush()
        result = "\n".join(self.output)
        self.output = []
        return result


def render_grid(page, region, lines, layout):
    """Recover cells even when PyMuPDF merged adjacent columns into one line.

    Raw character positions distinguish real inter-column gaps from ordinary
    spaces. A source row is audited as a group, so splitting it across cells
    cannot hide a lost, changed, or duplicated character.
    """
    raw_lines = [line for block in page.get_text('rawdict', sort=True)['blocks']
                 if block['type'] == 0 for line in block['lines']]
    lookup = {tuple(round(v, 3) for v in line['bbox']): line for line in raw_lines}
    centres = []
    left = region.rect.x0
    for percent in region.columns:
        width = region.rect.width*percent/100
        centres.append(left+width/2)
        left += width
    edges = [region.rect.x0]
    for percent in region.columns:
        edges.append(edges[-1]+region.rect.width*percent/100)
    def column_at(centre):
        # Grid edges already divide the source columns. Reconstructing new
        # nearest-centre boundaries shifts narrow leading category columns.
        return sum(centre >= edge for edge in edges[1:-1])
    colgroup = ''.join(f'<col style="width:{value:.4f}%"/>' for value in region.columns)
    output = []
    for row in region.rows:
        cells = [[] for _ in region.columns]
        ids = []
        for index, _, _ in row:
            source = lines[index]
            ids.append(layout.source_id(source, page.number+1))
            raw = lookup.get(tuple(round(v, 3) for v in source['bbox']))
            spans = raw['spans'] if raw else source['spans']
            for span in spans:
                if 'chars' not in span:
                    centre = (span['bbox'][0]+span['bbox'][2])/2
                    column = column_at(centre)
                    cells[column].append((span['bbox'][0], span))
                    continue
                chunks = []
                chunk = []
                previous = None
                for char in span['chars']:
                    gap = char['bbox'][0]-previous['bbox'][2] if previous else 0
                    wide_space = char['c'].isspace() and char['bbox'][2]-char['bbox'][0] > span['size']*.55
                    if gap > span['size']*.55 or wide_space:
                        if chunk:
                            chunks.append(chunk)
                            chunk = []
                    if not wide_space:
                        chunk.append(char)
                    previous = char
                if chunk:
                    chunks.append(chunk)
                for chunk in chunks:
                    bounds = pymupdf.Rect(chunk[0]['bbox'])
                    for char in chunk[1:]:
                        bounds |= pymupdf.Rect(char['bbox'])
                    centre = (bounds.x0+bounds.x1)/2
                    column = column_at(centre)
                    value = {**span, 'text': ''.join(char['c'] for char in chunk), 'bbox': tuple(bounds),
                             'origin': chunk[0]['origin']}
                    cells[column].append((bounds.x0, value))
        markup = ''
        for cell in cells:
            cell.sort(key=lambda item:item[0])
            content = layout.line({'spans': [value for _, value in cell]}) if cell else ''
            markup += '<td>'+content+'</td>'
        output.append(f'<table class="data-grid"><colgroup>{colgroup}</colgroup>'
                      f'<tr data-source-lines="{" ".join(ids)}">{markup}</tr></table>')
    return ''.join(output)


def render_page(book, page, page_number, entries, layout):
    lines = layout.pages[page_number-1]["lines"]
    regions = detect_regions(page, layout)
    if not hasattr(layout, "region_records"):
        layout.region_records = {}
    layout.region_records[page_number] = [region.record() for region in regions]
    claimed = {}
    for index, region in enumerate(regions):
        for line in region.lines:
            if line in claimed:
                raise ValueError(f"Overlapping region decisions on PDF page {page_number}, line {line}")
            claimed[line] = index
    anchors = {re.sub(r"\s+", "", e["title"]): e["anchor"] for e in entries
               if e["target_page"] == page_number and e["anchor"]}
    flow = Flow(page, layout, anchors)
    result = []
    emitted = set()
    image_count = 0

    blocks = page.get_text("dict", sort=True)["blocks"]
    bitmap_regions = {i: next((ri for ri, r in enumerate(regions) if r.kind in ("figure", "formula")
                              and contained(r.rect, pymupdf.Rect(b["bbox"]))), None)
                      for i, b in enumerate(blocks) if b["type"] == 1}

    def image(data, label, region=None, display_rect=None, source_images=(), inline_line=None):
        nonlocal image_count
        image_count += 1
        name = f"images/page-{page_number:03d}-{image_count:02d}.png"
        book.add_item(epub.EpubItem(uid=f"image-{page_number}-{image_count}", file_name=name,
                                   media_type="image/png", content=data))
        attributes = ""
        if region:
            ids = " ".join(layout.source_id(lines[i], page_number) for i in region.lines)
            bbox = " ".join(f"{v:.4f}" for v in region.rect)
            attributes = f' data-source-lines="{ids}" data-pdf-bbox="{bbox}" data-region-kind="{region.kind}"'
        image_ids = " ".join(f"p{page_number}-i{i}" for i in source_images)
        attributes += f' data-source-images="{image_ids}"'
        rect = region.rect if region else display_rect
        if not region:
            attributes += f' data-pdf-bbox="{" ".join(str(v) for v in rect)}"'
        # Use the PDF display size, never the raster's pixel dimensions. A tiny
        # high-resolution icon must not grow into a full EPUB page.
        natural = rect.width/layout.body_size
        width = min(natural, 40*rect.width/max(rect.height, 1))
        if inline_line is not None:
            baseline = max(inline_line['spans'], key=lambda s:s['size'])['origin'][1]
            lift = -(rect.y1-baseline)/layout.body_size
            return (f'<img src="{name}" alt="{label}" style="width:{rect.width/layout.body_size:.4f}em;'
                    f'height:{rect.height/layout.body_size:.4f}em;vertical-align:{lift:.4f}em;margin-right:.3em"{attributes}/>')
        # A single direct table row is atomic in the target EPUB engines. It
        # prevents a replaced image being painted across a page boundary.
        # Fixed display points keep figures from growing with body font zoom.
        return (f'<table class="figure-block"><tr><td><img src="{name}" alt="{label}" '
                f'style="width:{min(width*12, FIGURE_WIDTH_LIMIT):.4f}pt;max-width:100%;height:auto"{attributes}/></td></tr></table>')

    layout.inline_image_markup = {}
    inline_bitmaps = set()
    for i, region_index in bitmap_regions.items():
        if region_index is not None:
            continue
        block = blocks[i]
        bounds = pymupdf.Rect(block['bbox'])
        if bounds.width > layout.body_size*1.5 or bounds.height > layout.body_size*1.5:
            continue
        candidates = []
        for j, line in enumerate(lines):
            if j in claimed and regions[claimed[j]].kind != 'callout':
                continue
            baseline = max(line['spans'], key=lambda s:s['size'])['origin'][1]
            gap = line['bbox'][0]-bounds.x1
            if -1 <= gap < layout.body_size*2 and abs(baseline-bounds.y1) < layout.body_size:
                if layout.typography(line, page_number)['role'] not in ('running_header', 'running_footer'):
                    candidates.append((abs(baseline-bounds.y1)+gap, j))
        if not candidates:
            continue
        _, j = min(candidates)
        key = layout.source_id(lines[j], page_number)
        markup = image(decode_bitmap(block).tobytes('png'), '原文行内图标', display_rect=bounds,
                       source_images=[i], inline_line=lines[j])
        layout.inline_image_markup[key] = layout.inline_image_markup.get(key, '')+markup
        inline_bitmaps.add(i)

    events = [(line["bbox"][1], 0, index, line) for index, line in enumerate(lines)]
    events.extend((b["bbox"][1], 1, i, b) for i, b in enumerate(page.get_text("dict", sort=True)["blocks"]) if b["type"] == 1)
    events.extend((region.rect.y0, 2, i, region) for i, region in enumerate(regions) if region.kind == 'figure')
    for _, kind, index, value in sorted(events, key=lambda event:(event[0], event[1], event[2])):
        if kind == 1:
            if bitmap_regions[index] is not None or index in inline_bitmaps:
                # This bitmap is already part of the preserved diagram.
                continue
            result.append(flow.take())
            pixmap = decode_bitmap(value)
            result.append(image(pixmap.tobytes("png"), f"PDF 第 {page_number} 页插图",
                                display_rect=pymupdf.Rect(value["bbox"]), source_images=[index]))
            continue
        if kind == 2:
            region_index = index
        else:
            if index not in claimed:
                flow.feed(value)
                continue
            region_index = claimed[index]
        if region_index in emitted:
            continue
        region = regions[region_index]
        result.append(flow.take())
        if region.kind == "code":
            result.append(layout.render_code(page, region.rect, [lines[i] for i in region.lines]))
        elif region.kind == "table":
            result.append(render_grid(page, region, lines, layout))
        elif region.kind == "callout":
            panel = Flow(page, layout, anchors, in_panel=True)
            labels = []
            for i in region.lines:
                if i in region.labels:
                    prefix = layout.inline_image_markup.get(layout.source_id(lines[i], page_number), '')
                    labels.append(prefix+layout.source_line(lines[i], page_number))
                else:
                    panel.feed(lines[i])
            # Paint the cell containing the text. Some EPUB engines paint a
            # display:table div as a near-zero-width block behind inline spans.
            label_width = min(16, max((lines[i]['bbox'][2]-lines[i]['bbox'][0])/layout.body_size
                                      for i in region.labels)+1.6) if labels else 0
            title = (f'<table class="callout-label" style="width:{label_width:.3f}em"><tr><td style="background-color:{region.border}">'
                     f'{"".join(labels)}</td></tr></table>') if labels else ""
            result.append(f'<aside class="callout" style="background-color:{region.background};border-color:{region.border}">{title}{panel.take()}</aside>')
        else:
            # Only fully contained lines assigned to this graphic are removed
            # from flow. An intersecting paragraph or neighbouring heading is
            # never discarded on the strength of its block's top coordinate.
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=region.rect, alpha=False)
            source_images = [i for i, ri in bitmap_regions.items() if ri == region_index]
            result.append(image(pixmap.tobytes("png"), f"PDF 第 {page_number} 页图形", region, source_images=source_images))
        emitted.add(region_index)
    result.append(flow.take())
    return "\n".join(value for value in result if value), image_count
