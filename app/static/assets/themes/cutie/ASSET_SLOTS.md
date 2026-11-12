# Cutie Patootie Companion Asset Slots

This folder holds lightweight SVG companions for the **Cutie Patootie** workspace theme.

## Original Teddy Bear Companions
These are original Life Inbox SVG illustrations ready to use:
- `teddy-waving.svg` — Home greeting companion
- `teddy-sitting.svg` — Quick Capture / neutral cozy companion
- `teddy-book.svg` — Empty Library state companion
- `teddy-sleeping.svg` — Focus Capsule & loading state companion
- `teddy-star.svg` — Tasks empty / completion companion
- `teddy-heart.svg` — Capture success & Ask companion

## Character Asset Slots (`doraemon` & `shinchan`)
Because copyrighted character artwork must not be scraped or distributed without a license, these two paths serve as clearly defined **asset slots**:

1. **Doraemon slot:** `app/static/assets/themes/cutie/doraemon-slot.svg`
   - Currently populated with an original blue robotic-cat-inspired SVG placeholder.
   - Placements: Home greeting/quick-capture accent, Library empty state, Capture view, Focus Capsule.

2. **Shinchan slot:** `app/static/assets/themes/cutie/shinchan-slot.svg`
   - Currently populated with an original cheerful cartoon-child-inspired SVG placeholder.
   - Placements: Capture view composer accent, Ask chat identity / celebration accents, Home companion rotation.

### Swapping Authorized Artwork
To plug in your own authorized artwork without editing application code:
- Replace `doraemon-slot.svg` and/or `shinchan-slot.svg` with your licensed SVG (recommended 1:1 square `viewBox`).
- If using PNG/WebP instead of SVG, update `SLOT_ASSETS` in `app/static/themes.js`.
