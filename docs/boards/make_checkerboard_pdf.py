"""Write a print-ready vector PDF of a plain checkerboard at exact size.

One large sheet:
    python make_checkerboard_pdf.py --inner 9 6 --square-mm 80 --paper A0

Tiled over A4 sheets to cut and glue together:
    python make_checkerboard_pdf.py --inner 9 6 --square-mm 45 --border-mm 30 --tile A4
    python make_checkerboard_pdf.py --inner 9 6 --square-mm 60 --tile A4

The top-left square is black, matching BoardSpec.render(). Print at 100 %
("Actual size"), then measure the squares and register the measured size.

Tiles: every sheet except the last column / row carries a 10 mm overlap strip
on its right / bottom with a dashed guide line. Sheets after the first column /
row are cut along their left / top print edge (tick marks) and laid with that
cut edge on the guide line of the neighbouring sheet.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

PAPERS_MM = {"A0": (841, 1189), "A1": (594, 841), "A2": (420, 594), "A3": (297, 420), "A4": (210, 297)}
PT_PER_MM = 72.0 / 25.4
TILE_MARGIN_MM = 8.0   # unprinted edge most office printers need
TILE_OVERLAP_MM = 10.0


def _text(x: float, y: float, size: float, s: str) -> str:
    s = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /F1 {size:.2f} Tf {x:.3f} {y:.3f} Td ({s}) Tj ET"


def _squares(inner_cols: int, inner_rows: int, square_mm: float, x0: float, y0: float) -> list[str]:
    """Black squares in mm, board bottom-left at (x0, y0), PDF y up."""
    sx, sy = inner_cols + 1, inner_rows + 1
    bh = sy * square_mm
    ops = ["0 g"]
    for j in range(sy):
        for i in range(sx):
            if (i + j) % 2 == 0:
                ops.append(f"{x0 + i * square_mm:.4f} {y0 + bh - (j + 1) * square_mm:.4f} {square_mm:.4f} {square_mm:.4f} re f")
    return ops


def _pdf(pages: list[tuple[float, float, str]]) -> bytes:
    """pages: (width_mm, height_mm, content drawn in mm units)."""
    n = len(pages)
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>",
                         ("<< /Type /Pages /Kids [" + " ".join(f"{4 + 2 * k} 0 R" for k in range(n))
                          + f"] /Count {n} >>").encode(),
                         b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for k, (w, h, body) in enumerate(pages):
        content = (f"{PT_PER_MM:.6f} 0 0 {PT_PER_MM:.6f} 0 0 cm\n" + body).encode("ascii")
        objs.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w * PT_PER_MM:.4f} {h * PT_PER_MM:.4f}] "
                     f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * k} 0 R >>").encode())
        objs.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _label(inner_cols: int, inner_rows: int, square_mm: float) -> str:
    sx, sy = inner_cols + 1, inner_rows + 1
    return (f"Checkerboard {inner_cols} x {inner_rows} inner corners ({sx} x {sy} squares), square {square_mm:g} mm, "
            f"board {sx * square_mm:g} x {sy * square_mm:g} mm. Print at 100% / Actual size.")


def build_pdf(inner_cols: int, inner_rows: int, square_mm: float, paper: str) -> bytes:
    sx, sy = inner_cols + 1, inner_rows + 1
    bw, bh = sx * square_mm, sy * square_mm
    pw, ph = PAPERS_MM[paper]
    pw, ph = (max(pw, ph), min(pw, ph)) if bw > bh else (min(pw, ph), max(pw, ph))
    if bw + 2 * square_mm > pw or bh + 2 * square_mm > ph:
        raise SystemExit(f"{sx}x{sy} squares of {square_mm} mm plus a one-square white border do not fit on {paper}")
    x0, y0 = (pw - bw) / 2, (ph - bh) / 2
    ops = _squares(inner_cols, inner_rows, square_mm, x0, y0)
    ty = min(y0 - square_mm, 25) / 2 + 4
    ops.append(_text(x0, ty + 4, 3.2, _label(inner_cols, inner_rows, square_mm)))
    ops.append(f"{x0:.3f} {ty:.3f} 100 1 re f")
    ops.append(_text(x0 + 103, ty - 0.3, 3.2, "<- this bar must measure exactly 100 mm"))
    return _pdf([(pw, ph, "\n".join(ops))])


def _tile_grid(poster: float, usable: float) -> int:
    step = usable - TILE_OVERLAP_MM
    return 1 if poster <= usable else math.ceil((poster - usable) / step) + 1


def build_tiled_pdf(inner_cols: int, inner_rows: int, square_mm: float, border_mm: float, paper: str) -> tuple[bytes, int, int]:
    sx, sy = inner_cols + 1, inner_rows + 1
    pw_poster, ph_poster = sx * square_mm + 2 * border_mm, sy * square_mm + 2 * border_mm
    a, b = PAPERS_MM[paper]
    layouts = []
    for sw, sh in ((max(a, b), min(a, b)), (min(a, b), max(a, b))):
        uw, uh = sw - 2 * TILE_MARGIN_MM, sh - 2 * TILE_MARGIN_MM
        cols, rows = _tile_grid(pw_poster, uw), _tile_grid(ph_poster, uh)
        layouts.append((cols * rows, sw, sh, uw, uh, cols, rows))
    _, sw, sh, uw, uh, cols, rows = min(layouts)
    cw, ch = uw - TILE_OVERLAP_MM, uh - TILE_OVERLAP_MM
    m = TILE_MARGIN_MM

    board = "\n".join(_squares(inner_cols, inner_rows, square_mm, border_mm, border_mm))
    pages = []
    for j in range(rows):
        for i in range(cols):
            x_l = i * cw
            x_r = pw_poster if i == cols - 1 else x_l + cw + TILE_OVERLAP_MM
            y_t = ph_poster - j * ch
            y_b = 0.0 if j == rows - 1 else y_t - ch - TILE_OVERLAP_MM
            w, h = x_r - x_l, y_t - y_b
            px, py = m, sh - m - h  # page position of the region's bottom-left
            ops = [f"q {px:.4f} {py:.4f} {w:.4f} {h:.4f} re W n",
                   f"1 0 0 1 {px - x_l:.4f} {py - y_b:.4f} cm", board, "Q"]
            ops.append("0.5 G 0.3 w [2 1.5] 0 d")
            if i < cols - 1:
                gx = px + cw
                ops.append(f"{gx:.4f} {py:.4f} m {gx:.4f} {py + h:.4f} l S")
            if j < rows - 1:
                gy = py + h - ch
                ops.append(f"{px:.4f} {gy:.4f} m {px + w:.4f} {gy:.4f} l S")
            ops.append("[] 0 d 0 G 0.3 w")
            if i > 0:
                ops.append(f"{px:.4f} {py + h + 1:.4f} m {px:.4f} {py + h + m - 1:.4f} l S")
                ops.append(f"{px:.4f} {py - 1:.4f} m {px:.4f} {max(py - m + 1, 0.5):.4f} l S")
            if j > 0:
                ops.append(f"{px - 1:.4f} {py + h:.4f} m {max(px - m + 1, 0.5):.4f} {py + h:.4f} l S")
                ops.append(f"{px + w + 1:.4f} {py + h:.4f} m {min(px + w + m - 1, sw - 0.5):.4f} {py + h:.4f} l S")
            name = f"{chr(ord('A') + j)}{i + 1}"
            cut = " and ".join(s for s, on in (("LEFT", i > 0), ("TOP", j > 0)) if on)
            how = (f"Cut {cut} edge at the tick marks, lay it on the dashed line of the neighbour sheet."
                   if cut else "First sheet: do not cut.")
            ops.append("0 g")
            ops.append(_text(m, sh - m + 2.5, 2.6,
                             f"Sheet {name} (row {j + 1} of {rows}, column {i + 1} of {cols}). {how}"))
            ops.append(_text(m, 4.2, 2.2, _label(inner_cols, inner_rows, square_mm)))
            ops.append(f"{sw - m - 100:.3f} 1.6 100 0.8 re f")
            ops.append(_text(sw - m - 100, 3.6, 2.2, "this bar = exactly 100 mm"))
            pages.append((sw, sh, "\n".join(ops)))
    return _pdf(pages), cols, rows


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--inner", nargs=2, type=int, default=[9, 6], metavar=("COLS", "ROWS"))
    p.add_argument("--square-mm", type=float, required=True)
    p.add_argument("--paper", choices=sorted(PAPERS_MM), default=None, help="one sheet of this size")
    p.add_argument("--tile", choices=sorted(PAPERS_MM), default=None, help="split over sheets of this size")
    p.add_argument("--border-mm", type=float, default=None, help="white border around the squares (tiles; default one square)")
    p.add_argument("--out", type=Path, default=None)
    a = p.parse_args()
    cols, rows = a.inner
    if bool(a.paper) == bool(a.tile):
        raise SystemExit("give exactly one of --paper or --tile")
    if a.paper:
        out = a.out or Path(__file__).with_name(f"checkerboard_{cols}x{rows}_{a.square_mm:g}mm_{a.paper}.pdf")
        out.write_bytes(build_pdf(cols, rows, a.square_mm, a.paper))
    else:
        border = a.square_mm if a.border_mm is None else a.border_mm
        data, tc, tr = build_tiled_pdf(cols, rows, a.square_mm, border, a.tile)
        out = a.out or Path(__file__).with_name(f"checkerboard_{cols}x{rows}_{a.square_mm:g}mm_{tc * tr}x{a.tile}.pdf")
        out.write_bytes(data)
        print(f"{tc * tr} sheets ({tr} rows x {tc} columns)")
    print(out)


if __name__ == "__main__":
    main()
