# crosspeer demo: credits and licences

Film: crosspeer-demo.mp4 (and the GIF, poster and contact sheet made from it). Everything on screen is drawn in code
(canvas 2D, motion-graphics-code engine), except the official harness logos listed under Logos. No stock footage.

## Voice-over

- Synthetic voice: Google Gemini TTS, model `gemini-3.8-flash-tts`, voice **Fenrir**, one generation of the whole script.
- Script and style prompt written for this film.
- Subtitles (burned in, and `captions/crosspeer-demo.en.vtt`) are the same script, timed with faster-whisper word timestamps.

## Music

- Background music made for this film with `make_audio.py` from the motion-graphics-code skill (procedural synthesis,
  "edm" style, 120 BPM, seed 11). No samples or third-party recordings.

## Sound effects

All four are CC0 1.0 (public domain dedication, https://creativecommons.org/publicdomain/zero/1.0/), downloaded from
Freesound on 13 Dec 2026. Each was trimmed, high-passed, low-passed and faded, then peak-normalised in the mix.

| Used as | Freesound sound | Author | Page | File downloaded (preview) |
|---|---|---|---|---|
| key (Enter on each command) | 627647 "Enter Key Press Mechanical Keyboard" | alpinemesh | https://freesound.org/people/alpinemesh/sounds/627647/ | https://cdn.freesound.org/previews/627/627647_13684433-hq.mp3 |
| swish (roll-call whips) | 683101 "quick woosh" | florianreichelt | https://freesound.org/people/florianreichelt/sounds/683101/ | https://cdn.freesound.org/previews/683/683101_6253486-hq.mp3 |
| tap (a message lands) | 555545 "wood_block.ogg" | stwime | https://freesound.org/people/stwime/sounds/555545/ | https://cdn.freesound.org/previews/555/555545_12183728-hq.mp3 |
| thock (glass hit, socket plug) | 677661 "enter key.mp3" | zekybomb | https://freesound.org/people/zekybomb/sounds/677661/ | https://cdn.freesound.org/previews/677/677661_14511172-hq.mp3 |


## Logos

The harness logos are trademarks of their owners and are used only to name the tools crosspeer works with. Their
use does not mean any owner endorses or sponsors crosspeer. Each file is used exactly as downloaded: no recolouring,
no stretching, no redrawing. Logos that are not full app icons sit on a white rounded tile. All sources were opened
on 14 Dec 2026.

| Harness | Logo used | Source (opened 14 Dec 2026) | Trademark owner |
|---|---|---|---|
| Claude Code | Claude spark, "Claude Spark - Clay.svg" from Anthropic's press kit | https://www.anthropic.com/press-kit (redirects to the kit ZIP on assets.claude.com) | Anthropic PBC |
| Codex | Codex app icon, codex-app.png, shown on OpenAI's Codex product page | https://openai.com/codex/ (file: https://images.ctfassets.net/kftzwdyauwt9/YgXvGzKvVcDvpJGOFyroe/777616dd860276400c9c955688dce373/codex-app.png.png) | OpenAI |
| OpenCode | OpenCode logo, light (opencode-logo-light.svg) | https://opencode.ai/brand (file: https://opencode.ai/brand/files/opencode-logo-light.svg) | Anomaly |
| pi | pi logo (logo-auto.svg), the file the official pi repo README embeds | https://pi.dev/logo-auto.svg, linked from https://github.com/earendil-works/pi | Earendil Inc. |
| Antigravity | Antigravity icon, full colour (antigravity-icon__full-color.svg) | https://antigravity.google/press/ (file: https://antigravity.google/assets/image/brand/antigravity-icon__full-color.svg) | Google LLC |
| Devin | Devin symbol (Devin_Symbol.svg) | https://devin.ai/brand (file: https://devin.ai/assets/brand/logos/devin/Devin_Symbol.svg) | Cognition AI, Inc. |
| Gemini (CLI) | Gemini CLI icon (icon.png), the "Gemini CLI Icon" on the official Gemini CLI site | https://geminicli.com/ (file: https://geminicli.com/icon.png; the same file is in github.com/google-gemini/gemini-cli at packages/vscode-ide-companion/assets/icon.png) | Google LLC |

The crosspeer logo is the project's own logo (`docs/brand/`), used as supplied.

The muse harness in the film is made up for the "any new harness" example and has no logo.

## Fonts

- Plus Jakarta Sans, Copyright 2020 The Plus Jakarta Sans Project Authors (https://github.com/tokotype/PlusJakartaSans),
  SIL Open Font License 1.1 (https://scripts.sil.org/OFL).
- JetBrains Mono, Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono),
  SIL Open Font License 1.1 (https://scripts.sil.org/OFL).

## Product

- crosspeer, https://github.com/nstegwart/crosspeer. Commands, addresses, receipts and the message envelope shown on
  screen follow the repo's code and docs. Machine names (laptop, gpu-box, server) and session names are demo values.
