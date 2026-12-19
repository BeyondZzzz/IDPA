"""Independently compare extracted source units with the serialized EPUB.

This is a content gate, not a claim that a renderer's visual layout is correct.
Images may account for diagram labels or local math, never an arbitrary missing
paragraph. Source provenance must be unique and crop bounds must contain text.
"""
from collections import Counter
import posixpath
import re
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pymupdf

# Keep rendering assumptions in one place. The image envelope reserves page
# margins and row padding even at the largest tested body font.
READING_PROFILES = ((600, 850, 12), (390, 700, 12), (390, 700, 18))
FIGURE_WIDTH_LIMIT = min(width-5*fontsize for width, _, fontsize in READING_PROFILES)


def normalize(text):
    return re.sub(r"\s+", "", text)


def expected_text(line, layout):
    return "".join(chr(layout.char_maps.get(s["font"], {}).get(ord(c), ord(c)))
                   for s in line["spans"] for c in s["text"])


def source_reference(page, index):
    return f"p{page}-l{index}"


def audit_epub(path, layout, page_numbers, cover_page=None, contents_pages=()):
    errors = []
    pages = []
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        documents = {name: ET.fromstring(archive.read(name)) for name in names if name.endswith('.xhtml')}
        ids = {name: Counter(el.get('id') for el in root.iter() if el.get('id')) for name, root in documents.items()}
        for name, identifiers in ids.items():
            for key, count in identifiers.items():
                if count > 1:
                    errors.append({"kind": "duplicate_anchor", "file": name, "id": key})
        for name, root in documents.items():
            for node in root.iter():
                for attribute in ('href', 'src'):
                    if not node.get(attribute):
                        continue
                    link = urlsplit(node.get(attribute))
                    if link.scheme or link.netloc:
                        continue
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(link.path))) if link.path else name
                    if target not in names or (link.fragment and unquote(link.fragment) not in ids.get(target, {})):
                        errors.append({"kind": "broken_link", "file": name, "target": node.get(attribute)})
        divs = {int(node.get('id').rsplit('-', 1)[-1]): node for root in documents.values()
                for node in root.iter() if (node.get('id') or '').startswith('pdf-page-')}
        for number in page_numbers:
            page = layout.pages[number-1]
            if number != cover_page and not any(normalize(expected_text(line, layout)) for line in page['lines']):
                if page.get('images'):
                    errors.append({"page": number, "kind": "no_extractable_text", "action": "OCR or explicit image-page review is required."})
            if number == cover_page:
                pages.append({"page": number, "kind": "composed_cover", "source_lines": len(page['lines'])})
                continue
            if number not in divs:
                errors.append({"page": number, "kind": "missing_page"})
                continue
            div = divs[number]
            parents = {child: parent for parent in div.iter() for child in parent}
            for node in div.iter():
                foreground = re.search(r'(?:^|;)\s*color:\s*#([0-9a-f]{6})', node.get('style', ''), re.I)
                if not foreground or not ''.join(node.itertext()).strip():
                    continue
                value = foreground.group(1)
                if min(int(value[i:i+2], 16) for i in (0, 2, 4)) < 240:
                    continue
                current, background = node, 'ffffff'
                while current is not None:
                    match = re.search(r'background-color:\s*#([0-9a-f]{6})', current.get('style', ''), re.I)
                    if match:
                        background = match.group(1)
                        break
                    current = parents.get(current)
                def luminance(color):
                    channels = [int(color[i:i+2], 16)/255 for i in (0, 2, 4)]
                    channels = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in channels]
                    return sum(v*w for v, w in zip(channels, (.2126, .7152, .0722)))
                a, b = luminance(value), luminance(background)
                ratio = (max(a, b)+.05)/(min(a, b)+.05)
                if ratio < 2:
                    errors.append({'page': number, 'kind': 'low_contrast_text', 'text': ''.join(node.itertext()),
                                   'foreground': value, 'background': background})
            bitmaps = {f'p{number}-i{image["index"]}': image for image in page.get('images', [])}
            image_seen = Counter(key for node in div.iter() for key in node.get('data-source-images', '').split())
            for key in bitmaps:
                if image_seen[key] != 1:
                    errors.append({"page": number, "kind": "source_image_missing_or_duplicated", "source": key, "count": image_seen[key]})
            for node in div.iter():
                image_refs = node.get('data-source-images', '').split()
                if not image_refs or not node.get('data-pdf-bbox'):
                    continue
                bounds = pymupdf.Rect([float(v) for v in node.get('data-pdf-bbox').split()])
                for key in image_refs:
                    if key not in bitmaps:
                        errors.append({"page": number, "kind": "unknown_source_image", "source": key})
                        continue
                    source = pymupdf.Rect(bitmaps[key]['bbox'])
                    if source.get_area() and (bounds & source).get_area()/source.get_area() < .985:
                        errors.append({"page": number, "kind": "partial_bitmap_coverage", "source": key})
            removed, required = [], {}
            for index, line in enumerate(page['lines']):
                if not normalize(expected_text(line, layout)):
                    continue
                features = layout.typography(line, number)
                if features['role'] in ('running_header', 'running_footer'):
                    removed.append({"line": index, "role": features['role'], "text": expected_text(line, layout), "bbox": line['bbox']})
                else:
                    required[source_reference(number, index)] = line
            if number in contents_pages:
                expected = normalize(re.sub(r'(?:\.\s*){3,}', '', ''.join(expected_text(line, layout) for line in required.values())))
                actual = normalize(''.join(div.itertext()))
                missing = Counter(expected)-Counter(actual)
                extra = Counter(actual)-Counter(expected)
                if missing or extra:
                    errors.append({"page": number, "kind": "contents_text_difference", "missing": dict(missing), "extra": dict(extra)})
                pages.append({"page": number, "kind": "contents", "required_lines": len(required), "removed": removed})
                continue
            seen = Counter()
            visual = []
            for node in div.iter():
                references = node.get('data-source-line') or node.get('data-source-lines')
                if not references:
                    if node.get('data-region-kind') in ('figure', 'formula') and node.get('data-pdf-bbox'):
                        visual.append({'kind': node.get('data-region-kind'), 'source_lines': [],
                                       'bbox': [float(v) for v in node.get('data-pdf-bbox').split()], 'asset': node.get('src')})
                    continue
                references = references.split()
                expected = ''.join(expected_text(required[key], layout) for key in references if key in required)
                for key in references:
                    seen[key] += 1
                    if key not in required:
                        errors.append({"page": number, "kind": "unexpected_source_unit", "source": key})
                if node.get('data-pdf-bbox'):
                    if node.tag.rsplit('}', 1)[-1] != 'img' or not node.get('src'):
                        errors.append({"page": number, "kind": "missing_visual_asset", "source": references})
                    bounds = pymupdf.Rect([float(v) for v in node.get('data-pdf-bbox').split()])
                    for key in references:
                        if key not in required:
                            continue
                        source = pymupdf.Rect(required[key]['bbox'])
                        if source.get_area() and (bounds & source).get_area()/source.get_area() < .985:
                            errors.append({"page": number, "kind": "partial_image_coverage", "source": key})
                    visual.append({"kind": node.get('data-region-kind', 'local_formula'), "source_lines": references,
                                   "bbox": list(bounds), "asset": node.get('src')})
                    continue
                actual = ''.join(node.itertext())
                if Counter(normalize(expected)) != Counter(normalize(actual)):
                    errors.append({"page": number, "kind": "text_changed", "source": references,
                                   "expected": expected, "actual": actual})
                if len(references) == 1 and normalize(expected) != normalize(actual):
                    errors.append({"page": number, "kind": "text_reordered", "source": references})
                if len(references) == 1 and references[0] in required:
                    features = layout.typography(required[references[0]], number)
                    if features['role'] == 'heading':
                        parent = parents.get(node)
                        tag = parent.tag.rsplit('}', 1)[-1] if parent is not None else ''
                        style = parent.get('style', '') if parent is not None else ''
                        if tag != f'h{features["level"]}' or f'text-align:{features["alignment"]}' not in style:
                            errors.append({"page": number, "kind": "heading_structure_changed", "source": references})
            for key in required:
                if seen[key] != 1:
                    errors.append({"page": number, "kind": "missing_source_unit" if not seen[key] else "duplicated_source_unit",
                                   "source": key, "count": seen[key], "text": expected_text(required[key], layout)})
            for i, first in enumerate(visual):
                for second in visual[i+1:]:
                    a, b = pymupdf.Rect(first['bbox']), pymupdf.Rect(second['bbox'])
                    overlap = a & b
                    if (overlap.width > 3 and overlap.height > 3
                            and overlap.get_area() > min(a.get_area(), b.get_area())*.1):
                        errors.append({"page": number, "kind": "overlapping_visual_regions",
                                       "first": first['asset'], "second": second['asset']})
            for region in getattr(layout, 'region_records', {}).get(number, []):
                if region['kind'] not in ('figure', 'formula'):
                    continue
                matches = [v for v in visual if all(abs(a-b) < .01 for a, b in zip(v['bbox'], region['bbox']))]
                if len(matches) != 1:
                    errors.append({'page': number, 'kind': 'graphic_region_missing_or_duplicated', 'bbox': region['bbox']})
            pages.append({"page": number, "kind": "flow", "required_lines": len(required),
                          "text_lines": len(required)-sum(len(v['source_lines']) for v in visual),
                          "visual_regions": visual, "removed": removed})
    return {"status": "passed" if not errors else "failed", "scope": "extracted_text_and_resources",
            "source_pages": len(page_numbers), "errors": errors, "pages": pages,
            "visual_review": "pending", "limits": ["Text extraction is not OCR ground truth.",
            "Diagram and local formula crops require visual review; they are not counted as selectable body text."]}
