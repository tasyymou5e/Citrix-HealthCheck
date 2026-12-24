-- Tables are owned by the owner role. The app role gets only the rights at the end.
CREATE TABLE sites (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name text NOT NULL UNIQUE,
  kind text NOT NULL CHECK (kind IN ('onprem', 'cloud', 'demo')),
  config jsonb NOT NULL DEFAULT '{}',
  thresholds jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE accounts (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  site_id integer REFERENCES sites (id) ON DELETE CASCADE, -- null for the mail account
  kind text NOT NULL CHECK (kind IN ('windows', 'cloud', 'mail')),
  username text NOT NULL,
  secret bytea NOT NULL, -- AES-256-GCM: nonce + ciphertext
  fingerprint text NOT NULL, -- hash of the targets it was saved for
  status text NOT NULL DEFAULT 'ready' CHECK (status IN ('ready', 'refused')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (site_id, kind)
);
CREATE TABLE logon_refusals (
  account text NOT NULL, -- normalised name
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON logon_refusals (account, at);
CREATE TABLE runs (
  id uuid PRIMARY KEY,
  site_id integer REFERENCES sites (id) ON DELETE SET NULL,
  site_name text NOT NULL,
  site_kind text NOT NULL,
  packs text[] NOT NULL,
  trigger text NOT NULL CHECK (trigger IN ('manual', 'schedule')),
  account text, -- user name shown in reports, never a secret
  operator text, -- stated by the person, not verified
  client text,
  status text NOT NULL CHECK (status IN ('queued', 'running', 'done', 'done_with_unknowns', 'failed', 'cancelled', 'interrupted')),
  message text,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  thresholds jsonb NOT NULL DEFAULT '{}', -- as used
  exclusions text[] NOT NULL DEFAULT '{}',
  excluded_count integer NOT NULL DEFAULT 0
);
CREATE INDEX ON runs (site_id, started_at DESC);
CREATE TABLE results (
  run_id uuid NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
  pack text NOT NULL,
  check_id text NOT NULL,
  entity text NOT NULL,
  value jsonb,
  status text NOT NULL,
  text text NOT NULL DEFAULT '',
  PRIMARY KEY (run_id, check_id, entity)
);
CREATE TABLE profiles (
  run_id uuid NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
  site_id integer REFERENCES sites (id) ON DELETE SET NULL,
  root_path text NOT NULL,
  folder text NOT NULL,
  username text,
  engine text NOT NULL, -- FSLogix, FSLogix ODFC, CPM, Unknown
  size_bytes bigint, -- null when unreadable
  file_count integer,
  last_write timestamptz,
  largest_folder text,
  largest_folder_bytes bigint,
  flags text[] NOT NULL DEFAULT '{}',
  scanned_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, root_path, folder)
);
CREATE INDEX ON profiles (site_id, root_path, folder, scanned_at DESC);
-- Trend data. user_hash is a keyed hash; client_subnet is masked. No real names or full addresses.
CREATE TABLE session_latency (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  session_key text NOT NULL,
  at timestamptz NOT NULL,
  rtt_ms integer,
  latency_ms integer, -- one way, as Citrix reports it
  user_hash text,
  machine text,
  delivery_group text,
  client_subnet text,
  source text NOT NULL DEFAULT 'session' CHECK (source IN ('session', 'machine_average')),
  PRIMARY KEY (site_id, session_key, at)
);
CREATE INDEX ON session_latency (site_id, at);
CREATE TABLE logons (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  logon_key text NOT NULL,
  at timestamptz NOT NULL,
  total_ms integer,
  phases jsonb NOT NULL DEFAULT '{}', -- {"brokering": ms|null, ...}
  user_hash text,
  machine text,
  delivery_group text,
  client_subnet text,
  PRIMARY KEY (site_id, logon_key)
);
CREATE INDEX ON logons (site_id, at);
CREATE TABLE host_samples (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  host text NOT NULL,
  at timestamptz NOT NULL,
  metrics jsonb NOT NULL,
  PRIMARY KEY (site_id, host, at)
);
CREATE TABLE probes (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  source text NOT NULL,
  target text NOT NULL,
  at timestamptz NOT NULL,
  attempts integer NOT NULL,
  failures integer NOT NULL,
  p50_ms real,
  p95_ms real,
  PRIMARY KEY (site_id, source, target, at)
);
CREATE TABLE failures (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  failure_key text NOT NULL,
  at timestamptz NOT NULL,
  reason text NOT NULL,
  machine text,
  delivery_group text,
  PRIMARY KEY (site_id, failure_key)
);
CREATE TABLE trend_hourly (
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  metric text NOT NULL,
  dimension text NOT NULL, -- '' for the whole site, else e.g. 'machine:srv1'
  hour timestamptz NOT NULL,
  count integer NOT NULL,
  p50 real,
  p95 real,
  extra jsonb NOT NULL DEFAULT '{}',
  PRIMARY KEY (site_id, metric, dimension, hour)
);
CREATE TABLE collections (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  source text NOT NULL, -- latency, logons, failures, hosts, probes
  window_start timestamptz NOT NULL,
  window_end timestamptz NOT NULL,
  status text NOT NULL CHECK (status IN ('ok', 'failed')),
  rows integer NOT NULL DEFAULT 0,
  error text
);
CREATE INDEX ON collections (site_id, source, window_end DESC);
CREATE TABLE schedules (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('collection', 'health')),
  packs text[] NOT NULL DEFAULT '{}',
  every_minutes integer, -- collection
  days integer[], -- health: 0 Monday to 6 Sunday
  at_time time, -- health, in the site time zone
  send_report text NOT NULL DEFAULT 'never' CHECK (send_report IN ('never', 'always', 'problems')),
  enabled boolean NOT NULL DEFAULT true,
  paused_reason text,
  last_started timestamptz,
  last_success timestamptz
);
CREATE TABLE app_settings (key text PRIMARY KEY, value jsonb NOT NULL);
CREATE TABLE audit (
  id bigint PRIMARY KEY,
  at timestamptz NOT NULL,
  event text NOT NULL,
  client text NOT NULL,
  operator text, -- stated, not verified
  account text,
  site_id integer, -- no foreign key: entries outlive sites
  detail jsonb NOT NULL,
  previous_hash text NOT NULL,
  hash text NOT NULL
);
