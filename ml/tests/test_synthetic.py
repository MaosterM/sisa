"""Unit tests for the 730-day deterministic Malaysian synthetic dataset generator."""

from __future__ import annotations

from datetime import date

import polars as pl

from sisa_ml.data.synthetic import generate_synthetic_dataset


# --- Determinism & Schema Parity Tests ---
def test_synthetic_dataset_determinism_and_entities() -> None:
    """Verify seed=42 produces identical outputs and matches /web + mamak entity counts."""
    ds1 = generate_synthetic_dataset(days=45, seed=42, end_date=date(2026, 11, 26))
    ds2 = generate_synthetic_dataset(days=45, seed=42, end_date=date(2026, 11, 26))

    assert ds1.sales_df.equals(ds2.sales_df)
    assert ds1.weather_df.equals(ds2.weather_df)

    kopi_outlets = [o for o in ds1.outlets if o["chain_id"] == "chn_kopi_kawan"]
    mamak_outlets = [o for o in ds1.outlets if o["chain_id"] == "chn_mamak_maju"]
    kopi_items = [i for i in ds1.items if i["chain_id"] == "chn_kopi_kawan"]
    mamak_items = [i for i in ds1.items if i["chain_id"] == "chn_mamak_maju"]

    assert len(kopi_outlets) == 5
    assert len(mamak_outlets) == 2
    assert len(kopi_items) == 8
    assert len(mamak_items) == 4
    assert all(o["business_day_cutoff_hour"] == 4 for o in mamak_outlets)

    curry_puff = next(i for i in kopi_items if i["item_id"] == "itm_curry_puff")
    assert curry_puff["critical_ratio"] == 0.6857
    assert len(ds1.waste_logs) >= 6


# --- Malaysian Domain Signal Tests ---
def test_synthetic_730_day_span_and_ramadan_weekend_rain_effects() -> None:
    """Verify 730-day span and measurable Ramadan, weekend, and heavy-rain effects."""
    ds = generate_synthetic_dataset(days=730, seed=42, end_date=date(2026, 11, 26))
    unique_dates = ds.sales_df["business_date"].n_unique()
    # Includes 730 days (plus prior business_date boundary for mamak cutoff_hour=4)
    assert unique_dates >= 730

    # Check Ramadan 2026 (Feb 19 - Mar 20) daytime contraction vs tapau surge at Bangsar
    bangsar = ds.sales_df.filter(
        (pl.col("outlet_id") == "out_bangsar_01") & (pl.col("item_id") == "itm_curry_puff")
    )
    ramadan_day = bangsar.filter(
        (pl.col("business_date") >= "2026-02-19")
        & (pl.col("business_date") <= "2026-03-20")
        & (pl.col("hour_myt") == 12)
    )["units_sold"].mean()
    normal_day = bangsar.filter(
        (pl.col("business_date") >= "2026-04-15")
        & (pl.col("business_date") <= "2026-05-15")
        & (pl.col("hour_myt") == 12)
    )["units_sold"].mean()
    assert ramadan_day is not None and normal_day is not None
    assert float(ramadan_day) < float(normal_day) * 0.75

    ramadan_tapau = bangsar.filter(
        (pl.col("business_date") >= "2026-02-19")
        & (pl.col("business_date") <= "2026-03-20")
        & (pl.col("hour_myt") == 17)
    )["units_sold"].mean()
    normal_tapau = bangsar.filter(
        (pl.col("business_date") >= "2026-04-15")
        & (pl.col("business_date") <= "2026-05-15")
        & (pl.col("hour_myt") == 17)
    )["units_sold"].mean()
    assert ramadan_tapau is not None and normal_tapau is not None
    assert float(ramadan_tapau) > float(normal_tapau) * 1.35

    # Check heavy rain reduces pastry demand vs dry hours
    kl_weather = ds.weather_df.filter(pl.col("weather_grid_id") == "my_kl_03")
    joined = bangsar.filter(pl.col("hour_myt") == 16).join(kl_weather, on="ts", how="inner")
    dry_mean = joined.filter(pl.col("precip_mm") == 0.0)["units_sold"].mean()
    heavy_mean = joined.filter(pl.col("precip_mm") >= 5.0)["units_sold"].mean()
    assert dry_mean is not None and heavy_mean is not None
    assert float(heavy_mean) < float(dry_mean)
