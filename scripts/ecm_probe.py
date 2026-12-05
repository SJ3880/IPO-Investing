"""일회성 조회(임시 브랜치 전용) 9차: 스팩 최초 투자설명서(전문)에서 발기인 보통주·전환사채"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm9"
OUT.mkdir(parents=True, exist_ok=True)
T = json.load(open(Path(__file__).resolve().parent / "ecm_probe9_t.json", encoding="utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
P = {"tab": (r"구분\s*공모\s*전", 50, 1500), "spontab": (r"발기인\s*구분\s*주식수", 50, 1500), "both": (r"주식과[^.]{0,60}전환사채", 400, 400),
     "cbbuy": (r"전환사채를?\s*(?:인수|취득)", 400, 300), "pre": (r"(?:공모\s*전|현재)\s*주주\s*현황|최대주주\s*및\s*특수관계인의\s*주식소유", 50, 1500),
     "cbholder": (r"(?:사채권자|인수인|인수자)\s*(?:명|현황|내역)?[^.]{0,30}(?:권면|금액)", 100, 1500)}
for nm, v in T.items():
    rec = {"name": nm}
    try:
        rcp = v.get("rcp")
        if not rcp:
            fs = dt.filings(v["cc"], date(2019, 1, 1), date(2026, 12, 5))
            c = sorted([f for f in fs if f["report_nm"].strip() == "투자설명서"], key=lambda f: f["rcept_no"], reverse=True)
            rec["list"] = [(f["rcept_no"], f["report_nm"]) for f in fs][:30]
            rcp = c[0]["rcept_no"] if c else None
        rec["rcp"] = rcp
        if rcp:
            plain = valuation._plain(dt.document_text(rcp))
            rec["len"] = len(plain)
            for k, (p, b, cp) in P.items():
                rec[k] = [plain[max(0, m.start() - b): m.start() + cp] for m in list(re.finditer(p, plain))[:4]]
    except Exception as e:
        rec["err"] = str(e)[:300]
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", nm) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, rec.get("rcp"), rec.get("len"), {k: len(rec.get(k, [])) for k in P}, rec.get("err", ""), flush=True)
