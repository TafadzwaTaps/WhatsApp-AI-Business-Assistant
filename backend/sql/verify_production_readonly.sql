-- WaziBot: read-only production schema/security verification. For the Supabase SQL Editor.
--
-- WHAT IT DOES: one SELECT returning rows (check_id, area, object, status, detail).
--   status is PASS | FAIL | REVIEW. Output holds only counts and object names: never row values,
--   passwords, hashes, tokens, phone numbers or policy expressions.
-- SAFETY: a single SELECT statement; it creates and changes nothing. Missing tables, columns, roles
--   or functions are reported as rows, not raised as errors. User tables are only counted through
--   query_to_xml(), guarded by a catalog check, so an absent table is never referenced.
-- NOT TESTED: written without a PostgreSQL server available; syntax was checked by reading only.
--   If it errors, nothing has been changed; send the error message (not any data) back for a fix.
-- Run it as the default SQL Editor role (postgres); a restricted role cannot count rows.
--
-- Reading results: filter for FAIL first, then REVIEW.


WITH
api_roles AS (
    SELECT oid AS role_oid, rolname::text AS rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
),
rels AS (
    SELECT c.oid, c.relname::text AS relname, c.relkind, c.relrowsecurity, c.reloptions
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
),
cols AS (
    SELECT r.oid, r.relname, r.relkind, a.attname::text AS attname, a.attnum,
           format_type(a.atttypid, a.atttypmod) AS coltype
      FROM rels r
      JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
),
-- key column lists are written in alphabetical order on purpose (they are compared as sorted arrays)
expected_unique (tbl, keycols, missing_status, why) AS (
    VALUES
      ('customers',             ARRAY['business_id','phone'],               'FAIL',   'code upserts on_conflict phone,business_id'),
      ('carts',                 ARRAY['business_id','phone'],               'FAIL',   'code upserts on_conflict phone,business_id'),
      ('user_memory',           ARRAY['business_id','phone'],               'REVIEW', 'code comments disagree on whether this exists'),
      ('messages',              ARRAY['wa_message_id'],                     'FAIL',   'webhook duplicate delivery protection'),
      ('businesses',            ARRAY['whatsapp_phone_id'],                 'REVIEW', 'webhook routes a number to one tenant'),
      ('businesses',            ARRAY['owner_username'],                    'REVIEW', 'sign-in name; an expression index such as lower() is not matched here'),
      ('stripe_webhook_events', ARRAY['event_id'],                          'FAIL',   'Stripe duplicate delivery claim'),
      ('notification_log',      ARRAY['business_id','kind','period_key'],   'FAIL',   'send-at-most-once ledger'),
      ('whatsapp_templates',    ARRAY['business_id','language','name'],     'FAIL',   'code upserts on this key')
),
unique_state AS (
    SELECT e.tbl, e.keycols, e.missing_status, e.why,
           to_regclass('public.' || e.tbl) AS rel,
           (SELECT count(*) FROM cols c WHERE c.relname = e.tbl AND c.attname = ANY (e.keycols))
               = cardinality(e.keycols) AS has_cols
      FROM expected_unique e
),
unique_index AS (
    SELECT u.tbl, u.keycols,
           bool_or(i.indpred IS NULL)     AS has_full,
           bool_or(i.indpred IS NOT NULL) AS has_partial
      FROM unique_state u
      JOIN pg_index i ON i.indrelid = u.rel AND i.indisunique AND i.indisvalid
     WHERE u.keycols = (SELECT array_agg(a.attname::text ORDER BY a.attname::text)
                          FROM generate_series(0, i.indnkeyatts - 1) AS g(k)
                          JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[g.k])
     GROUP BY u.tbl, u.keycols
),
dup_counts AS (
    SELECT u.tbl, u.keycols, u.rel, u.has_cols,
           CASE WHEN u.rel IS NOT NULL AND u.has_cols THEN
             (xpath('/row/n/text()', query_to_xml(
                format('SELECT count(*) AS n FROM (SELECT 1 FROM public.%I WHERE %s GROUP BY %s HAVING count(*) > 1) d',
                       u.tbl,
                       (SELECT string_agg(format('%I IS NOT NULL AND %I::text <> %L', k, k, ''), ' AND ') FROM unnest(u.keycols) AS k),
                       (SELECT string_agg(format('%I', k), ', ') FROM unnest(u.keycols) AS k)),
                false, true, '')))[1]::text::bigint
           END AS dup_groups
      FROM unique_state u
),
tenant_tables AS (
    SELECT oid, relname, attnum, coltype FROM cols WHERE attname = 'business_id' AND relkind IN ('r', 'p')
),
expected_tables (tbl, missing_status, note) AS (
    VALUES
      ('businesses','FAIL','tenant root'), ('customers','FAIL','core'), ('messages','FAIL','core'),
      ('orders','FAIL','core'), ('products','FAIL','core'), ('carts','FAIL','core'),
      ('user_memory','REVIEW','conversation memory'),
      ('customer_notes','REVIEW','without it internal notes cannot be saved (migration 20261213_03)'), ('chat_messages','REVIEW','legacy chat history'),
      ('bookings','REVIEW','bookings'), ('password_reset_tokens','FAIL','password reset cannot work without it'),
      ('notification_log','REVIEW','without it once-only guards are not atomic'),
      ('job_runs','REVIEW','without it background job history is not recorded'),
      ('revoked_tokens','FAIL','without it logout does not revoke tokens server side'),
      ('whatsapp_consent_events','REVIEW','absent means marketing consent is not enforced'),
      ('whatsapp_templates','REVIEW','absent means templates cannot be sent'),
      ('whatsapp_marketing_consent_current','REVIEW','consent view'),
      ('email_verification_tokens','REVIEW','email verification'),
      ('stripe_webhook_events','FAIL','Stripe idempotency'),
      ('security_events','REVIEW','security logging'),
      ('stock_movements','REVIEW','stock restore migration is marked proposed')
),
expected_functions (fn) AS (
    VALUES ('increment_unread'), ('create_booking_atomic'),
           ('adjust_stock_atomic'), ('record_security_event'), ('prune_security_events')
),
funcs AS (
    SELECT p.oid, p.proname::text AS proname, p.prosecdef, p.proconfig,
           p.proname::text || '(' || pg_get_function_identity_arguments(p.oid) || ')' AS signature,
           (SELECT string_agg(r.rolname, ',' ORDER BY r.rolname) FROM api_roles r
             WHERE has_function_privilege(r.role_oid, p.oid, 'EXECUTE')) AS api_exec
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname = 'public'
),
expected_rl (fn, sig) AS (
    VALUES ('rl_hit',   'public.rl_hit(text,integer)'),
           ('rl_peek',  'public.rl_peek(text,integer)'),
           ('rl_clear', 'public.rl_clear(text)')
),
expected_business_cols (col, missing_status) AS (
    VALUES
      ('id','FAIL'), ('name','FAIL'), ('owner_username','FAIL'), ('owner_password','FAIL'), ('owner_email','FAIL'),
      ('is_active','FAIL'), ('password_changed_at','FAIL'), ('whatsapp_phone_id','FAIL'), ('whatsapp_token','FAIL'),
      ('subscription_tier','FAIL'), ('billing_status','FAIL'), ('trial_started_at','FAIL'), ('trial_ends_at','FAIL'),
      ('payment_failed_at','REVIEW'), ('stripe_customer_id','FAIL'), ('stripe_subscription_id','FAIL'),
      ('features_json','FAIL'), ('current_period_end','REVIEW'), ('cancel_at_period_end','REVIEW'),
      ('billing_interval','REVIEW'), ('stripe_price_id','REVIEW'), ('current_period_start','REVIEW'),
      ('canceled_at','REVIEW'), ('stripe_subscription_status','REVIEW'), ('stripe_last_invoice_id','REVIEW'),
      ('billing_synced_at','REVIEW'), ('email_verified_at','REVIEW'), ('email_verification_required','REVIEW')
),
pw AS (
    SELECT CASE WHEN EXISTS (SELECT 1 FROM cols WHERE relname = 'businesses' AND attname = 'owner_password') THEN
             query_to_xml($q$
               SELECT count(*) AS total,
                      count(*) FILTER (WHERE left(owner_password, 4) IN ('$2a$','$2b$','$2y$') AND length(owner_password) = 60) AS bcrypt,
                      count(*) FILTER (WHERE left(owner_password, 4) IN ('$2a$','$2b$','$2y$') AND length(owner_password) <> 60) AS malformed,
                      count(*) FILTER (WHERE owner_password <> '' AND left(owner_password, 4) NOT IN ('$2a$','$2b$','$2y$')) AS legacy,
                      count(*) FILTER (WHERE owner_password IS NULL OR owner_password = '') AS empty
                 FROM public.businesses
             $q$, false, true, '')
           END AS x
),
pw_counts AS (
    SELECT (xpath('/row/total/text()',     x))[1]::text::bigint AS total,
           (xpath('/row/bcrypt/text()',    x))[1]::text::bigint AS bcrypt,
           (xpath('/row/malformed/text()', x))[1]::text::bigint AS malformed,
           (xpath('/row/legacy/text()',    x))[1]::text::bigint AS legacy,
           (xpath('/row/empty/text()',     x))[1]::text::bigint AS empty
      FROM pw
)

