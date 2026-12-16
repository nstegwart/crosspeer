# crosspeer logo

The mark is two session tiles and one path. The path leaves the first tile and enters the second directly, with no server in
between. Ink tiles are sessions; the lime path is the message.

## Files

| File | Use |
|---|---|
| `crosspeer-logo.svg` | logo on light backgrounds (README header, docs) |
| `crosspeer-logo-dark.svg` | logo on dark backgrounds |
| `crosspeer-logo-on-lime.svg` | logo on the lime brand colour |
| `crosspeer-mark.svg`, `crosspeer-mark-dark.svg` | the mark alone, light and dark |
| `crosspeer-mark-mono.svg` | one colour, follows the text colour (`currentColor`) |
| `crosspeer-wordmark.svg` | the word alone |
| `crosspeer-icon.svg` | app icon and GitHub avatar (ink tile; safe in a round crop) |
| `favicon.svg` | browser tab icon; its own ink tile, so it shows on light and dark tabs |
| `png/` | PNG exports: icon 512/256/180/64/32, favicon 32/16, mark 512, logo 1600 wide |

## Colours

| Name | Hex | Where |
|---|---|---|
| Ink | `#11151F` | tiles and word on light backgrounds |
| Lime | `#C6F24E` | the path on dark backgrounds and on the icon |
| Lime, for light backgrounds | `#6A9E00` | the path on white (3.2:1 contrast; bright lime is only 1.3:1 on white) |
| White | `#FFFFFF` | tiles and word on dark backgrounds |

## Rules

- Keep clear space around the logo of at least half the mark's height.
- Smallest sizes: the mark alone at 16 px, the full logo at 20 px tall.
- Do not recolour beyond the versions above, stretch, rotate, add effects, or change the word's typeface.
- The word is Plus Jakarta Sans ExtraBold (SIL Open Font License), converted to outlines, so no font is needed to show it.
- Rebuild the SVG files with `python3 tools/build.py <outdir>`. The outlines come from `tools/wordmark.py`, which needs
  `fontTools` and the Plus Jakarta Sans ExtraBold font file (see the note at the top of that script).
