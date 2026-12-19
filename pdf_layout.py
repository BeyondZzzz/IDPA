"""Preserve PDF spans and infer repeated two-column relationships.

This module keeps geometry as evidence; an inferred table is not claimed to be
an actual table object stored in the source PDF.
"""

from collections import Counter
from html import escape
from io import BytesIO
from statistics import median
import re

import pymupdf
from ebooklib import epub
from fontTools.cffLib import CFFFontSet
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.basePen import NullPen
from fontTools.ttLib import TTFont, newTable
from fontTools.agl import toUnicode
from fontTools.encodings.StandardEncoding import StandardEncoding


def unicode_cmap(data):
    """Read PDF bfchar/bfrange mappings, including UTF-16 surrogate pairs."""
    text = data.decode("latin1")
    mapping = {}
    def decode(value):
        return bytes.fromhex(value).decode("utf-16-be")
    for section in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for source, target in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", section):
            value = decode(target)
            if len(value) == 1:
                mapping[int(source, 16)] = ord(value)
    for section in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for start, end, target, array in re.findall(
            r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^]]+)\])", section
        ):
            values = re.findall(r"<([0-9A-Fa-f]+)>", array) if array else []
            for offset, source in enumerate(range(int(start,16), int(end,16)+1)):
                value = values[offset] if values else f"{int(target,16)+offset:0{len(target)}x}"
                decoded = decode(value)
                if len(decoded) == 1:
                    mapping[source] = ord(decoded)
    return mapping


def line_text(line):
    return "".join(span["text"] for span in line["spans"])


def line_separator(previous, current, same_row):
    """Use font evidence to avoid inserting spaces inside wrapped identifiers."""
    before = [s for s in previous["spans"] if s["text"].strip()]
    after = [s for s in current["spans"] if s["text"].strip()]
    if not same_row and before and after and before[-1]["flags"] & 8 and after[0]["flags"] & 8:
        return ""
    left, right = "".join(s["text"] for s in before).rstrip(), "".join(s["text"] for s in after).lstrip()
    return " " if same_row or (left and right and left[-1].isascii() and left[-1].isalnum()
                               and right[0].isascii() and right[0].isalnum()) else ""


def breakable_text(text, monospace=False):
    """Add break opportunities without inserting characters into source text.

    Some EPUB engines ignore wbr/overflow-wrap for quoted words and code.
    A zero-size decorative image is a compatible inline word boundary; it has
    empty alternative text and contributes no copied or audited characters.
    """
    eligible = monospace or len(text) >= 24 or re.fullmatch(r'[“”，、‘’]+', text)
    if not eligible:
        return escape(text)
    positions = {m.end() for m in re.finditer(r'[_./()\[\]{},=:;，、”’]|(?<=[a-z])(?=[A-Z])', text)}
    for run in re.finditer(r'[A-Za-z0-9]{17,}', text):
        positions.update(range(run.start()+16, run.end(), 16))
    positions = sorted(p for p in positions if 0 < p < len(text))
    if not positions:
        return escape(text)
    boundary = '<img class="layout-break" src="images/layout-break.png" width="0" height="0" style="width:0;height:0" alt="" role="presentation" aria-hidden="true"/>'
    result = []
    start = 0
    for end in positions:
        result.extend((escape(text[start:end]), boundary))
        start = end
    result.append(escape(text[start:]))
    return ''.join(result)


def page_lines(page):
    return [line for block in page.get_text("dict", sort=True)["blocks"]
            if block["type"] == 0 for line in block["lines"]]


