# Project Resilience: AI-Powered Health Supply Chain for PHCs

Project Resilience helps Primary Health Centres (PHCs) and District Medical Officers stop running out of essential medicines. It predicts stockouts from dispensing history, finds nearby PHCs that have surplus stock, and sends a cold-chain driver to move medicine between them. Deliveries are confirmed with an OTP.


Login details of admin , manager and driver accounts : 

District Admin :  bhanu@gmail.com/123456
Facility Stock manager : prasad@gmail.com/123456
Driver : manu@gmail.com/123456

The repository has two apps:

| Folder | What it is | Stack |
| --- | --- | --- |
| [`hackathonBackend/`](hackathonBackend/) | REST API, forecasting, federated learning, redistribution engine, **Relate graph** | Python, FastAPI, SQLAlchemy, SQLite/MySQL/Postgres, Flower, **Relate** |
| [`Smart_Health/`](Smart_Health/) | Dispensing, command, transfers and analytics app | Flutter (Android, iOS, Web, Desktop) |

### Live links

| What | Link |
| --- | --- |
| Backend API (Render) | https://devpost-hackathon-3.onrender.com |
| Interactive API docs (Swagger) | https://devpost-hackathon-3.onrender.com/docs |
| Relate graph stats | https://devpost-hackathon-3.onrender.com/api/graph/stats |

> The backend runs on Render's free tier and sleeps when idle. The first request can take 30–60 seconds while it wakes up.

---

## For judges: where we use Relate

Relate is the **embedded graph database** inside our backend. It runs in **in-memory mode** and is rebuilt from `hackathonBackend/resilience.db` every time the API starts. We use it for supply-chain questions that need several hops, which would be awkward as SQL joins: *which nearby PHC has surplus of the medicine this PHC is short of, and which driver can carry it?*

### See it live (no setup needed)

