-- Applied at startup under an advisory lock. Every statement is idempotent.
-- Columns ending in _enc hold Fernet ciphertext: they contain identity data.

CREATE TABLE IF NOT EXISTS job_descriptions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title       text NOT NULL,
    body        text NOT NULL,
    rubric      jsonb NOT NULL DEFAULT '[]',   -- requirements to score against
    weights     jsonb NOT NULL DEFAULT '{}',   -- factor weights; changing them needs no AI call
    mask_institutions     boolean NOT NULL DEFAULT true,
    mask_graduation_year  boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per distinct file. sha256 makes a re-upload a no-op.
CREATE TABLE IF NOT EXISTS documents (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    sha256        text NOT NULL UNIQUE,
    kind          text NOT NULL CHECK (kind IN ('pdf', 'docx')),
    size_bytes    integer NOT NULL,
    raw_enc       bytea NOT NULL,
    filename_enc  bytea NOT NULL,              -- filenames often contain the candidate's name
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS parsed_documents (
    document_id     uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
    parser_version  text NOT NULL,
    page_count      integer NOT NULL,
    used_ocr        boolean NOT NULL,
    blocks_enc      bytea NOT NULL,            -- unredacted text
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, parser_version)
);

-- The only text an external AI may see.
CREATE TABLE IF NOT EXISTS redacted_documents (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id   uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
    config_hash   text NOT NULL,               -- redaction rules version + switches
    blocks        jsonb NOT NULL,
    identity_enc  bytea NOT NULL,              -- placeholder -> original value
    leaks         integer NOT NULL,            -- > 0 blocks every AI call for this row
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, config_hash)
);

CREATE TABLE IF NOT EXISTS extractions (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    redacted_id  uuid NOT NULL REFERENCES redacted_documents ON DELETE CASCADE,
    input_key    text NOT NULL UNIQUE,         -- hash of redacted text + prompt version + model
    data         jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- One candidate for one job. Also the durable work queue.
-- A rate-limited row goes back to 'queued' with a later next_attempt_at.
CREATE TABLE IF NOT EXISTS applications (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    jd_id            uuid NOT NULL REFERENCES job_descriptions ON DELETE CASCADE,
    document_id      uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
    status           text NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'processing', 'completed', 'failed')),
    stage            text NOT NULL DEFAULT 'ingest',
    error            text,
    attempts         integer NOT NULL DEFAULT 0,
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    locked_until     timestamptz,              -- expired lease = the worker died; reclaim it
    lock_token       uuid,                     -- a worker that lost its lease cannot write
    shortlisted_at   timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (jd_id, document_id)
);
CREATE INDEX IF NOT EXISTS applications_queue_idx
    ON applications (next_attempt_at) WHERE status IN ('queued', 'processing');

CREATE TABLE IF NOT EXISTS batches (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    jd_id       uuid NOT NULL REFERENCES job_descriptions ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per uploaded file, including files refused at the door.
CREATE TABLE IF NOT EXISTS batch_items (
    batch_id        uuid NOT NULL REFERENCES batches ON DELETE CASCADE,
    position        integer NOT NULL,
    application_id  uuid REFERENCES applications ON DELETE CASCADE,
    duplicate       boolean NOT NULL DEFAULT false,
    rejected        text,
    PRIMARY KEY (batch_id, position),
    CHECK ((application_id IS NULL) <> (rejected IS NULL))
);

-- Scoring history: a new rubric, prompt or model adds a row, never overwrites one.
CREATE TABLE IF NOT EXISTS scores (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id  uuid NOT NULL REFERENCES applications ON DELETE CASCADE,
    input_key       text NOT NULL,
    rubric_hash     text NOT NULL,
    factors         jsonb NOT NULL,            -- per-factor scores with verified citations
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (application_id, input_key)
);

CREATE TABLE IF NOT EXISTS ai_cache (
    key         text PRIMARY KEY,
    response    jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- One row per outgoing request, including failed ones.
CREATE TABLE IF NOT EXISTS ai_calls (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    application_id  uuid REFERENCES applications ON DELETE SET NULL,
    purpose         text NOT NULL,
    provider        text NOT NULL,
    model           text NOT NULL,
    outcome         text NOT NULL,
    latency_ms      integer NOT NULL,
    input_tokens    integer,
    output_tokens   integer,
    retry_at        timestamptz,               -- set by a 429: no call to this model before then
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ai_calls_recent_idx ON ai_calls (model, created_at);

CREATE TABLE IF NOT EXISTS identity_reveals (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    application_id  uuid NOT NULL REFERENCES applications ON DELETE CASCADE,
    actor           text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
