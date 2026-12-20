-- BP-1.8 §4: one row per stored report. WITHOUT ROWID: 1 table row + 2 index rows = 3 rows written per report.
CREATE TABLE events (
  uuid           TEXT PRIMARY KEY CHECK (length(uuid) = 36),
  kind           TEXT NOT NULL CHECK (kind IN ('first','day')),
  install_id     TEXT NOT NULL CHECK (length(install_id) BETWEEN 10 AND 40),
  day            TEXT NOT NULL CHECK (day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  version        TEXT NOT NULL CHECK (length(version) <= 40),
  python         TEXT CHECK (python IS NULL OR length(python) <= 5),
  os             TEXT NOT NULL CHECK (os IN ('Darwin','Linux','Windows','other')),
  surface        TEXT CHECK (surface IS NULL OR surface IN ('cli','mcp_stdio','mcp_http','dashboard')),
  installer      TEXT CHECK (installer IS NULL OR length(installer) <= 10),
  install_source TEXT CHECK (install_source IS NULL OR length(install_source) <= 50),
  ci             INTEGER NOT NULL DEFAULT 0 CHECK (ci IN (0,1)),
  ok             INTEGER NOT NULL DEFAULT 0 CHECK (ok BETWEEN 0 AND 100000),
  err            INTEGER NOT NULL DEFAULT 0 CHECK (err BETWEEN 0 AND 100000),
  counts_json    TEXT NOT NULL DEFAULT '{}' CHECK (length(counts_json) <= 4096),
  source         TEXT NOT NULL DEFAULT 'live' CHECK (source IN ('live','posthog_import')),
  received_at    INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX events_day ON events(day);
CREATE INDEX events_install ON events(install_id, day);
