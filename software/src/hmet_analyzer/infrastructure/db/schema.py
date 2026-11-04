"""Database Schema definitions for SQLite local workspace database."""

from __future__ import annotations


CURRENT_SCHEMA_VERSION = 1

CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS step_status (
    project_id TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    step_name TEXT NOT NULL,
    state TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY (project_id, recording_id, step_name)
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


