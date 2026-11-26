# Phase 1: Product Brief — Sisa

## 1. Product Restatement (5 Lines)

1. Sisa forecasts next-day hourly unit demand per outlet and perishable menu item in `Asia/Kuala_Lumpur` (MYT) before the 04:00 AM kitchen prep window.
2. It converts P10/P50/P90 demand distributions into station-by-hour newsvendor prep lists using each item's critical ratio `Cu / (Cu + Co)` derived from unit margin and waste cost.
3. It tracks daily post-service waste in kilograms and Malaysian Ringgit (`MYR` / `RM`) alongside avoided stockouts to measure net ringgit savings.
4. It is built specifically for 5–50 outlet Malaysian kopitiams, cafés, and bakeries operating across morning, lunch, and tea-time rushes, local holidays, weather shifts, and Ramadan demand patterns.
5. It serves outlet supervisors (tablet-first offline `/today` prep execution and 10-second waste logs), HQ ops managers (cross-outlet forecast and waste visibility), and the data scientist/admin (backtests, drift monitoring, and model promotion).

---

## 2. Core Users & Daily Cadence

| Role | Primary Workflows | Daily / Weekly Cadence (MYT) |
|---|---|---|
| **Outlet Supervisor** | Tablet-first `/today` prep list grouped by station & hour (works offline after first load); 10-second `/waste` entry flow | **05:00–06:30**: Review & execute morning prep; **Post-shift / 22:00**: Log unsold waste (kg / pcs / reason) |
| **HQ Ops Manager** | `/onboarding` (POS or 90-day CSV setup), `/forecasts` (outlet × item × horizon P10–P90 vs last week), `/waste` weekly MYR/kg trends, `/settings` unit costs | **Daily 07:00–10:00**: Spot-check chain anomalies; **Weekly**: Review outlet waste-to-sales ratio & adjust `Cu` / `Co` unit costs |
| **Data Scientist / Admin** | `/model-lab` rolling-origin backtests (WAPE, bias, pinball loss), drift monitoring, champion vs challenger promotion | **04:00 (Automated)**: Nightly train/infer job completes; **Weekly**: Inspect feature/residual drift and promote validated challengers |

---

## 3. Out of Scope (Product Boundaries)

1. **No POS of our own**: Sisa ingests sales via webhook or CSV export from existing F&B POS terminals (e.g., StoreHub, FeedMe, Qashier, Loyverse); it does not handle cashiering, payment terminals, LHDN e-Invoicing, or kitchen display order routing (KDS).
2. **No purchasing (procurement / PO execution)**: Sisa calculates finished-item and batch prep targets for kitchen and bakery stations; it does not manage raw-ingredient supplier catalogs, purchase orders (POs), goods-received notes (GRNs), or vendor invoices.
3. **No native app**: Sisa is a responsive, tablet-first web application with Service Worker offline caching for `/today` after first load; it does not ship or maintain iOS/Android App Store native binaries.

*Showcase scope note: This repository delivers Phases 1–3 only (Product Brief, System Design, and the local fixture-backed `/web` React UI); `/api`, `/ml`, live cloud provisioning, and Phases 4–8 are outside the scope of this showcase.*

---

## 4. 3 Riskiest Assumptions & Cheapest Ways to Test Each

| # | Riskiest Assumption | Why It Is High-Risk for 5–50 Outlet Malaysian Chains | Cheapest Validation Experiment | Cost & Duration | Pass / Fail Signal |
|---|---|---|---|---|---|
| **1** | **POS / CSV Hourly Data Availability & SKU Hygiene**: Target chains can export >= 60–90 days of hourly item-level sales with consistent SKU mapping across outlets. | Malaysian chains frequently mix POS setups across shoplot, mall, and franchise outlets, retain only end-of-day Z-reports, or split identical items across inconsistent names and combos (e.g., `"Kopi O Kosong"`, `"Kopi-O (Hot)"`, unexploded `"Nasi Lemak Set"`). | **Concierge 90-Day Export Audit**: Collect one raw 90-day POS CSV export from 3–5 operators (kopitiam, café, bakery) via a 20-minute WhatsApp/screen-share walkthrough; manually normalize top perishable SKUs in a notebook and verify hourly timestamp completeness without writing integration code. | **~RM 0–300** (thank-you vouchers / free 1-week demand summary PDF); **5–7 days** | **Pass**: >= 3/5 chains export hourly-bucketable sales in <= 30 min AND >= 80% of top perishable revenue maps cleanly in <= 2 hrs. **Fail**: Pivot onboarding to vendor-specific POS export presets and a top-20 Pareto SKU scope. |
| **2** | **5:00 AM Supervisor Adoption & Trust in Newsvendor Prep**: Kitchen supervisors will follow Sisa's `Cu / (Cu + Co)` prep lists over gut intuition during pre-dawn prep. | Pre-dawn prep (04:30–06:30 MYT) is fast-paced with multi-lingual staff who fear running out of hero items (Kaya Toast, Egg Tarts, Nasi Lemak) far more than quiet spoilage, and back-of-house Wi-Fi is often unreliable. | **14-Day Shadow Offline Tablet / Laminated Sheet Pilot**: At 2–3 outlets of one chain, deliver a static 1-page station-by-hour prep list (computed via spreadsheet newsvendor formula from historical POS data) before 04:30 MYT; log supervisor overrides via a 30-second end-of-shift WhatsApp voice note. | **~RM 200** (laminated sheets + supervisor kopi incentive); **14 days** (covering 2 full weekends) | **Pass**: Supervisors stay within ±10% of Sisa prep quantities on >= 70% of item-days by Day 10, with no stockout spike and >= 15% reduction in unsold waste. **Fail**: Override rate > 50% triggers adding plain-language forecast drivers ("Rain + Public Holiday") and 1-tap override reasons on `/today`. |
| **3** | **Waste Telemetry Accuracy & Net MYR Batch Economics**: 10-second manual waste logs and HQ-entered `Cu`/`Co` yield trustworthy MYR savings after real tray/batch constraints. | Kitchen teams may skip logging burnt/expired items to avoid blame or log imprecise units (`"1 tray"` vs `"12 pcs"`), while fixed batch sizes (croissant trays, kaya pots) and thin drink margins can erode theoretical newsvendor gains below SaaS pricing. | **7-Day Bin-Card Capture & Counterfactual Batch Audit**: Place a laminated 10-second tally/QR card beside the discard bin at 2 outlets (SKU + qty/kg + reason) and reconcile logged waste against `(Morning Prep − POS Units Sold)` at closing; run a 30-day batch-rounded newsvendor simulation on historical sales. | **~RM 100** (laminated cards + kitchen scale spot-checks); **7–10 days** | **Pass**: Manual logs capture >= 80% of `(Prep − POS Sold)` EOD variance in <= 12 sec/entry AND batch-rounded newsvendor savings exceed 5× the per-outlet MYR subscription price. **Fail**: Capture < 50% -> fall back to POS-implied EOD surplus (`Confirmed Prep − POS Sold`) with 1-tap closing confirmation. |
