"""일회성 조회(임시 브랜치 전용): ECM 수익 양식용 DART 원문 조각 — 딜별 최신 신고서/투자설명서·발행실적보고서, SPAC 신고서, 합병신고서"""
import gzip, json, os, re, sys, time
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dart as dartlib      # noqa
import valuation            # noqa
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "debug" / "ecm"
OUT.mkdir(parents=True, exist_ok=True)
T = json.loads((ROOT / "data" / "debug" / "ecm_targets.json").read_text("utf-8"))
dt = dartlib.Dart(os.environ["DART_API_KEY"], print)
dt.corp_code("000000")

KW_DOC = [r"상장주선인의?\s*의무\s*인수", r"의무인수", r"인수인의?\s*(?:보유|취득)", r"주관회사[^.]{0,30}(?:보유|취득)",
          r"취득\s*(?:단가|가액|가격)", r"인수수수료", r"성과수수료", r"청약기일|청약일", r"납입기일|납입일",
          r"기관투자자[^.]{0,20}배정", r"일반청약자", r"우리사주", r"인수인\s*인수", r"발기인", r"전환사채",
          r"합병비율", r"합병\s*상대", r"기업인수목적", r"매각\s*제한|의무\s*보유", r"공모\s*총액|모집\s*총액"]
KW = re.compile("|".join(f"(?:{k})" for k in KW_DOC))


def windows(plain, cap=260000, w=(500, 1300)):
    out, last = [], -10**9
    for m in KW.finditer(plain):
        if m.start() < last:
            continue
        a, b = max(0, m.start() - w[0]), min(len(plain), m.end() + w[1])
        out.append(plain[a:b]); last = b
        if sum(map(len, out)) > cap:
            break
    return out


def tables_with(xml, pat, cap=30):
    res = []
    for t in re.findall(r"<TABLE\b.*?</TABLE>", xml, re.S | re.I):
        p = valuation._plain(t)
        if re.search(pat, p):
            res.append(p[:6000])
            if len(res) >= cap:
                break
    return res


def grab(rcp, title, full_cap=0, tpat=None):
    d = {"rcp": rcp, "title": title}
    try:
        xml = dt.document_text(rcp)
        plain = valuation._plain(xml)
        d["len"] = len(plain)
        d["win"] = windows(plain)
        if full_cap:
            d["full"] = plain[:full_cap]
        if tpat:
            d["tables"] = tables_with(xml, tpat)
    except Exception as e:
        d["err"] = str(e)[:300]
    return d


def pick(fs, *pats, neg=None):
    for p in pats:
        c = [f for f in fs if re.search(p, f["report_nm"]) and not (neg and re.search(neg, f["report_nm"]))]
        if c:
            return sorted(c, key=lambda f: f["rcept_no"])[-1]
    return None


TPAT = r"(증권|투자|상장주선인|발기인).{0,200}(주식수|주|수량)|인수인|인수수량|청약|배정"
done = 0
for name, x in T["deals"].items():
    L = date.fromisoformat(x["listed"])
    rec = {"name": name, "code": x["code"], "listed": x["listed"], "type": x["type"], "docs": []}
    try:
        cc = dt.corp_code(x["code"])
    except Exception:
        cc = None
    cc = cc or dt.corp_by_name(name)
    rec["corp"] = cc
    if cc:
        try:
            fs = dt.filings(cc, L - timedelta(days=220), L + timedelta(days=15))
        except Exception as e:
            fs = []; rec["err"] = str(e)[:200]
        rec["filings"] = [(f["rcept_no"], f["report_nm"], f.get("flr_nm")) for f in fs]
        if x["type"] == "스팩합병":
            a = pick(fs, r"증권신고서\(합병\)", r"투자설명서.*합병|합병.*투자설명서", r"합병")
            if a:
                rec["docs"].append(grab(a["rcept_no"], a["report_nm"], tpat=r"발기인|증권|의무보유|매각제한|합병비율"))
        else:
            s = pick(fs, r"증권발행실적보고서")
            if s:
                rec["docs"].append(grab(s["rcept_no"], s["report_nm"], full_cap=40000))
            p = pick(fs, r"^투자설명서|\[기재정정\]투자설명서", neg=r"채무|일괄")
            q = pick(fs, r"발행조건확정", r"증권신고서\(지분증권\)")
            for f in [p, q]:
                if f:
                    rec["docs"].append(grab(f["rcept_no"], f["report_nm"], tpat=TPAT))
    with gzip.open(OUT / f"deal_{x['code']}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    done += 1
    print(done, name, cc, [d["title"] for d in rec["docs"]], flush=True)

for s in T["spacs"]:
    rec = dict(s, docs=[])
    cc = dt.corp_by_name(s["name"])
    rec["corp"] = cc
    if cc:
        D = date.fromisoformat(s["date"])
        lo = D - timedelta(days=200) if s["kind"] == "상장" else D - timedelta(days=1400)
        try:
            fs = dt.filings(cc, lo, D + timedelta(days=15))
        except Exception as e:
            fs = []; rec["err"] = str(e)[:200]
        rec["filings"] = [(f["rcept_no"], f["report_nm"]) for f in fs]
        for f in [pick(fs, r"증권발행실적보고서"), pick(fs, r"^투자설명서|\[기재정정\]투자설명서", neg=r"채무"),
                  pick(fs, r"발행조건확정", r"증권신고서\(지분증권\)")]:
            if f:
                rec["docs"].append(grab(f["rcept_no"], f["report_nm"], full_cap=30000 if "실적" in f["report_nm"] else 0,
                                        tpat=r"발기인|인수수수료|전환사채|청약|배정"))
    with gzip.open(OUT / f"spac_{re.sub(r'[^0-9A-Za-z가-힣]', '_', s['name'])}.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False)
    print("SPAC", s["name"], cc, [d["title"] for d in rec["docs"]], flush=True)
