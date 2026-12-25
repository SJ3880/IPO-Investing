"""
증권신고서 '공모가격 결정방법'에서 공모가 산정 근거를 뽑는다.
  · 적용 배수(PER 등)와 평가방법
  · 비교회사(Peer group) 이름과 각 회사의 배수
  · 주당 평가가액, 희망공모가액 밴드, 공모가 할인율(평가가액 대비)
문서마다 표 모양이 달라서, 여러 방법으로 찾고 서로 맞는지(평균 = 적용 배수) 확인한다.
"""
import re

from bs4 import BeautifulSoup

MULT = r"(PER|P/E|PSR|P/S|PBR|P/B|EV\s*/\s*EBITDA|EV\s*/\s*EBIT|EV\s*/\s*Sales|EV\s*/\s*Capacity|EV\s*/\s*Pipeline|주가수익비율)"
MULT_RE = re.compile(MULT, re.I)
NUM_RE = re.compile(r"-?\d{1,4}(?:,\d{3})*(?:\.\d+)?")
NOT_NAME = re.compile(r"^(구분|회사명|기업명|유사회사|비교회사|유사기업|비교기업|종목명|평균|산술평균|단순평균|합계|"
                      r"적용|최대|최소|최고|최저|중간값|중앙값|비고|단위|항목|기준|내용|순번|번호|시장|업종|주\)|\d+)$")


def _clean(s):
    s = re.sub(r"(?<=[가-힣])\s*&cr;?\s*(?=[가-힣])", "", s or "")      # DART 셀 안 줄바꿈(&cr;): 한글 사이는 붙이고
    s = re.sub(r"\s*&cr;?\s*", " ", s)                                # 그 밖에는 띄어쓰기
    return re.sub(r"\s+", " ", s).strip()


def mult_name(s):
    m = MULT_RE.search(s or "")
    if not m:
        return None
    t = re.sub(r"\s+", "", m.group(1)).upper()
    return {"P/E": "PER", "주가수익비율": "PER", "P/S": "PSR", "P/B": "PBR", "EV/CAPACITY": "EV/Capacity",
            "EV/PIPELINE": "EV/Pipeline", "EV/SALES": "EV/Sales"}.get(t, t)


def _num(s):
    s = _clean(s).replace(" ", "")
    m = NUM_RE.search(s)
    if not m or len(s) > 24:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _multiple(s):
    """'25.31배', '25.31', '25.31x' → 25.31 (배수로 보기 어려운 값은 None)"""
    s = _clean(s)
    if not s or re.search(r"(원|%|주|천|백만|억)", s):
        return None
    if not re.fullmatch(r"-?[\d,]+(\.\d+)?\s*(배|x|X|times)?", s.replace(" ", "")):
        return None
    v = _num(s)
    return v if v is not None and 0 < v < 1000 else None


# 표의 다른 칸이 회사명으로 읽힌 것: 선정 여부(O/X·제외·선정), 회계기준, 학력, 자금 표, 주식수, 기간 기준, '조정사항 없음'
NOT_COMPANY = re.compile(r"^(O|X|○|×|제외|선정|미선정|적정|부적정|적합|부적합|개별|K-?IFRS개별|비경상제외|박사(\(의사포함\))?|석사|학사|"
                         r"총소요자금|지출예정|백만위안|[\d,]+주|`?\d{2,4}년.*기준|(조정|해당|특이)?사항\s*없음|없음|해당\s*없음|"
                         # 상장 시장 칸(비교회사 표의 '상장시장' 열): AJ네트웍스 LON·NASDAQ, HLB바이오스텝 KOSDAQ·NYSE, 우양에이치씨 코스닥시장
                         r"LON|LSE|NASDAQ|NYSE|AMEX|KOSDAQ|KOSPI|KONEX|TSE|TYO|HKEX|HKSE|SSE|SZSE|SGX|코스닥(시장)?|코스피(시장)?|"
                         r"유가증권(시장)?|코넥스(시장)?|나스닥|뉴욕증권거래소|상장시장|거래소)$", re.I)


def _is_name(s):
    s = _clean(s)
    if not s or len(s) > 30 or NOT_NAME.match(s.replace(" ", "")) or NOT_COMPANY.match(s.replace(" ", "")):
        return False
    if re.fullmatch(r"(유사|비교|대상)?(회사|기업|법인)\s*[A-Z\d]+", s.replace(" ", "")):
        return False
    if _num(s) is not None and re.fullmatch(r"[-\d,.\s배%원()]+", s):
        return False
    if re.fullmatch(r"[-\d,.\s]+(?:x|X|배|times)?", s):              # '5.0 x', '5 3 .0 x' 같은 배수 칸
        return False
    if re.search(r"\d", s) and re.search(r"(백만|천만|억|조|만|EUR|USD|JPY|CNY|원|달러|유로|엔|%)", s):
        return False                                   # '117 백만 EUR' 같은 금액 칸은 회사 이름이 아님
    # '전체 제품 수'·'응용 분야별 제품 수' 같은 개수 표의 행 이름(디알텍 합병신고서)도 회사 이름이 아님
    if MULT_RE.search(s) or re.search(r"(순이익|시가총액|주식수|EBITDA|매출|자본|평균|합계|적용|단위|기준일|제품\s*수$|\s수$|분야별)", s):
        return False
    if NOT_PEER.search(_name(s)) or not _name(s) or UNIT_ONLY.match(s.replace(" ", "")):
        return False
    return bool(re.search(r"[가-힣A-Za-z]", s))


