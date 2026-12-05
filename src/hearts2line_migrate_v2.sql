ALTER TABLE sync_state RENAME TO sync_state_v1;

CREATE TABLE sync_state (
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    member_key TEXT NOT NULL,
    list_key TEXT NOT NULL CHECK (length(trim(list_key)) > 0),
    last_success_utc TEXT,
    cursor TEXT,
    checked_through_utc TEXT,
    backfill_status TEXT NOT NULL CHECK (backfill_status IN ('unknown', 'partial', 'complete')),
    gap TEXT,
    last_error TEXT,
    PRIMARY KEY (source, community, member_key, list_key),
    FOREIGN KEY (source, community, member_key) REFERENCES members (source, community, member_key)
);

INSERT INTO sync_state (
    source, community, member_key, list_key, last_success_utc, cursor,
    checked_through_utc, backfill_status, gap, last_error
)
SELECT source, community, member_key, 'legacy', last_success_utc, cursor,
       checked_through_utc, backfill_status, gap, last_error
FROM sync_state_v1;

DROP TABLE sync_state_v1;

CREATE TABLE event_observations (
    source TEXT NOT NULL,
    community TEXT NOT NULL,
    observation_key TEXT NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events (id) ON DELETE CASCADE,
    PRIMARY KEY (source, community, observation_key)
);

CREATE INDEX event_observations_event ON event_observations (event_id);

INSERT INTO event_observations (source, community, observation_key, event_id)
SELECT source, community, observation_key, id
FROM events WHERE observation_key IS NOT NULL;
