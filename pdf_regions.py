"""Geometry-based regions shared by conversion and its content audit.

No page numbers, book titles, or source-specific phrases are used here.
White PDF paint rectangles are not evidence of a visible figure boundary.
"""
from dataclasses import dataclass, field
from statistics import median
import re

import pymupdf

from pdf_layout import code_regions, line_text, page_lines


@dataclass
class Region:
    kind: str
    rect: pymupdf.Rect
    lines: list[int] = field(default_factory=list)
    background: str = "#ffffff"
    border: str = "#888888"
    rows: list = field(default_factory=list)
    columns: list = field(default_factory=list)
    labels: list = field(default_factory=list)

    def record(self):
        return {"kind": self.kind, "bbox": list(self.rect), "lines": self.lines,
                "background": self.background, "border": self.border,
                "rows": self.rows, "columns": self.columns, "labels": self.labels}


def color_hex(color):
    if not color:
        return "#888888"
    return "#"+"".join(f"{round(max(0, min(1, value))*255):02x}" for value in color[:3])


def contained(outer, inner, fraction=.985):
    area = inner.get_area()
    return area > 0 and (outer & inner).get_area() / area >= fraction


def white_paint(drawing):
    return (drawing.get("fill") is not None and min(drawing["fill"]) > .995
            and drawing.get("color") is None)


def infer_grids(lines, occupied, unit, width):
    """Infer aligned short cells from repeated baselines and column centres."""
    bands = []
    # PDF block order can place a vertically centred spanning label before
    # rows physically above it. Row grouping must use baseline geometry.
    ordered = sorted(enumerate(lines), key=lambda item:(
        max(item[1]['spans'], key=lambda s:s['size'])['origin'][1], item[1]['bbox'][0]))
    for index, line in ordered:
        if index in occupied or line["bbox"][2]-line["bbox"][0] > width*.8:
            continue
        baseline = max(line["spans"], key=lambda s:s["size"])["origin"][1]
        if bands and abs(baseline-bands[-1]["baseline"]) < unit*.4:
            bands[-1]["lines"].append(index)
        else:
            bands.append({"baseline": baseline, "lines": [index]})
    groups = []
    for band in bands:
        if len(band["lines"]) < 3:
            continue
        cells = sorted(band["lines"], key=lambda i:lines[i]["bbox"][0])
        if any(lines[a]["bbox"][2] > lines[b]["bbox"][0]+unit*.25 for a, b in zip(cells, cells[1:])):
            continue
        centres = [(lines[i]["bbox"][0]+lines[i]["bbox"][2])/2 for i in cells]
        if (groups and len(centres) >= len(groups[-1]["centres"])*.6
                and band["baseline"]-groups[-1]["last"] < unit*3
                and abs(lines[cells[0]]["bbox"][0]-lines[groups[-1]["rows"][0][0]]["bbox"][0]) <= unit*5
                # A spanning category label or a variable-width first cell
                # may move one centre. The remaining repeated columns still
                # identify the same grid and must not lose its first rows.
                and sum(min(abs(a-b) for b in groups[-1]["centres"]) < unit*2.5
                        or any(lines[i]['bbox'][0] <= b <= lines[i]['bbox'][2] for b in groups[-1]['centres'])
                        for a, i in zip(centres, cells)) >= len(centres)*.75):
            groups[-1]["rows"].append(cells)
            groups[-1]["last"] = band["baseline"]
            if len(centres) > len(groups[-1]["centres"]):
                groups[-1]["centres"] = centres
        else:
            groups.append({"rows": [cells], "centres": centres, "last": band["baseline"]})
    result = []
    for group in groups:
        if len(group["rows"]) < 3:
            continue
        indices = [i for row in group["rows"] for i in row]
        total_chars = sum(len(s["text"]) for i in indices for s in lines[i]["spans"])
        math_chars = sum(len(s["text"]) for i in indices for s in lines[i]["spans"]
                         if re.search(r"newtx|txsy|symbol|math", s["font"], re.I))
        if math_chars > total_chars*.15:
            continue
        rect = pymupdf.Rect(lines[indices[0]]["bbox"])
        for i in indices[1:]:
            rect |= pymupdf.Rect(lines[i]["bbox"])
        extras = [i for i, line in enumerate(lines) if i not in indices and i not in occupied
                  and contained(rect, pymupdf.Rect(line['bbox']), .8)]
        if any(len(line_text(lines[i])) > 24 or max(s['size'] for s in lines[i]['spans']) > unit*1.2 for i in extras):
            continue
        for i in extras:
            y = lines[i]['spans'][0]['origin'][1]
            row = min(group['rows'], key=lambda row:abs(lines[row[0]]['spans'][0]['origin'][1]-y))
            row.append(i)
            row.sort(key=lambda j:lines[j]['bbox'][0])
            indices.append(i)
        full_rows = [row for row in group["rows"] if len(row) == len(group["centres"])]
        centres = [median((lines[row[column]]["bbox"][0]+lines[row[column]]["bbox"][2])/2 for row in full_rows)
                   for column in range(len(group["centres"]))]
        edges = [rect.x0]+[(a+b)/2 for a, b in zip(centres, centres[1:])]+[rect.x1]
        columns = [(b-a)/rect.width*100 for a, b in zip(edges, edges[1:])]
        rows = []
        valid = True
        for row in group['rows']:
            cells = []
            occupied_columns = set()
            for index in row:
                bounds = lines[index]['bbox']
                start = min(range(len(centres)), key=lambda c:abs(centres[c]-(bounds[0]+bounds[2])/2))
                covered = [c for c in range(len(centres)) if bounds[0] <= centres[c] <= bounds[2]]
                if covered:
                    start, stop = min(covered), max(covered)
                else:
                    stop = start
                if occupied_columns.intersection(range(start, stop+1)):
                    valid = False
                    break
                occupied_columns.update(range(start, stop+1))
                cells.append((index, start, stop-start+1))
            rows.append(cells)
        if valid:
            result.append(Region("table", rect, indices, rows=rows, columns=columns))
    return result


