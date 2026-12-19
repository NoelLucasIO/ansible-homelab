-- Cairn: per-project work state for Claude sessions (tasks, decisions, session handoffs).
-- Knowledge (how-tos, reference, write-ups) lives in Trilium, not here; rows link to it.
-- Idempotent: safe to run on every deploy. Runs as the schema owner role.

CREATE SCHEMA IF NOT EXISTS cairn;
SET search_path = cairn;

CREATE TABLE IF NOT EXISTS projects (
    slug          text PRIMARY KEY CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    name          text NOT NULL,
    description   text NOT NULL DEFAULT '',
    status        text NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'paused', 'done', 'archived')),
    link          text NOT NULL DEFAULT '',          -- repo path, Trilium note, URL
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- One Claude conversation working on one project = one session.
CREATE TABLE IF NOT EXISTS sessions (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project       text NOT NULL REFERENCES projects (slug) ON UPDATE CASCADE,
    opened_at     timestamptz NOT NULL DEFAULT now(),
    closed_at     timestamptz,
    client        text NOT NULL DEFAULT '',          -- e.g. "claude.ai mobile", "claude code p620"
    summary       text NOT NULL DEFAULT '',
    next_step     text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS sessions_project_opened ON sessions (project, opened_at DESC);

CREATE TABLE IF NOT EXISTS tasks (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project       text NOT NULL REFERENCES projects (slug) ON UPDATE CASCADE,
    title         text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    detail        text NOT NULL DEFAULT '',
    status        text NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'in_progress', 'blocked', 'done', 'dropped')),
    priority      smallint NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),   -- 1 = highest
    blocker       text NOT NULL DEFAULT '',
    tags          text[] NOT NULL DEFAULT '{}',
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    closed_at     timestamptz,
    session_id    bigint REFERENCES sessions (id)    -- session that created it
);
CREATE INDEX IF NOT EXISTS tasks_project_status ON tasks (project, status);

-- Every status change, for history and the Grafana trend panels.
CREATE TABLE IF NOT EXISTS task_events (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id       bigint NOT NULL REFERENCES tasks (id) ON DELETE CASCADE,
    at            timestamptz NOT NULL DEFAULT now(),
    old_status    text,
    new_status    text NOT NULL,
    note          text NOT NULL DEFAULT '',
    session_id    bigint REFERENCES sessions (id)
);
CREATE INDEX IF NOT EXISTS task_events_at ON task_events (at);

CREATE TABLE IF NOT EXISTS decisions (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project       text NOT NULL REFERENCES projects (slug) ON UPDATE CASCADE,
    decision      text NOT NULL CHECK (length(decision) BETWEEN 1 AND 500),
    rationale     text NOT NULL DEFAULT '',
    alternatives  text NOT NULL DEFAULT '',
    tags          text[] NOT NULL DEFAULT '{}',
    link          text NOT NULL DEFAULT '',          -- Trilium note or other detail
    superseded_by bigint REFERENCES decisions (id),
    created_at    timestamptz NOT NULL DEFAULT now(),
    session_id    bigint REFERENCES sessions (id)
);
CREATE INDEX IF NOT EXISTS decisions_project_created ON decisions (project, created_at DESC);

-- Status history written by the database, so every writer (MCP server, psql) records it.
CREATE OR REPLACE FUNCTION task_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO cairn.task_events (task_id, old_status, new_status, session_id)
        VALUES (NEW.id, NULL, NEW.status, NEW.session_id);
        RETURN NEW;
    END IF;
    NEW.updated_at := now();
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        NEW.closed_at := CASE WHEN NEW.status IN ('done', 'dropped') THEN now() END;
        INSERT INTO cairn.task_events (task_id, old_status, new_status, note, session_id)
        VALUES (NEW.id, OLD.status, NEW.status,
                coalesce(current_setting('cairn.note', true), ''),
                nullif(current_setting('cairn.session', true), '')::bigint);
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS task_touch_ins ON tasks;
CREATE TRIGGER task_touch_ins AFTER INSERT ON tasks
    FOR EACH ROW EXECUTE FUNCTION task_touch();
DROP TRIGGER IF EXISTS task_touch_upd ON tasks;
CREATE TRIGGER task_touch_upd BEFORE UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION task_touch();

-- Every change to a project's name, description, link or status, written by the database.
CREATE TABLE IF NOT EXISTS project_events (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project       text NOT NULL REFERENCES projects (slug) ON UPDATE CASCADE,
    at            timestamptz NOT NULL DEFAULT now(),
    field         text NOT NULL,
    old_value     text NOT NULL DEFAULT '',
    new_value     text NOT NULL DEFAULT '',
    note          text NOT NULL DEFAULT '',
    session_id    bigint REFERENCES sessions (id)
);
CREATE INDEX IF NOT EXISTS project_events_project_at ON project_events (project, at DESC);

CREATE OR REPLACE FUNCTION project_touch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    f text;
    o text;
    n text;
BEGIN
    NEW.updated_at := now();
    FOREACH f IN ARRAY ARRAY['name', 'description', 'link', 'status'] LOOP
        EXECUTE format('SELECT ($1).%I::text, ($2).%I::text', f, f) INTO o, n USING OLD, NEW;
        IF o IS DISTINCT FROM n THEN
            INSERT INTO cairn.project_events (project, field, old_value, new_value, note, session_id)
            VALUES (NEW.slug, f, coalesce(o, ''), coalesce(n, ''),
                    coalesce(current_setting('cairn.note', true), ''),
                    nullif(current_setting('cairn.session', true), '')::bigint);
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS project_touch_upd ON projects;
CREATE TRIGGER project_touch_upd BEFORE UPDATE ON projects
    FOR EACH ROW EXECUTE FUNCTION project_touch();

-- Grafana: one row per project with its counts and last handoff.
CREATE OR REPLACE VIEW v_project_status AS
SELECT p.slug, p.name, p.status,
       count(t.id) FILTER (WHERE t.status = 'open')        AS open,
       count(t.id) FILTER (WHERE t.status = 'in_progress') AS in_progress,
       count(t.id) FILTER (WHERE t.status = 'blocked')     AS blocked,
       count(t.id) FILTER (WHERE t.status = 'done'
                             AND t.closed_at > now() - interval '30 days') AS done_30d,
       ls.opened_at AS last_session_at,
       ls.next_step AS next_step
  FROM projects p
  LEFT JOIN tasks t ON t.project = p.slug
  LEFT JOIN LATERAL (
        SELECT s.opened_at, s.next_step FROM sessions s
         WHERE s.project = p.slug ORDER BY s.opened_at DESC LIMIT 1) ls ON true
 GROUP BY p.slug, p.name, p.status, ls.opened_at, ls.next_step;
