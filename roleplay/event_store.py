"""이벤트 전용 저장소. 지갑의 연결만 공유하고 장부와 지문 원문은 건드리지 않는다."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field

from ai import Notice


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
                (
                    r.retry or (0 if r.pending else min(r.deadline, self.end) + 3)
                    for r in self.rooms
                    if not r.done and r.linked
                ),
                default=0,
            )
        return None


DDL = """
CREATE SCHEMA IF NOT EXISTS academy_events;
REVOKE ALL ON SCHEMA academy_events FROM PUBLIC;
CREATE TABLE IF NOT EXISTS academy_events.settings (
    guild bigint PRIMARY KEY, body jsonb NOT NULL, rev bigint NOT NULL DEFAULT 1
);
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
            """SELECT body FROM academy_events.runs
            WHERE guild=$1 AND (state NOT IN ('closed','rejected') OR coalesce(body->>'announce','')<>'') ORDER BY eid DESC""",
            self.guild,
        )
        return [Event.load(row["body"]) for row in rows]

    async def recent_titles(self):
        rows = await self.db.pool.fetch(
            """SELECT body->>'title' AS title FROM academy_events.runs
               WHERE guild=$1 ORDER BY eid DESC LIMIT 12""",
            self.guild,
        )
        return [r["title"] for r in rows]

    async def due(self):
        rows = await self.db.pool.fetch(
            """SELECT eid FROM academy_events.runs
            WHERE guild=$1 AND wake <= $2 AND lease <= $2 ORDER BY wake LIMIT 20""",
            self.guild,
            now(),
        )
        return [r["eid"] for r in rows]

    async def create(self, e):
        async with self.db.tx() as c:
            e.eid = await c.fetchval(
                "SELECT nextval('academy_events.runs_eid_seq'::regclass)"
            )
            await c.execute(
                """INSERT INTO academy_events.runs(guild,eid,body,state,wake)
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
            "SELECT body FROM academy_events.runs WHERE guild=$1 AND eid=$2",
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
        raw = await self.db.pool.fetchval(
            """UPDATE academy_events.runs SET token=$3,lease=$4+300
            WHERE guild=$1 AND eid=$2 AND lease <= $4 RETURNING body""",
            self.guild,
            eid,
            key,
            now(),
        )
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
                        """UPDATE academy_events.runs SET lease=$4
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
                nonlocal synced
                claim_ids = (
                    tuple(r.thread for r in e.rooms) if e.holds_threads() else ()
                )
                async with self.db.tx() as c:
                    ok = await c.fetchval(
                        """UPDATE academy_events.runs SET body=$4,state=$5,wake=$6,lease=$7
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
                    if synced != claim_ids:
                        await self._rooms(c, e)
                    if summary:
                        await c.execute(
                            """INSERT INTO academy_events.episodes(guild,eid,episode,summary,notes)
                            VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING""",
                            self.guild,
                            eid,
                            e.episode,
                            e.last,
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

                synced = claim_ids

            yield e, save
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
            await self.db.pool.execute(
                """UPDATE academy_events.runs SET token=NULL,lease=0
                WHERE guild=$1 AND eid=$2 AND token=$3""",
                self.guild,
                eid,
                key,
            )

    async def summary(self, eid, episode):
        return await self.db.pool.fetchrow(
            """SELECT episode,summary,notes FROM academy_events.episodes
            WHERE guild=$1 AND eid=$2 AND ($3::int IS NULL OR episode=$3)
            ORDER BY episode DESC LIMIT 1""",
            self.guild,
            eid,
            episode,
        )
