-- CareFlow schema. Idempotent: applied on every boot (a migration tool such as
-- Flyway or node-pg-migrate replaces this in production; see docs).
CREATE TABLE IF NOT EXISTS users (
  id           TEXT PRIMARY KEY,
  username     TEXT UNIQUE NOT NULL,
  display_name TEXT NOT NULL,
  role         TEXT NOT NULL CHECK (role IN ('member', 'reviewer'))
);

CREATE SEQUENCE IF NOT EXISTS care_request_number_seq;

CREATE TABLE IF NOT EXISTS care_requests (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  number          TEXT UNIQUE NOT NULL,
  member_id       TEXT NOT NULL REFERENCES users(id),
  procedure_code  TEXT NOT NULL,
  estimated_cost  INTEGER NOT NULL CHECK (estimated_cost BETWEEN 1 AND 100000),
  urgency         TEXT NOT NULL CHECK (urgency IN ('routine', 'urgent')),
  clinical_note   TEXT NOT NULL DEFAULT '',
  status          TEXT NOT NULL DEFAULT 'submitted'
                  CHECK (status IN ('submitted', 'approved', 'denied')),
  decision_reason TEXT,
  decided_by      TEXT REFERENCES users(id),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS audit_log (
  id         BIGSERIAL PRIMARY KEY,
  request_id UUID NOT NULL REFERENCES care_requests(id),
  actor_id   TEXT NOT NULL REFERENCES users(id),
  action     TEXT NOT NULL,
  details    JSONB NOT NULL DEFAULT '{}'::jsonb,
  at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Analytics sink. In production this table lives in Snowflake and is loaded by
-- the pipeline; locally it is a Postgres schema with the same shape so the
-- same SQL assertions run in both places (see qa/src/db/warehouse.ts).
CREATE SCHEMA IF NOT EXISTS analytics;
CREATE TABLE IF NOT EXISTS analytics.request_facts (
  request_number   TEXT PRIMARY KEY,
  procedure_code   TEXT NOT NULL,
  cost_band        TEXT NOT NULL,
  urgency          TEXT NOT NULL,
  status           TEXT NOT NULL,
  member_hash      TEXT NOT NULL,   -- salted hash; the raw member id never leaves the app
  decision_hours   NUMERIC(10, 2) NOT NULL,
  loaded_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