# 회사명이 아닌 칸: 기간(2022년, 23.5월말, 2025년(E), 반기), 금액·단위(88.99USD, 3,317백만원), 각주만 있는 칸((주3))
NOT_PEER = re.compile(r"^(\d{2,4}\s*[.년/]\s*(\d{1,2}\s*월\s*말?)?.*|.*\d\s*(USD|KRW|EUR|JPY|CNY|원|백만원|억원|천원|달러|%)\s*$|"
                      r"(\d{4}\s*년)?\s*(반기|분기|상반기|하반기|연간|\d\s*Q)\s*(\(E\))?)$", re.I)
UNIT_ONLY = re.compile(r"^(원|천원|백만원|억원|USD|KRW|EUR|JPY|CNY|달러|배|%|주|인원|추정|결산월|결산|연결|별도|"
                       r"K-?IFRS(연결|별도)?|IFRS|GAAP|해당없음|N/?A|-)$", re.I)
FOOTNOTE = re.compile(r"\s*(\(\s*(주|\*)\s*\d+\s*\)|(주|\*)\s*\d+\s*\)|\*+\d*|주\d+)\s*$")


def _name(s):
    s = re.sub(r"\(\s*주\s*\)|㈜|주식회사", "", _clean(s))
    for _ in range(2):
        s = FOOTNOTE.sub("", s)
    s = re.sub(r"\s*\((?:\d{6}|코스닥|코스피|KOSDAQ|KOSPI|유가증권|[A-Z]{2,5}:?[A-Z0-9.]*)\)\s*$", "", s)
    return _clean(s)


# ---------------- 표 → 격자 ----------------
CELL = ["td", "th", "te", "tu"]


def _rows(tbl):
    rows = []
    for tr in tbl.find_all("tr"):
        cells = tr.find_all(CELL, recursive=False) or tr.find_all(CELL)
        rows.append([{"t": _clean(c.get_text(" ")),
                      "cs": int(c.get("colspan")) if str(c.get("colspan") or "").isdigit() else 1,
                      "rs": int(c.get("rowspan")) if str(c.get("rowspan") or "").isdigit() else 1} for c in cells])
    return [r for r in rows if r]


def _grid(rows):
    grid, carry = [], {}
    for r in rows:
        line, col, it = [], 0, iter(r)
        cell = next(it, None)
        while cell is not None or col in carry:
            if col in carry:
                t, left = carry[col]
                line.append(t)
                if left <= 1:
                    del carry[col]
                else:
                    carry[col] = (t, left - 1)
                col += 1
                continue
            for _ in range(max(1, cell["cs"])):
                line.append(cell["t"])
                if cell["rs"] > 1:
                    carry[col] = (cell["t"], cell["rs"] - 1)
                col += 1
            cell = next(it, None)
        grid.append(line)
    w = max((len(r) for r in grid), default=0)
    return [r + [""] * (w - len(r)) for r in grid]


# ---------------- 비교회사 표 ----------------
def peers_from_grid(g):
    """두 가지 모양을 모두 시도
       가로형: 첫 행(들)에 회사명, 'PER' 행에 배수
       세로형: 첫 열에 회사명, 'PER' 열에 배수"""
    best = None
    if not g or len(g) < 2:
        return None
    # 가로형: 배수 행을 찾고, 그 위쪽 행 중 회사명이 가장 많은 행을 이름 행으로
    for i, row in enumerate(g):
        label = " ".join(dict.fromkeys(row[:2]))
        mn = mult_name(label)
        if not mn or re.search(r"(적용|평균)", label) and not re.search(r"(유사|비교)", label):
            continue
        vals = {j: _multiple(c) for j, c in enumerate(row)}
        vals = {j: v for j, v in vals.items() if v is not None and j >= 1}
        if len(vals) < 2:
            continue
        for h in range(i):
            names = {j: _name(g[h][j]) for j in vals if j < len(g[h]) and _is_name(g[h][j])}
            if len(names) >= max(2, len(vals) - 1):
                avg = next((vals[j] for j in vals if re.search(r"평균", g[h][j] if j < len(g[h]) else "")), None)
                peers = [{"name": names[j], "v": vals[j]} for j in sorted(names)]
                cand = {"mult": mn, "peers": peers, "avg": avg}
                if not best or len(peers) > len(best["peers"]):
                    best = cand
                break
    # 세로형: 머리행에서 배수 열을 찾고, 같은 행들의 이름 열을 찾는다
    for h in range(min(4, len(g))):
        for j, head in enumerate(g[h]):
            mn = mult_name(head)
            if not mn or re.search(r"(적용)", head):
                continue
            peers, avg = [], None
            ncol = next((k for k, c in enumerate(g[h]) if k != j and re.search(r"(회사명|기업명|종목명|회사|기업)$", c.replace(" ", ""))), None)
            for r in g[h + 1:]:
                v = _multiple(r[j]) if j < len(r) else None
                if ncol is not None and ncol < len(r) and _is_name(r[ncol]):
                    namecol = r[ncol]
                else:
                    namecol = next((c for c in r[:j] if _is_name(c)), None)
                if v is not None and namecol:
                    peers.append({"name": _name(namecol), "v": v})
                elif v is not None and any(re.search(r"평균", c) for c in r[:j]):
                    avg = v
            seen, uniq = set(), []
            for p in peers:
                if p["name"] not in seen:
                    seen.add(p["name"])
                    uniq.append(p)
            if len(uniq) >= 2 and (not best or len(uniq) > len(best["peers"])):
                best = {"mult": mn, "peers": uniq, "avg": avg}
    return best


