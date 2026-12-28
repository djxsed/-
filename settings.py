from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field, replace
from urllib.parse import quote, urlsplit, urlunsplit

from .rates import MODELS


def model_ids(value):
    value = value.strip().strip("'").strip()
    if not value:
        return tuple(MODELS)
    if value.startswith("["):
        try:
            items = json.loads(value)
        except (ValueError, RecursionError):
            return ()
        if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
            return ()
    else:
        items = value.split(",")
    return tuple(x.strip().strip("'\"").strip() for x in items if x.strip())


@dataclass(frozen=True)
class Options:
    dsn: str = field(repr=False)
    forums: dict[int, str]
    fx: int = 1500
    managers: tuple[int, ...] = ()
    bank: str = field(default="", repr=False)
    mode: str = "off"
    base_url: str = ""
    client_key: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    models: tuple[str, ...] = tuple(MODELS)
    sponsor: str = ""
    wallet_lock: str = field(default="", repr=False)

    @classmethod
    def load(cls, cfg, env=None):
        env = os.environ if env is None else env

        def get(k, default=""):
            return env.get(k, default).strip() or default

        def csv(k):
            return tuple(x.strip() for x in get(k).split(",") if x.strip())

        def snow(s):
            if not re.fullmatch(r"[0-9]{15,19}", s) or int(s) >= 2**63:
                raise ValueError("NPC 포럼 ID 및 관리자 ID를 숫자로 확인하세요.")
            return int(s)

        forums = {}
        for item in csv("NPC_FORUM_IDS"):
            i, _, label = item.partition(":")
            key = snow(i.strip())
            if key in (cfg.forum, cfg.staff, cfg.qa, cfg.guild) or key in forums:
                raise ValueError("역극 전용 포럼 ID를 각각 다르게 입력하세요.")
            forums[key] = label.strip()[:60]
        dsn = get("DATABASE_URL")
        if dsn:
            try:
                for placeholder in ("[YOUR-PASSWORD]", "[YOUR-DATABASE-PASSWORD]"):
                    if placeholder in dsn:
                        password = env.get("SUPABASE_DB_PASSWORD", "")
                        if not password:
                            raise ValueError()
                        dsn = dsn.replace(placeholder, quote(password, safe=""))
                db = urlsplit(dsn)
                if (
                    db.scheme not in ("postgres", "postgresql")
                    or not db.hostname
                    or db.fragment
                ):
                    raise ValueError()
                if db.hostname.endswith(".pooler.supabase.com"):
                    if not db.password or not db.username or "." not in db.username:
                        raise ValueError()
                # 호스트·인증서 검증은 Store.open에서 SSLContext로 강제한다.
                dsn = urlunsplit(db._replace(query=""))
            except ValueError:
                raise ValueError(
                    "DATABASE_URL과 SUPABASE_DB_PASSWORD를 확인하세요. Supabase의 Session pooler URI를 사용하세요."
                ) from None
        fx = get("NPC_KRW_PER_USD", "1500")
        if not fx.isdigit() or not 100 <= int(fx) <= 10000:
            raise ValueError("NPC_KRW_PER_USD는 1달러당 원화 기준값(정수)입니다.")
        bank = get("NPC_BANK_INFO")
        if len(bank) > 180:
            raise ValueError("NPC_BANK_INFO는 180자 이내로 입력하세요.")
        mode = get("TOSS_MODE", "off")
        client = get("TOSS_CLIENT_KEY")
        secret = get("TOSS_SECRET_KEY")
        url = (get("NPC_PUBLIC_URL") or get("RENDER_EXTERNAL_URL")).rstrip("/")
        if mode not in ("off", "live", "test"):
            raise ValueError("TOSS_MODE는 off, test, live 중 하나입니다.")
        if mode != "off" and not (
            re.fullmatch(r"https://[a-zA-Z0-9.-]+", url)
            and re.fullmatch(mode + r"_ck_[a-zA-Z0-9_-]+", client)
            and re.fullmatch(mode + r"_sk_[a-zA-Z0-9_-]+", secret)
        ):
            raise ValueError(
                "토스페이먼츠 API 개별 연동 키의 모드 및 HTTPS 주소를 확인하세요."
            )
        models = model_ids(get("NPC_MODELS"))
        if (
            not models
            or not set(models) <= set(MODELS)
            or len(set(models)) != len(models)
        ):
            raise ValueError("NPC_MODELS 허용 목록을 확인하세요.")
        sponsor = get("SPONSOR_MODEL")
        if sponsor and sponsor not in models:
            raise ValueError("SPONSOR_MODEL은 허용된 GPT 모델 하나로 지정하세요.")
        return cls(
            dsn,
            forums,
            int(fx),
            tuple(snow(x) for x in csv("NPC_MANAGER_IDS")),
            bank,
            mode,
            url,
            client,
            secret,
            models,
            sponsor,
            get("WALLET_LOCK_ID").lower(),
        )

    @classmethod
    def startup(cls, cfg, env=None):
        env = os.environ if env is None else env
        # 모델 이름 오타 하나가 이벤트 DB·지갑 보호 ID까지 초기화하지 않게 한다.
        requested = model_ids(env.get("NPC_MODELS", ""))
        allowed = tuple(dict.fromkeys(m for m in requested if m in MODELS))
        sponsor = env.get("SPONSOR_MODEL", "").strip()
        if not allowed or requested != allowed or (sponsor and sponsor not in allowed):
            logging.getLogger("academy").warning(
                "NPC_MODELS 또는 SPONSOR_MODEL 오류 · 유효한 GPT %d종만 사용",
                len(allowed),
            )
            safe = dict(
                env,
                NPC_MODELS=",".join(allowed),
                SPONSOR_MODEL=sponsor if sponsor in allowed else "",
            )
            env = safe
        try:
            return replace(cls.load(cfg, env), models=allowed)
        except ValueError as exc:
            if not cfg.openrouter_key:
                raise
            # 잘못 입력한 유료 설정으로 무료 이용이 중단되거나 지갑이 열리는 일을 막는다.
            logging.getLogger("academy").error("유료 설정 잠김 · %s", exc)
            return cls.load(cfg, {"NPC_FORUM_IDS": env.get("NPC_FORUM_IDS", "")})