-- 01 row level security on every public table
SELECT '01'::text AS check_id, 'rls'::text AS area, relname::text AS object,
       (CASE WHEN relrowsecurity THEN 'PASS' ELSE 'FAIL' END)::text AS status,
       (CASE WHEN relrowsecurity THEN 'row level security enabled' ELSE 'row level security DISABLED' END)::text AS detail
  FROM rels WHERE relkind IN ('r', 'p')

UNION ALL
-- 02 policies (names and roles only)
SELECT '02', 'policy', p.tablename::text || ' / ' || p.policyname::text,
       CASE
         WHEN p.roles && ARRAY['anon','authenticated','public']::name[]
              AND p.permissive = 'PERMISSIVE' AND (p.qual = 'true' OR p.with_check = 'true') THEN 'FAIL'
         WHEN p.roles && ARRAY['anon','authenticated','public']::name[] THEN 'REVIEW'
         ELSE 'PASS'
       END,
       p.permissive::text || ' ' || p.cmd::text || ' to ' || array_to_string(p.roles, ',')
  FROM pg_policies p WHERE p.schemaname = 'public'

UNION ALL
SELECT '02', 'policy', '(summary)',
       'PASS', 'no policies in public schema (deny-all for non-bypass roles when RLS is on)'
 WHERE NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public')

