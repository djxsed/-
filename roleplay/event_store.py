"""이벤트 전용 저장소. 지갑의 연결만 공유하고 장부와 지문 원문은 건드리지 않는다."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
import roleplay

from ai import Notice

from .event_timing import room_alarm


def now():
    return int(time.time())


@dataclass
class Room:
    thread: int
    place: str
    leads: list[str]
    note: str = ""
    recent: str = ""
    after: int = 0  # 직전 접수 시작 공지의 Discord 메시지 ID
    deadline: int = 0
    turns: int = 0
    slow: int = 0
    idle: int = 0
    clue: str = ""
    done: bool = False
    # AI 결과만 저장. 전송 도중 재시작해도 이미 전달한 배역을 다시 쓰지 않는다.
    pending: dict = field(default_factory=dict)
    failures: int = 0
    retry: int = 0
    # 포럼 글의 원문과 이벤트가 게시한 안내를 구분한다.
    forum: int = 0
    reused: bool = False
    anchor: int = 0
    hook: int = 0
    linked: bool = True
    warned_hook: bool = False
    # 이전 포스트에서 아직 처리하지 못한 접수 구간. 지문 원문은 저장하지 않는다.
    source: dict = field(default_factory=dict)
    failed_at: int = 0
    focus: str = ""
    public_log: str = ""
    entry: str = ""
    cue: dict = field(default_factory=dict)
    # 공지 ID와 실제로 처리한 댓글 경계는 분리한다.
    cursor: int = 0
    check_at: int = 0
    pace: str = "일반"
    span: int = 0
    instant: bool = False
    preview: dict = field(default_factory=dict)
    alternative: bool = False
    last_twist: int = -10  # 실제 발행 완료한 장면 기준
    story: dict = field(
        default_factory=dict
    )  # 장소별 누적 경과. 구버전은 첫 게시부터 채운다.


@dataclass
class Event:
    kind: str
    title: str
    brief: str
    plot: str
    cast: dict
    place: str
    forum: int
    category: int
    news: int
    notify: int
    model: str
    start: int = 0
    end: int = 0
    duration: int = 60
    extra: str = ""
    world: str = ""
    freedom: str = "중"
    timers: str = "3-7,5-9,10-15"
    cap: int = 4
    picture: str = "없음"
    eid: int = 0
    episode: int = 1
    state: str = "draft"
    version: int = 1
    rooms: list[Room] = field(default_factory=list)
    signup: int = 0
    recruitment: int = 0
    hook: int = 0
    last: str = ""
    proposal: str = ""
    closing: bool = False
    closing_reason: str = ""
    failures: int = 0
    retry: int = 0
    # 공지·초안 제어판을 전송한 뒤에만 각각 완료 처리한다.
    announce: str = ""
    panel: bool = True
    warned_hook: bool = False
    sent: int = 0
    cut: int = 0
    routes: dict = field(default_factory=dict)
    # Discord가 생성에 성공한 직후 연결이 끊겨도 같은 생성 요청을 반복하지 않는다.
    openings: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)
    role_alerted: bool = False
    no_ping: bool = False
    deferred: list = field(default_factory=list)
    retry_routes: bool = False
    guests: list[str] = field(default_factory=list)
    performed: list[str] = field(default_factory=list)
    public_text: str = ""
    writing: str = ""
    output_tokens: int = 0
    # 작성 도중 재시작해도 마지막 저장분을 유지하고 승인 버튼을 숨긴다.
    composing: bool = False
    capacity: int = 0
    conditions: str = ""
    place_label: str = ""
    reward: str = ""
    method: str = ""
    participants: list[int] = field(default_factory=list)
    checked: list[int] = field(default_factory=list)
    migrated: bool = False
    panel_id: int = 0
    checks: int = 0
    model_locked: bool = False
    suspended_at: int = 0
    paused_seconds: int = 0
    relocation: dict = field(default_factory=dict)
    auto_scene: bool = False
    active_thread: int = 0
    prewrite: bool = True
    turn_mode: str = "시간"
    batch_size: int = 3
    speech_lines: int = 0
    action_lines: int = 0
    scene_art: str = "자동"
    style_mode: str = "기본"
    indent: int = 1
    window_update: bool = False
    battle: dict = field(default_factory=dict)
    image_history: list[str] = field(
        default_factory=list
    )  # 이벤트 모든 장소에서 공유하는 사진 식별값

    image_pool: dict = field(
        default_factory=dict
    )  # 검색한 공개 썸네일 번호·만료 시각·페이지

    def holds_threads(self):
        return self.state not in ("closed", "rejected") or bool(self.announce)

    @classmethod
    def load(cls, raw):
        data = json.loads(raw)
        data["rooms"] = [Room(**r) for r in data["rooms"]]
        # 이전 버전은 모든 글이 봇이 만든 전용 글이며 포럼·웹훅이 이벤트 단위였다.
        for i, r in enumerate(data["rooms"]):
            if not r.forum:
                r.forum = data["forum"]
                r.hook = data.get("hook", 0)
                r.anchor = (data.get("signup") if not i else None) or r.thread
        return cls(**data)

    def change(self, state=None):
        if state:
            self.state = state
        self.version += 1
        self.panel = True
        self.retry = self.failures = 0

    def alarm(self):
        if self.suspended_at and self.state == "live":
            return None
        if self.retry:
            return self.retry
        if (
            self.panel
            or self.announce
            or self.retry_routes
            or self.state in ("posting", "finishing")
        ):
            return 0
        if self.state == "scheduled":
            return self.start
        if self.state == "live":
            return min(
                (room_alarm(self, r) for r in self.rooms if not r.done and r.linked),
                default=0,
            )
        return None


DDL = """
CREATE SCHEMA IF NOT EXISTS academy_events;
REVOKE ALL ON SCHEMA academy_events FROM PUBLIC;
CREATE TABLE IF NOT EXISTS academy_events.settings (
    guild bigint PRIMARY KEY, body jsonb NOT NULL, rev bigint NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS academy_events.automation (
    guild bigint PRIMARY KEY,
    pictures jsonb NOT NULL DEFAULT '{}',
    search_day bigint NOT NULL DEFAULT 0, searches int NOT NULL DEFAULT 0,
    last_search bigint NOT NULL DEFAULT 0,
    bulletin jsonb NOT NULL DEFAULT '{}', report jsonb NOT NULL DEFAULT '{}',
    pending jsonb NOT NULL DEFAULT '{}', due bigint NOT NULL DEFAULT 0,
    checked bigint NOT NULL DEFAULT 0, status text NOT NULL DEFAULT '',
    token text, lease bigint NOT NULL DEFAULT 0
);
ALTER TABLE academy_events.automation ENABLE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS academy_events.runs (
    guild bigint NOT NULL, eid bigserial NOT NULL, body jsonb NOT NULL,
    state text NOT NULL, wake bigint, token text, lease bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (guild,eid)
);
CREATE INDEX IF NOT EXISTS event_wake ON academy_events.runs (guild,wake) WHERE wake IS NOT NULL;
CREATE TABLE IF NOT EXISTS academy_events.episodes (
    guild bigint NOT NULL, eid bigint NOT NULL, episode integer NOT NULL,
    summary text NOT NULL, notes jsonb NOT NULL, saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (guild,eid,episode)
);
-- 운영 설정은 이벤트 도입 전에도 일반 NPC 역극과 검사가 독립적으로 사용할 수 있다.
CREATE TABLE IF NOT EXISTS academy_events.preferences (
    guild bigint PRIMARY KEY,
    event_channel bigint NOT NULL DEFAULT 0, npc_channel bigint NOT NULL DEFAULT 0,
    review_roles bigint[] NOT NULL DEFAULT '{}'
);
ALTER TABLE academy_events.preferences ENABLE ROW LEVEL SECURITY;
-- 오리진은 승인 대기 중인 글의 식별자와 변경 확인용 서명만 보존한다.
CREATE TABLE IF NOT EXISTS academy_events.review_queue (
    guild bigint NOT NULL, thread bigint NOT NULL, signature text NOT NULL,
    PRIMARY KEY(guild,thread)
);
ALTER TABLE academy_events.review_queue ENABLE ROW LEVEL SECURITY;
-- 기존 회차는 공개하지 않는다. 새 회차의 명단과 전송 진행 상황을 함께 저장한다.
ALTER TABLE academy_events.episodes
    ADD COLUMN IF NOT EXISTS kind text,
    ADD COLUMN IF NOT EXISTS title text,
    ADD COLUMN IF NOT EXISTS names text[],
    ADD COLUMN IF NOT EXISTS guests text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS public_text text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS channel bigint NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS message bigint NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS receipts jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS failures int NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS next_try bigint,
    ADD COLUMN IF NOT EXISTS token text,
    ADD COLUMN IF NOT EXISTS lease bigint NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS event_sending ON academy_events.episodes (guild,next_try)
    WHERE next_try IS NOT NULL;
CREATE INDEX IF NOT EXISTS event_recent ON academy_events.episodes (guild,saved_at DESC);
CREATE TABLE IF NOT EXISTS academy_events.thread_claims (
    guild bigint NOT NULL, thread bigint NOT NULL, eid bigint NOT NULL,
    PRIMARY KEY(guild,thread),
    FOREIGN KEY(guild,eid) REFERENCES academy_events.runs(guild,eid)
);
CREATE INDEX IF NOT EXISTS event_claims_by_event ON academy_events.thread_claims(guild,eid);
ALTER TABLE academy_events.thread_claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.episodes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA academy_events FROM PUBLIC;
DO $grants$
DECLARE n text;
BEGIN
  FOR n IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')
  LOOP
    EXECUTE format('REVOKE ALL ON SCHEMA academy_events FROM %I', n);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA academy_events FROM %I', n);
  END LOOP;
END $grants$;
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Archive:
    def __init__(self, db):
        self.db, self.guild = db, db.guild

    async def install(self):
        async with self.db.tx() as c:
            await c.execute("SELECT pg_advisory_xact_lock(461323481)")
            await c.execute(DDL)
            await c.fetchval(
                "SELECT set_config('academy.install_guild',$1,true)", str(self.guild)
            )
            await c.execute(
                (
                    Path(roleplay.__file__).resolve().parents[1] / "operations" / "schema.sql"
                ).read_text(encoding="utf8")
            )
            await c.execute(
                """INSERT INTO academy_events.ops AS o(guild,config) VALUES($1,'{"category":1366194804802715728}')
                   ON CONFLICT(guild) DO UPDATE SET config='{"category":1366194804802715728}'::jsonb || o.config
                   WHERE NOT o.config ? 'category'""",
                self.guild,
            )
            await c.execute(
                "INSERT INTO academy_events.automation(guild) VALUES($1) ON CONFLICT DO NOTHING",
                self.guild,
            )
            # 이전 버전의 기존 장소를 채우되 다른 실행 중인 이벤트의 소유권은 덮어쓰지 않는다.
            await c.execute(
                """INSERT INTO academy_events.thread_claims(guild,thread,eid)
                    SELECT r.guild,(room->>'thread')::bigint,r.eid
                    FROM academy_events.runs r CROSS JOIN LATERAL jsonb_array_elements(r.body->'rooms') room
                    WHERE guild=$1 AND (state NOT IN ('closed','rejected') OR coalesce(body->>'announce','')<>'')
                    ORDER BY r.eid ON CONFLICT DO NOTHING""",
                self.guild,
            )

    async def owner(self, thread):
        return await self.db.pool.fetchval(
            "SELECT eid FROM academy_events.thread_claims WHERE guild=$1 AND thread=$2",
            self.guild,
            thread,
        )

    async def _rooms(self, c, e):
        # 글 배정과 이벤트 상태를 같은 트랜잭션으로 저장한다. 네트워크 호출과 분리한다.
        ids = sorted(r.thread for r in e.rooms) if e.holds_threads() else []
        if len(ids) != len(set(ids)):
            raise Notice("한 글을 두 장소로 중복 등록할 수 없어요.")
        await c.execute(
            """DELETE FROM academy_events.thread_claims
            WHERE guild=$1 AND eid=$2 AND NOT(thread=ANY($3::bigint[]))""",
            self.guild,
            e.eid,
            ids,
        )
        if not ids:
            return
        await c.execute(
            """INSERT INTO academy_events.thread_claims(guild,thread,eid)
            SELECT $1,t,$2 FROM unnest($3::bigint[]) t ON CONFLICT DO NOTHING""",
            self.guild,
            e.eid,
            ids,
        )
        holders = await c.fetch(
            """SELECT eid FROM academy_events.thread_claims
            WHERE guild=$1 AND thread=ANY($2::bigint[])""",
            self.guild,
            ids,
        )
        for holder in holders:
            if holder["eid"] != e.eid:
                raise Notice(
                    f"이 글은 이벤트 #{holder['eid']}에서 사용 중이에요. 다른 장소를 지정해 주세요."
                )
        if len(holders) != len(ids):
            raise Notice("장소 배정이 변경됐어요. 잠시 뒤 다시 시도해 주세요.")

    async def automation(self):
        row = dict(
            await self.db.pool.fetchrow(
                "SELECT * FROM academy_events.automation WHERE guild=$1", self.guild
            )
        )
        for key in ("pictures", "bulletin", "report", "pending"):
            row[key] = json.loads(row[key])
        return row

    async def set_pictures(self, options):
        await self.db.pool.execute(
            "UPDATE academy_events.automation SET pictures=$2 WHERE guild=$1",
            self.guild,
            dump(options),
        )

    async def reserve_search(self, daily, gap):
        # 서버 전체에서 실제 자동 검색 시도만 집계한다. 한국 자정에 횟수만 초기화한다.
        t = now()
        return await self.db.pool.fetchval(
            """UPDATE academy_events.automation
               SET searches=CASE WHEN search_day=$2 THEN searches+1 ELSE 1 END,
                   search_day=$2, last_search=$3
               WHERE guild=$1 AND $4::int>0 AND (search_day<>$2 OR searches<$4)
                 AND last_search <= $3-$5::bigint RETURNING searches""",
            self.guild,
            (t + 32400) // 86400,
            t,
            daily,
            gap * 60,
        )

    async def set_bulletin(self, options, due, *, clear=False, discard=False):
        # 설정 변경 시 전송 대기 글을 다른 채널로 옮기지 않는다.
        ok = await self.db.pool.fetchval(
            """UPDATE academy_events.automation SET bulletin=$2, due=$3,
               report=CASE WHEN $4 THEN '{}'::jsonb ELSE report END,
               pending=CASE WHEN $4 OR $5 THEN '{}'::jsonb ELSE pending END,
               checked=CASE WHEN $4 THEN 0 ELSE checked END,
               status=CASE WHEN $4 OR $5 THEN '' ELSE status END, token=NULL, lease=0
               WHERE guild=$1 AND lease<=$6 RETURNING guild""",
            self.guild,
            dump(options),
            due,
            clear,
            discard,
            now(),
        )
        if not ok:
            raise Notice("서버 정보 정리 중이에요. 끝나면 설정을 바꿔 주세요.")

    async def claim_bulletin(self, manual):
        token = secrets.token_hex(16)
        row = await self.db.pool.fetchrow(
            """UPDATE academy_events.automation SET token=$2, lease=$3::bigint+360
               WHERE guild=$1 AND lease<=$3 AND ($4 OR (due>0 AND due<=$3))
               RETURNING bulletin,report,pending""",
            self.guild,
            token,
            now(),
            manual,
        )
        if row:
            return token, *(
                json.loads(row[k]) for k in ("bulletin", "report", "pending")
            )

    @asynccontextmanager
    async def renew_bulletin(self, token):
        """작성이 길어져도 다른 작업자가 같은 공지를 다시 생성하지 않게 한다."""
        async def renew():
            while True:
                await asyncio.sleep(120)
                try:
                    ok = await self.db.pool.fetchval(
                        """UPDATE academy_events.automation SET lease=$3::bigint+360
                           WHERE guild=$1 AND token=$2 RETURNING guild""",
                        self.guild, token, now(),
                    )
                    if not ok:
                        return
                except Exception as exc:
                    logging.getLogger("academy").warning(
                        "서버 요약 작업 갱신 실패 · %s", type(exc).__name__
                    )

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def bulletin_progress(self, token, pending):
        ok = await self.db.pool.fetchval(
            """UPDATE academy_events.automation SET pending=$3, lease=$4::bigint+360
               WHERE guild=$1 AND token=$2 AND lease>$4 RETURNING guild""",
            self.guild,
            token,
            dump(pending),
            now(),
        )
        if not ok:
            raise Notice("서버 정보 작업이 만료됐어요. 현황을 확인해 주세요.")

    async def finish_bulletin(self, token, due, status, report=None):
        return await self.db.pool.fetchval(
            """UPDATE academy_events.automation SET token=NULL, lease=0, due=$3,
               status=$4,checked=$5,report=coalesce($6::jsonb, report),
               pending=CASE WHEN $6 IS NULL THEN pending ELSE '{}'::jsonb END
               WHERE guild=$1 AND token=$2 RETURNING guild""",
            self.guild,
            token,
            due,
            status,
            now(),
            dump(report) if report is not None else None,
        )

    async def config(self):
        row = await self.db.pool.fetchrow(
            "SELECT body,rev FROM academy_events.settings WHERE guild=$1", self.guild
        )
        return (json.loads(row["body"]), row["rev"]) if row else ({}, 0)

    async def configure(self, data, version):
        if version:
            ok = await self.db.pool.fetchval(
                """UPDATE academy_events.settings SET body=$2,rev=rev+1
                WHERE guild=$1 AND rev=$3 RETURNING rev""",
                self.guild,
                dump(data),
                version,
            )
        else:
            ok = await self.db.pool.fetchval(
                """INSERT INTO academy_events.settings(guild,body) VALUES($1,$2)
                ON CONFLICT DO NOTHING RETURNING rev""",
                self.guild,
                dump(data),
            )
        if not ok:
            raise Notice("설정이 바뀌었어요. 최신 설정을 보고 다시 시도해 주세요.")

    async def active(self):
        rows = await self.db.pool.fetch(
            """SELECT body FROM academy_events.work_items
            WHERE guild=$1 AND (state NOT IN ('closed','rejected') OR coalesce(body->>'announce','')<>'') ORDER BY eid DESC""",
            self.guild,
        )
        return [Event.load(row["body"]) for row in rows]

    async def recent_titles(self):
        rows = await self.db.pool.fetch(
            """SELECT body->>'title' AS title FROM academy_events.runs
               WHERE guild=$1 AND state IN ('live','waiting','finishing','closed') ORDER BY eid DESC LIMIT 12""",
            self.guild,
        )
        return [r["title"] for r in rows]

    async def due(self):
        rows = await self.db.pool.fetch(
            # 양수는 진행할 이벤트, -1은 보낼 요약이다. 대기 중에는 추가 DB 왕복이 없다.
            """(SELECT eid FROM academy_events.work_items
                 WHERE guild=$1 AND wake <= $2 AND lease <= $2 ORDER BY wake LIMIT 20)
               UNION ALL SELECT -1::bigint WHERE EXISTS (
                   SELECT FROM academy_events.episodes
                   WHERE guild=$1 AND next_try<=$2 AND lease<=$2 AND message=0 AND channel<>0
               )""",
            self.guild,
            now(),
        )
        return [r["eid"] for r in rows]

    async def preferences(self):
        row = await self.db.pool.fetchrow(
            "SELECT * FROM academy_events.preferences WHERE guild=$1", self.guild
        )
        return (
            dict(row)
            if row
            else {"event_channel": 0, "npc_channel": 0, "review_roles": []}
        )

    async def set_channels(self, event_channel, npc_channel):
        await self.db.pool.execute(
            """INSERT INTO academy_events.preferences(guild,event_channel,npc_channel)
               VALUES($1,$2,$3) ON CONFLICT(guild) DO UPDATE SET
               event_channel=excluded.event_channel,npc_channel=excluded.npc_channel""",
            self.guild,
            event_channel,
            npc_channel,
        )

    async def pending_reviews(self):
        rows = await self.db.pool.fetch(
            "SELECT thread,signature FROM academy_events.review_queue WHERE guild=$1",
            self.guild,
        )
        return {r["thread"]: r["signature"] for r in rows}

    async def queue_review(self, thread, signature):
        await self.db.pool.execute(
            """INSERT INTO academy_events.review_queue(guild,thread,signature)
               VALUES ($1,$2,$3) ON CONFLICT(guild,thread) DO UPDATE SET signature=excluded.signature""",
            self.guild,
            thread,
            signature,
        )

    async def remove_review(self, thread, signature):
        return await self.db.pool.fetchval(
            """DELETE FROM academy_events.review_queue WHERE guild=$1 AND thread=$2
               AND signature=$3 RETURNING thread""",
            self.guild,
            thread,
            signature,
        )

    async def set_roles(self, role_ids):
        await self.db.pool.execute(
            """INSERT INTO academy_events.preferences(guild,review_roles)
               VALUES($1,$2) ON CONFLICT(guild) DO UPDATE SET review_roles=excluded.review_roles""",
            self.guild,
            role_ids,
        )

    async def begin_npc(self):
        # 이벤트와 번호를 공유한다. 포스트를 재사용해도 서로 다른 역극이다.
        row = await self.db.pool.fetchrow(
            """SELECT nextval('academy_events.runs_eid_seq'::regclass) AS id,
               COALESCE((SELECT npc_channel FROM academy_events.preferences WHERE guild=$1),0) AS channel""",
            self.guild,
        )
        return row["id"], row["channel"]

    async def save_npc(self, rid, channel, place, names, guests, prose):
        # 시작 때 고지한 채널이 변경되었으면 새 채널로 대화 내용을 옮기지 않는다.
        return await self.db.pool.fetchval(
            """INSERT INTO academy_events.episodes
               (guild,eid,episode,kind,title,names,guests,summary,notes,public_text,channel,next_try)
               SELECT guild,$2,1,'NPC',$4,$5,$6,$7,'[]',$7,npc_channel,0
               FROM academy_events.preferences WHERE guild=$1 AND npc_channel=$3 AND npc_channel<>0
               ON CONFLICT DO NOTHING RETURNING eid""",
            self.guild,
            rid,
            channel,
            place,
            names,
            guests,
            prose,
        )

    async def choices(self, prefix, completed):
        return await self.db.pool.fetch(
            """SELECT eid, state, left(body->>'title', 80) AS title
               FROM academy_events.work_items WHERE guild=$1 AND (starts_with(eid::text,$2)
                OR strpos(lower(body->>'title'),lower($2))>0
                OR EXISTS (SELECT 1 FROM jsonb_object_keys(body->'cast') n
                           WHERE strpos(lower(n),lower($2))>0))
               AND (NOT $3::boolean OR state IN ('closed','rejected'))
               ORDER BY (eid::text=$2) DESC, (state IN ('live','finishing','waiting')) DESC,
                        (state NOT IN ('closed','rejected')) DESC, eid DESC LIMIT 25""",
            self.guild,
            prefix.strip().removeprefix("#").strip(),
            completed,
        )

    async def search_runs(self, query, state, offset):
        return await self.db.pool.fetch(
            """SELECT r.eid,r.state,r.body->>'title' AS title,r.body->>'episode' AS episode,
                      ARRAY(SELECT jsonb_object_keys(r.body->'cast')) AS names
               FROM academy_events.work_items r
               WHERE r.guild=$1 AND ($2::text IS NULL OR r.state=$2)
               AND ($3='' OR r.eid::text=$3
                       OR strpos(lower(regexp_replace(r.body->>'title','[[:space:]]','','g')),lower($3))>0
                       OR EXISTS (SELECT 1 FROM jsonb_object_keys(r.body->'cast') n
                                  WHERE strpos(lower(regexp_replace(n,'[[:space:]]','','g')),lower($3))>0))
               ORDER BY (r.eid::text=$3) DESC, (state IN ('waiting','finishing','live')) DESC,
                        eid DESC LIMIT 9 OFFSET $4""",
            self.guild,
            state,
            "".join(query.split()).removeprefix("#"),
            offset,
        )

    async def lookup(self, eid, episode, character, channels, offset):
        # NULL은 관리실 운영진, 그 외에는 게시가 완료됐고 호출자가 읽을 수 있는 채널만.
        return await self.db.pool.fetch(
            """WITH records AS (
                 SELECT p.eid,p.episode,p.saved_at,p.channel,p.message,p.guests,p.public_text,
                   COALESCE(p.title,r.body->>'title') AS title,
                   COALESCE(p.kind,r.body->>'kind') AS kind, p.names IS NULL AS legacy,
                   COALESCE(p.names,ARRAY(SELECT jsonb_object_keys(r.body->'cast'))) AS names
                 FROM academy_events.episodes p LEFT JOIN academy_events.work_items r USING(guild,eid)
                 WHERE p.guild=$1 AND ($2::bigint IS NULL OR p.eid=$2)
                   AND ($3::int IS NULL OR p.episode=$3)
                   AND ($4::bigint[] IS NULL OR (p.message<>0 AND p.channel=ANY($4)))
               ) SELECT * FROM records
               WHERE $5='' OR EXISTS (SELECT 1 FROM unnest(names || guests) n
                                      WHERE strpos(lower(n),lower($5))>0)
               ORDER BY saved_at DESC,eid DESC,episode DESC LIMIT 9 OFFSET $6""",
            self.guild,
            eid,
            episode,
            channels,
            character,
            offset,
        )

    async def delete_event(self, eid):
        raise Notice(
            "기록 삭제는 사전 요약과 보관 절차가 필요해요. /운영 기록삭제 를 이용하세요."
        )

    async def create(self, e):
        async with self.db.tx() as c:
            e.eid = await c.fetchval(
                "SELECT nextval('academy_events.runs_eid_seq'::regclass)"
            )
            table = "drafts" if e.state == "draft" and not e.rooms else "runs"
            await c.execute(
                f"""INSERT INTO academy_events.{table}(guild,eid,body,state,wake)
                VALUES($1,$2,$3,$4,$5)""",
                self.guild,
                e.eid,
                dump(asdict(e)),
                e.state,
                e.alarm(),
            )
            if e.rooms:
                await self._rooms(c, e)
        return e.eid

    async def get(self, eid):
        body = await self.db.pool.fetchval(
            "SELECT body FROM academy_events.work_items WHERE guild=$1 AND eid=$2",
            self.guild,
            eid,
        )
        if not body:
            raise Notice("이벤트 번호를 확인해 주세요.")
        return Event.load(body)

    @asynccontextmanager
    async def claim(self, eid):
        # API를 기다리는 동안 DB 연결을 점유하지 않는다. 재배포 중 중복 실행 방지.
        key = secrets.token_hex(12)
        for table in ("runs", "drafts"):
            raw = await self.db.pool.fetchval(
                f"""UPDATE academy_events.{table} SET token=$3,lease=$4+300
                WHERE guild=$1 AND eid=$2 AND lease <= $4 RETURNING body""",
                self.guild,
                eid,
                key,
                now(),
            )
            if raw:
                break
        if not raw:
            raise Notice(
                "이벤트 처리 중이거나 없는 번호예요. 잠시 뒤 다시 시도해 주세요."
            )

        async def heartbeat():
            # 대량 지문 압축이나 모델 대기열이 5분을 넘길 때도 한 작업만 이 회차를 담당한다.
            while True:
                await asyncio.sleep(60)
                try:
                    ok = await self.db.pool.fetchval(
                        f"""UPDATE academy_events.{table} SET lease=$4
                        WHERE guild=$1 AND eid=$2 AND token=$3 RETURNING eid""",
                        self.guild,
                        eid,
                        key,
                        now() + 300,
                    )
                    if not ok:
                        return
                except Exception as exc:  # noqa: BLE001 - 다음 저장에서 처리권을 재확인한다.
                    logging.getLogger("academy").warning(
                        "이벤트 처리 기한 갱신 실패 (%s)", type(exc).__name__
                    )

        renewal = asyncio.create_task(heartbeat())
        try:
            e = Event.load(raw)
            synced = None

            async def save(*, summary=False):
                nonlocal synced, table
                promote = table == "drafts" and (
                    e.state not in ("draft", "rejected") or bool(e.rooms)
                )
                claim_ids = (
                    tuple(r.thread for r in e.rooms) if e.holds_threads() else ()
                )
                async with self.db.tx() as c:
                    ok = await c.fetchval(
                        f"""UPDATE academy_events.{table} SET body=$4,state=$5,wake=$6,lease=$7
                        WHERE guild=$1 AND eid=$2 AND token=$3 RETURNING eid""",
                        self.guild,
                        eid,
                        key,
                        dump(asdict(e)),
                        e.state,
                        e.alarm(),
                        now() + 300,
                    )
                    if not ok:
                        raise Notice(
                            "다른 작업이 이벤트를 인계했어요. 현황을 다시 확인해 주세요."
                        )
                    if promote:
                        await c.execute(
                            """WITH promoted AS (DELETE FROM academy_events.drafts
                            WHERE guild=$1 AND eid=$2 AND token=$3 RETURNING *)
                            INSERT INTO academy_events.runs SELECT * FROM promoted""",
                            self.guild,
                            eid,
                            key,
                        )
                    if synced != claim_ids:
                        await self._rooms(c, e)
                    if summary and any(r.turns for r in e.rooms):
                        await c.execute(
                            """INSERT INTO academy_events.episodes
                               (guild,eid,episode,summary,kind,title,names,guests,public_text,notes,channel,next_try)
                               SELECT $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,dest,
                                      CASE WHEN dest<>0 THEN 0::bigint END
                               FROM (SELECT COALESCE((SELECT event_channel FROM academy_events.preferences
                                                      WHERE guild=$1),0) dest) pref
                               ON CONFLICT DO NOTHING""",
                            self.guild,
                            eid,
                            e.episode,
                            e.last,
                            e.kind,
                            e.title,
                            list(dict.fromkeys(e.performed)),
                            e.guests,
                            e.public_text,
                            dump(
                                [
                                    {
                                        "장소": r.place,
                                        "요약": r.note,
                                        "포럼": r.forum,
                                        "글": r.thread,
                                        "재사용": r.reused,
                                    }
                                    for r in e.rooms
                                ]
                            ),
                        )

                if promote:
                    table = "runs"
                synced = claim_ids

            yield e, save
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
            await self.db.pool.execute(
                f"""UPDATE academy_events.{table} SET token=NULL,lease=0
                WHERE guild=$1 AND eid=$2 AND token=$3""",
                self.guild,
                eid,
                key,
            )

    async def summary(self, eid, episode):
        return await self.db.pool.fetchrow(
            """SELECT episode,summary,notes,names,guests,channel,message FROM academy_events.episodes
            WHERE guild=$1 AND eid=$2 AND ($3::int IS NULL OR episode=$3)
            ORDER BY episode DESC LIMIT 1""",
            self.guild,
            eid,
            episode,
        )

    async def retry_post(self, eid, episode):
        ok = await self.db.pool.fetchval(
            """UPDATE academy_events.episodes SET next_try=0, failures=0
               WHERE guild=$1 AND eid=$2 AND episode=$3 AND channel<>0
                 AND message=0 AND lease<=$4 RETURNING eid""",
            self.guild,
            eid,
            episode,
            now(),
        )
        if not ok:
            raise Notice(
                "미전송 기록이 없어요. 역극 번호와 회차를 확인해 주세요. 이미 보낸 글은 다시 보내지 않아요."
            )

    async def next_post(self):
        # 전달을 기다리는 회차 한 건만 인계한다. 봇이 중단되면 5분 뒤 이어서 게시한다.
        return await self.db.pool.fetchrow(
            """WITH ready AS (
                   SELECT guild,eid,episode FROM academy_events.episodes
                   WHERE guild=$1 AND next_try<=$2 AND lease<=$2 AND channel<>0 AND message=0
                   ORDER BY next_try,saved_at LIMIT 1 FOR UPDATE SKIP LOCKED
               )
               UPDATE academy_events.episodes p SET token=$3,lease=$2+300
               FROM ready WHERE (p.guild,p.eid,p.episode)=(ready.guild,ready.eid,ready.episode)
               RETURNING p.*""",
            self.guild,
            now(),
            secrets.token_hex(12),
        )

    async def post_progress(self, row, receipts, *, message=None, failed=False):
        failures = row["failures"] + int(failed)
        finished = bool(message) or failed
        retry = None if message or failures >= 3 else now() + 60
        if not await self.db.pool.fetchval(
            """UPDATE academy_events.episodes
               SET receipts=$5,message=$6,failures=$7,next_try=$8,lease=$9,
                   token=CASE WHEN $9::bigint=0 THEN NULL ELSE token END
               WHERE guild=$1 AND eid=$2 AND episode=$3 AND token=$4 RETURNING eid""",
            self.guild,
            row["eid"],
            row["episode"],
            row["token"],
            dump(receipts),
            message or 0,
            failures,
            retry,
            0 if finished else now() + 300,
        ):
            raise Notice("기록 게시 담당이 변경됐어요. 잠시 뒤 결과를 확인해 주세요.")
