# Surf Forecasting Pipeline

A full production-style data pipeline that ingests marine, weather, and tide forecast data for NJ surf breaks, transforms it through a layered data model, scores each forecast hour for surfability, and sends a weekly AI-written surf outlook to Discord. A small web app collects my own daily session ratings, which are used to find "look-alike" days in the forecast and, eventually, to train an ML model.

## Architecture

```
Open-Meteo Marine API ─┐
Open-Meteo Weather API ─┼─→ ingest ─→ PostgreSQL (raw) ─→ dbt ─→ gold.fct_surf_forecasts
NOAA CO-OPS Tide API  ──┘                                              │
                                                                       ▼
                                                     rule-based scoring ─→ gold.scored_forecasts
                                                                       │
        Discord reminder ─→ Labeling app (FastAPI) ─→ gold.human_labels │
                                                         │             │
                                                         ▼             ▼
                                            nearest neighbors ("look-alike days")
                                                         │
                                                         ▼
                                      gold.forecast_nearest_neighbors ─→ Claude ─→ Discord
```

### Airflow DAGs

| DAG | Schedule (UTC) | Tasks |
|-----|----------------|-------|
| `surf_ingest` | Daily 11:00 | `run_ingest` → `dbt_run` (dbt build) → `simple_score` |
| `create_labeling_session` | Daily 01:00 | `send_reminder`: creates a rating session and posts the link to Discord |
| `generate_llm_forecast` | Sundays 18:00 | `nearest_neighbors` → `generate_llm_summary` |

## Components

**Ingest.** Python scripts pull hourly forecasts from three independent APIs and write them to raw PostgreSQL tables. Each source is fetched and stored separately, so a failure in one doesn't block the others.

**Transform.** dbt models organized in two layers:
- **Staging**: unit conversions (meters → feet, Celsius → Fahrenheit, km/h → mph) and type casting
- **Gold**: feature engineering in the per-source `prod_*` models (swell-to-wind-wave ratio, circular encoding of wind/swell directions, cardinal direction labels, tide change rate), joined into `fct_surf_forecasts`, with deduplication so only the most recent forecast per hour is kept

**Scoring.** `src/scoring/simple_model.py` applies a rule-based 0–100 surf score to every forecast hour and writes `gold.scored_forecasts`:
- **Wind (35 pts)**: glassy or offshore (W/NW/SW) scores highest; N winds and strong onshore winds score lowest
- **Wave quality (45 pts)**: swell period tier × swell direction multiplier × swell height multiplier, plus a bonus for a clean swell ratio
- **Tide (20 pts)**: favors a rising tide

**Labeling app.** A FastAPI + Jinja2 web app (`labeling_app/`, port 8000) for rating each day's surf. Every night the `create_labeling_session` DAG creates a session with a unique token and posts a link (`/rate/{token}`) to Discord. The form collects a 1–5 rating and optional comment for the **morning**, **midday**, and **evening** time blocks, stored in `gold.labeling_sessions` and `gold.human_labels`.

**Look-alike days.** `src/look_alike_days/nearest_neighbors.py` joins the scored forecasts to my ratings by date and time block (morning 0–10h, midday 11–15h, evening 16–23h). It standardizes the forecast features listed in `config/models.yml` and fits a 1-nearest-neighbor model on the hours I've rated. For each upcoming forecast hour, it finds the most similar rated hour and records that hour's rating, comment, and distance. The output is written to `gold.forecast_nearest_neighbors`.

**Weekly LLM summary.** Every Sunday, `src/llm_summary_generation.py` pulls the coming week's scored forecasts and their closest-match ratings and comments, then asks Claude (via the Anthropic API) for a short, casual outlook: which days look best, any standout conditions, and how they compare to days I've surfed. The summary is posted to Discord.

**Infrastructure.** Everything runs in Docker Compose on a DigitalOcean Droplet: two PostgreSQL instances (Airflow metadata + application data), the Airflow webserver and scheduler, and the labeling app.

## Data Sources

| Source | API | Data | Frequency |
|--------|-----|------|-----------|
| Open-Meteo Marine | `marine-api.open-meteo.com/v1/marine` | Wave height, swell height/period/direction, wind wave height | 7-day hourly forecast |
| Open-Meteo Weather | `api.open-meteo.com/v1/forecast` | Temperature, wind speed/direction/gusts | 7-day hourly forecast |
| NOAA CO-OPS | `api.tidesandcurrents.noaa.gov` | Tide height predictions | 7-day hourly predictions |

## Surf Breaks

| Break | Location | Tide Station |
|-------|----------|-------------|
| Deal, NJ | 40.19°N, 74.03°W | Sandy Hook (8531680) |
| Belmar, NJ | 40.19°N, 74.03°W | Sandy Hook (8531680) |
| Spring Lake, NJ | 40.15°N, 74.03°W | Sandy Hook (8531680) |

Labeling, look-alike days, and the LLM summary currently focus on **Belmar**.

## Project Structure

