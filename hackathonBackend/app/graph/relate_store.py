"""Embedded Relate (Neo4j) graph store for connected healthcare supply-chain context."""

import atexit
from concurrent.futures import ThreadPoolExecutor
import math
import os
from typing import Any, Callable, Dict, List, Optional, TypeVar

import relate
from sqlalchemy.orm import Session

from app.core.schema import District, Driver, Inventory, Medicine, PHC

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_RELATE_PATH = os.getenv("RELATE_DB_PATH", ":memory:")


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance between two coordinates in kilometers."""
    r = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lon / 2) ** 2
    )
    return round(r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def _compute_risk(current_stock: int, avg_daily_consumption: float) -> tuple[float, str]:
    days_remaining = round(current_stock / max(1.0, avg_daily_consumption), 1)
    if days_remaining <= 3:
        risk_level = "CRITICAL"
    elif days_remaining <= 7:
        risk_level = "WARNING"
    else:
        risk_level = "SAFE"
    return days_remaining, risk_level


T = TypeVar("T")


class RelateGraphStore:
    """Manages an in-process Relate property graph synced with the SQL store."""

    def __init__(self, db_path: str = DEFAULT_RELATE_PATH) -> None:
        self.db_path = db_path
        # Relate connections are thread-affine (threadsafety=1); pin all graph ops to one worker thread.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate-db")
        self._conn = self._executor.submit(relate.connect, db_path).result()
        atexit.register(self.close)

    def close(self) -> None:
        """Close the Relate connection on its owning thread before interpreter shutdown."""
        if getattr(self, "_conn", None) is not None:
            try:
                self._executor.submit(self._conn.close).result(timeout=2)
            except Exception:
                pass
            self._conn = None
            self._executor.shutdown(wait=False)

    def _run(self, fn: Callable[[], T]) -> T:
        return self._executor.submit(fn).result()

    def reset(self) -> None:
        """Clear all nodes and relationships in the graph."""
        self._run(lambda: self._conn.execute("MATCH (n) DETACH DELETE n"))

    def query(self, cypher: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Execute a Cypher query and return rows as plain dictionaries."""
        def _exec() -> List[Dict[str, Any]]:
            cursor = self._conn.execute(cypher, params or {})
            return [{k: row[k] for k in row.keys()} if hasattr(row, "keys") else dict(row) for row in cursor]
        return self._run(_exec)

    def sync_from_sql(self, db: Session, max_neighbor_km: float = 50.0) -> Dict[str, int]:
        """Rebuild the Relate graph from SQLite/MySQL/Postgres tables."""
        districts = db.query(District).all()
        phcs = db.query(PHC).all()
        medicines = db.query(Medicine).all()
        inventories = db.query(Inventory).all()
        drivers = db.query(Driver).all()

        def _sync() -> Dict[str, int]:
            self._conn.execute("MATCH (n) DETACH DELETE n")

            for d in districts:
                self._conn.execute(
                    "MERGE (d:District {id: $id}) SET d.name = $name, d.state = $state",
                    {"id": d.id, "name": d.name, "state": d.state},
                )

            for p in phcs:
                self._conn.execute(
                    "MERGE (p:PHC {id: $id}) "
                    "SET p.name = $name, p.mandal_name = $mandal_name, "
                    "p.latitude = $lat, p.longitude = $lon",
                    {
                        "id": p.id,
                        "name": p.name,
                        "mandal_name": p.mandal_name or "",
                        "lat": p.latitude if p.latitude is not None else 0.0,
                        "lon": p.longitude if p.longitude is not None else 0.0,
                    },
                )
                self._conn.execute(
                    "MATCH (p:PHC {id: $pid}), (d:District {id: $did}) "
                    "MERGE (p)-[:IN_DISTRICT]->(d)",
                    {"pid": p.id, "did": p.district_id},
                )

            # Connect nearby PHCs with [:NEAR] edges for multi-hop supply routing
            near_edges = 0
            for i, p1 in enumerate(phcs):
                if p1.latitude is None or p1.longitude is None:
                    continue
                for p2 in phcs[i + 1 :]:
                    if p2.latitude is None or p2.longitude is None:
                        continue
                    dist_km = _haversine_km(p1.latitude, p1.longitude, p2.latitude, p2.longitude)
                    if dist_km <= max_neighbor_km:
                        self._conn.execute(
                            "MATCH (a:PHC {id: $a}), (b:PHC {id: $b}) "
                            "MERGE (a)-[:NEAR {distance_km: $dist}]->(b) "
                            "MERGE (b)-[:NEAR {distance_km: $dist}]->(a)",
                            {"a": p1.id, "b": p2.id, "dist": dist_km},
                        )
                        near_edges += 2

            for m in medicines:
                self._conn.execute(
                    "MERGE (m:Medicine {id: $id}) "
                    "SET m.name = $name, m.category = $category, m.unit = $unit",
                    {"id": m.id, "name": m.name, "category": m.category, "unit": m.unit or "unit"},
                )

            for inv in inventories:
                days_remaining, risk_level = _compute_risk(inv.current_stock, inv.avg_daily_consumption)
                self._conn.execute(
                    "MATCH (p:PHC {id: $pid}), (m:Medicine {id: $mid}) "
                    "MERGE (p)-[s:STOCKS]->(m) "
                    "SET s.current_stock = $stock, s.safety_threshold = $thresh, "
                    "s.avg_daily_consumption = $adc, s.days_remaining = $days, s.risk_level = $risk",
                    {
                        "pid": inv.phc_id,
                        "mid": inv.medicine_id,
                        "stock": inv.current_stock,
                        "thresh": inv.safety_threshold,
                        "adc": float(inv.avg_daily_consumption),
                        "days": days_remaining,
                        "risk": risk_level,
                    },
                )

            for drv in drivers:
                self._conn.execute(
                    "MERGE (drv:Driver {id: $id}) "
                    "SET drv.name = $name, drv.vehicle_type = $vtype, drv.status = $status, drv.phone = $phone",
                    {
                        "id": drv.id,
                        "name": drv.name,
                        "vtype": drv.vehicle_type,
                        "status": drv.status,
                        "phone": drv.phone,
                    },
                )
                self._conn.execute(
                    "MATCH (drv:Driver {id: $drv_id}), (d:District {id: $did}) "
                    "MERGE (drv)-[:SERVES]->(d)",
                    {"drv_id": drv.id, "did": drv.district_id},
                )

            return {
                "districts": len(districts),
                "phcs": len(phcs),
                "medicines": len(medicines),
                "stock_edges": len(inventories),
                "near_edges": near_edges,
                "drivers": len(drivers),
            }

        return self._run(_sync)

    def update_stock_edge(
        self,
        phc_id: str,
        medicine_id: str,
        current_stock: int,
        avg_daily_consumption: float,
        safety_threshold: int = 200,
    ) -> None:
        """Update a single [:STOCKS] relationship after dispensing or restocking."""
        days_remaining, risk_level = _compute_risk(current_stock, avg_daily_consumption)
        self._run(
            lambda: self._conn.execute(
                "MATCH (p:PHC {id: $pid})-[s:STOCKS]->(m:Medicine {id: $mid}) "
                "SET s.current_stock = $stock, s.days_remaining = $days, "
                "s.risk_level = $risk, s.safety_threshold = $thresh",
                {
                    "pid": phc_id,
                    "mid": medicine_id,
                    "stock": current_stock,
                    "days": days_remaining,
                    "risk": risk_level,
                    "thresh": safety_threshold,
                },
            )
        )

    def get_stats(self) -> Dict[str, Any]:
        """Return node and relationship counts from Relate."""
        node_counts = self.query(
            "MATCH (n) RETURN labels(n)[0] AS label, count(n) AS count"
        )
        rel_counts = self.query(
            "MATCH ()-[r]->() RETURN type(r) AS type, count(r) AS count"
        )
        return {"nodes": node_counts, "relationships": rel_counts}

    def get_redistribution_plan(
        self, phc_id: str, medicine_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Find nearby surplus donor PHCs and available drivers for critical stock."""
        med_filter = "AND m.id = $mid" if medicine_id else ""
        cypher = f"""
        MATCH (target:PHC {{id: $pid}})-[need:STOCKS]->(m:Medicine)
        WHERE need.risk_level IN ['CRITICAL', 'WARNING'] {med_filter}
        OPTIONAL MATCH (target)-[near:NEAR]->(donor:PHC)-[sup:STOCKS]->(m)
        WHERE sup.risk_level = 'SAFE' AND sup.current_stock > sup.safety_threshold
        OPTIONAL MATCH (donor)-[:IN_DISTRICT]->(d:District)<-[:SERVES]-(drv:Driver)
        WHERE drv.status = 'available'
        RETURN
            m.id AS medicine_id,
            m.name AS medicine_name,
            need.current_stock AS target_stock,
            need.days_remaining AS target_days_remaining,
            need.risk_level AS target_risk,
            donor.id AS donor_phc_id,
            donor.name AS donor_phc_name,
            near.distance_km AS distance_km,
            sup.current_stock AS donor_stock,
            sup.days_remaining AS donor_days_remaining,
            drv.id AS driver_id,
            drv.name AS driver_name,
            drv.vehicle_type AS vehicle_type
        ORDER BY near.distance_km ASC, sup.days_remaining DESC
        LIMIT 15
        """
        rows = self.query(cypher, {"pid": phc_id, "mid": medicine_id})
        return {"phc_id": phc_id, "cypher": cypher.strip(), "recommendations": rows}

    def get_outbreak_impact(self, phc_id: str) -> Dict[str, Any]:
        """Traverse 1-hop and 2-hop nearby PHCs to assess outbreak spillover risk."""
        cypher = """
        MATCH (origin:PHC {id: $pid})-[r:NEAR*1..2]->(neighbor:PHC)-[s:STOCKS]->(m:Medicine)
        WHERE neighbor.id <> origin.id AND s.risk_level IN ['CRITICAL', 'WARNING']
        RETURN DISTINCT
            neighbor.id AS neighbor_phc_id,
            neighbor.name AS neighbor_phc_name,
            m.id AS medicine_id,
            m.name AS medicine_name,
            s.current_stock AS current_stock,
            s.days_remaining AS days_remaining,
            s.risk_level AS risk_level
        ORDER BY s.days_remaining ASC
        LIMIT 20
        """
        rows = self.query(cypher, {"pid": phc_id})
        return {"origin_phc_id": phc_id, "cypher": cypher.strip(), "at_risk_neighbors": rows}

    def ask_graph(self, question: str) -> Dict[str, Any]:
        """Translate common connected-context questions into Relate Cypher queries."""
        q = question.lower()
        if "driver" in q:
            cypher = """
            MATCH (drv:Driver)-[:SERVES]->(d:District)<-[:IN_DISTRICT]-(p:PHC)-[s:STOCKS]->(m:Medicine)
            WHERE drv.status = 'available' AND s.risk_level = 'CRITICAL'
            RETURN drv.id AS driver_id, drv.name AS driver_name, drv.vehicle_type AS vehicle_type,
                   d.name AS district, p.id AS phc_id, p.name AS phc_name, m.name AS critical_medicine
            LIMIT 15
            """
            intent = "available_drivers_for_critical_phcs"
        elif "surplus" in q or "donor" in q or "redistribut" in q:
            cypher = """
            MATCH (need_phc:PHC)-[need:STOCKS]->(m:Medicine)<-[sup:STOCKS]-(donor:PHC)
            MATCH (need_phc)-[near:NEAR]->(donor)
            WHERE need.risk_level = 'CRITICAL' AND sup.risk_level = 'SAFE'
            RETURN need_phc.name AS critical_phc, m.name AS medicine, need.days_remaining AS need_days,
                   donor.name AS donor_phc, sup.current_stock AS donor_stock, near.distance_km AS distance_km
            ORDER BY near.distance_km ASC
            LIMIT 15
            """
            intent = "surplus_donor_matching"
        else:
            cypher = """
            MATCH (p:PHC)-[s:STOCKS]->(m:Medicine)
            WHERE s.risk_level IN ['CRITICAL', 'WARNING']
            OPTIONAL MATCH (p)-[:IN_DISTRICT]->(d:District)
            RETURN p.id AS phc_id, p.name AS phc_name, d.name AS district,
                   m.id AS medicine_id, m.name AS medicine_name,
                   s.current_stock AS current_stock, s.days_remaining AS days_remaining, s.risk_level AS risk_level
            ORDER BY s.days_remaining ASC
            LIMIT 20
            """
            intent = "critical_stock_overview"

        results = self.query(cypher)
        return {
            "question": question,
            "intent": intent,
            "cypher": cypher.strip(),
            "count": len(results),
            "results": results,
        }


relate_store = RelateGraphStore()
