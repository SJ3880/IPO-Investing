"""
기존 데이터 원문 대조(매일 새벽, 하루 100개씩 돌아가며)

  · data/ipos.json 의 상장 회사를 오래된 순으로 100개씩 골라
  · DART 증권신고서·주요정보를 '지금 코드'로 처음부터 다시 읽고
  · 저장된 상세(data/detail/<code>.json)와 핵심 숫자를 비교해
  · 다르면 새로 읽은 값으로 바꾸고(낮 업데이트가 이 값을 그대로 씀) data/debug/audit_log.json 에 기록
  · 어디까지 봤는지는 data/debug/audit_state.json (다 돌면 처음부터 다시)
"""
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U          # noqa: E402  (같은 파서·같은 규칙을 그대로 씀)
import dart as dartlib      # noqa: E402

PER_RUN = 100
TIME_LIMIT_MIN = 80
STATE = U.DATA / "debug" / "audit_state.json"
LOGF = U.DATA / "debug" / "audit_log.json"

# 신고서·주요정보에서 오는 값(이것만 새로 읽은 값으로 바꾼다. 시세·공시·요약 등은 그대로 둠)
DOC_KEYS = ("rcpNo", "rcpTitle", "lockup", "lockupTables", "track", "trackEvidence", "techGrades", "floatAtListing",
            "discountRate", "valuation", "fundDoc", "totalShares", "uwFeeRateDoc", "uwFeeAmtDoc", "uwFeeAmtFinal", "perfFeeRate",
            "shares", "amount", "uwFee", "uwFeeRate", "oldShareRatio", "underwriters", "uwMethod", "putback", "uwDetail")
CMP = {   # 비교해서 기록할 값: 이름 → 꺼내는 방법
    "신고서 번호": lambda d: d.get("rcpNo"),
    "상장예정주식수": lambda d: d.get("totalShares"),
    "공모주식수": lambda d: d.get("shares"),
    "기관경쟁률(투자설명서)": lambda d: (d.get("demandDoc") or {}).get("instComp"),
    "확약비율(투자설명서)": lambda d: (d.get("demandDoc") or {}).get("commit"),
    "공모금액": lambda d: d.get("amount"),
    "상장일 유통가능(%)": lambda d: d.get("floatAtListing"),
    "구주매출(%)": lambda d: d.get("oldShareRatio"),
    "인수수수료": lambda d: d.get("uwFee"),
    "인수수수료율(신고서)": lambda d: d.get("uwFeeRateDoc"),
    "인수수수료(인수대가 표 합계)": lambda d: d.get("uwFeeAmtDoc"),
    "인수대가 표 확정 공모가 기준": lambda d: d.get("uwFeeAmtFinal"),
    "성과수수료": lambda d: d.get("perfFeeRate"),
    "평가방법": lambda d: (d.get("valuation") or {}).get("method"),
    "적용 배수": lambda d: (d.get("valuation") or {}).get("appliedMult"),
    "주당 평가가액": lambda d: (d.get("valuation") or {}).get("fairValue"),
    "할인율 범위": lambda d: (d.get("valuation") or {}).get("discountRange"),
    "비교회사": lambda d: [p.get("name") for p in ((d.get("valuation") or {}).get("peers") or [])],
    "기술평가 등급": lambda d: ((d.get("techGrades") or {}).get("grades") if isinstance(d.get("techGrades"), dict) else None),
    "상장트랙": lambda d: d.get("track"),
}



TG_FIX = "2026-12-31"      # 기술평가 근거 문장 잘림 수정(dart._ext_back) 날짜
_KEY_RE = re.compile(r"(crtfc_key|api_key|key|token)=[^&\s'\")]+", re.I)


def _redact(e):
    """오류 문장에 들어간 API 키(crtfc_key=...)를 가림 — audit_log.json 은 공개 저장소에 올라가므로."""
    return _KEY_RE.sub(r"\1=***", str(e))

def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= max(1e-6, abs(b) * 0.005)
    return a == b


def _mark(p, det):
    try:
        det["auditAt"] = date.today().isoformat()
        p.write_text(json.dumps(det, ensure_ascii=False, separators=(",", ":")), "utf-8")
    except Exception:
        pass


