"""
공모주 투자 Insight - 데이터 자동 수집 스크립트
GitHub Actions가 평일 장 마감 후 자동으로 실행합니다. (직접 건드릴 필요 없음)

 1) KIND(한국거래소): 최근 5년 코스닥 신규상장 목록 (화면엔 2년, 5년치는 확률 계산용)
 2) 38커뮤니케이션: 공모가 / 수요예측 결과(기관경쟁률·의무보유확약·주관사)
    - 못 찾은 공모가는 data/offer_prices.csv 에 적으면 그 값이 우선
 3) 네이버 금융: 일봉, 시가총액·PER 등 참고지표
 4) DART(OpenDART 키가 있을 때): 유통가능물량, 사업의 내용, 공모 구조, 최근 공시
 5) Claude API(키가 있을 때): 사업 내용 3~4문단 요약
 6) 과거 유사 사례 기반 '3개월 뒤 수익 확률'
"""
import csv
import io
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import requests.adapters
import urllib3

urllib3.disable_warnings()

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib          # noqa: E402
import kind as kindlib          # noqa: E402
import pipeline as pipelib      # noqa: E402
import valuation               # noqa: E402
import krx                     # noqa: E402
from model import SimilarCaseModel, features  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PRICES = DATA / "prices"
DETAIL = DATA / "detail"
KST = ZoneInfo("Asia/Seoul")
SINCE = date(2015, 1, 1)   # 이 날짜 이후 상장(코스피·코스닥 직상장·스팩합병)
HEAVY_DAYS = 730           # 증권신고서까지 읽는 기간(최근 2년 상장 + 공모 진행 중)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
DART_KEY = os.environ.get("DART_API_KEY", "").strip()
CLAUDE_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
MAX_AI_PER_RUN = 300
SUMMARY_VER = 2       # 사업 요약 형식 버전. 올리면 AI 요약을 새 형식으로 다시 만듦
PARSE_VER = 10        # 증권신고서 해석 방식 버전. 올리면 이미 읽은 문서도 한 번 다시 읽음(AI 요약은 유지)
DART_BUDGET_MIN = 40   # (참고용) 아래 시각 기준으로 제한
# GitHub 실행 시간 제한(90분) 안에 반드시 저장까지 끝내도록 '실행 시작부터 몇 분째'로 단계를 끊는다.
DOC_UNTIL_MIN = 45     # 이때까지만 증권신고서 새로 읽기(남은 건 다음 실행 때 이어서)
LIGHT_UNTIL_MIN = 62   # 이때까지만 공시목록·실적 갱신
ENRICH_UNTIL_MIN = 72  # 이때까지만 공모 진행 회사 신고서 읽기(넘으면 지난번 값 재사용)
RUN_START = time.time()
KRX_ON = False         # 주가는 KRX Open API(거래소 공식) 기준. main()에서 KRX 자료가 다 모였으면 True


def mins():
    return (time.time() - RUN_START) / 60


def log(*a):
    print(*a, flush=True)


def norm(name: str) -> str:
    s = str(name)
    s = re.sub(r"\((유가|코스닥|코넥스|주|구\s*[^)]*)\)", "", s)
    s = s.replace("㈜", "").replace("주식회사", "")
    s = re.sub(r"[\s\.\-·]", "", s)
    return s.lower()


def is_spac(name: str) -> bool:
    """스팩 이름: '…스팩25호', '…제12호스팩', '…기업인수목적…', '케이프이에스제4호'(KIND 신규상장 목록은 '기업인수목적'을 떼고 줌).
       '아인스팩씨엔에스'처럼 회사명 속 글자는 제외"""
    n = re.sub(r"\s+", "", str(name))
    return "기업인수목적" in n or bool(re.search(r"스팩(?:\d+호)?$|스팩\d+호|스팩제?\d+호|제\d+호$", n))


def first_date(s):
    m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", str(s))
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def ratio(s):
    """'1,234.56:1' → 1234.56 (콜론 뒤 '1'을 붙여 읽지 않도록)"""
    return num(str(s).split(":")[0])


def num(s):
    v = pd.to_numeric(re.sub(r"[^\d.\-]", "", str(s)) or "x", errors="coerce")
    return None if pd.isna(v) else float(v)


# ---------------------------------------------------------------- 1. KIND
SPAC_NOW = {}   # 지금 상장돼 있는 스팩: 이름 → (종목코드, 시장)

# ---------------------------------------------------------------- 스팩 자체 상장: 상장 중 / 합병상장 / 상장폐지
_SPAC_ROMAN = (("엔에이치", "nh"), ("케이비", "kb"), ("에스케이", "sk"), ("아이비케이", "ibk"), ("디비", "db"), ("비엔케이", "bnk"),
               ("아이엠", "im"), ("케이티비", "ktb"), ("엘에스", "ls"), ("에이치엠씨", "hmc"), ("케이씨", "kc"), ("유비에스", "ubs"))


def spac_key(name):
    """스팩 이름 비교용 키: 'NH스팩29호' = '엔에이치기업인수목적29호 주식회사' = 'nh29호'"""
    n = re.sub(r"\s+", "", str(name or "")).lower()
    for a, b in (("주식회사", ""), ("(주)", ""), ("㈜", ""), ("기업인수목적회사", ""), ("기업인수목적", ""), ("스팩", ""), ("spac", "")):
        n = n.replace(a, b)
    for a, b in _SPAC_ROMAN:
        n = n.replace(a, b)
    return re.sub(r"제(?=\d)", "", n)


def spac_merge_links(items, dt):
    """스팩합병으로 상장한 회사마다 DART '증권신고서 주요정보(합병)'의 당사회사에서 스팩 이름을 찾아 둔다
       → {스팩키: {"spac": 원래 이름, "target": 합병 상장 회사, "date": 합병상장일, "type": 존속/소멸}} (data/spac_links.json 에 저장, 한 번 찾은 건 다시 안 부름)"""
    path = DATA / "spac_links.json"
    cache = json.loads(path.read_text("utf-8")) if path.exists() else {}
    new = 0
    for it in items:
        if not it.get("spac") or not it.get("code") or it["code"] in cache:
            continue
        try:
            ld = it["listed"] if isinstance(it["listed"], date) else date.fromisoformat(str(it["listed"])[:10])
            cc = dt.corp_code(it["code"]) or dt.corp_by_name(it["name"])
            j = dt._get("mgRs.json", corp_code=cc, bgn_de=(ld - timedelta(days=450)).strftime("%Y%m%d"),
                        end_de=ld.strftime("%Y%m%d")).json() if cc else {}
            names = []
            for g in j.get("group") or []:
                if "당사회사" in g.get("title", ""):
                    for x in g.get("list") or []:
                        nm_ = re.sub(r"\s+", "", str(x.get("cmpnm") or ""))
                        if ("기업인수목적" in nm_ or "스팩" in nm_) and nm_ not in names:
                            names.append(nm_)
            cache[it["code"]] = {"spacs": names, "target": it["name"], "date": str(it["listed"])[:10], "type": it.get("listType")}
            new += 1
        except Exception as e:
            log(f"  - {it['name']} 스팩 합병 정보 실패: {e}")
    if new:
        path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), "utf-8")
    out = {}
    for v in cache.values():
        for sn in v.get("spacs") or []:
            out[spac_key(sn)] = {"spac": sn, "target": v["target"], "date": v["date"], "type": v.get("type")}
    log(f"[스팩 합병 연결] 합병상장 {sum(1 for v in cache.values() if v.get('spacs'))}건에서 스팩 {len(out)}개 확인(이번에 새로 조회 {new}건)")
    return out


def spac_status(rows, links, today, dl=None):
    """상장 중: 지금 상장법인 목록에 있음
       합병상장: KIND 상장폐지 사유가 '피흡수합병(스팩소멸합병)' 이거나, 폐지 목록에 없는데 상장도 안 돼 있음(스팩이 존속법인 → 회사 이름이 바뀜)
       상장폐지: 그 밖의 폐지 사유(합병 기한 안에 상장예비심사를 못 내 관리종목 → 폐지 등)
       합병 대상 회사·합병상장일은 DART 합병 신고서의 당사회사로 연결"""
    def pick(d, k):
        if not d:
            return None
        if k in d:
            return d[k]
        num_ = re.findall(r"\d+", k)                # 이름 표기가 조금 달라도 호수가 같고 앞 두 글자가 같은 게 하나뿐이면 같은 스팩
        cand = [v for kk, v in d.items() if num_ and re.findall(r"\d+", kk) == num_ and kk[:2] == k[:2]]
        return cand[0] if len(cand) == 1 else None
    for x in rows:
        m = SPAC_NOW.get(norm(x["name"]))
        k = spac_key(x["name"])
        lk, dd = pick(links, k), pick(dl, k)
        x["code"] = m[0] if m else None
        x["market"] = x.get("market") or (m[1] if m else None)
        x["offer"] = x.get("offer") or SPAC_BASE        # KIND 공모 현황에 공모가가 비어 있어도 스팩은 2,000원
        for f in ("mergeTarget", "mergeDate", "mergeType", "delistDate", "delistReason"):
            x.pop(f, None)
        if m:
            x["status"] = "상장 중"
        elif dd and not re.search(r"피흡수합병|소멸합병", dd[1]):
            x.update({"status": "상장폐지", "delistDate": dd[0], "delistReason": dd[1]})
        elif dd or dl is not None or lk:
            x["status"] = "합병상장"
            if dd:
                x["delistDate"] = dd[0]
            if lk:
                x.update({"mergeTarget": lk["target"], "mergeDate": lk["date"], "mergeType": lk.get("type")})
            elif not dd:
                x["mergeType"] = "스팩 존속합병(사명 변경)"
        else:
            x["status"] = "확인 필요"              # KIND 폐지 목록·DART 연결 둘 다 실패
    c = {}
    for x in rows:
        c[x["status"]] = c.get(x["status"], 0) + 1
    log(f"[스팩 상장완료] {len(rows)}건 · " + " · ".join(f"{k} {v}" for k, v in c.items()))



def fetch_listings(since: date) -> pd.DataFrame:
    frames = []
    for mt, label in (("stockMkt", "코스피"), ("kosdaqMkt", "코스닥")):
        # KIND가 가끔 403·연결 끊김을 돌려줌 → 쉬었다 다시(그대로 끝나면 그날 업데이트가 통째로 빠짐)
        # 2026-12-15 13:00 실행: 3분 동안 4번 모두 403 → 업데이트 없이 끝남. 403은 몇 분씩 이어지기도 해서 간격을 늘려 약 11분까지 기다림
        waits = (30, 60, 90, 180, 300)
        for k in range(len(waits) + 1):
            try:
                r = requests.get("https://kind.krx.co.kr/corpgeneral/corpList.do",
                                 params={"method": "download", "searchType": "13", "marketType": mt},
                                 headers=UA, timeout=60)
                r.raise_for_status()
                break
            except Exception as e:
                if k == len(waits):
                    raise
                log(f"[KIND] 목록 다시 시도({k + 1}/{len(waits)}): {e}")
                time.sleep(waits[k])
        df = pd.read_html(io.StringIO(r.content.decode("euc-kr", errors="ignore")), header=0)[0]
        df["market"] = label
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset=["종목코드"]) if "종목코드" in df.columns else df   # 같은 종목이 두 번 오는 경우
    df = df.rename(columns={"회사명": "name", "종목코드": "code", "업종": "sector",
                            "주요제품": "product", "상장일": "listed"})
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["listed"] = pd.to_datetime(df["listed"], errors="coerce").dt.date
    df = df[df["listed"].notna()]
    global SPAC_NOW
    SPAC_NOW = {norm(r["name"]): (r["code"], r["market"]) for _, r in df[df["name"].astype(str).map(is_spac)].iterrows()}
    df = df[~df["name"].astype(str).map(is_spac)]
    if since:
        df = df[df["listed"] >= since]
    log(f"[KIND] {since or '전체'} 상장(스팩 제외): {len(df)}개")
    return df[["code", "name", "sector", "product", "listed", "market"]].sort_values("listed", ascending=False).reset_index(drop=True)


NAME_FIX = {"0158S0": "엘리스그룹"}
# 외국 기업: KIND 신규상장 목록의 회사코드(SGP070 등)와 실제 종목코드가 달라 시세를 못 받던 곳 → 시세는 실제 종목코드로 받는다
ALT_NAME = {"SGP070": "프레스티지바이오파마", "JPN100": "에스앤케이"}   # 38·공모 목록에서 쓰는 이름
# 38에 상장일 시초가가 없어 수정주가 비율을 못 구한 종목: 신문에 난 그때 주가·호가 단위로 확인한 비율(무상증자·액면분할)
ADJ_FIX = {"255220": 0.25, "289080": 0.5, "241520": 0.67, "138250": 0.1}
PRICE_CODE = {"SGP070": "950210", "USA120": "950160", "HKG390": "950190", "JPN100": "950180", "CYM160": "900280"}


def is_reit(name):
    """리츠(부동산투자회사) 이름: '…리츠', '이리츠코크렙' 등. '블리츠웨이'처럼 이름 속 글자는 제외"""
    return bool(re.search(r"(?<![블플])리츠", str(name or "")))


