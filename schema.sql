-- archive.install()의 트랜잭션 및 advisory lock 안에서 한 번에 설치된다.
CREATE TABLE IF NOT EXISTS academy_events.drafts
  (LIKE academy_events.runs INCLUDING CONSTRAINTS INCLUDING INDEXES);
ALTER TABLE academy_events.drafts ALTER COLUMN lease SET DEFAULT 0;
CREATE OR REPLACE VIEW academy_events.work_items AS
  SELECT * FROM academy_events.runs UNION ALL SELECT * FROM academy_events.drafts;
WITH moved AS (
  DELETE FROM academy_events.runs r
    WHERE r.guild=current_setting('academy.install_guild')::bigint AND r.state IN ('draft','rejected') AND r.lease=0
    AND coalesce(r.body->'rooms','[]')='[]'
    AND NOT EXISTS (SELECT FROM academy_events.episodes p WHERE p.guild=r.guild AND p.eid=r.eid)
    AND NOT EXISTS (SELECT FROM academy_events.thread_claims t WHERE t.guild=r.guild AND t.eid=r.eid)
    RETURNING *
) INSERT INTO academy_events.drafts SELECT * FROM moved;
CREATE TABLE IF NOT EXISTS academy_events.ops (
    guild bigint PRIMARY KEY, config jsonb NOT NULL DEFAULT '{}', bump_due bigint NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS academy_events.jobs (
    guild bigint NOT NULL, id bigserial NOT NULL, kind text NOT NULL,
    requester bigint NOT NULL, actor bigint, state text NOT NULL DEFAULT 'pending',
    rev int NOT NULL DEFAULT 1, body jsonb NOT NULL, message bigint, origin text,
    updated timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(guild,id), UNIQUE(guild,origin)
);
CREATE INDEX IF NOT EXISTS ops_job_state ON academy_events.jobs(guild,state,updated DESC);
CREATE TABLE IF NOT EXISTS academy_events.audit (
    guild bigint NOT NULL, actor bigint NOT NULL, job bigint, action text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}', created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS academy_events.tickets (
    guild bigint NOT NULL, channel bigint NOT NULL, paused boolean NOT NULL DEFAULT false,
    seen bigint NOT NULL DEFAULT 0, pending bigint NOT NULL DEFAULT 0,
    lease bigint NOT NULL DEFAULT 0, topic text NOT NULL DEFAULT '', updated timestamptz DEFAULT now(),
    PRIMARY KEY(guild,channel)
);
CREATE TABLE IF NOT EXISTS academy_events.docs (
    guild bigint NOT NULL, source bigint NOT NULL, mid bigint NOT NULL, scope text NOT NULL,
    label text NOT NULL, body text NOT NULL, stamp bigint NOT NULL, current boolean DEFAULT true,
    PRIMARY KEY(guild,source,mid,stamp)
);
CREATE INDEX IF NOT EXISTS ops_docs ON academy_events.docs(guild,scope,stamp DESC) WHERE current;
CREATE TABLE IF NOT EXISTS academy_events.metrics (
    guild bigint NOT NULL, day date NOT NULL DEFAULT current_date, feature text NOT NULL, model text NOT NULL,
    calls bigint DEFAULT 0, failures bigint DEFAULT 0, in_tok bigint DEFAULT 0, out_tok bigint DEFAULT 0,
    millis bigint DEFAULT 0, cost bigint DEFAULT 0, last_error text DEFAULT '', PRIMARY KEY(guild,day,feature,model)
);
CREATE TABLE IF NOT EXISTS academy_events.record_flags (
    guild bigint NOT NULL, eid bigint NOT NULL, canon boolean DEFAULT false, world boolean DEFAULT false,
    sequel boolean DEFAULT NULL, important boolean DEFAULT false, review text DEFAULT '', PRIMARY KEY(guild,eid)
);
CREATE TABLE IF NOT EXISTS academy_events.trash (
    guild bigint NOT NULL, eid bigint NOT NULL, title text NOT NULL, payload jsonb NOT NULL,
    reason text NOT NULL, actor bigint NOT NULL, created timestamptz NOT NULL DEFAULT now(),
    receipt bigint NOT NULL, PRIMARY KEY(guild,eid)
);
CREATE TABLE IF NOT EXISTS academy_events.scenes (
    guild bigint NOT NULL, tid bigint NOT NULL, body jsonb NOT NULL, updated timestamptz DEFAULT now(),
    PRIMARY KEY(guild,tid)
);
CREATE TABLE IF NOT EXISTS academy_events.tasks (
    guild bigint NOT NULL, job text NOT NULL, PRIMARY KEY(guild,job)
);
CREATE TABLE IF NOT EXISTS academy_events.activity (
    guild bigint NOT NULL, channel bigint NOT NULL, day date NOT NULL DEFAULT current_date, hits bigint NOT NULL,
    PRIMARY KEY(guild,channel,day)
);
CREATE TABLE IF NOT EXISTS academy_events.applications (
    guild bigint NOT NULL, tid bigint NOT NULL, status text NOT NULL, updated timestamptz DEFAULT now(),
    PRIMARY KEY(guild,tid)
);
CREATE INDEX IF NOT EXISTS ops_recruit ON academy_events.runs(guild,(body->>'recruitment'));
-- 입력 대기/사람 처리 상태를 분리한다. 기존 담당자가 일시 정지한 티켓은 유지한다.
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS pause_reason text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS academy_events.idea_sets (
    guild bigint NOT NULL, batch text NOT NULL, channel bigint NOT NULL,
    ideas text[] NOT NULL, created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(guild,batch)
);
ALTER TABLE academy_events.idea_sets ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON academy_events.idea_sets FROM PUBLIC;