def detect_regions(page, layout=None):
    """Distinguish prose panels, code, and connected visible drawing groups."""
    lines = page_lines(page)
    sizes = [s["size"] for line in lines for s in line["spans"] if s["text"].strip()]
    unit = layout.body_size if layout else median(sizes) if sizes else 11
    drawings = page.get_drawings()
    regions = []
    for rect in code_regions(page):
        indices = [i for i, line in enumerate(lines) if any(
            rect.y0 <= s["origin"][1] <= rect.y1 and rect.x0-2*unit <= s["origin"][0] <= rect.x1
            for s in line["spans"])]
        regions.append(Region("code", rect, indices))

    panels = []
    for drawing in sorted(drawings, key=lambda d:d["rect"].get_area(), reverse=True):
        rect = pymupdf.Rect(drawing["rect"])
        if (white_paint(drawing) or rect.width < page.rect.width*.45 or rect.height < unit*1.5
                or rect.get_area() > page.rect.get_area()*.94
                or any(contained(r.rect, rect, .8) for r in regions+panels)):
            continue
        inside = [i for i, line in enumerate(lines) if contained(rect, pymupdf.Rect(line["bbox"]), .9)]
        if any(set(inside).intersection(region.lines) for region in regions if region.kind == "code"):
            continue
        long = [i for i in inside if lines[i]["bbox"][2]-lines[i]["bbox"][0] > rect.width*.55]
        prose = sum(len(line_text(lines[i])) for i in long)
        total = sum(len(line_text(lines[i])) for i in inside)
        if not inside or not long or prose < total*.48:
            continue
        # Thin frame edges and their light interior fills describe one panel.
        fills = [d for d in drawings if d["fill"]
                 and contained(rect, pymupdf.Rect(d["rect"]), .95)
                 and d["rect"].get_area() > rect.get_area()*.8]
        # Respect paint order: a white undercoat must not replace the coloured
        # label painted over it. Composite translucent fills over that base.
        background_rgb = (1, 1, 1)
        for fill in sorted(fills, key=lambda d:d.get('seqno', 0)):
            alpha = fill.get('fill_opacity', 1)
            background_rgb = tuple(alpha*v+(1-alpha)*base for v, base in zip(fill['fill'], background_rgb))
        background = color_hex(background_rgb) if fills else color_hex(drawing['fill']) if drawing.get('fill') else '#ffffff'
        border = color_hex(drawing.get("color") or drawing.get("fill"))
        # A short label tab immediately above the panel remains attached.
        labels = [i for i, line in enumerate(lines) if -unit <= rect.y0-line["bbox"][3] < unit
                  and rect.x0 <= line["bbox"][0] < rect.x0+rect.width*.3
                  and len(line_text(line).strip()) < 24
                  and any(d["fill"] and d["rect"].width < rect.width*.5
                          and d["rect"].height < unit*2
                          and contained(pymupdf.Rect(d["rect"])+(-1, -1, 1, 1), pymupdf.Rect(line["bbox"]), .9)
                          for d in drawings)]
        panels.append(Region("callout", rect, sorted(set(inside+labels)), background, border, labels=labels))
    regions.extend(panels)

    visible = []
    for drawing in drawings:
        rect = pymupdf.Rect(drawing["rect"])
        if white_paint(drawing) or rect.y1 < page.rect.height*.08 or rect.y0 > page.rect.height*.93:
            continue
        if drawing.get("fill_opacity") == 0 and drawing.get("stroke_opacity") in (None, 0):
            continue
        if any(contained(r.rect+(-unit, -unit, unit, unit), rect, .8) for r in regions if rect.get_area()):
            continue
        # Area-zero rules are retained for grouping, but a header rule is not.
        if rect.width > page.rect.width*.7 and rect.height < 1 and rect.y0 < page.rect.height*.1:
            continue
        visible.append(rect)

    # Vertical overlap joins diagrams with disconnected boxes / arrows. It
    # avoids a page-spanning white background merging unrelated body content.
    groups = []
    for rect in sorted(visible, key=lambda r:r.y0):
        if groups and rect.y0 <= groups[-1]["rect"].y1+unit*.9:
            groups[-1]["rect"] |= rect
            groups[-1]["parts"] += 1
        else:
            groups.append({"rect": pymupdf.Rect(rect), "parts": 1})
    occupied = {i for r in regions for i in r.lines}
    for group in groups:
        rect = group["rect"]
        if rect.height < unit*3 or rect.width < page.rect.width*.2 or group["parts"] < 3:
            continue
        rect = (rect+(-2, -2, 2, 2)) & page.rect
        indices = []
        for i, line in enumerate(lines):
            if i in occupied:
                continue
            bounds = pymupdf.Rect(line["bbox"])
            if not contained(rect, bounds, .96):
                continue
            if layout and layout.typography(line, page.number+1)["role"] in ("heading", "running_header", "running_footer"):
                continue
            indices.append(i)
            rect |= bounds+(-1, -1, 1, 1)
        # A chart may have all labels outside its paths. It is still a figure
        # even before nearby axis text is attached below.
        regions.append(Region("figure", rect, indices))
        occupied.update(indices)

    # Bitmaps and vector paths can be pieces of the same illustration (for
    # example a tree beside several probability plots). Join adjacent pieces
    # in their source coordinates instead of stacking their separate assets.
    bitmap_bounds = [pymupdf.Rect(b['bbox']) for b in page.get_text('dict', sort=True)['blocks']
                     if b['type'] == 1 and pymupdf.Rect(b['bbox']).width > unit*2
                     and pymupdf.Rect(b['bbox']).height > unit*2
                     and pymupdf.Rect(b['bbox']).get_area() < page.rect.get_area()*.8]
    def neighbours(a, b):
        vertical = min(a.y1, b.y1)-max(a.y0, b.y0)
        horizontal = min(a.x1, b.x1)-max(a.x0, b.x0)
        xgap = max(a.x0-b.x1, b.x0-a.x1, 0)
        ygap = max(a.y0-b.y1, b.y0-a.y1, 0)
        return (vertical > min(a.height, b.height)*.4 and xgap <= unit*2
                or horizontal > min(a.width, b.width)*.4 and ygap <= unit)
    def joinable(union, source_indices):
        for region in regions:
            if region.kind != 'figure' and (union & region.rect).get_area() > unit*unit:
                return False
        for j, line in enumerate(lines):
            if j in source_indices or not contained(union, pymupdf.Rect(line['bbox']), .95):
                continue
            text = line_text(line).strip()
            if (layout and layout.typography(line, page.number+1)['role'] in ('heading', 'running_header', 'running_footer')
                    or len(text) > 35 or len(re.findall(r'[A-Za-z]+', text)) >= 7):
                return False
        return True
    changed = True
    while changed:
        changed = False
        for bitmap in bitmap_bounds:
            if any(r.kind == 'figure' and contained(r.rect, bitmap) for r in regions):
                continue
            for region in regions:
                if region.kind != 'figure' or not neighbours(region.rect, bitmap):
                    continue
                union = region.rect | bitmap
                if not joinable(union, set(region.lines)):
                    continue
                region.rect = union+(-1, -1, 1, 1)
                occupied = {j for r in regions for j in r.lines}
                region.lines.extend(j for j, line in enumerate(lines) if j not in occupied
                                    and contained(region.rect, pymupdf.Rect(line['bbox']), .98))
                changed = True
                break
    # A band containing only raster panels still needs a shared layout region.
    free = [b for b in bitmap_bounds if not any(r.kind == 'figure' and contained(r.rect, b) for r in regions)]
    while free:
        members = [free.pop(0)]
        union = pymupdf.Rect(members[0])
        for bitmap in list(free):
            if neighbours(union, bitmap) and joinable(union | bitmap, set()):
                members.append(bitmap);union |= bitmap;free.remove(bitmap)
        if len(members) > 1:
            occupied = {j for r in regions for j in r.lines}
            indices = [j for j, line in enumerate(lines) if j not in occupied
                       and contained(union, pymupdf.Rect(line['bbox']), .98)]
            regions.append(Region('figure', union+(-1, -1, 1, 1), indices))

    # Display mathematics has geometric relations that normal paragraph flow
    # cannot express. Preserve only non-prose math blocks, never their nearby
    # explanatory paragraphs, as local formula artwork.
    candidates = []
    math_font = re.compile(r"newtx|txsy|txmi|symbol|math|cmsy|cmex|stix", re.I)
    occupied = {i for region in regions for i in region.lines}
    barriers = []
    for i, line in enumerate(lines):
        text = line_text(line)
        prose = (bool(re.search(r'[\u4e00-\u9fff]', text)) and line['bbox'][2]-line['bbox'][0] > page.rect.width*.35)
        prose = prose or (len(re.findall(r'[A-Za-z]+', text)) >= 7
                          and not any(math_font.search(s['font']) for s in line['spans']))
        if i not in occupied and prose:
            barriers.append(line)
    numbered_bands = set()
    for i, line in enumerate(lines):
        if (i in occupied or line['bbox'][2] < page.rect.width*.7
                or not re.search(r'\(\d+(?:\.\d+)+[a-z]?\)\s*$', line_text(line))):
            continue
        baseline = line['spans'][-1]['origin'][1]
        if any(b['bbox'][1] <= baseline <= b['bbox'][3] for b in barriers):
            continue
        top = max((b['bbox'][3] for b in barriers if b['bbox'][3] < baseline), default=page.rect.height*.08)
        bottom = min((b['bbox'][1] for b in barriers if b['bbox'][1] > baseline), default=page.rect.height*.92)
        # A figure or panel is a physical boundary too. Omitting it here can
        # make a formula crop span across a separately preserved illustration.
        top = max([top]+[r.rect.y1 for r in regions if r.rect.y1 < baseline])
        bottom = min([bottom]+[r.rect.y0 for r in regions if r.rect.y0 > baseline])
        indices = [j for j, value in enumerate(lines) if j not in occupied
                   and value['bbox'][1] >= top and value['bbox'][3] <= bottom
                   and line_text(value).strip()
                   and (not layout or layout.typography(value, page.number+1)['role'] == 'body')]
        key = tuple(indices)
        if not indices or key in numbered_bands:
            continue
        numbered_bands.add(key)
        rect = pymupdf.Rect(lines[indices[0]]['bbox'])
        for j in indices[1:]:
            rect |= pymupdf.Rect(lines[j]['bbox'])
        regions.append(Region('formula', (rect+(-1, -1, 1, 1)) & page.rect, indices))
        occupied.update(indices)
    for block in page.get_text("dict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue
        text = "".join(line_text(line) for line in block["lines"])
        spans = [s for line in block["lines"] for s in line["spans"]]
        total = sum(len(s["text"].strip()) for s in spans)
        math = sum(len(s["text"].strip()) for s in spans if math_font.search(s["font"]))
        if total < 4 or math < max(2, total*.2) or re.search(r"[\u4e00-\u9fff]", text):
            continue
        rect = pymupdf.Rect(block["bbox"])+(-1, -1, 1, 1)
        if any(r.kind == 'figure' and contained(r.rect+(-unit*3, -unit*3, unit*3, unit*3), rect, .9)
               for r in regions):
            # Numeric axis ticks must be attached to their chart, not mistaken
            # for independent equations before the nearby-label pass.
            continue
        if any((re.search(r'[\u4e00-\u9fff]', line_text(line)) or len(re.findall(r'[A-Za-z]+', line_text(line))) >= 7)
               and line['bbox'][2]-line['bbox'][0] > page.rect.width*.3
               and rect.y0 <= line['spans'][0]['origin'][1] <= rect.y1
               and (line['bbox'][0] >= rect.x1-2 or line['bbox'][2] <= rect.x0+2) for line in lines):
            # This is an inline math fragment next to prose, not a displayed
            # equation. Preserve it in the same paragraph rather than a crop.
            continue
        if any(contained(r.rect, rect, .6) for r in regions):
            continue
        if candidates and rect.y0 <= candidates[-1].y1+unit*.5:
            candidates[-1] |= rect
        else:
            candidates.append(rect)
    occupied = {i for r in regions for i in r.lines}
    for rect in candidates:
        indices = [i for i, line in enumerate(lines) if i not in occupied
                   and line["bbox"][1] >= rect.y0-unit*.2 and line["bbox"][3] <= rect.y1+unit*.2
                   and not re.search(r"[\u4e00-\u9fff]", line_text(line))
                   and (not layout or layout.typography(line, page.number+1)["role"] == "body")]
        if not indices:
            continue
        for i in indices:
            rect |= pymupdf.Rect(lines[i]["bbox"])+(-1, -1, 1, 1)
        if any(i not in indices and i not in occupied
               and (rect & pymupdf.Rect(line["bbox"])).get_area() > 1
               and re.search(r"[\u4e00-\u9fff]", line_text(line)) for i, line in enumerate(lines)):
            continue
        regions.append(Region("formula", rect & page.rect, indices))
        occupied.update(indices)
    for region in infer_grids(lines, occupied, unit, page.rect.width):
        regions.append(region)
        occupied.update(region.lines)
    base_bounds = {id(region): pymupdf.Rect(region.rect) for region in regions}
    def distance(a, b):
        dx = max(a.x0-b.x1, b.x0-a.x1, 0)
        dy = max(a.y0-b.y1, b.y0-a.y1, 0)
        return (dx*dx+dy*dy)**.5
    for region in regions:
        if region.kind not in ("figure", "formula"):
            continue
        for block in page.get_text("dict", sort=True)["blocks"]:
            if block["type"] == 1 and contained(region.rect, pymupdf.Rect(block["bbox"]), .7):
                region.rect |= pymupdf.Rect(block["bbox"])+(-1, -1, 1, 1)
        region.rect &= page.rect
        # Axis ticks and short legends can sit just outside the drawn paths.
        # Attach only small text with no intervening normal-size body line.
        claimed_elsewhere = {i for other in regions if other is not region for i in other.lines}
        for i, line in enumerate(lines):
            if i in region.lines or i in claimed_elsewhere:
                continue
            size = max(s['size'] for s in line['spans'])
            bounds = pymupdf.Rect(line['bbox'])
            near = region.rect+(-unit*3, -unit*3, unit*3, unit*3)
            if size > unit*.9 or not contained(near, bounds, .98) or len(line_text(line)) > 100:
                continue
            nearest = min(distance(bounds, base_bounds[id(other)]) for other in regions
                          if other.kind in ('figure', 'formula'))
            if distance(bounds, base_bounds[id(region)]) > nearest+.1:
                continue
            if layout and layout.typography(line, page.number+1)['role'] != 'body':
                continue
            if any(max(s['size'] for s in other['spans']) >= unit*.95
                   and ((region.rect.y1 < other['bbox'][1] < bounds.y0)
                        or (bounds.y1 < other['bbox'][3] < region.rect.y0)) for other in lines):
                continue
            region.lines.append(i)
            region.rect |= bounds+(-1, -1, 1, 1)
        region.lines.sort()
        # Disconnected output nodes / icons may sit below the last vector path.
        # Keep nearby small bitmaps with their diagram instead of stacking each
        # square or icon as an independent picture in the reading flow.
        for block in page.get_text('dict', sort=True)['blocks']:
            if block['type'] != 1:
                continue
            bounds = pymupdf.Rect(block['bbox'])
            if (bounds.width > region.rect.width*.3 or bounds.height > unit*3
                    or not contained(region.rect+(-unit, -unit*3, unit, unit*3), bounds, .98)):
                continue
            if any(max(s['size'] for s in other['spans']) >= unit*.95
                   and ((region.rect.y1 < other['bbox'][1] < bounds.y0)
                        or (bounds.y1 < other['bbox'][3] < region.rect.y0)) for other in lines):
                continue
            region.rect |= bounds+(-1, -1, 1, 1)
    # Expanded labels / bitmap bounds can reveal that two drawing groups are
    # one composite illustration. Emit their union once, rather than painting
    # the shared pixels twice. Ordinary prose between groups blocks merging.
    changed = True
    while changed:
        changed = False
        for i, first in enumerate(regions):
            if first.kind != 'figure':
                continue
            for second in regions[i+1:]:
                if second.kind != 'figure':
                    continue
                overlap = first.rect & second.rect
                if (overlap.width <= 3 or overlap.height <= 3
                        or overlap.get_area() <= min(first.rect.get_area(), second.rect.get_area())*.1):
                    continue
                union = first.rect | second.rect
                claimed = {j for region in regions for j in region.lines}
                extras = [j for j, line in enumerate(lines) if j not in claimed
                          and contained(union, pymupdf.Rect(line['bbox']), .98)]
                def prose_between(j):
                    line = lines[j]
                    text = line_text(line).strip()
                    caption = re.match(r'^(?:图|表|Figure|Fig\.?|Table)\s*\d|^\([a-z]\)', text, re.I)
                    heading = layout and layout.typography(line, page.number+1)['role'] == 'heading'
                    return heading or (not caption and max(s['size'] for s in line['spans']) >= unit*.95
                                       and line['bbox'][2]-line['bbox'][0] > page.rect.width*.4)
                if any(prose_between(j) for j in extras):
                    continue
                first.rect = union
                first.lines = sorted(set(first.lines+second.lines+extras))
                regions.remove(second)
                changed = True
                break
            if changed:
                break
    return sorted(regions, key=lambda r:(min(r.lines) if r.lines else 10**9, r.rect.y0))
