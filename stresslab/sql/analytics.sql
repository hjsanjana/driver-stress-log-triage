-- ---------------------------------------------------------------------------
-- Analytics views. Re-created on every ingest (CREATE OR REPLACE).
-- ---------------------------------------------------------------------------

-- 1. Coverage: every planned workload x platform x driver version, including
--    the ones that never ran (LEFT JOIN from the plan, not from the results).
CREATE OR REPLACE VIEW v_coverage AS
WITH versions AS (
    SELECT DISTINCT workload, platform, driver_version FROM iterations
), planned AS (
    SELECT w.workload, w.platform, w.category, coalesce(v.driver_version, 'n/a') AS driver_version
    FROM workloads w LEFT JOIN versions v USING (workload, platform)
)
SELECT p.category, p.workload, p.platform, p.driver_version,
       count(i.iteration_id) FILTER (WHERE i.status <> 'SKIPPED')            AS executed,
       count(i.iteration_id) FILTER (WHERE i.status = 'PASS')                AS passed,
       count(i.iteration_id) FILTER (WHERE i.status IN ('FAIL','HANG','CRASH')) AS failed,
       count(i.iteration_id) FILTER (WHERE i.status = 'SKIPPED')             AS skipped,
       max(i.started_at)                                                      AS last_run,
       CASE WHEN count(i.iteration_id) FILTER (WHERE i.status <> 'SKIPPED') = 0 THEN 'NOT COVERED'
            WHEN count(i.iteration_id) FILTER (WHERE i.status IN ('FAIL','HANG','CRASH')) > 0 THEN 'FAILING'
            ELSE 'COVERED' END                                                AS coverage
FROM planned p
LEFT JOIN iterations i ON i.workload = p.workload AND i.platform = p.platform
                      AND i.driver_version = p.driver_version
GROUP BY p.category, p.workload, p.platform, p.driver_version;

-- 2. Failure signatures, ranked by how many iterations they hit
CREATE OR REPLACE VIEW v_signatures AS
SELECT e.signature, e.rule, e.category, max(e.severity) AS severity,
       count(*)                                   AS events,
       count(DISTINCT e.iteration_id)             AS iterations,
       array_agg(DISTINCT i.workload)             AS workloads,
       array_agg(DISTINCT i.driver_version)       AS driver_versions,
       min(e.ts) AS first_seen, max(e.ts) AS last_seen,
       rank() OVER (ORDER BY count(DISTINCT e.iteration_id) DESC) AS rank
FROM log_events e JOIN iterations i USING (iteration_id)
WHERE e.category <> 'info'
GROUP BY e.signature, e.rule, e.category;

