"""Standalone vector image of one displayed Seconds grid page."""
from html import escape
from io import BytesIO
import re

import numpy as np
import pandas as pd

from framework.config import MAX_INTERACTIVE_EXPORT_MB
from framework.export_payload import InteractiveExportTooLarge


_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_ROW_HEIGHT = 28
_HEADER_HEIGHT = 34
_PADDING = 12


def _text(value) -> str:
    if pd.isna(value):
        return ""
    # Grid cells are single lines. Keep literal whitespace and remove XML controls.
    return _INVALID_XML.sub("", str(value)).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")


def _width(text: str) -> int:
    # A 14px monospace character fits in 9px. Allow for wider fallback glyphs
    # without depending on which fonts are installed on the dashboard server.
    extra = 0 if text.isascii() else sum(ord(char) > 127 for char in text)
    return 2 * _PADDING + 9 * (len(text) + extra)


def render_table_svg(
    table: pd.DataFrame, compare_cols: tuple[str, ...], page_bits: np.ndarray | None
) -> bytes:
    """Render formatted display columns and the grid's packed change flags."""
    limit = MAX_INTERACTIVE_EXPORT_MB * 1024**2
    output = BytesIO()

    def write(fragment: str) -> None:
        encoded = fragment.encode("utf-8")
        if output.tell() + len(encoded) > limit:
            raise InteractiveExportTooLarge
        output.write(encoded)

    headers = [_text(name) for name in table]
    widths = [max(72, _width(name)) for name in headers]
    # Measure first, then stream the markup without keeping a second table of strings.
    for row in table.itertuples(index=False, name=None):
        for col, value in enumerate(row):
            widths[col] = max(widths[col], _width(_text(value)))

    width = sum(widths)
    height = _HEADER_HEIGHT + _ROW_HEIGHT * len(table)
    write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
          f'viewBox="0 0 {width} {height}" xml:space="preserve" '
          'font-family="Courier New, monospace" font-size="14" fill="#17243a">')
    write(f'<rect width="{width}" height="{height}" fill="#ffffff"/>')
    write(f'<rect width="{width}" height="{_HEADER_HEIGHT}" fill="#eaf2fb"/>')
    x = 0
    for header, cell_width in zip(headers, widths, strict=True):
        write(f'<text x="{x + _PADDING}" y="22" font-weight="bold">{escape(header, quote=False)}</text>')
        x += cell_width

    # Excluded signals occupy display columns but have no bit in the change mask.
    bits = {name: divmod(i, 8) for i, name in enumerate(compare_cols)}
    flags = [bits.get(name) for name in table]
    for i, row in enumerate(table.itertuples(index=False, name=None)):
        y = _HEADER_HEIGHT + i * _ROW_HEIGHT
        x = 0
        for col, value in enumerate(row):
            style = ""
            if page_bits is not None and flags[col] is not None:
                byte, bit = flags[col]
                if page_bits[i, byte] & (1 << bit):
                    write(f'<rect x="{x}" y="{y}" width="{widths[col]}" height="{_ROW_HEIGHT}" fill="#fef3c7"/>')
                    style = ' fill="#613b09" font-weight="bold"'
            text = _text(value)
            if text:
                write(f'<text x="{x + _PADDING}" y="{y + 19}"{style}>{escape(text, quote=False)}</text>')
            x += widths[col]

    # Draw shared edges once so highlighted cells retain the same gridlines.
    write('<g stroke="#cbd5e1" stroke-width="1" fill="none">')
    write(f'<rect width="{width}" height="{height}"/>')
    x = 0
    for cell_width in widths[:-1]:
        x += cell_width
        write(f'<line x1="{x}" y1="0" x2="{x}" y2="{height}"/>')
    for y in range(_HEADER_HEIGHT, height, _ROW_HEIGHT):
        write(f'<line x1="0" y1="{y}" x2="{width}" y2="{y}"/>')
    write('</g></svg>')
    return output.getvalue()
