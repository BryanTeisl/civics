CREATE TABLE IF NOT EXISTS intake_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_type TEXT NOT NULL CHECK (request_type IN ('jurisdiction_request', 'data_fix')),
    jurisdiction_id TEXT NOT NULL,
    jurisdiction_name TEXT DEFAULT '',
    component TEXT DEFAULT 'general',
    details TEXT DEFAULT '',
    reporter_email TEXT DEFAULT '',
    ip_hash TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'queued', 'resolved', 'dismissed')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_intake_status_created ON intake_requests(status, created_at);
CREATE INDEX IF NOT EXISTS idx_intake_jur ON intake_requests(jurisdiction_id);
CREATE INDEX IF NOT EXISTS idx_intake_ip_created ON intake_requests(ip_hash, created_at);
