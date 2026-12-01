# Capture of http://127.0.0.1:3000/

- Title: ProofDesk — System Health
- Page size at the first width: 1440×900 CSS px

## Files

- `screenshot-1440.png` — 1440×900 px screenshot
- `screenshot-768.png` — 768×900 px screenshot
- `screenshot-390.png` — 390×1135 px screenshot
- `capture.json` — design tokens, the layout at each width (`layouts`), layout outline (positions in CSS px), headings, links, forms, picture sizes and visible text

Clean room: only what a visitor sees was kept. The page's HTML, CSS rules, scripts, requests and errors weren't read.

## Design at a glance

- Fonts: `"JetBrains Mono", "JetBrains Mono Fallback", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`, `Inter, "Inter Fallback", system-ui, -apple-system, "Segoe UI", sans-serif`
- Text sizes: `12px`, `14px`, `20px`, `24px`
- Text colours: `#111318`, `#5a6070`, `#ffffff`, `#065f46`, `#9f1239`, `#92400e`
- Backgrounds: `#efece6`, `#ffffff`, `#f7f6f2`, `#2b50ec`, `#d1fae5`, `#ffe4e6`
- Corner radii: `8px`, `6px`, `9999px`, `12px`
- Spacing (padding, gaps, margins): `16px`, `12px`, `4px`, `8px`, `24px`, `10px`, `2px`, `14px`, `32px`, `20px`
- Content widths: `1024px`

## Layout at each width

### 1440 px (no sideways scroll)

Headings 20/24/14 px, text 14 px.

- header "ProofDesk": padding 0 0 24 0, gap 16
- main "System Health Status": padding 0 0 0 0, 2 per row
- section "System Health Status": padding 24 24 24 24, 2 per row, background #ffffff
- section "CONFIGURED CELERY PIPELINE QUEUES": padding 24 24 24 24, 2 per row, background #ffffff

### 768 px (no sideways scroll)

Headings 20/24/14 px, text 14 px.

- header "ProofDesk": padding 0 0 24 0, gap 16
- main "System Health Status": padding 0 0 0 0, 2 per row
- section "System Health Status": padding 24 24 24 24, 2 per row, background #ffffff
- section "CONFIGURED CELERY PIPELINE QUEUES": padding 24 24 24 24, 2 per row, background #ffffff

### 390 px (no sideways scroll)

Headings 20/24/14 px, text 14 px.

- header "ProofDesk": padding 0 0 24 0, gap 16, 3 per row
- main "System Health Status": padding 0 0 0 0, 3 per row
- section "System Health Status": padding 24 24 24 24, 2 per row, background #ffffff
- section "CONFIGURED CELERY PIPELINE QUEUES": padding 24 24 24 24, 3 per row, background #ffffff

## Headings

- ProofDesk
  - System Health Status
    - CONFIGURED CELERY PIPELINE QUEUES