# ---------------- 평균 = 적용 배수 검증(엄격) ----------------
def match_tol(applied):
    """적용 배수가 적힌 자릿수 기준 허용 오차. 19.36 → ±0.011, 21.8 → ±0.056, 30 → ±0.506
    (예전엔 ±3%라서, 제외된 회사 1곳이 섞여 있어도(예: 에스투더블유의 안랩) 통과됐다)"""
    s = f"{applied:.4f}".rstrip("0")
    dec = len(s.split(".")[1]) if "." in s and not s.endswith(".") else 0
    return 0.5 * 10 ** (-dec) + 0.006


def mean_ok(peers, applied):
    if not peers or not applied:
        return False
    m = sum(p["v"] for p in peers) / len(peers)
    return abs(m - applied) <= match_tol(applied)


def reconcile_peers(peers, applied, max_n=16, marked=None):
    """비교회사 목록의 평균이 적용 배수와 정확히 맞는지 보고, 안 맞으면
    '최종 단계에서 빠진 회사'를 덜어내 평균이 맞는 가장 큰 조합을 찾는다.
    반환: (회사 목록, 확인됨 여부). 맞는 조합이 없거나 같은 크기 조합이 여러 개면 원래 목록 + 미확인."""
    from itertools import combinations
    if not peers or not applied:
        return peers, False
    if mean_ok(peers, applied):
        return peers, True
    n = len(peers)
    # 각주(주1)·(*1)가 붙은 회사 = 보통 '최종 제외' 표시. 그 회사들만 빼서 맞으면 그대로 채택
    if marked:
        rest = [p for i, p in enumerate(peers) if i not in marked]
        if len(rest) >= 2 and mean_ok(rest, applied):
            return rest, True
    if n > max_n:
        return peers, False
    for k in range(n - 1, 1, -1):
        if n - k > max(1, n // 3):             # 3분의 1 넘게 빼야 맞는 조합은 우연일 가능성이 커서 믿지 않음
            break
        hits = [c for c in combinations(range(n), k) if mean_ok([peers[i] for i in c], applied)]
        if len(hits) == 1:
            return [peers[i] for i in hits[0]], True
        if len(hits) > 1:
            break                               # 같은 크기 조합이 여럿 = 어느 회사가 빠졌는지 모름
    return peers, False


# ---------------- 최종 비교회사: 적용 배수(평균)가 적힌 칸에서 거꾸로 찾기 ----------------
def peers_by_applied(g, applied):
    """표 안에서 '적용 배수(=최종 비교회사 평균)' 값이 적힌 칸을 찾고, 같은 열(세로형) 또는 같은 행(가로형)의
    다른 배수들 중 평균이 그 값과 맞는 회사들 = 최종 비교회사. 1·2차 후보 표는 평균이 안 맞아서 걸러진다."""
    if not g or not applied:
        return None
    best = None
    H, W = len(g), max(len(r) for r in g)
    for i in range(H):
        for j in range(len(g[i])):
            v = _multiple(g[i][j])
            if v is None or abs(v - applied) > max(0.006, applied * 0.002):
                continue
            cands = []
            # 세로형: 같은 열의 위쪽 행들, 이름은 그 행의 앞쪽 칸
            col = []
            for k in range(H):
                if k == i or j >= len(g[k]):
                    continue
                x = _multiple(g[k][j])
                nm = next((c for c in g[k][:j] if _is_name(c)), None)
                if x is not None and nm:
                    col.append({"name": _name(nm), "v": x})
            cands.append(col)
            # 가로형: 같은 행의 다른 칸, 이름은 그 열의 위쪽 행
            row = []
            for l in range(len(g[i])):
                if l == j:
                    continue
                x = _multiple(g[i][l])
                nm = next((g[k][l] for k in range(i - 1, -1, -1) if l < len(g[k]) and _is_name(g[k][l])), None)
                if x is not None and nm:
                    row.append({"name": _name(nm), "v": x})
            cands.append(row)
            for c in cands:
                seen, u = set(), []
                for p in c:
                    if p["name"] not in seen and p["name"] != _name(g[i][0]):
                        seen.add(p["name"])
                        u.append(p)
                if len(u) < 2:
                    continue
                if len({p["v"] for p in u}) == 1:
                    continue
                u, ok = reconcile_peers(u, applied)
                if ok and (not best or len(u) > len(best)):
                    best = u
    return best


def peers_from_text(plain, pool, applied):
    """본문 '최종 … 선정' 문장에 나온 회사만 남겨서 평균이 맞으면 그 회사들"""
    if not pool or not applied:
        return None
    f = re.sub(r"\s+", " ", plain)
    for m in re.finditer(r"최종[^.。]{0,400}", f):
        w = m.group(0)
        hit = [p for p in pool if p["name"] and p["name"] in w]
        if len(hit) >= 2 and mean_ok(hit, applied):
            return hit
    return None


# ---------------- 보조: 기본 방식으로 못 찾았을 때(예전 문서·조정계수·회사별 따로 그린 표) ----------------
def _pnorm(n):
    return re.sub(r"\s|\(주\)|㈜|주식회사|[.,]", "", n or "").lower()


def _varied(vals):
    """회사별 배수라면 값이 대부분 서로 다름. 같은 값이 여러 칸 반복되면 평균·적용 배수 행"""
    vals = list(vals)
    return len(vals) >= 2 and len(set(vals)) >= max(2, len(vals) - 1)


def _mask_ox(g, ps):
    """같은 표에 '적용 여부·포함 여부·선정 여부' 행(O/X)이 있으면 O인 회사만"""
    mask = None
    for row in g:
        if re.search(r"(적용|선정|포함)\s*여부", " ".join(row[:2])):
            mask = row
    if mask is None:
        return ps
    want = {_pnorm(p["name"]) for p in ps}
    for row in g:
        if sum(1 for c in row if _pnorm(_name(c)) in want) >= len(ps) // 2 + 1:
            keep = {_pnorm(_name(c)) for j, c in enumerate(row) if j < len(mask) and mask[j].strip() in ("O", "○", "◯")}
            out = [p for p in ps if _pnorm(p["name"]) in keep]
            return out if len(out) >= 1 else ps
    return ps


def _in_sel(name, seln):
    n = _pnorm(name)
    return bool(n) and any(n == x or (len(n) >= 5 and len(x) >= 5 and n[:6] == x[:6]) for x in seln)


def _pool(grids):
    """모든 표에서 (회사, 배수) 후보를 모음. 가로형 이름 행 = 배수 칸 위쪽 행 중 서로 다른 회사명이 가장 많은 행
    (바로 위 행만 보면 'IFRS 연결'·'TWSE' 같은 칸을 이름으로 읽는다)"""
    pool = []
    for i, g in enumerate(grids):
        if not g:
            continue
        for r, row in enumerate(g):
            lab = " ".join(dict.fromkeys(row[:2]))
            mn = mult_name(lab)
            if not mn:
                continue
            J = [j for j, c in enumerate(row) if j >= 1 and _multiple(c) is not None]
            if not J:
                continue
            best = None
            for k in range(r):
                ns = {_pnorm(g[k][j]) for j in J if j < len(g[k]) and _is_name(g[k][j])
                      and not re.search(r"(FY|CY)?\s*\d{4}|분기|반기|\(\s*[A-Z]{3}\s*\)", g[k][j])}   # 기간·통화 칸 제외
                if ns and (best is None or len(ns) > best[0]):
                    best = (len(ns), k)
            if not best:
                continue
            k = best[1]
            for j in J:
                if j < len(g[k]) and _is_name(g[k][j]):
                    pool.append({"t": i, "key": (i, "h", r), "mult": mn, "name": _name(g[k][j]), "v": _multiple(row[j])})
        for h in range(min(4, len(g))):
            for j, head in enumerate(g[h]):
                mn = mult_name(head)
                if not mn:
                    continue
                for r in range(h + 1, len(g)):
                    row = g[r]
                    v = _multiple(row[j]) if j < len(row) else None
                    nm = next((c for c in row[:j] if _is_name(c)), None)
                    if v is not None and nm:
                        pool.append({"t": i, "key": (i, "v", j), "mult": mn, "name": _name(nm), "v": v})
    return pool


def _selected_names(grids):
    """'선정여부' 표에서 O(선정)로 표시된 회사 = 최종 비교회사 후보(마지막 표 기준)"""
    sel = None
    for g in grids:
        if not g or len(g) < 3:
            continue
        hd = " ".join(g[0] + (g[1] if len(g) > 1 else []))
        if not re.search(r"선정|최종|적합", hd):
            continue
        names = []
        for row in g[1:]:
            last = (row[-1] if row else "").strip()
            nm = next((c for c in row[:2] if _is_name(c)), None)
            if nm and last in ("O", "○", "◯", "적합", "선정", "포함"):
                names.append(_name(nm))
        if names:
            sel = names
    return sel


def _applied_cands(grids):
    """적용 배수 후보: ① 증권신고서 요약표(평가모형·주당 평가가액이 있는 표)의 '유사기업 PER' 칸
    ② (요약표가 없는 예전 문서) 주당 평가가액·평가 시가총액을 계산하는 표의 배수 칸"""
    sv, av = [], []
    for g in grids:
        flat = " ".join(" ".join(r) for r in g).replace(" ", "")
        if "주당평가가" not in flat and "평가시가총액" not in flat and "적정시가총액" not in flat:
            continue
        summ = "평가모형" in flat or "평가방법" in flat
        for row in g:
            for k, c in enumerate(row):
                if not (mult_name(c) or re.search(r"배수|Multiple|멀티플", c, re.I)):
                    continue
                for c2 in row[k + 1:]:
                    v = _multiple(c2)
                    if v and 0.05 < v < 500:
                        if summ and re.search(r"유사|비교|적용|평균|Peer|거래배수", c, re.I):
                            sv.append(v)
                        av.append(v)
                        break
    return list(dict.fromkeys(sv)), list(dict.fromkeys(av))


def peers_fallback(grids, applied=None):
    """반환: (비교회사 목록, 적용 배수, 배수 이름) 또는 None.
    평균이 '적용 배수'와 정확히 맞는 표(또는 선정 표의 회사 조합)만 채택. 사업부문별로 배수가 둘 이상이면(부문별 평가) 하지 않음"""
    from itertools import product
    sv, av = _applied_cands(grids)
    if len({round(x, 2) for x in sv}) > 1:
        return None
    A = sv or av or ([applied] if applied else [])
    if not A:
        return None
    pool = _pool(grids)
    sel = _selected_names(grids)
    seln = {_pnorm(n) for n in sel or []}
    hits = []
    groups = {}
    for p in pool:
        groups.setdefault(p["key"], []).append(p)
    for k, ps in groups.items():
        u = {}
        for p in ps:
            u.setdefault(_pnorm(p["name"]), p)
        ps = _mask_ox(grids[k[0]], list(u.values()))
        if not _varied(p["v"] for p in ps):
            continue
        for a in A:
            rp, ok = reconcile_peers([{"name": p["name"], "v": p["v"]} for p in ps], a)
            if not ok:
                continue
            gone = [p for p in ps if _pnorm(p["name"]) not in {_pnorm(x["name"]) for x in rp}]
            if gone and (not seln or any(_in_sel(p["name"], seln) for p in gone)):
                continue                       # 덜어낸 회사가 '최종 선정' 회사면(또는 선정 표가 없으면) 우연일 수 있어 안 씀
            hits.append((rp, a, ps[0]["mult"]))
            break
    if sel and len(sel) == 1:                  # 비교회사가 한 곳뿐(인카금융서비스 ← 에이플러스에셋)
        for p in pool:
            if _in_sel(p["name"], seln) and any(abs(p["v"] - a) <= match_tol(a) for a in A):
                return [{"name": p["name"], "v": p["v"]}], p["v"], p["mult"]
    if sel and 2 <= len(sel) <= 12:
        byn = {}
        tcount = {}
        for p in pool:
            tcount.setdefault(p["key"], set()).add(_pnorm(p["name"]))
        for p in pool:
            if len(tcount[p["key"]]) > 1:      # 회사별로 따로 그린 표(한 표에 한 회사)만 조합(여러 행을 섞으면 우연히 맞음)
                continue
            for n in sel:
                if _in_sel(p["name"], {_pnorm(n)}):
                    byn.setdefault(_pnorm(n), {})[p["v"]] = p
        order = [_pnorm(n) for n in sel]
        if all(n in byn for n in order):
            space = 1
            for n in order:
                space *= len(byn[n])
            if space <= 20000:
                for combo in product(*[sorted(byn[n]) for n in order]):
                    if not _varied(combo):
                        continue
                    m = sum(combo) / len(combo)
                    a = next((a for a in A if abs(m - a) <= match_tol(a)), None)
                    if a:
                        hits.append(([{"name": byn[n][v]["name"], "v": v} for n, v in zip(order, combo)], a,
                                     byn[order[0]][combo[0]]["mult"]))
                        break
    if not hits:
        return None

    def rank(h):
        ps, a, _ = h
        ins = sum(1 for p in ps if _in_sel(p["name"], seln)) if seln else 0
        return (ins == len(ps) if seln else True, A.index(a) == 0, ins, len(ps))
    ps, a, mn = max(hits, key=rank)
    if seln and not any(_in_sel(p["name"], seln) for p in ps):
        return None                            # 선정 표가 있는데 하나도 안 겹치면 다른 표(후보·참고)
    return ps, a, mn



def peers_loose(grids):
    """평균이 적용 배수와 정확히 맞는 조합이 없을 때(국내·해외 가중평균, 여러 기간 평균 등 예전 문서)
    '최종 선정' 회사들의 개별 배수만 보여줌(검증 표시 없음). 같은 표의 '적용 여부' 행이 X인 회사는 뺌.
    반환: (비교회사 목록, 배수 이름) 또는 None"""
    sel = _selected_names(grids)
    seln = {_pnorm(n) for n in sel or []}
    groups = {}
    for p in _pool(grids):
        groups.setdefault(p["key"], []).append(p)
    best = None
    for (ti, shape, _), ps in groups.items():
        u = {}
        for p in ps:
            u.setdefault(_pnorm(p["name"]), p)
        ps = list(u.values())
        if not _varied(p["v"] for p in ps):
            continue
        ps = _mask_ox(grids[ti], ps)
        ps = [p for p in ps if p["v"] <= 100]     # 100배 넘는 값은 보통 '비경상적'으로 빠진 회사
        if len(ps) < 2 or not _varied(p["v"] for p in ps):
            continue
        ins = sum(1 for p in ps if _in_sel(p["name"], seln)) if seln else 0
        if seln and ins == 0:
            continue
        key = (ins, shape == "h", -ti, len(ps))   # 선정 회사와 많이 겹치고, 가로형(회사별 계산표)·앞쪽(주된 기간) 표 우선
        if best is None or key > best[0]:
            best = (key, ps)
    if not best:
        return None
    ps = best[1]
    return [{"name": p["name"], "v": p["v"]} for p in ps], ps[0]["mult"]


# ---------------- 공모가 산정 근거가 있는 구간 ----------------
def _section_from(xml_text, st, limit=1500000):
    rest = xml_text[st: st + limit]
    # 다음 큰 장(Ⅴ. 자금의 사용목적 등)이 나오면 거기서 끊는다
    end = re.search(r"<TITLE[^>]*>\s*(Ⅴ|V|5)\s*\.[^<]*</TITLE>|<TITLE[^>]*>[^<]*자금의\s*사용\s*목적[^<]*</TITLE>",
                    rest[200:], re.I)
    return rest[: end.start() + 200] if end else rest[:900000]


def pricing_section(xml_text):
    """희망공모가 산정 근거(적용 PER·비교회사·할인율)는 증권신고서
       'Ⅳ. 인수인의 의견(분석기관의 평가의견) - 1. 공모가격에 대한 의견'에 있다.
       (‘3. 공모가격 결정방법’은 절차 설명뿐이고 이 장을 참조하라고만 적혀 있음)
       스팩 합병 신고서는 '합병가액 산출근거' 쪽."""
    titles = list(re.finditer(r"<TITLE[^>]*>([^<]*)</TITLE>", xml_text, re.I))
    for pat in (r"인수인의\s*의견|분석기관의\s*평가\s*의견",
                r"공모\s*가격에\s*대한\s*의견",
                r"합병\s*(가액|비율)[^<]{0,20}(산출|산정|근거)|외부평가",
                r"(공모|발행|모집|매출)\s*가(격|액)?\s*(의\s*)?(결정|산정)"):
        hit = next((m for m in titles if re.search(pat, m.group(1))), None)
        if hit:
            return _section_from(xml_text, hit.start())
    # 제목 태그가 없으면 본문에서 '공모가격에 대한 의견' 문구(참조 문장이 아닌 것)를 찾는다
    for m in re.finditer(r"공모\s*가격에\s*대한\s*의견", xml_text):
        if "참고" not in xml_text[m.end(): m.end() + 60] and "참조" not in xml_text[m.end(): m.end() + 60]:
            return _section_from(xml_text, m.start())
    return ""


def _plain(s):
    import html as _h
    s = re.sub(r"</(P|TD|TE|TH|TU|TR|TITLE)>", "\n", s, flags=re.I)
    s = _h.unescape(re.sub(r"<[^>]+>", " ", s))
    return "\n".join(_clean(x) for x in s.split("\n") if x.strip())


WON = r"([\d]{1,3}(?:,\d{3})+|\d{3,7})\s*원"
PCTV = r"(-?\d{1,2}(?:\.\d+)?)\s*%"


def _summary_from_grids(grids):
    out = {}
    for g in grids:
        for row in g:
            label = _clean(" ".join(dict.fromkeys(row[:2])))
            rest = " ".join(row[1:]) if len(row) > 1 else ""
            vals = " ".join(dict.fromkeys(row[1:]))
            if "fair" not in out and re.search(r"주당\s*평가\s*가(액|치|격)", label):
                m = re.search(WON, vals) or re.search(r"([\d,]{4,})", vals)
                if m:
                    out["fair"] = int(m.group(1).replace(",", ""))
            if "disc" not in out and re.search(r"할인율", label) and not re.search(r"현가", label):
                ps = re.findall(PCTV, vals)
                if len(ps) >= 2 and "~" in vals:          # 범위(예: 36.55% ~ 25.30%)만. 단일 값은 현가할인율일 수 있음
                    out["disc"] = [float(p) for p in ps[:2]]
            if "band" not in out and re.search(r"(희망\s*공모\s*가|공모\s*희망\s*가|확정\s*공모\s*가|밴드)", label):
                ws = re.findall(WON, vals) or re.findall(r"([\d]{1,3}(?:,\d{3})+)", vals)
                if len(ws) >= 2:
                    out["band"] = [int(w.replace(",", "")) for w in ws[:2]]
            if "applied" not in out and re.search(r"(적용|평균)", label) and mult_name(label):
                v = next((x for x in (_multiple(c) for c in row[1:]) if x is not None), None)
                if v is None:
                    m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*배", rest)
                    v = float(m.group(1)) if m else None
                if v is not None:
                    out["applied"], out["appliedMult"] = v, mult_name(label)
    return out


def _flat(plain):
    return re.sub(r"\s+", " ", plain.replace("|", " "))


def summary_table(plain):
    """【공모가 산정 요약표】와 '가. 평가결과' 표에서 핵심 숫자만 (단위 칸이 따로 있는 표도 허용)"""
    f = _flat(plain[:60000])
    out = {}
    NUM = r"(\d{1,4}(?:,\d{3})*(?:\.\d+)?)"
    m = re.search(r"평가\s*모형\s*" + MULT, f, re.I)
    if m:
        out["appliedMult"] = mult_name(m.group(1))
    # ② 비교대상회사/유사기업 PER(PSR·PBR…) [배] 11.15 [배]
    m = re.search(r"②\s*(?:비교\s*대상\s*회사|비교\s*대상\s*기업|비교\s*회사|비교\s*기업|유사\s*기업|유사\s*회사|적용)?\s*(?:의\s*)?(?:평균\s*)?"
                  + MULT + r"\s*(?:\(\s*배\s*\)|배|x)?\s*" + NUM, f, re.I)
    if m:
        v = float(m.group(2).replace(",", ""))
        if 0 < v < 1000:
            out["applied"] = v
            out["appliedMult"] = out.get("appliedMult") or mult_name(m.group(1))
    m = re.search(r"주당\s*평가\s*가(?:액|치)(?:\s*\([^가-힣]{0,24})?\s*(?:원\s*([\d,]{4,})|([\d,]{4,})\s*원)", f)
    if m:
        out["fair"] = int((m.group(1) or m.group(2)).replace(",", ""))
    PC = r"(\d{1,2}(?:\.\d+)?)\s*%"
    m = re.search(r"평가\s*가(?:액|치)\s*(?:에\s*)?대한\s*할인율\s*(?:%\s*)?" + PC + r"\s*~\s*" + PC, f) \
        or re.search(r"공모\s*가?\s*할인율\s*(?:%\s*)?" + PC + r"\s*~\s*" + PC, f)
    if m:
        out["disc"] = [float(m.group(1)), float(m.group(2))]
    m = re.search(r"(?:희망\s*공모\s*가(?:액|격)?|공모\s*희망\s*가(?:액|격)?)\s*(?:의\s*범위|밴드)?\s*(?:원\s*)?([\d,]{4,})\s*원?\s*~\s*([\d,]{4,})\s*원?", f)
    if m:
        out["band"] = [int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))]
    return out


