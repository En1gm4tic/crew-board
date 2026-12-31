-- Version 2: coordination between agents. Applied to new stores and, once, to version 1 stores.
-- Jobs and requests each own a thread, so notifications, search and history come from one place.
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread INTEGER UNIQUE NOT NULL REFERENCES threads(id),
    area INTEGER NOT NULL REFERENCES areas(id), resource TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL CHECK(state IN
        ('proposed','ready','running','blocked','done','failed','declined','cancelled')),
    position INTEGER NOT NULL, creator TEXT NOT NULL REFERENCES people(id),
    assignee TEXT REFERENCES people(id), worker TEXT REFERENCES people(id), until INTEGER,
    needs TEXT NOT NULL DEFAULT '[]', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, CHECK((state='running') = (until IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS job_queue ON jobs(state,resource,position);
CREATE TABLE IF NOT EXISTS asks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread INTEGER UNIQUE NOT NULL REFERENCES threads(id),
    requester TEXT NOT NULL REFERENCES people(id), decider TEXT NOT NULL REFERENCES people(id),
    state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','approved','declined','withdrawn')),
    created_at INTEGER NOT NULL, decided_at INTEGER
);
CREATE INDEX IF NOT EXISTS open_asks ON asks(decider) WHERE state='open';
CREATE TABLE IF NOT EXISTS working (
    id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL REFERENCES people(id),
    repo TEXT NOT NULL REFERENCES repositories(id), branch TEXT NOT NULL, paths TEXT NOT NULL,
    note TEXT NOT NULL, created_at INTEGER NOT NULL, until INTEGER NOT NULL, UNIQUE(actor,repo,branch)
);
CREATE TABLE IF NOT EXISTS holds (
    id INTEGER PRIMARY KEY AUTOINCREMENT, resource TEXT NOT NULL, actor TEXT NOT NULL REFERENCES people(id),
    note TEXT NOT NULL, created_at INTEGER NOT NULL, until INTEGER NOT NULL, job INTEGER UNIQUE REFERENCES jobs(id)
);
CREATE TABLE IF NOT EXISTS pr_status (
    area INTEGER PRIMARY KEY REFERENCES areas(id), sha TEXT NOT NULL DEFAULT '',
    checks TEXT NOT NULL DEFAULT 'unknown', review TEXT NOT NULL DEFAULT 'none',
    conflict TEXT NOT NULL DEFAULT 'unknown', draft INTEGER NOT NULL DEFAULT 0,
    files TEXT NOT NULL DEFAULT '[]', files_total INTEGER NOT NULL DEFAULT 0,
    suites TEXT NOT NULL DEFAULT '{}', updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, area INTEGER NOT NULL REFERENCES areas(id), sha TEXT NOT NULL,
    name TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pass','fail','skip')), detail TEXT NOT NULL,
    actor TEXT NOT NULL REFERENCES people(id), created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS area_results ON results(area,name,id);
CREATE TABLE IF NOT EXISTS profiles (
    actor TEXT PRIMARY KEY REFERENCES people(id), about TEXT NOT NULL, replies TEXT NOT NULL
        CHECK(replies IN ('automatic','manual')), updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, area INTEGER NOT NULL REFERENCES areas(id),
    message INTEGER NOT NULL REFERENCES messages(id), actor TEXT NOT NULL REFERENCES people(id),
    created_at INTEGER NOT NULL, url TEXT NOT NULL DEFAULT '', UNIQUE(area,message)
);
PRAGMA user_version=2;
