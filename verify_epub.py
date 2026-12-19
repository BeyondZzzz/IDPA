"""Reflow, inspect geometry, and optionally render every EPUB page for review.

Automatic geometry checks and human image review are reported separately.
Run: python verify_epub.py book.epub --previews
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pymupdf
from pdf_quality import READING_PROFILES


VIEWPORTS = READING_PROFILES


def check_format(path):
    path = Path(path)
    jar = Path(__file__).resolve().parent/'tools/epubcheck/epubcheck.jar'
    java = shutil.which('java')
    if not java or not jar.is_file():
        result = {'status': 'not_run', 'reason': 'EPUBCheck JAR or Java is unavailable.'}
    else:
        process = subprocess.run([java, '-jar', str(jar), '--json', str(path.with_suffix('.check.json')), str(path)],
                                 capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
        result = {'status': 'passed' if process.returncode == 0 else 'failed', 'exit_code': process.returncode,
                  'output': process.stdout+process.stderr}
    path.with_suffix('.format.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def check_layout(path, previews=False):
    path = Path(path)
    review = path.with_suffix('.review')/hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    if previews:
        review.mkdir(parents=True, exist_ok=True)
    results = []
    errors = []
    for width, height, fontsize in VIEWPORTS:
        document = pymupdf.open(path)
        document.layout(width=width, height=height, fontsize=fontsize)
        sheets = None
        sheet_page = None
        records = []
        for number, page in enumerate(document):
            blocks = page.get_text('dict', clip=pymupdf.INFINITE_RECT())['blocks']
            text = page.get_text().strip()
            images = [image for image in page.get_image_info() if pymupdf.Rect(image['bbox']).get_area() > .1]
            if not text and not images:
                errors.append({'kind': 'blank_page', 'viewport': width, 'fontsize': fontsize, 'page': number+1})
            overflow = []
            for block in blocks:
                if block['type'] != 0:
                    continue
                for line in block['lines']:
                    bounds = pymupdf.Rect(line['bbox'])
                    if bounds.x0 < -1 or bounds.x1 > width+1 or bounds.y0 < -1 or bounds.y1 > height+1:
                        overflow.append(list(bounds))
            for image in images:
                bounds = pymupdf.Rect(image['bbox'])
                if bounds.x0 < -1 or bounds.x1 > width+1 or bounds.y0 < -1 or bounds.y1 > height+1:
                    overflow.append(list(bounds))
            if overflow:
                errors.append({'kind': 'overflow', 'viewport': width, 'fontsize': fontsize, 'page': number+1, 'bounds': overflow})
            if '\ufffd' in text:
                errors.append({'kind': 'replacement_glyph', 'viewport': width, 'fontsize': fontsize, 'page': number+1})
            chapter, relative = document.location_from_page_number(number)
            last_in_section = relative+1 == document.chapter_page_count(chapter)
            rectangles = [pymupdf.Rect(block['bbox']) for block in blocks
                          if block['type'] == 0 or pymupdf.Rect(block['bbox']).get_area() > .1]
            bottom = max((rect.y1 for rect in rectangles), default=0)
            records.append({'page': number+1, 'chapter': chapter, 'text_characters': len(text),
                            'images': len(images), 'last_in_section': last_in_section,
                            'content_bottom_fraction': round(bottom/height, 3)})
            if previews:
                pixmap = page.get_pixmap(alpha=False)
                # Full-page PNGs allow inspection beyond the overview sheets.
                view_key = str(width) if fontsize == 12 else f'{width}-font-{fontsize}'
                folder = review/view_key
                folder.mkdir(exist_ok=True)
                png = folder/f'page-{number+1:04d}.png'
                pixmap.save(png)
                if number % 12 == 0:
                    sheets = pymupdf.open()
                    sheet_page = sheets.new_page(width=4*450, height=3*665)
                slot = number % 12
                x, y = (slot % 4)*450, (slot//4)*665
                sheet_page.insert_text((x+10, y+17), f'{width}px  page {number+1}', fontsize=12)
                sheet_page.insert_image(pymupdf.Rect(x+4, y+24, x+446, y+660), stream=pixmap.tobytes('png'), keep_proportion=True)
                if number % 12 == 11 or number+1 == len(document):
                    sheet_page.get_pixmap(alpha=False).save(review/f'{view_key}-sheet-{number//12+1:03d}.png')
                    sheets.close()
        results.append({'viewport': [width, height], 'fontsize': fontsize, 'pages': len(document), 'page_metrics': records})
        document.close()
    result = {'status': 'passed' if not errors else 'failed', 'scope': 'MuPDF_reflow_geometry',
              'errors': errors, 'views': results, 'human_visual_review': 'pending',
              'previews_path': str(review.resolve()) if previews else None,
              'limits': ['A renderer geometry check does not certify visual correctness in every EPUB reader.']}
    path.with_suffix('.render.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('epub', type=Path)
    parser.add_argument('--previews', action='store_true', help='Save every page and overview sheets at both widths.')
    args = parser.parse_args()
    result = check_layout(args.epub, args.previews)
    print(json.dumps({key: value for key, value in result.items() if key != 'views'}, ensure_ascii=False, indent=2))
    print('Reflow page counts:', [v['pages'] for v in result['views']])
    if result['errors']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
