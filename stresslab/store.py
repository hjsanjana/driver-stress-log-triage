"""PostgreSQL results store."""
from __future__ import annotations

import json
from importlib import resources
from typing import Iterable

import psycopg2
import psycopg2.extras

from .classify import Classified


def _sql(name: str) -> str:
    return resources.files("stresslab.sql").joinpath(name).read_text()


class Store:
    def __init__(self, dsn: str):
        self.conn = psycopg2.connect(dsn)
        self.conn.autocommit = False

    def init(self) -> None:
        with self.conn, self.conn.cursor() as c:
            c.execute(_sql("schema.sql"))
            c.execute(_sql("analytics.sql"))

    def reset(self) -> None:
        with self.conn, self.conn.cursor() as c:
            c.execute("DROP VIEW IF EXISTS v_coverage, v_signatures, v_series, v_regression, v_recovery")
            c.execute("DROP TABLE IF EXISTS log_events, iterations, workloads, campaigns, hosts CASCADE")
        self.init()

    def host(self, hostname: str, platform: str, os_release: str, cpu: str) -> int:
        with self.conn, self.conn.cursor() as c:
            c.execute("""INSERT INTO hosts (hostname, platform, os_release, cpu) VALUES (%s, %s, %s, %s)
                         ON CONFLICT (hostname, platform, os_release) DO UPDATE SET cpu = EXCLUDED.cpu
                         RETURNING host_id""", (hostname, platform, os_release, cpu))
            return c.fetchone()[0]

    def campaign(self, name: str, plan: dict) -> int:
        with self.conn, self.conn.cursor() as c:
            c.execute("INSERT INTO campaigns (name, plan) VALUES (%s, %s) RETURNING campaign_id",
                      (name, json.dumps(plan)))
            return c.fetchone()[0]

    def workloads(self, rows: Iterable[tuple[str, str, str]]) -> None:
        with self.conn, self.conn.cursor() as c:
            psycopg2.extras.execute_values(
                c, "INSERT INTO workloads (workload, platform, category) VALUES %s ON CONFLICT DO NOTHING",
                list(rows))

    def iteration(self, row: dict, events: list[Classified]) -> int:
        with self.conn, self.conn.cursor() as c:
            c.execute("""INSERT INTO iterations (campaign_id, host_id, workload, platform, driver_version,
                             firmware_version, seq, started_at, duration_s, status, exit_code, recovered, detail)
                         VALUES (%(campaign_id)s, %(host_id)s, %(workload)s, %(platform)s, %(driver_version)s,
                             %(firmware_version)s, %(seq)s, %(started_at)s, %(duration_s)s, %(status)s,
                             %(exit_code)s, %(recovered)s, %(detail)s)
                         RETURNING iteration_id""", row)
            iid = c.fetchone()[0]
            if events:
                psycopg2.extras.execute_values(c, """INSERT INTO log_events (iteration_id, source, ts, level, rule,
                        category, severity, hang, signature, message, raw) VALUES %s""",
                    [(iid, e.event.source, e.event.ts, e.event.level, e.rule, e.category, e.severity, e.hang,
                      e.signature, e.event.message[:2000], json.dumps(e.event.raw, default=str)) for e in events])
            return iid

    def query(self, sql: str, args=None) -> list[dict]:
        with self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as c:
            c.execute(sql, args)
            rows = [dict(r) for r in c.fetchall()]
        self.conn.commit()
        return rows

    def close(self) -> None:
        self.conn.close()
