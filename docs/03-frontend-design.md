# Phase 3A: Frontend Design Plan — Sisa

**Document Status**: Phase 3A Design-First Specification (M3 — authored and reviewed prior to `/web` implementation).  
**Alignment**: 100% aligned with Phase 1 (`docs/01-product-brief.md`), Phase 2 `/v1` `camelCase` contracts (`docs/02-system-design.md`), and `PROJECT.md § Code Layout`.  
**Conventions**: Operational schedules use `Asia/Kuala_Lumpur` (**MYT**, UTC+8, zero DST). Financial figures use Malaysian Ringgit (**MYR / RM**).

---

## 1. Named 6-Colour Kopitiam & Commercial Kitchen Palette

Sisa rejects default SaaS indigo/violet gradients and harsh `#FFFFFF` full-page canvases that glare under 05:00 AM fluorescent kitchen tube lights. Every hue is anchored in traditional Malaysian kopitiam tables, stainless prep rails, and local ingredients.

### 1.1 Palette Tokens & Cultural Origins

| # | Token Name | CSS Variable | Hex | Cultural & Kitchen Origin | Primary UI Role |
|---|---|---|---|---|---|
| **1** | **Marble Kopitiam** | `--color-marble` | `#F6F2E9` | Traditional Nanyang marble-top coffee-shop table | Primary page & tablet canvas (reduces fluorescent glare during `05:00–06:30 MYT` pre-dawn prep) |
| **2** | **Kopi Kaw** | `--color-kopi` | `#1E1714` | Dark-roasted Liberica *kopi O* espresso | Primary ink (body, headings, numeric readouts, `/today` prep ticket text) and dark public hero/CTA band background |
| **3** | **Stainless Pass** | `--color-pass` | `#475156` | Brushed stainless-steel kitchen pass & order-chit rail | Secondary metadata text, table column headers, `visx` axis labels, structural dividers (with derived hairlines) |
| **4** | **Pandan Leaf** | `--color-pandan` | `#195A3C` | Fresh pandan leaf & traditional *kaya* infusion | Primary CTAs, `"Prepped"` completed state, `P50` forecast median line, `P10–P90` fan band (at `15%` opacity), positive `MYR` savings |
| **5** | **Sambal Terracotta** | `--color-sambal` | `#B4361E` | Roasted chili *sambal* & claypot terracotta | Waste loss (`MYR` / `kg`), stockout/over-forecast alerts, actuals exceeding `P90`, destructive confirmations |
| **6** | **Kopitiam Ticket Amber** | `--color-amber` | `#E8A838` | Laminated kopitiam order chit & toasted *kaya* butter | Tier 1/2 `isFallback` warning banner fill, active shift/batch highlight badges, dark-band (`#1E1714`) callout markers |

> **Derived Surface & Elevation Rule (Zero Extra Brand Hues)**:  
> Elevated form inputs, modals, and ticket cards may use **Porcelain White** (`#FFFFFF`, evocative of kopitiam porcelain cups), derived hairline borders (`color-mix(in srgb, #1E1714 14%, #F6F2E9)`), and the `15%` Pandan uncertainty fill (`rgba(25, 90, 60, 0.15)`, resolving to `#D5DBCF` over `#F6F2E9`). No additional brand hues are permitted.

### 1.2 Verified WCAG 2.1 Contrast Matrix

Every foreground/background pairing below is mathematically verified using WCAG 2.1 relative luminance $L = 0.2126 R_{\text{lin}} + 0.7152 G_{\text{lin}} + 0.0722 B_{\text{lin}}$ and contrast ratio $(L_{\text{hi}} + 0.05) / (L_{\text{lo}} + 0.05)$:

| Foreground | Background | Exact Ratio | WCAG 2.1 Rating | Allowed Usage Rule |
|---|---|---|---|---|
| `Kopi Kaw (#1E1714)` | `Marble Kopitiam (#F6F2E9)` | **15.82:1** | **AAA** (`>= 7:1`) | Body copy, prep task titles, table cells, hero numbers |
| `Kopi Kaw (#1E1714)` | `Porcelain White (#FFFFFF)` | **17.68:1** | **AAA** (`>= 7:1`) | Elevated ticket cards, inputs, modals |
| `Stainless Pass (#475156)` | `Marble Kopitiam (#F6F2E9)` | **7.29:1** | **AAA** (`>= 7:1`) | Secondary labels, MYT timestamps, muted metadata, axis ticks |
| `Stainless Pass (#475156)` | `Porcelain White (#FFFFFF)` | **8.14:1** | **AAA** (`>= 7:1`) | Secondary labels inside elevated cards & table headers |
| `Pandan Leaf (#195A3C)` | `Marble Kopitiam (#F6F2E9)` | **7.32:1** | **AAA** (`>= 7:1`) | Links, positive MYR savings text, `P50` curve & markers |
| `Pandan Leaf (#195A3C)` | `Porcelain White (#FFFFFF)` | **8.17:1** | **AAA** (`>= 7:1`) | Positive economics inside elevated cards |
| `Sambal Terracotta (#B4361E)` | `Marble Kopitiam (#F6F2E9)` | **5.39:1** | **AA** (`>= 4.5:1`) | Waste `MYR` loss numbers, error labels, alert icons |
| `Sambal Terracotta (#B4361E)` | `Porcelain White (#FFFFFF)` | **6.02:1** | **AA** (`>= 4.5:1`) | Validation errors & overage indicators in cards |
| `Marble Kopitiam (#F6F2E9)` | `Kopi Kaw (#1E1714)` | **15.82:1** | **AAA** (`>= 7:1`) | Dark public hero/footer text, top navigation bar |
| `Marble Kopitiam (#F6F2E9)` | `Pandan Leaf (#195A3C)` | **7.32:1** | **AAA** (`>= 7:1`) | Primary CTA buttons, `"Prepped"` active pill text |
| `Marble Kopitiam (#F6F2E9)` | `Sambal Terracotta (#B4361E)` | **5.39:1** | **AA** (`>= 4.5:1`) | `"Log Waste"` / destructive confirmation button text |
| `Marble Kopitiam (#F6F2E9)` | `Stainless Pass (#475156)` | **7.29:1** | **AAA** (`>= 7:1`) | Neutral station badge / dark pill text |
| `Kopi Kaw (#1E1714)` | `Ticket Amber (#E8A838)` | **8.49:1** | **AAA** (`>= 7:1`) | `isFallback` warning banner text, offline/batch alert pills |
| `Ticket Amber (#E8A838)` | `Kopi Kaw (#1E1714)` | **8.49:1** | **AAA** (`>= 7:1`) | Dark-band callout metrics, `Q*` highlight markers on dark hero |
| `Kopi Kaw (#1E1714)` | `15% Pandan Fan (#D5DBCF)` | **12.51:1** | **AAA** (`>= 7:1`) | Tooltip/annotation labels over `P10–P90` uncertainty band |
| `Pandan Leaf (#195A3C)` | `15% Pandan Fan (#D5DBCF)` | **5.79:1** | **AA** (`>= 4.5:1`) | `P50` curve & quantile label inside `P10–P90` band |
| **`Ticket Amber (#E8A838)`** | **`Marble Kopitiam (#F6F2E9)`** | **1.86:1** | **FAIL (`< 3:1`)** | **EXPLICITLY PROHIBITED** for text, icons, or standalone borders on `#F6F2E9`. Always use `#E8A838` as a solid fill paired with `#1E1714` text (`8.49:1`) and a `#1E1714` / `#475156` border. |