def valuation_info(xml_text):
    sec = pricing_section(xml_text)
    if not sec:
        return {}
    plain = _plain(sec)
    tables = re.findall(r"<TABLE\b.*?</TABLE>", sec, re.S | re.I)
    grids, pos = [], []
    for t in tables[:400]:
        if len(t) > 400000:
            continue
        soup = BeautifulSoup(t, "html.parser")
        tb = soup.find("table")
        if tb is not None:
            grids.append(_grid(_rows(tb)))
            pos.append(sec.find(t[:200]))
    s = _summary_from_grids(grids)
    # 1순위: 증권신고서 표준 【공모가 산정 요약표】(평가모형 / ② 비교회사 배수 / 주당 평가가액 / ④ 할인율 / 희망공모가액)
    #   기술특례 회사의 '할인율 15%'(현가할인율) 같은 다른 할인율과 섞이지 않도록 이 표를 먼저 읽는다
    for k, v in summary_table(plain).items():
        s[k] = v

    # 본문 문장에서 보완
    if "applied" not in s:
        m = re.search(r"(?:적용|평균)\s*" + MULT + r"[^\d\n]{0,25}(\d{1,3}(?:\.\d+)?)\s*배", plain, re.I)
        if m:
            s["applied"], s["appliedMult"] = float(m.group(2)), mult_name(m.group(1))
    if "fair" not in s:
        m = re.search(r"주당\s*평가\s*가(?:액|치|격)[^\d\n]{0,25}" + WON, plain)
        if m:
            s["fair"] = int(m.group(1).replace(",", ""))
    if "disc" not in s:
        for m in re.finditer(r"할인율[^\d\n%]{0,20}" + PCTV + r"\s*~\s*" + PCTV, plain):
            if "현가" not in plain[max(0, m.start() - 6): m.start()]:
                s["disc"] = [float(m.group(1)), float(m.group(2))]
                break
    if "band" not in s:
        m = re.search(r"희망\s*공모\s*가(?:액|격)?[^\d\n]{0,30}" + WON + r"\s*~\s*" + WON, plain)
        if m:
            s["band"] = [int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))]

    # 비교회사 표: 배수 값이 있는 표 중, 평균이 적용 배수와 맞는 표를 우선
    found = []
    for k, g in enumerate(grids):
        p = peers_from_grid(g)
        if p and len({x["v"] for x in p["peers"]}) == 1:   # 모든 회사 값이 같음 = '적용 배수' 행을 읽은 것(회사별 배수가 아님)
            p = None
        if p:
            before = sec[max(0, pos[k] - 3000): pos[k]] if pos[k] >= 0 else ""
            p["final"] = bool(re.search(r"최종", before[-1500:]))
            vs = [x["v"] for x in p["peers"]]
            p["mean"] = sum(vs) / len(vs)
            found.append(p)
    applied = s.get("applied")

    def score(p):
        sc = 0
        ref = applied or p.get("avg")
        if ref and mean_ok(p["peers"], ref):
            sc += 4
        if p.get("avg") and mean_ok(p["peers"], p["avg"]):
            sc += 2
        if p["final"]:
            sc += 2
        if applied and s.get("appliedMult") == p["mult"]:
            sc += 1
        return sc
    # 표 평균이 적용 배수와 정확히 안 맞으면, 최종 단계에서 빠진 회사를 덜어내 맞춰 본다(예: 5곳 중 1곳 제외)
    if applied:
        for p in found:
            ps, ok = reconcile_peers(p["peers"], applied)
            if ok and ps is not p["peers"]:
                p["peers"], p["mean"], p["final"] = ps, sum(x["v"] for x in ps) / len(ps), True
    peer = max(found, key=score) if found else None
    # 최종 비교회사만: 적용 배수와 평균이 맞는 표를 우선. 안 맞으면 '적용 배수 칸'에서 거꾸로, 그다음 '최종 선정' 문장으로
    if applied and not (peer and score(peer) >= 4):
        fin = None
        for g in grids:
            fin = peers_by_applied(g, applied)
            if fin:
                break
        if not fin:
            pool = {}
            for p in found:
                for q in p["peers"]:
                    pool.setdefault(q["name"], q)
            fin = peers_from_text(plain, list(pool.values()), applied)
        if fin:
            peer = {"mult": s.get("appliedMult") or (peer or {}).get("mult"), "peers": fin, "avg": applied,
                    "final": True, "mean": sum(x["v"] for x in fin) / len(fin)}
        elif peer:
            peer = None                     # 평균이 적용 배수와 안 맞는 표 = 1·2차 후보일 가능성 → 보여주지 않음

    sv_, av_ = _applied_cands(grids)
    cand_ = sv_ or av_
    suspect = bool(applied and cand_ and not any(abs(applied - c) <= match_tol(c) for c in cand_))
    dup = bool(peer and len({_pnorm(x["name"]) for x in peer["peers"]}) < len(peer["peers"]))   # '국내 비교회사' 같은 묶음 머리글을 이름으로 읽음
    if dup or suspect or not (peer and (score(peer) >= 4 or not applied)):
        fb = peers_fallback(grids, applied)
        if fb and peer and score(peer) >= 4 and not dup:          # 기본 방식으로 이미 맞는 표가 있으면, 그 회사들이 '선정' 표와 안 맞을 때만 바꿈
            seln = {_pnorm(n) for n in _selected_names(grids) or []}
            if not seln or all(_in_sel(x["name"], seln) for x in peer["peers"]):
                fb = None
        if fb:
            fps, fa, fmn = fb
            peer = {"mult": fmn, "peers": fps, "avg": fa, "final": True, "mean": fa}
            if not applied or abs(fa - applied) > match_tol(fa):     # 요약 문장에서 다른 숫자(시장 평균 PER, 첫 회사 배수 등)를 읽었던 것
                s["applied"], s["appliedMult"] = fa, fmn
            applied = fa
    loose = False
    if not peer:
        lz = peers_loose(grids)
        if lz:
            peer = {"mult": lz[1], "peers": lz[0], "avg": None, "final": False,
                    "mean": sum(x["v"] for x in lz[0]) / len(lz[0])}
            loose = True
    out = {"method": s.get("appliedMult") or (peer["mult"] if peer else None),
           "appliedMult": applied if applied is not None else (round(peer["mean"], 2) if peer and score(peer) >= 4 else
                                                              (peer.get("avg") if peer else None)),
           "fairValue": s.get("fair"),
           "bandDoc": s.get("band") if s.get("band") and len(s["band"]) == 2 else None,
           "peers": [{"name": x["name"], "v": round(x["v"], 2)} for x in peer["peers"][:20]] if peer else [],
           "peerChecked": bool(peer and not loose and score(peer) >= 4)}
    if peer and len(peer["peers"]) == 1:
        out["peerSingle"] = True
    if loose:
        out["peerLoose"] = True             # 개별 배수만(평균 검증 안 됨) — sanitize 에서 지우지 않음
    disc = s.get("disc")
    fair, band = out["fairValue"], out["bandDoc"]
    if fair and band and fair < band[0] * 0.9:          # '주당 평가가액'을 엉뚱한 숫자(단위 칸 등)로 읽은 경우
        ok = [d for d in (disc or []) if 0 < d < 80]
        fair = out["fairValue"] = round(band[1] / (1 - min(ok) / 100)) if ok else None
    if disc:
        disc = sorted(d for d in disc if 0 <= d < 80)
    if not disc and fair and band:                      # 표에 없으면 직접 계산
        disc = sorted(round((1 - b / fair) * 100, 1) for b in band)
    out["discountRange"] = disc or None
    # 근거 문장(사람이 확인하라고)
    out["peerNote"] = None
    for m in re.finditer(r"[^\n]{0,80}(유사회사|비교회사|비교기업|유사기업)[^\n]{0,40}(선정|최종)[^\n]{0,120}", plain):
        if good_peer_note(_clean(m.group(0))):        # 상투적인 설명 문장은 건너뛰고 실제 선정 결과 문장을 씀
            out["peerNote"] = _clean(m.group(0))[:220]
            break
    if not any([out["appliedMult"], out["fairValue"], out["peers"], out["discountRange"]]):
        return {}
    return sanitize(out)


