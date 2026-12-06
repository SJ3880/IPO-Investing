"""일회성 조회(임시 브랜치 전용) 10차: 스팩별 증권사 보통주·전환사채 보유 현황"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm10"
OUT.mkdir(parents=True, exist_ok=True)
T = json.load(open(Path(__file__).resolve().parent / "ecm_probe10_t.json", encoding="utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")
P = {"dist": (r"주식의\s*분포", 0, 1800), "pretab": (r"구분\s*공모\s*전", 50, 1600), "sponsor": (r"발기인\s*구분\s*주식수", 0, 1200),
     "cbh": (r"전환사채\s*별\s*주요\s*보유자", 0, 900), "cap": (r"(?:증자\s*\(?감자\)?\s*현황|자본금\s*변동)", 0, 1500),
     "px": (r"1주당\s*[\d,]+\s*원|주당\s*(?:발행|인수|취득)\s*가(?:액|격)?", 300, 300), "lock": (r"보호예수\s*(?:대상|현황|내역)", 0, 1500),
     "own": (r"(?:주주\s*현황|최대주주\s*및\s*특수관계인)", 0, 1500)}
for nm, v in T.items():
    rec = {"name": nm}
    try:
        cc = v.get("cc")
        if not cc:
            cands = [(k, c) for k, c in dt._by_name.items() if re.search(r"스팩|기업인수목적", k) and re.search(r"(?<!\d)" + v["num"] + r"호", k) and any(a in k for a in v["keys"])]
            rec["cands"] = cands[:6]
            cc = cands[0][1] if cands else None
        rec["cc"] = cc
        fs = dt.filings(cc, date(2019, 1, 1), date(2026, 12, 6))
        rec["list"] = [(f["rcept_no"], f["report_nm"]) for f in fs if re.search(r"신고서|투자설명서", f["report_nm"])][:20]
        docs = sorted([f for f in fs if f["report_nm"].strip() == "투자설명서"], key=lambda f: f["rcept_no"], reverse=True)
        docs += sorted([f for f in fs if re.search(r"^증권신고서\(지분증권\)$|발행조건확정", f["report_nm"].strip())], key=lambda f: f["rcept_no"], reverse=True)
        for f in docs[:4]:
            plain = valuation._plain(dt.document_text(f["rcept_no"]))
            got = {k: [plain[max(0, m.start() - b): m.start() + c] for m in list(re.finditer(p, plain))[:4]] for k, (p, b, c) in P.items()}
            if got["dist"] or got["cbh"] or got["pretab"]:
                rec.update(got); rec["rcp"] = f["rcept_no"]; rec["title"] = f["report_nm"]; rec["len"] = len(plain)
                break
    except Exception as e:
        rec["err"] = str(e)[:300]
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", nm) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, rec.get("cc"), rec.get("title"), {k: len(rec.get(k, [])) for k in P}, rec.get("err", ""), flush=True)