def ipo_filter(listings, listings_all=None):
    """KIND 신규상장기업 목록으로 공모 상장만 남기고 상장유형·주선인을 붙인다(실패하면 그대로)
       · 이름이 바뀐 회사(캐리소프트 → 캐리)도 놓치지 않게 회사코드(앞 5자리)로도 맞춤
       · 상장 뒤 상장폐지된 회사(셀리버리 등)는 현재 상장법인목록에 없으므로 신규상장 목록에서 찾아 '상장폐지'로 추가"""
    try:
        parts = []
        for m, label in (("1", "코스피"), ("2", "코스닥")):
            d = kindlib.listing_companies(m, SINCE.isoformat())
            d["market"] = label
            parts.append(d)
        lc = pd.concat(parts, ignore_index=True)
    except Exception as e:
        log(f"[KIND 신규상장] 실패 → 상장법인목록 그대로 사용: {e}")
        listings["listType"] = None
        return listings
    if not len(lc):
        listings["listType"] = None
        return listings
    c5 = lambda c: str(c or "").strip()[:5]
    info, info_c = {}, {}
    for _, r in lc.iterrows():
        v = (str(r.get("상장유형") or ""), str(r.get("상장주선인") or ""), str(r.get("회사명") or "").strip())
        info.setdefault(pipelib.norm(r["회사명"]), v)
        if c5(r.get("회사코드")):
            info_c.setdefault(c5(r.get("회사코드")), v)
    def hit(n, code):
        return info_c.get(c5(code)) or info.get(pipelib.norm(n))
    keep = [bool(hit(n, c)) for n, c in zip(listings["name"], listings["code"])]
    out = listings[keep].copy()
    out["listType"] = [(hit(n, c) or ("", ""))[0] or None for n, c in zip(out["name"], out["code"])]
    # 상장 당시 이름(캐리소프트·빅히트처럼 지금 이름과 다르면): 38·KIND 공모 목록은 그때 이름이라 공모가 찾기에 씀
    out["altName"] = [((hit(n, c) or ("", "", ""))[2] if pipelib.norm((hit(n, c) or ("", "", ""))[2]) != pipelib.norm(n) else None)
                      for n, c in zip(out["name"], out["code"])]
    out["delisted"] = False
    # ---- 상장폐지된 공모 상장 회사
    try:
        base = listings_all if listings_all is not None else listings
        alive_c = {c5(c) for c in base["code"]}
        alive_n = {pipelib.norm(n) for n in base["name"]}
        rows = []
        for _, r in lc.iterrows():
            nm, cc = str(r["회사명"]).strip(), c5(r.get("회사코드"))
            if not cc or cc in alive_c or pipelib.norm(nm) in alive_n or is_spac(nm):
                continue
            lt = str(r.get("상장유형") or "")
            sec = str(r.get("증권구분") or "")
            if "재상장" in lt or ("이전" in lt and r["market"] == "코스피") or (sec and "주권" not in sec and "주식" not in sec and sec not in ("0", "")):
                continue
            ld = pd.to_datetime(r.get("상장일"), errors="coerce")
            if pd.isna(ld) or ld.date() < SINCE:
                continue
            code_ = cc + "0" if len(cc) == 5 else cc
            live = c5(PRICE_CODE[code_]) in alive_c if code_ in PRICE_CODE else False   # 외국 기업: 실제 종목코드로 아직 거래 중
            rows.append({"code": code_, "name": nm, "sector": r.get("업종"), "product": None,
                         "listed": ld.date(), "market": r["market"], "listType": lt or None, "delisted": not live})
        if rows:
            dl = pd.DataFrame(rows).drop_duplicates(subset=["code"])
            out = pd.concat([out, dl], ignore_index=True)
            log(f"[상장폐지] 신규상장 목록에만 있는 회사 {len(dl)}개 추가")
    except Exception as e:
        log(f"[상장폐지] 추가 실패(건너뜀): {e}")
    lt = out["listType"].fillna("")
    out = out[~lt.str.contains("재상장") & ~(lt.str.contains("이전") & (out["market"] == "코스피"))]
    out = out[~out["name"].map(is_reit)]                       # 리츠(부동산투자회사)는 제외
    log(f"[KIND 신규상장] {len(lc)}건 → 공모 상장 {len(out)}개 (분할·재상장 등 제외)")
    return out.sort_values("listed", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------- 1-2. 스팩합병 상장
SPAC_BASE = 2000      # 스팩 공모가·합병가액(2015년 이후 스팩은 모두 2,000원)


def spac_targets(inv_df, listings_all, kml=None):
    """스팩합병 상장 회사 목록
       1순위: KIND 합병상장기업현황(SPAC 존속·소멸합병) — 합병상장일을 그대로 씀
       2순위(KIND 합병상장 목록을 못 받았을 때): 예비심사 목록의 '스팩 … 합병' + '상장 승인'"""
    by, by5 = {}, {}
    for _, r in listings_all.iterrows():
        by.setdefault(norm(str(r["name"])), r)
        by5.setdefault(str(r["code"])[:5], r)
    inv = {}
    if inv_df is not None and len(inv_df):
        for _, r in inv_df.iterrows():
            if "스팩" in str(r.get("listType") or ""):
                inv[norm(str(r.get("name") or ""))] = r
    if kml is not None and len(kml) and "mergeDate" in kml.columns:
        out, seen = [], set()
        for _, r in kml.iterrows():
            md = first_date(r.get("mergeDate"))
            if not md:
                continue
            kc = re.sub(r"\D", "", str(r.get("kindCode") or ""))
            row = by.get(norm(str(r.get("name") or "")))
            if row is None and kc:
                row = by5.get(kc[:5])
            if row is None or row["code"] in seen:
                continue
            seen.add(row["code"])
            iv = inv.get(norm(str(r.get("name") or "")))
            iv = {} if iv is None else iv.to_dict()
            lt = str(r.get("listType") or "").replace("SPAC", "스팩").strip() or "스팩합병"
            out.append({"code": row["code"], "name": str(row["name"]), "sector": row["sector"], "product": row["product"],
                        "kindListed": row["listed"], "market": row["market"], "listType": lt,
                        "kindMergeDate": md.isoformat(),
                        "applied": first_date(iv.get("applied")),
                        "resultDate": first_date(iv.get("resultDate")),
                        "uw": str(r.get("uw") or "") or None})
        return out
    if inv_df is None or not len(inv_df):
        return []
    by = {}
    for _, r in listings_all.iterrows():
        by.setdefault(norm(str(r["name"])), r)
    out, seen = [], set()
    for _, r in inv_df.iterrows():
        lt = str(r.get("listType") or "")
        res = str(r.get("result") or "").replace(" ", "")
        if "스팩" not in lt or res != "상장승인":
            continue
        row = by.get(norm(str(r.get("name") or "")))
        if row is None or row["code"] in seen:
            continue
        seen.add(row["code"])
        out.append({"code": row["code"], "name": str(row["name"]), "sector": row["sector"], "product": row["product"],
                    "kindListed": row["listed"], "market": row["market"], "listType": lt.strip(),
                    "applied": first_date(r.get("applied")), "resultDate": first_date(r.get("resultDate")),
                    "uw": str(r.get("uw") or "") or None})
    return out


def _snap(ratio):
    for v in (1, 2, 3, 4, 5, 10, 20, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10, 1 / 20, 2.5, 0.4):
        if abs(ratio / v - 1) < 0.12:
            return v
    return 1.0


def merge_point(bars, sp):
    """합병 신주 상장일 찾기
       · 소멸합병(회사가 새로 상장): 상장법인목록(KIND)의 상장일
       · 존속합병(스팩이 이름을 바꿔 계속 상장): 상장 승인 뒤 '합병 매매정지'가 풀린 첫 거래일
         네이버 일봉은 정지 기간에도 거래량 0인 봉을 채워 넣으므로, 거래량 0이 3일 이상 이어진 구간(또는 14일+ 공백)을 정지로 본다.
         (2025년 추석처럼 연휴로 생긴 공백은 거래량 0 봉이 없어 정지로 보지 않음)"""
    if not bars:
        return None, 1.0
    ap = sp.get("applied") or sp.get("resultDate")
    if "소멸" in sp["listType"] or (ap and sp["kindListed"] >= ap - timedelta(days=30)):
        d0 = sp["kindListed"].isoformat()
        b = next((x for x in bars if x[0] >= d0), None)
        return (b[0] if b else None), 1.0
    start = sp.get("resultDate") or ap or date(2000, 1, 1)
    lo, hi = (start - timedelta(days=20)).isoformat(), (start + timedelta(days=300)).isoformat()
    k, i = None, 1
    while i < len(bars):
        if not (lo <= bars[i][0] <= hi):
            i += 1
            continue
        if bars[i][5] == 0:                                   # 거래량 0 구간
            j = i
            while j < len(bars) and bars[j][5] == 0:
                j += 1
            if j - i >= 3 and j < len(bars):
                k = j
                break
            i = j
            continue
        if (date.fromisoformat(bars[i][0]) - date.fromisoformat(bars[i - 1][0])).days >= 14:
            k = i
            break
        i += 1
    if k is None:
        return None, 1.0
    early = sorted(b[4] for b in bars[:10])            # 스팩 상장 초기 가격 ≈ 2,000원(수정주가 비율 추정)
    adj = _snap(early[len(early) // 2] / SPAC_BASE) if early else 1.0
    return bars[k][0], adj


def listing_date_doc(text, after):
    """합병 증권신고서의 '(합병)신주 상장예정일 / 상장 예정일'"""
    f = re.sub(r"\s+", " ", dartlib.strip_tags(text[:3000000]))
    for m in re.finditer(r"상장\s*예정\s*일[^0-9]{0,30}(20\d{2})\s*[년.\-/]\s*(\d{1,2})\s*[월.\-/]\s*(\d{1,2})", f):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if after and d >= after:
            return d
    return None


def add_products(pipe, inv_df, limit=250):
    """심사중·심사승인·수요예측·청약 행에 KIND 회사개요의 '주요제품'을 붙인다(한 번 읽으면 data/kind_corp.json 에 보관)"""
    cp = DATA / "kind_corp.json"
    try:
        cache = json.loads(cp.read_text("utf-8")) if cp.exists() else {}
    except Exception:
        cache = {}
    by_name = {}
    if inv_df is not None and len(inv_df):
        for _, r in inv_df.iterrows():
            nm_, kc = r.get("name"), r.get("kindCode")
            if isinstance(nm_, str) and isinstance(kc, str) and kc:
                key = pipelib.norm(nm_)
                if key not in by_name or str(r.get("applied") or "") > by_name[key][1]:
                    by_name[key] = (kc, str(r.get("applied") or ""))
    rows = [x for s in ("review", "approved", "offering") for x in pipe.get(s, [])]
    n_new = 0
    for x in rows:
        kc = x.get("kindCode") or (by_name.get(pipelib.norm(x.get("name") or "")) or (None,))[0]
        if not kc:
            continue
        c = cache.get(kc)
        if c is None and n_new < limit and mins() < 85:
            try:
                d = kindlib.corp_detail(kc)
                c = cache[kc] = {"product": d.get("주요제품") or None, "sector": d.get("업종") or None,
                                 "name": d.get("회사명") or x.get("name"), "at": date.today().isoformat()}
                n_new += 1
                time.sleep(0.3)
            except Exception as e:
                log(f"  - {x.get('name')} 주요제품 실패: {e}")
                continue
        if c:
            x["product"] = x.get("product") or c.get("product")
            x["sector"] = x.get("sector") or c.get("sector")
    cp.write_text(json.dumps(cache, ensure_ascii=False, indent=0), "utf-8")
    log(f"[주요제품] 새로 읽음 {n_new}개 · 보관 {len(cache)}개")


def fill_result_dates(pipe, limit=80):
    """KIND 목록에 결정일이 비어 있는 심사 결과(철회·미승인 등)는 예비심사 상세의 '심사결과'
    (예: '심사철회 (2025년 06월 17일)')에서 날짜를 읽어 채운다. 읽은 값은 data/kind_corp.json 에 보관."""
    cp = DATA / "kind_corp.json"
    try:
        cache = json.loads(cp.read_text("utf-8")) if cp.exists() else {}
    except Exception:
        cache = {}
    rows = [x for s in ("withdrawn", "approved", "review") for x in pipe.get(s, [])
            if isinstance(x, dict) and not x.get("resultDate") and x.get("kindCode")
            and x.get("result") and x.get("result") != "청구서 접수"]
    n_new, filled = 0, []
    for x in rows:
        kc = x["kindCode"]
        c = cache.get(kc) or {}
        if "resultText" not in c and n_new < limit and mins() < 88:
            try:
                d = kindlib.corp_detail(kc)
                c = cache[kc] = {**c, "resultText": d.get("심사결과") or "", "name": c.get("name") or d.get("회사명") or x.get("name"),
                                 "at": date.today().isoformat()}
                n_new += 1
                time.sleep(0.3)
            except Exception as e:
                log(f"  - {x.get('name')} 심사결과 상세 실패: {e}")
                continue
        m = re.search(r"(\d{4})\s*[년.-]\s*(\d{1,2})\s*[월.-]\s*(\d{1,2})", c.get("resultText") or "")
        if m:
            x["resultDate"] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            x["resultDateSrc"] = "KIND 상세"
            filled.append(x.get("name"))
    for s in ("withdrawn", "approved"):
        (pipe.get(s) or []).sort(key=lambda x: x.get("resultDate") or "", reverse=True)
    cp.write_text(json.dumps(cache, ensure_ascii=False, indent=0), "utf-8")
    log(f"[심사결과일] 비어 있던 {len(rows)}건 중 {len(filled)}건 채움(새로 읽음 {n_new}): {filled[:10]}")


def sane_band(b):
    """희망밴드 숫자가 온전한지: [하단, 상단], 100원 이상, 하단 < 상단 ≤ 하단 × 2 (닷밀 [1100, 13000]·[6000, 0]·[32000, 32000] 같은 깨진 값 제외)"""
    return (isinstance(b, (list, tuple)) and len(b) == 2 and all(isinstance(x, (int, float)) and x for x in b)
            and 100 <= b[0] < b[1] <= b[0] * 2)


def fixed_fee(it, oa, rate):
    """'인수금액의 X%와 Y원 중 큰 금액' 같은 정액(최저) 수수료: 신고서 금액이 1천만원 단위로 딱 떨어지고,
    공모금액×수수료율보다 크며(15% 이내), 희망밴드 기준 공모금액×수수료율로도 설명되지 않으면 그 금액이 맞다."""
    b, os_ = it.get("band"), it.get("offerShares")
    for v in (it.get("uwFeeAmtDoc"), it.get("uwFee")):
        if not v or v % 10_000_000 or v <= oa * rate / 100 or v / oa > 0.15:
            continue
        if b and os_ and any(abs(v / (p * os_ * rate / 100) - 1) < 0.05 for p in b if p):
            continue                                                    # 밴드 가격 기준 금액일 뿐
        return v
    return None


def quality_pass(items, log=print):
    """매 실행 끝에 숫자 점검: 말이 안 되는 값은 고치거나 비우고 data/debug/quality.json 에 기록"""
    fixes, flags = [], []
    fx = lambda it, what, old, new: fixes.append({"name": it["name"], "listed": it["listed"], "what": what, "old": old, "new": new})
    def _tail(it):
        """4) 그 밖에 이상해 보이는 값(밴드는 기록만, 범위 밖 값은 비움)"""
        o, b = it.get("offer"), it.get("band")
        if o and b and (o < b[0] * 0.6 or o > b[1] * 1.5):
            flags.append({"name": it["name"], "listed": it["listed"], "what": "공모가가 밴드와 동떨어짐", "v": [o, b]})
        fl = it.get("floatAtListing")
        if fl is not None and not (3 <= fl <= 100):
            fx(it, "유통가능물량", fl, None); it["floatAtListing"] = None
        vm = it.get("valMult")
        if vm and not (0.3 <= vm <= 300):
            fx(it, "적용 배수", vm, None); it["valMult"] = None
        d = it.get("discOffer")
        if d is not None and not (-30 <= d <= 80):
            fx(it, "공모할인율", d, None); it["discOffer"] = None
    for it in items:
        spac = bool(it.get("spac"))
        b = it.get("band")
        if b is not None and not (isinstance(b, list) and len(b) == 2 and all(isinstance(x, (int, float)) for x in b)
                                  and 100 <= b[0] <= b[1] <= b[0] * 2):
            # 밴드 숫자가 깨진 경우(예: 6,200~7,700 → [6200, 700], [6000, 0]): 주당 평가가액 × (1 − 할인율)로 다시 계산해
            # 한쪽 끝이 원래 값과 맞으면 그 값으로, 아니면 비움(틀린 밴드로 '밴드 상단 초과' 같은 판정이 나오지 않게)
            fv_, db_ = it.get("fairValue"), it.get("discBand")
            nb = None
            if fv_ and db_ and len(db_) == 2:
                cand = sorted(int(round(fv_ * (1 - d_ / 100) / 50) * 50) for d_ in db_)
                if (100 <= cand[0] <= cand[1] <= cand[0] * 2 and isinstance(b, list) and b
                        and any(isinstance(x, (int, float)) and x and abs(x / c_ - 1) < 0.01 for x in b for c_ in cand)):
                    nb = cand
            fx(it, "희망밴드(숫자 깨짐)", b, nb)
            it["band"] = b = nb
            it["bandPos"] = band_pos(it.get("offer"), nb) if it.get("offer") else None
        b0 = it.get("band") if isinstance(it.get("band"), list) else None
        fee_base = it.pop("_feeBase", None)                             # 주요정보의 인수금액(인수대가와 같은 기준, 보통 희망가 하단)
        ud = it.pop("_uwDet", None) or []                               # 인수인별 (인수금액, 수수료)
        uw_final = it.pop("_uwFinal", None)                             # uwFeeAmtDoc 이 정정 후·확정 공모가 기준 인수대가 합계인지
        o, oa = it.get("offer"), it.get("offerAmount")
        os_, ts = it.get("offerShares"), it.get("totalShares")
        # 1) 공모주식수가 상장예정주식수보다 크거나 80% 넘으면 잘못 읽은 것
        if os_ and ts and (os_ > ts or os_ / ts > 0.8):
            k = os_ / 1000
            if 0.03 <= k / ts <= 0.8 and k == int(k):                   # 단위 착오(천 배) → 1/1000
                fx(it, "공모주식수(단위)", os_, int(k)); it["offerShares"] = os_ = int(k)
                if o and oa and abs(oa / (o * os_ * 1000) - 1) < 0.03:
                    fx(it, "공모금액(단위)", oa, o * os_); it["offerAmount"] = oa = o * os_
            elif o and oa and abs(oa / (o * os_) - 1) < 0.03:            # 공모주식수·공모금액은 서로 맞음 → 상장예정주식수가 틀림
                fx(it, "상장예정주식수", ts, None); it["totalShares"] = ts = None
                if it.get("marcapAtOffer"):
                    fx(it, "공모시총", it["marcapAtOffer"], None); it["marcapAtOffer"] = None
            else:
                fx(it, "공모주식수", os_, None); it["offerShares"] = os_ = None
                if o and oa and oa > o * ts:
                    fx(it, "공모금액", oa, None); it["offerAmount"] = oa = None
        # 2) 공모금액 ≠ 공모가 × 공모주식수(15% 넘게 차이) → 곱으로
        if o and os_ and oa and abs(oa / (o * os_) - 1) > 0.15 and not spac:
            new = round(o * os_); fx(it, "공모금액", oa, new); it["offerAmount"] = oa = new
        if not spac and o and ts and it.get("marcapAtOffer") and oa and it["marcapAtOffer"] < oa:
            new = round(o * ts); fx(it, "공모시총", it["marcapAtOffer"], new); it["marcapAtOffer"] = new
        # 3) 인수수수료: 스팩합병·공모 없는 이전상장은 표시 안 함. 금액은 공모금액 대비 비율이 말이 되는 값만
        fee_keys = ("uwFee", "uwFeeAmtDoc", "uwFeeRate", "uwFeeRateDoc", "perfFeeRate", "uwPerfFee")
        if spac or not oa:
            if any(it.get(k) for k in fee_keys):
                fx(it, "인수수수료(공모 없음)", it.get("uwFeeAmtDoc") or it.get("uwFee"), None)
            for k in fee_keys:
                it[k] = None
            continue
        rd = it.get("uwFeeRateDoc")
        if rd is not None and not (0.2 <= rd <= 10):
            fx(it, "수수료율(신고서)", rd, None); it["uwFeeRateDoc"] = rd = None
        # 수수료율을 표의 다른 숫자(공동주관사 1건의 비율, 성과수수료 등)로 잘못 읽은 경우:
        # 인수인별 표(인수금액·수수료)의 비율이 신고서 금액을 설명하는데 읽은 수수료율과는 동떨어지면 수수료율을 버리고 표 비율을 쓴다
        # (파두 1.0% → 표 3.0%, 제테마 1.0% → 4.5%·3.5%, 코스메카코리아 0.4% → 2.0%). 정액(1천만원 단위) 금액은 최저 수수료일 수 있어 그대로 둠
        amt_doc = it.get("uwFeeAmtDoc")
        if rd and ud and amt_doc and amt_doc % 10_000_000:
            ua, uf = sum(a for a, _ in ud), sum(f for _, f in ud)
            r_det = uf / ua * 100
            rr = [f / a * 100 for a, f in ud]
            same = max(rr) - min(rr) <= 0.1 * r_det
            if 0.5 <= r_det <= 10 and not (0.6 <= rd / r_det <= 1.67) and (
                    abs(amt_doc / uf - 1) <= 0.02 or (same and abs(amt_doc / oa * 100 / r_det - 1) <= 0.1)):
                fx(it, "수수료율(신고서, 인수인별 표와 다름)", rd, None)
                it["uwFeeRateDoc"] = rd = None
                it["uwFeeRate"] = round(r_det, 2)
        amt_doc = it.get("uwFeeAmtDoc")
        if rd and ud and amt_doc and oa and not amt_doc % 10_000_000 and rd * oa / 100 < amt_doc * 0.2:
            # 정액(최저) 수수료라도 신고서 수수료율로 본 금액이 정액의 1/5도 안 되면 그 수수료율은 다른 숫자를 읽은 것
            # (하나에어로 0.4% × 251억 = 1억 vs 인수인별 표·신고서 정액 8.5억). 보통 최저 수수료는 수수료율 금액의 2~4배 이내
            ua, uf = sum(a for a, _ in ud), sum(f for _, f in ud)
            if uf and abs(amt_doc / uf - 1) <= 0.02:
                fx(it, "수수료율(신고서, 정액 수수료와 동떨어짐)", rd, None)
                it["uwFeeRateDoc"] = rd = None
                it["uwFeeRate"] = round(amt_doc / oa * 100, 2)
        if uw_final and amt_doc and oa and rd and ud and not (0.6 <= rd / (amt_doc / oa * 100) <= 1.67):
            # 확정 합계 비율이 인수인별 표 전체 비율(모든 인수인 합계 ÷ 인수금액 합계)과 10% 안에서 맞으면 합계는 온전한 값 →
            # 동떨어진 쪽은 신고서 수수료율(다른 숫자를 읽음) (파라택시스코리아 10.0% vs 표 5.1%·확정 5.1%, 이루다 5.0% vs 2.7%·2.5%)
            ua, uf = sum(a for a, _ in ud), sum(f for _, f in ud)
            r_det = uf / ua * 100 if ua else 0
            if 0.5 <= r_det <= 10 and abs(amt_doc / oa * 100 / r_det - 1) <= 0.1:
                fx(it, "수수료율(신고서, 인수인별 표·확정 합계와 다름)", rd, None)
                it["uwFeeRateDoc"] = rd = None
        osr_ = it.get("oldShareRatio") or 0
        if uw_final and amt_doc and oa and rd and 10 <= osr_ < 90:
            # 확정 합계 ÷ (공모금액 × 신고서 수수료율)이 신주 비중(1 − 구주매출 비중)과 맞음 = 모집(신주) 몫 표만 읽은 것
            # → 모든 인수인·모집+매출 기준 금액(공모금액 × 수수료율, 문서 배수 ×1.03 포함 여부는 더 가까운 쪽)으로
            # (더블유씨피 64.8억 = 5,400억 × 1.5% × 80%, 바이오노트 12.2억 = 1,170억 × 1.3% × 80%)
            r_amt = amt_doc / oa * 100
            gap, sc = min((abs(r_amt / (rd * m) - (1 - osr_ / 100)), m) for m in (1, 1.03))
            if gap <= 0.03 and r_amt / rd <= 0.95:
                full = round(oa * rd * sc / 100)
                fx(it, "인수수수료(확정 표 합계가 신주 몫만)", amt_doc, full)
                it["uwFeeAmtDoc"] = amt_doc = full
        if uw_final and amt_doc and oa and rd and amt_doc % 10_000_000 and amt_doc / oa * 100 < rd * 0.6:
            # 확정 합계가 신고서 수수료율로 본 금액의 60%도 안 됨(정액 아님) → 표의 한 줄(인수인 1곳)만 읽은 것
            # (필에너지: 8.4억 = 미래에셋 35% 몫, 수수료율 2.5% × 956억 ≈ 24억) → 확정 합계로 쓰지 않고 예전 방식으로
            fx(it, "인수수수료(확정 표 합계가 일부만)", amt_doc, None)
            uw_final = False
            it["uwFeeAmtDoc"] = amt_doc = None
        if uw_final and amt_doc and oa and rd and amt_doc / oa * 100 > rd * 2:
            # 확정 합계 비율이 신고서 수수료율의 2배 넘음 → 수수료율로 성과(인센티브)수수료 숫자를 읽은 것(에이피알 1.0% vs 3.6%)
            fx(it, "수수료율(신고서, 확정 표 합계와 동떨어짐)", rd, None)
            it["uwFeeRateDoc"] = rd = None
        if uw_final and amt_doc and oa and rd and ud:
            # 확정 합계·신고서 비율은 서로 맞는데 인수인별 표(기본 수수료) 비율보다 1.08~2.5배 높음
            # = 확정 표 합계에 성과(인센티브)수수료가 합쳐진 것 → 기본 몫만 인수수수료로, 나머지는 성과수수료
            # (레인보우로보틱스 6.0%·6.18% vs 인수인별 4.12% → 4.0% + 성과 2.0%, 명신산업 2.5% vs 1.5%)
            ua, uf = sum(a for a, _ in ud), sum(f for _, f in ud)
            r_det = uf / ua * 100 if ua else 0
            r_amt = amt_doc / oa * 100
            if 0.5 <= r_det <= 10 and abs(r_amt / rd - 1) <= 0.06 and 1.08 <= r_amt / r_det <= 2.5:
                # 확정 합계·인수인별 표 금액엔 문서마다 ×1.03 같은 배수(합계 ÷ 신고서 비율)가 붙기도 함 →
                # 그 배수를 뺀 값과 그대로의 값 중 0.1% 단위에 가까운 쪽(같으면 배수를 뺀 쪽)을 기본 수수료율로
                sc = r_amt / rd
                new_rd = min((r_det / sc, r_det), key=lambda x: abs(x - round(x, 1)))
                new_rd = round(new_rd, 1) if abs(new_rd - round(new_rd, 1)) <= 0.025 else round(new_rd, 2)
                if not new_rd < rd:
                    new_rd = None
            else:
                new_rd = None
            if new_rd:
                base = round(amt_doc * new_rd / rd)
                fx(it, "인수수수료(확정 합계에서 성과수수료 분리)", amt_doc, base)
                fx(it, "수수료율(신고서, 성과수수료 포함 비율)", rd, new_rd)
                it["uwPerfFee"] = amt_doc - base
                if it.get("perfFeeRate") is None and rd - new_rd >= 0.25:
                    it["perfFeeRate"] = round(rd - new_rd, 2)
                it["uwFeeAmtDoc"] = amt_doc = base
                it["uwFeeRateDoc"] = rd = new_rd
        if uw_final and amt_doc and oa and rd and ud and it.get("uwPerfFee") is None:
            # 신고서 수수료율은 인수인별 표(기본 수수료) 비율과 맞는데 확정 합계만 1.15~2.5배 높음
            # = 확정 표 합계에 성과(인센티브)수수료가 더해진 것(밴드 상단 이상 확정 때) → 기본 몫(인수인별 표 비율)만 인수수수료로
            # (뉴로메카 6.18% = 기본 4.0% × 1.03 + 성과 2.0% × 1.03, 비씨엔씨 4.12% = 2.5% + 1.5%, 레이저쎌 5.15% = 4.0% + 1.0%)
            ua, uf = sum(a for a, _ in ud), sum(f for _, f in ud)
            r_det = uf / ua * 100 if ua else 0
            r_amt = amt_doc / oa * 100
            if r_det and 0.98 <= r_det / rd <= 1.06 and 1.15 <= r_amt / r_det <= 2.5:
                base = round(amt_doc * r_det / r_amt)
                fx(it, "인수수수료(확정 합계에 성과수수료 포함)", amt_doc, base)
                it["uwPerfFee"] = amt_doc - base
                if it.get("perfFeeRate") is None:
                    pr = (r_amt - r_det) / (r_det / rd)
                    it["perfFeeRate"] = round(pr, 1) if abs(pr - round(pr, 1)) <= 0.03 else round(pr, 2)
                it["uwFeeAmtDoc"] = amt_doc = base
        pr_doc = it.get("perfFeeRate")
        if uw_final and amt_doc and oa and rd and pr_doc and it.get("uwPerfFee") is None and 0.1 <= pr_doc <= 5:
            # 인수인별 표가 없어도: 확정 합계 비율이 (신고서 기본 수수료율 + 신고서 성과수수료율) × (1 또는 1.03)과 맞고
            # 기본 수수료율만으로는 안 맞음 = 확정 합계에 성과수수료가 더해진 것 → 기본 몫만 인수수수료로, 나머지는 성과수수료
            # (영광와이케이엠씨 4.63% = (기본 3.0% + 성과 1.5%) × 1.03 → 3.09% + 성과)
            r_amt = amt_doc / oa * 100
            with_pf = min(abs(r_amt / ((rd + pr_doc) * m) - 1) for m in (1, 1.03))
            base_only = min(abs(r_amt / (rd * m) - 1) for m in (1, 1.03))
            if with_pf <= 0.012 and base_only > 0.05:
                base = round(amt_doc * rd / (rd + pr_doc))
                fx(it, "인수수수료(확정 합계에 신고서 성과수수료 포함)", amt_doc, base)
                it["uwPerfFee"] = amt_doc - base
                it["uwFeeAmtDoc"] = amt_doc = base
        if uw_final and amt_doc and oa and 0.2 <= amt_doc / oa * 100 <= 15:
            # 투자설명서 '인수대가에 관한 사항' 표의 확정 공모가 기준 합계(모든 인수인·모집+매출) = 실제 인수수수료 → 그대로 씀
            if amt_doc != (it.get("uwFee") or amt_doc):
                fx(it, "인수수수료 금액(인수대가 표 확정 합계)", it.get("uwFee"), amt_doc)
            it["uwFee"] = it["uwFeeAmtDoc"] = amt_doc
            it["uwFeeRate"] = round(amt_doc / oa * 100, 2)
            _tail(it)
            continue
        cands = []
        for src in ("uwFee", "uwFeeAmtDoc"):
            v = it.get(src)
            if v:
                cands += [(v * m, f"{src}×{m}") for m in (1, 1000, 0.001)]
        target = rd or it.get("uwFeeRate")
        def score(v):
            r = v / oa * 100
            if not (0.2 <= r <= 15):
                return None
            return abs(r - target) / target if target else abs(r - 3) / 30
        good = [(score(v), v, tag) for v, tag in cands if score(v) is not None]
        good = [g for g in good if not target or g[0] <= 0.6]
        cur = it.get("uwFeeAmtDoc") or it.get("uwFee")
        if good:
            _, v, tag = min(good)
            v = round(v)
            if v != cur:
                fx(it, "인수수수료 금액", cur, v)
        elif target and fixed_fee(it, oa, target):
            v = fixed_fee(it, oa, target)                               # 정액(최저) 수수료: 신고서 금액 유지
            if v != cur:
                fx(it, "인수수수료 금액(정액)", cur, v)
        elif target:
            v = round(oa * target / 100)
            fx(it, "인수수수료 금액(공모금액×수수료율)", cur, v)
        else:
            v = None
            if cur:
                fx(it, "인수수수료 금액", cur, None)
        # 주요정보의 인수대가는 희망가(보통 하단) 기준 → 수수료율이 그 기준으로 맞으면 확정 공모금액 기준으로 환산
        # 주요정보 금액이 없으면 희망밴드 하단·상단 × 공모주식수를 기준 후보로 본다(바이오다인: 하단 기준 금액만 표에 있음)
        bases = [fee_base] if fee_base else ([x * os_ for x in (b0 or [])[:2] if x] if os_ else [])
        # 금액이 기본+성과수수료 합계인 경우(영광와이케이엠씨: 3%+1.5%)도 같은 방식으로 본다
        # (주요정보 인수대가가 있을 때만, 기본 수수료율로 확정 공모금액과 이미 맞으면 그대로 둠)
        pf = it.get("perfFeeRate") or 0
        rates = [rd] + ([rd + pf] if fee_base and v and rd and 0 < pf <= 5 and abs(v / oa * 100 / rd - 1) > 0.06 else [])
        for fb in bases:
            if not (v and rd and fb and abs(fb / oa - 1) > 0.01):
                continue
            gap_base = min(abs(v / fb * 100 / r - 1) for r in rates)
            gap_final = min(abs(v / oa * 100 / r - 1) for r in rates)
            if gap_base <= 0.06 and gap_base < gap_final:
                nv = round(v * oa / fb)
                fx(it, "인수수수료 금액(확정 공모금액 기준)", v, nv)
                v = nv
                # 기본+성과 합계 비율로 맞았으면(기본 비율로는 안 맞음) 위 확정 합계 규칙처럼 기본 몫만 인수수수료로, 나머지는 성과수수료
                # (영광와이케이엠씨 4.63% = (3.0% + 1.5%) × 1.03 → 기본 3.09% + 성과 1.5%×1.03)
                if (len(rates) > 1 and it.get("uwPerfFee") is None
                        and abs(v / oa * 100 / rates[1] - 1) < abs(v / oa * 100 / rates[0] - 1)
                        and min(abs(v / oa * 100 / (rd * m) - 1) for m in (1, 1.03)) > 0.05):
                    base = round(v * rd / (rd + pf))
                    fx(it, "인수수수료(확정 공모금액 기준 합계에서 성과수수료 분리)", v, base)
                    it["uwPerfFee"] = v - base
                    v = base
                break
        it["uwFeeAmtDoc"] = v
        it["uwFee"] = v
        if v:                                                          # 실효 수수료율 = 최종 금액 ÷ 확정 공모금액(희망가 기준 옛 비율이 남지 않게)
            it["uwFeeRate"] = round(v / oa * 100, 2)
        _tail(it)
    (DATA / "debug").mkdir(exist_ok=True)
    (DATA / "debug" / "quality.json").write_text(json.dumps({"fixes": fixes, "flags": flags}, ensure_ascii=False, indent=1), "utf-8")
    log(f"[점검] 자동 수정 {len(fixes)}건 · 확인 필요 {len(flags)}건 (data/debug/quality.json)")


def has_tech_eval(track):
    """전문평가기관 기술평가를 받는 상장 유형(기술평가 2곳, 소부장 1곳, 사업모델)"""
    return bool(re.search(r"기술평가|소부장|사업모델", str(track or "")))


UW_FULL = [(r"^케이비증권$", "KB증권"), (r"^케이비투자증권$|^KB투자증권$", "KB투자증권"),
           (r"^엔에이치투자증권$", "NH투자증권"), (r"^아이비케이투자증권$", "IBK투자증권"), (r"^비엔케이투자증권$", "BNK투자증권"),
           (r"^유진증권$", "유진투자증권"), (r"^아이엠증권$", "iM증권"), (r"^디비금융투자$", "DB금융투자"), (r"^에스케이증권$", "SK증권"),
           (r"^현대차투자증권$", "현대차증권")]


def norm_uw_name(u):
    """주관사 이름 표기 통일: '(주)'·'주식회사'·'(농협)' 등 떼고 한글 표기(케이비·엔에이치)를 통상 이름으로.
       당시 회사 이름(대우증권·하나금융투자·신한금융투자 등)은 그대로 둔다"""
    c = re.sub(r"\(구\)|\(주\)|㈜|주식회사|\(농협\)|\(영업소\)", "", str(u or "")).strip()
    c = re.sub(r"\s+", "", c) if not re.search(r"서울지점|[A-Za-z]{3,}\s", c) else re.sub(r"\s+", " ", c)
    if not c or c == "-":
        return None
    for pat, v in UW_FULL:
        if re.search(pat, c):
            return v
    return c


def norm_uw_list(lst):
    out = []
    for u in lst or []:
        n = norm_uw_name(u)
        if n and n not in out:
            out.append(n)
    return out or None


def split_roles(detail, names):
    """신고서 인수인정보의 구분(대표·공동·인수)으로 주관사와 인수단(인수회사만)을 나눈다.
    구분 정보가 없으면 전부 주관사로 본다(38커뮤니케이션 주관사 표기 등)."""
    rows = [(norm_uw_name(r.get("n")), str(r.get("role") or "")) for r in (detail or []) if r.get("n")]
    if not rows:
        return names, None
    lead = norm_uw_list([n for n, r in rows if "인수" not in r]) or []
    syn = [n for n in (norm_uw_list([n for n, r in rows if "인수" in r]) or []) if n not in lead]
    return (lead or names), (syn or None)


def clean_tech_ev(tg):
    """기술평가 등급 근거 문장 다듬기: 표 구분자('| '), '&cr', 앞에 붙은 소제목('가. … 관련 기업 위험'),
       앞쪽의 거래소 규정 설명('동 상장규정에 따라 … 하고 있으며,')을 떼고 회사 자신의 결과 문장만 남김"""
    if not isinstance(tg, dict) or not tg.get("ev"):
        return tg
    ev = re.sub(r"\s*&cr;?\s*", " ", str(tg["ev"]))
    ev = re.sub(r"\s+", " ", ev).strip(" |.")
    ev = re.sub(r"(?<=[가-힣)])\s+(으로부터|로부터)", r"\1", re.sub(r"으\s+로\s*부터", "으로부터", ev))   # 표 칸 줄바꿈으로 띄어진 '(주) 으 로부터'
    for _ in range(3):
        m = (re.match(r"^\[[^\]]{0,80}\]\s*", ev)
             or re.match(r"^(?:핵심\s*)?(?:투자\s*)?(?:사업|회사|기타)?\s*(?:투자\s*)?위험\s*(?=\(?[가-하0-9]{1,2}[.)])", ev)   # '회사위험 가. …'(메쥬)
             or re.match(r"^\(?[가-하0-9]{1,2}[.)]\s*(?=(?:당\s?사|동사|㈜|주식회사))", ev)
             or re.match(r"^\(?[가-하0-9]{1,2}[.)]\s*[^.|]{0,80}?(?:위험|관련|요건)\s*(?=(?:당\s?사|동사|㈜|주식회사))", ev))
        if not m:
            break
        ev = ev[m.end():]
    if re.match(r"^(?:동\s*)?(?:코스닥시장\s*)?상장\s*규정", ev):
        m = re.search(r"(?:하고\s*있으며|있으며|있고|하며),\s*(?=\S+(?:는|은)\s)", ev)
        if m and re.search(r"등급", ev[m.end():]):
            ev = ev[m.end():]
    return {**tg, "ev": ev}


def spac_info(sp, dt, cache):
    """합병상장일·기준가(합병가액). 한 번 찾으면 data/spac_merge.json 에 저장"""
    c = cache.get(sp["code"]) or {}
    tried = c.get("baseTried")
    kmd = sp.get("kindMergeDate")
    if kmd and c.get("mergeDate") and c.get("mdSrc") != "KIND":     # KIND 합병상장일로 바로잡기(기준가 등은 유지)
        c["mergeDate"], c["mdSrc"] = kmd, "KIND"
    if kmd and c.get("mdSrc") == "KIND" and (c.get("base") or "존속" in sp["listType"]
                                             or (tried and (date.today() - date.fromisoformat(tried)).days < 7)):
        c["mergeDate"] = kmd
        cache[sp["code"]] = c
        return c
    if c.get("mdVer") == 2 and c.get("mergeDate") and (c.get("base") or "존속" in sp["listType"]
                               or (tried and (date.today() - date.fromisoformat(tried)).days < 7)):
        return c
    if mins() > 18:                                  # 처음 넣는 스팩합병이 많을 때: 시간 초과 방지, 남은 건 다음 실행 때
        return c if c.get("mergeDate") else {}
    bars = fetch_daily(sp["code"])
    md, adj = merge_point(bars, sp)
    doc_md = None
    if kmd:                                          # KIND 합병상장일이 있으면 그게 정답
        b = next((x for x in bars if x[0] >= kmd), None)
        md = kmd if not b else b[0]
    if dt and "존속" in sp["listType"] and not kmd:            # 신고서의 상장예정일이 있으면 그 날(또는 그 뒤 첫 거래일)
        try:
            corp = dt.corp_code(sp["code"])
            for f in (dt.prospectus(corp, min(date.today(), (sp.get("resultDate") or date.today()) + timedelta(days=300)), merger="all") if corp else [])[:3]:
                d0 = listing_date_doc(dt.document_text(f["rcept_no"]), sp.get("resultDate") or sp.get("applied"))
                if d0:
                    b = next((x for x in bars if x[0] >= d0.isoformat()), None)
                    doc_md = b[0] if b else None
                    break
        except Exception as e:
            log(f"  - {sp['name']} 합병 상장예정일 찾기 실패: {e}")
    if doc_md and (not md or abs((date.fromisoformat(doc_md) - date.fromisoformat(md)).days) > 3):
        log(f"  - {sp['name']}: 상장일 {md} → 신고서 상장예정일 기준 {doc_md}")
        md = doc_md
    if not md:
        return {}
    c = {"mergeDate": md, "adj": adj, "mdVer": 2, "mdSrc": "KIND" if kmd else "추정"}
    first_open = next((b[1] for b in bars if b[0] >= md), None) or 1
    doc_base = None
    if dt:
        try:
            corp = dt.corp_code(sp["code"])
            cands = dt.prospectus(corp, date.fromisoformat(md), merger="all") if corp else []
            for f in cands[:4]:                        # 원문이 없는 문서가 있으면 다음 문서(정정본·투자설명서)로
                try:
                    spac_v, target_v = dartlib.merger_prices(dt.document_text(f["rcept_no"]))
                except Exception:
                    continue
                c["rcpNo"] = f["rcept_no"]
                doc_base = spac_v if "존속" in sp["listType"] else target_v
                if doc_base:
                    break
            if not doc_base:
                log(f"  - {sp['name']}: 합병 신고서에서 합병가액을 못 찾음(문서 {len(cands)}개)"
                    + (" → 스팩 기준가 2,000원 사용" if "존속" in sp["listType"] else ""))
        except Exception as e:
            log(f"  - {sp['name']} 합병가액 찾기 실패: {e}")
        c["baseTried"] = date.today().isoformat()
    if "존속" in sp["listType"]:
        c["base"], c["baseSrc"] = doc_base or SPAC_BASE, "증권신고서(합병) 합병가액" if doc_base else "스팩 합병가액 2,000원"
    elif doc_base and 0.1 < first_open / doc_base < 20:
        c["base"], c["baseSrc"] = doc_base, "증권신고서(합병) 합병가액"
    cache[sp["code"]] = c
    return c


# ---------------------------------------------------------------- 2. 38커뮤니케이션
class LegacySSL(requests.adapters.HTTPAdapter):
    """38커뮤니케이션은 오래된 보안(SSL) 방식을 써서 기본 설정으로는 접속이 거부됨"""
    def init_poolmanager(self, *a, **kw):
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        kw["ssl_context"] = ctx
        return super().init_poolmanager(*a, **kw)


S38 = requests.Session()
S38.mount("https://www.38.co.kr", LegacySSL())


def get_38(path):
    last = None
    for base in ("https://www.38.co.kr", "http://www.38.co.kr"):
        try:
            r = S38.get(base + path, headers=UA, timeout=30)
            r.raise_for_status()
            return r
        except Exception as e:
            last = e
    raise last


def read_38(o, since, date_key, max_pages=200):
    """38 표를 페이지 넘기며 읽어 DataFrame 목록으로"""
    frames = []
    for page in range(1, max_pages + 1):
        r = None
        try:
            r = get_38(f"/html/fund/index.htm?o={o}&page={page}")
            tables = pd.read_html(io.StringIO(r.content.decode("euc-kr", errors="ignore")), match=date_key)
        except Exception as e:
            log(f"[38:{o}] {page}페이지 중단: {e}")
            if page == 1 and r is not None:          # 첫 페이지부터 표가 없으면 받은 화면을 남겨 원인(사이트 개편·차단) 확인
                try:
                    (DATA / "debug").mkdir(exist_ok=True)
                    (DATA / "debug" / f"38_fail_{o}.html").write_bytes(r.content[:300000])
                    log(f"[38:{o}] 응답 {r.status_code} · {len(r.content)}바이트 · 최종 주소 {r.url}")
                except Exception:
                    pass
            break
        cand = []
        for t in tables:
            if isinstance(t.columns, pd.MultiIndex):
                t.columns = [" ".join(map(str, c)) for c in t.columns]
            t.columns = [str(c) for c in t.columns]
            if not any(("기업명" in c or "종목명" in c) for c in t.columns) and len(t):
                first = [str(x) for x in t.iloc[0].tolist()]        # 제목줄이 첫 행(td)으로 들어온 표
                if any(("기업명" in c or "종목명" in c) for c in first):
                    t = t.iloc[1:].reset_index(drop=True)
                    t.columns = first
            if any(("기업명" in c or "종목명" in c) for c in t.columns) and any(date_key in c for c in t.columns):
                cand.append(t)
        if not cand:
            break
        t = min(cand, key=len)
        frames.append(t)
        dcol = next(c for c in t.columns if date_key in c)
        dates = [d for d in (first_date(x) for x in t[dcol]) if d]
        if not dates or min(dates) < since:
            break
        time.sleep(0.4)
    return frames


def fetch_38(since):
    offers, demand = [], []
    for t in read_38("nw", since, "신규상장일"):
        c_name = next(c for c in t.columns if "기업명" in c)
        c_date = next(c for c in t.columns if "신규상장일" in c)
        c_off = next((c for c in t.columns if "공모가" in c and "대비" not in c and "/" not in c), None)
        c_open = next((c for c in t.columns if "시초가" in c and "/" not in c), None)
        c_fc = next((c for c in t.columns if "첫날종가" in c), None)
        for _, r in t.iterrows():
            d = first_date(r[c_date])
            if d and c_off:
                o = num(r[c_off])
                op = num(r[c_open]) if c_open else None
                fc = num(r[c_fc]) if c_fc else None
                offers.append({"name": str(r[c_name]), "d": d, "offer": int(o) if o else None,
                               "open": int(op) if op else None, "firstClose": int(fc) if fc else None})
    for t in read_38("r1", since - timedelta(days=60), "예측일"):
        col = lambda k: next((c for c in t.columns if k in c), None)
        c_name, c_date = col("기업명"), col("예측일")
        c_inst, c_commit, c_uw, c_band = col("경쟁률"), col("확약"), col("주간사"), col("희망")
        for _, r in t.iterrows():
            d = first_date(r[c_date])
            if not d:
                continue
            demand.append({
                "name": str(r[c_name]), "d": d,
                "instComp": ratio(r[c_inst]) if c_inst else None,
                "commit": num(r[c_commit]) if c_commit else None,
                "uw38": str(r[c_uw]).strip() if c_uw and str(r[c_uw]) != "nan" else None,
                "band": band(r[c_band]) if c_band else None,
            })
    log(f"[38] 공모가 {len(offers)}행, 수요예측 {len(demand)}행")
    return offers, demand


def merge_38_cache(offers, demand):
    """38에서 읽은 행을 data/cache38.json 에 쌓아 두고, 그날 38이 비거나 일부만 읽혀도(사이트 변경·접속 차단)
    예전에 읽은 시초가·첫날 종가·경쟁률·확약·주관사·밴드가 사라지지 않게 보관본과 합친다(새로 읽은 값이 우선).
    2026-11-30: 38 표를 하나도 못 읽어 수정주가 비율(adj)이 1로 돌아가 루닛·E8 등 58곳 수익률이 틀어진 일 방지"""
    p = DATA / "cache38.json"
    try:
        cache = json.loads(p.read_text("utf-8")) if p.exists() else {}
    except Exception:
        cache = {}
    out = {}
    for kind, fresh in (("offers", offers), ("demand", demand)):
        rows = {}
        for r in cache.get(kind, []):
            d = first_date(r.get("d"))
            if d and r.get("name"):
                rows[(norm(r["name"]), d.isoformat())] = dict(r, d=d)
        n_old = len(rows)
        for r in fresh:
            k = (norm(r["name"]), r["d"].isoformat())
            prev_r = rows.get(k) or {}
            rows[k] = {kk: (vv if vv is not None else prev_r.get(kk)) for kk, vv in r.items()}
        out[kind] = sorted(rows.values(), key=lambda r: r["d"], reverse=True)
        if len(fresh) < 0.5 * n_old:
            log(f"[38] {kind}: 이번에 {len(fresh)}행만 읽혀 보관본 {n_old}행과 합쳐 씀")
    if offers or demand:
        try:
            ser = {k: [dict(r, d=r["d"].isoformat()) for r in v] for k, v in out.items()}
            p.write_text(json.dumps(ser, ensure_ascii=False, separators=(",", ":")), "utf-8")
        except Exception as e:
            log(f"[38] 보관 실패: {e}")
    return out["offers"], out["demand"]


def band(text):
    """'13,000~15,000' → [13000, 15000]"""
    nums = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", str(text)) if x.replace(",", "").isdigit()]
    nums = [n for n in nums if n >= 100]
    return [min(nums), max(nums)] if len(nums) >= 2 else None


def band_pos(offer, b):
    if not offer or not b:
        return None
    lo, hi = b
    if offer > hi:
        return f"밴드 상단 초과(+{(offer / hi - 1) * 100:.0f}%)"
    if offer == hi:
        return "밴드 상단"
    if offer < lo:
        return f"밴드 하단 미달({(offer / lo - 1) * 100:.0f}%)"
    if offer == lo:
        return "밴드 하단"
    return "밴드 안"


def load_manual_tracks():
    """data/listing_track.csv (종목코드,회사명,상장트랙) - 자동 판별이 틀렸을 때 직접 고치는 곳"""
    p = DATA / "listing_track.csv"
    out = {}
    if p.exists():
        with open(p, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                code = (row.get("종목코드") or "").strip().zfill(6)
                t = (row.get("상장트랙") or "").strip()
                if code.strip("0") and t:
                    out[code] = t
    return out


def parse_won(text):
    """'1조 2,345억' → 원"""
    if not text:
        return None
    t = str(text).replace(",", "")
    jo = re.search(r"([\d.]+)\s*조", t)
    eok = re.search(r"([\d.]+)\s*억", t)
    v = (float(jo.group(1)) * 1e12 if jo else 0) + (float(eok.group(1)) * 1e8 if eok else 0)
    return v or None


def fetch_38_schedule(today, offers38):
    """38커뮤니케이션 공모 일정 → KIND 공모진행 표와 같은 모양의 DataFrame
    o=k(청약일정): 종목명·공모주일정(청약)·확정공모가·희망공모가·청약경쟁률·주간사
    o=r(수요예측일정): 종목명·수요예측일·희망공모가·확정공모가·공모금액(백만)·주간사
    o=nw(신규상장): 상장(예정)일"""
    since = today - timedelta(days=60)
    col = lambda t, *ks: next((c for c in t.columns if any(k in c for k in ks)), None)
    rows = {}
    for o, dkey in (("k", "공모주일정"), ("r", "수요예측일")):
        for t in read_38(o, since, dkey, max_pages=8):
            cn, cd = col(t, "종목명", "기업명"), col(t, dkey)
            cb, co, ca = col(t, "희망"), col(t, "확정공모가"), col(t, "공모금액")
            cu, cc = col(t, "주간사"), col(t, "청약경쟁률")
            for _, r in t.iterrows():
                name = str(r[cn]).strip()
                if not name or name == "nan" or is_spac(name):
                    continue
                k = norm(name)
                x = rows.setdefault(k, {"회사명": re.sub(r"\(구\.[^)]*\)", "", name).strip()})
                val = lambda c: (str(r[c]).strip() if c and str(r[c]) not in ("nan", "-", "") else None)
                if o == "k":
                    x["청약일정"] = val(cd)
                    x["청약경쟁률"] = val(cc)
                else:
                    x["수요예측일정"] = val(cd)
                    if val(ca):
                        x["공모금액(백만원)"] = val(ca)
                x.setdefault("희망공모가", val(cb))
                if val(co):
                    x["확정공모가"] = val(co)
                x.setdefault("상장주선인", val(cu))
    # 상장(예정)일: 38 신규상장 표에서
    for k, x in rows.items():
        for r in offers38:
            if norm(r["name"]) == k and r["d"] >= today - timedelta(days=5):
                x["상장예정일"] = r["d"].isoformat()
                if r.get("offer") and not x.get("확정공모가"):
                    x["확정공모가"] = str(r["offer"])
                break
        x["출처"] = "38"
    log(f"[38 공모일정] {len(rows)}곳 (스팩 제외)")
    # 38을 못 읽은 날(표 0개)에도 공모 진행 회사가 '승인'으로 밀려나지 않게 마지막으로 읽은 일정을 이어 씀
    # (청약이 끝난 지 10일 넘은 회사는 뺌. 그날 KIND 공모진행 표에 있는 값이 있으면 그 값이 함께 쓰임)
    cp = DATA / "cache38_sched.json"
    if rows:
        try:
            cp.write_text(json.dumps(list(rows.values()), ensure_ascii=False, indent=1), "utf-8")
        except Exception:
            pass
    elif cp.exists():
        try:
            for x in json.loads(cp.read_text("utf-8")):
                ds = re.findall(r"\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2}", str(x.get("청약일정") or ""))
                end = first_date(ds[0]) if ds else None
                m_ = re.search(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\s*~\s*(\d{1,2})[.\-/](\d{1,2})", str(x.get("청약일정") or ""))
                if m_:
                    end = date(int(m_[1]), int(m_[4]), int(m_[5]))
                    if end < first_date(x["청약일정"]):
                        end = date(int(m_[1]) + 1, int(m_[4]), int(m_[5]))
                if end is None or end >= today - timedelta(days=10):
                    rows[norm(x["회사명"])] = x
            log(f"[38 공모일정] 오늘 못 읽어 마지막 보관본 {len(rows)}곳 사용")
        except Exception as e:
            log(f"[38 공모일정] 보관본 읽기 실패: {e}")
    try:
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "sched38.json").write_text(json.dumps(list(rows.values()), ensure_ascii=False, indent=1), "utf-8")
    except Exception:
        pass
    return pd.DataFrame(list(rows.values()))


def merge_schedule(sched, pub_df):
    """38 일정(주) + KIND 공모진행(보조: 신고서제출일·납입일·상장예정일)"""
    if sched is None or not len(sched):
        return pub_df
    if pub_df is None or not len(pub_df):
        return sched
    pub = {norm(r["회사명"]): r for _, r in pub_df.iterrows()}
    out = []
    for _, r in sched.iterrows():
        x = r.to_dict()
        p = pub.get(norm(x["회사명"]))
        if p is not None:
            for c in ("신고서제출일", "납입일", "상장예정일", "공모금액(백만원)", "확정공모가", "상장주선인"):
                if not x.get(c) or str(x.get(c)) == "nan":
                    x[c] = p.get(c)
        out.append(x)
    seen = {norm(x["회사명"]) for x in out}
    for k, p in pub.items():                      # KIND에만 있는 건(38에 없는 회사)도 유지
        if k not in seen:
            out.append(p.to_dict())
    return pd.DataFrame(out)


def match_row(name, listed, rows, lo, hi):
    """이름이 같고 날짜가 listed+lo ~ listed+hi 일 사이인 행"""
    n = norm(name)
    if not n:
        return None
    exact = [r for r in rows if norm(r["name"]) == n and lo <= (r["d"] - listed).days <= hi]
    if exact:
        return min(exact, key=lambda r: abs((r["d"] - listed).days))
    part = [r for r in rows if min(len(n), len(norm(r["name"]))) >= 4
            and (n in norm(r["name"]) or norm(r["name"]) in n) and lo <= (r["d"] - listed).days <= hi]
    if not part:                                    # '엘리스'(KIND) ↔ '엘리스그룹'(38)처럼 짧은 이름이 앞부분에 그대로 붙은 경우
        part = [r for r in rows if min(len(n), len(norm(r["name"]))) >= 3
                and (norm(r["name"]).startswith(n) or n.startswith(norm(r["name"]))) and lo <= (r["d"] - listed).days <= hi]
    return part[0] if len(part) == 1 else None      # 후보가 여럿이면 틀릴 수 있으니 포기


def load_manual_offers():
    p = DATA / "offer_prices.csv"
    out = {}
    if p.exists():
        with open(p, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                code = (row.get("종목코드") or "").strip().zfill(6)
                val = (row.get("공모가") or "").replace(",", "").strip()
                if code.strip("0") and val.isdigit():
                    out[code] = int(val)
    return out


# ---------------------------------------------------------------- 3. 네이버
def fetch_daily(code, count=3000):
    r = requests.get("https://fchart.stock.naver.com/sise.nhn",
                     params={"symbol": code, "timeframe": "day", "count": count, "requestType": "0"},
                     headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for item in re.findall(r'data="([^"]+)"', r.text):
        d, o, h, l, c, v = item.split("|")
        if int(c) > 0:
            out.append([f"{d[:4]}-{d[4:6]}-{d[6:]}", int(o) or int(c), int(h) or int(c), int(l) or int(c), int(c), int(v)])
    return out


def load_or_fetch(code, listed):
    """저장해 둔 일봉이 있으면 최근 15거래일만 받아 이어 붙인다(빠름).
    겹치는 날 가격이 다르면(액면분할·무상증자 등으로 과거 가격이 수정된 경우) 전체를 새로 받는다."""
    since = listed.isoformat()
    if KRX_ON:                                         # 거래소 공식 시세(수정주가로 환산)
        return krx.adjusted(PRICE_CODE.get(code, code), since), "krx"
    p = PRICES / f"{code}.json"
    if p.exists():
        try:
            old = json.loads(p.read_text("utf-8"))
        except Exception:
            old = []
        mark = PRICES / f"{code}.start"                # 이미 전체를 받아봤는데도 상장일보다 늦게 시작하는 종목(네이버 자료 한계)
        if (old and old[0][0] > (listed + timedelta(days=10)).isoformat()
                and not (mark.exists() and mark.read_text().strip() == since)):
            old = []                                   # 상장일이 앞당겨진 경우(스팩합병 상장일 수정 등) → 전체 새로 받기
        if old:
            recent = fetch_daily(PRICE_CODE.get(code, code), count=15)
            if recent:
                have = {b[0]: b for b in old}
                settled = {b[0] for b in old[:-2]}            # 마지막 2일은 장중에 받았을 수 있어 비교에서 뺌
                overlap = [b for b in recent if b[0] in have and b[0] in settled]
                same = all(have[b[0]][4] == b[4] for b in overlap)
                if overlap and same:
                    merged = {b[0]: b for b in old}
                    merged.update({b[0]: b for b in recent})
                    return [merged[d] for d in sorted(merged) if d >= since], "recent"
    time.sleep(0.1)
    bars = [b for b in fetch_daily(PRICE_CODE.get(code, code)) if b[0] >= since]
    if bars and bars[0][0] > (listed + timedelta(days=10)).isoformat():
        (PRICES / f"{code}.start").write_text(since)   # 다음부터는 매번 전체를 다시 받지 않음
    return bars, "full"


def fetch_market(code):
    """시가총액·PER·PBR·외국인소진율 등 (네이버 모바일, 실패해도 무시)"""
    try:
        j = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=UA, timeout=20).json()
        want = ("시총", "PER", "PBR", "EPS", "BPS", "외인소진율", "52주 최고", "52주 최저", "배당수익률")
        return {x["key"]: x["value"] for x in j.get("totalInfos", []) if x.get("key") in want}
    except Exception:
        return {}


def add_months(x, m):
    import calendar
    y, mo = divmod(x.month - 1 + m, 12)
    yy, mm = x.year + y, mo + 1
    return date(yy, mm, min(x.day, calendar.monthrange(yy, mm)[1]))


def horizon_returns(bars, listed, base):
    """상장일로부터 1·3·6·12개월 뒤(그날 또는 다음 거래일) 종가의 공모가 대비 수익률. 아직 안 지났으면 None"""
    out = {}
    for key, m in (("ret1m", 1), ("ret3m", 3), ("ret6m", 6), ("ret1y", 12)):
        t = add_months(listed, m).isoformat()
        b = next((x for x in bars if x[0] >= t), None)
        out[key] = pct(b[4], base) if b and base else None
    return out


SNAP = (1.5, 2, 2.5, 3, 4, 5, 6, 10, 20)


def sane_total(ts, shares):
    """상장예정주식수가 공모주식수와 말이 되는지(공모주식 = 상장예정주식의 2%~90%). 아니면 잘못 읽은 값 → None"""
    if not ts:
        return None
    if shares and not (0.02 <= shares / ts <= 0.9):
        return None
    return ts


def krx_listing_shares(it):
    """거래소(KRX) 일별 원자료(data/krx/raw)의 상장일 상장주식수. 첫 줄이 상장일이 아니면(이전 상장 등) None"""
    try:
        rows = json.loads((DATA / "krx" / "raw" / f"{it['code']}.json").read_text("utf-8"))
    except Exception:
        return None
    if rows and rows[0][0] == it.get("listed") and len(rows[0]) > 8 and rows[0][8]:
        return int(rows[0][8])
    if it.get("spac"):                       # 존속합병: 스팩 코드가 그대로라 첫 줄은 스팩 상장일 → 합병 첫날 줄
        r = next((x for x in rows if x[0] == it.get("listed")), None)
        if r and len(r) > 8 and r[8]:
            return int(r[8])
    return None


def first_close(bars, m38, adj):
    """상장일 종가(원래 가격). 시세가 배당 등으로 수정되지 않았으면(첫날 시가가 38 시가와 같음) 거래소 시세를,
    수정된 시세면 38의 종가를 쓴다. 첫날 수익률도 이 값으로 계산해 표의 종가·수익률이 서로 맞게 한다.
    38 종가가 시세÷수정비율과 3% 넘게 다르면(38 오기·다른 날 종가) 시세 기준 값을 쓴다."""
    m38 = m38 or {}
    raw = not m38.get("open") or abs(bars[0][1] / m38["open"] - 1) < 0.003
    if adj == 1 and raw:
        return bars[0][4]
    calc = round(bars[0][4] / adj)
    fc = m38.get("firstClose")
    return fc if fc and abs(fc / calc - 1) <= 0.03 else calc


def tick_ok(p):
    """거래소 호가 단위에 맞는 가격인지(2023년 이후·이전 호가표 중 하나라도 맞으면 OK)"""
    for t in (((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)),
              ((1000, 1), (5000, 5), (10000, 10), (50000, 50), (100000, 100), (500000, 500))):
        tk = next((s for lim, s in t if p < lim), 1000)
        if p % tk == 0:
            return True
    return False


def fix_adj(it, det, so, dt=None):
    """38에 시초가가 없어 수정주가 비율(adj)을 못 구한 종목: 상장 당시 주식수 대비 지금 주식수가
    무상증자·액면분할 배수(2배, 3배…)와 딱 맞고, 그대로 두면 시초가가 공모가의 상·하한을 벗어나면 그 배수로 맞춘다."""
    ts = det.get("totalShares")
    if it.get("adjSrc") != "none" or not ts or not so or not it.get("offer"):
        return
    r = so / ts
    k = next((x for x in SNAP if abs(r / x - 1) < 0.05), None)
    if not k:
        return
    adj = 1 / k
    ratio_now = it["openAdj"] / it["offer"]              # 지금(조정 없이) 시초가/공모가
    ratio_new = it["openAdj"] / (it["offer"] * adj)
    if not (0.6 <= ratio_new <= 4.0):
        return
    if 0.6 <= ratio_now <= 4.0:                           # 둘 다 그럴듯하면 DART에 무상증자·주식분할 공시가 있을 때만
        if det.get("splitEvidence") is None and dt:
            try:
                corp = dt.corp_code(it["code"])
                rows = dt.filings(corp, date.fromisoformat(it["listed"]), date.today()) if corp else []
                det["splitEvidence"] = any(any(w in r["report_nm"] for w in ("무상증자결정", "주식분할결정", "액면분할"))
                                           for r in rows)
            except Exception:
                return
        if not det.get("splitEvidence"):
            return
    try:
        bars = json.loads((PRICES / f"{it['code']}.json").read_text("utf-8"))
    except Exception:
        return
    oa = it["offer"] * adj
    it.update({"adj": round(adj, 4), "offerAdj": round(oa), "adjSrc": "주식수",
               "open": round(bars[0][1] / adj), "firstClose": round(bars[0][4] / adj),
               "retVsOffer": pct(it["price"], oa), "openVsOffer": pct(bars[0][1], oa),
               "firstDayRet": pct(bars[0][4], oa), **horizon_returns(bars, date.fromisoformat(it["listed"]), oa)})


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round((a / b - 1) * 100, 2)


# ---------------------------------------------------------------- 4. DART 상세
VAL_VER = 3   # 비교회사 판별 방식 버전(3: 평균=적용 배수 엄격 검증, 제외 회사 덜어내기)


def peers_bad(det):
    """예전 방식으로 읽은 비교회사가 '최종'이 아닐 수 있으면(평균 ≠ 적용 배수) 신고서를 다시 읽는다(한 번만)"""
    if det.get("valVer", 1) >= VAL_VER:
        return False
    v = det.get("valuation") or {}
    ps, am = v.get("peers") or [], v.get("appliedMult")
    if not am:
        return False
    if not ps:
        return True
    return not valuation.mean_ok(ps, am)


def doc_with_fallback(dt, f, corp, listed, allow=True):
    """신고서 원문 읽기. 오래된 '[기재정정]투자설명서' 등은 DART에 원문 파일이 없음(파일이 존재하지 않습니다)
    → 같은 공모의 이전 투자설명서·증권신고서(지분증권)를 최신순으로 차례로 시도. 돌려주는 값: (원문, 실제로 읽은 문서 행)"""
    try:
        return dt.document_text(f["rcept_no"]), f
    except RuntimeError as e0:
        if not allow or not corp or "원문 없음" not in str(e0):
            raise
        for g in dt.prospectus(corp, listed, merger="alts"):
            if g["rcept_no"] == f["rcept_no"]:
                continue
            try:
                return dt.document_text(g["rcept_no"]), g
            except RuntimeError:
                continue
        raise


ALT_VER = 1   # '원문 없음'으로 실패한 회사: 대체 문서(이전 투자설명서·증권신고서) 찾기 버그를 고친 뒤 한 번 바로 다시 읽기


TECH_TRY = 1  # 기술평가 특례인데 등급을 못 읽은 회사만: tech_grades 규칙을 고칠 때 올리면 그 회사들만 한 번 더 읽음(1: 예비심사 기반 A등급 문장)
BIZ_VER = 1   # 스팩 존속합병 회사의 '사업의 내용'이 스팩 상투문구일 때만 한 번 다시 읽기(1: 피합병회사 장 찾기)
FIX_VER = 2   # 비교회사·상장일 유통물량을 못 읽은 문서만 한 번 더 읽기(1: 공모가 장 표 400개까지 + 유통물량 본문 문장, 2: 비교회사 보조 탐색)


def needs_fix(det, spac=False, want_demand=False):
    if spac:
        return False
    if want_demand and "demandDoc" not in det:     # 38에 기관 경쟁률·확약비율이 없는 종목: 투자설명서 수요예측 결과 표를 한 번 읽음
        return True
    if det.get("fixVer", 0) >= FIX_VER:
        return False
    v = det.get("valuation") or {}
    ps = v.get("peers") or []
    peer_bad = not ps or len({p.get("v") for p in ps}) == 1
    if det.get("fixVer", 0) >= 1:                  # 1차 재읽기를 이미 한 문서: 이번(2)엔 비교회사 문제만 다시 읽음
        return peer_bad
    return peer_bad or det.get("floatAtListing") is None


def dart_detail(dt, code, name, listed, det, ai_budget, heavy=True, spac=False, light=True, tech=False, want_demand=False):
    """det(기존 상세)를 갱신. 무거운 작업(문서 파싱·요약)은 한 번만."""
    corp = dt.corp_code(code)
    if not corp:
        corp = dt.corp_by_name(name)           # 막 상장한 회사·상장폐지 회사: DART 목록에 종목코드가 없으면 회사명으로
    if not corp:
        det["dartStatus"] = "고유번호 없음"
        return ai_budget
    tried = det.get("dartTried")
    retry = not det.get("dartDone") and (not tried or (date.today() - date.fromisoformat(tried)).days >= 7)
    alt_retry = "원문 없음" in (det.get("dartStatus") or "") and det.get("altVer", 0) < ALT_VER and not spac
    retry = retry or (alt_retry and not det.get("dartDone"))
    reparse = det.get("dartDone") and det.get("rcpNo") and (alt_retry or det.get("parseVer", 1) < PARSE_VER or peers_bad(det) or needs_fix(det, spac, want_demand))
    need_doc = heavy and (retry or reparse)
    if need_doc and alt_retry:
        det["altVer"] = ALT_VER
    if (mins() < LIGHT_UNTIL_MIN and not need_doc and tech and not spac and det.get("rcpNo")
            and (det.get("techVer") != 10 or (not det.get("techGrades") and det.get("techTry", 0) < TECH_TRY))):
        try:                                       # 기술평가 등급만 새로 읽기(신고서 전체를 다시 분석하지 않음)
            xml, g = doc_with_fallback(dt, {"rcept_no": det["rcpNo"]}, corp, listed, allow=not spac)
            if g.get("report_nm"):                 # 원래 문서에 원문이 없어 다른 신고서를 읽음 → 그 문서로 바꿔 둠
                det["rcpNo"], det["rcpTitle"] = g["rcept_no"], re.sub(r"\s+", " ", g["report_nm"]).strip()
            plain = dartlib.strip_tags(re.sub(r"</(P|TD|TE|TH|TU|TR|TITLE)>", "\n", xml, flags=re.I))
            det["techGrades"] = dartlib.tech_grades(plain) or None
            det["techVer"] = 10
            det["techTry"] = TECH_TRY
        except Exception as e:
            log(f"  - {name} 기술평가 등급 실패: {e}")
    if (mins() < LIGHT_UNTIL_MIN and not need_doc and spac and det.get("rcpNo") and det.get("bizVer", 0) < BIZ_VER
            and dartlib.is_spac_boiler(det.get("_bizText"))):
        # 스팩 존속합병: 저장된 '사업의 내용'이 스팩 자신의 상투문구 → 피합병회사의 사업의 내용으로 다시 읽기(문서 전체 재분석 없음)
        try:
            xml = dt.document_text(det["rcpNo"])
            biz_new = dartlib.business_text_raw(xml)
            det["bizVer"] = BIZ_VER
            if biz_new and not dartlib.is_spac_boiler(biz_new):
                det["_bizText"] = biz_new
                for k in ("summary", "summaryAI", "summaryVer"):    # 스팩 설명으로 만든 요약은 버리고 새 본문으로 다시
                    det.pop(k, None)
                log(f"[점검] {name} 사업의 내용: 스팩 자신의 설명 → 피합병회사 본문으로 다시 읽음")
        except Exception as e:
            log(f"  - {name} 사업의 내용 다시 읽기 실패: {e}")
    if need_doc:
        det["dartTried"] = date.today().isoformat()
        try:
            f = dt.prospectus(corp, listed, merger=spac)
            if f:
                det["rcpNo"] = f["rcept_no"]
                xml_doc, f = doc_with_fallback(dt, f, corp, listed, allow=not spac)
                det["rcpNo"] = f["rcept_no"]
                det["rcpTitle"] = re.sub(r"\s+", " ", f["report_nm"]).strip()
                info = dartlib.analyze_document(xml_doc)
                det["lockup"] = info["lockup"]
                det["lockupTables"] = info["lockupTables"]
                det["track"] = info["track"]
                det["techGrades"] = info.get("techGrades") or None
                det["techVer"] = 10
                det["floatAtListing"] = info["floatAtListing"]
                det["discountRate"] = info.get("discountRate")
                det["valuation"] = info.get("valuation")
                det["fundDoc"] = info.get("fundDoc")
                det["valVer"] = VAL_VER
                det["totalShares"] = info["totalShares"]
                det["trackEvidence"] = info["trackEvidence"]
                det["parseVer"] = PARSE_VER
                det["fixVer"] = FIX_VER
                det["floatSrc"] = info.get("floatSrc")
                det["demandDoc"] = info.get("demandDoc")
                det.pop("listingType", None)
                det["_bizText"] = info["bizText"]
                for k in ("uwFeeRateDoc", "uwFeeAmtDoc", "uwFeeAmtFinal", "perfFeeRate"):
                    det[k] = info.get(k)
                if not spac:
                    det.update(dt.estk(corp, listed))
                    det["estkVer"] = 3
                det["dartDone"] = True
                det["dartStatus"] = "ok"
            else:
                det["dartStatus"] = "증권신고서 없음(스팩합병·이전상장 등)"
                det["track"] = "공모 없음(스팩합병·이전상장)"
        except Exception as e:
            det["dartStatus"] = f"오류: {e}"[:200]
            log(f"  - {name} DART 실패: {e}")
    # 사업 요약: AI 키가 있으면 요약, 없으면 원문 앞부분 발췌
    biz = det.get("_bizText") or ""
    stale = not det.get("summaryAI") or det.get("summaryVer", 1) < SUMMARY_VER
    ai_ok = (date.today() - listed).days <= HEAVY_DAYS      # AI 요약은 최근 2년 상장만(비용 절약)
    if heavy and ai_ok and biz and stale and CLAUDE_KEY and ai_budget > 0:
        try:
            det["summary"] = dartlib.summarize(name, biz, CLAUDE_KEY)
            det["summaryAI"] = True
            det["summaryVer"] = SUMMARY_VER
            ai_budget -= 1
        except Exception as e:
            log(f"  - {name} 요약 실패: {e}")
    if biz and not det.get("summary"):
        det["summary"] = excerpt(biz)
        det["summaryAI"] = False
    if not light:
        return ai_budget
    if det.get("dartDone") and not spac and det.get("estkVer") != 3:   # 인수수수료 등 주요정보만 한 번 더(빠름)
        try:
            det.update(dt.estk(corp, listed))
            det["estkVer"] = 3
        except Exception as e:
            log(f"  - {name} 주요정보 실패: {e}")
    _disc, _ev = dt.recent_disclosures(corp)
    _old_d = (det.get("disclosures") or [{}])[0].get("date") or ""
    if _disc or _old_d < (date.today() - timedelta(days=330)).isoformat():
        # 상장사는 1년 안에 정기보고서가 꼭 있음 — 빈 목록은 DART 호출 실패(한도 등)라서 지난 값 유지(메자닌 표시가 꺼지지 않게)
        det["disclosures"], det["events"] = _disc, _ev
        det["discAt"] = date.today().isoformat()
    fin_at = det.get("finAt")
    if not fin_at or (date.today() - date.fromisoformat(fin_at)).days >= 14:
        try:
            det["fin"] = dt.financials(corp)
            det["finAt"] = date.today().isoformat()
        except Exception as e:
            log(f"  - {name} 재무 실패: {e}")
    return ai_budget


def upcoming_detail(dt, name, filed):
    """공모 진행 중 회사: 증권신고서에서 공모구조·유통비율·트랙. 같은 신고서는 다시 읽지 않음(캐시)"""
    corp, f = dt.find_offer(name, after=(filed - timedelta(days=5)) if filed else None)
    if not f:                                   # 목록에 없으면 이름→고유번호로 한 번 더
        corp = dt.corp_by_name(name)
        if not corp:
            return {}
        f = dt.prospectus(corp, date.today(), after=(filed - timedelta(days=5)) if filed else None)
    if not f:
        return {}
    cache = DATA / "upcoming" / f"{corp}.json"
    if cache.exists():
        c = json.loads(cache.read_text("utf-8"))
        if (c.get("rcpNo") == f["rcept_no"] and c.get("ver") == PARSE_VER
                and c["data"].get("totalShares")
                and sane_total(c["data"].get("totalShares"), c["data"].get("shares")) == c["data"].get("totalShares")):
            if has_tech_eval(c["data"].get("track")) and (c.get("techVer") != 10 or not c["data"].get("techGrades")):
                try:                                # 기술평가 등급만 최신 방식으로 다시 읽기
                    xml = dt.document_text(f["rcept_no"])
                    plain = dartlib.strip_tags(re.sub(r"</(P|TD|TE|TH|TU|TR|TITLE)>", "\n", xml, flags=re.I))
                    c["data"]["techGrades"] = dartlib.tech_grades(plain) or None
                    if not c["data"]["techGrades"] and len(dartlib.TECH_MISS) < 120:
                        dartlib.TECH_MISS.append({"name": name, "listed": "공모중", "snips": dartlib.tech_snips(plain)})
                    c["techVer"] = 10
                    cache.write_text(json.dumps(c, ensure_ascii=False), "utf-8")
                except Exception as e:
                    log(f"  - {name} 기술평가 등급 실패: {e}")
            c["data"]["valuation"] = valuation.sanitize(c["data"].get("valuation"))
            return c["data"]
    try:
        xml_new = dt.document_text(f["rcept_no"])
    except RuntimeError as e:
        # 새 정정신고서 원문이 아직 안 올라온 경우 → 지난번에 읽은 신고서 값 유지, 등급만 그 신고서에서 다시 읽기
        if not cache.exists():
            raise
        c = json.loads(cache.read_text("utf-8"))
        if has_tech_eval(c["data"].get("track")) and not c["data"].get("techGrades") and c.get("rcpNo"):
            try:
                xml = dt.document_text(c["rcpNo"])
                plain = dartlib.strip_tags(re.sub(r"</(P|TD|TE|TH|TU|TR|TITLE)>", "\n", xml, flags=re.I))
                c["data"]["techGrades"] = dartlib.tech_grades(plain) or None
                if not c["data"]["techGrades"] and len(dartlib.TECH_MISS) < 120:
                    dartlib.TECH_MISS.append({"name": name, "listed": "공모중", "snips": dartlib.tech_snips(plain)})
                c["techVer"] = 10
                cache.write_text(json.dumps(c, ensure_ascii=False), "utf-8")
            except Exception as e2:
                log(f"  - {name} 기술평가 등급(이전 신고서) 실패: {e2}")
        log(f"  - {name}: 새 신고서 원문 없음({e}) → 이전 신고서 값 사용")
        c["data"]["valuation"] = valuation.sanitize(c["data"].get("valuation"))
        return c["data"]
    info = dartlib.analyze_document(xml_new)
    est = dt.estk(corp, date.today())
    data = {"rcpNo": f["rcept_no"], "market": info["market"], "track": info["track"],
            "trackSrc": "증권신고서(할인율)" if str(info["trackEvidence"]).startswith("할인율") else "증권신고서",
            "trackEvidence": info["trackEvidence"], "floatAtListing": info["floatAtListing"],
            "totalShares": sane_total(info["totalShares"], est.get("shares")), "lockup": info["lockup"], "discountRate": info.get("discountRate"), "techGrades": info.get("techGrades") or None,
            "valuation": valuation.sanitize(info.get("valuation")), "fundDoc": info.get("fundDoc"),
            "shares": est.get("shares"), "underwriters": est.get("underwriters"),
            "oldShareRatio": est.get("oldShareRatio"), "putback": est.get("putback"),
            "fundUse": est.get("fundUse"), "fundUseRaw": est.get("fundUseRaw"), "fundChk": est.get("fundChk"), "fundBase": est.get("amount"), "summary": excerpt(info["bizText"], 300) if info["bizText"] else None}
    cache.write_text(json.dumps({"rcpNo": f["rcept_no"], "ver": PARSE_VER, "techVer": 10, "data": data}, ensure_ascii=False), "utf-8")
    return data


# KIND 상장법인목록의 '주요제품'이 스팩 존속합병 전 스팩의 설명 그대로인 회사(밸로프·원텍·카이노스메드 등 '기업인수합병',
# 웨이버스·씨엔알리서치 '금융 지원 서비스') → 실제 사업 회사의 제품이 아니므로 비움(틀린 값보다 빈칸)
SPAC_PRODUCT = re.compile(r"^\s*(기업\s*인수(\s*및)?\s*합병|기업\s*인수|기업\s*인수\s*목적(회사)?|금융\s*지원\s*서비스(업)?|SPAC)\s*(\(SPAC\))?\s*$", re.I)


def clean_product(v, name=""):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    v = str(v).strip()
    if not v or (SPAC_PRODUCT.match(v) and not is_spac(name)):
        return None
    return v


def excerpt(text, n=500):
    t = re.sub(r"^.*?(사업의 개요|업계의 현황|회사의 현황)", r"\1", text, count=1)
    return t[:n] + ("…" if len(t) > n else "")


# ---------------------------------------------------------------- main
def main():
    for p in (DATA, PRICES, DETAIL):
        p.mkdir(exist_ok=True)
    today = datetime.now(KST).date()
    (DATA / "upcoming").mkdir(exist_ok=True)

    prev_path = DATA / "ipos.json"
    prev = {}
    if prev_path.exists():
        try:
            prev = {x["code"]: x for x in json.loads(prev_path.read_text("utf-8"))["items"]}
        except Exception:
            pass

    try:
        listings_all = fetch_listings(None)
        listings = ipo_filter(listings_all[listings_all["listed"] >= SINCE].reset_index(drop=True), listings_all)
    except Exception as e:
        log(f"[오류] KIND 목록을 받지 못했습니다: {e}")
        sys.exit(0 if prev else 1)

    # ---- 스팩합병 상장: KIND 예비심사 목록(상장유형 '스팩 존속/소멸합병', 결과 '상장 승인')에서 찾는다
    try:
        inv_df = kindlib.invstg(SINCE.isoformat(), debug_dir=DATA / "debug", log=log)
        inv_ok = "ok"
    except Exception as e:
        log(f"[KIND 예비심사] 실패: {e}")
        inv_df, inv_ok = None, str(e)[:200]
    dt = dartlib.Dart(DART_KEY, log) if DART_KEY else None
    spac_cache_p = DATA / "spac_merge.json"
    try:
        spac_cache = json.loads(spac_cache_p.read_text("utf-8")) if spac_cache_p.exists() else {}
    except Exception:
        spac_cache = {}
    spacs = []
    try:
        kml = kindlib.merge_listings(SINCE.isoformat(), debug_dir=DATA / "debug", log=log)
    except Exception as e:
        log(f"[KIND 합병상장] 실패 → 예비심사 목록으로 추정: {e}")
        kml = None
    for sp in spac_targets(inv_df, listings_all, kml):
        try:
            info = spac_info(sp, dt, spac_cache)
        except Exception as e:
            log(f"  - {sp['name']} 스팩합병 정보 실패: {e}")
            info = spac_cache.get(sp["code"]) or {}
        if not info.get("mergeDate") or info["mergeDate"] < SINCE.isoformat():
            continue
        spacs.append({**sp, **info})
    spac_cache_p.write_text(json.dumps(spac_cache, ensure_ascii=False, indent=1), "utf-8")
    spac_codes = {x["code"] for x in spacs}
    listings = listings[~listings["code"].isin(spac_codes)]
    if spacs:
        sp_df = pd.DataFrame([{"code": x["code"], "name": x["name"], "sector": x["sector"], "product": x["product"],
                               "listed": date.fromisoformat(x["mergeDate"]), "market": x["market"],
                               "listType": x["listType"]} for x in spacs])
        listings = pd.concat([listings, sp_df], ignore_index=True).sort_values("listed", ascending=False).reset_index(drop=True)
    spac_by = {x["code"]: x for x in spacs}
    log(f"[스팩합병] KIND 상장 승인 {len(spacs)}개 추가 (기준가 확인 {sum(1 for x in spacs if x.get('base'))}개)")

    try:
        offers38, demand38 = fetch_38(SINCE)
    except Exception as e:
        log(f"[38] 실패: {e}")
        offers38, demand38 = [], []
    offers38, demand38 = merge_38_cache(offers38, demand38)
    manual = load_manual_offers()
    try:
        pub_df = kindlib.pubofr(SINCE.isoformat(), debug_dir=DATA / "debug")
        log(f"[KIND 공모진행] {len(pub_df)}건")
    except Exception as e:
        log(f"[KIND 공모진행] 실패: {e}")
        pub_df = None
    pub_offers = []
    if pub_df is not None:
        for _, r in pub_df.iterrows():
            o = num(r.get("확정공모가"))
            ld = first_date(r.get("상장예정일"))
            if o and ld:
                pub_offers.append({"name": str(r["회사명"]), "d": ld, "offer": int(o)})
    # 상장 당일엔 KIND 공모진행·38에서 이미 빠져 공모가를 못 찾는 경우가 있음(유캐스트) →
    # 지난 실행의 공모 진행 목록(pipeline.json)·공모 보관(offer_memory.json)에 있던 확정 공모가를 마지막 대안으로 씀
    memo_offers = []
    for src_ in ("offer_memory.json", "pipeline.json"):
        try:
            js_ = json.loads((DATA / src_).read_text("utf-8"))
            rows_ = js_.items() if src_ == "offer_memory.json" else ((x.get("name"), x) for x in js_.get("offering", []))
            for nm_, x in rows_:
                ld_ = first_date(x.get("listDate"))
                o_ = x.get("offer")
                b_ = x.get("band") or []
                if nm_ and ld_ and isinstance(o_, (int, float)) and o_ > 0 and (
                        len(b_) != 2 or not b_[0] or not b_[1] or 0.5 * b_[0] <= o_ <= 1.5 * b_[1]):
                    memo_offers.append({"name": nm_, "d": ld_, "offer": int(o_)})
        except Exception:
            pass

    global KRX_ON
    try:
        KRX_ON = krx.sync({PRICE_CODE.get(r["code"], r["code"]): r["listed"] for _, r in listings.iterrows()}, log, budget_min=30)
    except Exception as e:
        log(f"KRX 시세 받기 실패: {str(e)[:200]}")
        KRX_ON = krx.ready()
    log(f"[시세] 출처: {'KRX Open API' if KRX_ON else '네이버(KRX 자료 모으는 중)'}")
    universe, items, missing = [], [], []
    n_fetch = {"full": 0, "recent": 0, "krx": 0}
    for i, row in listings.iterrows():
        code, name, listed = row["code"], str(row["name"]), row["listed"]
        name = NAME_FIX.get(code, name)               # KIND 목록 이름이 실제 회사명과 다른 경우
        alt = row.get("altName") if "altName" in row else None
        alt = alt if isinstance(alt, str) and alt.strip() else None
        alt = alt or ALT_NAME.get(code)

        def mrow(d0, rows, lo, hi, _n=name, _a=alt):
            """지금 이름으로 먼저, 못 찾으면 상장 당시 이름으로(이름이 바뀐 회사: 캐리소프트→캐리 등)"""
            return match_row(_n, d0, rows, lo, hi) or (match_row(_a, d0, rows, lo, hi) if _a else None)
        show = True
        dl = row.get("delisted") is True or str(row.get("delisted")) == "True"   # 빈칸(NaN)은 상장폐지 아님
        none_mark = PRICES / f"{code}.none"            # 상장폐지라 시세를 못 받는 종목: 매일 다시 받지 않음
        try:
            if dl and none_mark.exists() and not KRX_ON:
                bars, how = [], "recent"
            else:
                bars, how = load_or_fetch(code, listed)
                if dl and not bars and not KRX_ON:
                    none_mark.write_text("")
            n_fetch[how] += 1
        except Exception as e:
            if not dl:
                log(f"  - {name}({code}) 시세 실패: {e}")
                if code in prev and show:
                    items.append(prev[code])
                continue
            bars = []
        if not bars and dl:          # 상장폐지: 시세가 없어도 공모 정보는 남김(주가 칸은 비움)
            m38 = mrow(listed, offers38, -7, 7)
            mp = mrow(listed, pub_offers, -10, 10)
            offer = manual.get(code) or (mp or {}).get("offer") or (m38 or {}).get("offer") or (prev.get(code) or {}).get("offer")
            dm = mrow(listed, demand38, -60, 0) or {}
            items.append({"code": code, "name": name, "market": row["market"], "listType": row.get("listType"),
                          "sector": None if pd.isna(row["sector"]) else str(row["sector"]), "product": None,
                          "listed": listed.isoformat(), "days": (today - listed).days, "offer": offer,
                          "open": (m38 or {}).get("open"), "firstClose": (m38 or {}).get("firstClose"),
                          "openVsOffer": pct((m38 or {}).get("open"), offer), "firstDayRet": pct((m38 or {}).get("firstClose"), offer),
                          "instComp": dm.get("instComp"), "commit": dm.get("commit"), "uw38": dm.get("uw38"),
                          "band": dm.get("band"), "bandPos": band_pos(offer, dm.get("band")), "delisted": True})
            continue
        if not bars:
            continue
        sp = spac_by.get(code)
        if sp:                       # 스팩합병: 공모가 대신 합병가액(기준가)
            m38 = mp = None
            offer = manual.get(code) or sp.get("base")
            adj = 1.0 if manual.get(code) else (sp.get("adj") or 1.0)
            # 상장 뒤 무상증자·액면분할·병합으로 수정주가가 다시 계산되면(시세 전체를 새로 받음) 합병 첫날 시가가 바뀐다.
            # 처음 본 첫날 시가(openRef)와 지금 시가의 비율만큼 adj도 바꿔야 공모가(기준가) 대비 수익률이 맞는다(핑거스토리 무상증자).
            o_now = next((b[1] for b in bars if b[0] >= sp["mergeDate"]), None)
            c_ = spac_cache.get(code)
            # 거래소 원자료(수정 전)에 합병 첫날 시가가 있으면 그 비율이 정확한 수정 비율: 기준가(스팩 2,000원·합병가액)는
            # 합병 첫날의 실제 주가 단위라서, 그 뒤 병합·분할·무상증자 배수만 곱하면 된다. (openRef는 KRX 시세로 바꾼 뒤
            # 이미 수정된 시가로 처음 기록된 종목이 많아 adj가 1로 남음 → 컴투스엔 시초가 수익률 2,487%처럼 부풀려짐)
            kr_md = (krx.raw_bars(PRICE_CODE.get(code, code), bars[0][0])[:1]
                     if KRX_ON and not manual.get(code) else [])
            if kr_md and kr_md[0][0] == bars[0][0] and kr_md[0][1]:
                adj_k = bars[0][1] / kr_md[0][1]
                adj = 1.0 if abs(adj_k - 1) < 0.002 else adj_k
                c_ = None                                            # openRef 보정은 건너뜀
            if o_now and c_ is not None:
                if not c_.get("openRef"):
                    c_["openRef"] = o_now
                    spac_cache_p.write_text(json.dumps(spac_cache, ensure_ascii=False, indent=1), "utf-8")
                elif abs(o_now / c_["openRef"] - 1) >= 0.03:
                    adj = adj * o_now / c_["openRef"]
                    log(f"  - {name}: 합병 뒤 수정주가 변경(첫날 시가 {c_['openRef']:,}→{o_now:,}원) → 기준가 조정 {adj:.4f}")
        else:
            m38 = mrow(listed, offers38, -7, 7)
            mp = mrow(listed, pub_offers, -10, 10)
            offer = (manual.get(code) or (mp or {}).get("offer") or (m38 or {}).get("offer") or (prev.get(code) or {}).get("offer")
                     or (mrow(listed, memo_offers, -3, 3) or {}).get("offer"))
            # 네이버 일봉은 무상증자·액면분할이 반영된 '수정주가'. 38의 실제 시초가와 비교해 비율(adj)을 구해
            # 공모가도 같은 기준으로 바꿔 수익률을 계산한다. (예: 무상증자 1:1 → adj 0.5)
            kr0 = krx.raw_bars(PRICE_CODE.get(code, code), listed.isoformat())[:1] if KRX_ON else []
            if kr0 and kr0[0][0] <= (listed + timedelta(days=5)).isoformat():   # 거래소 상장일 실제 시가·종가(수정 전)
                m38 = {**(m38 or {}), "open": kr0[0][1], "firstClose": kr0[0][4], "_krx": True}
            raw_open = (m38 or {}).get("open")
            if not (m38 or {}).get("_krx") and (raw_open and offer and not tick_ok(raw_open) and tick_ok(bars[0][1])
                    and 0.6 <= bars[0][1] / offer <= 4.0):           # 38 시초가가 호가 단위에 안 맞음 → 38 오기, 시세 그대로
                log(f"  - {name}: 38 시초가 {raw_open:,}원이 호가 단위와 안 맞아 무시(시세 시가 {bars[0][1]:,}원)")
                m38 = {k: v for k, v in m38.items() if k not in ("open", "firstClose")}
                raw_open = None
            adj = bars[0][1] / raw_open if raw_open else 1.0
            if abs(adj - 1) < (0.002 if (m38 or {}).get("_krx") else 0.03):   # 거래소 원자료끼리 비교면 거의 정확
                adj = 1.0
            if not raw_open and code in ADJ_FIX:
                adj = ADJ_FIX[code]
        offer_adj = offer * adj if offer else None
        dm = {} if sp else (mrow(listed, demand38, -60, 0) or {})
        sector = None if pd.isna(row["sector"]) else str(row["sector"])
        (PRICES / f"{code}.json").write_text(json.dumps(bars, separators=(",", ":")), "utf-8")
        if not sp:                   # 확률 모델·비교 통계는 공모 상장만
            universe.append({"code": code, "listed": listed.isoformat(), "offer": offer_adj, "bars": bars,
                             "uw": dm.get("uw38"), "sector": sector,
                             "firstRet": pct(bars[0][4], offer_adj), "nowRet": pct(bars[-1][4], offer_adj)})
        if not show:
            continue

        lt = str(row.get("listType") or "")
        if not offer and not any(k in lt for k in ("이전", "합병")) and not sp:
            missing.append((code, name))
        closes = [b[4] for b in bars]
        val20 = [b[4] * b[5] for b in bars[-20:]]
        price, peak = closes[-1], max(b[2] for b in bars)
        ma20 = round(sum(closes[-20:]) / min(20, len(closes)))
        items.append({
            "code": code, "name": name, "market": row["market"], "listType": row.get("listType"),
            "sector": sector,
            "product": clean_product(row["product"], name),
            "listed": listed.isoformat(), "days": (today - listed).days, "tradingDays": len(bars),
            "offer": offer, "offerAdj": round(offer_adj) if offer_adj and adj != 1 else None, "adj": round(adj, 4),
            "open": (m38 or {}).get("open") or round(bars[0][1] / adj),
            "firstClose": first_close(bars, m38, adj),
            "openAdj": bars[0][1], "price": price, "asOf": bars[-1][0],
            "adjSrc": "spac" if sp else ("KRX" if (m38 or {}).get("_krx") else "38" if (m38 or {}).get("open") else ("수작업" if code in ADJ_FIX else "none")),
            "retVsOpen": pct(price, bars[0][1]), "retVsOffer": pct(price, offer_adj),
            "openVsOffer": (pct((m38 or {}).get("open") or bars[0][1], offer) if adj == 1      # 조정 3% 미만: 화면의 시초가 그대로
                            else pct(bars[0][1], offer_adj)),
            "peak": peak, "fromPeak": pct(price, peak),
            "ret5d": pct(price, closes[-6]) if len(closes) > 5 else None,
            "ret20d": pct(price, closes[-21]) if len(closes) > 20 else None,
            "ma20": ma20, "aboveMa20": price >= ma20,
            "instComp": dm.get("instComp"), "commit": dm.get("commit"), "uw38": dm.get("uw38"),
            "band": dm.get("band"), "bandPos": band_pos(offer, dm.get("band")),
            "firstDayRet": pct(first_close(bars, m38, adj), offer) if adj == 1 else pct(bars[0][4], offer_adj),
            **horizon_returns(bars, listed, offer_adj),
            "tradeValue20": round(sum(val20) / len(val20)) if val20 else None,
            **({"delisted": True} if dl else {}),
            **({"spac": True, "baseSrc": "직접 입력" if manual.get(code) else sp.get("baseSrc"),
                "uw38": sp.get("uw"),
                # 예비심사 목록과 이름이 한 번 안 맞으면(KIND 응답 차이) 청구일이 사라졌다 돌아오므로 지난 값 유지(오아 2026-12-24)
                "spacApplied": (sp["applied"].isoformat() if sp.get("applied")
                                else (prev.get(code) or {}).get("spacApplied")),
                "spacRcpNo": sp.get("rcpNo")} if sp else {}),
        })
        if (i + 1) % 25 == 0:
            log(f"  … {i + 1}/{len(listings)}")

    log(f"[시세] KRX {n_fetch['krx']}개 · 네이버 최근분 {n_fetch['recent']}개 · 네이버 전체 {n_fetch['full']}개")

    # ---- 확률 모델
    log(f"[모델] 표본 종목 {len(universe)}개로 학습")
    mdl = SimilarCaseModel(universe)
    by_code = {u["code"]: u for u in universe}
    for it in items:
        u = by_code.get(it["code"])
        if u and len(u["bars"]) > 10:
            t = len(u["bars"]) - 1
            it["prob"] = mdl.predict(features(u["bars"], t, u["offer"]), exclude_code=it["code"])
        else:
            it["prob"] = None
    try:
        calib = mdl.backtest(universe, (today - timedelta(days=365 * 2)).isoformat())
    except Exception as e:
        log(f"[모델] 검증 실패: {e}")
        calib = []
    model_meta = {"samples": int(len(mdl.y)), "stocks": len(universe),
                  "base": round(mdl.base * 100, 1) if mdl.base is not None else None,
                  "horizonDays": 60, "calibration": calib}

    # ---- 비교 통계: 같은 업종 / 같은 주관사의 과거 공모주 성과
    add_peer_stats(items, universe, today)

    # ---- 1차 저장 (아래 DART 단계가 오래 걸려도 목록·차트는 먼저 확보)
    #      상세 단계에서 채우는 값(트랙·PER·유통물량 등)은 지난번 값을 그대로 옮겨 둔다
    #      → 실행이 중간에 끊겨도 사이트에서 그 칸들이 비지 않게
    early = []
    for it in items:
        old = prev.get(it["code"]) or {}
        early.append({**{k: v for k, v in old.items() if k not in it}, **it})
    save(early, model_meta, missing, dart_on=bool(DART_KEY))

    # ---- 상세(DART·시장지표)
    t0 = time.time()
    log(f"[시간] 시세 단계 끝: 시작 후 {mins():.0f}분")
    left = 0
    if not dt:
        log("[DART] DART_API_KEY 가 없어 유통물량·사업요약·공시는 건너뜁니다.")
    ai_budget = MAX_AI_PER_RUN
    manual_tracks = load_manual_tracks()
    try:                                            # 사람이 원문을 보고 넣은 비교회사(부문별·기간별 평균 등 자동으로 못 맞추는 문서)
        peers_manual = {k: v for k, v in json.loads((DATA / "peers_manual.json").read_text("utf-8")).items() if not k.startswith("_")}
    except Exception:
        peers_manual = {}
    try:
        peers_found = {k: v for k, v in json.loads((DATA / "peers_found.json").read_text("utf-8")).items() if not k.startswith("_")}
    except Exception:
        peers_found = {}
    # 상장트랙 기준: KIND 특례상장·성장성특례 목록(거래소 공식). 목록을 받으면 '없는 회사 = 특례 아님'으로 확정
    special_cache = DATA / "kind_special.json"       # 마지막으로 성공한 목록(실패하면 이걸 씀)
    try:
        special = kindlib.special_listings(range(SINCE.year, today.year + 1), DATA / "debug", log)
        if len([k for k in special if not k.startswith("#")]) >= 20:
            special_cache.write_text(json.dumps(special, ensure_ascii=False), "utf-8")
    except Exception as e:
        special = json.loads(special_cache.read_text("utf-8")) if special_cache.exists() else {}
        log(f"[KIND 기술성장기업] 실패 → " + (f"지난번 저장 목록 {len(special)}건 사용" if special
                                       else "증권신고서(본문·할인율)로 판별") + f": {e}")
    try:
        growth = kindlib.growth_listings(log)
    except Exception as e:
        log(f"[KIND 성장성특례] 실패: {e}")
        growth = set()
    if 0 < len([k for k in special if not k.startswith("#")]) < 20:                       # 너무 적으면 목록을 제대로 못 받은 것 → 쓰지 않음
        log(f"[KIND 기술성장기업] {len(special)}개뿐이라 사용하지 않음")
        special = {}
    special_n = {(k if k.startswith("#") else pipelib.norm(k)): v for k, v in special.items()}
    growth_n = {(k if k.startswith("#") else pipelib.norm(k)) for k in growth}

    # 막 상장한 회사는 KIND 기술성장기업 목록에 늦게 올라오므로, 공모 진행 시트에서 읽었던 트랙·등급을 이어 씀
    recent_off = {}
    try:                                            # 공모 진행 중에 읽어 둔 트랙·등급(상장 후 사라지지 않게 따로 보관한 것)
        for nm_, x in json.loads((DATA / "offer_memory.json").read_text("utf-8")).items():
            recent_off[pipelib.norm(nm_)] = x
    except Exception:
        pass
    try:
        for x in json.loads((DATA / "pipeline.json").read_text("utf-8")).get("offering", []):
            if x.get("name"):
                recent_off[pipelib.norm(x["name"])] = x
    except Exception:
        pass

    def resolve_track(it, doc_track, ev=None):
        tg = (DETAIL_CACHE.get(it["code"]) or {}).get("techGrades") if "DETAIL_CACHE" in globals() else None
        if doc_track in (None, "", "일반", "기술특례(기술평가)") and re.search(r"사업\s*모델\s*(기업|평가|특례)", " ".join(
                [str(ev or ""), str((tg or {}).get("ev") or "") if isinstance(tg, dict) else ""])):
            doc_track = "기술특례(사업모델)"            # '기술성장기업특례(사업모델기업)', 'KRX 사업모델평가' 문장
        if ev is not None and doc_track and doc_track != "일반" and dartlib.bad_track_evidence(ev):
            doc_track = "일반"                          # 근거 문장이 비교회사 이야기 → 신고서 트랙으로 쓰지 않음
        if it["code"] in manual_tracks:
            return manual_tracks[it["code"]], "직접 입력"
        n, c5 = pipelib.norm(it["name"]), "#" + it["code"][:5]   # 이름이 바뀌어도 종목코드로 찾음
        if n in growth_n or c5 in growth_n:
            return "성장성 추천", "KIND 성장성특례 목록"
        if special_n:
            hit = special_n.get(c5) if c5 in special_n else special_n.get(n)
            if hit is not None:
                kt = kindlib.track_from_kind(hit)
                if kt == "기술특례(기술평가)" and doc_track in ("기술특례(사업모델)", "기술특례(소부장)", "성장성 추천"):
                    kt = doc_track                      # KIND에 세부유형이 없으면 신고서 문장으로 보완
                return kt, "KIND 기술성장기업 목록"
            if doc_track == "이익미실현(테슬라)":       # 이익미실현은 기술성장기업 목록 대상이 아님
                return doc_track, "증권신고서"
            lt = str(it.get("listType") or "")
            if not it.get("offer") and any(k in lt for k in ("이전", "합병")):
                return "공모 없음(스팩합병·이전상장)", "KIND 상장유형"
            try:
                fresh = (today - date.fromisoformat(str(it.get("listed"))[:10])).days <= 120
            except Exception:
                fresh = False
            t2 = doc_track or (recent_off.get(n) or {}).get("track")
            if fresh and t2 and (str(t2).startswith("기술특례") or t2 == "성장성 추천"):
                return t2, "증권신고서(KIND 목록 반영 전)"
            return "일반", "KIND 기술성장기업 목록에 없음"
        return doc_track, "증권신고서"

    # ---- 기술평가 등급 먼저(빠름): 기술평가 특례인데 등급을 아직 못 읽은 종목만 신고서 한 번씩
    if dt:
        n_tg = 0
        for it in items:
            if mins() > 45:
                break
            p = DETAIL / f"{it['code']}.json"     # 스팩합병사도 합병 증권신고서에서 등급을 읽는다
            try:
                det = json.loads(p.read_text("utf-8")) if p.exists() else {}
            except Exception:
                continue
            rc = det.get("rcpNo") or (recent_off.get(pipelib.norm(it["name"])) or {}).get("rcpNo")   # 막 상장: 공모 때 신고서
            if (det.get("techVer") == 10 and (det.get("techGrades") or det.get("techTry", 0) >= TECH_TRY)) or not rc:
                continue
            if not has_tech_eval(resolve_track(it, det.get("track"), det.get("trackEvidence") or "")[0]):
                continue
            try:
                corp_ = None
                if not it.get("spac") and det.get("rcpNo") == rc:
                    corp_ = dt.corp_code(it["code"]) or dt.corp_by_name(it["name"])
                xml, g = doc_with_fallback(dt, {"rcept_no": rc}, corp_, date.fromisoformat(it["listed"]), allow=bool(corp_))
                if g.get("report_nm"):
                    det["rcpNo"], det["rcpTitle"] = g["rcept_no"], re.sub(r"\s+", " ", g["report_nm"]).strip()
                plain = dartlib.strip_tags(re.sub(r"</(P|TD|TE|TH|TU|TR|TITLE)>", "\n", xml, flags=re.I))
                det["techGrades"] = dartlib.tech_grades(plain)
                if not det["techGrades"] and len(dartlib.TECH_MISS) < 120:
                    dartlib.TECH_MISS.append({"name": it["name"], "listed": it.get("listed"), "snips": dartlib.tech_snips(plain)})
                det["techVer"] = 10
                det["techTry"] = TECH_TRY
                p.write_text(json.dumps(det, ensure_ascii=False), "utf-8")
                n_tg += 1
            except Exception as e:
                log(f"  - {it['name']} 기술평가 등급 실패: {e}")
        log(f"[기술평가 등급] 이번에 {n_tg}개 읽음 (시작 후 {mins():.0f}분)")
    no_doc = {}

    def _peer_missing(it):                         # 비교회사가 빈 문서부터 다시 읽음(시간 제한 안에 먼저 처리)
        try:
            d_ = json.loads((DETAIL / f"{it['code']}.json").read_text("utf-8"))
        except Exception:
            return False
        ps_ = (d_.get("valuation") or {}).get("peers") or []
        return (it.get("listType") == "신규상장" and d_.get("fixVer", 0) < FIX_VER
                and (not ps_ or len({x.get("v") for x in ps_}) == 1))

    for it in sorted(items, key=lambda x: not _peer_missing(x)):   # 목록 순서는 그대로(처리 순서만 바꿈)
        p = DETAIL / f"{it['code']}.json"
        try:
            det = json.loads(p.read_text("utf-8")) if p.exists() else {}
        except Exception:
            det = {}
        pf = peers_found.get(it["code"])           # 미리 원문에서 찾아 둔 비교회사: 상세가 비었을 때만 채움
        ps0 = (det.get("valuation") or {}).get("peers") or []
        if pf and (not ps0 or len({x.get("v") for x in ps0}) == 1):
            det["valuation"] = {**(det.get("valuation") or {}), **pf}
            det["fixVer"] = FIX_VER
        fetched = det.get("marketFetched")
        stale = not fetched or (today - date.fromisoformat(fetched)).days >= 7
        if (today - date.fromisoformat(it["listed"])).days <= HEAVY_DAYS or stale or not det.get("market"):
            fm = fetch_market(PRICE_CODE.get(it["code"], it["code"]))
            if fm:
                det["market"], det["marketAt"] = fm, None      # 새로 받았으면 주식수 다시 계산
                det["marketFetched"] = today.isoformat()
            det.setdefault("market", {})
        if KRX_ON:                                     # 시총·52주 최고/최저는 거래소 자료로(나머지 PER·PBR 등은 그대로)
            pc_ = PRICE_CODE.get(it["code"], it["code"])
            lt_ = krx.latest(pc_)
            if lt_ and not it.get("delisted"):
                mk = dict(det.get("market") or {})
                cap = lt_[7]
                if cap:
                    jo, ek = divmod(round(cap / 1e8), 10000)
                    mk["시총"] = (f"{jo}조 {ek:,}억" if ek else f"{jo}조") if jo else f"{ek:,}억"
                yr = [b for b in krx.adjusted(pc_, (date.fromisoformat(lt_[0]) - timedelta(days=365)).isoformat())]
                if yr:
                    mk["52주 최고"], mk["52주 최저"] = f"{max(b[2] for b in yr):,}", f"{min(b[3] for b in yr):,}"
                det["market"] = mk
        if dt and mins() < LIGHT_UNTIL_MIN:   # 2015년 이후 전 종목 증권신고서(PER·Peer group·공모할인율). 최근 상장부터
            try:
                heavy = mins() < DOC_UNTIL_MIN
                if not heavy and (not det.get("dartDone") or det.get("parseVer", 1) < PARSE_VER):
                    left += 1
                disc_at = det.get("discAt")
                recent2y = (today - date.fromisoformat(it["listed"])).days <= HEAVY_DAYS
                light = recent2y or not disc_at or (today - date.fromisoformat(disc_at)).days >= 7   # 오래된 종목 공시는 주 1회
                ai_budget = dart_detail(dt, it["code"], it["name"], date.fromisoformat(it["listed"]), det, ai_budget, heavy,
                                       spac=bool(it.get("spac")), light=light,
                                       want_demand=(it.get("instComp") is None or it.get("commit") is None) and it.get("listType") == "신규상장",
                                       tech=has_tech_eval(resolve_track(it, det.get("track"), det.get("trackEvidence") or "")[0]))
            except Exception as e:
                log(f"  - {it['name']} DART 전체 실패: {e}")
        # 목록 화면용 요약 필드
        globals().setdefault("DETAIL_CACHE", {})[it["code"]] = det
        it["track"], it["trackSrc"] = resolve_track(it, det.get("track"), det.get("trackEvidence") or "")
        if it["track"] is None and det.get("dartStatus", "").startswith("증권신고서 없음"):
            it["track"] = "공모 없음(스팩합병·이전상장)"
        tl_fix = dartlib.diluted_series_fix(det)          # 기간별 표에 '행사 시(희석)' 칸이 같이 있으면 공모 후 기준 칸으로 다시 계산
        if tl_fix:
            log(f"[점검] {it['name']} 유통가능물량: 희석 기준 칸 대신 공모 후 기준 칸 {det.get('floatAtListing')}→{tl_fix[0]['pct']}%")
            det["lockup"] = tl_fix
            det["floatAtListing"] = next((p_["pct"] for p_ in tl_fix if p_["m"] == 0), det.get("floatAtListing"))
        it["floatAtListing"] = det.get("floatAtListing")
        dd = det.get("demandDoc") or {}            # 수요예측 결과(기관경쟁률·확약비율)는 DART 투자설명서 값이 우선, 없을 때만 38
        if (dd.get("qty") or 0) < 1_000_000:       # 신청수량이 너무 적으면 다른 표(우리사주 등)를 읽은 것(LG씨엔에스) → 안 씀
            dd = {}
        for k_ in ("instComp", "commit"):
            v38, vd = it.get(k_), dd.get(k_)
            if vd is None:
                if v38 is not None:
                    it[k_ + "Src"] = "38"
                continue
            if k_ == "commit" and vd == 0 and v38:  # 확약 행을 하나도 못 읽은 것(확약 0%) → 38 값 유지
                log(f"[점검] {it['name']} 확약비율 투자설명서 0% (확약 행 못 읽음) → 38 {v38}% 유지")
                it[k_ + "Src"] = "38"
                continue
            if (k_ == "instComp" and v38 is not None and dd.get("compSrc") != "row"
                    and abs(v38 - vd) > 0.05 * v38):
                # 투자설명서에 '경쟁률' 행이 없어 신청수량 ÷ 신고서상 기관 배정주식수(범위면 최대)로 계산한 값 → 실제 배정 기준인 38(회사 발표) 유지
                # (2026-12-17: 알지노믹스 38 1,871 vs 계산 849, 필에너지 1,812 vs 1,275 — 계산 분모가 배정 범위 상단이라 낮게/높게 나옴)
                log(f"[점검] {it['name']} 기관경쟁률 투자설명서 계산값 {vd}(배정주식수 기준 추정) vs 38 {v38} → 38 유지")
                it["instCompDoc"] = vd
                it[k_ + "Src"] = "38"
                continue
            if k_ == "commit" and v38 is not None and abs(v38 - vd) > max(1.0, 0.1 * v38):
                # 확약비율이 38(회사 발표)과 크게 다르면 투자설명서 표를 잘못 읽은 것(확약 기간 행을 빠뜨리거나 두 번 셈)으로 보고 38 유지
                # (2026-12-24 확인: 케이엔알시스템 발표 31.86% vs 표 읽기 15.93%, 큐리오시스 발표 55.67%(15일+1개월+3개월 합) vs 67.57%)
                log(f"[점검] {it['name']} 확약비율 투자설명서 표 읽기 {vd}% vs 38 {v38}% → 차이가 커서 38 유지")
                it["commitDoc"] = vd
                it[k_ + "Src"] = "38"
                continue
            if v38 is not None and abs(v38 - vd) > max(1 if k_ == "instComp" else 0.5, 0.02 * v38):
                log(f"[점검] {it['name']} {'기관경쟁률' if k_ == 'instComp' else '확약비율'} 38 {v38} → 투자설명서(DART) {vd}")
                it[k_ + "38"] = v38
            it[k_] = vd
            it[k_ + "Src"] = "투자설명서"
        # 공모가 산정 근거(증권신고서 'Ⅳ. 인수인의 의견') → 상장완료 표에 바로 보이도록 요약
        v = valuation.sanitize(det.get("valuation")) or {}   # 비교회사 평균 = 적용 배수 재검증(제외 회사·기간 칸 정리)
        bdoc_ = v.get("bandDoc")                            # 희망밴드도 DART 신고서(투자설명서) 값이 우선, 숫자가 깨졌으면 38
        if sane_band(bdoc_) and not it.get("spac"):
            b38, o_ = it.get("band"), it.get("offer")
            bdoc_ = [int(bdoc_[0]), int(bdoc_[1])]
            if b38 and list(b38) != bdoc_:
                if o_ and sane_band(b38) and b38[0] <= o_ <= b38[1] and not (bdoc_[0] * 0.97 <= o_ <= bdoc_[1] * 1.03):
                    # 확정 공모가가 38 밴드 안인데 문서 밴드 밖 = 정정 전(최초) 밴드를 읽은 것(이엘피 22,000~25,000 → 정정 17,000~20,000)
                    log(f"[점검] {it['name']} 희망밴드 문서 {bdoc_}는 정정 전 값으로 보여 38 {b38} 유지")
                    bdoc_ = None
                else:
                    log(f"[점검] {it['name']} 희망밴드 38 {b38} → 신고서(DART) {bdoc_}")
            if bdoc_:
                it["band"] = bdoc_
                it["bandPos"] = band_pos(o_, bdoc_) if o_ else it.get("bandPos")
        fair = v.get("fairValue")
        disc_b = v.get("discountRange")
        bd = it.get("band") or v.get("bandDoc")
        if fair and bd and fair < bd[0] * 0.9:             # 평가가액을 잘못 읽은 경우(예: 14원) → 할인율·밴드로 다시 계산
            ok_disc = [x for x in (disc_b or []) if 0 < x < 80]
            fair = round(bd[1] / (1 - min(ok_disc) / 100)) if ok_disc else None
        if disc_b and any(x < 0 or x >= 80 for x in disc_b):
            disc_b = None
        # 할인율 = 1 − 희망밴드 ÷ 주당 평가가액. 기준 밴드는 최종으로 고른 밴드(온전할 때):
        # 문서 밴드가 깨졌거나([32000, 32000] 아이스크림미디어·[10000, 10000] 아이빔테크놀로지) 정정 전 밴드면(이엘피 22,000~25,000)
        # 그 밴드로 다시 계산한 할인율이 틀림
        bdoc = bd if sane_band(bd) else (v.get("bandDoc") or bd)
        bdoc_raw = v.get("bandDoc")
        stale_doc = bool(sane_band(bdoc_raw) and sane_band(bd) and list(bdoc_raw) != list(bd))
        if fair and bdoc and len(bdoc) == 2 and not it.get("spac"):   # 이 정의와 1.5%p 넘게 다르면 다른 % 를 잘못 읽은 것 → 다시 계산
            calc = sorted(round((1 - x / fair) * 100, 2) for x in bdoc)
            # 문서 할인율 범위의 폭은 밴드 폭과 맞아야 한다: (1−큰 할인율)/(1−작은 할인율) = 밴드 하단/상단.
            # 안 맞으면(예: 21.9~22.1%, 4~6%) 다른 % 를 읽은 것 → 평가가액·밴드로 다시 계산
            lo, hi = sorted(bdoc)
            off_width = disc_b and abs((1 - max(disc_b) / 100) / (1 - min(disc_b) / 100) - lo / hi) > 0.02
            if all(0 <= x < 80 for x in calc) and (not disc_b or off_width or stale_doc):
                disc_b = calc
            elif disc_b and lo < hi and min(disc_b) < max(disc_b):
                # 문서 할인율 범위가 밴드 양 끝과 같은 평가가액을 가리키는데(1% 안) 읽은 평가가액과 3% 넘게 다르면
                # 평가가액을 다른 숫자(조정 전 값·다른 행)로 읽은 것 → 문서 할인율이 기준으로 쓴 평가가액으로
                # (2026-12-18 점검: 쏘카 61,934 → 65,312, 넷마블 148,312 → 198,383, 코리아에셋투자증권 8,367 → 11,547)
                i_hi, i_lo = hi / (1 - min(disc_b) / 100), lo / (1 - max(disc_b) / 100)
                if abs(i_hi / i_lo - 1) <= 0.01 and abs(i_hi / fair - 1) > 0.03:
                    nf = round((i_hi + i_lo) / 2)
                    log(f"[점검] {it['name']} 주당 평가가액 {fair} → {nf} (신고서 할인율 {disc_b}·밴드 {list(bdoc)} 기준)")
                    fair = nf
        it["valMethod"] = v.get("method")
        it["valMult"] = v.get("appliedMult")
        it["fairValue"] = fair
        it["discBand"] = disc_b
        if not it.get("band") and v.get("bandDoc") and not it.get("spac"):     # 38에 없으면 신고서의 희망밴드
            it["band"] = v["bandDoc"]
        it["discOffer"] = round((1 - it["offer"] / fair) * 100, 1) if fair and it.get("offer") and not it.get("spac") else None
        it["peers"] = [{"n": valuation._name(x["name"]), "v": x["v"]} for x in (v.get("peers") or []) if valuation._is_name(x["name"])]
        it["peerChecked"] = bool(v.get("peerChecked"))
        pm = peers_manual.get(it["code"])
        if pm:
            it["peers"] = [{"n": n, "v": x} for n, x in pm["peers"]]
            it["peerChecked"] = bool(pm.get("checked"))
            it["valMethod"] = pm.get("method") or it.get("valMethod")
            it["valMult"] = pm.get("mult")
            it["peerNote"] = pm.get("note")
            it["peerSrc"] = "수작업(원문 확인)"
        it["trackManual"] = it["code"] in manual_tracks
        # 공모 데이터 시트용(증권신고서·주요정보)
        tl = det.get("lockup") or []
        for key, m in (("float1m", 1), ("float3m", 3), ("float6m", 6), ("float1y", 12)):
            pts = [x["pct"] for x in tl if x["m"] <= m]
            it[key] = pts[-1] if pts else None
        if det.get("totalShares") and not sane_total(det["totalShares"], det.get("shares")):
            det["totalShares"] = None                      # 잘못 읽은 상장예정주식수 → 다음에 신고서 다시 읽게
            det["parseVer"] = 0
        it["totalShares"] = det.get("totalShares")
        it["techGrades"] = det.get("techGrades") or (recent_off.get(pipelib.norm(it["name"])) or {}).get("techGrades") or None
        it["techGrades"] = clean_tech_ev(it["techGrades"])
        if it.get("track") in ("일반", "이익미실현(테슬라)"):
            it["techGrades"] = None                        # 기술평가 특례가 아니면 신고서의 다른 '등급' 문장(창투사 평가 등)은 쓰지 않음
        it["offerShares"] = det.get("shares")
        # 공모금액 = 공모주식수 × 확정 공모가. (DART 주요정보의 금액은 희망가 하단 기준이라 확정가와 다를 수 있음)
        it["offerAmount"] = (round(det["shares"] * it["offer"]) if det.get("shares") and it.get("offer") and not it.get("spac")
                             else det.get("amount"))
        # 공모자금 사용 목적: 단위·10배 오기·합계 줄 보정 + 공모 규모와 맞는지 점검(희망가 하단 기준 금액과 비교)
        det.setdefault("fundUseRaw", det.get("fundUse"))           # 처음 한 번: 지금 값을 원래 값으로 보관
        det["fundUse"], det["fundChk"] = dartlib.fund_fix(det.get("fundUseRaw"), det.get("amount"), det.get("oldShareRatio"))
        fd = det.get("fundDoc") or {}
        oa = dartlib.doc_offer_amount(fd, det.get("oldShareRatio"))
        orr = det.get("oldShareRatio") or 0
        if (oa and det.get("shares") and it.get("offer") and orr >= 10
                and abs(oa / (det["shares"] * it["offer"]) - (1 - orr / 100)) < 0.02):
            # 원문 총액이 신주 몫만(공모주식수 × 공모가 × (1 − 구주매출 비중))인 문서 → 쓰지 않고 공모주식수 × 공모가
            # (우리손에프앤지: 원문 201억 = 1,821만주 × 2,210원 × 50%, 확정 인수대가 12.07억 = 402억 × 3.0%)
            oa = None
        if not oa and not it.get("spac"):
            oa = dartlib.doc_offer_amount_cut(fd, it.get("offer"), det.get("shares"), it.get("band"), det.get("oldShareRatio"))
            if oa:
                log(f"[점검] {it['name']} 공모금액 {det['shares'] * it['offer']:,} → 원문 확정 총액 {oa:,} (밴드 하단 미만 확정 때 공모주식수 축소)")
        if oa and not it.get("spac"):
            it["offerAmount"] = oa                                # 원문(확정공모가 기준) 공모금액이 가장 정확
            if it.get("offer"):
                it["offerShares"] = round(oa / it["offer"])
        od = dartlib.doc_old_ratio(det.get("fundDoc"), it.get("offerAmount"))   # 구주매출 비중: 원문 조달 내역이 더 정확
        if od is not None:
            det["oldShareRatio"] = od
        it["oldShareRatio"] = det.get("oldShareRatio")
        it["uwFee"] = det.get("uwFee")
        fee_base = det.get("amount") or it.get("offerAmount")       # 인수대가와 같은 기준(주요정보 금액)으로 나눈다
        it["_feeBase"] = det.get("amount")                          # quality_pass 에서 확정 공모금액 기준으로 환산할 때 씀(저장 안 됨)
        it["_uwDet"] = [(r.get("amt"), r.get("fee")) for r in (det.get("uwDetail") or []) if r.get("amt") and r.get("fee")]   # 인수인별 인수금액·수수료(저장 안 됨)
        it["uwFeeRate"] = det.get("uwFeeRate") or (round(det["uwFee"] / fee_base * 100, 2)
                                                   if det.get("uwFee") and fee_base else None)
        it["uwFeeRateDoc"] = det.get("uwFeeRateDoc")
        it["uwPerfFee"] = det.get("uwPerfFeeDoc")
        it["perfFeeRate"] = det.get("perfFeeRate")
        it["uwFeeAmtDoc"] = det.get("uwFeeAmtDoc")
        it["_uwFinal"] = det.get("uwFeeAmtFinal")                   # 인수대가 표 합계가 확정 공모가 기준인지(저장 안 됨)
        if not it["uwFee"] and not it["uwFeeAmtDoc"] and it["uwFeeRateDoc"] and it.get("offerAmount"):
            it["uwFee"] = round(it["offerAmount"] * it["uwFeeRateDoc"] / 100)   # 금액이 표에 없으면 공모금액 × 수수료율
        it["uwMethod"] = det.get("uwMethod")
        it["underwriters"] = norm_uw_list(det.get("underwriters") or split_uw(it.get("uw38")))   # 신고서에 없으면 38 주관사(이름 표기 통일)
        it["uwLead"], it["uwSyn"] = split_roles(det.get("uwDetail"), it["underwriters"])   # 주관사(대표·공동) / 인수단(인수회사)
        it["putback"] = det.get("putback")
        if v.get("appliedMult") and fair and it.get("offer") and not it.get("spac"):
            it["impliedMult"] = round(v["appliedMult"] * it["offer"] / fair, 2)   # 확정공모가 기준 실제 배수
        it["rcpNo"] = det.get("rcpNo")
        it["marcap"] = det["market"].get("시총")
        mc = parse_won(it["marcap"])
        if mc and it.get("price") and det.get("market"):
            if det.get("marketAt") is None or not det.get("sharesOut") or det.get("sharesAdj") != it.get("adj"):
                so_new = round(mc / it["price"])                    # 받은 날 기준 상장주식수
                so_old = det.get("sharesOut")
                # 시총이 '억' 단위 반올림이라 역산 주식수가 매일 조금씩 흔들림 → 반올림 오차 안이면 기존 값 유지(공모시총 떨림 방지)
                tol = max(0.002, 0.6e8 / mc)
                if not (so_old and det.get("sharesAdj") == it.get("adj") and abs(so_new / so_old - 1) <= tol):
                    det["sharesOut"] = so_new
                det["marketAt"] = it["asOf"]
                det["sharesAdj"] = it.get("adj")
        so = det.get("sharesOut")
        so_then = so * (det.get("sharesAdj") or 1.0) if so else None    # 상장 당시 기준 주식수(병합·분할·무상증자 되돌림)
        if so_then and det.get("totalShares") and det["totalShares"] > so_then * 3:   # 상장예정주식수를 잘못 읽은 경우
            det["totalShares"] = None
            it["totalShares"] = None
        fix_adj(it, det, so, dt)
        if so and it.get("price"):
            it["marcapNum"] = round(so * it["price"])
        ts = it.get("totalShares") or det.get("totalShares")
        if not ts and so and not it.get("spac") and it.get("days", 9999) <= 400:
            # 신고서에서 상장예정주식수를 못 읽었으면 상장 후 주식수(무상증자 등은 되돌림)로 대신
            ts = round(so * (det.get("sharesAdj") or 1.0))
            it["totalShares"] = ts
            it["totalSharesSrc"] = "상장주식수"
        k_ts = krx_listing_shares(it) if not it.get("spac") else None
        if k_ts and (not ts or k_ts > ts * 1.15):
            # 거래소(KRX) 상장일 상장주식수가 신고서에서 읽은 값보다 15% 넘게 많으면 신고서 쪽이 보통주 일부(상환전환우선주 전환분 등
            # 빠진 줄)를 읽은 것 — 신고서 보호예수 표의 지분율도 KRX 주식수 기준(파두: 읽은 값 2,935만 vs 남이현 577만주=12.02% → 4,805만,
            # KRX 4,805만). 공모 시총·유통물량 주식수가 실제와 맞도록 KRX 값을 쓴다. 적은 쪽은 상장 뒤 상장분이 있을 수 있어 그대로 둠
            ts = k_ts
            it["totalShares"] = ts
            it["totalSharesSrc"] = "KRX 상장일 상장주식수"
        if it.get("offer"):                                 # 공모 시총 = 상장 당시 주식수 × 공모가(없으면 지금 주식수 × 수정 공모가)
            # 스팩합병: 합병 첫날 거래소 상장주식수 × 기준가(합병가액·스팩 2,000원) = 합병 기준 시총.
            # 지금 주식수를 쓰면 합병 뒤 유상증자·전환 물량까지 들어가 부풀려짐(디와이디 2조)
            k_sp = krx_listing_shares(it) if it.get("spac") else None
            it["marcapAtOffer"] = round(ts * it["offer"]) if ts and not it.get("spac") else (
                round(k_sp * it["offer"]) if k_sp else
                round(so * (it.get("offerAdj") or it["offer"])) if so else None)
        fin = det.get("fin") or {}
        it["opLoss"] = fin.get("op") is not None and fin["op"] < 0
        it["mezz"] = any(e.get("tag") == "메자닌(CB·BW·EB)" for e in det.get("events") or [])
        it["hasLockup"] = bool(det.get("lockup") or det.get("lockupTables"))
        if not det.get("shares") and not det.get("rcpNo"):
            no_doc[it["code"]] = id(it)                  # 신고서를 못 읽은 종목(공모 수치가 비어 있어야 함)
        p.write_text(json.dumps(det, ensure_ascii=False, separators=(",", ":")), "utf-8")
        time.sleep(0.1)

    # ---- 단계별 현황(심사중·승인·공모진행·철회)
    log(f"[시간] 상세 단계 끝: 시작 후 {mins():.0f}분")
    if dt and mins() >= LIGHT_UNTIL_MIN:
        log("[DART] 시간 제한으로 일부 종목의 공시·실적 갱신은 다음 실행 때 합니다.")
    prev_off = {}
    try:
        prev_off = {x["name"]: x for x in json.loads((DATA / "pipeline.json").read_text("utf-8")).get("offering", [])}
    except Exception:
        pass
    KEEP = ("rcpNo", "market", "track", "techGrades", "trackSrc", "trackEvidence", "floatAtListing", "totalShares", "lockup",
            "discountRate", "valuation", "shares", "underwriters", "oldShareRatio", "putback", "fundUse", "fundUseRaw", "fundChk", "fundBase", "fundDoc", "summary")

    enrich_dbg = []

    def enrich_fn(n, f):
        old = prev_off.get(n) or {}
        keep = {k: old[k] for k in KEEP if old.get(k) is not None}
        if mins() >= ENRICH_UNTIL_MIN:               # 시간이 모자라면 지난번 값 그대로
            enrich_dbg.append({"name": n, "note": "시간 초과 → 지난번 값"})
            return keep
        try:
            data = upcoming_detail(dt, n, f)
            enrich_dbg.append({"name": n, "rcpNo": data.get("rcpNo"), "totalShares": data.get("totalShares"),
                               "note": "신고서 못 찾음" if not data else ""})
            return {**keep, **{k: v for k, v in data.items() if v is not None}}
        except Exception as e:
            log(f"  - {n} 공모 신고서 실패: {e}")
            enrich_dbg.append({"name": n, "note": f"오류: {e}"[:200]})
            return keep
    enrich = enrich_fn if dt else None
    try:
        sched = fetch_38_schedule(today, offers38)
    except Exception as e:
        log(f"[38 공모일정] 실패: {e}")
        sched = None
    try:
        wfn = (lambda n, f: dt.find_withdrawal(n, f)) if dt and hasattr(dt, "find_withdrawal") else None   # DART 철회신고서
        pipe = pipelib.build(today, items, merge_schedule(sched, pub_df), inv_df, demand38, enrich, log, withdrawn_fn=wfn)
        pipe["updated"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        try:
            links = spac_merge_links(items, dt) if dt else {}
        except Exception as e:
            log(f"[스팩 합병 연결] 실패(건너뜀): {e}")
            links = {}
        try:
            dl = kindlib.delisted(SINCE.isoformat())
            dl = {spac_key(n): (str(dd)[:10], str(rs)) for n, dd, rs in zip(dl["회사명"], dl["폐지일자"], dl["폐지사유"]) if is_spac(str(n))}
        except Exception as e:
            log(f"[KIND 상장폐지] 실패(건너뜀): {e}")
            dl = None
        spac_status(pipe.get("spacListed", []), links, today, dl)
        pipe["sources"] = {"pubofr": pub_df is not None or (sched is not None and len(sched) > 0),
                           "sched38": sched is not None and len(sched) > 0, "invstg": inv_ok, "dart": bool(dt)}
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "offering_enrich.json").write_text(json.dumps(enrich_dbg, ensure_ascii=False, indent=1), "utf-8")
        try:                                        # KIND 예비심사 상세의 '주요제품'(심사중·승인·공모 진행)
            add_products(pipe, inv_df)
        except Exception as e:
            log(f"[주요제품] 실패: {e}")
        try:                                        # 결정일이 빈 철회·미승인 건은 KIND 상세에서 날짜 확인
            fill_result_dates(pipe)
        except Exception as e:
            log(f"[심사결과일] 실패: {e}")
        for sec_ in ("review", "approved", "offering"):
            for r_ in pipe.get(sec_) or []:
                if isinstance(r_, dict) and r_.get("underwriters"):
                    r_["underwriters"] = norm_uw_list(r_["underwriters"])
                if isinstance(r_, dict) and r_.get("techGrades"):
                    r_["techGrades"] = clean_tech_ev(r_["techGrades"])
                    ev_ = (r_["techGrades"] or {}).get("ev") if isinstance(r_["techGrades"], dict) else None
                    te_ = str(r_.get("trackEvidence") or "")
                    if ev_ and has_tech_eval(r_.get("track")) and not re.search(r"등급|평가|특례", te_):
                        r_["trackEvidence"] = ev_           # 트랙 근거가 엉뚱한 문장(유예기간 요건 등)이면 등급 문장으로
        (DATA / "pipeline.json").write_text(json.dumps(pipe, ensure_ascii=False, separators=(",", ":")), "utf-8")
        try:                                        # 공모 진행 회사의 트랙·등급 보관(상장 직후 KIND 목록 반영 전까지 사용)
            mp_ = DATA / "offer_memory.json"
            mem = json.loads(mp_.read_text("utf-8")) if mp_.exists() else {}
            for x in pipe.get("offering", []):
                if x.get("name") and (x.get("track") or x.get("techGrades") or x.get("offer")):
                    mem[x["name"]] = {k: x.get(k) for k in ("track", "techGrades", "listDate", "rcpNo", "offer", "band")}
            cut = (today - timedelta(days=200)).isoformat()
            mem = {k: v for k, v in mem.items() if not v.get("listDate") or v["listDate"] >= cut}
            mp_.write_text(json.dumps(mem, ensure_ascii=False, indent=1), "utf-8")
        except Exception as e:
            log(f"[공모 보관] 실패: {e}")
        log(f"[단계] 심사중 {len(pipe['review'])} · 승인 {len(pipe['approved'])} · 공모진행 {len(pipe['offering'])} · 철회·미승인 {len(pipe['withdrawn'])}")
    except Exception as e:
        import traceback
        log(f"[단계] 실패(이전 pipeline.json 유지): {e}\n{traceback.format_exc()}")

    if left:
        log(f"[DART] 시간 제한으로 {left}개 종목은 다음 실행 때 이어서 처리합니다.")
    # 안전장치: 신고서를 못 읽은 종목에 다른 종목의 공모 수치가 섞여 들어가면 비운다(원인 추적용 기록 남김)
    DOC_KEYS = ("offerShares", "offerAmount", "totalShares", "float1m", "float3m", "float6m", "float1y", "floatAtListing",
                "peers", "discBand", "discOffer", "fairValue", "valMethod", "valMult", "uwFee", "uwFeeRate", "uwFeeRateDoc",
                "perfFeeRate", "oldShareRatio")
    mix_dbg = []
    for it in items:
        if it["code"] in no_doc and (it.get("offerShares") or it.get("peers") or it.get("uwFee")
                                     or (it.get("totalShares") and it.get("totalSharesSrc") not in ("상장주식수", "KRX 상장일 상장주식수"))):
            mix_dbg.append({"code": it["code"], "name": it["name"], "sameObj": no_doc[it["code"]] == id(it),
                            "vals": {k: it.get(k) for k in ("offerShares", "totalShares", "uwFee")}})
            manual = it.get("peerSrc") == "수작업(원문 확인)"   # 사람이 원문 보고 넣은 비교회사는 지우지 않음
            for k in DOC_KEYS:
                if k == "totalShares" and it.get("totalSharesSrc") in ("상장주식수", "KRX 상장일 상장주식수"):
                    continue
                if manual and k in ("peers", "valMethod", "valMult"):
                    continue
                it[k] = None
            if not manual:
                it["peerChecked"] = False
            it["hasLockup"] = False
    try:
        quality_pass(items, log)
    except Exception as e:
        log(f"[점검] 실패: {e}")
    if mix_dbg:
        log(f"[점검] 신고서 없는 종목에 섞여 든 공모 수치 비움: {[x['name'] for x in mix_dbg]}")
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "mixed_values.json").write_text(json.dumps(mix_dbg, ensure_ascii=False, indent=1), "utf-8")
    save(items, model_meta, missing, dart_on=bool(dt))
    log(f"[완료] {len(items)}개 저장, 공모가 미확인 {len(missing)}개")


def split_uw(text):
    return [u.strip() for u in re.split(r"[,/·]", text or "") if u.strip()]


def summarize_group(rows):
    first = [r["firstRet"] for r in rows if r["firstRet"] is not None]
    now = [r["nowRet"] for r in rows if r["nowRet"] is not None]
    if len(now) < 3:
        return None
    med = lambda v: sorted(v)[len(v) // 2]
    return {"n": len(now), "firstMed": round(med(first), 1) if first else None, "nowMed": round(med(now), 1),
            "aboveOffer": round(sum(1 for v in now if v > 0) / len(now) * 100)}


def add_peer_stats(items, universe, today):
    for it in items:
        others = [u for u in universe if u["code"] != it["code"] and u["listed"] < it["listed"]]
        sec = [u for u in others if it.get("sector") and u.get("sector") == it["sector"]]
        it["sectorStats"] = summarize_group(sec)
        stats = []
        for name in split_uw(it.get("uw38")):
            g = [u for u in others if name in split_uw(u.get("uw"))]
            st = summarize_group(g)
            if st:
                st["name"] = name
                stats.append(st)
        it["uwStats"] = stats


def write_lockups(items):
    """보호예수(의무보유) 해제 일정용 요약 → data/lockups.json
    상장 후 38개월 안 된 종목의 증권신고서 '유통가능물량' 누적표(m=상장 후 개월, pct=누적 유통가능 비율)만 모음."""
    today = datetime.now(KST).date()
    cut = (today - timedelta(days=38 * 31)).isoformat()
    rows = []
    for it in items:
        if not it.get("listed") or it["listed"] < cut:
            continue
        try:
            det = json.loads((DETAIL / f"{it['code']}.json").read_text("utf-8"))
        except Exception:
            continue
        tl = [x for x in (det.get("lockup") or []) if isinstance(x, dict) and x.get("pct") is not None and x.get("m") is not None]
        if len(tl) < 2:
            continue
        rows.append({"code": it["code"], "name": it["name"], "listed": it["listed"], "market": it.get("market"),
                     "listType": it.get("listType"), "spac": bool(it.get("spac")), "sector": it.get("sector"),
                     "uw": it.get("uwLead") or it.get("underwriters") or [], "shares": it.get("totalShares"),
                     "price": it.get("price"), "asOf": it.get("asOf"), "retVsOffer": it.get("retVsOffer"),
                     "commit": it.get("commit"), "lockup": [[x["m"], round(float(x["pct"]), 2)] for x in tl]})
    (DATA / "lockups.json").write_text(json.dumps({"updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "items": rows},
                                                   ensure_ascii=False, separators=(",", ":")), "utf-8")
    return len(rows)


def save(items, model_meta, missing, dart_on):
    items.sort(key=lambda x: x["listed"], reverse=True)
    out = {"updated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "count": len(items),
           "dart": dart_on, "ai": bool(CLAUDE_KEY), "model": model_meta, "items": items}
    out["priceSrc"] = "KRX" if KRX_ON else "naver"
    (DATA / "ipos.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
    try:
        print(f"[보호예수] 해제 일정 {write_lockups(items)}종목 → lockups.json")
    except Exception as e:
        print(f"[보호예수] 해제 일정 만들기 실패: {e}")
    with open(DATA / "missing_offer.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["종목코드", "회사명"])
        w.writerows(missing)
    ev = [{"name": it["name"], "listed": it["listed"], "g": it["techGrades"]} for it in items if it.get("techGrades")]
    if ev:                                          # 읽은 등급과 그 근거 문장(검증용)
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "tech_evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=1), "utf-8")
    if dartlib.TECH_MISS:
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "tech_miss.json").write_text(json.dumps(dartlib.TECH_MISS, ensure_ascii=False, indent=1), "utf-8")
    if dartlib.VAL_DEBUG:                       # 공모가 산정 근거가 잘 읽혔는지 확인용
        (DATA / "debug").mkdir(exist_ok=True)
        (DATA / "debug" / "valuation_sample.json").write_text(
            json.dumps(dartlib.VAL_DEBUG, ensure_ascii=False, indent=1), "utf-8")


if __name__ == "__main__":
    main()