def main():
    if not U.DART_KEY:
        print("DART_API_KEY 가 없어 원문 대조를 건너뜁니다.")
        return
    dt = dartlib.Dart(U.DART_KEY, U.log)
    items = json.loads((U.DATA / "ipos.json").read_text("utf-8"))["items"]
    items = sorted((x for x in items if not x.get("spac") and not U.is_reit(x.get("name"))),
                   key=lambda x: (x["listed"], x["code"]))
    try:
        st = json.loads(STATE.read_text("utf-8"))
    except Exception:
        st = {"cursor": 0, "rounds": 0}
    # 순번(cursor) 대신 '마지막 원문 대조일(auditAt)'이 가장 오래된(없으면 맨 앞) 회사부터 고름
    # → 상장폐지 회사 추가 등으로 목록 순서가 바뀌어도 빠지거나 두 번 보는 회사가 없음
    def _audit_at(x):
        try:
            return json.loads((U.DETAIL / f"{x['code']}.json").read_text("utf-8")).get("auditAt") or ""
        except Exception:
            return ""
    aat = {x["code"]: _audit_at(x) for x in items}
    # 기술평가 근거 문장이 잘려 보이는 회사('으로부터 A, A…'·'래와 같이…'·'회사위험 가. …', 등급 2개인데 기관 1개)는
    # 기술평가 파서를 고친 날(TG_FIX) 전에 대조한 것이면 차례를 기다리지 않고 먼저 다시 읽음
    def _tg_bad(x):
        tg = x.get("techGrades")
        if not isinstance(tg, dict) or not tg.get("grades"):
            return False
        ev = str(tg.get("ev") or "")
        return bool(re.match(r"^(?:으\s*로\s*부터|로\s*부터|래와\s|술성장|(?:사업|회사|기타)\s*위험)", ev)
                    or (len(tg["grades"]) >= 2 and len(tg.get("agencies") or []) == 1))
    pri = {x["code"]: 0 if (_tg_bad(x) and aat[x["code"]] < TG_FIX) else 1 for x in items}
    order = sorted(range(len(items)), key=lambda i: (pri[items[i]["code"]], aat[items[i]["code"]], i))
    batch = [items[i] for i in order[:PER_RUN]]
    if batch and all(aat[x["code"]] for x in batch) and not any(not v for v in aat.values()):
        if min(aat.values()) >= st.get("roundStart", ""):
            st["rounds"] = st.get("rounds", 0) + 1
            st["roundStart"] = date.today().isoformat()
    st["cursor"] = sum(1 for v in aat.values() if v)          # 한 번 이상 대조한 회사 수(진행률 표시용)
    try:
        old_log = json.loads(LOGF.read_text("utf-8"))
    except Exception:
        old_log = []
    runlog = {"at": datetime.now(U.KST).strftime("%Y-%m-%d %H:%M"), "from": st["cursor"],
              "range": [batch[0]["listed"], batch[-1]["listed"]] if batch else None, "checked": [], "changed": [], "errors": []}
    # 고유번호 목록을 먼저 받아 봄: 실패하면(DART 호출 한도·장애) 아무 회사도 '확인함'으로 표시하지 않고 끝냄
    # (2026-12-02 밤: 목록을 못 받아 100개 전부 'File is not a zip file' 인데도 확인한 날이 찍혀 한 바퀴 동안 건너뛰어질 뻔함)
    try:
        dt.corp_code("000000")
    except Exception as e:
        runlog["errors"].append({"name": "(전체)", "err": f"DART 연결 실패로 오늘 대조 건너뜀: {_redact(e)[:150]}"})
        LOGF.write_text(json.dumps(([runlog] + old_log)[:30], ensure_ascii=False, indent=1, default=str), "utf-8")
        U.log(f"[원문 대조] DART 연결 실패 → 오늘은 건너뜀(확인 표시 안 함): {_redact(e)}")
        return
    t0 = time.time()
    done = 0
    ok_any = False              # 한 회사라도 원문을 제대로 읽었는지
    failed = []                 # 예외로 끝난 회사(마지막에 '확인한 날' 표시 여부 결정)
    streak = 0                  # 연속 예외 수
    for it in batch:
        if (time.time() - t0) / 60 > TIME_LIMIT_MIN:
            U.log("[원문 대조] 시간 제한 → 나머지는 다음에")
            break
        code, name = it["code"], it["name"]
        p = U.DETAIL / f"{code}.json"
        try:
            det = json.loads(p.read_text("utf-8")) if p.exists() else {}
        except Exception:
            det = {}
        fresh = {}
        dartlib.LAST_TECH_SNIPS = []
        try:
            U.dart_detail(dt, code, name, date.fromisoformat(it["listed"]), fresh, 0, heavy=True, light=False,
                          tech=U.has_tech_eval(it.get("track")))
        except Exception as e:
            runlog["errors"].append({"name": name, "err": _redact(e)[:200]})
            done += 1
            failed.append((p, det))
            streak += 1
            if streak >= 10 and not ok_any:
                U.log("[원문 대조] 처음부터 10곳 연속 오류 → DART 쪽 문제로 보고 중단(확인 표시 안 함)")
                break
            continue
        streak = 0
        done += 1
        runlog["checked"].append(name)
        if fresh.get("dartStatus") != "ok":
            if fresh.get("dartStatus"):
                runlog["errors"].append({"name": name, "err": fresh.get("dartStatus")})
            _mark(p, det)
            continue
        od = dartlib.doc_old_ratio(fresh.get("fundDoc"), it.get("offerAmount"))   # 낮 업데이트와 같은 기준(원문 조달 내역 우선)
        if od is not None:
            fresh["oldShareRatio"] = od
        # 상장예정주식수: 공모주식수와 안 맞는 값(공모주식수를 잘못 읽음·보호예수 합계 등)은 버리고,
        # 기존 값이 상장 당시 주식수(지금 주식수 ÷ 병합·분할 비율)와 맞는데 새 값이 크게 다르면 기존 값 유지(아이디피)
        ts_new = U.sane_total(fresh.get("totalShares"), fresh.get("shares") or det.get("shares"))
        so = det.get("sharesOut")
        so_then = so * (det.get("sharesAdj") or 1.0) if so else None
        ts_old = det.get("totalShares")
        if ts_new and ts_old and so_then and abs(ts_old / so_then - 1) <= 0.03 and abs(ts_new / so_then - 1) > 0.10:
            ts_new = None
        fresh["totalShares"] = ts_new
        ok_any = True
        if U.has_tech_eval(it.get("track")) and not fresh.get("techGrades") and not det.get("techGrades"):
            # 기술평가 특례인데 등급을 못 읽음 → 원문 문장을 남겨 파서를 고칠 수 있게(낮 업데이트는 techVer=10 이면 다시 안 봄)
            runlog.setdefault("techMiss", []).append({"name": name, "listed": it["listed"], "rcpNo": fresh.get("rcpNo"),
                                                      "snips": dartlib.LAST_TECH_SNIPS[:5]})
        diffs = []
        for label, get in CMP.items():
            a, b = get(det), get(fresh)
            if b in (None, [], "") and a not in (None, [], ""):
                continue                 # 이번에 못 읽은 값으로 기존 값을 지우지는 않음
            if not same(a, b):
                diffs.append({"what": label, "old": a, "new": b})
        if diffs:
            for k in DOC_KEYS:
                if fresh.get(k) not in (None, [], ""):
                    det[k] = fresh[k]
            if fresh.get("uwFeeAmtDoc"):          # 금액과 '확정 공모가 기준' 표시는 항상 같이(새 금액이 희망가 기준이면 표시도 지움)
                det["uwFeeAmtFinal"] = fresh.get("uwFeeAmtFinal")
            for k in ("parseVer", "valVer", "techVer", "estkVer", "dartDone", "dartStatus"):
                if k in fresh:
                    det[k] = fresh[k]
            runlog["changed"].append({"name": name, "code": code, "listed": it["listed"], "diffs": diffs})
        # 기술평가: 등급은 같은데 평가기관·근거 문장만 더 낫게 읽힌 경우(표 칸에서 끊긴 '농 | 업기술실용화재단' 등)
        # → 기관 수가 줄지 않을 때만 새 값으로 바꿈(새로 읽은 게 더 나쁘면 기존 값 유지)
        tg_n, tg_o = fresh.get("techGrades"), det.get("techGrades")
        if (not diffs and isinstance(tg_n, dict) and isinstance(tg_o, dict) and tg_n.get("grades") == tg_o.get("grades")
                and tg_n != tg_o and len(tg_n.get("agencies") or []) >= len(tg_o.get("agencies") or [])):
            if (tg_n.get("agencies") or []) != (tg_o.get("agencies") or []):
                runlog["changed"].append({"name": name, "code": code, "listed": it["listed"],
                                          "diffs": [{"what": "기술평가 기관", "old": tg_o.get("agencies"), "new": tg_n.get("agencies")}]})
            det["techGrades"] = tg_n
        if fresh.get("demandDoc"):                # 수요예측 결과(경쟁률 계산 방식 compSrc 포함)는 값이 같아도 새로 읽은 것으로 갱신
            det["demandDoc"] = fresh["demandDoc"]
        det["auditAt"] = date.today().isoformat()
        p.write_text(json.dumps(det, ensure_ascii=False, separators=(",", ":")), "utf-8")
        time.sleep(0.2)
    if ok_any:                  # 다른 회사는 잘 읽혔으면 회사 문제 → '확인한 날'을 남겨 다음 밤에 같은 회사만 붙잡지 않게
        for p, det in failed:
            _mark(p, det)
    st["cursor"] = sum(1 for x in items if aat[x["code"]] or x["name"] in runlog["checked"])
    st["total"] = len(items)
    st["last"] = runlog["at"]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), "utf-8")
    LOGF.write_text(json.dumps(([runlog] + old_log)[:30], ensure_ascii=False, indent=1, default=str), "utf-8")
    U.log(f"[원문 대조] {done}개 확인({st['cursor']}/{len(items)}) · 바뀐 회사 {len(runlog['changed'])}개 · 오류 {len(runlog['errors'])}개")


if __name__ == "__main__":
    main()
