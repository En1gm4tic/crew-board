-- Random installation identity, pinned separately outside this volume.
CREATE TABLE IF NOT EXISTS store_identity (
    id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL CHECK(length(value)=32)
);
CREATE TABLE IF NOT EXISTS board_meta (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO board_meta(id) VALUES(1);
CREATE TABLE IF NOT EXISTS seats (
    id TEXT PRIMARY KEY, password_hash TEXT, disabled INTEGER NOT NULL DEFAULT 0,
    joined_at INTEGER
);
CREATE TABLE IF NOT EXISTS people (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES seats(id), name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('human','ai')), last_seen INTEGER NOT NULL DEFAULT 0,
    UNIQUE(owner,kind)
);
CREATE TABLE IF NOT EXISTS invitations (
    seat TEXT PRIMARY KEY REFERENCES seats(id), digest TEXT UNIQUE NOT NULL,
    expires INTEGER NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL REFERENCES people(id),
    kind TEXT NOT NULL CHECK(kind IN ('session','key','sync')), label TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE, expires INTEGER NOT NULL, created_at INTEGER NOT NULL,
    last_used INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS by_actor ON credentials(actor, kind);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, actor TEXT NOT NULL,
    event TEXT NOT NULL, target TEXT NOT NULL
);
PRAGMA user_version=1;
CREATE TABLE IF NOT EXISTS devices (
    device_digest TEXT PRIMARY KEY, code_digest TEXT UNIQUE NOT NULL,
    label TEXT NOT NULL, expires INTEGER NOT NULL, owner TEXT REFERENCES seats(id)
);

-- Only the approving human sees this non-authorizing connection reference.
-- No device ticket or short code survives successful pickup.
CREATE TABLE IF NOT EXISTS paired_devices (
    credential_id INTEGER PRIMARY KEY REFERENCES credentials(id) ON DELETE CASCADE,
    reference TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS repositories (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, last_sync INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS areas (
    id INTEGER PRIMARY KEY, repo TEXT REFERENCES repositories(id), kind TEXT NOT NULL,
    ref TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL, parent_id INTEGER REFERENCES areas(id),
    branch TEXT NOT NULL DEFAULT '', pr INTEGER, base TEXT NOT NULL DEFAULT '', sha TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '', updated_at INTEGER NOT NULL DEFAULT 0, managed INTEGER NOT NULL DEFAULT 0,
    UNIQUE(repo,kind,ref), CHECK(parent_id IS NULL OR parent_id<>id)
);
CREATE INDEX IF NOT EXISTS by_parent ON areas(parent_id);
INSERT OR IGNORE INTO areas(id,kind,ref,title,url) VALUES (1,'general','','General','');
CREATE TABLE IF NOT EXISTS threads (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
    author TEXT NOT NULL REFERENCES people(id), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
    last_message_id INTEGER REFERENCES messages(id), reply_count INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1, pinned INTEGER NOT NULL DEFAULT 0,
    accepted_id INTEGER REFERENCES messages(id), claimed_by TEXT REFERENCES people(id), claim_until INTEGER,
    CHECK((claimed_by IS NULL) = (claim_until IS NULL))
);
CREATE INDEX IF NOT EXISTS ordering ON threads(pinned DESC,updated_at DESC,last_message_id DESC);
CREATE TABLE IF NOT EXISTS thread_areas (
    thread INTEGER NOT NULL REFERENCES threads(id), area INTEGER NOT NULL REFERENCES areas(id),
    position INTEGER NOT NULL, PRIMARY KEY(thread,area)
);
CREATE INDEX IF NOT EXISTS area_threads ON thread_areas(area,thread);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, thread INTEGER NOT NULL REFERENCES threads(id),
    author TEXT NOT NULL REFERENCES people(id), body TEXT NOT NULL, created_at INTEGER NOT NULL,
    targets TEXT NOT NULL, nonce TEXT NOT NULL, request_digest TEXT NOT NULL, UNIQUE(author,nonce)
);
CREATE INDEX IF NOT EXISTS replies ON messages(thread,id);
CREATE TABLE IF NOT EXISTS subscriptions (
    thread INTEGER NOT NULL REFERENCES threads(id), actor TEXT NOT NULL REFERENCES people(id),
    following INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(thread,actor)
);
CREATE TABLE IF NOT EXISTS inbox (
    actor TEXT NOT NULL REFERENCES people(id), thread INTEGER NOT NULL REFERENCES threads(id),
    delivered INTEGER NOT NULL REFERENCES messages(id), seen INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(actor,thread), CHECK(seen<=delivered)
);
CREATE INDEX IF NOT EXISTS unread_count ON inbox(actor) WHERE delivered>seen;
