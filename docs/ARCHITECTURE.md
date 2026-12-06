# Architecture

The diagrams below are Mermaid (rendered by GitHub). PNG copies for reports are in [`docs/diagrams/`](diagrams/): `architecture-components.png`, `sequence-replay.png`, `database-schema.png`.

## Components

```mermaid
flowchart LR
    subgraph Host["Developer machine (Docker)"]
        direction LR
        subgraph FE["network frontend (outside access)"]
            NGINX["nginx<br/>reverse proxy + static files"]
            WEB["web<br/>Gunicorn + Django + GeoDjango + DRF"]
            PGA["pgadmin 4"]
        end
        subgraph BE["network backend (internal: no outside access)"]
            DB[("db<br/>PostgreSQL 16 + PostGIS")]
            REL["release (one-off)<br/>migrate, collectstatic, demo data"]
        end
        VOL1[("volume: pgdata")]
        VOL2[("volume: pgadmin_data")]
        VOL3[("volume: static_files")]
    end
    BROWSER["Browser<br/>Bootstrap 5 + Leaflet"]
    OSM["OpenStreetMap<br/>tile servers"]

    BROWSER -- "HTTP :8080" --> NGINX
    NGINX -- "proxy_pass :8000" --> WEB
    WEB -- "SQL / PostGIS" --> DB
    PGA -- "SQL" --> DB
    REL -- "SQL" --> DB
    DB --- VOL1
    PGA --- VOL2
    REL -- "writes" --> VOL3
    NGINX -- "reads /static/" --> VOL3
    BROWSER -- "map tiles" --> OSM
    BROWSER -. "localhost:5050" .-> PGA
```

Only Nginx (port 8080) and pgAdmin (bound to `127.0.0.1:5050`) are published to the host. The database sits on the
`backend` network, which is declared `internal`: it has no route to the host or the internet, and nothing outside can reach
it. Only `web`, `release` and `pgadmin` are attached to it. `web` is also on `frontend` so it can reach OpenStreetMap
(Overpass) for real-map scenarios; `nginx` is on `frontend` only and never touches the database.

## MVC mapping

| MVC role | Where | Responsibility |
|---|---|---|
| **Model** | `missions/models.py`, `missions/spatial.py`, migrations | Spatial schema, constraints, indexes, PostGIS queries |
| **View** (presentation) | `templates/`, `missions/templates/`, `static/js`, `static/css`, serializers | HTML pages, Leaflet map, GeoJSON representation |
| **Controller** | `missions/views.py` (pages), `missions/api/views.py` (REST), `missions/urls.py`, `missions/api/urls.py` | Routing, authentication/permissions, request parsing, calling services |
| Simulation | `missions/simulation/` | World generation, agents, persistence (framework-independent where possible) |

`missions/simulation/world.py` and `agents.py` import nothing from Django, so they can be tested without a database.

## Request flow: replaying a scenario

```mermaid
sequenceDiagram
    participant B as Browser (mission.js)
    participant N as Nginx
    participant D as Django (DRF)
    participant P as PostGIS

    B->>N: GET /scenarios/10/
    N->>D: proxy
    D-->>B: HTML shell (no data)
    par parallel API calls
        B->>D: GET /api/scenarios/10/layers/
        D->>P: features, ST_Buffer(base, comm radius)
        B->>D: GET /api/scenarios/10/metrics/
        D->>P: ST_Length, ST_Intersection, ST_DWithin
        B->>D: GET /api/scenarios/10/replay/
        D->>P: run steps
    end
    D-->>B: GeoJSON / JSON
    B->>D: GET /api/runs/{id}/return-range/ (per run)
    D->>P: ST_Buffer + ST_Covers
    B->>B: draw layers, routes, replay slider, results table
    B->>D: GET /api/scenarios/10/nearest/?lng=..&lat=.. (on map click)
    D->>P: KNN on geography index
```

The HTML pages are thin shells; all data comes from the REST API, so the API is the single source of truth and any other client
uses exactly the same endpoints as the browser.

## Database schema

```mermaid
erDiagram
    USER ||--o{ SCENARIO : owns
    USER ||--o{ RUN : created
    SCENARIO ||--o{ SCENARIO_FEATURE : contains
    SCENARIO ||--o{ RUN : has
    RUN ||--o{ RUN_STEP : records
    SCENARIO ||--o{ ROVER_STATION : parks
    SCENARIO ||--o{ INCIDENT : receives
    ROVER_STATION ||--o{ INCIDENT : dispatched_to
    USER ||--o{ INCIDENT : reported

    SCENARIO {
        bigint id PK
        varchar name
        varchar scenario_type "earthquake|wildfire|flood|industrial"
        int seed
        smallint grid_size "5..40"
        float cell_size_m
        float initial_battery
        float comm_radius_cells
        int max_steps
        point origin "SW grid corner, SRID 4326"
        point base "GiST + geography GiST"
        point target
        polygon extent "grid footprint, GiST"
        bigint owner_id FK
        timestamptz created_at
    }
    SCENARIO_FEATURE {
        bigint id PK
        bigint scenario_id FK
        varchar kind "obstacle|hazard"
        smallint cell_x
        smallint cell_y
        polygon geom "GiST + geography GiST"
        float cost_multiplier
    }
    RUN {
        bigint id PK
        bigint scenario_id FK
        varchar agent "astar"
        varchar source "builtin"
        varchar outcome
        bool success
        bool target_found
        bool returned_to_base
        int steps
        int collisions
        float battery_remaining
        linestring trajectory "GiST"
        bigint created_by_id FK
        timestamptz created_at
    }
    RUN_STEP {
        bigint id PK
        bigint run_id FK
        int step_index
        smallint cell_x
        smallint cell_y
        point position "GiST"
        float battery
        char action "N|S|E|W"
    }
    ROVER_STATION {
        bigint id PK
        bigint scenario_id FK
        varchar code "e.g. 21AB, unique per scenario"
        varchar specialty "general|water|fire|hazmat|rescue"
        smallint cell_x
        smallint cell_y
        point position "GiST"
    }
    INCIDENT {
        bigint id PK
        bigint scenario_id FK
        bigint station_id FK "the rover that was sent"
        varchar incident_type "flood|wildfire|industrial|earthquake"
        varchar required_specialty
        int seed "reproduces a random incident"
        smallint cell_x
        smallint cell_y
        point location "GiST"
        linestring route "A* route, GiST"
        float distance_m
        float route_length_m
        float battery_cost
        float eta_s
        bool used_fallback
        text reason
        bigint created_by_id FK
        timestamptz created_at
    }
```

