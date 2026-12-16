"""일회성 조회(임시 브랜치 전용) 19차: 의결권 공동행사 약정 해당 투자설명서에서 증권사 등장 위치와 직전 표 제목"""
import gzip, json, os, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm19"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm19_targets.json").read_text("utf-8"))
SH, NS = int(os.environ.get("SHARD", 0)), int(os.environ.get("NSHARD", 1))
T = T[SH::NS]
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
CSS = re.compile(r"\.[\w\-]+(?:\s+[\w\-\.\*]+)*\s*\{[^}]*\}|\*\s*\{[^}]*\}")
FR = re.compile(r"(?:한국투자|미래에셋|엔에이치투자|NH투자|삼성|KB|케이비|신한투자|신한금융투자|대신|키움|하나|하나금융투자|유진투자|IBK투자|아이비케이투자|교보|한화투자|하이투자|아이엠|iM|현대차|SK|에스케이|신영|유안타|상상인|BNK투자|비엔케이투자|LS|엘에스|이베스트투자|부국|한양|흥국|DS투자|디에스투자|다올투자|코리아에셋투자|케이프투자|리딩투자)증권|DB금융투자|디비금융투자")
SKIP = re.compile(r"내부위원회|투자심의|인수위원회|사내규정|평가결과|희망공모가액|주요경력|에퀴티 세일즈|인수수량|인수금액|청약취급처")
HDR = re.compile(r"\[[^\[\]]{2,60}\]")
FN = OUT / f"f_{SH}.json.gz"
res = {}
for i, t in enumerate(T):
    r = {"t": t, "hits": []}
    try:
        p = re.sub(r"\s+", " ", CSS.sub(" ", valuation._plain(dt.document_text(t["rcp"]))))
        r["len"] = len(p)
        seen = set()
        for m in FR.finditer(p):
            ctx = p[max(0, m.start() - 350):m.end() + 350]
            if SKIP.search(ctx):
                continue
            hs = list(HDR.finditer(p, max(0, m.start() - 5000), m.start()))
            h = hs[-1] if hs else None
            key = (m.group(0), h.group(0) if h else "", p[m.end():m.end() + 40])
            if key in seen:
                continue
            seen.add(key)
            r["hits"].append({"f": m.group(0), "h": h.group(0) if h else "", "hd": (m.start() - h.start()) if h else None,
                              "hctx": p[h.start():h.start() + 400] if h else "", "ctx": ctx})
            if len(r["hits"]) >= 80:
                break
    except Exception as e:
        r["err"] = str(e)[:300]
    res[t["code"]] = r
    print(i, t["name"], len(r["hits"]), r.get("err", ""), flush=True)
    with gzip.open(FN, "wt", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False)
