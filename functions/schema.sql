-- Cloudflare D1 schema for CivicPulse per-jurisdiction email alerts
-- Apply once via Cloudflare Dashboard -> Storage & Databases -> D1 -> Console
-- or via Wrangler: wrangler d1 execute civicpulse-subscribers --remote --file=functions/schema.sql

CREATE TABLE IF NOT EXISTS subscribers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    jurisdictions_json TEXT NOT NULL DEFAULT '[]',
    frequency TEXT NOT NULL DEFAULT 'weekly',
    unsubscribe_token TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_subscribers_active ON subscribers(active);
CREATE INDEX IF NOT EXISTS idx_subscribers_token ON subscribers(unsubscribe_token);
