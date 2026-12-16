"""Convert text in Plus Jakarta Sans ExtraBold to an SVG path (outlines, no font needed).
Needs fontTools and the font file (OFL, github.com/tokotype/PlusJakartaSans) next to this script or in $CROSSPEER_LOGO_FONT.
Usage: wordmark.py TEXT [tracking_em] -> prints JSON {d, width, ascent, descent, xheight, glyphs:[{ch,x,adv}]}
Coordinates are in font units scaled to 1 em = 1000, y down, baseline at y=0."""
import json, sys
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen

import os
FONT = os.environ.get("CROSSPEER_LOGO_FONT", os.path.join(os.path.dirname(__file__), "PlusJakartaSans-ExtraBold.ttf"))

def build(text, tracking=0.0):
    f = TTFont(FONT)
    upm = f["head"].unitsPerEm
    s = 1000 / upm
    cmap = f.getBestCmap(); gs = f.getGlyphSet(); hmtx = f["hmtx"]
    kern = {}
    if "GPOS" in f:  # simple pair kerning from PairPos format 1 only (enough for lowercase latin)
        for lk in f["GPOS"].table.LookupList.Lookup:
            for st in lk.SubTable:
                st = getattr(st, "ExtSubTable", st)
                if getattr(st, "LookupType", None) == 2 and st.Format == 1:
                    cov = st.Coverage.glyphs
                    for i, ps in enumerate(st.PairSet):
                        for pr in ps.PairValueRecord:
                            v = pr.Value1.XAdvance if pr.Value1 and hasattr(pr.Value1, "XAdvance") else 0
                            if v: kern[(cov[i], pr.SecondGlyph)] = v
    x = 0.0; parts = []; glyphs = []; prev = None; bb = []
    for ch in text:
        g = cmap[ord(ch)]
        if prev: x += kern.get((prev, g), 0) * s
        bp = BoundsPen(gs); gs[g].draw(TransformPen(bp, (s, 0, 0, -s, x, 0)))
        if bp.bounds: bb.append(bp.bounds)
        pen = SVGPathPen(gs)
        gs[g].draw(TransformPen(pen, (s, 0, 0, -s, x, 0)))
        parts.append(pen.getCommands())
        adv = hmtx[g][0] * s
        glyphs.append({"ch": ch, "x": round(x, 2), "adv": round(adv, 2), "glyph": g})
        x += adv + tracking * 1000
        prev = g
    os2 = f["OS/2"]
    return {"d": " ".join(parts), "width": round(x - tracking * 1000, 2), "ascent": os2.sTypoAscender * s,
            "descent": -os2.sTypoDescender * s, "xheight": os2.sxHeight * s, "capheight": os2.sCapHeight * s, "glyphs": glyphs,
            "bbox": [min(b[0] for b in bb), min(b[1] for b in bb), max(b[2] for b in bb), max(b[3] for b in bb)]}

if __name__ == "__main__":
    print(json.dumps(build(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 0.0)))