UNION ALL
-- 03 effective anon / authenticated privileges on tables and views (includes grants via PUBLIC)
SELECT '03', 'grant', g.relname || ' -> ' || g.rolname,
       'FAIL', 'API role holds: ' || g.privs
  FROM (
        SELECT c.relname, r.rolname,
               concat_ws(',',
                 CASE WHEN has_table_privilege(r.role_oid, c.oid, 'SELECT') OR has_any_column_privilege(r.role_oid, c.oid, 'SELECT') THEN 'SELECT' END,
                 CASE WHEN has_table_privilege(r.role_oid, c.oid, 'INSERT') OR has_any_column_privilege(r.role_oid, c.oid, 'INSERT') THEN 'INSERT' END,
                 CASE WHEN has_table_privilege(r.role_oid, c.oid, 'UPDATE') OR has_any_column_privilege(r.role_oid, c.oid, 'UPDATE') THEN 'UPDATE' END,
                 CASE WHEN has_table_privilege(r.role_oid, c.oid, 'DELETE') THEN 'DELETE' END,
                 CASE WHEN has_table_privilege(r.role_oid, c.oid, 'TRUNCATE') THEN 'TRUNCATE' END) AS privs
          FROM rels c CROSS JOIN api_roles r
       ) g
 WHERE g.privs <> ''