### 1.3 Tailwind v4 Token Contract (`web/src/index.css`)

```css
@import "tailwindcss";

@theme inline {
  --color-marble: #F6F2E9;
  --color-kopi: #1E1714;
  --color-pass: #475156;
  --color-pandan: #195A3C;
  --color-sambal: #B4361E;
  --color-amber: #E8A838;
  --color-porcelain: #FFFFFF;

  --font-display: 'Fraunces', Georgia, 'Times New Roman', serif;
  --font-sans: 'Plus Jakarta Sans', Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
  --font-mono: 'JetBrains Mono', ui-monospace, 'SFMono-Regular', 'Cascadia Code', Consolas, monospace;
}
```

---

## 2. Typefaces, Roles, Tabular Rules & Offline Font Strategy

### 2.1 Typography Roles

| Role | Typeface | Weights & Features | Exact Scope | Fallback Stack |
|---|---|---|---|---|
| **Display / Editorial** | **`Fraunces`** | `600`, `700` (variable `opsz 9..144`, `SOFT 30`) | Public marketing headlines (`h1`, `h2` on `/`, `/how-it-works`, `/pricing`) and a restrained single `h1` header per authenticated route. Echoes painted Nanyang kopitiam shopfront signage. | `'Fraunces', Georgia, 'Times New Roman', serif` |
| **UI Sans** | **`Plus Jakarta Sans`** | `400`, `500`, `600`, `700` | Body copy, navigation links, `shadcn/ui` controls, station headers (`Kopi Bar`, `Pastry Counter`), SKU names, driver chips, onboarding mapping forms. High x-height aids arm's-length tablet reading. | `'Plus Jakarta Sans', Inter, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif` |
| **Tabular Monospace** | **`JetBrains Mono`** | `500`, `600`, `700` | **Mandatory** for all prep quantities (`47 pcs`), `MYR` / `RM` figures (`RM 13.20`), critical ratios (`CR 0.686`), `MYT` timestamps (`05:00 MYT`), `WAPE`/`Bias`/`Pinball Loss`/`Coverage80`, and `visx` SVG axis ticks & tooltips. | `'JetBrains Mono', ui-monospace, 'SFMono-Regular', 'Cascadia Code', Consolas, monospace` |

### 2.2 Tabular Numeric CSS Contract

All numeric tables, KPI readouts, `/today` prep counters, and SVG chart labels enforce fixed-width tabular numerals so columns align cleanly across virtualised rows and buttons never shift width when supervisors increment prep overrides:

```css
.font-tabular,
table,
td[data-numeric="true"],
[data-chart-tick] {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1, "zero" 1;
}
```

### 2.3 Offline Service Worker Font Caching

1. `web/index.html` loads `Fraunces`, `Plus Jakarta Sans`, and `JetBrains Mono` with `display=swap` so fallback system fonts render immediately with zero invisible-text (`FOIT`) delay.
2. `web/public/sw.js` intercepts font stylesheet (`fonts.googleapis.com`) and `.woff2` (`fonts.gstatic.com` or self-hosted `/fonts/*.woff2`) requests using a **stale-while-revalidate** cache (`sisa-fonts-v1`), ensuring kitchen tablets re-opening `/today` offline after first load retain exact typography and tabular alignments.

---

## 3. Six Design Principles Grounded in Malaysian Commercial Kitchens & Kopitiam Culture

1. **Wet-Hand & Tongs-Ready Tap Targets (`>= 44×44 px` Hard Floor; `48–56 px` Primary Actions)**  
   *Kitchen reality*: At `05:00 MYT`, outlet supervisors wear disposable gloves or handle wet cloths and tongs beside steam tables and fryers.  
   *Design rule*: Every interactive target on `/today` and `/waste` (station tabs, `-`/`+` batch override steppers, `"Mark Done"` prep checkoffs, waste reason pills, 10-second submit button) measures **`>= 44×44 px`** (`48×48 px` minimum on `/today` steppers, `>= 148×48 px` primary checkoff button), separated by **`>= 8 px` (`gap-2`)** gutters to eliminate mis-taps.