| Try this | What it shows |
| --- | --- |
| [`/api/graph/stats`](https://devpost-hackathon-3.onrender.com/api/graph/stats) | The graph Relate built at startup: 75 PHC, 31 District, 6 Medicine and 1 Driver nodes; 740 `NEAR`, 120 `STOCKS`, 75 `IN_DISTRICT` and 1 `SERVES` relationships |
| [`/api/graph/redistribution-plan/PHC-D01-03`](https://devpost-hackathon-3.onrender.com/api/graph/redistribution-plan/PHC-D01-03) | Medicines at risk at PHC-D01-03 → nearby donor PHCs with surplus → available driver, sorted by distance |
| [`/api/graph/outbreak-impact/PHC-D01-01`](https://devpost-hackathon-3.onrender.com/api/graph/outbreak-impact/PHC-D01-01) | Neighbouring PHCs 1–2 hops away (`NEAR*1..2`) whose stock is at risk if an outbreak starts at PHC-D01-01 |
| [Swagger → `POST /api/graph/ask`](https://devpost-hackathon-3.onrender.com/docs) | Ask in plain English, e.g. `{"question": "Which drivers can help critical PHCs?"}`, `"Which PHCs have surplus to redistribute?"` or `"Show critical stock"` |

Every graph response includes the **Cypher query** Relate ran, so you can see the traversal behind each answer.

On Render, the startup log shows:
```
🕸️ Relate graph ready: {'districts': 31, 'phcs': 75, 'medicines': 6, 'stock_edges': 120, 'near_edges': 740, 'drivers': 1}
```

### Where Relate is in the code

| # | File | Line(s) | What happens |
| --- | --- | --- | --- |
| 1 | [`hackathonBackend/requirements.txt`](hackathonBackend/requirements.txt) | 16 | `relate-db>=1.5.0` is installed |
| 2 | [`hackathonBackend/app/graph/relate_store.py`](hackathonBackend/app/graph/relate_store.py) | 15, 53 | `RELATE_DB_PATH` defaults to `":memory:"`; `relate.connect(db_path)` opens the embedded graph |
| 3 | 〃 | 80 | `sync_from_sql()` builds District, PHC, Medicine and Driver nodes and `IN_DISTRICT`, `NEAR`, `STOCKS` and `SERVES` relationships from SQL |
| 4 | 〃 | 188 | `update_stock_edge()` updates one `PHC-[:STOCKS]->Medicine` relationship after a dispense |
| 5 | 〃 | 214 | `get_stats()` counts nodes and relationships |
| 6 | 〃 | 224 | `get_redistribution_plan()`: need → nearby donor → available driver |
| 7 | 〃 | 256 | `get_outbreak_impact()`: variable-length `NEAR*1..2` spillover traversal |
| 8 | 〃 | 275 | `ask_graph()`: plain-English question → Cypher query |
| 9 | [`hackathonBackend/app/main.py`](hackathonBackend/app/main.py) | 14, 30 | On startup, `relate_store.sync_from_sql(db)` builds the graph |
| 10 | [`hackathonBackend/app/api/routes.py`](hackathonBackend/app/api/routes.py) | 449 | `POST /api/phcs/{phc_id}/dispense-medicine` updates SQL, then calls `relate_store.update_stock_edge()` |
| 11 | 〃 | 1121–1162 | `/api/graph/sync`, `/stats`, `/redistribution-plan/{phc_id}`, `/outbreak-impact/{phc_id}`, `/ask` |

### Relate mode at a glance

| | |
| --- | --- |
| **Mode** | In memory (`:memory:`) |
| **Persistent store** | [`hackathonBackend/resilience.db`](hackathonBackend/resilience.db). The graph is rebuilt from it on every startup. |
| **Why** | SQL stays the only source of truth, so the graph never drifts from it. The graph is a fast layer for multi-hop queries and can always be regenerated. |

For the full graph model and query details, see [How it uses Relate](#how-it-uses-relate) below.

---

## Architecture

```
 ┌──────────────────────┐   HTTP/JSON    ┌──────────────────────────────────────────┐
 │  Smart_Health        │ ─────────────▶ │  hackathonBackend (FastAPI, /api/*)      │
 │  Flutter app         │                │                                          │
 │  (PHC staff, DMO,    │                │  ┌────────────────┐   sync on startup    │
 │   drivers)           │                │  │ SQL store      │ ───────────────────▶ │
 └──────────────────────┘                │  │ resilience.db  │   + live edge update │
                                         │  │ (source of     │                      │
                                         │  │  truth)        │   ┌───────────────┐  │
                                         │  └────────────────┘   │ Relate graph  │  │
                                         │                       │ (:memory:)    │  │
                                         │  forecasting/         │ Cypher        │  │
                                         │  federated/           │ traversals    │  │
                                         │  redistribution/      └───────────────┘  │
                                         └──────────────────────────────────────────┘
```

---

## How it uses Relate

### Mode: **in memory**

The backend runs [Relate](https://pypi.org/project/relate-db/) (`relate-db` in `requirements.txt`) as an embedded property graph that lives inside the API process. It is set up in
[`hackathonBackend/app/graph/relate_store.py`](hackathonBackend/app/graph/relate_store.py):

```python
DEFAULT_RELATE_PATH = os.getenv("RELATE_DB_PATH", ":memory:")
...
self._conn = relate.connect(db_path)
```

**Why in-memory:** the SQL database stays the single source of truth. Every time the backend starts, it rebuilds the graph from SQL, so the graph can never drift out of sync with the data. We use the graph only for fast multi-hop "connected context" queries, such as which nearby PHC can donate stock and which driver can carry it. Because the graph can always be regenerated from SQL, it doesn't need its own store.

### Persistent store

| What | Where |
| --- | --- |
| Persistent data the graph is built from | [`hackathonBackend/resilience.db`](hackathonBackend/resilience.db) (SQLite: 75 PHCs, 31 districts, 6 medicines, 120 inventory rows, 7,216 dispensing logs, drivers) |
| Graph store code | [`hackathonBackend/app/graph/relate_store.py`](hackathonBackend/app/graph/relate_store.py) |
| Startup sync | [`hackathonBackend/app/main.py`](hackathonBackend/app/main.py), in `on_startup()`, calls `relate_store.sync_from_sql(db)` |
| Graph API endpoints | [`hackathonBackend/app/api/routes.py`](hackathonBackend/app/api/routes.py), section 14, under `/api/graph/*` |

To keep the graph on disk instead, set `RELATE_DB_PATH` to a directory or file path. No code changes are needed.

### Graph model

`sync_from_sql()` builds this graph from the SQL tables:

```
(:District {id, name, state})
(:PHC {id, name, mandal_name, latitude, longitude})
(:Medicine {id, name, category, unit})
(:Driver {id, name, vehicle_type, status, phone})

(:PHC)-[:IN_DISTRICT]->(:District)
(:PHC)-[:NEAR {distance_km}]->(:PHC)        // both directions, haversine ≤ 50 km (configurable)
(:PHC)-[:STOCKS {current_stock, safety_threshold, avg_daily_consumption,
                 days_remaining, risk_level}]->(:Medicine)   // risk: CRITICAL ≤3d, WARNING ≤7d, SAFE
(:Driver)-[:SERVES]->(:District)
```

### How the graph stays current

1. **On startup**, the graph is cleared and rebuilt from SQL (`MATCH (n) DETACH DELETE n`, then `MERGE` for every entity).
2. **On every dispense** (`POST /api/phcs/{phc_id}/dispense-medicine`), the SQL row is updated first. Then `relate_store.update_stock_edge()` updates only the affected `[:STOCKS]` edge, recalculating `days_remaining` and `risk_level`.
3. **On demand**, `POST /api/graph/sync?max_neighbor_km=50` rebuilds the whole graph. It can also rebuild with a different radius for `NEAR` edges.

Relate connections are tied to one thread, so all graph work runs on a single dedicated worker thread (a `ThreadPoolExecutor` with `max_workers=1`). The connection is closed cleanly when the app exits.

### What the graph answers

| Endpoint | Graph query | Why a graph |
| --- | --- | --- |
| `GET /api/graph/redistribution-plan/{phc_id}?medicine_id=` | PHC with CRITICAL or WARNING stock → `NEAR` donor PHC with SAFE surplus of the same medicine → donor's `District` ← available `Driver` | One traversal finds the need, the donor, the distance and the transport |
| `GET /api/graph/outbreak-impact/{phc_id}` | `(origin)-[:NEAR*1..2]->(neighbor)-[:STOCKS]->(m)` where stock is at risk | Variable-length hops show 1-hop and 2-hop spillover risk around an outbreak |
| `POST /api/graph/ask` `{"question": "..."}` | Maps a plain-English question to a Cypher query: **drivers** for critical PHCs, **surplus/donor** matching, or a **critical stock** overview | Natural-language access to the connected data |
| `GET /api/graph/stats` | Counts nodes by label and relationships by type | Checks that the graph was built |
| `POST /api/graph/sync` | Full rebuild from SQL | Manual resync |

Each response includes the Cypher query that was run, so the reasoning can be checked.

Example redistribution query:

```cypher
MATCH (target:PHC {id: $pid})-[need:STOCKS]->(m:Medicine)
WHERE need.risk_level IN ['CRITICAL', 'WARNING']
OPTIONAL MATCH (target)-[near:NEAR]->(donor:PHC)-[sup:STOCKS]->(m)
WHERE sup.risk_level = 'SAFE' AND sup.current_stock > sup.safety_threshold
OPTIONAL MATCH (donor)-[:IN_DISTRICT]->(d:District)<-[:SERVES]-(drv:Driver)
WHERE drv.status = 'available'
RETURN m.name, donor.name, near.distance_km, sup.current_stock, drv.name
ORDER BY near.distance_km ASC, sup.days_remaining DESC
```

### Trying it

With the backend running:

```bash
curl http://localhost:8000/api/graph/stats
curl http://localhost:8000/api/graph/redistribution-plan/PHC-D01-03
curl http://localhost:8000/api/graph/outbreak-impact/PHC-D01-03
curl -X POST http://localhost:8000/api/graph/ask -H "Content-Type: application/json" \
     -d '{"question": "Which drivers can help critical PHCs?"}'
```

The startup log should show a line like `🕸️ Relate graph ready: {'districts': 31, 'phcs': 75, ...}`.

---

## Features

- **Inventory and dispensing:** a live stock ledger for each PHC. Each dispense updates SQL and the Relate graph.
- **Stockout forecasting:** forecasts stock from dispensing history (`app/forecasting/`).
- **Federated learning:** PHCs train a shared model with Flower without sharing raw data (`app/federated/`). The global model is saved in `app/saved_models/`.
- **Redistribution engine:** an optimizer that proposes PHC-to-PHC transfers (`app/redistribution/`), backed by the graph traversals above.
- **Cold-chain logistics:** assigns drivers, confirms pickup, and verifies delivery with an OTP. Road distances come from OSRM (`app/sim/osrm_distance.py`).
- **Outbreak simulation:** injects an outbreak and checks its impact on neighbouring PHCs.
- **Bed capacity and patient rerouting:** recommends where to reroute patients between PHCs.
- **Outbreak advisor:** the Gemini-backed endpoint `POST /api/gemini/outbreak-advisor`.
- **Flutter app:** dispense, command, transfers and analytics screens, with layouts for mobile, tablet, web and desktop.

---

## Getting started

### Backend

```bash
cd hackathonBackend
python -m venv venv
# Windows: venv\Scripts\activate    macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # optional; SQLite (resilience.db) is used by default
uvicorn app.main:app --reload --port 8000
```

- Swagger docs: http://localhost:8000/docs
- Database: `DATABASE_URL` (Postgres or MySQL) if set, otherwise MySQL from `MYSQL_*`, otherwise the bundled SQLite file `resilience.db`.
- Optional: set `GEMINI_API_KEY` for the outbreak advisor and `RELATE_DB_PATH` to keep the graph on disk.
- To re-seed the data, use the scripts in `app/sim/` (`seed_districts.py`, `seed_all_phcs.py`, `seed_inventory_all_phcs.py`, `import_drivers.py`).
- Docker: `docker build -t resilience-api . && docker run -p 8000:8000 resilience-api`

### Frontend

```bash
cd Smart_Health
flutter pub get
flutter run -d chrome        # or an Android/iOS device, windows, macos, linux
```

The API base URL is set in `Smart_Health/lib/services/api_service.dart` (default `http://localhost:8000/api`). For more on the app, see [`Smart_Health/README.md`](Smart_Health/README.md).

---

## Repository layout

```
hackathonBackend/
  app/
    main.py               FastAPI app; startup builds DB schema + Relate graph
    api/routes.py         All /api endpoints (incl. /api/graph/*)
    graph/relate_store.py Relate in-memory graph: sync, edge updates, Cypher queries
    core/                 DB engine, SQLAlchemy schema, model persistence
    forecasting/          Stockout model
    federated/            Flower client/server + model
    redistribution/       Transfer optimizer
    sim/                  Seeders, mock data, OSRM distance
    saved_models/         Saved federated model
  resilience.db           SQLite data the Relate graph is built from
  requirements.txt, Dockerfile, Procfile, app.yaml
  VIDEO_DEMO_SCRIPT.md    Demo walkthrough
Smart_Health/             Flutter app (lib/, android/, ios/, web/, ...)
```
