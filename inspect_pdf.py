"""Check whether text on the second PDF page can be extracted."""

from pathlib import Path

import pymupdf


pdf_path = Path(__file__).resolve().parent / "data" / "raw" / "sample.pdf"
phrase = "ChatGPT 震撼上线"

if not pdf_path.is_file():
    raise SystemExit(f"找不到 PDF：{pdf_path}")

with pymupdf.open(pdf_path) as document:
    if len(document) < 2:
        raise SystemExit("PDF 不足 2 页，无法检查第 2 页")

    text = document[1].get_text()

print(f"文件：{pdf_path}")
print(f"第 2 页提取到 {len(text)} 个字符")
print("前 200 个字符：")
print(text[:200])
print(f"包含“{phrase}”：{'是' if phrase in text else '否'}")
