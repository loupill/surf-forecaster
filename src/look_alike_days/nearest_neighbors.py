import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from sklearn.metrics import pairwise_distances
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import StandardScaler

from ingest.db import get_engine, write_dataframe


CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "models.yml"

with open(CONFIG_PATH, "r") as f:
    CONFIG = yaml.safe_load(f)

NN_CONFIG = CONFIG["nearest_neighbors"]
FEATURE_COLS = NN_CONFIG["feature_cols"]
REFERENCE_COLS = NN_CONFIG["reference_cols"]
DISPLAY_COLS = NN_CONFIG.get("display_cols", [])
FEATURE_GROUPS = NN_CONFIG["feature_groups"]
N_NEIGHBORS = NN_CONFIG.get("n_neighbors", 3)
THRESHOLDS = NN_CONFIG.get("similarity_thresholds", {"very_similar": 0.25, "similar": 0.75})
REFERENCE_EXCLUSION_DAYS = NN_CONFIG.get("reference_exclusion_days", 3)

NEIGHBORS_TABLE_NAME = "forecast_nearest_neighbors"
EXPLANATIONS_TABLE_NAME = "forecast_neighbor_explanations"
IMPORTANCE_TABLE_NAME = "nn_feature_importance"
SCHEMA = 'gold'

# Columns identifying a query row in the long explanations table
QUERY_ID_COLS = ["break_id", "retrieved_at", "forecast_time", "forecast_date", "time_block"]
MAX_COMMENT_CHARS = 120


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

QUERY = """
    with associated_session as (
        select
            ls.session_date
            , hl.time_block
            , hl.rating
            , hl.comment
        from gold.human_labels hl
        left join gold.labeling_sessions ls
            on hl.session_id = ls.id
    )

    , time_group_logic as (
        select
            *
            , case when hour_of_day between 0 and 10 then 'morning'
                when hour_of_day between 11 and 15 then 'midday'
                when hour_of_day between 16 and 23 then 'evening'
                else null
            end as time_block
            , date(forecast_time - interval '4' hour) as forecast_date
        from gold.scored_forecasts

    )

    select
        tg.*
        , a.rating
        , a.comment
    from time_group_logic tg
    left join associated_session a
        on cast(forecast_date as date) = cast(a.session_date as date)
        and tg.time_block = a.time_block
    where break_id = 'belmar'
    order by forecast_time desc
"""


def validate_feature_groups(feature_cols: list, groups: dict):
    '''
    Every feature col must belong to exactly one group, and groups may only reference feature cols.
    '''
    seen = {}
    for name, spec in groups.items():
        for feat in spec["features"]:
            if feat in seen:
                raise ValueError(f"Feature '{feat}' is in both '{seen[feat]}' and '{name}' groups")
            seen[feat] = name
    missing = set(feature_cols) - set(seen)
    extra = set(seen) - set(feature_cols)
    if missing:
        raise ValueError(f"Feature cols not assigned to any group: {sorted(missing)}")
    if extra:
        raise ValueError(f"Groups reference cols not in feature_cols: {sorted(extra)}")


validate_feature_groups(FEATURE_COLS, FEATURE_GROUPS)


def get_data(engine, query = QUERY):
    with engine.connect() as conn:
        try:
            df = pd.read_sql(query, conn)
        except Exception as e:
            logging.error(f"Read failed: {e}")
            raise
    return df


def preprocess_data(df, feature_cols: list):
    '''
    Prepare data for nearest neighbor fitting
        Includes:
            - Dropping columns
            - Handling nulls (the only nulls should be the tide columns)
            - Scaling features
    '''
    df = df.copy()

    # 1. Drop Columns
    df_features = df[feature_cols]

    # 2. Handle nulls
    df_nonnull_mask = df_features.notna().all(axis=1)
    df_features = df_features[df_nonnull_mask]

    # 3. Scaling Features
    scaler = StandardScaler()
    df_scaled = scaler.fit_transform(df_features)
    df_scaled = pd.DataFrame(df_scaled, columns=df_features.columns, index=df_features.index)

    return df_scaled