def code_regions(page):
    """Recognize code panels from filled boxes plus repeated monospace text."""
    lines = page_lines(page)
    regions = []
    for drawing in page.get_drawings():
        rect = pymupdf.Rect(drawing["rect"])
        if drawing["fill"] is None or rect.width < page.rect.width * .4 or rect.height < 35:
            continue
        spans = [s for l in lines for s in l["spans"]
                 if rect.contains(pymupdf.Point(s["origin"]))]
        mono = [s for s in spans if s["flags"] & 8]
        if len({round(s["origin"][1]) for s in mono}) < 3:
            continue
        if sum(len(s["text"]) for s in mono) < sum(len(s["text"]) for s in spans) * .4:
            continue
        if not any((rect & prior).get_area() > rect.get_area() * .8 for prior in regions):
            regions.append(rect)
    # A code listing need not have a filled background. Do not merge an inline
    # identifier in prose into a block: require consecutive predominantly mono
    # lines, with their original spacing and indentation retained.
    groups = []
    for line in lines:
        spans = [s for s in line["spans"] if s["text"].strip()]
        total = sum(len(s["text"].strip()) for s in spans)
        mono = sum(len(s["text"].strip()) for s in spans if s["flags"] & 8)
        rect = pymupdf.Rect(line["bbox"])
        if total < 4 or mono < total*.8 or any((rect & prior).get_area() > rect.get_area()*.7 for prior in regions):
            continue
        size = max(s["size"] for s in spans)
        if groups and 0 <= rect.y0-groups[-1][-1]["bbox"][3] < size*1.4:
            groups[-1].append(line)
        else:
            groups.append([line])
    for group in groups:
        if len(group) < 2:
            continue
        rect = pymupdf.Rect(group[0]["bbox"])
        for line in group[1:]:
            rect |= pymupdf.Rect(line["bbox"])
        regions.append(rect+(-1, -1, 1, 1))
    return regions


def infer_pairs(lines):
    """Infer a borderless pair list from repeated left edges, at any scale."""
    if len(lines) < 12:
        return None
    size = median(max(s["size"] for s in line["spans"]) for line in lines)
    clusters = []
    for line in sorted(lines, key=lambda item: item["bbox"][0]):
        x = line["bbox"][0]
        if not clusters or x - median(l["bbox"][0] for l in clusters[-1]) > size * 0.6:
            clusters.append([])
        clusters[-1].append(line)
    repeated = [c for c in clusters if len(c) >= 6]
    candidates = []
    for left in repeated:
        for right in repeated:
            lx = median(l["bbox"][0] for l in left)
            rx = median(l["bbox"][0] for l in right)
            if rx - lx < size * 4 or median(len(line_text(l)) for l in left) > 18:
                continue
            # A normal paragraph's two alternating indentation levels are too
            # close; a label column and a definition column are widely spaced.
            alignment = sum(any(abs(l["bbox"][1] - r["bbox"][1]) < size for l in left)
                            for r in right)
            if alignment >= len(right) * 0.75:
                candidates.append((alignment, lx, rx, left, right))
    if not candidates:
        return None
    _, lx, rx, left, right = max(candidates, key=lambda item: item[0])
    region_top = min(l["bbox"][1] for l in left + right)
    left = [l for l in lines if lx - size <= l["bbox"][0] < rx - size
            and l["bbox"][1] >= region_top - size * .5]
    right = sorted(right, key=lambda l: l["bbox"][1])
    centers = [(l["bbox"][1] + l["bbox"][3]) / 2 for l in right]
    gaps = [b - a for a, b in zip(centers, centers[1:]) if b > a]
    tolerance = median(gaps) * 0.7 if gaps else size
    rows = [{"labels": [], "meaning": line} for line in right]
    for line in left:
        center = (line["bbox"][1] + line["bbox"][3]) / 2
        index = min(range(len(centers)), key=lambda i: abs(centers[i] - center))
        if abs(centers[index] - center) > tolerance:
            return None
        rows[index]["labels"].append(line)
    if any(not row["labels"] for row in rows):
        return None
    consumed = {id(l) for l in left + right}
    remaining = [l for l in lines if id(l) not in consumed]
    # Only accept whole regions with headings above. Ambiguous mixed layouts
    # stay on the ordinary flow path instead of silently dropping content.
    top = min(l["bbox"][1] for l in left + right)
    if any(l["bbox"][3] > top for l in remaining):
        return None
    return {"rows": rows, "headings": remaining, "left": lx, "right": rx}


