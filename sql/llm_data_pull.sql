-- Reference copies of the queries in src/llm_summary/summary_data_pull.py (keep in sync)

-- 1. Hourly forecast conditions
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
order by forecast_time;


-- 2. One row per (forecast_date, time_block): rated look-alikes and why they match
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
    , case time_block when 'morning' then 1 when 'midday' then 2 else 3 end;