ALTER TABLE academy_events.applications ADD COLUMN IF NOT EXISTS applicant bigint;
CREATE INDEX IF NOT EXISTS app_recent ON academy_events.applications(guild,applicant,updated DESC);
CREATE TABLE IF NOT EXISTS academy_events.ticket_slots (
 guild bigint NOT NULL, uid bigint NOT NULL, kind text NOT NULL, nonce bigint NOT NULL,
 started timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (guild,uid,kind)
);
-- R15. 기존에 티켓을 명시적으로 끈 서버(category=0)의 선택은 유지한다.
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS owner_id bigint;
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS kind text;
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS header bigint;
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS archive_message bigint;
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS closed timestamptz;
ALTER TABLE academy_events.tickets ADD COLUMN IF NOT EXISTS summary text;
CREATE UNIQUE INDEX IF NOT EXISTS native_open ON academy_events.tickets(guild,owner_id,kind)
 WHERE owner_id IS NOT NULL AND closed IS NULL;
CREATE TABLE IF NOT EXISTS academy_events.mod_cases (
 guild bigint NOT NULL, id bigserial PRIMARY KEY, uid bigint NOT NULL, origin text NOT NULL,
 rule text NOT NULL, reason text NOT NULL, link text NOT NULL, state text NOT NULL, rev int NOT NULL DEFAULT 1,
 appeal text NOT NULL DEFAULT '', due timestamptz NOT NULL DEFAULT now(), created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(), outcome text NOT NULL DEFAULT '', level int,
 until_at timestamptz, message bigint, UNIQUE(guild,origin)
);
ALTER TABLE academy_events.mod_cases ADD COLUMN IF NOT EXISTS weight int NOT NULL DEFAULT 1 CHECK(weight BETWEEN 1 AND 5);
ALTER TABLE academy_events.mod_cases ADD COLUMN IF NOT EXISTS remaining int NOT NULL DEFAULT 1 CHECK(remaining BETWEEN 0 AND 5);
CREATE TABLE IF NOT EXISTS academy_events.submissions(
 guild bigint NOT NULL, uid bigint NOT NULL, mid bigint NOT NULL,stamp timestamptz NOT NULL, PRIMARY KEY(guild,mid)
);
CREATE INDEX IF NOT EXISTS recent_submissions ON academy_events.submissions(guild,uid,stamp);
CREATE TABLE IF NOT EXISTS academy_events.channel_bin(
 guild bigint NOT NULL,channel bigint NOT NULL,parent bigint,perms jsonb NOT NULL,actor bigint NOT NULL,ticket boolean NOT NULL,
 state text NOT NULL,due timestamptz NOT NULL,PRIMARY KEY(guild,channel)
);
CREATE INDEX IF NOT EXISTS mod_open ON academy_events.mod_cases(guild,state,due);
CREATE INDEX IF NOT EXISTS mod_person ON academy_events.mod_cases(guild,uid,created DESC);
CREATE TABLE IF NOT EXISTS academy_events.strikes (
 guild bigint NOT NULL, uid bigint NOT NULL, score int NOT NULL DEFAULT 0 CHECK(score BETWEEN 0 AND 5),
 decay timestamptz, PRIMARY KEY(guild,uid)
);
CREATE TABLE IF NOT EXISTS academy_events.auto_days (
 guild bigint NOT NULL, day date NOT NULL, report text NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}',
 stage text NOT NULL DEFAULT 'started', created timestamptz DEFAULT now(), PRIMARY KEY(guild,day)
);
CREATE TABLE IF NOT EXISTS academy_events.daily_counts (
 guild bigint NOT NULL, day date NOT NULL, channel bigint NOT NULL, kind text NOT NULL,
 n bigint NOT NULL, PRIMARY KEY(guild,day,channel,kind)
);
CREATE TABLE IF NOT EXISTS academy_events.posts (
 guild bigint NOT NULL, channel bigint NOT NULL, mid bigint NOT NULL, kind text NOT NULL, created timestamptz DEFAULT now(),
 PRIMARY KEY(guild,channel,mid)
);
CREATE TABLE IF NOT EXISTS academy_events.auto_plans (
 guild bigint NOT NULL, id bigserial PRIMARY KEY, origin text NOT NULL, body jsonb NOT NULL,
 state text NOT NULL DEFAULT 'pending', rev int NOT NULL DEFAULT 1, message bigint, outcome text DEFAULT '',
 updated timestamptz NOT NULL DEFAULT now(), UNIQUE(guild,origin)
);
CREATE INDEX IF NOT EXISTS auto_open ON academy_events.auto_plans(guild,state,updated);

DO $lock$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ops','jobs','audit','tickets','docs','metrics','record_flags','trash','scenes','tasks','drafts','activity','applications','ticket_slots','mod_cases','strikes','auto_days','daily_counts','posts','auto_plans','channel_bin','submissions']
  LOOP
    EXECUTE format('ALTER TABLE academy_events.%I ENABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $lock$;
REVOKE ALL ON ALL TABLES IN SCHEMA academy_events FROM PUBLIC;
DO $priv$
DECLARE n text;
BEGIN
  FOR n IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')
  LOOP
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA academy_events FROM %I',n);
  END LOOP;
END $priv$;

