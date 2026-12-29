import json

import numpy as np
import pandas as pd
import pytest

from look_alike_days import nearest_neighbors as nn


NOW = pd.Timestamp("2026-12-28 12:00", tz="UTC")


def _make_df(n_rated_sessions=6, hours_per_session=3, n_future=4, seed=0):
    '''
    Synthetic frame shaped like the get_data() output: hourly rows, rated rows grouped into
    (forecast_date, time_block) sessions, plus unrated future rows.
    '''
    rng = np.random.default_rng(seed)
    rows = []
    blocks = ["morning", "midday", "evening"]
    for s in range(n_rated_sessions):
        date = pd.Timestamp("2026-10-01") + pd.Timedelta(days=s)
        base = rng.normal(size=len(nn.FEATURE_COLS))
        for h in range(hours_per_session):
            feats = base + rng.normal(scale=0.01, size=len(base))
            rows.append({
                **dict(zip(nn.FEATURE_COLS, feats)),
                "forecast_time": pd.Timestamp(date, tz="UTC") + pd.Timedelta(hours=8 + h),
                "forecast_date": date.date(),
                "time_block": blocks[s % 3],
                "rating": float(s % 5 + 1),
                "comment": f"session {s}",
                "surf_score": 50.0,
            })
    for q in range(n_future):
        feats = rng.normal(size=len(nn.FEATURE_COLS))
        t = NOW + pd.Timedelta(days=q + 1)
        rows.append({
            **dict(zip(nn.FEATURE_COLS, feats)),
            "forecast_time": t,
            "forecast_date": t.date(),
            "time_block": "morning",
            "rating": np.nan,
            "comment": None,
            "surf_score": 50.0,
        })
    df = pd.DataFrame(rows)
    # display cols: give each a raw-unit value derived from a feature so deltas are deterministic
    for name, spec in nn.FEATURE_GROUPS.items():
        disp = spec["display"]
        if disp not in df.columns:
            df[disp] = df[spec["features"][0]] * 10
    return df


def _run(df):
    scaled = nn.preprocess_data(df, nn.FEATURE_COLS)
    return nn.fit_nearest_neighbors(df, scaled, nn.REFERENCE_COLS, now=NOW)


def test_contributions_sum_to_squared_distance():
    rng = np.random.default_rng(1)
    q = rng.normal(size=(5, len(nn.FEATURE_COLS)))
    r = rng.normal(size=(8, len(nn.FEATURE_COLS)))
    idx = rng.integers(0, 8, size=(5, 3))
    d2, contribs = nn.decompose_distances(q, r, idx, nn.FEATURE_COLS, nn.FEATURE_GROUPS)

    expected = ((q[:, None, :] - r[idx]) ** 2).sum(-1)
    np.testing.assert_allclose(d2, expected, atol=1e-9)
    np.testing.assert_allclose(sum(c["sq"] for c in contribs.values()), d2, atol=1e-9)
    np.testing.assert_allclose(sum(c["share"] for c in contribs.values()), 1.0, atol=1e-9)


def test_neighbors_come_from_distinct_sessions():
    df = _make_df()
    _, expl, _ = _run(df)
    assert expl["neighbor_rank"].max() == nn.N_NEIGHBORS
    per_query = expl.groupby("forecast_time").apply(
        lambda g: (g["match_forecast_date"].astype(str) + g["match_time_block"]).nunique()
    )
    assert (per_query == nn.N_NEIGHBORS).all()


def test_identical_query_is_very_similar_everywhere():
    df = _make_df()
    rated_row = df[df["rating"].notna()].iloc[0]
    clone = rated_row.copy()
    clone["rating"] = np.nan
    clone["comment"] = None
    clone["forecast_time"] = NOW + pd.Timedelta(days=30)
    df = pd.concat([df, clone.to_frame().T], ignore_index=True)
    for c in nn.FEATURE_COLS + ["rating"]:
        df[c] = df[c].astype(float)

    _, expl, _ = _run(df)
    top = expl[(expl["forecast_time"] == clone["forecast_time"]) & (expl["neighbor_rank"] == 1)].iloc[0]
    assert top["distance"] == pytest.approx(0, abs=1e-6)
    assert top["distance_pct"] == pytest.approx(0)
    assert top["differs_on"] == ""
    assert all(v["label"] == "very similar" for v in json.loads(top["contributions"]).values())


