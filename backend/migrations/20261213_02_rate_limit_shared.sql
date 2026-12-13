-- =====================================================================================
-- MIGRATION: 20261213_02_rate_limit_shared.sql
--
-- DO NOT APPLY UNTIL THE LIVE DATABASE HAS BEEN CHECKED (docs/ai-development/P0_RATE_LIMIT_SHARED.md).
-- An earlier version of this SQL (backend/sql/rate_limit_shared.sql, commit 506cbaa, deleted in
-- 83236dc) may already have been run: a schema dump shows public.rate_limit_counters. Whether
-- rl_hit / rl_peek / rl_clear exist live is UNKNOWN. This file is not a statement that they are
-- missing.
--
-- PURPOSE: version-controlled definition of the shared rate-limit / lockout counters that
--   backend/services/security.py calls when RATE_LIMIT_BACKEND=supabase.
-- AFFECTED TABLES / FUNCTIONS: public.rate_limit_counters (created if absent), its window_start
--   index, public.rl_hit(text,integer), public.rl_peek(text,integer), public.rl_clear(text).
-- TENANT ISOLATION: platform-wide operational counters, no business_id column; the app puts the
--   business id / account / IP inside the key. RLS on with no policies; table and functions are
--   revoked from PUBLIC, anon, authenticated and granted to service_role only.
-- CONSTRAINTS / INDEXES: primary key (key) for the atomic upsert; index on window_start for
--   cleanup (brief write lock while it builds; the table is small).
-- EXISTING DATA IMPACT: none when applied. At run time rl_hit occasionally deletes counters
--   whose window started more than 8 days ago (longest accepted window is 7 days).
-- BACKWARD COMPATIBILITY: same function names, parameter names and return types as the 506cbaa
--   version. The application works before and after (it falls back to in-memory counters).
-- DEPLOYMENT ORDER: apply first, verify, then set RATE_LIMIT_BACKEND=supabase.
-- ROLLBACK / FORWARD RECOVERY: unset RATE_LIMIT_BACKEND (no SQL needed). Full removal is at the
--   foot of this file and loses only the current counters.
-- TESTS: backend/tests/test_p0_ratelimit_shared.py (mocked RPC; Postgres test runs only when
--   TEST_DATABASE_URL is set).
-- STATUS: PROPOSED (this file has not been applied or run against any database).
-- =====================================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.rate_limit_counters (
    key          text        PRIMARY KEY,
    window_start timestamptz NOT NULL DEFAULT now(),
    hits         integer     NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS rate_limit_counters_window_idx
    ON public.rate_limit_counters (window_start);

ALTER TABLE public.rate_limit_counters ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.rate_limit_counters FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.rate_limit_counters TO service_role;

-- Count one hit and return the count in the current fixed window. The single
-- INSERT ... ON CONFLICT DO UPDATE takes a row lock, so concurrent calls cannot lose hits.
CREATE OR REPLACE FUNCTION public.rl_hit(p_key text, p_window integer) RETURNS integer
LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
    v integer;
    w interval := make_interval(secs => LEAST(GREATEST(COALESCE(p_window, 60), 1), 604800));
BEGIN
    IF p_key IS NULL OR length(p_key) > 200 THEN
        RAISE EXCEPTION 'rl_hit: invalid key';
    END IF;

    -- Opportunistic, bounded cleanup (about 1 call in 200). SKIP LOCKED: never waits.
    IF random() < 0.005 THEN
        DELETE FROM public.rate_limit_counters
         WHERE key IN (SELECT c.key FROM public.rate_limit_counters AS c
                        WHERE c.window_start < now() - interval '8 days'
                        LIMIT 500 FOR UPDATE SKIP LOCKED);
    END IF;

    INSERT INTO public.rate_limit_counters AS r (key, window_start, hits)
    VALUES (p_key, now(), 1)
    ON CONFLICT (key) DO UPDATE SET
        hits         = CASE WHEN r.window_start < now() - w THEN 1
                            ELSE LEAST(r.hits, 2147483646) + 1 END,
        window_start = CASE WHEN r.window_start < now() - w THEN now()
                            ELSE r.window_start END
    RETURNING r.hits INTO v;
    RETURN v;
END $$;

CREATE OR REPLACE FUNCTION public.rl_peek(p_key text, p_window integer) RETURNS integer
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = '' AS $$
    SELECT COALESCE((SELECT c.hits FROM public.rate_limit_counters AS c
                      WHERE c.key = p_key
                        AND c.window_start >= now()
                            - make_interval(secs => LEAST(GREATEST(COALESCE(p_window, 60), 1), 604800))), 0)
$$;

CREATE OR REPLACE FUNCTION public.rl_clear(p_key text) RETURNS void
LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
    DELETE FROM public.rate_limit_counters WHERE key = p_key
$$;

-- PostgreSQL grants EXECUTE to PUBLIC by default.
REVOKE ALL ON FUNCTION public.rl_hit(text, integer)  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.rl_peek(text, integer) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.rl_clear(text)         FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rl_hit(text, integer)  TO service_role;
GRANT EXECUTE ON FUNCTION public.rl_peek(text, integer) TO service_role;
GRANT EXECUTE ON FUNCTION public.rl_clear(text)         TO service_role;

COMMIT;

NOTIFY pgrst, 'reload schema';

-- ROLLBACK (only after unsetting RATE_LIMIT_BACKEND):
--   DROP FUNCTION IF EXISTS public.rl_hit(text, integer);
--   DROP FUNCTION IF EXISTS public.rl_peek(text, integer);
--   DROP FUNCTION IF EXISTS public.rl_clear(text);
--   DROP TABLE IF EXISTS public.rate_limit_counters;