def debug_sample(xml_text, limit=15000):
    """실제 문서에서 잘 읽히는지 확인용(웹 저장소 data/debug 에 남김)"""
    sec = pricing_section(xml_text)
    return {"found": bool(sec), "len": len(sec), "head": _plain(sec)[:limit] if sec else ""}


NOTE_JUNK = re.compile(r"평가\s*방법이\s*간단|주관\S{0,6}\s*(?:판단\s*)?개입|시장의\s*오류|공모가\s*협의|희망공모가액\s*최종|IR\s*일정|"
                       r"재무제표\s*검토|첨부서류|자산가치와\s*수익가치|외형요건|완전성을\s*보장")


def good_peer_note(n):
    """비교회사 근거 문장이 '총 N개사를 … 비교회사로 (최종) 선정' 같은 실제 선정 결과인지
       (신고서마다 반복되는 상대가치 평가 설명·일정표 문장은 제외)"""
    n = str(n or "")
    if NOTE_JUNK.search(n):
        return False
    return bool(re.search(r"\d+\s*개\s*(?:사|회사|기업)[^.]{0,60}?선정|선정\s*하였|최종\s*선정", n))


def sanitize(v):
    """이미 저장된 평가 정보의 비교회사 목록을 다시 점검(문서를 다시 읽지 않고)
    · 회사명이 아닌 칸(기간·금액·각주) 제거, 각주 표시 정리
    · 평균이 적용 배수와 정확히 맞는지 확인하고, 안 맞으면 빠진 회사를 덜어내 맞춰 본다"""
    if not v:
        return v
    if v.get("peerNote") and not v.get("peerSrc") and not good_peer_note(v["peerNote"]):
        v["peerNote"] = None        # 상투적인 설명 문장은 근거로 보여주지 않음
    if v.get("method") in ("EV/SALES", "EV/CAPACITY", "EV/PIPELINE"):
        v["method"] = {"EV/SALES": "EV/Sales", "EV/CAPACITY": "EV/Capacity", "EV/PIPELINE": "EV/Pipeline"}[v["method"]]   # 예전 표기 통일
    if v.get("method") == "PER" and v.get("appliedMult") is not None and v["appliedMult"] < 1:
        v["method"] = None          # PER 1배 미만은 있을 수 없음 → PBR·P/EV 등을 PER로 잘못 읽은 것(미래에셋생명 0.77배)
    ps, marked = [], set()
    junk = any(NOT_COMPANY.match(_name(p.get("name") or "").replace(" ", "")) for p in v.get("peers") or [])
    for p in v.get("peers") or []:
        raw = p.get("name") or ""
        n = _name(raw)
        if _is_name(n) and n not in {q["name"] for q in ps}:
            if FOOTNOTE.search(re.sub(r"\(\s*주\s*\)\s*$", "", _clean(raw))):
                marked.add(len(ps))
            ps.append({"name": n, "v": p["v"]})
    am = v.get("appliedMult")
    single = len(ps) == 1 and am and abs(ps[0]["v"] - am) <= match_tol(am) and v.get("peerSingle")
    if not single and (len(ps) < 2 or len({p["v"] for p in ps}) == 1):   # 값이 모두 같으면 적용 배수 행(회사별 배수 아님) → 보여주지 않음
        ps = []
    if ps and am:
        named = list(ps)
        ps, ok = reconcile_peers(ps, am, marked=marked)
        # 평균이 적용 배수와 3% 넘게 다르면 최종 비교회사 표가 아님(1·2차 후보·다른 표) → 보여주지 않음
        if v.get("peerLoose"):
            ps, ok = named, False
        elif not ok and abs(sum(p["v"] for p in ps) / len(ps) - am) / am > 0.03:
            # 단, 이름이 깨진 줄(O·X 등)을 뺀 탓에 평균이 달라진 경우엔 이름이 확실한 회사는 남긴다(검증 표시는 안 함)
            ps = named if junk else []
    else:
        ok = False
    v["peers"], v["peerChecked"] = ps, bool(ok)
    return v
