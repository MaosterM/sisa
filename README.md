# Sisa

Demand forecasting and newsvendor prep-planning product for multi-outlet Malaysian F&B chains (5–50 outlets: kopitiams, cafés, and bakeries), presented as a portfolio and engineering interview showcase for **Phases 1–3**.

All operational timestamps use `Asia/Kuala_Lumpur` (**MYT**, UTC+8) and all financial figures use Malaysian Ringgit (**MYR / RM**).

---

## Phase 1–3 Deliverables

| Phase | Deliverable | Path | Status |
|---|---|---|---|
| **Phase 1** | Product Brief (5-line restatement, users/cadence, out-of-scope, 3 riskiest assumptions & cheapest tests) | [`docs/01-product-brief.md`](docs/01-product-brief.md) | Delivered (M1) |
| **Phase 2** | System Design (NFRs, back-of-the-envelope math, Mermaid sync/async architecture, MongoDB/Redis/ML/Newsvendor deep dive, 10× scale, ADRs) | [`docs/02-system-design.md`](docs/02-system-design.md) | Delivered (M2) |
| **Phase 3A** | Frontend Design Plan (hex palette, typography, ASCII wireframes, kopitiam/kitchen principles, anti-generic review) | [`docs/03-frontend-design.md`](docs/03-frontend-design.md) | Delivered (M3) |
| **Phase 3B–C** | `/web` React 19 SPA (all 9 routes, offline `/today`, `visx` quantile fan chart, virtualised `TanStack Table`, Vitest & Playwright suite) | [`web/`](web/) | Delivered (M4–M5; E2E in M6) |

---

## Target Architecture & SLA Summary (Phase 2 Design)

- **Backend & Storage**: Python 3.12, FastAPI, Pydantic v2, async MongoDB driver, MongoDB 7 time-series collections (`sales` with `metaField`), Redis (cache + task broker).
- **Forecasting & MLOps**: `polars` / `pandas`, `statsforecast` (`seasonal-naive`, `ETS`), `LightGBM` (quantile objectives P10/P50/P90), `MLflow`, `Celery` / `ARQ`, shared training/serving feature module (Malaysian national/state holidays, school holidays, Ramadan demand shifts, weather).
- **Frontend (`/web`)**: React 19, Vite, TypeScript, Tailwind CSS v4, `shadcn/ui`, TanStack Router, TanStack Query, TanStack Table v8 + TanStack Virtual, `visx` v4 primitives, Service Worker + `IndexedDB`/`localStorage` offline support for `/today`.
- **Deployment & Constraints**: Docker Compose (local), GitHub Actions, MongoDB Atlas, small VM / Render / Fly.io under a **< USD 100/month** launch infrastructure budget (**2 devs, 10 weeks**).
- **SLAs**: Nightly forecasts ready by **04:00 MYT**; `Today` page **p95 < 300 ms**; **99.5% availability** across **05:00–23:00 MYT**.

---

## `/web` Routes Overview (Phase 3 Showcase)

1. `/` — **Landing** (public: real forecast-vs-actual `visx` fan chart hero for a sample outlet)
2. `/how-it-works` — **How It Works** (public: plain-language model card covering data used, accuracy, and limits)
3. `/pricing` — **Pricing** (public: per-outlet tiers in MYR)
4. `/onboarding` — **Sign-in & Onboarding** (POS connection or 90-day CSV upload, column mapping, data-quality report)
5. `/today` — **Today** (outlet supervisor, tablet-first: prep list by station and hour, `>= 44×44 px` tap targets, offline-capable after first load)
6. `/forecasts` — **Forecast Explorer** (HQ ops: outlet × item × horizon with P10–P90 bands vs last week)
7. `/waste` — **Waste Log** (10-second entry flow + weekly waste in kg and MYR)
8. `/model-lab` — **Model Lab** (data scientist/admin: rolling-origin backtests, drift charts, champion vs challenger promotion)
9. `/settings` — **Settings** (outlets, menu items, unit costs, user roles)

---

## Scope Separation

### Showcase Scope (This Repository)
This repository implements **Phases 1–3 only** as a portfolio and interview showcase:
- Product Brief (`docs/01-product-brief.md`)
- Full System Design specification (`docs/02-system-design.md`)
- Frontend Design Plan (`docs/03-frontend-design.md`) and client-side `/web` React 19 SPA backed by local sample fixtures, `IndexedDB`/`localStorage` persistence, Service Worker offline precaching, and local `Vitest` + `Playwright` verification.

**Out of scope for this repository**: `/api` backend implementation, `/ml` training/inference implementation, live cloud infrastructure provisioning, and Phases 4–8.

### Product Boundaries (What Sisa Does Not Build)
1. **No POS of our own** — ingests sales from existing Malaysian POS webhooks/CSV exports rather than replacing checkout or payment hardware.
2. **No purchasing or procurement execution** — computes daily kitchen/bakery prep quantities, not supplier purchase orders or raw-material procurement.
3. **No native mobile app** — delivered as a responsive, tablet-first web app with Service Worker offline support for `/today`.

---

## Running `/web` Locally (Phase 3 Showcase)

All 9 routes run 100% client-side in `/web` using realistic Malaysian kopitiam fixtures, `localStorage` + `IndexedDB` persistence (`sisa:*` keys), and a build-time precaching Service Worker (`web/public/sw.js`) for offline `/today`.

```bash
cd web
npm ci
npm run typecheck
npm run test
npm run build
npm run preview
```

- **Dev server**: `npm run dev` serves `http://127.0.0.1:5173`.
- **Production preview (with Service Worker offline `/today`)**: `npm run build && npm run preview` serves `http://127.0.0.1:4173`.
- **Docker Compose (`/web`-only preview)**:
  ```bash
  docker compose up --build
  ```
  Serves the built `/web` SPA on `http://127.0.0.1:4173`. (No backend `/api` or `/ml` services are included in this Phases 1–3 repository.)

---

## Repository Layout

```text
sisa/
├── .gitignore                        # [M1 — present]
├── README.md                         # [M1/M5 — present]
├── docker-compose.yml                # [M5 — /web-only local preview runner]
├── docs/
│   ├── 01-product-brief.md           # [M1 — present] Phase 1 Product Brief
│   ├── 02-system-design.md           # [M2 — present] Phase 2 System Design
│   └── 03-frontend-design.md         # [M3 — present] Phase 3 Frontend Design Plan
└── web/                              # [M4–M6] Phase 3 React 19 SPA + Vitest/Playwright tests
```
