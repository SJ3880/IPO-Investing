"""
IPO 단계별 현황(파이프라인) 만들기 → data/pipeline.json
  심사중 → 심사승인(신고서 제출 전) → 공모 진행(신고서·수요예측·청약·상장대기) → 상장완료
  + 철회·미승인, 월별 추이, 분기별 공모주 성과, 다가오는 일정
"""
import re
from datetime import date, timedelta
from statistics import median


def clean_name(name):
    """표시용 회사명: KIND 원문의 '(주)'·'㈜'·'주식회사'·'농업회사법인' 같은 법인 표기 떼기(예: '(주) 이녹스에코엠' → '이녹스에코엠')"""
    s = str(name or "").strip()
    s = re.sub(r"\(\s*주\s*\)|㈜|주식회사|^농업회사법인\s*", " ", s)
    return re.sub(r"\s+", " ", s).strip() or str(name or "").strip()


def norm(name):
    s = str(name or "")
    s = re.sub(r"\((유가|코스닥|코넥스|주|구\s*[^)]*)\)", "", s)
    s = s.replace("㈜", "").replace("주식회사", "")
    return re.sub(r"[\s\.\-·]", "", s).lower()


# 영문 약자를 한글로 읽은 이름(KTE ↔ 케이티이): KIND·DART가 같은 회사를 서로 다르게 적는 경우 맞추기
_LETTER = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                   "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트".split()))


def name_keys(name):
    n = norm(name)
    spelled = re.sub(r"[a-z]", lambda m: _LETTER[m[0].upper()], n)
    return {n, spelled}