2. **Laminated Pass-Ticket Hierarchy (`< 2 Second` Arm's-Length Scan)**  
   *Kitchen reality*: Kopitiam crews clip physical paper chits onto a stainless pass rail at eye level; nobody hovers tooltips or reads multi-line prose mid-rush.  
   *Design rule*: Each `/today` ticket card locks **Station -> Hour Slot -> SKU Name -> Oversized Tabular `Q*` (`47 pcs`) -> Short Driver Chips (`Morning Rush`, `Light Rain`)** into consistent horizontal/vertical anchors legible at `70 cm` on `768–1024 px` landscape or portrait tablets.

3. **Station-by-Hour Spatial Grouping Across Malaysian Meal Waves**  
   *Kitchen reality*: Kitchen prep happens by physical station (`Kopi Bar`, `Toast & Egg`, `Hot Kitchen`, `Pastry Counter`) timed to Malaysia's service peaks (`05:00–06:00 Pre-Dawn`, `07:00–10:00 Morning Rush`, `12:00–14:00 Lunch`, `15:00–17:00 Tea`, `19:00–21:00 Buka Puasa`), never alphabetical SKU lists.  
   *Design rule*: `/today` groups prep tasks by `hour` and filters by `station` tabs, pinning the active `MYT` meal wave at the top; `/forecasts` exposes `outlet`, `item`, and `7-day` (`168h`) horizon controls alongside `station` context.

4. **Ringgit (`RM`) & Kilogram (`kg`) Accountability on Every Screen**  
   *Kitchen reality*: Operators manage food cost in *Ringgit thrown in the tong sampah* (`Co`) vs *Ringgit lost on an empty karipap tray* (`Cu`), not raw statistical loss functions.  
   *Design rule*: Pair every statistical distribution with MYR economics—showing `CR 0.686 (Cu RM 2.40 / Co RM 1.10)` and `+RM 16.80/hr` Newsvendor lift alongside `P10–P90` bands, expressing weekly `/waste` totals in both `kg` and `RM`, and optimizing `/waste` for a **10-second `22:00 MYT` entry flow** (`Tap Item -> Tap Qty/kg -> Tap Reason -> Submit`).

5. **Graceful Staleness Over Silent Failure (`isFallback` & Offline First-Class UX)**  
   *Kitchen reality*: Back-of-house shoplot Wi-Fi drops and occasional `04:00 MYT` batch delays must never lock a supervisor behind a spinner at `05:00 MYT`.  
   *Design rule*: `/today` hydrates immediately from `public/sw.js` + `IndexedDB`/`localStorage` (`sisa:today-prep-state`), surfaces an explicit sync badge (`Online · Synced`, `Offline · Cached Locally`, or `Pending Sync (N)`), and renders a persistent, high-contrast **`Ticket Amber (#E8A838)` + `Kopi Kaw (#1E1714)`** (`8.49:1`) `role="status"` warning banner whenever `isFallback === true` (`FALLBACK_PRIOR_HORIZON`, `FALLBACK_SHIFTED_DAY`, or `CLIENT_OFFLINE_CACHE`), keeping all checkoff and waste buttons active.

6. **Zero Motion on the Kitchen Pass, Expressive Craft on the Storefront**  
   *Kitchen reality*: Pulsing KPI skeletons, animated number counters, and sliding drawers cause eye fatigue during pre-dawn shifts and delay rapid tablet taps.  
   *Design rule*: Public marketing routes (`/`, `/how-it-works`, `/pricing`) showcase Bike Bear-inspired slanted geometry and restrained motion (`<= 2` React Bits components + `prefers-reduced-motion`), while all 6 authenticated operational routes (`/onboarding`, `/today`, `/forecasts`, `/waste`, `/model-lab`, `/settings`) run with **zero decorative animations**.

---

## 4. Visual Inspiration & Motion Contract

### 4.1 Bike Bear (`bikebear.com.my`) Inspiration — Public Pages Only (`/`, `/how-it-works`, `/pricing`)

1. **Slanted / Diagonal Column Geometry**:
   - Public page bands transition along crisp diagonal wedges (`clip-path: polygon(0 0, 100% 3.5vw, 100% 100%, 0 calc(100% - 3.5vw))` or `SlantedSection` wrappers) evoking angled marble counter edges and torn kopitiam order chits.
   - Inner content grids remain level (`0deg`) so `Fraunces` headlines, `Plus Jakarta Sans` copy, and the live `visx` quantile fan chart never distort.
   - `/` Landing opens with an asymmetric `5-column` MYR value proposition on the left and a `7-column` live interactive **`visx` v4 Quantile Fan Chart** on the right (no stock photography).
2. **Subtle Fluid / Geometric Canvas Backdrop**:
   - Inside dark `Kopi Kaw (#1E1714)` slanted hero/CTA bands, a low-opacity ambient geometric/ASCII ledger canvas provides visual depth without competing with the `visx` forecast chart foreground.

### 4.2 Exact `React Bits` Budget (`<= 2` Components Total, Public Pages ONLY)

- **License Compliance**: React Bits (`reactbits.dev`) uses **MIT + Commons Clause**—permitted for personal/portfolio and commercial web applications when copied into repo source (`src/components/public/`), prohibited from resale/redistribution as a standalone UI library.
- **React 19 Peer-Safety Rule**: Only zero-legacy-dependency React Bits components are permitted (no `framer-motion`, `gsap`, or `three` imports). Exact repo budget = **2 components**:

| # | React Bits Component | Target Path (`web/src/...`) | Engine | Allowed Pages | `prefers-reduced-motion` Behavior |
|---|---|---|---|---|---|
| **1** | **`Squares`** | `components/public/Squares.tsx` | 2D HTML5 `<canvas>` | `/` Landing hero dark band & `/pricing` CTA band only | Subscribes to `window.matchMedia('(prefers-reduced-motion: reduce)')`; draws one static frame and halts `requestAnimationFrame`. |
| **2** | **`ShinyText`** | `components/public/ShinyText.tsx` | Pure CSS linear-gradient sweep | `/` eyebrow badge (`"04:00 MYT Prep Ready"`) & `/how-it-works` badge | Frozen static high-contrast ink via `@media (prefers-reduced-motion: reduce)`. |

### 4.3 `prefers-reduced-motion: reduce` Global & JS Enforcement

1. **CSS Global Kill-Switch (`web/src/index.css`)**:
   ```css
   @media (prefers-reduced-motion: reduce) {
     *,
     *::before,
     *::after {
       animation-duration: 0.01ms !important;
       animation-iteration-count: 1 !important;
       transition-duration: 0.01ms !important;
       scroll-behavior: auto !important;
     }
   }
   ```
2. **JS `MediaQueryList` Canvas Pause (`Squares.tsx`)**: Before scheduling `requestAnimationFrame`, check `const mql = window.matchMedia('(prefers-reduced-motion: reduce)')`. If `mql.matches`, render a single static grid frame and return. Attach `mql.addEventListener('change', ...)` to cancel active animation frames immediately if the user toggles reduced motion mid-session.

### 4.4 Strict Zero-Decorative-Animation Policy in All 6 Authenticated Views

Inside `/onboarding`, `/today`, `/forecasts`, `/waste`, `/model-lab`, and `/settings`:
- **NEVER** import `Squares`, `ShinyText`, or any file from `src/components/public/`.
- **NEVER** use `animate-pulse`, `animate-bounce`, `animate-ping`, keyframe entrance staggers, parallax, animated number count-ups, or spring drawer transitions.
- **NEVER** animate `visx` SVG path drawing or bar growth (`AreaClosed`, `LinePath`, `Bar` render data immediately; only functional pointer crosshair/tooltip tracking is allowed).
- Enforce structurally via `[data-auth-shell]` CSS suppression in `src/index.css` and automated Vitest/Playwright assertions verifying zero running CSS animations inside `/today` and sibling authenticated views.

---

## 5. ASCII Wireframes (Required Views: Landing, Today, Forecast Explorer)

### 5.1 Landing (`/`) — Real `visx` Quantile Fan Chart Hero + Slanted Bike Bear Geometry

```text
+--------------------------------------------------------------------------------------------------+
| [SISA]  Kopitiam & Chain Prep AI         How It Works    Pricing    [Open App ->]  [Start Audit] |
+--------------------------------------------------------------------------------------------------+
| \  DARK KOPI KAW (#1E1714) HERO BAND + Subtle Squares Canvas / ASCII Ledger Backdrop            \ |
|  \  (Disabled cleanly to static frame when prefers-reduced-motion: reduce is active)             \|
|                                                                                                  |
|  LEFT (5 cols — Fraunces + Plus Jakarta Sans)      RIGHT (7 cols — Live visx QuantileFanChart)   |
|  --------------------------------------------      --------------------------------------------  |
|  [ShinyText: 04:00 MYT SLA · 5–50 Outlets]         +------------------------------------------+  |
|                                                    | Bangsar Kopitiam (BGS-01) · Pastry Counter |  |
|  Prep the exact Karipap & Kopi batch               | Curry Puff (Karipap) — Forecast vs Actual|  |
|  before 05:00 AM — not by gut feel.                |                                          |  |
|                                                    | Units                                    |  |
|  Sisa turns your POS sales, Ramadan shifts,        | 60 |          ◆ Q* = 47 pcs              |  |
|  and rain forecasts into station-by-hour           | 50 |        .:◆:.  (P90: 56)             |  |
|  Newsvendor prep lists that cut RM waste           | 40 |      .::===::. <--- P50 (40) / Act(48)|  |
|  without starving your morning rush.               | 30 |    .:::  === :::.  (P10: 28)         |  |
|                                                    | 20 |  .::     ===    ::.                 |  |
|  [ Upload 90-Day POS CSV ]  [ Try /today Tablet ]  | 10 |.:       ===      ::.               |  |
|                                                    |  0 +-------------------------------------+  |
|  +----------------------------------------------+  |    06:00   08:00   12:00   16:00   20:00   |  |
|  | Worked Gain (08:00 MYT Peak): +RM 16.80/hr   |  |    [Band: P10-P90] [— P50] [-- Actual]   |  |
|  | Cu RM 2.40 / Co RM 1.10 -> CR 0.686 (Q* 47)  |  |    [◆ Q* Optimal Prep = 47 pcs]           |  |
|  +----------------------------------------------+  +------------------------------------------+  |
|                                                                                                  |
\--------------------------------------------------------------------------------------------------\
 \  SLANTED DIAGONAL BAND (Bike Bear-inspired clip-path: polygon(...) · Level 0deg inner columns)  \
  \------------------------------------------------------------------------------------------------\
   | 04:00 MYT Nightly Run   | 05:00 MYT Offline Tablet  | 22:00 MYT 10-Sec Waste | MY Domain     |
   | LightGBM P10/P50/P90    | Station & hour checkoffs  | Track kg & RM loss vs  | State holidays|
   | across 7-day horizon    | >=44x44px, works offline  | avoided stockout RM    | & Ramadan     |
   +-------------------------+---------------------------+------------------------+---------------+
```

### 5.2 Today (`/today`) — Tablet-First Supervisor Prep List (`>= 44×44 px` Targets + Offline + `isFallback` Banner)

```text
+--------------------------------------------------------------------------------------------------+
| [SISA]  Today | Forecasts | Waste | Model Lab | Settings       [Outlet: Bangsar Kopitiam v]      |
|         Thu, 26 Nov 2026 · 05:18 MYT (UTC+8)        [● Offline · Cached · Last sync 05:02 MYT]   |
+--------------------------------------------------------------------------------------------------+
| [!] WARNING (role="status" — #E8A838 bg / #1E1714 ink, 8.49:1 — shown when isFallback === true): |
|     Using yesterday's 7-day forecast for today (FALLBACK_PRIOR_HORIZON)                          |
|     Last night's 04:00 MYT refresh did not complete. Prep targets below come from 25 Nov's       |
|     Day+2 projection (generated 25 Nov 01:42 MYT) — double-check hero items before peak rush.    |
+--------------------------------------------------------------------------------------------------+
| STATION FILTER TABS (min-height >= 44px, gap >= 8px):                                            |
| [ All (16) ]  [ Kopi Bar (4) ]  [ Toast & Egg (3) ]  [ Hot Kitchen (5) ]  [ Pastry Counter (4) ] |
| Progress: [████████████░░░░░░] 11 / 16 prepped (69%)                [ Quick Log Waste (10s) -> ] |
+--------------------------------------------------------------------------------------------------+
| HOUR GROUP: 08:00 – 09:00 MYT (Morning Rush)                                                     |
| +----------------------------------------------------------------------------------------------+ |
| | Curry Puff (Karipap)  [Pastry Counter]  SKU: PST-KRP-01          Drivers: Morning Rush, Rain | |
| | Target Q*: 47 pcs   (P10: 28 · P50: 40 · P90: 56 · CR 0.686)                                 | |
| |                                                                                              | |
| |   [  -  ]     47 pcs     [  +  ]              [  ✓ Mark Done  ]   (All controls >= 48x48 px) | |
| |   (48x48)   (override)   (48x48)                 (148x48 px)                                 | |
| +----------------------------------------------------------------------------------------------+ |
| | Egg Tart (Dan Tat)    [Pastry Counter]  SKU: PST-EGT-02          Drivers: Morning Rush       | |
| | Target Q*: 36 pcs   (Batch: 12 pcs / 3 trays · P50: 32)                                      | |
| |                                                                                              | |
| |   [  -  ]     36 pcs     [  +  ]              [ ✓ Completed (36) ]                           | |
| +----------------------------------------------------------------------------------------------+ |
| HOUR GROUP: 09:00 – 10:00 MYT                                                                    |
| | Kaya Butter Toast     [Toast & Egg]     SKU: TST-KYA-01          Target Q*: 64 pcs  [ Prep ] | |
+--------------------------------------------------------------------------------------------------+
```

### 5.3 Forecast Explorer (`/forecasts`) — HQ Ops Explorer (`visx` Fan Chart + Virtualised/Pinned `TanStack Table` v8)

```text
+--------------------------------------------------------------------------------------------------+
| [SISA]  Today | Forecasts | Waste | Model Lab | Settings                  HQ Ops · Chain View    |
+--------------------------------------------------------------------------------------------------+
| [ Optional role="status" Ticket Amber banner slot when isFallback === true ]                     |
+--------------------------------------------------------------------------------------------------+
| CONTROLS: [Outlet: Bangsar Kopitiam v] [Item: Curry Puff (Karipap) v] [Horizon: 7 Days (168h) v] |
|           [x] Compare Last Week Actual   [x] Overlay Newsvendor Q*     Model: lgbm_q_v2.4.0      |
+--------------------------------------------------------------------------------------------------+
| +----------------------+ +----------------------+ +----------------------+ +-------------------+ |
| | Critical Ratio (CR)  | | Peak Q* (08:00 MYT)  | | 7-Day P50 Demand     | | Item Economics    | |
| | 0.686 (69th pct)     | | 47 pcs (+7 safety)   | | 1,840 pcs (+4.8% WoW)| | Cu RM2.40/Co 1.10 | |
| +----------------------+ +----------------------+ +----------------------+ +-------------------+ |
+--------------------------------------------------------------------------------------------------+
| visx QuantileFanChart (P10-P90 Shaded Band · P50 Solid · Last Week Dashed · Q* Markers)          |
| 60 |      ◆ Q*                                     ◆ Q*                                          |
| 40 |    .:=:..     ◆                    .::=::.  .:=:..     <-- Tooltip: Thu 08:00 MYT           |
| 20 |  .:: -- ::..:==:.               .::  ---  ::  -- ::.       P10 28 | P50 40 | P90 56         |
|  0 +-------------------------------------------------------     Last Wk: 38 | Q*: 47 pcs         |
|    Thu 26 Nov        Fri 27 Nov        Sat 28 Nov       ...     Drivers: Morning Rush, Rain      |
+--------------------------------------------------------------------------------------------------+
| VIRTUALISED & PINNED TanStack Table v8 (ForecastGrid — useFlushSync: false, 168 hourly rows)     |
| +-------------------+-------------------+-------+-------+-------+--------+----------+----------+ |
| | PINNED: Date/Hour | PINNED: Item      | P10 ↕ | P50 ↕ | P90 ↕ | Q* ↕   | LastWk ↕ | Drivers  | |
| +-------------------+-------------------+-------+-------+-------+--------+----------+----------+ |
| | 26 Nov 07:00 MYT  | Curry Puff (KRP)  |    18 |    26 |    36 |  31    |       24 | Early    | |
| | 26 Nov 08:00 MYT  | Curry Puff (KRP)  |    28 |    40 |    56 |  47    |       38 | Rush,Rain| |
| | 26 Nov 09:00 MYT  | Curry Puff (KRP)  |    22 |    31 |    44 |  37    |       30 | Morning  | |
| | ... (virtualised viewport max-h 360px, cursor pageInfo: showing 168 of 168 hourly rows) ...    | |
| +-------------------+-------------------+-------+-------+-------+--------+----------+----------+ |
+--------------------------------------------------------------------------------------------------+
```

---

## 6. Component & Tech Architecture Mapping (All 9 Routes)

### 6.1 Domain Contracts (`web/src/types/domain.ts`) — 100% Phase 2 `/v1` `camelCase` Parity

All TypeScript interfaces mirror `docs/02-system-design.md` §4.1, §4.2, §4.4, §4.6, and §5.3 verbatim:

- **`Outlet`**: `outletId`, `chainId`, `code`, `name`, `state`, `weekendPattern` (`'SAT_SUN' | 'FRI_SAT'`), `schoolGroup` (`'A' | 'B'`), `timezone` (`'Asia/Kuala_Lumpur'`), `businessDayCutoffHour` (`0 | 4`), `halalStatus` (`'halal_certified' | 'muslim_friendly' | 'non_halal'`), `operatingHours` (`{ openHour, closeHour, is24h }`), `stations` (`string[]`), `posProvider` (`'storehub' | 'feedme' | 'qashier' | 'loyverse' | 'csv'`), `isActive`, `updatedAt`.
- **`MenuItem`**: `itemId`, `chainId`, `skuCode`, `name`, `category`, `station`, `unit` (`'pcs' | 'cups' | 'portions' | 'bowls'`), `unitWeightKg`, `batchSize`, `shelfLifeHours`, `unitCostMyr`, `sellingPriceMyr`, `disposalCostMyr`, `salvageValueMyr`, `marginCuMyr`, `wasteCostCoMyr`, `criticalRatio`, `posAliases` (`string[]`), `outletOverrides`, `isActive`, `updatedAt`.
- **`HourlyForecastPoint`**: `hour` (`0..23`), `tsMyt` (`ISO +08:00`), `p10`, `p50`, `p90`, `actual` (`number | null`), `lastWeekActual` (`number | null`), `recommendedPrepQty`, `drivers?` (`string[]`).
- **`PrepTask`**: `taskId`, `outletId`, `itemId`, `itemName`, `station`, `hour`, `recommendedPrepQty`, `p10`, `p50`, `p90`, `criticalRatio`, `drivers` (`string[]`), `status` (`'pending' | 'completed' | 'skipped'`), `actualPreppedQty` (`number | null`), `updatedAt?`, `idempotencyKey?`.
- **`WasteLogEntry`**: `wasteLogId`, `outletId`, `itemId`, `itemName?`, `station?`, `businessDate`, `kg`, `qtyUnits`, `unitCostMyrSnapshot?`, `myrLoss`, `reason` (`'end_of_day_unsold' | 'burnt_spoiled' | 'over_prepped' | 'quality_reject' | 'other'`), `notes?`, `loggedAt` (`ISO +08:00`), `idempotencyKey?`.
- **`ModelVersion`**: `modelVersionId`, `chainId`, `name`, `algorithm` (`'seasonal_naive' | 'ets' | 'lgbm_quantile'`), `mlflowRunId`, `artifactUri`, `featureSchemaVersion`, `trainedAt`, `backtestWindow` (`{ startDate, endDate, folds }`), `wape`, `bias`, `pinballLoss`, `metricsDetail` (`{ pinballP10, pinballP50, pinballP90, coverage80 }`), `status` (`'champion' | 'challenger' | 'archived'`), `promotedAt`, `promotedBy`.
- **`DataQualityReport`**: `totalRows`, `validRows`, `invalidRows`, `duplicateRows`, `dateSpanDays`, `timezoneAssumed` (`'Asia/Kuala_Lumpur' | 'naive_tz_assumed_myt'`), `unmappedSkus` (`string[]`), `posProvider?`, `columnMapping` (`Record<string, string>`).
- **`FreshnessMeta` + `isFallback`**: `isFallback: boolean`, `freshness: { status: 'READY' | 'FALLBACK_PRIOR_HORIZON' | 'FALLBACK_SHIFTED_DAY' | 'CLIENT_OFFLINE_CACHE', sourceRunDate: string, generatedAtMyt: string, banner: { severity: 'warning' | 'info', title: string, message: string } | null }`.

### 6.2 Nine-Route Map (`web/src/router.tsx`)

| # | Route | View (`src/routes/`) | Audience & Layout | Mirrored `/v1` Endpoints & Key Behavior | Persistence Key & TanStack Query Hooks |
|---|---|---|---|---|---|
| **1** | `/` | `LandingPage.tsx` | **Public** · `PublicLayout` · Bike Bear slanted geometry + `Squares` + `ShinyText` (`prefers-reduced-motion`) | Sample slice of `GET /v1/forecasts` (`out_bangsar_01` × `itm_curry_puff`, `CR 0.6857`, `Q* = 47 pcs`, `+RM 16.80/hr` worked gain) rendered via real `visx` `QuantileFanChart` | Fixture-only (`src/data/fixtures.ts`) · `useLandingSampleForecast()` |
| **2** | `/how-it-works` | `HowItWorksPage.tsx` | **Public** · `PublicLayout` · Slanted bands + `ShinyText` badge (`prefers-reduced-motion`) | Plain-language Model Card from `ModelVersion` (`seasonal_naive` -> `ets` -> `lgbm_quantile`, `wape: 0.168`, `bias: 0.014`, `pinballLoss: 1.42`, `coverage80: 0.804`) + Malaysian drivers (holidays, KPM A/B, Ramadan *buka puasa*, weather) + Phase 1 boundaries | Fixture-only · `usePublicModelCard()` |
| **3** | `/pricing` | `PricingPage.tsx` | **Public** · `PublicLayout` · Slanted MYR pricing columns + `Squares` CTA band (`prefers-reduced-motion`) | Per-outlet **MYR (`RM`)** tiers for 5–50 outlet chains + interactive outlet-count ROI estimator grounded in Newsvendor waste reduction (`RM`) | Local component state -> CTA routes to `/onboarding` |
| **4** | `/onboarding` | `OnboardingPage.tsx` | **Auth / New Chain** · `AppLayout` · **Zero decorative animations** | Role/chain sign-in + `POST /v1/ingest/pos-webhook` setup (`storehub`, `feedme`, `qashier`, `loyverse`) OR `POST /v1/ingest/csv` (90-day CSV upload + sample CSV loader + interactive column mapper) -> `DataQualityReport` + mapped `Outlet[]`/`MenuItem[]` | `sisa:onboarding-state` · `useOnboardingState()`, `useRunCsvIngestionMutation()` |
| **5** | `/today` | `TodayPage.tsx` | **Auth / Supervisor** (tablet-first) · `AppLayout` · **Zero decorative animations** | `GET /v1/prep/today` (`isFallback`, `freshness.banner` `role="status"`, `PrepTask[]` grouped by `station` & `hour` MYT) + `PATCH /v1/prep/tasks/{taskId}` (`>=44×44px` steppers & checkoffs, `idempotencyKey`) | `sisa:today-prep-state` (`IndexedDB` + `localStorage` mirror) + `public/sw.js` · `useTodayPrep()`, `useTogglePrepTaskMutation()`, `useOnlineSyncStatus()` |
| **6** | `/forecasts` | `ForecastsPage.tsx` | **Auth / HQ Ops** · `AppLayout` · **Zero decorative animations** | `GET /v1/forecasts` (`HourlyForecastPoint[]` P10/P50/P90 vs `lastWeekActual`, `recommendedPrepQty`, `criticalRatio`, `isFallback`, `freshness.banner`) + `GET /v1/forecasts/grid` (sortable, pinned, virtualised `ForecastGrid`) | Reads `sisa:settings` for live `CR`/`Q*` re-projection · `useForecastSeries()`, `useForecastGrid()` |
| **7** | `/waste` | `WastePage.tsx` | **Auth / Supervisor & HQ** · `AppLayout` · **Zero decorative animations** | `POST /v1/waste-logs` (10-second entry: outlet/item/qty or kg/reason -> computes `myrLoss`) + `GET /v1/waste-logs` (`WasteGrid` virtualised/pinned/sortable) + `GET /v1/waste-logs/summary` (`WasteBarChart` weekly `kg` & `RM`) | `sisa:waste-logs` · `useWasteLogs()`, `useWasteSummary()`, `useCreateWasteLogMutation()` |
| **8** | `/model-lab` | `ModelLabPage.tsx` | **Auth / DS Admin** · `AppLayout` · **Zero decorative animations** | `GET /v1/models` (`ModelVersion[]` champion vs challenger vs baselines) + `GET /v1/models/{id}/backtests` (`BacktestChart` 8-fold WAPE/Bias/Pinball & `DriftChart` + 5 promotion gates) + `POST /v1/models/{id}/promote` (confirmed promotion) | `sisa:model-champion` · `useModelVersions()`, `useModelBacktests()`, `usePromoteModelMutation()` |
| **9** | `/settings` | `SettingsPage.tsx` | **Auth / Admin** · `AppLayout` · **Zero decorative animations** | `GET/POST/PATCH /v1/outlets` (`state`, `weekendPattern`, `schoolGroup`, `halalStatus`, `stations`, `operatingHours`) + `GET/PATCH /v1/items` (`unitCostMyr`, `sellingPriceMyr`, `disposalCostMyr`, `salvageValueMyr`, `batchSize`, live `Cu`/`Co`/`CR` + `Cu <= 0` guardrail) + user role matrix | `sisa:settings` · `useOutlets()`, `useItems()`, `useUpdateItemEconomicsMutation()`, `useUpdateOutletMutation()` |

### 6.3 Library & Architecture Mapping (`PROJECT.md § Code Layout`)

| Layer / Directory (`web/...`) | Technical Standard & Hard Guardrails |
|---|---|
| **`shadcn/ui` (`src/components/ui/*`)** | Radix UI primitives (`@radix-ui/*`) + `cva` + `cn()` (`clsx` + `tailwind-merge`) using React 19 `data-slot` prop patterns (no `React.forwardRef` boilerplate): `Button`, `Card`, `Badge`, `Input`, `Select`, `Tabs`, `Table`, `Alert`, `AlertDialog`, `Dialog`, `Switch`, `Progress`. |
| **`TanStack Router` (`src/router.tsx`)** | Code-based route tree defining all 9 routes, isolating `PublicLayout` (routes 1–3) from `AppLayout` (routes 4–9, `[data-auth-shell]`). |
| **`TanStack Query` (`src/main.tsx`, `src/lib/queries.ts`)** | `QueryClient` configured with `networkMode: 'offlineFirst'` so `/today` and `/waste` render cached data and queue mutations seamlessly offline. Editing `MenuItem` economics in `sisa:settings` invalidates and re-projects `CR` and `Q*(CR)` across `/today` and `/forecasts` (mirroring Phase 2 §4.7). |
| **`TanStack Table` v8 + `TanStack Virtual` (`src/components/tables/*`)** | `ForecastGrid.tsx` (`/forecasts`) and `WasteGrid.tsx` (`/waste`) use `@tanstack/react-table` v8 (`getSortedRowModel`, `enableColumnPinning` pinning left `dateHour`/`itemName` or `itemName`/`loggedAt` columns) paired with `@tanstack/react-virtual` v3 configured strictly with **`useFlushSync: false`** to prevent React 19 scroll-phase `flushSync` warnings. |
| **`@visx/*` v4 (`src/components/charts/*`)** | **Strictly `^4.0.0` root package imports ONLY** (`@visx/shape`, `@visx/scale`, `@visx/axis`, `@visx/grid`, `@visx/group`, `@visx/tooltip`, `@visx/responsive`, `@visx/curve` — zero `/lib/...` deep imports):<br>• `QuantileFanChart.tsx`: Built from primitives (`AreaClosed` for `P10–P90` ribbon, `LinePath` for `P50`, dashed `lastWeekActual`, `actual`, `GlyphCircle` / threshold line for `Q*`).<br>• `BacktestChart.tsx`: 8-fold rolling-origin `WAPE` & `Pinball Loss` comparison (`SeasonalNaive` vs `AutoETS` vs `LightGBM`).<br>• `DriftChart.tsx`: Rolling residual bias & PSI drift threshold band.<br>• `WasteBarChart.tsx`: Daily/weekly waste `MYR` and `kg` bars (`@visx/shape` `Bar`). |
| **Offline `/today` (`public/sw.js` + `src/lib/storage.ts`)** | **Layer A (`public/sw.js`)**: Precaches HTML shell, Vite JS/CSS bundles, and fonts; network-first navigation with cache fallback + stale-while-revalidate static assets.<br>**Layer B (`src/lib/storage.ts`)**: `IndexedDB` (`sisa-offline-db`) mirrored with `localStorage` across the 5 canonical keys (`sisa:onboarding-state`, `sisa:today-prep-state`, `sisa:waste-logs`, `sisa:model-champion`, `sisa:settings`). Stores `pendingMutations[]` keyed by `idempotencyKey` and `lastSyncedAtMyt`. |

---

## 7. Design Critique & Revision Log (Anti-Generic-SaaS Audit)

During Phase 3A design review, the initial wireframe and visual draft was audited against generic B2B SaaS defaults. Every generic pattern detected was explicitly revised to ground Sisa in Malaysian kopitiams and commercial kitchens:

| # | Generic SaaS Default Caught in First Draft | Why It Fails Sisa's Malaysian Kitchen Domain | Concrete Revision Applied in This Plan |
|---|---|---|---|
| **1** | **Indigo / Violet / Cool Slate on `#FFFFFF`** (`#6366F1` / `#0F172A`) | Looks like a generic AI dashboard template and creates harsh fluorescent glare on counter tablets at `05:00 MYT`. | Replaced with the 6-colour Kopitiam palette: `Marble Kopitiam (#F6F2E9)`, `Kopi Kaw (#1E1714)`, `Stainless Pass (#475156)`, `Pandan Leaf (#195A3C)`, `Sambal Terracotta (#B4361E)`, and `Kopitiam Ticket Amber (#E8A838)` with verified WCAG 2.1 contrast (`5.39:1–17.68:1`). |
| **2** | **Stock Kitchen / Latte Art Hero Photo on `/`** | Communicates zero ML or Newsvendor rigor and violates `ORIGINAL_REQUEST.md` (`R3`). | Replaced Landing hero right column (`7 cols`) with a real interactive **`visx` v4 `QuantileFanChart`** rendering Bangsar Kopitiam's Curry Puff (`P10/P50/P90`, actuals, `Q* = 47 pcs`, `+RM 16.80/hr` worked gain). |
| **3** | **Animated KPI Counters & `animate-pulse` Skeletons in App Views** | Causes visual fatigue under kitchen lighting and delays rapid supervisor taps during morning prep. | Enforced **zero decorative animations** across all 6 authenticated routes via `[data-auth-shell]`, restricting `Squares` + `ShinyText` (`<= 2` React Bits) strictly to public pages with `prefers-reduced-motion` support. |
| **4** | **Desktop `16–32 px` Checkboxes & Dense Table Actions** | Unusable with wet or gloved hands at `05:00 MYT`, causing accidental overrides and checkoffs. | Mandated `>= 44×44 px` floor (`48×48 px` `-`/`+` steppers, `148×48 px` `"Mark Done"` buttons) and `>= 8 px` (`gap-2`) spacing across `/today` and `/waste`. |
| **5** | **Symmetric Horizontal-Only 3-Card Marketing Bands** | Cookie-cutter SaaS layout (`Hero -> 3 Icon Cards -> 3 Pricing Boxes`). | Adopted **Bike Bear-inspired slanted diagonal CSS `clip-path` bands** and asymmetric `5/7` editorial-chart splits across `/`, `/how-it-works`, and `/pricing`. |
| **6** | **Toy Sparklines Missing Uncertainty & Newsvendor Economics** | Hides forecast variance and ignores why prep targets exceed `P50` for high-margin SKUs. | Built all charts from **`visx` v4 primitives** showing `P10–P90` quantile bands, `P50`, `lastWeekActual`, `Q*`, `CR = Cu/(Cu+Co)`, and `RM`/`pcs` units. |
| **7** | **Proportional Numerals That Horizontally Jitter** | Misaligns decimal MYR columns in virtualised tables and shifts button widths when steppers change quantities. | Mandated **`JetBrains Mono`** + `font-variant-numeric: tabular-nums` (`tnum`, `zero`) on all quantities, `MYR`, `CR`, `MYT` timestamps, metrics, and chart ticks. |
| **8** | **Western USD / EST / Muffin Placeholder Copy** | Breaks Malaysian F&B authenticity and omits local calendar drivers. | Grounded every fixture, wireframe, and driver in `RM` (`MYR`), `Asia/Kuala_Lumpur (MYT)`, local outlets (`Bangsar Kopitiam`, `George Town Heritage`), local SKUs (`Curry Puff (Karipap)`, `Kaya Butter Toast`, `Nasi Lemak`), and Malaysian holidays / KPM school groups / Ramadan *buka puasa*. |
