"""일회성 조회(임시 브랜치 전용) 3차: '인수인의 (당사에 대한) 투자내역' 섹션 통째로 — 최신 투자설명서"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "debug" / "ecm"
OUT = ROOT / "data" / "debug" / "ecm3"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm3_targets.json").read_text("utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
PAT = re.compile(r"인수인의?\s*(?:당사|발행회사|회사)?(?:에\s*대한|에\s*대하여)?\s*(?:증권\s*)?(?:투자|취득)\s*내역|상장주선인의?\s*(?:증권|주식)\s*(?:취득|보유)\s*내역|인수인의?\s*(?:주식|증권)\s*(?:보유|취득)")
for name, code in T.items():
    f = SRC / f"deal_{code}.json.gz"
    r = json.load(gzip.open(f, "rt"))
    docs = [d for d in r["docs"] if "투자설명서" in d["title"]] or [d for d in r["docs"] if "실적" not in d["title"]]
    rec = {"name": name, "code": code, "secs": []}
    if docs:
        try:
            plain = valuation._plain(dt.document_text(docs[0]["rcp"]))
            for m in PAT.finditer(plain):
                rec["secs"].append(plain[m.start(): m.start() + 6000])
                if len(rec["secs"]) >= 4:
                    break
        except Exception as e:
            rec["err"] = str(e)[:200]
    with gzip.open(OUT / f"{code}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(name, len(rec["secs"]), flush=True)
