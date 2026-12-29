from ingest.db import get_engine
from sqlalchemy import text
import pandas as pd
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

# Keep in sync with sql/llm_data_pull.sql
HOURLY_CONDITIONS_QUERY = """
select
    forecast_time
    , time_block
    , wave_height_ft
    , swell_wave_height_ft
    , wind_wave_height_ft
    , swell_wave_period_s
    , wave_period_s
    , swell_wave_direction_cardinal
    , wave_direction_cardinal
    , tide
    , temperature_f
    , wind_speed_mph
    , wind_direction_cardinal
    , surf_score
from gold.forecast_nearest_neighbors
where date(retrieved_at) = (select max(date(retrieved_at)) from gold.scored_forecasts)
    and date(forecast_time) > current_date
order by forecast_time
"""

# One row per (forecast_date, time_block): rated look-alikes and why they match.
# Uses the hour in each block whose top match is closest, so the LLM gets 1 summary per block
# instead of k neighbors x every hour.
LOOK_ALIKE_QUERY = """
select
    forecast_date
    , time_block
    , neighbors_mean_rating
    , closest_match_distance_pct
    , look_alike_summary
from (
    select
        *
        , row_number() over (
            partition by forecast_date, time_block
            order by closest_match_distance asc
        ) as rn
    from gold.forecast_nearest_neighbors
    where date(retrieved_at) = (select max(date(retrieved_at)) from gold.scored_forecasts)
        and date(forecast_time) > current_date
        and look_alike_summary is not null
) t
where rn = 1
order by forecast_date
    , case time_block when 'morning' then 1 when 'midday' then 2 else 3 end
"""


def _read(query: str) -> pd.DataFrame:
    engine = get_engine()
    with engine.connect() as conn:
        try:
            return pd.read_sql(text(query), conn)
        except Exception as e:
            logging.error(f"Read failed: {e}")
            raise


def get_data():
    '''
    Hourly forecast conditions for the summary
    '''
    return _read(HOURLY_CONDITIONS_QUERY)


def get_look_alike_data():
    '''
    Per time block look-alike days (rated neighbors + why they match)
    '''
    return _read(LOOK_ALIKE_QUERY)


if __name__ == "__main__":
    df = get_data()
    df_look_alikes = get_look_alike_data()
