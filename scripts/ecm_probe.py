"""일회성 조회(임시 브랜치 전용) 8차: 최신 투자설명서의 '인수인의 투자내역'·매도제한"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm8"
OUT.mkdir(parents=True, exist_ok=True)
T = json.load(open(Path(__file__).resolve().parent / "ecm_probe8_t.json", encoding="utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
PAT = re.compile(r"인수인의?\s*(?:당사|발행회사|회사)?(?:에\s*대한|에\s*대하여)?\s*(?:증권\s*)?(?:투자|취득)\s*내역|상장주선인의?\s*(?:증권|주식)\s*(?:취득|보유)\s*내역|인수인의?\s*(?:주식|증권)\s*(?:보유|취득)")
SELL = re.compile(r"상장주선인[^.]{0,80}(?:매도|처분|보유)[^.]{0,30}(?:제한|확약|금지)")
for name, v in T.items():
    rec = {"name": name, "code": v["code"], "secs": [], "sell": []}
    try:
        cc = dt.corp_code(v["code"]) if v["code"] else dt.corp_by_name(name)
        fs = dt.filings(cc, date(2025, 6, 1), date(2026, 12, 5))
        docs = sorted([f for f in fs if "투자설명서" in f["report_nm"] and "합병" not in f["report_nm"]], key=lambda f: f["rcept_no"], reverse=True)
        rec["docs"] = [(f["rcept_no"], f["report_nm"]) for f in docs[:4]]
        for f in docs[:2]:
            plain = valuation._plain(dt.document_text(f["rcept_no"]))
            secs = [plain[m.start(): m.start() + 4000] for m in PAT.finditer(plain)][:4]
            if secs:
                rec["rcp"] = f["rcept_no"]; rec["title"] = f["report_nm"]; rec["secs"] = secs
                rec["sell"] = [plain[max(0, m.start() - 600): m.start() + 1200] for m in SELL.finditer(plain)][:4]
                break
    except Exception as e:
        rec["err"] = str(e)[:300]
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", name) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(name, rec.get("title"), len(rec["secs"]), rec.get("err", ""), flush=True)
