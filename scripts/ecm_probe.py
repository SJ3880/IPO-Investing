"""일회성 조회(임시 브랜치 전용) 11차: 증권신고서 '공모규제 위반(50인 이상 모집·매출) 자진신고' 문단 찾기"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm11"
OUT.mkdir(parents=True, exist_ok=True)
T = json.load(open(Path(__file__).resolve().parent / "ecm_probe11_t.json", encoding="utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
PAT = re.compile(r"공모\s*규제|증권신고서\s*(?:등\s*)?(?:의\s*)?제출\s*의무[^.]{0,30}(?:위반|이행하지|불이행)|자진\s*신고|간주모집|전매제한\s*조치를?\s*(?:취하지|하지)")
res = {}
for nm, v in T.items():
    rec = {"name": nm, **v, "hits": []}
    try:
        plain = valuation._plain(dt.document_text(v["rcp"]))
        rec["len"] = len(plain)
        seen = -10**9
        for m in PAT.finditer(plain):
            if m.start() - seen < 2500:
                continue
            seen = m.start()
            rec["hits"].append(plain[max(0, m.start() - 700): m.start() + 1800])
            if len(rec["hits"]) >= 4:
                break
    except Exception as e:
        rec["err"] = str(e)[:200]
    res[nm] = rec
    print(nm, rec.get("len"), len(rec["hits"]), rec.get("err", ""), flush=True)
with gzip.open(OUT / "selfreport.json.gz", "wt", encoding="utf-8") as fh:
    json.dump(res, fh, ensure_ascii=False)
