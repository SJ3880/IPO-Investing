"""일회성 조회(임시 브랜치 전용) 6차: 인수인의 투자내역·매도제한 문단"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm6"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
R = json.load(open(Path(__file__).resolve().parent / "ecm_probe6_rcps.json", encoding="utf-8"))


def secs(plain, pat, before, cap, n=6):
    return [plain[max(0, m.start() - before): m.start() + cap] for m in list(re.finditer(pat, plain))[:n]]


for nm, rcp in R.items():
    try:
        plain = valuation._plain(dt.document_text(rcp))
    except Exception as e:
        print(nm, "ERR", e); continue
    rec = {"name": nm, "rcp": rcp,
           "inv": secs(plain, r"투자\s*내역", 100, 2500),
           "sell": secs(plain, r"상장주선인[^.]{0,80}(?:매도|처분|보유)[^.]{0,30}(?:제한|확약|금지)", 600, 1500),
           "own": secs(plain, r"(?:대표주관회사|상장주선인|주관회사)[^.]{0,60}(?:보유|취득)한?\s*(?:주식|지분)", 300, 1200)}
    with gzip.open(OUT / (re.sub(r"[^0-9A-Za-z가-힣]", "_", nm) + ".json.gz"), "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(nm, len(rec["inv"]), len(rec["sell"]), len(rec["own"]), flush=True)