def d(s):
    m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", str(s or ""))
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def drange(text, ref=None):
    """'2026.09.23~2026.10.01' / '2026-09-23 ~ 10-01' → (시작, 끝)"""
    t = str(text or "")
    full = re.findall(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", t)
    if len(full) >= 2:
        a, b = full[0], full[1]
        return date(*map(int, a)), date(*map(int, b))
    if len(full) == 1:
        a = date(*map(int, full[0]))
        rest = t.split("~", 1)[1] if "~" in t else ""
        m = re.search(r"(\d{1,2})[./-](\d{1,2})", rest)
        if m:
            b = date(a.year, int(m[1]), int(m[2]))
            if b < a:
                b = date(a.year + 1, b.month, b.day)
            return a, b
        return a, a
    return None, None


def iso(x):
    return x.isoformat() if x else None


def num(s):
    v = re.sub(r"[^\d.]", "", str(s or ""))
    try:
        return float(v) if v else None
    except ValueError:
        return None


def stage_of(res):
    """KIND 예비심사 '심사결과' → 단계
    청구서 접수 = 심사중 / 심사 승인 = 예비심사 승인(상장 전) / 상장 승인 = 상장 완료
    심사 철회·심사 미승인·공모 철회·상장 철회·승인효력기간 만료 = 철회·미승인"""
    r = (res or "").replace(" ", "")
    if r in ("청구서접수", "") or "접수" in r or "심사중" in r:
        return "review"
    if r == "심사승인":
        return "approved"
    if r == "상장승인":
        return "listed"
    if any(k in r for k in ("철회", "미승인", "만료", "부적격")):
        return "withdrawn"
    return "other"


def spac_ipo(name):
    """스팩(기업인수목적회사) 자체 이름: '…스팩25호', '…제12호스팩', '…기업인수목적…', '케이프이에스제4호'"""
    n = str(name or "").replace(" ", "")
    return "기업인수목적" in n or bool(re.search(r"스팩(?:\d+호)?$|스팩\d+호|스팩제?\d+호|제\d+호$", n))


def no_ipo(it):
    lt = str(it.get("listType") or "")
    return bool(it.get("spac")) or (not it.get("offer") and any(k in lt for k in ("이전", "합병")))


def add_months(x, m):
    import calendar
    y, mo = divmod(x.month - 1 + m, 12)
    yy, mm = x.year + y, mo + 1
    return date(yy, mm, min(x.day, calendar.monthrange(yy, mm)[1]))


# ------------------------------------------------------------------ 메인
def build(today, listed_items, pub_df, inv_df, demand38, enrich=None, log=print, withdrawn_fn=None):
    """
    listed_items : update.py 가 만든 상장완료 종목 목록
    pub_df       : KIND 공모기업 진행현황 (없으면 None)
    inv_df       : KIND 상장예비심사 (없으면 None)
    demand38     : 38 수요예측 결과 행
    enrich(name, filed) → dict : DART에서 공모구조·유통비율·트랙 등 (선택)
    withdrawn_fn(name, after) → 'YYYY-MM-DD' : DART 철회신고서 날짜(신고서 뒤에 냈을 때만, 선택)
    """
    listed_by = {}
    for it in listed_items:
        listed_by.setdefault(norm(it["name"]), []).append(it)

    def is_listed(name, after=None):
        for it in listed_by.get(norm(name), []):
            ld = date.fromisoformat(it["listed"])
            if after is None or ld >= after - timedelta(days=30):
                return it
        return None

    listed_rcp = {it.get("rcpNo") for it in listed_items if it.get("rcpNo")}

    # ---------- 공모 진행
    offering, filed_names, skipped = [], {}, []
    spac_listed = []                                # 스팩(SPAC) 자체 상장 완료분(KIND 공모기업 현황 기준, 상세 분석 없이 기본 정보만)
    wd_offer = []                                   # 신고서 낸 뒤 철회신고서를 낸 회사(KIND 반영 전에도 공모 진행에서 뺌)
    if pub_df is not None and len(pub_df):
        for _, r in pub_df.iterrows():
            name = clean_name(r.get("회사명"))
            if not name:
                continue
            sp = spac_ipo(name)
            filed = d(r.get("신고서제출일"))
            ds, de = drange(r.get("수요예측일정"))
            ss, se = drange(r.get("청약일정"))
            ld = d(r.get("상장예정일"))
            pay_d = d(r.get("납입일"))
            # 정정신고서로 일정이 미뤄졌는데 KIND 납입일·상장예정일은 옛 일정 그대로인 경우(피지티 2026-12: 청약 2027-01-26인데 상장예정 2026-12-29)
            # → 청약(없으면 수요예측) 시작보다 앞선 납입일·상장예정일은 비움(남겨 두면 '상장예정일 지남'으로 공모 진행에서 빠짐)
            first_ev = ss or ds
            if first_ev and ld and ld < first_ev:
                ld = None
            if first_ev and pay_d and pay_d < first_ev:
                pay_d = None
            for k in name_keys(name):
                filed_names.setdefault(k, []).append(filed or ds or ss)
            if sp and ld and ld <= today:            # 상장까지 끝난 스팩 → 상장완료(SPAC) 목록
                offer_, amt_ = num(r.get("확정공모가")), num(r.get("공모금액(백만원)"))
                spac_listed.append({"name": name, "listed": iso(ld), "filed": iso(filed), "sub": [iso(ss), iso(se)],
                                    "offer": int(offer_) if offer_ else None, "amount": int(amt_ * 1e6) if amt_ else None,
                                    "uw": str(r.get("상장주선인") or "").strip() or None, "spacIpo": True})
                continue
            near = [x for x in (ds, ss, ld) if x]
            recent = (filed and (today - filed).days <= 200) or \
                     (near and max(near) >= today - timedelta(days=45))
            why = ("이미 상장" if is_listed(name, filed) else
                   "신고서 200일 경과" if not recent else
                   "상장예정일 지남" if ld and ld < today - timedelta(days=3) else
                   "청약 후 2주·상장일 미정" if not ld and se and (today - se).days > 14 else
                   "수요예측 후 45일 경과" if ds and (today - ds).days > 45 else None)
            if why:
                if recent and why != "이미 상장":
                    # 철회신고서를 냈는데 옛 상장예정일이 지나 '상장예정일 지남'으로 빠지면 공모 진행·심사승인·철회 어디에도 안 남음
                    # (이노보테라퓨틱스 2026-12: 12-04 철회신고서 → 12-20 갱신에서 사라짐) → 빠지는 이유보다 철회 확인을 먼저
                    wdt = None
                    if withdrawn_fn and not sp:
                        try:
                            wdt = withdrawn_fn(name, filed or ds or ss)
                        except Exception as e:
                            log(f"  - {name} 철회신고서 확인 실패: {e}")
                    if wdt:
                        skipped.append({"name": name, "filed": iso(filed), "why": f"철회신고서 {wdt}"})
                        wd_offer.append({"name": name, "date": wdt,
                                         "row": {"uw": str(r.get("상장주선인") or "").strip() or None}})
                    else:
                        skipped.append({"name": name, "filed": iso(filed), "why": why})
                continue
            if ds and today < ds:
                stage = "신고서 제출"
            elif ds and de and ds <= today <= de:
                stage = "수요예측 중"
            elif ss and today < ss:
                stage = "청약 대기"
            elif ss and se and ss <= today <= se:
                stage = "청약 중"
            elif se and today > se:
                stage = "상장 대기"
            elif de and today > de:                  # 수요예측은 끝났는데 청약 일정 정보가 없음
                stage = "상장 대기" if ld else "청약 대기"
            else:
                stage = "신고서 제출"
            offer = num(r.get("확정공모가"))
            amt = num(r.get("공모금액(백만원)"))
            dm = None
            base = filed or ds or ss
            for x in demand38:
                if norm(x["name"]) == norm(name) and base and -20 <= (x["d"] - base).days <= 120:
                    dm = x
                    break
            band38 = None
            nums = [int(v.replace(",", "")) for v in re.findall(r"\d[\d,]*", str(r.get("희망공모가") or "")) if v.replace(",", "").isdigit()]
            nums = [v for v in nums if v >= 100]
            if len(nums) >= 2:
                band38 = [min(nums), max(nums)]
            sc = str(r.get("청약경쟁률") or "").split(":")[0]
            sub_comp = num(sc) if re.search(r"\d", sc) else None
            row = {
                "name": name, "filed": iso(filed), "demand": [iso(ds), iso(de)], "sub": [iso(ss), iso(se)],
                "pay": iso(pay_d), "listDate": iso(ld), "stage": stage,
                "offer": int(offer) if offer else None,
                "amount": int(amt * 1e6) if amt else None,
                "uw": str(r.get("상장주선인") or "").strip() or None,
                "band": band38 or (dm or {}).get("band"), "instComp": (dm or {}).get("instComp"),
                "commit": (dm or {}).get("commit"), "subComp": sub_comp,
            }
            if sp:                                   # 스팩: 증권신고서 상세 분석(DART)은 하지 않고 일정·공모가·주관사만
                row.update({"spacIpo": True, "sector": "기업인수목적회사(SPAC)"})
                if row["offer"] and row["amount"]:
                    row["shares"] = int(row["amount"] / row["offer"])
            if enrich and not sp:
                try:
                    base_d = filed or ((ds or ss) - timedelta(days=60) if (ds or ss) else None)
                    row.update(enrich(name, base_d) or {})   # 최근 증권신고서가 있는 같은 이름 회사만 연결됨
                except Exception as e:
                    log(f"  - {name} 공모 상세 실패: {e}")
            if row.get("rcpNo") and row["rcpNo"] in listed_rcp:   # 이름이 달라도(하나에어로다이내믹스 ↔ 하나에어로) 같은 신고서면 이미 상장
                continue
            if row.get("market") == "코넥스":
                skipped.append({"name": name, "filed": iso(filed), "why": "코넥스로 판별"})
                continue
            if withdrawn_fn and not sp:
                try:
                    wdt = withdrawn_fn(name, filed or ds or ss)
                except Exception as e:
                    wdt = None
                    log(f"  - {name} 철회신고서 확인 실패: {e}")
                if wdt:
                    log(f"  - {name}: 철회신고서({wdt}) → 공모 진행에서 빼고 철회 탭으로")
                    skipped.append({"name": name, "filed": iso(filed), "why": f"철회신고서 {wdt}"})
                    wd_offer.append({"name": name, "date": wdt, "row": row})
                    continue
            # 희망밴드는 DART 증권신고서(최신 정정본) 값이 우선, 숫자가 깨졌거나 없으면 38·KIND 일정의 희망가
            # (이노보테라퓨틱스: 38 목록에서 빠져 밴드가 비었음 / 제이앤티지: 38 21,000~26,000 vs 신고서 26,400~31,900)
            bdoc = (row.get("valuation") or {}).get("bandDoc")
            if (bdoc and len(bdoc) == 2 and all(isinstance(x, (int, float)) and x for x in bdoc)
                    and 100 <= bdoc[0] < bdoc[1] <= bdoc[0] * 2):
                bdoc = [int(bdoc[0]), int(bdoc[1])]
                o_, b_ = row.get("offer"), row.get("band")
                stale = o_ and b_ and b_[0] <= o_ <= b_[1] and not (bdoc[0] * 0.97 <= o_ <= bdoc[1] * 1.03)
                if b_ and list(b_) != bdoc:
                    log(f"  - {name}: 희망밴드 38 {b_} vs 신고서(DART) {bdoc} → " + ("확정 공모가가 38 밴드 안이라 38 유지" if stale else "신고서 값 사용"))
                if not stale:
                    row["band38"] = b_ if b_ and list(b_) != bdoc else None
                    row["band"] = bdoc
            sh, bd = row.get("shares"), row.get("band")
            if sh and row["offer"]:                      # 공모금액 = 공모주식수 × 확정 공모가(38 금액은 희망가 하단 그대로인 경우가 있음)
                row["amount"], row["amountHi"] = int(sh * row["offer"]), None
            elif sh and bd:                              # 확정 전: 희망밴드 하단~상단
                row["amount"], row["amountHi"] = int(sh * bd[0]), int(sh * bd[1])
            from dart import doc_old_ratio
            from dart import doc_offer_amount
            oa = doc_offer_amount(row.get("fundDoc"), row.get("oldShareRatio"))
            if not oa and not sp:                        # 밴드 하단 미만 확정 + 정정으로 주식수 축소(제논 220만 → 176만주, KIND 140.8억)
                from dart import doc_offer_amount_cut
                oa = doc_offer_amount_cut(row.get("fundDoc"), row.get("offer"), sh, row.get("band"), row.get("oldShareRatio"))
            if oa and row["offer"]:
                row["amount"], row["amountHi"] = int(oa), None             # 원문(확정공모가 기준) 공모금액
                # 밴드 하단 미달 확정 때 정정으로 공모주식수를 줄이는 경우(인터엑스 300만 → 240만주, 데스틴파워 220만 → 200만주):
                # 주요정보 주식수는 옛 값이라 원문 확정 공모금액 ÷ 확정 공모가로 맞춤(상장완료 쪽 update.py 와 같은 규칙)
                sh_doc = round(oa / row["offer"])
                if sh and sh_doc != sh and 0.3 <= sh_doc / sh <= 1.5:
                    log(f"  - {name}: 공모주식수 {sh:,} → {sh_doc:,} (원문 확정 공모금액 ÷ 확정 공모가)")
                    row["shares"] = sh_doc
            od = doc_old_ratio(row.get("fundDoc"), row.get("amount"))   # 구주매출 비중은 원문 조달 내역 기준
            if od is not None:
                row["oldShareRatio"] = od
            if row.get("fundUse"):                       # 자금 사용 목적 표 보정·점검(신고서 기준 금액 = 희망가 하단 기준)
                from dart import fund_fix
                base = row.get("fundBase") or (int(sh * bd[0]) if sh and bd else row.get("amount"))
                row.setdefault("fundUseRaw", row["fundUse"])
                row["fundUse"], row["fundChk"] = fund_fix(row["fundUseRaw"], base, row.get("oldShareRatio"))
            price = row["offer"] or (row["band"][1] if row.get("band") else None)
            if row.get("totalShares") and row.get("shares") and not (0.02 <= row["shares"] / row["totalShares"] <= 0.9):
                row["totalShares"] = None              # 상장예정주식수를 잘못 읽은 경우 시총을 비워 둔다
            if price and row.get("totalShares"):
                row["marcapAtOffer"] = int(price * row["totalShares"])
            offering.append(row)
    # 같은 증권신고서(접수번호)가 KIND에 이름만 달리 두 번 올라온 경우(하나에어로 ↔ 하나에어로다이내믹스) → 하나로 합침
    merged = {}
    for row in offering:
        key = row.get("rcpNo")
        if not key:
            merged[id(row)] = row
            continue
        if key in merged:
            a, b = merged[key], row
            if sum(v is not None for v in b.values()) > sum(v is not None for v in a.values()):
                a, b = b, a
            for k, v in b.items():
                if a.get(k) is None and v is not None:
                    a[k] = v
            log(f"  - 공모 진행 중복 합침: {b['name']} → {a['name']} (접수번호 {key})")
            merged[key] = a
        else:
            merged[key] = row
    offering = list(merged.values())
    # 상장이 가까운 순: 상장 대기 → 청약 중 → 청약 대기 → 수요예측 중 → 신고서 제출, 같은 단계는 날짜 빠른 순
    order = {"상장 대기": 0, "청약 중": 1, "청약 대기": 2, "수요예측 중": 3, "신고서 제출": 4}
    offering.sort(key=lambda x: (order.get(x["stage"], 9),
                                 x["listDate"] or (x.get("sub") or [None])[0] or (x.get("demand") or [None])[0] or "9999"))

    # ---------- 예비심사
    review, approved, withdrawn, inv_rows = [], [], [], []
    # 이미 상장한 스팩 이름으로 그 뒤에 들어온 예비심사 = 스팩 자체 상장이 아니라 합병 심사(예: 키움히어로제1호스팩 2025-02 심사 철회)
    spac_ld = {}
    for x in spac_listed:
        k = str(x["name"]).replace(" ", "")
        if x.get("listed") and (k not in spac_ld or x["listed"] < spac_ld[k]):
            spac_ld[k] = x["listed"]
    if inv_df is not None and len(inv_df):
        for _, r in inv_df.iterrows():
            name = clean_name(r.get("name"))
            lt = str(r.get("listType") or "")
            if not name or "재상장" in lt:
                continue                    # 재상장은 제외(스팩 자체 상장은 spacIpo 로 표시해 포함)
            ap = d(r.get("applied"))
            rd = d(r.get("resultDate"))
            res = str(r.get("result") or "").strip()
            mk = str(r.get("market") or "")
            market = "코스피" if ("유가" in mk or "코스피" in mk) else "코넥스" if "코넥스" in mk else "코스닥" if mk else None
            row = {"name": name, "applied": iso(ap), "resultDate": iso(rd), "result": res or None,
                   "market": market, "listType": r.get("listType"), "sector": r.get("sector"),
                   "uw": r.get("uw"), "kindCode": r.get("kindCode"), "stage": stage_of(res),
                   "spac": "스팩" in lt and not spac_ipo(name), "spacIpo": spac_ipo(name)}
            sl = spac_ld.get(name.replace(" ", ""))
            if row["spacIpo"] and sl and row["applied"] and row["applied"] > sl:
                row.update({"spac": True, "spacIpo": False})
            inv_rows.append(row)
            if market == "코넥스":
                continue
            st = row["stage"]
            if st == "listed":
                continue                    # 상장 승인 = 상장까지 끝남 → 상장완료 탭
            if st == "approved":
                if is_listed(name, ap):
                    continue
                if any(f and ap and f >= ap for k in name_keys(name) for f in filed_names.get(k, [])):
                    continue            # 이미 증권신고서 제출 → 공모 진행 탭
                if rd:
                    row["daysSince"] = (today - rd).days
                    exp = add_months(rd, 6)
                    row["expire"] = iso(exp)
                    if exp < today - timedelta(days=30):
                        continue            # 승인 효력 만료 후 한 달 지남 → 목록에서 뺌
                approved.append(row)
            elif st == "withdrawn":
                withdrawn.append(row)
                if res.replace(" ", "") in ("공모철회", "상장철회", "승인효력기간만료"):
                    # 예비심사는 통과했지만 공모·상장 단계에서 철회했거나 승인 효력이 끝난 회사 → 심사승인 탭에도 표시
                    approved.append({**row, "after": True})
            elif st == "review":
                if is_listed(name, ap):
                    continue
                row["days"] = (today - ap).days if ap else None
                review.append(row)
    # 심사 기간 중앙값(최근 2년 승인건) → 심사중 종목 예상 결과 시점
    durs = [(d(x["resultDate"]) - d(x["applied"])).days for x in inv_rows
            if x["result"] == "심사 승인" and x["resultDate"] and x["applied"] and not x["spac"] and not x.get("spacIpo")
            and d(x["applied"]) >= today - timedelta(days=730)]
    med_review = int(median(durs)) if durs else None
    for x in review:
        if med_review and x["applied"]:
            x["expected"] = iso(d(x["applied"]) + timedelta(days=med_review))
    # DART 철회신고서로 확인한 공모 철회(KIND 예비심사 결과가 아직 '심사 승인'이어도)
    if withdrawn_fn:
        for x in list(approved):
            if x.get("after") or not x.get("resultDate"):
                continue
            try:
                wdt = withdrawn_fn(x["name"], d(x["resultDate"]))
            except Exception:
                wdt = None
            if wdt:
                approved.remove(x)
                wd_offer.append({"name": x["name"], "date": wdt, "row": {}})
    have = {norm(x["name"]) for x in withdrawn if x.get("result") and "공모" in x["result"]}
    for w in wd_offer:
        if norm(w["name"]) in have:
            continue                                # KIND 에도 이미 공모 철회로 올라옴
        base = next((x for x in inv_rows if norm(x["name"]) == norm(w["name"]) and x["result"] in ("심사 승인", "상장 승인")), {})
        r0 = w["row"]
        row = {"name": w["name"], "applied": base.get("applied"), "resultDate": w["date"], "result": "공모 철회",
               "market": base.get("market") or r0.get("market"), "listType": base.get("listType") or "신규상장",
               "sector": base.get("sector"), "uw": base.get("uw") or r0.get("uw"), "kindCode": base.get("kindCode"),
               "stage": "withdrawn", "spac": False, "src": "DART 철회신고서"}
        withdrawn.append(row)
        approved.append({**row, "after": True})
        have.add(norm(w["name"]))
    review.sort(key=lambda x: x["applied"] or "", reverse=True)
    approved.sort(key=lambda x: x["resultDate"] or "", reverse=True)
    approved.sort(key=lambda x: bool(x.get("after")))      # 대기 중인 회사가 위, 승인 후 철회는 아래
    withdrawn.sort(key=lambda x: x["resultDate"] or "", reverse=True)

    # ---------- 월별 추이
    months = {}
    def bump(dt, key):
        if dt and dt >= date(2015, 1, 1):
            k = f"{dt.year}-{dt.month:02d}"
            months.setdefault(k, {"applied": 0, "approved": 0, "withdrawn": 0, "listed": 0})[key] += 1
    for x in inv_rows:
        if x["market"] == "코넥스" or x["spac"] or x.get("spacIpo"):      # 월별 추이는 직상장(공모) 기준
            continue
        bump(d(x["applied"]), "applied")
        res = x["result"] or ""
        if res in ("심사 승인", "상장 승인"):
            bump(d(x["resultDate"]), "approved")
        elif res in ("심사 철회", "심사 미승인"):
            bump(d(x["resultDate"]), "withdrawn")
    for it in listed_items:
        if not no_ipo(it):                   # 공모 없이 들어온 이전상장·합병 등은 제외
            bump(date.fromisoformat(it["listed"]), "listed")
    cur = date(2015, 1, 1)
    monthly = []
    while cur <= today:
        k = f"{cur.year}-{cur.month:02d}"
        monthly.append({"m": k, **months.get(k, {"applied": 0, "approved": 0, "withdrawn": 0, "listed": 0})})
        cur = add_months(cur, 1)

    # ---------- 분기별 공모주 성과
    qs = {}
    for it in listed_items:
        if no_ipo(it):
            continue
        ld = date.fromisoformat(it["listed"])
        qs.setdefault(f"{ld.year} Q{(ld.month - 1) // 3 + 1}", []).append(it)
    quarterly = []
    for q in sorted(qs):
        g = qs[q]
        fr = [x["firstDayRet"] for x in g if x.get("firstDayRet") is not None]
        ic = [x["instComp"] for x in g if x.get("instComp")]
        bp = [x for x in g if x.get("bandPos")]
        top = [x for x in bp if "상단" in x["bandPos"] and "미달" not in x["bandPos"]]
        quarterly.append({
            "q": q, "n": len(g),
            "firstMed": round(median(fr), 1) if fr else None,
            "instCompMed": round(median(ic)) if ic else None,
            "topBand": round(len(top) / len(bp) * 100) if bp else None,
        })

    # ---------- 일정 캘린더 (지난달 1일 ~ 60일 뒤, 시작일은 실제 날짜 그대로)
    cal = []
    start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    end = today + timedelta(days=60)
    for x in offering:
        if x.get("spacIpo"):                         # 캘린더는 일반 공모주만(스팩 청약은 표에서 확인)
            continue
        for kind_, (a, b) in (("수요예측", x["demand"]), ("청약", x["sub"])):
            a, b = d(a), d(b)
            if a and b and b >= start and a <= end:
                cal.append({"date": iso(a), "end": iso(b), "type": kind_, "name": x["name"]})
        ld = d(x["listDate"])
        if ld and start <= ld <= end:
            cal.append({"date": iso(ld), "end": iso(ld), "type": "상장", "name": x["name"]})
    cal.sort(key=lambda e: (e["date"], e["type"]))

    reit = lambda x: bool(re.search(r"(?<![블플])리츠", str(x.get("name") or "")))   # 리츠는 모든 시트에서 제외
    review, approved, offering, withdrawn = ([x for x in L if not reit(x)] for L in (review, approved, offering, withdrawn))
    mk_by = {norm(x["name"]): x["market"] for x in inv_rows if x.get("spacIpo") and x.get("market")}
    uniq = {}
    for x in spac_listed:                            # 같은 스팩이 두 번 오면 하나만
        x["market"] = mk_by.get(norm(x["name"]))
        uniq.setdefault((norm(x["name"]), x["listed"]), x)
    spac_listed = sorted(uniq.values(), key=lambda x: x["listed"] or "", reverse=True)
    # 심사 통계 탭용: 2015년 이후 예비심사 전체 이력(코넥스·리츠 제외, 짧은 키)
    review_hist = []
    for x in inv_rows:
        if x["market"] == "코넥스" or reit(x) or not (x.get("applied") or x.get("resultDate")):
            continue
        if max(x.get("applied") or "", x.get("resultDate") or "") < "2015-01-01":
            continue
        review_hist.append({"n": x["name"], "a": x.get("applied"), "r": x.get("resultDate"), "res": x.get("result"),
                            "mk": x.get("market"), "lt": x.get("listType"), "uw": x.get("uw"), "sec": x.get("sector"),
                            "sp": "S" if x.get("spacIpo") else "M" if x.get("spac") else ""})
    return {
        "review": review, "approved": approved, "offering": offering, "withdrawn": withdrawn,
        "reviewHist": review_hist,
        "monthly": monthly, "quarterly": quarterly, "calendar": cal,
        "medianReviewDays": med_review, "offeringSkipped": skipped[:60], "spacListed": spac_listed,
    }
