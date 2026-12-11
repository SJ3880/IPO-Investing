"""일회성 조회(임시 브랜치 전용) 14차: DART 합병 증권신고서 주요정보(mgRs) 형식 확인"""
import json, os, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm14"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
res = {}
for code, rcp, ld in [("0017J0", "20260331002781", "2026-06-10"), ("288180", "20260223002633", "2026-05-19"), ("200130", "20141113000408", "2015-02-03"), ("0010F0", "20260102000205", "2026-04-03")]:
    cc = dt.corp_code(code)
    L = date.fromisoformat(ld)
    try:
        j = dt._get("mgRs.json", corp_code=cc, bgn_de=(L - timedelta(days=300)).strftime("%Y%m%d"), end_de=L.strftime("%Y%m%d")).json()
    except Exception as e:
        j = {"err": str(e)}
    res[code] = {"cc": cc, "resp": j}
    print(code, json.dumps(j, ensure_ascii=False)[:1500], flush=True)
(OUT / "mg.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), "utf-8")