class LayoutContext:
    def __init__(self, document, book):
        self.fonts = {}
        self.char_maps = {}
        self.warnings = []
        self.pages = []
        pixel = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 1, 1), False)
        pixel.clear_with(255)
        book.add_item(epub.EpubItem(uid='layout-break', file_name='images/layout-break.png',
                                   media_type='image/png', content=pixel.tobytes('png')))
        traces = {}
        for number, page in enumerate(document, 1):
            self.pages.append({"page": number, "width": page.rect.width,
                               "height": page.rect.height, "lines": page_lines(page),
                               "images": [{"index": i, "bbox": list(b["bbox"]), "width": b["width"], "height": b["height"]}
                                          for i, b in enumerate(page.get_text("dict", sort=True)["blocks"]) if b["type"] == 1]})
            for trace in page.get_texttrace():
                cmap = traces.setdefault(trace["font"], {})
                for code, glyph, *_ in trace["chars"]:
                    if glyph >= 0:
                        cmap.setdefault(code, glyph)
        font_resources = {}
        for page in document:
            for xref, *rest in page.get_fonts(full=True):
                name = re.sub(r"^[A-Z]{6}\+", "", rest[2]).removesuffix("-Identity-H")
                font_resources.setdefault(name, xref)
        css = []
        for index, (name, cmap) in enumerate(traces.items()):
            xref = font_resources.get(name)
            if xref is None:
                self.warnings.append(f"No embedded font for {name}")
                continue
            try:
                _, ext, _, data = document.extract_font(xref)
                family = f"pdf-font-{index}"
                replacements = {}
                clean_cmap = {}
                for code, glyph in cmap.items():
                    output = code if code >= 32 and code <= 0x10FFFF else 0xF0000 + glyph
                    replacements[code] = output
                    clean_cmap[output] = glyph
                if ext in ("cff", "cid"):
                    data, replacements = self._open_type(data, document, xref, family)
                elif ext in ("ttf", "otf"):
                    font = TTFont(BytesIO(data))
                    builder = FontBuilder(font=font)
                    order = font.getGlyphOrder()
                    builder.setupCharacterMap({code: order[gid] for code, gid in clean_cmap.items()
                                               if gid < len(order)})
                    builder.setupPost()
                    buffer = BytesIO()
                    font.save(buffer)
                    data = buffer.getvalue()
                elif ext not in ("ttf", "otf"):
                    raise ValueError(f"Unsupported embedded font format: {ext}")
                self.fonts[name] = family
                self.char_maps[name] = replacements
                output_ext = "ttf" if ext == "ttf" else "otf"
                font_file = f"fonts/{family}.{output_ext}"
                book.add_item(epub.EpubItem(
                    uid=family, file_name=font_file,
                    media_type=f"font/{output_ext}", content=data))
                css.append(f'@font-face{{font-family:"{family}";src:url("../{font_file}");}}')
            except Exception as error:
                self.warnings.append(f"Font {name}: {error}")
        self.font_css = "\n".join(css).encode("utf-8")
        sizes = Counter(round(s["size"], 1) for p in self.pages for l in p["lines"]
                        for s in l["spans"] for _ in s["text"])
        self.body_size = sizes.most_common(1)[0][0] if sizes else 11
        top_labels = Counter(key for p in self.pages for key in {
            (re.sub(r"\s+", "", line_text(line)), round(max(s["size"] for s in line["spans"]), 1),
             any(s["flags"] & 16 or "bold" in s["font"].lower() for s in line["spans"]))
            for line in p["lines"] if line["bbox"][3] < p["height"] * .08
        })
        self.running_header_styles = {key for key, count in top_labels.items() if count >= 2}
        self.running_headers = {key[0] for key in self.running_header_styles}
        self.heading_titles = set()
        self.footer_lines = set()
        number_groups = {}
        for page in self.pages:
            for index, line in enumerate(page["lines"]):
                text = line_text(line).strip()
                if (not text.isdecimal() or len(text) > 5
                        or line["bbox"][1] < page["height"]*.88):
                    continue
                x = (line["bbox"][0]+line["bbox"][2])/2/page["width"]
                y = line["bbox"][1]/page["height"]
                key = (round(x*20), round(y*50), round(max(s["size"] for s in line["spans"]), 1))
                number_groups.setdefault(key, []).append((page["page"], index, int(text)))
        for members in number_groups.values():
            offsets = Counter(page-number for page, _, number in members)
            if len({p for p, _, _ in members}) >= 2 and offsets.most_common(1)[0][1] >= max(2, len(members)*.6):
                offsets = {offset for offset, count in offsets.items() if count >= 2}
                self.footer_lines.update((page, index) for page, index, number in members if page-number in offsets)
        bottom_labels = Counter(key for p in self.pages for key in {
            (re.sub(r"\s+", "", line_text(line)), round(max(s["size"] for s in line["spans"]), 1))
            for line in p["lines"] if line["bbox"][1] > p["height"]*.92 and not line_text(line).strip().isdecimal()
        })
        self.running_footer_styles = {key for key, count in bottom_labels.items() if count >= 3}
        self._line_indices = [{self.line_key(line): index for index, line in enumerate(p["lines"])} for p in self.pages]
        self.region_records = {}
        self.page_audits = []

    @staticmethod
    def line_key(line):
        return (tuple(round(value, 3) for value in line["bbox"]), line_text(line))

    def source_id(self, line, page_number):
        # Overprinted PDF labels can have identical geometry and text. Their
        # original line instances still need distinct audit identifiers.
        index = next((i for i, value in enumerate(self.pages[page_number-1]["lines"]) if value is line), None)
        if index is None:
            index = next((i for i, value in enumerate(self.pages[page_number-1]["lines"])
                          if self.line_key(value) == self.line_key(line)), None)
        return f"p{page_number}-l{index}" if index is not None else ""

    def source_line(self, line, page_number):
        source = self.source_id(line, page_number)
        return f'<span id="{source}" data-source-line="{source}">{self.line(line)}</span>'

    def typography(self, line, page_number):
        page = self.pages[page_number - 1]
        x0, y0, x1, y1 = line["bbox"]
        spans = line["spans"]
        text = line_text(line).strip()
        normal = re.sub(r"\s+", "", text)
        size = max(s["size"] for s in spans)
        bold = any(s["flags"] & 16 or "bold" in s["font"].lower() for s in spans)
        body = [l for l in page["lines"] if l["bbox"][2]-l["bbox"][0] > page["width"]*.5
                and abs(max(s["size"] for s in l["spans"])-self.body_size) < self.body_size*.12]
        left = min(l["bbox"][0] for l in body) if body else page["width"]*.11
        right = max(l["bbox"][2] for l in body) if body else page["width"]*.89
        center_error = abs((x0+x1-left-right)/2) / max(right-left, 1)
        page_center_error = abs((x0+x1)/2-page["width"]/2)/page["width"]
        alignment = "left" if abs(x0-left) < size else "center" if center_error < .04 or page_center_error < .025 else "right" if abs(x1-right)<size else "left"
        header = y1 < page["height"]*.08 and normal in self.running_headers
        if hasattr(self, "running_header_styles"):
            header = header and (normal, round(size, 1), bold) in self.running_header_styles
        # Repetition alone is not enough to delete a prominent slide/chapter
        # title. Ambiguous large or bold headings stay in the reading content.
        header = header and size <= self.body_size*1.15 and not (bold and size > self.body_size*1.03)
        index = self._line_indices[page_number-1].get(self.line_key(line)) if hasattr(self, "_line_indices") else None
        footer = ((page_number, index) in getattr(self, "footer_lines", set())
                  or (y0 > page["height"]*.92 and (normal, round(size, 1)) in getattr(self, "running_footer_styles", set())))
        numbered = re.match(r"^\d+(?:\.\d+){1,3}\s+\S", text)
        mono = sum(len(s["text"]) for s in spans if s["flags"] & 8) > len(text)*.4
        heading = not header and not footer and not mono and (
            normal in self.heading_titles
            or (bold and numbered and size >= self.body_size*.98)
            or (bold and size >= self.body_size*1.4)
            or size >= self.body_size*1.8
        )
        level = None
        if heading:
            if numbered:
                level = min(4, numbered.group().split()[0].count(".")+1)
            else:
                level = 1 if size >= self.body_size*1.45 else 2
        return {"role": "running_header" if header else "running_footer" if footer else "heading" if heading else "body",
                "level": level, "alignment": alignment, "font_size": size,
                "size_ratio": size/self.body_size, "bold": bold,
                "left_offset_em": (x0-left)/size, "center_error": center_error,
                "page_center_error": page_center_error,
                "bbox": list(line["bbox"])}

    def render_code(self, page, rect, source_lines=None):
        spans = [s for l in page_lines(page) for s in l["spans"]
                 if rect.y0 <= s["origin"][1] <= rect.y1
                 and rect.x0-self.body_size*2 <= s["origin"][0] <= rect.x1]
        mono = [s for s in spans if s["flags"] & 8]
        size = median(s["size"] for s in mono)
        advance = median((s["bbox"][2]-s["bbox"][0])/len(s["text"]) for s in mono if s["text"])
        left = min(s["origin"][0] for s in mono)
        rows = []
        for span in sorted(spans, key=lambda s: (s["origin"][1],s["origin"][0])):
            if not rows or abs(span["origin"][1]-rows[-1][0]["origin"][1]) > size*.35:
                rows.append([])
            rows[-1].append(span)
        output = []
        for row in rows:
            numbers = [s for s in row if s["origin"][0] < left-1 and s["text"].strip().isdigit()]
            cursor = 0
            markup = []
            if numbers:
                markup.append('<span class="code-number">' + escape("".join(s["text"] for s in numbers)) + '</span> ')
            for span in sorted(row, key=lambda s:s["origin"][0]):
                if span in numbers:
                    continue
                column = max(0,round((span["origin"][0]-left)/advance))
                markup.append(" " * max(0,column-cursor) + self.span(span, base_size=size))
                cursor = max(cursor,round((span["bbox"][2]-left)/advance))
            output.append("".join(markup))
        family = self.fonts.get(mono[0]["font"], "monospace")
        ids = " ".join(self.source_id(line, page.number+1) for line in (source_lines or []))
        return (f'<pre class="code-block" data-source-lines="{ids}" style="font-size:{size/self.body_size:.4f}em;font-family:{family}"><code>'
                + "\n".join(output) + '</code></pre>')

    @staticmethod
    def _open_type(data, document, xref, family):
        cff = CFFFontSet()
        cff.decompile(BytesIO(data), None)
        top = cff[cff.fontNames[0]]
        kind, value = document.xref_get_key(xref, "ToUnicode")
        source_map = unicode_cmap(document.xref_stream(int(value.split()[0]))) if kind == "xref" else {}
        glyph_map = {}
        replacements = {}
        if hasattr(top, "ROS"):
            system = None
            if not source_map:
                registry, ordering, _ = top.ROS
                system = pymupdf.mupdf.pdf_load_system_cmap(f"{registry}-{ordering}-UCS2")
            for glyph in top.charset[1:]:
                cid = int(glyph.removeprefix("cid"))
                code = source_map.get(cid) if source_map else pymupdf.mupdf.pdf_lookup_cmap(system, cid)
                if code and code <= 0x10FFFF:
                    glyph_map[code] = glyph
        else:
            encoding = top.Encoding if isinstance(top.Encoding, list) else list(StandardEncoding)
            kind, enc = document.xref_get_key(xref, "Encoding")
            if kind == "xref":
                enc = document.xref_object(int(enc.split()[0]))
            if "WinAnsiEncoding" in enc:
                # Source code to glyph name through Unicode, then the CFF charset.
                names = {toUnicode(name): name for name in top.charset if toUnicode(name)}
                encoding = [names.get(bytes([code]).decode("cp1252",errors="replace"), ".notdef")
                            for code in range(256)]
            differences = re.search(r"/Differences\s*\[([^]]+)\]", enc)
            if differences:
                cursor = 0
                for token in re.findall(r"/[^\s/]+|\d+", differences.group(1)):
                    if token.startswith("/"):
                        encoding[cursor] = token[1:]
                        cursor += 1
                    else:
                        cursor = int(token)
            for code, glyph in enumerate(encoding):
                if glyph == ".notdef" or glyph not in top.charset:
                    continue
                unicode_value = source_map.get(code)
                if unicode_value is None:
                    value = toUnicode(glyph)
                    unicode_value = ord(value) if len(value) == 1 else code
                output = unicode_value if unicode_value >= 32 else 0xF0000 + code
                replacements[unicode_value] = output
                glyph_map[output] = glyph
        if not glyph_map:
            raise ValueError("No reliable PDF character-to-glyph map")
        units = round(1 / top.FontMatrix[0])
        builder = FontBuilder(units, isTTF=False)
        builder.setupGlyphOrder(top.charset)
        builder.setupCharacterMap(glyph_map)
        metrics = {}
        for name in top.charset:
            charstring = top.CharStrings[name]
            charstring.draw(NullPen())
            metrics[name] = (round(charstring.width), 0)
        builder.setupHorizontalMetrics(metrics)
        builder.setupHorizontalHeader(ascent=round(units * .8), descent=-round(units * .2))
        builder.setupNameTable({"familyName": family, "styleName": "Regular",
                                "uniqueFontIdentifier": family, "fullName": family,
                                "psName": family})
        builder.setupOS2(sTypoAscender=round(units*.8), sTypoDescender=-round(units*.2),
                        usWinAscent=round(units*1.1), usWinDescent=round(units*.3))
        builder.setupPost()
        cff.otFont = builder.font
        builder.font.sfntVersion = "OTTO"
        builder.font["CFF "] = newTable("CFF ")
        builder.font["CFF "].cff = cff
        buffer = BytesIO()
        builder.font.save(buffer)
        # Reopen to catch invalid cmap / font-container construction early.
        TTFont(BytesIO(buffer.getvalue()))
        return buffer.getvalue(), replacements

    def span(self, span, base_size=None):
        replacements = self.char_maps.get(span["font"], {})
        text = "".join(chr(replacements.get(ord(c), ord(c))) for c in span["text"])
        text = "".join(c for c in text if ord(c) >= 32 or c in "\n\t")
        style = [f'font-size:{span["size"]/(base_size or self.body_size):.4f}em']
        if span["font"] in self.fonts:
            style.append(f'font-family:{self.fonts[span["font"]]}')
        else:
            if span["flags"] & 2:
                style.append("font-style:italic")
            if span["flags"] & 16:
                style.append("font-weight:bold")
        if span.get("color"):
            style.append(f'color:#{span["color"]:06x}')
        return f'<span style="{";".join(style)}">{breakable_text(text, bool(span["flags"] & 8))}</span>'

    def line(self, line):
        spans = line["spans"]
        base = max(spans, key=lambda s: s["size"])["origin"][1]
        output = []
        previous = None
        for span in spans:
            markup = self.span(span)
            if previous is not None and abs(span['origin'][1]-previous['origin'][1]) < span['size']*.25:
                gap = span['bbox'][0]-previous['bbox'][2]
                if gap > span['size']*.55:
                    markup = f'<span style="margin-left:{gap/self.body_size:.4f}em">{markup}</span>'
            delta = span["origin"][1] - base
            if abs(delta) > max(s["size"] for s in spans) * .2:
                tag = "sup" if delta < 0 else "sub"
                markup = f'<{tag} style="font-size:1em">{markup}</{tag}>'
            output.append(markup)
            previous = span
        return "".join(output)

    def positioned_label(self, lines):
        # Basic EPUB engines do not reliably implement absolutely positioned
        # inline boxes. Sup/sub express the same baseline relation in normal flow.
        return self.line({"spans": [s for line in lines for s in line["spans"]]})

    def pair_table(self, page_number, book=None, page=None):
        inferred = infer_pairs(self.pages[page_number - 1]["lines"])
        if inferred is None:
            return None
        output = []
        for line in inferred["headings"]:
            alignment = self.typography(line, page_number)["alignment"]
            output.append(f'<h1 class="section-start" style="text-align:{alignment}">{self.source_line(line, page_number)}</h1>')
        rows = []
        for index, row in enumerate(inferred["rows"]):
            label = self.positioned_label(row["labels"])
            ids = " ".join(self.source_id(line, page_number) for line in row["labels"])
            label = f'<span data-source-lines="{ids}">{label}</span>'
            spans = [s for line in row["labels"] for s in line["spans"]]
            if book is not None and page is not None and any(
                ord(c) < 32 for s in spans for c in s["text"]
            ):
                # Preserve only the local formula when its delimiters have no
                # trustworthy Unicode mapping. The table and meanings stay text.
                bounds = pymupdf.Rect(spans[0]["bbox"])
                for span in spans[1:]:
                    bounds |= pymupdf.Rect(span["bbox"])
                bounds += (-1, -1, 1, 1)
                # A viewport on a full-page SVG is ignored by some EPUB
                # renderers. Crop only this unmapped formula at 4x resolution.
                pixels = page.get_pixmap(matrix=pymupdf.Matrix(4, 4), clip=bounds, alpha=True)
                name = f"images/formula-{page_number}-{index}.png"
                book.add_item(epub.EpubItem(uid=f"formula-{page_number}-{index}",
                                           file_name=name, media_type="image/png",
                                           content=pixels.tobytes("png")))
                label = (f'<img class="formula" src="{name}" '
                         f'style="width:{bounds.width/self.body_size:.3f}em;height:{bounds.height/self.body_size:.3f}em" '
                         f'data-source-lines="{ids}" data-pdf-bbox="{" ".join(str(v) for v in bounds)}" '
                         'alt="上下排列的数学符号"/>')
            # Direct tr children are valid XHTML and avoid a tbody handling
            # bug reproduced in BookxNote's EPUB renderer.
            rows.append('<table class="symbols">'
                        '<tr><td class="symbol">' + label
                        + '</td><td class="meaning">'
                        + self.source_line(row["meaning"], page_number) + '</td></tr></table>')
        output.append('<div class="pair-list">' + "".join(rows) + '</div>')
        return "".join(output)
