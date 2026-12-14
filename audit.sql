-- Supabase SQL Editor에서 실행할 수 있는 읽기 전용 점검이다.
-- 서버별 지갑 수, 잔액 합계, 예약 합계와 불일치 수를 확인한다.
-- 원장 불일치 또는 예약 불일치가 0보다 크면 신규 입금을 중단하고 백업과 대조한다.
WITH ledger AS (
    SELECT guild, uid, sum(delta) AS total
    FROM academy_private.rp_ledger WHERE uid <> 0 GROUP BY guild, uid
), pending AS (
    SELECT guild, uid, sum(reserved) AS reserved
    FROM academy_private.rp_turns WHERE status='held' GROUP BY guild, uid
), accounts AS (
    SELECT guild, uid, balance, held, coalesce(total,0) AS total, coalesce(reserved,0) AS reserved
    FROM academy_private.rp_wallet FULL JOIN ledger USING(guild,uid)
    FULL JOIN pending USING(guild,uid)
)
SELECT guild::text AS "서버 ID", count(*) AS "지갑 수",
    sum(balance)/1000000.0 AS "총 캐시", sum(held)/1000000.0 AS "예약 캐시",
    count(*) FILTER (WHERE balance IS DISTINCT FROM total) AS "원장 불일치",
    count(*) FILTER (WHERE held IS DISTINCT FROM reserved) AS "예약 불일치"
FROM accounts GROUP BY guild;
