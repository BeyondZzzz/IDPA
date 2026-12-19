from pdf_layout import infer_pairs, line_text, unicode_cmap


def make_line(text, x, y, scale=1):
    return {"bbox": (x * scale, y * scale, (x + len(text) * 4) * scale,
                     (y + 10) * scale),
            "spans": [{"text": text, "size": 10 * scale}]}


def test_pair_detection_uses_alignment_at_different_page_scales():
    for scale in (0.6, 1, 2.5):
        lines = [make_line("Definitions", 95, 20, scale)]
        for i in range(8):
            lines.extend([make_line(f"x{i}", 30, 60 + i * 22, scale),
                          make_line(f"Meaning of variable number {i}", 150, 60 + i * 22, scale)])
        table = infer_pairs(lines)
        assert table is not None
        assert len(table["rows"]) == 8
        assert [line_text(row["labels"][0]) for row in table["rows"]] == [f"x{i}" for i in range(8)]


def test_indented_prose_is_not_classified_as_a_pair_table():
    lines = [make_line("Ordinary prose that continues across visual lines.",
                       40 if i % 4 else 60, 20 + i * 18) for i in range(24)]
    assert infer_pairs(lines) is None


def test_stacked_fragments_are_assigned_once_to_the_nearest_row():
    lines = []
    for i in range(8):
        lines.extend([make_line(f"x{i}", 30, 60 + i * 24),
                      make_line(f"Definition for symbol number {i}", 150, 60 + i * 24)])
    lines.append(make_line("Q", 36, 60 + 3 * 24 + 7))
    table = infer_pairs(lines)
    assert table is not None
    assert [line_text(line) for line in table["rows"][3]["labels"]] == ["x3", "Q"]
    assert sum(line_text(line) == "Q" for row in table["rows"] for line in row["labels"]) == 1


def test_pdf_unicode_map_preserves_non_bmp_math_symbols_and_ranges():
    data = b"""
    1 beginbfchar
    <11> <210E>
    endbfchar
    2 beginbfrange
    <16> <18> <D835DC34>
    <20> <21> [<0041> <0042>]
    endbfrange
    """
    mapping = unicode_cmap(data)
    assert mapping[0x11] == 0x210E
    assert [chr(mapping[x]) for x in range(0x16, 0x19)] == ["𝐴", "𝐵", "𝐶"]
    assert [chr(mapping[x]) for x in (0x20, 0x21)] == ["A", "B"]