# ---------------------------------------------------------------------------
# Neighbor search
# ---------------------------------------------------------------------------

def session_keys(df_ref: pd.DataFrame) -> pd.Series:
    '''
    Neighbors must come from distinct rated days. Different time blocks of the same day
      are likely very similar, so they would otherwise fill every slot.
    '''
    return df_ref["forecast_date"].astype(str)


def distinct_session_neighbors(rated_values, query_values, rated_sessions, k, exclude_sessions=None):
    '''
    For each query row, return the k nearest rated rows that come from k distinct groups

    exclude_sessions: optional per-query session code to skip (used for leave-one-session-out).
    Returns (distances, indices) of shape (n_query, k); missing slots are nan / -1.
    '''
    codes, uniques = pd.factorize(pd.Series(rated_sessions))
    max_group = int(np.bincount(codes).max())
    n_fetch = min(len(codes), (k + 1) * max_group)

    nbrs = NearestNeighbors(n_neighbors=n_fetch).fit(rated_values)
    all_dist, all_idx = nbrs.kneighbors(query_values)

    n_query = len(query_values)
    out_d = np.full((n_query, k), np.nan)
    out_i = np.full((n_query, k), -1, dtype=int)
    for r in range(n_query):
        seen = set()
        if exclude_sessions is not None:
            seen.add(exclude_sessions[r])
        j = 0
        for d, i in zip(all_dist[r], all_idx[r]):
            s = uniques[codes[i]]
            if s in seen:
                continue
            seen.add(s)
            out_d[r, j] = d
            out_i[r, j] = i
            j += 1
            if j == k:
                break
    return out_d, out_i


def match_quality_reference(rated_values, rated_dates, exclusion_days: int = REFERENCE_EXCLUSION_DAYS) -> np.ndarray:
    '''
    Distance from each rated row to its nearest rated row more than `exclusion_days` days away.
    Excluding nearby days removes weather persistence (the next block or day is almost always
    a near-copy), so this reflects how close two *different* swell events typically get.
    '''
    dates = pd.to_datetime(pd.Series(rated_dates)).to_numpy().astype("datetime64[D]")
    if len(dates) < 2:
        return np.array([])
    dist = pairwise_distances(rated_values)
    gap_days = np.abs(dates[:, None] - dates[None, :]).astype(int)
    dist[gap_days <= exclusion_days] = np.inf
    nearest = dist.min(axis=1)
    return nearest[np.isfinite(nearest)]


def distance_percentile(distances: np.ndarray, reference: np.ndarray) -> np.ndarray:
    '''
    Percent of reference distances smaller than each distance (0 = closer than every typical pair).
    '''
    if len(reference) == 0:
        return np.full(distances.shape, np.nan)
    ref = np.sort(reference)
    return np.searchsorted(ref, distances, side="left") / len(ref) * 100


# ---------------------------------------------------------------------------
# Explanations
# ---------------------------------------------------------------------------

def _label(rms_gap: float, thresholds: dict) -> str:
    if rms_gap < thresholds["very_similar"]:
        return "very similar"
    if rms_gap < thresholds["similar"]:
        return "similar"
    return "differs"


def _pretty(group: str) -> str:
    return group.replace("_", " ")


def _format_delta(delta, unit: str) -> str:
    if delta is None or pd.isna(delta):
        return ""
    if unit == "ft":
        return f"{delta:+.1f} ft"
    if unit == "deg":
        return f"{delta:+.0f}°"
    return f"{delta:+.0f} {unit}"


