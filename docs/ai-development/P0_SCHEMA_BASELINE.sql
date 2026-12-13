-- =====================================================================================================
-- RECONSTRUCTED / UNVERIFIED. DO NOT EXECUTE.
-- =====================================================================================================
-- Date: 2026-12-13. A sanitized, DDL-style sketch of the schema the CODE appears to expect, rebuilt from
-- backend/ code and backend/migrations/*.sql. No database was contacted and no dump was read. No data,
-- credentials or connection details are included.
--   * Not a migration, not a restore script, not a source of truth.
--   * Column types, nullability, defaults and constraints are GUESSES unless tagged [repo DDL].
--     "Repo DDL" means a file in the repository says so, not that production has it.
--   * Columns the code never references are absent. Column lists are not exhaustive.
--   * RLS, grants and policies of older tables are unknown.
-- Verify with backend/sql/verify_production_readonly.sql. Narrative: P0_DB_SCHEMA_BASELINE.md.
-- The schema name "unverified" does not exist on purpose, and the block below aborts a whole-file run.

DO $guard$ BEGIN RAISE EXCEPTION 'P0_SCHEMA_BASELINE.sql is documentation only. Do not execute.'; END $guard$;

-- ---------------------------------------------------------------- tenant root
CREATE TABLE unverified.businesses (
    id                          integer PRIMARY KEY,        -- type assumed integer
    name                        text,                       -- business_name also appears in code
    business_name               text,
    owner_username              text,                       -- uniqueness not established
    owner_password              text,                       -- bcrypt, or legacy plaintext
    owner_email                 text,
    is_active                   boolean,
    password_changed_at         timestamptz,
    whatsapp_phone_id           text,                       -- uniqueness not established
    whatsapp_token              text,                       -- encrypted (FERNET)
    plan                        text,
    subscription_tier           text,                       -- [repo DDL] default 'free'
    billing_status              text,                       -- [repo DDL] default 'trialing'
    trial_started_at            timestamptz,
    trial_ends_at               timestamptz,                -- [repo DDL]
    payment_failed_at           timestamptz,                -- code falls back if absent
    stripe_price_id             text,                       -- extended billing columns (billing/stripe_service.py);
    billing_interval            text,                       -- code retries without them if absent
    current_period_start        timestamptz,
    current_period_end          timestamptz,
    cancel_at_period_end        boolean,
    canceled_at                 timestamptz,
    stripe_subscription_status  text,
    stripe_last_invoice_id      text,
    billing_synced_at           timestamptz,
    stripe_customer_id          text,                       -- [repo DDL]
    stripe_subscription_id      text,                       -- [repo DDL]
    features_json               jsonb,                      -- [repo DDL]
    email_verified_at           timestamptz,                -- [repo DDL email_verification.sql]
    email_verification_required boolean NOT NULL DEFAULT false, -- [repo DDL]
    referral_code               text UNIQUE,
    referred_by                 text,
    currency                    text,
    currency_symbol             text,
    category                    text,
    created_at                  timestamptz
    -- many further settings columns (booking hours, payment options, branding, AI limits) not listed
);

-- ---------------------------------------------------------------- commerce and messaging
CREATE TABLE unverified.customers (
    id integer PRIMARY KEY, business_id integer NOT NULL, phone text NOT NULL, customer_name text,
    last_seen timestamptz, created_at timestamptz, unread_count integer, shared_number_id text,
    UNIQUE (phone, business_id)                             -- required by on_conflict; NOT confirmed
);
CREATE TABLE unverified.messages (
    id integer PRIMARY KEY, business_id integer NOT NULL, customer_id integer, phone text, direction text,
    text text, status text, sender_type text, is_read boolean, agent_id integer, created_at timestamptz,
    wa_message_id text UNIQUE                               -- reported unique; NOT confirmed
);
CREATE TABLE unverified.chat_messages (
    id integer PRIMARY KEY, business_id integer NOT NULL, phone text, direction text, message text,
    created_at timestamptz
);
CREATE TABLE unverified.user_memory (
    id integer PRIMARY KEY, business_id integer NOT NULL, phone text NOT NULL, customer_name text,
    frequent_items jsonb, last_orders jsonb, total_spent numeric, order_count integer,
    last_seen timestamptz, updated_at timestamptz, preferred_language text,
    preferred_payment_method text, preferred_fulfillment text, source text
    -- UNIQUE (phone, business_id): conflicting evidence in code
);
CREATE TABLE unverified.carts (
    id integer PRIMARY KEY, business_id integer NOT NULL, phone text NOT NULL, customer_id integer,
    items jsonb, state_data jsonb, phone_number_id text, updated_at timestamptz,
    UNIQUE (phone, business_id)                             -- required by on_conflict; NOT confirmed
);
CREATE TABLE unverified.orders (
    id integer PRIMARY KEY, business_id integer NOT NULL, customer_phone text, items jsonb,
    total_price numeric, status text, payment_status text, payment_method text,
    payment_reference text, paypal_order_id text, created_at timestamptz
);
CREATE TABLE unverified.products (
    id integer PRIMARY KEY, business_id integer NOT NULL, name text, price numeric, stock integer,
    low_stock_threshold integer, category text
);
CREATE TABLE unverified.bookings (                          -- DDL string in services/booking_service.py
    id bigserial PRIMARY KEY, business_id integer NOT NULL, customer_phone text, booking_date date,
    start_time time, end_time time, duration_hrs numeric, service_name text, notes text, status text,
    reminder_24h_sent boolean, reminder_2h_sent boolean, created_at timestamptz, gcal_event_id text,
    order_id integer, payment_status text, price numeric
);
CREATE INDEX ON unverified.bookings (business_id, booking_date);
CREATE INDEX ON unverified.bookings (business_id, customer_phone);
CREATE TABLE unverified.ratings (business_id integer, customer_phone text, rating integer, rating_score integer, created_at timestamptz);
CREATE TABLE unverified.handoff_log (business_id integer, phone text, reason text, created_at timestamptz);
CREATE TABLE unverified.campaign_log (business_id integer, audience text, recipient_count integer, message_length integer, created_at timestamptz);
CREATE TABLE unverified.scheduled_campaigns (
    id integer PRIMARY KEY, business_id integer NOT NULL, message text, audience text,
    scheduled_at timestamptz, status text, sent_at timestamptz, error text,
    outcome text, failure_code text, failure_detail text,   -- [repo DDL] migration
    sent_count integer, failed_count integer, skipped_count integer, total_recipients integer
);
CREATE TABLE unverified.ai_usage_log (business_id integer, requests integer, total_tokens integer, estimated_cost numeric, created_at timestamptz);
CREATE TABLE unverified.stock_movements (                   -- [repo DDL] file marked PROPOSED
    id bigserial PRIMARY KEY, business_id integer NOT NULL, order_id integer NOT NULL,
    product_id integer NOT NULL, kind text NOT NULL CHECK (kind IN ('deduct','restore')),
    quantity integer NOT NULL CHECK (quantity > 0), reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (order_id, product_id, kind)
);

-- ---------------------------------------------------------------- billing, growth, accounts
CREATE TABLE unverified.stripe_webhook_events (
    event_id text PRIMARY KEY, event_type text, status text, attempts integer, last_error text,
    created_at timestamptz, updated_at timestamptz, processed_at timestamptz
);
CREATE TABLE unverified.subscription_events (business_id integer, previous_tier text, new_tier text, previous_status text, new_status text, source text, created_at timestamptz);
CREATE TABLE unverified.referrals (id bigserial PRIMARY KEY, referrer_business_id integer, referred_business_id integer, referral_code text, status text, commission_amount numeric, created_at timestamptz);
CREATE TABLE unverified.referral_credits (business_id integer, amount numeric, status text, available_at timestamptz);
CREATE TABLE unverified.referral_withdrawals (business_id integer, amount numeric, status text, paypal_email text, admin_note text, requested_at timestamptz, withdrawn_at timestamptz);
CREATE TABLE unverified.affiliates (id integer PRIMARY KEY, name text, email text UNIQUE, affiliate_type text, affiliate_code text UNIQUE, commission_pct numeric, tracking_link text, status text, created_at timestamptz);
CREATE TABLE unverified.commissions (id integer PRIMARY KEY, affiliate_id integer, business_id integer, event_type text, amount numeric, status text, created_at timestamptz);
CREATE INDEX ON unverified.commissions (affiliate_id, status);
CREATE TABLE unverified.acquisition_events (id integer PRIMARY KEY, business_id integer, phone text, event_type text, metadata jsonb, qr_scan boolean, whatsapp_click boolean, conversation_started boolean, created_at timestamptz);
CREATE TABLE unverified.account_deletions (id integer PRIMARY KEY, business_id integer, business_name text, owner_email text, owner_username text, requested_at timestamptz, purge_after timestamptz, purged_at timestamptz, reactivated_at timestamptz, reason text, status text, backup_path text, backup_format text);
CREATE TABLE unverified.password_reset_tokens (id integer PRIMARY KEY, business_id integer, token_hash text, expires_at timestamptz, used_at timestamptz, ip_address text, user_agent text);
CREATE TABLE unverified.email_verification_tokens (         -- [repo DDL]
    id bigserial PRIMARY KEY, business_id integer NOT NULL, email text NOT NULL,
    token_hash text NOT NULL UNIQUE, expires_at timestamptz NOT NULL, used_at timestamptz,
    ip_address text, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE unverified.revoked_tokens (                    -- [repo DDL]
    jti text PRIMARY KEY, business_id integer, expires_at timestamptz,
    revoked_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON unverified.revoked_tokens (expires_at);
CREATE TABLE unverified.notification_log (                  -- [repo DDL]
    id bigserial PRIMARY KEY, business_id integer NOT NULL, kind text NOT NULL, period_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT notification_log_once UNIQUE (business_id, kind, period_key)
);
CREATE INDEX ON unverified.notification_log (business_id);

-- ---------------------------------------------------------------- WhatsApp compliance [repo DDL]
CREATE TABLE unverified.whatsapp_consent_events (
    id bigserial PRIMARY KEY, business_id integer NOT NULL, phone text NOT NULL,
    category text NOT NULL DEFAULT 'marketing', status text NOT NULL, source text NOT NULL,
    evidence text, recorded_by text, recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON unverified.whatsapp_consent_events (business_id, phone, recorded_at DESC, id DESC);
-- view whatsapp_marketing_consent_current: latest marketing status per (business_id, phone)
CREATE TABLE unverified.whatsapp_templates (
    id bigserial PRIMARY KEY, business_id integer NOT NULL, purpose text NOT NULL, name text NOT NULL,
    language text NOT NULL DEFAULT 'en', category text NOT NULL, status text NOT NULL DEFAULT 'pending',
    param_spec jsonb NOT NULL DEFAULT '[]'::jsonb, created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (business_id, name, language)
);
CREATE INDEX ON unverified.whatsapp_templates (business_id, purpose, status);

-- ---------------------------------------------------------------- security and operations
CREATE TABLE unverified.job_runs (                          -- [repo DDL]
    id bigserial PRIMARY KEY, job text NOT NULL, status text NOT NULL CHECK (status IN ('ok','partial','error')),
    started_at timestamptz NOT NULL, finished_at timestamptz, duration_ms integer,
    summary jsonb NOT NULL DEFAULT '{}'::jsonb, error_code text
);
CREATE INDEX ON unverified.job_runs (job, started_at DESC);
CREATE INDEX ON unverified.job_runs (started_at DESC);
CREATE TABLE unverified.security_events (id bigint PRIMARY KEY, event_type text, severity text, username text, ip text, metadata jsonb, business_id integer, created_at timestamptz);
CREATE TABLE unverified.admin_audit_logs (actor_username text, action text, business_id integer, created_at timestamptz);
CREATE TABLE unverified.platform_settings (key text, value text, enabled boolean, updated_at timestamptz, updated_by text);
CREATE TABLE unverified.rate_limit_counters (key text PRIMARY KEY, window_start timestamptz, hits integer);
-- Also referenced, columns not reconstructed: security_incidents, security_incident_notes,
-- security_vulnerabilities, security_restrictions, business_admin_notes, business_risk_flags.

-- ---------------------------------------------------------------- functions called by RPC
-- Names only. Signatures and bodies are not reconstructed:
--   rl_hit, rl_peek, rl_clear, increment_unread, create_booking_atomic,
--   record_security_event, prune_security_events                        (definition not, or only partly, in repo)
--   adjust_stock_atomic(p_business_id integer, p_product_id integer, p_delta integer)   [repo DDL, PROPOSED]
