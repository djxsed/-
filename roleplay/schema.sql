-- 봇은 같은 DB, 같은 guild / uid 조합에 계속 연결한다. 데이터 삭제·잔액 초기화는 하지 않는다.
CREATE SCHEMA IF NOT EXISTS academy_private;
REVOKE ALL ON SCHEMA academy_private FROM PUBLIC;
SET LOCAL search_path TO academy_private, pg_catalog;

-- 종전 public.rp_*를 사용한 설치도 원본을 유지한 채 한 트랜잭션 안에서 이전한다.
DO $migration$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['rp_wallet','rp_orders','rp_turns','rp_ledger']
    LOOP
        IF to_regclass('public.' || t) IS NOT NULL THEN
            IF to_regclass('academy_private.' || t) IS NOT NULL THEN
                RAISE EXCEPTION 'Two wallet schemas present, reconcile before starting';
            END IF;
            EXECUTE format('ALTER TABLE public.%I SET SCHEMA academy_private', t);
        END IF;
    END LOOP;
END $migration$;

-- 1행은 단일 디스코드 서버에 속한다. 금전 기록과 대화 데이터는 분리한다.
-- 일부 테이블만 누락된 DB에서는 새 장부를 자동 생성하지 않는다.
DO $check$
DECLARE n integer;
BEGIN
    SELECT count(*) INTO n FROM pg_class WHERE relnamespace='academy_private'::regnamespace
      AND relkind='r' AND relname IN ('rp_wallet','rp_ledger','rp_orders','rp_turns');
    IF n BETWEEN 1 AND 3 OR (n=0 AND to_regclass('academy_private.rp_installation') IS NOT NULL) THEN
        RAISE EXCEPTION 'Incomplete wallet schema. Check backups.';
    END IF;
END $check$;
CREATE TABLE IF NOT EXISTS rp_installation (
    guild bigint PRIMARY KEY, lock_id text NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS rp_wallet (
    guild bigint NOT NULL, uid bigint NOT NULL,
    balance bigint NOT NULL DEFAULT 0, held bigint NOT NULL DEFAULT 0 CHECK (held>=0),
    PRIMARY KEY(guild,uid)
);
CREATE TABLE IF NOT EXISTS rp_orders (
    oid text PRIMARY KEY, guild bigint NOT NULL, uid bigint NOT NULL,
    channel text NOT NULL CHECK (channel IN ('bank','test','live')),
    won integer NOT NULL CHECK (won BETWEEN 1000 AND 50000),
    memo text UNIQUE NOT NULL, customer text NOT NULL,
    payment_ref text UNIQUE, approved_by bigint,
    status text NOT NULL DEFAULT 'pending',
    credited integer NOT NULL DEFAULT 0 CHECK(credited BETWEEN 0 AND won),
    created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rp_by_payer ON rp_orders (guild,uid,created DESC);
CREATE TABLE IF NOT EXISTS rp_turns (
    guild bigint NOT NULL, uid bigint NOT NULL, message bigint NOT NULL,
    reserved bigint NOT NULL CHECK(reserved>0), model text NOT NULL, fx integer NOT NULL,
    status text NOT NULL DEFAULT 'held', created timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(guild,message)
);
CREATE INDEX IF NOT EXISTS rp_pending ON rp_turns (guild,uid,created) WHERE status='held';
CREATE TABLE IF NOT EXISTS rp_ledger (
    guild bigint NOT NULL, uid bigint NOT NULL, event text NOT NULL, kind text NOT NULL,
    delta bigint NOT NULL, api_cost bigint NOT NULL DEFAULT 0,
    support bigint NOT NULL DEFAULT 0, data jsonb NOT NULL DEFAULT '{}',
    created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(guild,event)
);
CREATE INDEX IF NOT EXISTS rp_history ON rp_ledger (guild,uid,created DESC);

-- R17. 종전 로그인 시각은 남기고, 이후에는 서버 지시와 자체 대기를 구별한다.
CREATE TABLE IF NOT EXISTS discord_login_retry (
    guild bigint PRIMARY KEY, retry_at timestamptz NOT NULL, failures integer NOT NULL);
ALTER TABLE discord_login_retry ADD COLUMN IF NOT EXISTS basis text;
ALTER TABLE discord_login_retry ADD COLUMN IF NOT EXISTS observed_at timestamptz;
ALTER TABLE discord_login_retry ADD COLUMN IF NOT EXISTS seconds double precision;
ALTER TABLE discord_login_retry ADD COLUMN IF NOT EXISTS claimant text;
ALTER TABLE discord_login_retry ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON discord_login_retry FROM PUBLIC;

-- Data API를 통해 원장에 접근할 수 없도록 한다. 봇은 소유자 DB 연결로만 읽고 쓴다.
ALTER TABLE rp_installation ENABLE ROW LEVEL SECURITY;
ALTER TABLE rp_wallet ENABLE ROW LEVEL SECURITY;
ALTER TABLE rp_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE rp_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE rp_turns ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON rp_installation, rp_wallet, rp_orders, rp_ledger, rp_turns FROM PUBLIC;
DO $grants$
DECLARE role_name text;
BEGIN
    FOR role_name IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')
    LOOP
        EXECUTE format('REVOKE ALL ON SCHEMA academy_private FROM %I', role_name);
        EXECUTE format('REVOKE ALL ON rp_installation, rp_wallet, rp_orders, rp_ledger, rp_turns, discord_login_retry FROM %I', role_name);
    END LOOP;
END $grants$;