Table names in PostgreSQL all follow one style, set with `db_table` in `models.py`: `SCENARIO` is `rover_scenario`, `SCENARIO_FEATURE` is
`rover_hazards`, `RUN` is `rover_route`, `RUN_STEP` is `rover_route_step`, `ROVER_STATION` is `rover_station` and `INCIDENT` is `rover_incident`
(renames are in migrations `0003` and `0008`). The raw-SQL queries read these names from the models, so a rename cannot break them.

Constraints worth noting (migration `0010`): the database itself rejects out-of-range scenario settings (grid size 5-40, cell size 5-200 m,
battery 20-1000, radio radius 1-60 cells, max steps 10-2000), negative battery on a run or step, a run whose `success` flag disagrees with its
`outcome`, a "successful" run that did not find the target and return, non-positive hazard costs, negative incident measurements, and an incident
whose required rover specialty does not match its type. `(scenario, cell_x, cell_y)` is unique for features and `(run, step_index)` is unique for steps; deleting a scenario
cascades to its features, runs and steps; deleting a user sets owners to `NULL` rather than deleting data.
Indexes are listed in [SPATIAL_QUERIES.md](SPATIAL_QUERIES.md#indexes).

Normalisation: the base and target are stored once, as points, and their grid cells are computed from them (`Scenario.base_cell`, `target_cell`) instead of
being kept in duplicate columns that could disagree. Two columns are deliberately denormalised for fast filtering and are protected by check constraints:
`run.success` (always equals `outcome = 'success'`) and `incident.required_specialty` (always the specialty for `incident_type`).

## Georeferencing

A scenario has a south-west `origin` and a `cell_size_m`. Cell `(x, y)` covers
`origin + (x, y) * cell_size_m` on a local flat-earth approximation
(`1 deg latitude = 111,320 m`, longitude scaled by `cos(latitude)`), where `x` runs east and `y` north. When a scenario is
created the origin is chosen so that the centre of the base cell lies exactly where the user clicked. The error of the
approximation over a few hundred metres is far below one cell. See `missions/simulation/geo.py`.

## Scenario generation and reproducibility

`generate_world(seed, type, size, battery)` seeds a private random-number generator from the arguments, grows obstacle and
hazard clusters according to a per-type profile, places the base in a corner region and the target in the far half, and
accepts the map only if the target is reachable and an optimal round trip costs at most 85 % of the battery. The same
arguments always give the same map; episodes are seeded separately so the A* run is reproducible too.

## Deployment configuration

| Concern | Mechanism |
|---|---|
| Configuration | environment variables (`.env`, template in `.env.example`) |
| Application server | Gunicorn (`WEB_CONCURRENCY` workers, default 3) behind nginx; Django's `runserver` is not used |
| Release step | a one-off `release` service runs `migrate`, `collectstatic` and `bootstrap_demo`, then exits; `web` starts only after it succeeds (`service_completed_successfully`) |
| Start-up order | `db` healthy -> `release` done -> `web` healthy (`/health/ready/`: PostgreSQL and PostGIS answer) -> `nginx` healthy |
| Health checks | `db`: `pg_isready`; `web`: `/health/ready/`; `nginx`: `/nginx-health`. Probes are exempt from the HTTPS redirect and accepted on `127.0.0.1` whatever the public host name |
| Persistence | named volumes `pgdata`, `pgadmin_data`, `static_files` (`docker compose down` keeps them; only `down -v` deletes data) |
| Networking | `frontend` (nginx, web, pgadmin) and `backend` (db, release, web, pgadmin), the latter `internal: true`; services find each other by name, no fixed IP addresses |
| Least exposure | DB port unpublished and on an internal network; pgAdmin on localhost only; `web` runs as a non-root user with `no-new-privileges` and all Linux capabilities dropped |
| Static files | `release` collects them into the `static_files` volume; nginx serves `/static/` from it read-only (WhiteNoise stays as a fallback) |
| Image | multi-stage build (dependencies in a build stage, only the virtualenv copied across), `COPY --chown` instead of a recursive `chown`, `.dockerignore` keeps `.git` and `.env` out of the image |
| Logs | JSON logs capped at 10 MB x 3 files per container; Gunicorn writes access and error logs to stdout |
| Deployment audit | `python manage.py check --deploy` passes apart from the two optional HSTS settings (`include_subdomains`, `preload`), left off on purpose because they affect every subdomain of the host |
