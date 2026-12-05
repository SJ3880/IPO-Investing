"""일회성 조회(임시 브랜치 전용) 4차: 요청서 기준 원문 섹션
- 2026 IPO: [발행조건확정] 신고서의 인수대가 표·성과수수료·의무인수(인수인별)·인수인의 투자내역·기타위험 매도제한
- 2026 스팩합병: 합병신고서의 인수수수료 잔여분·합병자문수수료
- 상장폐지 스팩·발기인 보통주 미추출 스팩: SPAC 신고서의 발기인 투자(보통주·전환사채)
- 12월 해산 예정 스팩 검색(주요사항보고서 해산사유발생)"""
import gzip, json, os, re, sys, time
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm4"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm4_targets.json").read_text("utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")


def secs(plain, pats, cap, n=6):
    out = []
    for p in pats:
        for m in re.finditer(p, plain):
            out.append(plain[max(0, m.start() - 150): m.start() + cap])
            if len(out) >= n:
                return out
    return out


def save(name, rec):
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", name) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)


IPO = {
    "fee": ([r"나\.\s*인수대가에\s*관한\s*사항"], 5000, 3),
    "oblig": ([r"상장주선인의?\s*의무\s*인수", r"의무\s*인수분", r"의무\s*취득분"], 1800, 8),
    "inv": ([r"인수인의?\s*(?:당사|발행회사|회사)?(?:에\s*대한)?\s*(?:증권\s*)?(?:투자|취득)\s*내역"], 6500, 2),
    "risk": ([r"상장주선인[^.]{0,80}(?:매도\s*제한|의무\s*보유|보호\s*예수)", r"매도\s*제한\s*물량"], 2500, 6),
}
for name, rcp in T["ipo"].items():
    rec = {"name": name, "rcp": rcp}
    try:
        plain = valuation._plain(dt.document_text(rcp))
        for k, (pats, cap, n) in IPO.items():
            rec[k] = secs(plain, pats, cap, n)
    except Exception as e:
        rec["err"] = str(e)[:200]
    save("ipo_" + name, rec)
    print("IPO", name, {k: len(rec.get(k) or []) for k in IPO}, flush=True)

for name, rcp in T["merge"].items():
    rec = {"name": name, "rcp": rcp}
    try:
        plain = valuation._plain(dt.document_text(rcp))
        rec["fee"] = secs(plain, [r"합병\s*자문\s*수수료", r"인수\s*수수료", r"수수료[^.]{0,40}(?:지급|잔여|후취)"], 2500, 10)
        rec["spon"] = secs(plain, [r"발기인", r"전환사채"], 2500, 6)
    except Exception as e:
        rec["err"] = str(e)[:200]
    save("merge_" + name, rec)
    print("MERGE", name, len(rec.get("fee") or []), flush=True)

# --- SPAC: 이름으로 회사 찾기(스팩 ↔ 기업인수목적 변형) ---
names = {c: n for c, n in getattr(dt, "_names", {}).items()} if hasattr(dt, "_names") else {}


def find_corp(nm):
    cands = [nm, nm.replace("스팩", "기업인수목적"), nm.replace("호스팩", "호기업인수목적"), nm.replace("스팩", "기업인수목적") + "주식회사"]
    m = re.match(r"(.+?)(?:제)?(\d+)호", nm)
    for c in cands:
        try:
            cc = dt.corp_by_name(c)
        except Exception:
            cc = None
        if cc:
            return cc, c
    return None, None


SP = json.loads((ROOT / "data" / "debug" / "ecm4_spacs.json").read_text("utf-8"))
for nm in SP:
    rec = {"name": nm}
    cc, used = find_corp(nm)
    rec["corp"], rec["used"] = cc, used
    if cc:
        try:
            fs = dt.filings(cc, date(2019, 1, 1), date(2026, 12, 5))
        except Exception as e:
            fs = []; rec["err"] = str(e)[:200]
        rec["filings"] = [(f["rcept_no"], f["report_nm"]) for f in fs][:80]
        pick = [f for f in fs if re.search(r"증권신고서\(지분증권\)|투자설명서", f["report_nm"]) and "합병" not in f["report_nm"]]
        if pick:
            f = sorted(pick, key=lambda f: f["rcept_no"])[-1]
            try:
                plain = valuation._plain(dt.document_text(f["rcept_no"]))
                rec["doc"] = (f["rcept_no"], f["report_nm"])
                rec["spon"] = secs(plain, [r"발기인[^.]{0,60}(?:보유|인수|취득|출자|현황)", r"전환사채의?\s*발행", r"신청일\s*현재\s*주식수", r"인수수수료"], 3000, 8)
            except Exception as e:
                rec["err"] = str(e)[:200]
    save("spac_" + nm, rec)
    print("SPAC", nm, cc, used, len(rec.get("spon") or []), flush=True)

# --- 12월 해산(예정) 스팩 검색 ---
hits = []
for (b, e, ty) in [(date(2026, 10, 1), date(2026, 12, 5), "B"), (date(2026, 10, 1), date(2026, 12, 5), "I")]:
    page = 1
    while True:
        try:
            j = dt._get("list.json", bgn_de=b.strftime("%Y%m%d"), end_de=e.strftime("%Y%m%d"), pblntf_ty=ty, page_no=page, page_count=100).json()
        except Exception as ex:
            print("list err", ex); break
        if j.get("status") != "000":
            break
        for r in j.get("list", []):
            if re.search(r"스팩|기업인수목적", r["corp_name"]) and re.search(r"해산|상장폐지|정리매매|관리종목|합병.*(?:종료|해제|철회)", r["report_nm"]):
                hits.append((r["rcept_dt"], r["corp_name"], r["report_nm"], r["rcept_no"]))
        if page >= int(j.get("total_page", 1)):
            break
        page += 1
        if page > 60:
            break
save("dec_search", {"hits": hits})
print("DEC", len(hits), hits[:40], flush=True)
