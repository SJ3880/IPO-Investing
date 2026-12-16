"""일회성 조회(임시 브랜치 전용) 18차: 최근 5년 코스닥 신규상장 — 투자설명서의 '의결권 공동행사(위임) 약정' 부분"""
import gzip, json, os, re, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm18"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm18_targets.json").read_text("utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
RX = re.compile(r"의결권\s*(?:의\s*)?공동\s*행사|의결권\s*(?:행사\s*)?(?:위임|위탁)\s*(?:약정|계약)|공동\s*의결권")
CSS = re.compile(r"\.[\w\-]+(?:\s+[\w\-\.\*]+)*\s*\{[^}]*\}|\*\s*\{[^}]*\}")


def wins(p, n=8, w=(500, 2200)):
    out, last = [], -1
    for m in RX.finditer(p):
        if m.start() < last:
            continue
        a, b = max(0, m.start() - w[0]), min(len(p), m.end() + w[1])
        out.append(p[a:b]); last = b
        if len(out) >= n:
            break
    return out


SH, NS = int(os.environ.get("SHARD", 0)), int(os.environ.get("NSHARD", 1))
done = set()
try:
    done = set(json.load(gzip.open(OUT / "vote.json.gz", "rt", encoding="utf-8")))
except Exception:
    pass
T = [t for t in T if t["code"] not in done][SH::NS]
FN = OUT / f"vote_{SH}.json.gz"
res = {}
for i, t in enumerate(T):
    L = date.fromisoformat(t["listed"])
    r = {"t": t}
    try:
        cc = dt.corp_code(t["code"]) or dt.corp_by_name(t["name"])
        fs = dt.filings(cc, L - timedelta(days=300), L)
        pro = sorted([f for f in fs if "투자설명서" in f["report_nm"] and "합병" not in f["report_nm"]], key=lambda f: f["rcept_no"])
        pro = pro or sorted([f for f in fs if "증권신고서(지분" in f["report_nm"]], key=lambda f: f["rcept_no"])
        if pro:
            p = re.sub(r"\s+", " ", CSS.sub(" ", valuation._plain(dt.document_text(pro[-1]["rcept_no"]))))
            r["rcp"] = pro[-1]["rcept_no"]
            r["n"] = len(RX.findall(p))
            r["w"] = wins(p)
    except Exception as e:
        r["err"] = str(e)[:300]
    res[t["code"]] = r
    print(i, t["name"], r.get("n"), r.get("err", ""), flush=True)
    with gzip.open(FN, "wt", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False)
with gzip.open(FN, "wt", encoding="utf-8") as fh:
    json.dump(res, fh, ensure_ascii=False)
