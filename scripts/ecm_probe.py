"""일회성 조회(임시 브랜치 전용) 7차: 스팩 발기인 보통주·전환사채"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm7"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
R = json.load(open(Path(__file__).resolve().parent / "ecm_probe7_rcps.json", encoding="utf-8"))
P = {"tab": (r"구분\s*공모\s*전", 50, 1500), "cap": (r"주식\s*발행\s*\(?감소\)?\s*일자|발행\(감소\)한\s*주식", 50, 1500),
     "cbbuy": (r"전환사채를?\s*(?:인수|취득)", 400, 300), "both": (r"주식과[^.]{0,60}전환사채", 300, 300),
     "spon": (r"발기인[^.]{0,40}(?:인수|취득|출자|납입)", 300, 500), "cbtab": (r"(?:인수인|인수자|배정\s*대상자|사채권자)[^.]{0,20}(?:명|내역|현황)?[^.]{0,200}권면", 200, 1200),
     "hold": (r"최대주주\s*및\s*특수관계인|주주\s*현황", 50, 1500)}
for nm, rcp in R.items():
    try:
        plain = valuation._plain(dt.document_text(rcp))
    except Exception as e:
        print(nm, "ERR", e); continue
    rec = {"name": nm, "rcp": rcp}
    for k, (p, b, c) in P.items():
        rec[k] = [plain[max(0, m.start() - b): m.start() + c] for m in list(re.finditer(p, plain))[:5]]
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", nm) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, {k: len(v) for k, v in rec.items() if isinstance(v, list)}, flush=True)

from datetime import date
for nm in ["세미티에스", "지에프아이"]:
    rec = {"name": nm, "tries": []}
    cc = dt.corp_by_name(nm)
    try:
        fs = dt.filings(cc, date(2025, 6, 1), date(2026, 7, 31)) if cc else []
    except Exception as e:
        fs = []; rec["err"] = str(e)
    rec["list"] = [(f["rcept_no"], f["report_nm"]) for f in fs][:40]
    for f in sorted([f for f in fs if "합병" in f["report_nm"] and re.search(r"증권신고서|투자설명서", f["report_nm"])], key=lambda f: f["rcept_no"], reverse=True):
        try:
            plain = valuation._plain(dt.document_text(f["rcept_no"]))
        except Exception as e:
            rec["tries"].append((f["rcept_no"], str(e))); continue
        rec["rcp"] = f["rcept_no"]; rec["title"] = f["report_nm"]
        rec["fee"] = [plain[max(0, m.start() - 300): m.start() + 900] for m in list(re.finditer(r"인수\s*수수료|자문\s*수수료", plain))[:8]]
        break
    with gzip.open(OUT / ("merge_" + nm + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, cc, rec.get("title"), len(rec.get("fee", [])), flush=True)
