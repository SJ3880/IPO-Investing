"""일회성 조회(임시 브랜치 전용): 새 인수대가 표 합계 파서(uw_fee_total) 검증 — 원문에서 읽은 값 비교"""
import json, os, sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import update as U          # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "probe7"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")
T = json.loads((Path(__file__).parent / "fee_probe7.json").read_text())
res = []
for code, name, listed in T:
    L = date.fromisoformat(listed)
    r = {"code": code, "name": name}
    try:
        corp = dt.corp_code(code) or dt.corp_by_name(name)
        f = dt.prospectus(corp, L)
        xml, g = U.doc_with_fallback(dt, f, corp, L)
        r["title"] = g["report_nm"]
        plain = dartlib.strip_tags(xml[:4000000])
        r["old"] = dartlib.uw_fee(xml, plain)
        r["new"] = dartlib.uw_fee_total(xml)
    except Exception as e:
        r["err"] = str(e)[:200]
    res.append(r)
    print(name, r.get("new"), r.get("err", ""), flush=True)
(OUT / "res.json").write_text(json.dumps(res, ensure_ascii=False, indent=0))
