"""일회성 조회(임시 브랜치 전용) 5차: 이름이 달라 못 찾은 상장폐지 스팩의 발기인 투자"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm5"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")
Q = {"IBKS제23호스팩": [["제23호"], ["ibks", "아이비케이에스", "아이비케이"]], "KB제25호스팩": [["제25호"], ["kb", "케이비"]], "KB제27호스팩": [["제27호"], ["kb", "케이비"]],
     "SK증권제9호스팩": [["제9호"], ["sk증권", "에스케이증권"]], "SK증권제10호스팩": [["제10호"], ["sk증권", "에스케이증권"]], "SK증권제11호스팩": [["제11호"], ["sk증권", "에스케이증권"]],
     "신영스팩10호": [["10호"], ["신영"]], "에이치엠씨제6호스팩": [["제6호"], ["에이치엠씨", "hmc"]], "교보14호스팩": [["14호"], ["교보"]],
     "한국제12호스팩": [["제12호"], ["한국"]], "한국제13호스팩": [["제13호"], ["한국"]], "신한제11호스팩": [["제11호"], ["신한"]]}


def secs(plain, pats, cap, n=8):
    out = []
    for p in pats:
        for m in re.finditer(p, plain):
            out.append(plain[max(0, m.start() - 150): m.start() + cap])
            if len(out) >= n:
                return out
    return out


for nm, (must, anyof) in Q.items():
    cands = [(k, v) for k, v in dt._by_name.items() if all(m in k for m in must) and any(a in k for a in anyof) and re.search(r"스팩|기업인수목적", k)]
    rec = {"name": nm, "cands": cands[:10], "docs": []}
    for k, cc in cands[:4]:
        try:
            fs = dt.filings(cc, date(2019, 1, 1), date(2026, 12, 5))
        except Exception:
            continue
        pick = sorted([f for f in fs if re.search(r"증권신고서\(지분증권\)|투자설명서", f["report_nm"]) and "합병" not in f["report_nm"]], key=lambda f: f["rcept_no"], reverse=True)
        for f in pick[:3]:
            try:
                plain = valuation._plain(dt.document_text(f["rcept_no"]))
            except Exception as e:
                continue
            rec["docs"].append({"corp": k, "rcp": f["rcept_no"], "title": f["report_nm"],
                                "spon": secs(plain, [r"발기인[^.]{0,60}(?:보유|인수|취득|출자|현황)", r"전환사채의?\s*발행", r"신청일\s*현재\s*주식수", r"인수수수료"], 3000)})
            break
        if rec["docs"]:
            break
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", nm) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, cands[:4], [d["title"] for d in rec["docs"]], flush=True)