def decompose_distances(query_values, rated_values, indices, feature_cols, groups):
    '''
    Exact decomposition of squared Euclidean distance into per-group contributions.

    Returns dict of arrays, each shape (n_query, k):
        d2: total squared distance
        {group: {"sq": sum of squared gaps, "rms": RMS gap in std devs, "share": sq / d2}}
    '''
    dz = query_values[:, None, :] - rated_values[indices]          # (n_query, k, n_features)
    sq = dz ** 2
    d2 = sq.sum(axis=-1)
    col_idx = {c: i for i, c in enumerate(feature_cols)}

    out = {}
    for name, spec in groups.items():
        idx = [col_idx[f] for f in spec["features"]]
        g_sq = sq[..., idx].sum(axis=-1)
        share = np.divide(g_sq, d2, out=np.zeros_like(g_sq), where=d2 > 0)
        out[name] = {"sq": g_sq, "rms": np.sqrt(g_sq / len(idx)), "share": share}
    return d2, out


def explain_matches(
    query_scaled: pd.DataFrame,
    rated_scaled: pd.DataFrame,
    query_ref: pd.DataFrame,
    rated_ref: pd.DataFrame,
    indices: np.ndarray,
    distances: np.ndarray,
    groups: dict,
    thresholds: dict,
    reference_distances: np.ndarray,
) -> pd.DataFrame:
    '''
    Build the long explanations table: one row per (query row, neighbor rank).

    query_ref / rated_ref must be row-aligned with query_scaled / rated_scaled and contain
    the reference cols plus each group's display col.
    '''
    feature_cols = list(query_scaled.columns)
    q_vals = query_scaled.to_numpy()
    r_vals = rated_scaled[feature_cols].to_numpy()
    _, contribs = decompose_distances(q_vals, r_vals, indices, feature_cols, groups)
    pct = distance_percentile(distances, reference_distances)

    id_cols = [c for c in QUERY_ID_COLS if c in query_ref.columns]
    n_query, k = indices.shape
    rows = []
    for qi in range(n_query):
        q_row = query_ref.iloc[qi]
        for rank in range(k):
            ri = indices[qi, rank]
            m_row = rated_ref.iloc[ri]
            group_info = {}
            for name, spec in groups.items():
                disp = spec.get("display")
                raw_delta = None
                if disp and disp in q_row.index and disp in m_row.index:
                    a, b = q_row[disp], m_row[disp]
                    if pd.notna(a) and pd.notna(b):
                        raw_delta = float(a) - float(b)
                        if spec.get("circular"):
                            raw_delta = (raw_delta + 180) % 360 - 180
                rms = float(contribs[name]["rms"][qi, rank])
                group_info[name] = {
                    "share": round(float(contribs[name]["share"][qi, rank]), 4),
                    "z_gap": round(rms, 3),
                    "raw_delta": None if raw_delta is None else round(raw_delta, 2),
                    "label": _label(rms, thresholds),
                }

            very_similar = [g for g, v in group_info.items() if v["label"] == "very similar"]
            similar = [g for g, v in group_info.items() if v["label"] == "similar"]
            differs = sorted(
                (g for g, v in group_info.items() if v["label"] == "differs"),
                key=lambda g: group_info[g]["share"], reverse=True,
            )

            row = {c: q_row[c] for c in id_cols}
            row.update({
                "neighbor_rank": rank + 1,
                "match_forecast_time": m_row.get("forecast_time"),
                "match_forecast_date": m_row.get("forecast_date"),
                "match_time_block": m_row.get("time_block"),
                "match_rating": m_row.get("rating"),
                "match_comment": m_row.get("comment"),
                "distance": float(distances[qi, rank]),
                "distance_pct": None if np.isnan(pct[qi, rank]) else round(float(pct[qi, rank]), 1),
                "very_similar_on": ", ".join(_pretty(g) for g in very_similar),
                "similar_on": ", ".join(_pretty(g) for g in similar),
                "differs_on": ", ".join(_pretty(g) for g in differs),
                "contributions": json.dumps(group_info),
            })
            row["explanation"] = render_explanation(row, group_info, groups)
            rows.append(row)

    return pd.DataFrame(rows)


