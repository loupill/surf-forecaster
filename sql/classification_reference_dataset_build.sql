
with local_forecasts as (
    -- forecast_time is stored in UTC; labels are given in local (Belmar, NJ) time
    select
        *
        , forecast_time at time zone 'America/New_York' as local_time
    from gold.scored_forecasts
    where break_id = 'belmar'
)

, hourly_blocks as (
    select
        *
        , cast(local_time as date) as session_date
        , case when extract(hour from local_time) between 0 and 10 then 'morning'
               when extract(hour from local_time) between 11 and 15 then 'midday'
               when extract(hour from local_time) between 16 and 23 then 'evening'
          end as time_block
    from local_forecasts
    -- drop overnight hours so they don't dilute the morning block (same bounds as the app's blocks otherwise)
    where extract(hour from local_time) between 5 and 20
)

, block_features as (
    select
        break_id
        , session_date
        , time_block
        , count(*) as n_hours
        , max(month) as month

        -- waves
        , avg(wave_height_ft) as wave_height_ft_avg
        , max(wave_height_ft) as wave_height_ft_max
        , avg(swell_wave_height_ft) as swell_wave_height_ft_avg
        , avg(wind_wave_height_ft) as wind_wave_height_ft_avg
        , avg(swell_ratio) as swell_ratio_avg
        , avg(swell_wave_period_s) as swell_wave_period_s_avg
        , avg(wave_period_s) as wave_period_s_avg
        -- directions are circular: average the sin/cos components, never the degrees
        , avg(swell_wave_dir_sin) as swell_wave_dir_sin_avg
        , avg(swell_wave_dir_cos) as swell_wave_dir_cos_avg
        , avg(wave_dir_sin) as wave_dir_sin_avg
        , avg(wave_dir_cos) as wave_dir_cos_avg

        -- wind
        , avg(wind_speed_mph) as wind_speed_mph_avg
        , max(wind_gusts_mph) as wind_gusts_mph_max
        , avg(wind_dir_sin) as wind_dir_sin_avg
        , avg(wind_dir_cos) as wind_dir_cos_avg

        -- tide
        , avg(height) as tide_height_avg
        , min(height) as tide_height_min
        , max(height) as tide_height_max
        , avg(tide_change_ft) as tide_change_ft_avg

        -- weather
        , avg(temperature_f) as temperature_f_avg

        -- existing rule-based score, handy as a baseline to beat (drop it from the model features)
        , avg(surf_score) as surf_score_avg
    from hourly_blocks
    group by break_id, session_date, time_block
)

select
    f.*
    , hl.rating
    -- 5-point app rating -> 4 classes
    , case when hl.rating = 1 then 'poor'      -- Flat
           when hl.rating = 2 then 'doable'    -- Junky
           when hl.rating = 3 then 'fun'       -- Fun
           when hl.rating >= 4 then 'firing'   -- Firing / Epic
      end as category
    , hl.comment
from block_features f
inner join gold.labeling_sessions ls
    on  ls.break_id = f.break_id
    and ls.session_date = f.session_date
inner join gold.human_labels hl
    on  hl.session_id = ls.id
    and hl.time_block = f.time_block
order by f.session_date desc, f.time_block