UNION ALL
SELECT '03', 'grant', '(summary)',
       CASE WHEN (SELECT count(*) FROM api_roles) < 2 THEN 'REVIEW'
            WHEN EXISTS (SELECT 1 FROM rels c CROSS JOIN api_roles r
                          WHERE has_table_privilege(r.role_oid, c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')
                             OR has_any_column_privilege(r.role_oid, c.oid, 'SELECT, INSERT, UPDATE')) THEN 'FAIL'
            ELSE 'PASS' END,
       'API roles found: ' || (SELECT count(*) FROM api_roles)::text || ' of 2; see other 03 rows for any grant'

UNION ALL
-- 04 unique constraints / indexes the code depends on
SELECT '04', 'unique', u.tbl || ' (' || array_to_string(u.keycols, ',') || ')',
       CASE WHEN u.rel IS NULL OR NOT u.has_cols THEN 'REVIEW'
            WHEN i.has_full THEN 'PASS'
            WHEN i.has_partial THEN 'REVIEW'
            ELSE u.missing_status END,
       CASE WHEN u.rel IS NULL THEN 'table missing'
            WHEN NOT u.has_cols THEN 'expected column(s) missing'
            WHEN i.has_full THEN 'unique index present'
            WHEN i.has_partial THEN 'only a partial unique index (on_conflict may not use it); ' || u.why
            ELSE 'NO unique index; ' || u.why END
  FROM unique_state u
  LEFT JOIN unique_index i ON i.tbl = u.tbl AND i.keycols = u.keycols

UNION ALL
-- 05 duplicate key groups (count only; NULL and empty keys ignored)
SELECT '05', 'duplicates', d.tbl || ' (' || array_to_string(d.keycols, ',') || ')',
       CASE WHEN d.dup_groups IS NULL THEN 'REVIEW' WHEN d.dup_groups = 0 THEN 'PASS' ELSE 'FAIL' END,
       CASE WHEN d.dup_groups IS NULL THEN 'not counted: table or column missing'
            ELSE 'duplicate key groups: ' || d.dup_groups::text END
  FROM dup_counts d

UNION ALL
-- 06 foreign key from each tenant table to businesses
SELECT '06', 'foreign_key', t.relname,
       CASE WHEN f.rules IS NULL THEN 'REVIEW' ELSE 'PASS' END,
       CASE WHEN f.rules IS NULL THEN 'no foreign key to businesses'
            ELSE 'FK to businesses, on delete: ' || f.rules END
  FROM tenant_tables t
  LEFT JOIN LATERAL (
        SELECT string_agg(CASE k.confdeltype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
                                             WHEN 'n' THEN 'SET NULL' ELSE 'SET DEFAULT' END, ',') AS rules
          FROM pg_constraint k
         WHERE k.contype = 'f' AND k.conrelid = t.oid AND k.confrelid = to_regclass('public.businesses')
       ) f ON true

UNION ALL
-- 07 an index that starts with business_id on each tenant table
SELECT '07', 'tenant_index', t.relname,
       CASE WHEN x.names IS NULL THEN 'REVIEW' ELSE 'PASS' END,
       CASE WHEN x.names IS NULL THEN 'no index leads with business_id' ELSE 'indexes: ' || x.names END
  FROM tenant_tables t
  LEFT JOIN LATERAL (
        SELECT string_agg(ic.relname::text, ', ' ORDER BY ic.relname::text) AS names
          FROM pg_index i JOIN pg_class ic ON ic.oid = i.indexrelid
         WHERE i.indrelid = t.oid AND i.indisvalid AND i.indkey[0] = t.attnum
       ) x ON true

UNION ALL
-- 08 tables / views the code expects
SELECT '08', 'table', e.tbl,
       CASE WHEN to_regclass('public.' || e.tbl) IS NULL THEN e.missing_status ELSE 'PASS' END,
       CASE WHEN to_regclass('public.' || e.tbl) IS NULL THEN 'MISSING: ' || e.note ELSE 'present: ' || e.note END
  FROM expected_tables e

UNION ALL
-- 09 SECURITY DEFINER functions and who can execute them
SELECT '09', 'definer_function', f.signature,
       CASE WHEN f.proname IN ('rl_hit','rl_peek','rl_clear') THEN 'REVIEW'
            WHEN f.api_exec IS NOT NULL THEN 'FAIL'
            WHEN coalesce(array_to_string(f.proconfig, ','), '') NOT LIKE '%search_path=%' THEN 'REVIEW'
            ELSE 'PASS' END,
       'executable by API roles: ' || coalesce(f.api_exec, 'none') || '; search_path pinned: '
         || CASE WHEN coalesce(array_to_string(f.proconfig, ','), '') LIKE '%search_path=%' THEN 'yes' ELSE 'no' END
  FROM funcs f WHERE f.prosecdef

UNION ALL
SELECT '09', 'definer_function', '(summary)', 'PASS', 'no SECURITY DEFINER functions in public'
 WHERE NOT EXISTS (SELECT 1 FROM funcs WHERE prosecdef)

UNION ALL
-- 10 functions the code calls by RPC (rl_* are in check 13)
SELECT '10', 'rpc', coalesce(f.signature, e.fn),
       CASE WHEN f.oid IS NULL THEN 'REVIEW' WHEN f.api_exec IS NOT NULL THEN 'FAIL' ELSE 'PASS' END,
       CASE WHEN f.oid IS NULL THEN 'function missing'
            ELSE 'present; executable by API roles: ' || coalesce(f.api_exec, 'none') END
  FROM expected_functions e
  LEFT JOIN funcs f ON f.proname = e.fn

UNION ALL
-- 11 columns on businesses that the code uses
SELECT '11', 'column', 'businesses.' || e.col,
       CASE WHEN c.attname IS NULL THEN e.missing_status ELSE 'PASS' END,
       CASE WHEN c.attname IS NULL THEN 'MISSING' ELSE 'present, type ' || c.coltype END
  FROM expected_business_cols e
  LEFT JOIN cols c ON c.relname = 'businesses' AND c.attname = e.col

UNION ALL
-- 11b tenant key types (repo migrations assume integer)
SELECT '11', 'key_type', t.relname || '.business_id',
       CASE WHEN t.coltype = 'integer' THEN 'PASS' ELSE 'REVIEW' END,
       'type ' || t.coltype
  FROM tenant_tables t

UNION ALL
-- 12 password storage, counts only
SELECT '12', 'password', v.object,
       CASE WHEN p.total IS NULL THEN 'REVIEW' WHEN v.n = 0 OR v.ok_if_nonzero THEN 'PASS' ELSE v.bad END,
       CASE WHEN p.total IS NULL THEN 'not counted: businesses.owner_password missing'
            ELSE 'rows: ' || v.n::text END
  FROM pw_counts p
 CROSS JOIN LATERAL (
        VALUES ('total businesses',                        p.total,     true,  'REVIEW'),
               ('valid bcrypt',                            p.bcrypt,    true,  'REVIEW'),
               ('legacy non-bcrypt (non-empty)',           p.legacy,    false, 'FAIL'),
               ('bcrypt prefix but length is not 60',      p.malformed, false, 'REVIEW'),
               ('empty or null (cannot sign in)',          p.empty,     false, 'REVIEW')
       ) AS v(object, n, ok_if_nonzero, bad)

UNION ALL
-- 13 shared rate limiting. It may already have been applied by an earlier script, so presence is REVIEW, not FAIL.
--    Do not apply migrations/20261213_02_rate_limit_shared.sql until these rows have been read.
SELECT '13', 'rate_limit', 'public.rate_limit_counters', 'REVIEW',
       CASE WHEN to_regclass('public.rate_limit_counters') IS NULL THEN 'table absent'
            ELSE 'table present; API roles with a table privilege: ' || coalesce(
                   (SELECT string_agg(r.rolname, ',' ORDER BY r.rolname) FROM api_roles r
                     WHERE has_table_privilege(r.role_oid, to_regclass('public.rate_limit_counters')::oid,
                                               'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')), 'none') END

UNION ALL
-- 13 expected signatures
SELECT '13', 'rate_limit', e.sig, 'REVIEW',
       CASE WHEN to_regprocedure(e.sig) IS NULL THEN 'this signature is absent'
            ELSE 'this signature is present' END
  FROM expected_rl e

UNION ALL
-- 13 every overload that actually exists, with who can EXECUTE it
SELECT '13', 'rate_limit', 'public.' || f.signature, 'REVIEW',
       'returns ' || pg_get_function_result(f.oid)
         || '; security ' || CASE WHEN f.prosecdef THEN 'DEFINER' ELSE 'INVOKER' END
         || '; EXECUTE for API roles: ' || coalesce(f.api_exec, 'none')
         || '; EXECUTE for service_role: ' || coalesce(
              (SELECT CASE WHEN has_function_privilege(r.oid, f.oid, 'EXECUTE') THEN 'yes' ELSE 'no' END
                 FROM pg_roles r WHERE r.rolname = 'service_role'), 'role missing')
  FROM funcs f
  JOIN expected_rl e ON e.fn = f.proname

ORDER BY 1, 3;
