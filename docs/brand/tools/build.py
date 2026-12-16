"""Build the crosspeer logo files. Mark = two session tiles and one lime path that leaves the first tile and enters the
second (concept C1). Usage: build.py OUTDIR"""
import json, os, subprocess, sys
OUT = sys.argv[1]; os.makedirs(OUT, exist_ok=True)
HERE = os.path.dirname(__file__)
INK, WHITE, LIME, LIME_L = "#11151F", "#FFFFFF", "#C6F24E", "#6A9E00"   # LIME_L: lime for white backgrounds (3.2:1)
W = json.loads(subprocess.check_output([sys.executable, os.path.join(HERE, "wordmark.py"), "crosspeer", "-0.02"]))

def mark(fg, ac):
    return (f'<rect x="4" y="4" width="26" height="26" rx="8" fill="{fg}"/>'
            f'<rect x="34" y="34" width="26" height="26" rx="8" fill="{fg}"/>'
            f'<path d="M26 17H38Q47 17 47 26V38" fill="none" stroke="{ac}" stroke-width="7.5" stroke-linecap="round"/>')

def svg(vb, body, title):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" role="img" aria-labelledby="t">'
            f'<title id="t">{title}</title>{body}</svg>\n')

def write(name, text):
    open(os.path.join(OUT, name), "w").write(text); return name

# lockup geometry: mark 64 high, wordmark x-height centred on the mark, gap 16
SC, GAP, MH = 0.075, 16, 64.0
WW = W["width"] * SC
BASE = MH / 2 + W["xheight"] * SC / 2
DESC = W["descent"] * SC   # the p descends below the mark
TW = MH + GAP + WW
BOT = max(MH, BASE + W["bbox"][3] * SC)
VB_LOCK = f"0 0 {TW:.2f} {BOT:.2f}"

def lockup(fg, ac, word):
    return mark(fg, ac) + f'<path transform="translate({MH+GAP:.2f} {BASE:.3f}) scale({SC})" d="{W["d"]}" fill="{word}"/>'

files = [
    write("crosspeer-mark.svg", svg("0 0 64 64", mark(INK, LIME_L), "crosspeer")),
    write("crosspeer-mark-dark.svg", svg("0 0 64 64", mark(WHITE, LIME), "crosspeer")),
    write("crosspeer-mark-mono.svg", svg("0 0 64 64", mark("currentColor", "currentColor"), "crosspeer")),
    write("crosspeer-logo.svg", svg(VB_LOCK, lockup(INK, LIME_L, INK), "crosspeer")),
    write("crosspeer-logo-dark.svg", svg(VB_LOCK, lockup(WHITE, LIME, WHITE), "crosspeer")),
    write("crosspeer-logo-on-lime.svg", svg(VB_LOCK, lockup(INK, WHITE, INK), "crosspeer")),
    write("crosspeer-wordmark.svg", svg(f"{W['bbox'][0]*SC:.2f} {W['bbox'][1]*SC:.2f} {(W['bbox'][2]-W['bbox'][0])*SC:.2f} {(W['bbox'][3]-W['bbox'][1])*SC:.2f}",
                                        f'<path transform="scale({SC})" d="{W["d"]}" fill="{INK}"/>', "crosspeer")),
    # app icon / avatar: ink tile, white tiles, lime path, with safe padding
    write("crosspeer-icon.svg", svg("0 0 64 64", f'<rect width="64" height="64" rx="14" fill="{INK}"/>'
                                    f'<g transform="translate(9.6 9.6) scale(0.7)">{mark(WHITE, LIME)}</g>', "crosspeer")),
    # favicon: its own ink tile so it shows on light and dark tabs alike; tiles and path bolder for 16 px
    write("favicon.svg", svg("0 0 64 64", f'<rect width="64" height="64" rx="14" fill="{INK}"/>'
        f'<rect x="8" y="8" width="23" height="23" rx="6.5" fill="{WHITE}"/><rect x="33" y="33" width="23" height="23" rx="6.5" fill="{WHITE}"/>'
        f'<path d="M27 19.5H37Q44.5 19.5 44.5 27V37" fill="none" stroke="{LIME}" stroke-width="7.5" stroke-linecap="round"/>', "crosspeer")),
]
print("\n".join(files)); print("lockup viewBox", VB_LOCK, "wordmark bbox", [round(v*SC,2) for v in W["bbox"]], "baseline", round(BASE,2))
