CREATE TABLE members (
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    member_key TEXT NOT NULL,
    display_name TEXT NOT NULL,
    platform_member_id TEXT,
    subscribed INTEGER NOT NULL CHECK (subscribed IN (0, 1)),
    PRIMARY KEY (source, community, member_key),
    UNIQUE (source, community, platform_member_id)
);

CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('post', 'comment', 'reply')),
    platform_event_id TEXT,
    observation_key TEXT,
    member_key TEXT NOT NULL,
    published_at_utc TEXT,
    observed_date TEXT,
    observed_offset_minutes INTEGER,
    date_precision TEXT NOT NULL CHECK (date_precision IN ('instant', 'day', 'unknown')),
    earliest_utc TEXT,
    latest_exclusive_utc TEXT,
    first_seen_at TEXT NOT NULL,
    body_text TEXT,
    body_status TEXT NOT NULL CHECK (body_status IN ('complete', 'truncated', 'empty', 'unknown')),
    visibility TEXT NOT NULL CHECK (visibility IN
        ('visible', 'unknown', 'login_required', 'restricted', 'missing', 'network_error')),
    official_url TEXT,
    root_post_ref TEXT,
    parent_comment_ref TEXT,
    CHECK (platform_event_id IS NOT NULL OR observation_key IS NOT NULL),
    CHECK (kind <> 'post' OR root_post_ref IS NULL),
    CHECK (kind = 'reply' OR parent_comment_ref IS NULL),
    FOREIGN KEY (source, community, member_key) REFERENCES members (source, community, member_key)
);

CREATE UNIQUE INDEX events_platform_identity
    ON events (source, community, kind, platform_event_id) WHERE platform_event_id IS NOT NULL;
CREATE UNIQUE INDEX events_observation_identity
    ON events (source, community, observation_key) WHERE observation_key IS NOT NULL;
CREATE INDEX events_member_type_date
    ON events (source, community, member_key, kind, earliest_utc);
CREATE INDEX events_date ON events (earliest_utc);

CREATE TABLE context (
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('post', 'comment')),
    platform_event_id TEXT NOT NULL,
    root_post_ref TEXT,
    body_text TEXT,
    body_status TEXT NOT NULL CHECK (body_status IN ('complete', 'truncated', 'empty', 'unknown')),
    visibility TEXT NOT NULL CHECK (visibility IN
        ('visible', 'unknown', 'login_required', 'restricted', 'missing', 'network_error')),
    official_url TEXT,
    CHECK (kind <> 'post' OR root_post_ref IS NULL),
    PRIMARY KEY (source, community, kind, platform_event_id)
);

CREATE TABLE media_links (
    event_id INTEGER NOT NULL REFERENCES events (id) ON DELETE CASCADE,
    kind TEXT CHECK (kind IN ('photo', 'video')),
    page_url TEXT NOT NULL,
    quantity INTEGER CHECK (quantity > 0),
    quantity_conflict INTEGER NOT NULL CHECK (quantity_conflict IN (0, 1)),
    position INTEGER NOT NULL CHECK (position >= 0),
    CHECK (quantity_conflict = 0 OR quantity IS NULL)
);
CREATE UNIQUE INDEX media_link_identity ON media_links (event_id, coalesce(kind, ''), page_url);

CREATE TABLE sync_state (
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    member_key TEXT NOT NULL,
    last_success_utc TEXT,
    cursor TEXT,
    checked_through_utc TEXT,
    backfill_status TEXT NOT NULL CHECK (backfill_status IN ('unknown', 'partial', 'complete')),
    gap TEXT,
    last_error TEXT,
    PRIMARY KEY (source, community, member_key),
    FOREIGN KEY (source, community, member_key) REFERENCES members (source, community, member_key)
);
