-- rascor license server — D1 schema.
-- Run once after `wrangler d1 create rascor-licenses`:
--   wrangler d1 execute rascor-licenses --remote --file=./schema.sql

CREATE TABLE IF NOT EXISTS codes (
  code         TEXT PRIMARY KEY,
  type         TEXT NOT NULL,           -- 'daily', 'lifetime', 'unban'
  status       TEXT NOT NULL DEFAULT 'unused',
                                        -- 'unused' | 'active' | 'expired' |
                                        -- 'used' (one-shot unban consumed) |
                                        -- 'revoked'
  hardware_fp  TEXT,                    -- SHA256 of HW (NULL until activated)
  activated_at INTEGER,                 -- unix seconds; NULL until activated
  expires_at   INTEGER,                 -- unix seconds; NULL for lifetime/unban
  allow_vm     INTEGER NOT NULL DEFAULT 0,
                                        -- 1 = bypass anti-VM for this code
  note         TEXT,
  created_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_codes_status ON codes(status);
CREATE INDEX IF NOT EXISTS idx_codes_fp     ON codes(hardware_fp);
CREATE INDEX IF NOT EXISTS idx_codes_type   ON codes(type);

CREATE TABLE IF NOT EXISTS bans (
  hardware_fp  TEXT NOT NULL,
  code         TEXT NOT NULL,
  banned_at    INTEGER NOT NULL,
  reason       TEXT,
  PRIMARY KEY (hardware_fp, code)
);

CREATE TABLE IF NOT EXISTS heartbeats (
  code        TEXT PRIMARY KEY,
  last_seen   INTEGER NOT NULL,
  ip          TEXT,
  user_agent  TEXT,
  is_vm       INTEGER NOT NULL DEFAULT 0
);