def test_wind_only_perturbation_is_top_difference():
    df = _make_df()
    rated_row = df[df["rating"].notna()].iloc[0]
    clone = rated_row.copy()
    clone["rating"] = np.nan
    clone["comment"] = None
    clone["forecast_time"] = NOW + pd.Timedelta(days=30)
    clone["wind_speed_mph"] += 3.0
    clone["wind_gusts_mph"] += 3.0
    df = pd.concat([df, clone.to_frame().T], ignore_index=True)
    for c in nn.FEATURE_COLS + ["rating"]:
        df[c] = df[c].astype(float)
    # raw display value for wind should move with the perturbation
    df.loc[df.index[-1], "wind_speed_mph"] = clone["wind_speed_mph"]

    _, expl, _ = _run(df)
    top = expl[(expl["forecast_time"] == clone["forecast_time"]) & (expl["neighbor_rank"] == 1)].iloc[0]
    contribs = json.loads(top["contributions"])
    assert top["differs_on"].split(", ")[0] == "wind"
    assert contribs["wind"]["raw_delta"] > 0
    assert max(contribs, key=lambda g: contribs[g]["share"]) == "wind"
    assert "wind +" in top["explanation"]


def test_wide_table_keeps_existing_columns_and_adds_summary():
    df = _make_df()
    wide, _, importance = _run(df)
    for c in ["closest_match_forecast_time", "closest_match_rating", "closest_match_comment",
              "closest_match_distance", "look_alike_summary", "neighbors_mean_rating"]:
        assert c in wide.columns
    future = wide[wide["rating"].isna()]
    assert future["look_alike_summary"].notna().all()
    assert future["look_alike_summary"].str.count(r"\|\|").eq(nn.N_NEIGHBORS - 1).all()
    assert set(importance["feature_group"]) == set(nn.FEATURE_GROUPS)


def test_circular_delta_wraps():
    df = _make_df()
    rated_row = df[df["rating"].notna()].iloc[0]
    clone = rated_row.copy()
    clone["rating"] = np.nan
    clone["comment"] = None
    clone["forecast_time"] = NOW + pd.Timedelta(days=30)
    df = pd.concat([df, clone.to_frame().T], ignore_index=True)
    for c in nn.FEATURE_COLS + ["rating"]:
        df[c] = df[c].astype(float)
    df["wind_direction_deg"] = df["wind_direction_deg"].astype(float)
    df.loc[df.index[-1], "wind_direction_deg"] = 2.0
    df.loc[(df["forecast_time"] == rated_row["forecast_time"]), "wind_direction_deg"] = 358.0

    _, expl, _ = _run(df)
    top = expl[(expl["forecast_time"] == clone["forecast_time"]) & (expl["neighbor_rank"] == 1)].iloc[0]
    assert json.loads(top["contributions"])["wind_direction"]["raw_delta"] == pytest.approx(4.0)


def test_validation_rejects_ungrouped_feature():
    groups = {k: dict(v) for k, v in nn.FEATURE_GROUPS.items()}
    groups["temperature"] = {**groups["temperature"], "features": []}
    with pytest.raises(ValueError, match="not assigned"):
        nn.validate_feature_groups(nn.FEATURE_COLS, groups)


def test_validation_rejects_duplicate_feature():
    groups = {k: dict(v) for k, v in nn.FEATURE_GROUPS.items()}
    groups["wind"] = {**groups["wind"], "features": groups["wind"]["features"] + ["temperature_f"]}
    with pytest.raises(ValueError, match="both"):
        nn.validate_feature_groups(nn.FEATURE_COLS, groups)
