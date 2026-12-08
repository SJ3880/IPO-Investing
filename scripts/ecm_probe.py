"""일회성 조회(임시 브랜치 전용) 12차: 지투지바이오 2025.10~ 공시 목록과 행사·무상증자 공시 본문"""
import gzip, json, os, re, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm12"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
cc = dt.corp_code("456160")
fs = dt.filings(cc, date(2025, 10, 1), date(2026, 12, 8))
rec = {"list": [(f["rcept_no"], f["report_nm"], f.get("flr_nm")) for f in fs], "docs": {}}
for f in fs:
    if re.search(r"행사|무상증자|추가상장|신주인수권|전환", f["report_nm"]):
        try:
            rec["docs"][f["rcept_no"]] = [f["report_nm"], valuation._plain(dt.document_text(f["rcept_no"]))[:6000]]
        except Exception as e:
            rec["docs"][f["rcept_no"]] = [f["report_nm"], "ERR " + str(e)[:200]]
with gzip.open(OUT / "g2g.json.gz", "wt", encoding="utf-8") as fh:
    json.dump(rec, fh, ensure_ascii=False)
for x in rec["list"]:
    print(x, flush=True)
