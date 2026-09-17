select 
    forecast_time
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
    , closest_match_rating
    , closest_match_comment
from gold.forecast_nearest_neighbors
where date(retrieved_at) = (select max(date(retrieved_at)) from gold.scored_forecasts)
    and date(forecast_time) > current_date
    