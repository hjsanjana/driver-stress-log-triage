-- ---------------------------------------------------------------------------
-- stresslab results store (PostgreSQL 13+)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS hosts (
    host_id     serial PRIMARY KEY,
    hostname    text NOT NULL,
    platform    text NOT NULL,            -- linux | windows | linux-vm
    os_release  text NOT NULL,
    cpu         text,
    UNIQUE (hostname, platform, os_release)
);

CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id serial PRIMARY KEY,
    name        text NOT NULL,
    started_at  timestamptz NOT NULL DEFAULT now(),
    plan        jsonb NOT NULL
);

-- What *should* be covered: one row per workload x platform in the plan
CREATE TABLE IF NOT EXISTS workloads (
    workload    text NOT NULL,
    platform    text NOT NULL,
    category    text NOT NULL,            -- cpu | memory | gpu | pcie | storage
    PRIMARY KEY (workload, platform)
);

CREATE TABLE IF NOT EXISTS iterations (
    iteration_id     bigserial PRIMARY KEY,
    campaign_id      int  NOT NULL REFERENCES campaigns,
    host_id          int  NOT NULL REFERENCES hosts,
    workload         text NOT NULL,
    platform         text NOT NULL,
    driver_version   text NOT NULL DEFAULT 'n/a',
    firmware_version text NOT NULL DEFAULT 'n/a',
    seq              int  NOT NULL,       -- iteration number within (campaign, workload, version)
    started_at       timestamptz NOT NULL,
    duration_s       double precision,
    status           text NOT NULL CHECK (status IN ('PASS', 'FAIL', 'HANG', 'CRASH', 'SKIPPED')),
    exit_code        int,
    recovered        boolean,             -- crash-recovery check after a failure
    detail           text,
    FOREIGN KEY (workload, platform) REFERENCES workloads
);
CREATE INDEX IF NOT EXISTS iterations_series ON iterations (workload, platform, driver_version, started_at);

CREATE TABLE IF NOT EXISTS log_events (
    event_id      bigserial PRIMARY KEY,
    iteration_id  bigint NOT NULL REFERENCES iterations ON DELETE CASCADE,
    source        text NOT NULL,          -- kernel | journal | windows:<channel>
    ts            timestamptz NOT NULL,
    level         text NOT NULL,
    rule          text NOT NULL,
    category      text NOT NULL,
    severity      text NOT NULL,
    hang          boolean NOT NULL,
    signature     text NOT NULL,
    message       text NOT NULL,
    raw           jsonb
);
CREATE INDEX IF NOT EXISTS log_events_sig ON log_events (signature);
CREATE INDEX IF NOT EXISTS log_events_iter ON log_events (iteration_id);
