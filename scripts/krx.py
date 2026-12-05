"""KRX Open API(거래소 공식 일별매매정보)로 주가를 모은다. 사이트의 주가·시총·52주 최고/최저는 모두 이 자료가 기준.

- KRX는 날짜 하나를 부르면 그날 유가증권(코스피)·코스닥 전 종목 시세를 준다(수정 전 실제 가격).
- 사이트 종목만 골라 data/krx/raw/{종목코드}.json 에 [날짜, 시가, 고가, 저가, 종가, 거래량, 전일대비, 시총, 상장주식수]로 쌓는다.
- 무상증자·액면분할·감자 등은 그날 '기준가'가 전날 종가와 달라지는 것으로 알 수 있다
  (기준가 = 종가 - 전일대비). 그 비율을 거꾸로 곱해 수정주가를 만든다(네이버 등 시세 사이트와 같은 방식).
- KRX 자료는 다음 영업일 아침에 올라온다 → 오후 업데이트 때는 전 영업일 종가까지 받을 수 있다.
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data" / "krx"
RAW = BASE / "raw"
STATE = BASE / "state.json"
KEY = os.environ.get("KRX_API_KEY", "").strip()
URL = "https://data-dbg.krx.co.kr/svc/apis/sto/{}"
START = date(2014, 12, 1)            # 2015년 상장 종목부터 다루므로 그 직전부터


def _num(x):
    try:
        return int(float(str(x).replace(",", "")))
    except Exception:
        return 0


def fetch_day(d):
    """그날 코스피·코스닥 전 종목 → {종목코드: [날짜, 시, 고, 저, 종, 거래량, 전일대비, 시총, 상장주식수]}. 휴장일은 {}"""
    out, ds = {}, d.strftime("%Y%m%d")
    for ep in ("stk_bydd_trd", "ksq_bydd_trd"):
        for t in range(3):
            try:
                r = requests.get(URL.format(ep), params={"basDd": ds}, headers={"AUTH_KEY": KEY}, timeout=60)
                r.raise_for_status()
                rows = r.json().get("OutBlock_1") or []
                break
            except Exception:
                if t == 2:
                    raise
                time.sleep(2 + 3 * t)
        for x in rows:
            c = _num(x.get("TDD_CLSPRC"))
            if c <= 0:
                continue
            o = _num(x.get("TDD_OPNPRC")) or c
            out[x["ISU_CD"]] = [d.isoformat(), o, _num(x.get("TDD_HGPRC")) or c, _num(x.get("TDD_LWPRC")) or c, c,
                                _num(x.get("ACC_TRDVOL")), _num(x.get("CMPPREVDD_PRC")), _num(x.get("MKTCAP")),
                                _num(x.get("LIST_SHRS"))]
    return out


def _load(code):
    p = RAW / f"{code}.json"
    try:
        return json.loads(p.read_text("utf-8"))
    except Exception:
        return []


def _state():
    try:
        return json.loads(STATE.read_text("utf-8"))
    except Exception:
        return {}


def ready():
    return bool(_state().get("complete"))


def sync(codes, log=print, budget_min=40):
    """codes: {종목코드: 상장일(date)}. 아직 안 받은 날짜를 받아 종목별 파일에 붙인다.
    처음엔 2014-12부터 오늘까지 전부 받는다(시간이 모자라면 다음 실행에서 이어 받음).
    이미 받은 기간 안에 상장했는데 파일이 없는 종목(새로 사이트에 들어온 종목)은 그 상장일부터 따로 채운다."""
    if not KEY:
        log("KRX: 키(KRX_API_KEY) 없음 → 건너뜀")
        return False
    RAW.mkdir(parents=True, exist_ok=True)
    st = _state()
    t0 = time.time()
    today = date.today()
    cursor = date.fromisoformat(st["cursor"]) if st.get("cursor") else START - timedelta(days=1)
    have = set(st.get("codes") or [])
    late = {c: l for c, l in codes.items() if c not in have and l <= cursor}
    jobs = []
    if late:
        jobs.append(("fill", max(min(late.values()) - timedelta(days=3), START), cursor, set(late)))
    if cursor < today:
        jobs.append(("fwd", cursor + timedelta(days=1), today, set(codes)))
    for kind, lo, hi, want in jobs:
        days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
        days = [d for d in days if d.weekday() < 5]
        buf, new_cursor, stopped = {}, None, False
        for i in range(0, len(days), 40):
            if (time.time() - t0) / 60 > budget_min:
                log(f"KRX: 시간 제한 → 다음 실행에서 이어 받음({days[i]}부터)")
                stopped = True
                break
            chunk = days[i:i + 40]
            with ThreadPoolExecutor(8) as ex:
                res = list(ex.map(fetch_day, chunk))
            gap = False
            for d, rows in zip(chunk, res):
                for c in want:
                    r = rows.get(c)
                    if r:
                        buf.setdefault(c, []).append(r)
                if kind == "fwd" and not gap:
                    if rows or d <= today - timedelta(days=4):   # 자료 없음 = 휴장일(최근 며칠은 아직 미발표일 수 있어 다음에 다시)
                        new_cursor = d
                    else:
                        gap = True
            if (i // 40) % 10 == 9:                       # 400일마다 저장(중간에 끊겨도 이어 받기)
                _flush(buf, log); buf = {}
                if kind == "fwd" and new_cursor:
                    st["cursor"] = new_cursor.isoformat()
                    st["codes"] = sorted(have | want)
                    STATE.write_text(json.dumps(st, ensure_ascii=False), "utf-8")
        _flush(buf, log)
        if kind == "fill" and not stopped:
            have |= want
        if kind == "fwd":
            if new_cursor:
                st["cursor"] = new_cursor.isoformat()
            have |= want
            if not stopped:
                st["complete"] = True
        st["codes"] = sorted(have)
        STATE.write_text(json.dumps(st, ensure_ascii=False), "utf-8")
        if stopped:
            return False
    log(f"KRX: {st.get('cursor')}까지 받음({len(st.get('codes') or [])}종목, {round((time.time() - t0) / 60, 1)}분)")
    return bool(st.get("complete"))


def _flush(buf, log):
    for c, rows in buf.items():
        old = {r[0]: r for r in _load(c)}
        old.update({r[0]: r for r in rows})
        (RAW / f"{c}.json").write_text(json.dumps([old[k] for k in sorted(old)], separators=(",", ":")), "utf-8")


def raw_bars(code, since=None):
    rs = _load(code)
    return [r for r in rs if not since or r[0] >= since]


def adjusted(code, since=None):
    """수정주가 일봉 [날짜, 시, 고, 저, 종, 거래량]. 기준가(종가-전일대비)가 전날 종가와 다른 날 = 무상증자·분할·감자 등 → 그 비율을 과거에 곱함"""
    rs = raw_bars(code)
    if not rs:
        return []
    f = [1.0] * len(rs)
    for i in range(1, len(rs)):
        prev_c, c, cmp_ = rs[i - 1][4], rs[i][4], rs[i][6]
        base = c - cmp_
        if prev_c and base > 0 and base != prev_c:
            r = base / prev_c
            if abs(r - 1) > 0.002:                    # 호가 단위 반올림 수준은 무시
                f[i] = r
    out, mult = [], 1.0
    for i in range(len(rs) - 1, -1, -1):
        d, o, h, l, c, v = rs[i][:6]
        out.append([d, round(o * mult), round(h * mult), round(l * mult), round(c * mult), round(v / mult) if mult else v])
        mult *= f[i]
    out.reverse()
    return [b for b in out if not since or b[0] >= since]


def latest(code):
    rs = _load(code)
    return rs[-1] if rs else None
