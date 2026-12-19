"""Create a diagnostic EPUB from a text-based PDF, without an LLM."""

import argparse
import json
from html import escape
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import pymupdf
from ebooklib import epub
from pdf_layout import LayoutContext, line_separator
from pdf_conversion import render_page
from pdf_regions import detect_regions
from pdf_quality import audit_epub
from verify_epub import check_layout, check_format


PROJECT_DIR = Path(__file__).resolve().parent
READER_CSS = b"""
body { line-height: 1.65; margin: 0; padding: 0; overflow-wrap: break-word; word-wrap: break-word; }
p { margin: 0 0 0.65em; text-align: justify; }
p.indented { text-indent: 2em; }
p.continuation { text-indent: 0; }
p.figure { text-align: center; text-indent: 0; page-break-inside: avoid; break-inside: avoid; }
p.figure img { max-height: 40em; width: auto; }
table.figure-block { display: table; table-layout: fixed; width: 100%; margin: .7em 0;
    page-break-inside: avoid; break-inside: avoid; }
table.figure-block td { padding: 0; text-align: center; vertical-align: middle; }
aside.footnote { font-size: 0.85em; line-height: 1.4; margin: 0.8em 0; }
h1, h2, h3, h4 { font-size: 1em; text-align: left; line-height: 1.4; margin: 1em 0; }
h1.section-start { margin-top: 0; }
h1, h2, h3, h4 { page-break-after: avoid; break-after: avoid; }
pre.code-block { white-space: pre-wrap; overflow-wrap: break-word; word-wrap: break-word; text-align: left; text-indent: 0;
    line-height: 1.4; margin: 1em 0; padding: .65em; background-color: #f1f8fb; }
pre.code-block code { font-family: inherit; font-size: 1em; }
.code-number { color: #666; font-size: .75em; }
.callout { border: 1px solid; border-radius: .3em; padding: .65em; margin: 1em 0; }
.callout-label { border-collapse: collapse; margin: 0 0 .5em; }
.callout-label td { padding: .1em .6em; white-space: nowrap; }
.callout p:last-child { margin-bottom: 0; }
img { max-width: 100%; height: auto; }
table.symbols, table.contents { display: table; table-layout: fixed; width: 100%; border-collapse: collapse; }
tr { display: table-row; }
td { display: table-cell; }
table.symbols { margin: 0 auto; max-width: 38em; font-size: 12pt; }
table.symbols td { padding: 0.3em 0; vertical-align: top; }
table.symbols td.symbol { width: 30%; padding-right: 1em; white-space: nowrap; }
table.symbols td.meaning { width: 70%; }
table.symbols, table.contents { break-inside: avoid; page-break-inside: avoid; }
table.contents { margin: 0; }
table.contents td { padding: 0.3em 0; vertical-align: baseline; }
table.contents td.toc-title { border-bottom: 1px dotted #aaa; }
table.contents td.toc-number { width: 3em; text-align: right; white-space: nowrap; }
table.contents tr.level-1 td.toc-title { padding-left: 1em; }
table.contents tr.level-2 td.toc-title { padding-left: 2em; }
table.contents a { color: inherit; text-decoration: none; }
table.data-grid { display: table; table-layout: fixed; width: 100%; border-collapse: collapse; font-size: 9pt; line-height: 1.4;
    page-break-inside: avoid; break-inside: avoid; }
table.data-grid td { vertical-align: top; padding: .3em .15em; overflow-wrap: anywhere; word-break: break-all;
    border-bottom: .5px solid #dddddd; }
img.formula { width: auto; vertical-align: middle; }
"""


def xml_text(value: str) -> str:
    """Remove characters XML cannot contain, then escape markup."""
    clean = "".join(
        char
        for char in value
        if ord(char) in (9, 10, 13) or 32 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD
        or 0x10000 <= ord(char) <= 0x10FFFF
    )
    return escape(clean)


def join_lines(previous: str, current: str, same_row: bool) -> str:
    """Remove a PDF's visual line break while keeping word boundaries."""
    previous, current = previous.rstrip(), current.lstrip()
    if same_row or (
        previous
        and current
        and previous[-1].isascii()
        and previous[-1].isalnum()
        and current[0].isascii()
        and current[0].isalnum()
    ):
        return previous + " " + current
    return previous + current


def normalized_title(text: str) -> str:
    return re.sub(r"\s+", "", text)