-- 3. Per-series behaviour (window functions over the iteration order):
--    flips between pass and fail, longest failure streak (gaps-and-islands),
--    mean iterations between failures, rolling failure rate.
CREATE OR REPLACE VIEW v_series AS
WITH ordered AS (
    SELECT i.*,
           (i.status IN ('FAIL','HANG','CRASH'))::int AS bad,
           row_number() OVER w AS n
    FROM iterations i
    WHERE i.status <> 'SKIPPED'
    WINDOW w AS (PARTITION BY workload, platform, driver_version ORDER BY started_at, seq)
), marked AS (
    SELECT o.*,
           lag(bad) OVER w                                    AS prev_bad,
           avg(bad) OVER (w ROWS BETWEEN 9 PRECEDING AND CURRENT ROW) AS rolling10,
           n - row_number() OVER (PARTITION BY workload, platform, driver_version, bad ORDER BY started_at, seq) AS island
    FROM ordered o
    WINDOW w AS (PARTITION BY workload, platform, driver_version ORDER BY started_at, seq)
), streaks AS (
    SELECT workload, platform, driver_version, island, count(*) AS len
    FROM marked WHERE bad = 1 GROUP BY workload, platform, driver_version, island
), gaps AS (
    SELECT workload, platform, driver_version,
           n - lag(n) OVER (PARTITION BY workload, platform, driver_version ORDER BY n) AS gap
    FROM marked WHERE bad = 1
)
SELECT m.workload, m.platform, m.driver_version,
       count(*)                                         AS runs,
       sum(m.bad)                                       AS failures,
       sum(CASE WHEN m.status = 'HANG' THEN 1 ELSE 0 END) AS hangs,
       round(avg(m.bad)::numeric, 3)                    AS fail_rate,
       sum(CASE WHEN m.prev_bad IS NOT NULL AND m.prev_bad <> m.bad THEN 1 ELSE 0 END) AS flips,
       coalesce((SELECT max(len) FROM streaks s WHERE s.workload = m.workload AND s.platform = m.platform
                 AND s.driver_version = m.driver_version), 0)  AS longest_fail_streak,
       (SELECT round(avg(gap)::numeric, 1) FROM gaps g WHERE g.workload = m.workload AND g.platform = m.platform
                 AND g.driver_version = m.driver_version AND gap IS NOT NULL) AS mean_iters_between_failures,
       round(max(m.rolling10)::numeric, 2)              AS worst_rolling10,
       CASE WHEN sum(m.bad) = 0 THEN 'stable'
            WHEN sum(m.bad) = count(*) THEN 'hard failure'
            WHEN sum(CASE WHEN m.status = 'HANG' THEN 1 ELSE 0 END) > 0 THEN 'INTERMITTENT HANG'
            ELSE 'intermittent' END                     AS verdict
FROM marked m
GROUP BY m.workload, m.platform, m.driver_version;

-- 4. Driver-version regression with Wilson 95 % intervals: a version is a
--    *significant* regression when its lower bound is above the previous
--    version's upper bound (ordered by first appearance).
CREATE OR REPLACE VIEW v_regression AS
WITH rates AS (
    SELECT workload, platform, driver_version,
           count(*)::float AS n,
           sum((status IN ('FAIL','HANG','CRASH'))::int)::float AS k,
           min(started_at) AS first_seen
    FROM iterations WHERE status <> 'SKIPPED'
    GROUP BY workload, platform, driver_version
), wilson AS (
    SELECT *, k / n AS p,
           ((k / n) + 1.96^2 / (2 * n)) / (1 + 1.96^2 / n) AS center,
           1.96 * sqrt((k / n) * (1 - k / n) / n + 1.96^2 / (4 * n * n)) / (1 + 1.96^2 / n) AS half
    FROM rates
), ordered AS (
    SELECT *, center - half AS lo, center + half AS hi,
           lag(driver_version) OVER w AS prev_version,
           lag(center + half)  OVER w AS prev_hi,
           lag(center - half)  OVER w AS prev_lo
    FROM wilson
    WINDOW w AS (PARTITION BY workload, platform ORDER BY first_seen)
)
SELECT workload, platform, driver_version, n::int AS runs, k::int AS failures,
       round(p::numeric, 3) AS fail_rate, round(lo::numeric, 3) AS ci_lo, round(hi::numeric, 3) AS ci_hi,
       prev_version,
       CASE WHEN prev_version IS NULL THEN 'baseline'
            WHEN lo > prev_hi THEN 'REGRESSION'
            WHEN hi < prev_lo THEN 'improvement'
            ELSE 'no significant change' END AS verdict
FROM ordered;

-- 5. Crash recovery: after a failure, did the reload/health check bring it back?
CREATE OR REPLACE VIEW v_recovery AS
SELECT workload, platform, driver_version,
       count(*) FILTER (WHERE status IN ('FAIL','HANG','CRASH'))       AS failures,
       count(*) FILTER (WHERE recovered)                               AS recovered,
       count(*) FILTER (WHERE status IN ('FAIL','HANG','CRASH') AND recovered IS NOT TRUE) AS not_recovered
FROM iterations GROUP BY workload, platform, driver_version
HAVING count(*) FILTER (WHERE status IN ('FAIL','HANG','CRASH')) > 0;
