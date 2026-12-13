-- ============================================================
-- RepoMind – PostgreSQL Initialization Script
-- Runs once on first container creation.
-- Do NOT use for schema migrations — use Alembic for that.
-- ============================================================

-- Ensure the database uses UTF-8
-- (Already set via POSTGRES_INITDB_ARGS, this is a safety check)

-- Create extensions we will need
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";   -- UUID generation
CREATE EXTENSION IF NOT EXISTS "pg_trgm";     -- Trigram index for text search

-- Log initialization
DO $$
BEGIN
    RAISE NOTICE 'RepoMind database initialized successfully.';
    RAISE NOTICE 'Extensions: uuid-ossp, pg_trgm';
    RAISE NOTICE 'Schema will be created by Alembic migrations.';
END $$;