```
surf-forecaster/
├── dags/
│   ├── ingest_dag.py              # ingest → dbt build → scoring
│   ├── labeling_dag.py            # Nightly rating reminder to Discord
│   └── llm_summary_dag.py         # Weekly nearest neighbors → LLM summary
├── src/
│   ├── main_ingest.py             # Orchestrates fetch → prepare → write
│   ├── ingest/
│   │   ├── marine.py              # Open-Meteo Marine API fetch + prepare
│   │   ├── weather.py             # Open-Meteo Weather API fetch + prepare
│   │   ├── tide.py                # NOAA CO-OPS API fetch + prepare
│   │   └── db.py                  # PostgreSQL connection + write utilities
│   ├── scoring/
│   │   └── simple_model.py        # Rule-based 0–100 surf score
│   ├── look_alike_days/
│   │   └── nearest_neighbors.py   # Match forecasts to rated days
│   ├── llm_summary/
│   │   ├── summary_data_pull.py   # Pull upcoming week + closest matches
│   │   └── llm_summary.py         # Claude prompt + call
│   ├── llm_summary_generation.py  # Pull data → summarize → post to Discord
│   ├── create_session.py          # Create/reuse today's labeling session token
│   ├── daily_labeling_reminder.py # Post the rating link to Discord
│   └── discord_webhook.py         # Discord webhook helper
├── labeling_app/
│   ├── main.py                    # FastAPI routes: GET/POST /rate/{token}
│   ├── db.py                      # DB session dependency
│   ├── templates/                 # Rating form, success, error pages
│   └── static/style.css
├── dbt_surf_forecaster/
│   ├── dbt_project.yml
│   ├── profiles.yml               # Production profile (env var credentials)
│   └── models/
│       ├── staging/               # Unit conversions, type casting
│       └── gold/                  # Feature engineering + joined fact table
├── config/
│   ├── breaks.yml                 # Surf break coordinates + tide station IDs
│   └── models.yml                 # Nearest neighbors feature/reference columns
├── sql/
│   ├── init.sql                   # Database and schema creation
│   ├── label_sessions.sql         # Labeling session + human label tables
│   ├── look_alike_days.sql        # Exploration query for look-alike dataset
│   └── llm_data_pull.sql          # Exploration query for LLM summary data
├── notebooks/                     # API exploration, scoring, nearest neighbors, ML prototyping
├── legal/                         # Privacy policy and terms
├── Dockerfile                     # Airflow image
├── rating_app.Dockerfile          # Labeling app image
├── docker-compose.yaml
├── requirements.txt
└── .env.example                   # Template for environment variables
```

## Engineered Features

The transform layer engineers several features from raw forecast data:

- **Swell ratio**: the proportion of total wave height that is clean swell rather than wind chop. A higher ratio indicates cleaner, more surfable conditions.
- **Circular direction encoding**: wind, wave, and swell directions converted from degrees to sine/cosine pairs to preserve the circular relationship (359° and 1° are neighbors, not 358° apart).
- **Cardinal directions**: 16-point compass labels (N, NNE, NE, etc.) for human-readable interpretation of wind and swell directions.
- **Tide change rate**: hour-over-hour change in tide height, showing whether the tide is rising or falling and how quickly.

## Setup

### Prerequisites
- Docker and Docker Compose
- Python 3.11+
- A PostgreSQL client (DBeaver recommended) for inspecting data
- A Discord webhook URL (for reminders and summaries)
- An Anthropic API key (for the weekly summary)

### Environment Variables

| Variable | Purpose |
|----------|---------|
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Application database |
| `DISCORD_WEBHOOK` | Webhook for rating reminders and the weekly summary |
| `APP_BASE_URL` | Public base URL of the labeling app (used to build rating links) |
| `ANTHROPIC_API_KEY` | Claude API key for the weekly summary |

### Local Development

```bash
git clone https://github.com/loupill/surf-forecaster.git
cd surf-forecaster
cp .env.example .env
# Edit .env with your credentials
```

### Deploy to a Server

```bash
ssh root@your_server_ip
git clone https://github.com/loupill/surf-forecaster.git
cd surf-forecaster
nano .env  # Add your credentials
docker compose up airflow-init
docker compose up -d
```

- Airflow UI: `http://your_server_ip:8081` (admin/admin)
- Labeling app: `http://your_server_ip:8000/rate/{token}` (links are sent to Discord nightly)
- App database: exposed on host port `5434`

## Tech Stack

- **Python**: API ingestion, data preparation, scoring
- **PostgreSQL**: data storage (raw and transformed layers, human labels)
- **dbt**: SQL-based data transformation with testing
- **Apache Airflow**: workflow orchestration and scheduling
- **FastAPI + Jinja2**: labeling web app
- **scikit-learn**: nearest neighbors for look-alike days
- **Anthropic API (Claude)**: weekly natural-language surf outlook
- **Discord webhooks**: notifications
- **Docker / Docker Compose**: containerization and service management
- **DigitalOcean**: cloud hosting

## What's Next

- Train an ML model on the gold layer plus my human ratings to predict surf quality, replacing the rule-based score
- Integrate model training and inference into the Airflow DAGs
- Extend labeling and look-alike days to the other breaks
