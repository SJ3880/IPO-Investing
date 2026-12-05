"""일회성 조회(임시 브랜치 전용) 2차: 섹션 통째로 — 인수인의 투자내역·의무취득분·인수 등에 관한 사항(IPO), 발기인·인수수수료(SPAC), 합병 후 증권사 보유(스팩합병)"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "debug" / "ecm"
OUT = ROOT / "data" / "debug" / "ecm2"
OUT.mkdir(parents=True, exist_ok=True)
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)


def sections(plain, pats, cap):
    out = []
    for p in pats:
        for m in re.finditer(p, plain):
            out.append(plain[max(0, m.start() - 200): m.start() + cap])
            if len(out) > 12:
                break
    return out


IPO = [r"\(\d\)\s*인수인의?\s*(?:증권\s*)?(?:투자|취득)\s*내역", r"인수인의?\s*(?:투자|취득)\s*내역", r"상장주선인의?\s*(?:증권\s*)?취득\s*내역",
       r"의무\s*취득분", r"5\.\s*인수\s*등에\s*관한\s*사항", r"인수인\s*인수\s*수량"]
SPAC = [r"발기인[^.]{0,80}(?:보유|인수|취득|출자)", r"인수수수료", r"전환사채[^.]{0,40}(?:발행|인수)", r"5\.\s*인수\s*등에\s*관한\s*사항"]
MERGE = [r"합병\s*후[^.]{0,60}(?:보유|지분)", r"의무\s*보유", r"발기인", r"증권㈜|증권\(주\)|증권 주식회사"]

for f in sorted(SRC.glob("*.json.gz")):
    r = json.load(gzip.open(f, "rt"))
    rec = {k: r.get(k) for k in ("name", "code", "listed", "type", "kind", "date", "broker")}
    rec["docs"] = []
    spac = f.name.startswith("spac_")
    for d in r.get("docs", []):
        if "실적" in d["title"]:
            continue
        try:
            plain = valuation._plain(dt.document_text(d["rcp"]))
        except Exception as e:
            rec["docs"].append({"title": d["title"], "err": str(e)[:200]}); continue
        if spac:
            secs = sections(plain, SPAC, 7000)
        elif r.get("type") == "스팩합병":
            secs = sections(plain, MERGE, 5000)
        else:
            secs = sections(plain, IPO, 9000)
        rec["docs"].append({"title": d["title"], "rcp": d["rcp"], "secs": secs})
        if not spac and r.get("type") != "스팩합병":
            break                     # 최신 투자설명서 하나면 충분
    with gzip.open(OUT / f.name, "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print(f.name, [len(d.get("secs", [])) for d in rec["docs"]], flush=True)
