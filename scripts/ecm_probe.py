"""일회성 조회(임시 브랜치 전용) 3차: 최신 투자설명서의 '인수대가에 관한 사항' 표(증권사별 인수수수료·성과수수료 확정 금액)"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "debug" / "ecm"
OUT = ROOT / "data" / "debug" / "ecm3"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)


def cells(row):
    out = []
    for m in re.finditer(r"<(TD|TH|TE|TU)\b([^>]*)>(.*?)</\1>", row, re.S | re.I):
        rs = re.search(r'ROWSPAN="?(\d+)', m.group(2), re.I)
        out.append({"t": re.sub(r"\s+", " ", valuation._plain(m.group(3))).strip(), "rs": int(rs.group(1)) if rs else 1})
    return out


res = {}
for f in sorted(SRC.glob("deal_*.json.gz")):
    r = json.load(gzip.open(f, "rt"))
    if r.get("type") == "스팩합병":
        continue
    docs = [d for d in r.get("docs", []) if "실적" not in d["title"]]
    rec = {"name": r["name"], "tables": []}
    for d in docs[:2]:
        try:
            xml = dt.document_text(d["rcp"])
        except Exception as e:
            rec["err"] = str(e)[:200]; continue
        pos = [m.end() for m in re.finditer(r"인수대가에\s*관한\s*사항", xml)]
        for p in pos[-3:]:
            m = re.search(r"<TABLE\b.*?</TABLE>", xml[p:p + 60000], re.S | re.I)
            if not m:
                continue
            rows = [cells(tr) for tr in re.findall(r"<TR\b.*?</TR>", m.group(0), re.S | re.I)]
            rec["tables"].append({"doc": d["title"], "rcp": d["rcp"], "rows": rows})
        if rec["tables"]:
            break
    res[r["code"]] = rec
    print(r["name"], len(rec["tables"]), flush=True)
with gzip.open(OUT / "fees.json.gz", "wt", encoding="utf-8") as fh:
    json.dump(res, fh, ensure_ascii=False)
