-- Profile clean-ups: what a preview found, what a person chose, and what became of each choice.
CREATE TABLE cleanups (
  id uuid PRIMARY KEY,
  site_id integer NOT NULL REFERENCES sites (id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('caches', 'orphans', 'containers')),
  root_path text NOT NULL,
  settings jsonb NOT NULL,
  status text NOT NULL CHECK (
    status IN ('previewing', 'ready', 'cleaning', 'done', 'cancelled', 'failed', 'interrupted')
  ),
  sample boolean NOT NULL DEFAULT false,
  client text NOT NULL,
  operator text, -- stated, not verified
  account text,
  created_at timestamptz NOT NULL DEFAULT now(),
  previewed_at timestamptz,
  started_at timestamptz, -- of the cleaning
  finished_at timestamptz,
  message text,
  sessions_known boolean, -- null until the signed-in users were asked for
  notes jsonb NOT NULL DEFAULT '[]'
);
CREATE INDEX ON cleanups (site_id, created_at DESC);
CREATE TABLE cleanup_items (
  cleanup_id uuid NOT NULL REFERENCES cleanups (id) ON DELETE CASCADE,
  n integer NOT NULL,
  path text NOT NULL, -- below root_path
  username text,
  state text NOT NULL CHECK (state IN ('ready', 'kept', 'unknown')),
  reason text NOT NULL,
  bytes bigint, -- null: not known
  files integer,
  last_write timestamptz,
  chosen boolean NOT NULL DEFAULT false,
  result text CHECK (result IN ('working', 'done', 'partly', 'skipped', 'failed')),
  result_text text,
  freed bigint,
  done_at timestamptz,
  PRIMARY KEY (cleanup_id, n)
);