def render_explanation(row: dict, group_info: dict, groups: dict) -> str:
    '''
    One-line, LLM-friendly description of a single neighbor match.
    '''
    rating = row.get("match_rating")
    rating_txt = f"rated {rating:g}" if rating is not None and pd.notna(rating) else "unrated"
    comment = row.get("match_comment")
    if comment is not None and pd.notna(comment) and str(comment).strip():
        c = str(comment).strip().replace("\n", " ")
        if len(c) > MAX_COMMENT_CHARS:
            c = c[:MAX_COMMENT_CHARS - 3] + "..."
        rating_txt += f' "{c}"'

    parts = [f"#{row['neighbor_rank']} {row.get('match_forecast_date')} {row.get('match_time_block')}: {rating_txt}"]

    sim_parts = []
    if row["very_similar_on"]:
        sim_parts.append(f"very similar: {row['very_similar_on']}")
    if row["similar_on"]:
        sim_parts.append(f"similar: {row['similar_on']}")
    if sim_parts:
        parts.append("; ".join(sim_parts))

    differs = [g for g in groups if group_info[g]["label"] == "differs"]
    differs.sort(key=lambda g: group_info[g]["share"], reverse=True)
    if differs:
        diff_txt = []
        for g in differs:
            delta = _format_delta(group_info[g]["raw_delta"], groups[g].get("unit", ""))
            diff_txt.append(f"{_pretty(g)} {delta}".strip())
        parts.append("differs: " + ", ".join(diff_txt) + " (forecast vs match)")

    if row.get("distance_pct") is not None:
        parts.append(f"closer than {100 - row['distance_pct']:.0f}% of typical rated look-alike pairs")

    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Global importance
# ---------------------------------------------------------------------------