def is_contents_page(page: pymupdf.Page) -> bool:
    # Ellipses also occur in matrices and equations. A contents page needs
    # several leader rows ending in right-aligned page numbers.
    rows = 0
    for block in page.get_text("dict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue
        spans = [s for line in block["lines"] for s in line["spans"]]
        text = " ".join("".join(s["text"] for s in line["spans"]) for line in block["lines"])
        if (re.search(r"(?:\.\s*){3,}\s*\d{1,5}\s*$", text)
                and spans[-1]["bbox"][2] > page.rect.width*.75):
            rows += 1
    return rows >= 4


def printed_page_offset(document: pymupdf.Document) -> int | None:
    offsets = []
    for page_number, page in enumerate(document, 1):
        for block in page.get_text("dict")["blocks"]:
            if is_printed_page_number(block, page):
                value = "".join(
                    span["text"] for line in block["lines"] for span in line["spans"]
                )
                offsets.append(page_number - int(value))
    return sorted(offsets)[len(offsets) // 2] if offsets else None


def read_contents(document: pymupdf.Document) -> list[dict]:
    """Read printed contents rows and link only titles present in this PDF."""
    entries = []
    offset = printed_page_offset(document)
    for source_page, page in enumerate(document, 1):
        if not is_contents_page(page):
            continue
        for block in page.get_text("dict", sort=True)["blocks"]:
            if block["type"] != 0:
                continue
            raw = " ".join(
                "".join(span["text"] for span in line["spans"])
                for line in block["lines"]
            ).strip()
            match = re.search(r"\s(\d{1,4})\s*$", raw)
            if not match:
                continue
            title = re.sub(r"(?:\.\s*){3,}", " ", raw[:match.start()])
            title = re.sub(r"\s+", " ", title).strip()
            if not title:
                continue
            number = re.match(r"^\d+(?:\.\d+)*", title)
            level = number.group().count(".") if number else 0
            entry = {
                "source_page": source_page,
                "title": title,
                "printed_page": int(match.group(1)),
                "level": level,
                "anchor": None,
                "target_page": None,
                "style": next(s for line in block["lines"] for s in line["spans"]),
                "number_style": block["lines"][-1]["spans"][-1],
                "source_bbox": list(block["bbox"]),
            }
            if offset is not None:
                target_page = entry["printed_page"] + offset
                if 1 <= target_page <= len(document):
                    target_text = document[target_page - 1].get_text()
                    if normalized_title(title) in normalized_title(target_text):
                        entry["target_page"] = target_page
                        target_lines = [
                            "".join(span["text"] for span in line["spans"])
                            for block in document[target_page - 1].get_text("dict")["blocks"]
                            if block["type"] == 0 for line in block["lines"]
                        ]
                        entry["anchor"] = (
                            f"toc-{len(entries) + 1:03d}"
                            if any(normalized_title(line) == normalized_title(title)
                                   for line in target_lines)
                            else f"pdf-page-{target_page}"
                        )
            entries.append(entry)
    return entries


def render_contents_page(page: pymupdf.Page, entries: list[dict], layout: LayoutContext) -> str:
    heading = ""
    top = min((entry["source_bbox"][1] for entry in entries if "source_bbox" in entry), default=0)
    for line in layout.pages[page.number]["lines"]:
        features = layout.typography(line, page.number+1)
        if line["bbox"][3] < top and features["role"] not in ("running_header", "running_footer"):
            if features["role"] == "heading":
                heading += f'<h1 class="section-start" style="text-align:{features["alignment"]}">{layout.source_line(line, page.number+1)}</h1>'
            else:
                heading += f'<p>{layout.source_line(line, page.number+1)}</p>'
    rows = []
    for entry in entries:
        title = layout.span({**entry["style"], "text": entry["title"]})
        page_label = layout.span({**entry["number_style"], "text": str(entry["printed_page"])})
        if entry["anchor"]:
            title = f'<a href="#{entry["anchor"]}">{title}</a>'
            page_label = f'<a href="#{entry["anchor"]}">{page_label}</a>'
        rows.append(
            '<table class="contents">'
            f'<tr class="level-{entry["level"]}"><td class="toc-title">{title}</td>'
            f'<td class="toc-number">{page_label}</td></tr></table>'
        )
    return heading + '<div class="contents-list">' + "".join(rows) + "</div>"


def is_printed_page_number(block: dict, page: pymupdf.Page) -> bool:
    """Recognize a lone page number at the bottom center of this PDF."""
    if block["type"] != 0:
        return False
    value = "".join(
        span["text"] for line in block["lines"] for span in line["spans"]
    ).strip()
    x0, y0, x1, _ = block["bbox"]
    return (
        bool(re.fullmatch(r"\d{1,4}", value))
        and y0 > page.rect.height * 0.92
        and abs((x0 + x1) / 2 - page.rect.width / 2) < page.rect.width * 0.08
    )


def figure_region(page: pymupdf.Page) -> pymupdf.Rect | None:
    """Compatibility helper; conversion itself supports multiple regions."""
    figures = [r.rect for r in detect_regions(page) if r.kind == "figure"]
    return figures[0] if figures else None


def page_lines_for_bounds(page):
    return [line for block in page.get_text("dict", sort=True)["blocks"]
            if block["type"] == 0 for line in block["lines"]]


def is_layered_cover(page: pymupdf.Page) -> bool:
    """A short title page with page-sized background art is one composition."""
    return 0 < len(page.get_text().strip()) < 300 and any(
        block["type"] == 1
        and pymupdf.Rect(block["bbox"]).get_area() > page.rect.get_area() * 0.9
        for block in page.get_text("dict")["blocks"]
    )


def is_heading_only(fragment: str) -> bool:
    """Recognize a title-only divider by structure, not by its wording."""
    root = ET.fromstring(fragment)
    tags = [element.tag.rsplit("}", 1)[-1] for element in root.iter()
            if not (element.tag.rsplit("}", 1)[-1] == 'img' and element.get('class') == 'layout-break')]
    return any(tag in ("h1", "h2") for tag in tags) and all(
        tag in ("div", "h1", "h2", "span", "br") for tag in tags
    )


def group_sections(fragment_pages: list[int], fragments: list[str]) -> list[dict]:
    """Attach title-only dividers to the following chapter's reading flow."""
    sections = []
    for source_page, fragment in zip(fragment_pages, fragments):
        pending_divider = bool(sections) and all(
            is_heading_only(value) for value in sections[-1]["fragments"]
        )
        major_heading = re.search(r'<h1\b[^>]*class="[^"]*\bsection-start\b', fragment)
        if not sections or (major_heading and not pending_divider):
            sections.append({"pages": [], "fragments": []})
        sections[-1]["pages"].append(source_page)
        sections[-1]["fragments"].append(fragment)
    return sections


def rewrite_directory_links(content: str, entries: list[dict], anchor_files: dict) -> str:
    for entry in entries:
        anchor = entry["anchor"]
        original = entry.get("original_anchor", anchor)
        if anchor:
            content = content.replace(f'href="#{original}"',
                                      f'href="{anchor_files[anchor]}#{anchor}"')
        elif original:
            content = content.replace(f' href="#{original}"', "")
    return content


def add_page(
    book: epub.EpubBook,
    page: pymupdf.Page,
    page_number: int,
    contents_entries: list[dict],
    layout: LayoutContext,
) -> tuple[str, int]:
    """Return a reflowable fragment while retaining diagrams as images."""
    if is_contents_page(page):
        return render_contents_page(
            page,
            [entry for entry in contents_entries if entry["source_page"] == page_number],
            layout,
        ), 0
    paired = layout.pair_table(page_number, book, page)
    if paired is not None:
        return paired, 0
    return render_page(book, page, page_number, contents_entries, layout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input", nargs="?", type=Path, default=PROJECT_DIR / "data/raw/sample.pdf"
    )
    parser.add_argument(
        "--output", type=Path, default=PROJECT_DIR / "runs/local_baseline.epub"
    )
    parser.add_argument("--page", type=int, help="Convert only this PDF page (1-based)")
    args = parser.parse_args()

    if not args.input.is_file():
        parser.error(f"PDF does not exist: {args.input}")
    if args.input.resolve() == args.output.resolve():
        parser.error("input and output paths must differ")

    with pymupdf.open(args.input) as document:
        if not document:
            parser.error("PDF is empty")
        if args.page is not None and not 1 <= args.page <= len(document):
            parser.error(f"--page must be between 1 and {len(document)}")
        page_numbers = [args.page] if args.page else range(1, len(document) + 1)

        book = epub.EpubBook()
        book.set_identifier(f"idpa-baseline-{args.input.stem}-{args.page or 'all'}")
        book.set_title(f"{args.input.stem}（混合排版试验版）")
        book.set_language("zh-CN")
        layout = LayoutContext(document, book)
        has_cover = args.page is None and is_layered_cover(document[0])
        if has_cover:
            # The source cover layers overlap; stacking its individual bitmap
            # layers vertically creates blank pages. Compose this artwork once.
            cover = document[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            book.set_cover("images/cover.png", cover.tobytes("png"))
            book.get_item_with_id("cover").is_linear = True
        style = epub.EpubItem(
            uid="reader-style",
            file_name="styles/reader.css",
            media_type="text/css",
            content=READER_CSS + layout.font_css,
        )
        book.add_item(style)
        fragments = []
        fragment_pages = []
        contents_entries = read_contents(document) if args.page is None else []
        layout.heading_titles = {normalized_title(entry["title"]) for entry in contents_entries}
        total_images = 0
        for page_number in page_numbers:
            if has_cover and page_number == 1:
                continue
            fragment, image_count = add_page(
                book, document[page_number - 1], page_number, contents_entries, layout
            )
            fragments.append(f'<div id="pdf-page-{page_number}">{fragment}</div>')
            fragment_pages.append(page_number)
            total_images += image_count

    # Major sections (not PDF pages) get independent spine items. This makes
    # chapter openings reliable even in readers with limited break-before CSS.
    sections = group_sections(fragment_pages, fragments)
    anchor_files = {}
    for index, section in enumerate(sections):
        section["file"] = "content.xhtml" if index == 0 else f"section-{index+1:03d}.xhtml"
        for fragment in section["fragments"]:
            for anchor in re.findall(r'\bid="([^"]+)"', fragment):
                anchor_files[anchor] = section["file"]
    for entry in contents_entries:
        anchor = entry["anchor"]
        if anchor and anchor not in anchor_files:
            entry["original_anchor"] = anchor
            # Some headings are part of a preserved diagram / boxed region.
            # Keep navigation usable at the source page instead of aborting.
            fallback = f"pdf-page-{entry['target_page']}"
            if fallback in anchor_files:
                entry["anchor"] = fallback
                layout.warnings.append(
                    f"Directory target uses page start: {entry['title']} (PDF {entry['target_page']})"
                )
            else:
                entry["anchor"] = None
    chapters = []
    for section in sections:
        content = "\n".join(section["fragments"])
        content = rewrite_directory_links(content, contents_entries, anchor_files)
        chapter = epub.EpubHtml(title=args.input.stem, file_name=section["file"], lang="zh-CN")
        chapter.add_item(style)
        chapter.content = (
            "<html xmlns='http://www.w3.org/1999/xhtml'><head>"
            f"<title>{xml_text(args.input.stem)}</title></head><body>"
            + content + "</body></html>"
        )
        book.add_item(chapter)
        chapters.append(chapter)
    links = [
        epub.Link(
            f"{anchor_files[entry['anchor']]}#{entry['anchor']}",
            entry["title"],
            f"nav-entry-{index}",
        )
        for index, entry in enumerate(contents_entries) if entry["anchor"]
    ]
    target_pages = {entry["target_page"] for entry in contents_entries if entry["anchor"]}
    front_links = []
    for section in sections:
        first_page = section["pages"][0]
        if first_page in target_pages:
            continue
        heading = re.search(r"<h1[^>]*>(.*?)</h1>", section["fragments"][0], re.S)
        if heading:
            import html
            label = html.unescape(re.sub(r"<[^>]+>", "", heading.group(1)))
            front_links.append(epub.Link(
                f"{section['file']}#pdf-page-{first_page}", label, f"front-{first_page}"))
    links = front_links + links
    reading_order = {anchor: index for index, anchor in enumerate(anchor_files)}
    links.sort(key=lambda link: reading_order.get(link.href.rsplit("#", 1)[-1], -1))
    if not links:
        links = [epub.Link("content.xhtml", args.input.stem, "start")]
    book.toc = tuple(links)
    book.spine = ["cover", *chapters] if has_cover else chapters
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(args.output), book, {"raise_exceptions": True})
    quality = audit_epub(args.output, layout, list(page_numbers),
                         cover_page=1 if has_cover else None,
                         contents_pages={entry["source_page"] for entry in contents_entries})
    args.output.with_suffix(".quality.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "source": str(args.input.resolve()),
        "body_font_size": layout.body_size,
        "composed_cover_page": 1 if has_cover else None,
        "sections": [{"file": section["file"], "pages": section["pages"]} for section in sections],
        "embedded_fonts": layout.fonts,
        "warnings": layout.warnings,
        "character_maps": layout.char_maps,
        "paired_pages": [p["page"] for p in layout.pages if layout.pair_table(p["page"])],
        "contents": contents_entries,
        "pages": layout.pages,
        "regions": layout.region_records,
        "typography": [
            {"page": p["page"], "text": "".join(s["text"] for s in line["spans"]), **features}
            for p in layout.pages for line in p["lines"]
            if (features := layout.typography(line, p["page"]))["role"] != "body"
        ],
    }
    args.output.with_suffix(".layout.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"EPUB: {args.output.resolve()}")
    print(f"PDF pages: {len(page_numbers)}; flow pages: {len(fragments)}; composed cover: {has_cover}")
    print(f"Linked contents entries: {len(links)}")
    print(f"Embedded fonts: {len(layout.fonts)}; font warnings: {len(layout.warnings)}")
    print("Source-page anchors remain, but PDF page boundaries do not force EPUB page breaks.")
    print(f"Content gate: {quality['status']}; findings: {len(quality['errors'])}")
    if quality["errors"]:
        raise SystemExit(2)
    rendered = check_layout(args.output)
    print(f"Reflow geometry gate: {rendered['status']}; findings: {len(rendered['errors'])}")
    if rendered["errors"]:
        raise SystemExit(2)
    formatted = check_format(args.output)
    print(f"EPUBCheck: {formatted['status']}")
    if formatted['status'] != 'passed':
        raise SystemExit(2)


if __name__ == "__main__":
    main()
