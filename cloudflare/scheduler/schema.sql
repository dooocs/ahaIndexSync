-- UTC Unix seconds. No repo is live until explicitly enabled.
CREATE TABLE IF NOT EXISTS enabled (
  repo TEXT PRIMARY KEY,
  since INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatches (
  slot INTEGER NOT NULL,
  repo TEXT NOT NULL,
  file TEXT NOT NULL,
  state TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 1,
  status INTEGER,
  run_id TEXT,
  retry_at INTEGER,
  updated INTEGER NOT NULL DEFAULT (unixepoch()),
  PRIMARY KEY (slot, repo, file)
);