def global_importance(query_scaled, rated_scaled, rated_sessions, explanations, groups, run_ts=None):
    '''
    Per-group importance across all matches in this run:
        mean_share: average fraction of squared distance the group accounts for
        neighbor_change_pct: drop-column ablation; % of queries whose top-1 matched rated DAY changes
                             when the group's features are removed and KNN is refit
    '''
    run_ts = run_ts or pd.Timestamp.now(tz="UTC")
    sessions = np.asarray(rated_sessions)
    _, base_idx = distinct_session_neighbors(rated_scaled.to_numpy(), query_scaled.to_numpy(), sessions, k=1)
    base_sessions = sessions[base_idx[:, 0]]

    contribs = explanations["contributions"].map(json.loads)
    rows = []
    for name, spec in groups.items():
        keep = [c for c in query_scaled.columns if c not in spec["features"]]
        if keep:
            _, idx = distinct_session_neighbors(
                rated_scaled[keep].to_numpy(), query_scaled[keep].to_numpy(), sessions, k=1
            )
            change_pct = float(np.mean(sessions[idx[:, 0]] != base_sessions) * 100)
        else:
            change_pct = np.nan
        rows.append({
            "run_ts": run_ts,
            "feature_group": name,
            "n_features": len(spec["features"]),
            "mean_share": float(contribs.map(lambda c: c[name]["share"]).mean()),
            "neighbor_change_pct": change_pct,
            "n_queries": len(query_scaled),
        })
    return pd.DataFrame(rows).sort_values("neighbor_change_pct", ascending=False)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def fit_nearest_neighbors(
    df_ref,
    df_scaled,
    reference_cols: list,
    n_neighbors: int = N_NEIGHBORS,
    groups: dict = FEATURE_GROUPS,
    thresholds: dict = THRESHOLDS,
    display_cols: list = DISPLAY_COLS,
    now=None,
):
    '''
    Find the k nearest RATED neighbors (from distinct rated sessions) to future UNRATED forecasts,
    and explain each match.

    Returns:
        df_result: df_ref with rank-1 closest_match_* columns plus look_alike_summary / neighbors_mean_rating
        df_explanations: long table, one row per (forecast row, neighbor rank)
        df_importance: per-group global importance for this run
    '''
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    carry_cols = list(dict.fromkeys(reference_cols + [c for c in display_cols if c in df_ref.columns]
                                    + [c for c in QUERY_ID_COLS if c in df_ref.columns]))

    # Restrict to df_scaled's index (rows dropped for null features in preprocess_data
    # are excluded here too) so every mask below stays aligned with df_scaled by index.
    df_reference = df_ref.loc[df_scaled.index, carry_cols]
    rated_mask = df_reference['rating'].notna()
    future_mask = df_reference['forecast_time'] > now  # don't need look-alikes for past dates
    query_mask = ~rated_mask & future_mask

    df_rated = df_scaled[rated_mask].reset_index(drop=True)
    df_rated_reference = df_reference[rated_mask].reset_index(drop=True)   # same order as df_rated
    df_query = df_scaled[query_mask]
    df_query_reference = df_reference[query_mask]

    rated_sessions = session_keys(df_rated_reference).to_numpy()
    k = min(n_neighbors, len(set(rated_sessions)))
    if k == 0 or len(df_query) == 0:
        raise ValueError(f"Nothing to match: {len(df_rated)} rated rows, {len(df_query)} query rows")

    distances, indices = distinct_session_neighbors(
        df_rated.to_numpy(), df_query.to_numpy(), rated_sessions, k
    )
    reference = match_quality_reference(df_rated.to_numpy(), df_rated_reference["forecast_date"])

    df_explanations = explain_matches(
        df_query, df_rated, df_query_reference, df_rated_reference,
        indices, distances, groups, thresholds, reference,
    )

    # Wide table: keep the existing rank-1 columns so current consumers don't break
    matched = df_rated_reference.iloc[indices[:, 0]].reset_index(drop=True)
    matched = matched[["forecast_time", "time_block", "rating", "comment"]].add_prefix("closest_match_")
    matched["closest_match_distance"] = distances[:, 0]

    top1 = df_explanations[df_explanations["neighbor_rank"] == 1].reset_index(drop=True)
    matched["closest_match_distance_pct"] = top1["distance_pct"]
    matched["closest_match_very_similar_on"] = top1["very_similar_on"]
    matched["closest_match_similar_on"] = top1["similar_on"]
    matched["closest_match_differs_on"] = top1["differs_on"]

    n_rows = len(df_query)
    ratings = df_explanations["match_rating"].to_numpy(dtype=float).reshape(n_rows, k)
    matched["neighbors_mean_rating"] = np.nanmean(ratings, axis=1)
    matched["look_alike_summary"] = (
        df_explanations["explanation"].to_numpy().reshape(n_rows, k).tolist()
    )
    matched["look_alike_summary"] = matched["look_alike_summary"].map(" || ".join)
    matched.index = df_query.index

    df_result = df_ref.join(matched)

    df_importance = global_importance(df_query, df_rated, rated_sessions, df_explanations, groups)

    return df_result, df_explanations, df_importance


def main():
    '''
    Main orchestrator function
    '''
    try:
        ENGINE = get_engine()
        base_df = get_data(engine=ENGINE, query=QUERY)
        df_preprocessed = preprocess_data(base_df, feature_cols=FEATURE_COLS)
        df_knn, df_explanations, df_importance = fit_nearest_neighbors(
            df_ref=base_df, df_scaled=df_preprocessed, reference_cols=REFERENCE_COLS
        )
        write_dataframe(df=df_knn, table_name=NEIGHBORS_TABLE_NAME, schema=SCHEMA, engine=ENGINE, if_exists='replace')
        write_dataframe(df=df_explanations, table_name=EXPLANATIONS_TABLE_NAME, schema=SCHEMA, engine=ENGINE, if_exists='replace')
        write_dataframe(df=df_importance, table_name=IMPORTANCE_TABLE_NAME, schema=SCHEMA, engine=ENGINE, if_exists='append')
        logging.info("Look-alike feature importance this run:\n%s", df_importance.to_string(index=False))

        return df_knn
    except Exception as e:
        logging.error(f"Nearest Neighbors run failed with following error: {e}")
        raise


if __name__ == "__main__":
    main()
