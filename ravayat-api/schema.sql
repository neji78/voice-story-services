-- PostgreSQL schema for Ravayat API.
-- Active-take constraints are added after takes/take_revisions exist to resolve
-- the intentional voices <-> takes relationship.

CREATE TABLE IF NOT EXISTS users (
 id text PRIMARY KEY,
 username text NOT NULL UNIQUE,
 name text NOT NULL,
 role text NOT NULL CHECK (role IN ('admin','member')),
 password text NOT NULL,
 active boolean NOT NULL DEFAULT true,
 temp_until timestamptz,
 assignment_revision bigint NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
 token text PRIMARY KEY,
 user_id text NOT NULL REFERENCES users(id),
 csrf text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 seen_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS login_limits (
 key text PRIMARY KEY,
 hits int NOT NULL,
 expires timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS voices (
 id text PRIMARY KEY,
 name text NOT NULL,
 owner text NOT NULL REFERENCES users(id),
 assignee text REFERENCES users(id),
 status text NOT NULL DEFAULT 'draft'
   CHECK (status IN ('draft','audioReview','audioReturned','audioApproved')),
 original_key text NOT NULL,
 original_type text NOT NULL,
 original_filename text NOT NULL,
 reference_key text NOT NULL,
 frames bigint NOT NULL CHECK (frames > 0),
 active_take_id text,
 active_take_version bigint,
 review_note text,
 version bigint NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK (assignee IS DISTINCT FROM owner),
 CHECK ((active_take_id IS NULL) = (active_take_version IS NULL))
);
CREATE INDEX IF NOT EXISTS voices_order ON voices(created_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS voices_owner ON voices(owner);
CREATE INDEX IF NOT EXISTS voices_assignee ON voices(assignee);

CREATE TABLE IF NOT EXISTS takes (
 id text PRIMARY KEY,
 voice_id text NOT NULL REFERENCES voices(id),
 owner text NOT NULL REFERENCES users(id),
 version bigint NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (id, voice_id)
);
CREATE INDEX IF NOT EXISTS takes_voice ON takes(voice_id,created_at DESC,id DESC);

CREATE TABLE IF NOT EXISTS take_revisions (
 take_id text NOT NULL REFERENCES takes(id),
 version bigint NOT NULL,
 name text NOT NULL,
 start_ms bigint NOT NULL,
 end_ms bigint NOT NULL,
 frames bigint NOT NULL,
 object_key text NOT NULL,
 PRIMARY KEY(take_id,version),
 CHECK (start_ms >= 0 AND end_ms > start_ms AND frames > 0)
);

-- Ensure the selected take belongs to this voice and the selected revision exists.
DO $$ BEGIN
 ALTER TABLE voices ADD CONSTRAINT voices_active_take_belongs_to_voice
   FOREIGN KEY (active_take_id, id) REFERENCES takes(id, voice_id)
   DEFERRABLE INITIALLY DEFERRED;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
DO $$ BEGIN
 ALTER TABLE voices ADD CONSTRAINT voices_active_take_revision_exists
   FOREIGN KEY (active_take_id, active_take_version)
   REFERENCES take_revisions(take_id, version)
   DEFERRABLE INITIALLY DEFERRED;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

CREATE TABLE IF NOT EXISTS audit (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 actor text NOT NULL REFERENCES users(id),
 action text NOT NULL,
 target text NOT NULL,
 details jsonb NOT NULL,
 request_id text NOT NULL,
 at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS idempotency (
 actor text NOT NULL REFERENCES users(id),
 route text NOT NULL,
 key text NOT NULL,
 fingerprint text NOT NULL,
 body jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(actor,route,key)
);
