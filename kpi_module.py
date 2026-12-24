from datetime import date
from typing import Any, Dict, List, Optional, Set, Tuple
import base64
import io
import pandas as pd
import streamlit as st

from db import fetch_table, update_record, upsert_record, write_audit_log
from payroll_engine import build_employee_period_summary
from rules_engine import parse_date_safe, round_half_up_2

KPI_SELF_TABS: List[str] = [
    "استقبال",
    "استقبال وسحب عينات",
    "كول سنتر",
    "كيميائيين",
    "سينيور",
    "مدير مباشر",
    "خدمات",
    "سائق",
]

KPI_CONFIG_TABS: List[str] = KPI_SELF_TABS + ["مدير عام"]

DEFAULT_SELF_QUESTIONS_BY_TAB: Dict[str, List[Dict[str, Any]]] = {
    "استقبال": [
        {"question": "الالتزام بالمواعيد والحضور المنتظم", "points": 25.0},
        {"question": "حسن استقبال المراجعين وسرعة تسجيل البيانات", "points": 25.0},
        {"question": "دقة توجيه المرضى وشرح التعليمات بوضوح", "points": 25.0},
        {"question": "الالتزام بالتعليمات الإدارية والتعاون مع الفريق", "points": 25.0},
    ],
    "استقبال وسحب عينات": [
        {"question": "دقة تسجيل العينات وسلامة إجراءات السحب", "points": 30.0},
        {"question": "الالتزام بقواعد السلامة والوقاية المهنية", "points": 25.0},
        {"question": "سرعة الأداء والدقة وقت ضغط العمل", "points": 25.0},
        {"question": "الالتزام بالمواعيد والانضباط الإداري", "points": 20.0},
    ],
    "كول سنتر": [
        {"question": "سرعة الرد واللباقة في التواصل مع العملاء", "points": 30.0},
        {"question": "دقة تسجيل الطلبات والحجوزات ومتابعتها", "points": 25.0},
        {"question": "الالتزام بالمواعيد ونسب الإنجاز اليومية", "points": 25.0},
        {"question": "الالتزام بالسياسات والتعاون مع الزملاء", "points": 20.0},
    ],
    "كيميائيين": [
        {"question": "دقة إجراء التحاليل ومراجعة النتائج الفنية", "points": 30.0},
        {"question": "الالتزام بمعايير الجودة ومراقبة التشغيل (QC)", "points": 25.0},
        {"question": "الالتزام بالمواعيد والانضباط داخل المعمل", "points": 25.0},
        {"question": "التعاون وحل المشكلات والالتزام باللوائح", "points": 20.0},
    ],
    "سينيور": [
        {"question": "ضبط جودة العمل ومراجعة الأداء الفني للفريق", "points": 30.0},
        {"question": "متابعة الانضباط اليومي وتوجيه الموظفين", "points": 25.0},
        {"question": "دقة رفع التقارير والالتزام بالمواعيد", "points": 25.0},
        {"question": "القيادة والمرونة في إدارة ضغط العمل", "points": 20.0},
    ],
    "مدير مباشر": [
        {"question": "تحقيق أهداف الفرع وجودة الخدمات المقدمة", "points": 30.0},
        {"question": "إدارة فريق العمل وتوزيع المهام بكفاءة", "points": 25.0},
        {"question": "متابعة الحضور والانصراف وسير العمل اليومي", "points": 25.0},
        {"question": "تطبيق اللوائح واتخاذ القرارات بفاعلية", "points": 20.0},
    ],
    "خدمات": [
        {"question": "الالتزام بالمواعيد والانضباط اليومي", "points": 30.0},
        {"question": "النظافة والترتيب والحفاظ على مرافق المعمل", "points": 30.0},
        {"question": "سرعة الاستجابة لطلبات التشغيل والخدمات اليومية", "points": 20.0},
        {"question": "الالتزام بالتعليمات والسلامة والتعاون مع الفريق", "points": 20.0},
    ],
    "سائق": [
        {"question": "الالتزام بالمواعيد والانضباط في مواعيد التحرك والعودة", "points": 30.0},
        {"question": "القيادة الآمنة والالتزام بقواعد المرور والسلامة", "points": 30.0},
        {"question": "الحفاظ على نظافة وسلامة المركبة ومتابعة صيانتها", "points": 20.0},
        {"question": "دقة تسليم واستلام العينات والمستلزمات والالتزام بالتعليمات", "points": 20.0},
    ],
}

DEFAULT_PEER_QUESTIONS_BY_TARGET: Dict[str, List[Dict[str, Any]]] = {
    "senior": [
        {"question": "وضوح التوجيه والمتابعة اليومية من السينيور", "points": 40.0},
        {"question": "سرعة الدعم والمساعدة عند الحاجة في العمل", "points": 30.0},
        {"question": "العدالة والاحترام في التعامل مع الفريق", "points": 30.0},
    ],
    "manager": [
        {"question": "وضوح التعليمات والأهداف من المدير المباشر", "points": 40.0},
        {"question": "السرعة والفاعلية في حل المشكلات وتيسير العمل", "points": 30.0},
        {"question": "العدالة والمهنية في إدارة الفريق وتقييم الأداء", "points": 30.0},
    ],
    "gm": [
        {"question": "وضوح الرؤية والتوجيهات الإدارية للمدير العام", "points": 40.0},
        {"question": "دعم بيئة العمل وتوفير الإمكانات اللازمة", "points": 30.0},
        {"question": "الشفافية والحزم في تطبيق السياسات واللوائح", "points": 30.0},
    ],
}


def apply_full_rtl_styles() -> None:
    """فرض الاتجاه من اليمين إلى اليسار وتوسيط ووضوح الخط العريض في كافة عناصر الواجهة والحقول."""
    rtl_css = (
        "<style>"
        ".stApp, .main, [data-testid='stAppViewContainer'], [data-testid='stHeader'], "
        "[data-testid='stMarkdownContainer'], [data-testid='stCaptionContainer'], "
        "[data-testid='stText'], [data-testid='stMetric'], [data-testid='stMetricLabel'], "
        "[data-testid='stMetricValue'], .stMarkdown, .stCaption, .stText, p, span, div, label, h1, h2, h3, h4, h5, h6 {"
        "direction: rtl !important; text-align: right !important;"
        "}"
        "[data-testid='stTabs'] [role='tablist'] {"
        "direction: rtl !important; justify-content: flex-start !important; flex-wrap: wrap !important;"
        "}"
        "[data-testid='stDataFrame'], [data-testid='stTable'] {"
        "direction: rtl !important;"
        "}"
        "/* توسيط وتوضيح خط كافة حقول الإدخال والوقت والأرقام والاختيارات والعناصر المعطلة */"
        "input, textarea, select, "
        "[data-testid='stTextInput'] input, "
        "[data-testid='stNumberInput'] input, "
        "[data-testid='stDateInput'] input, "
        "[data-testid='stTimeInput'] input, "
        "[data-testid='stTextArea'] textarea {"
        "text-align: center !important; "
        "font-weight: 800 !important; "
        "font-size: 14.5px !important; "
        "color: #0f172a !important; "
        "-webkit-text-fill-color: #0f172a !important; "
        "}"
        "input:disabled, textarea:disabled, "
        "[data-testid='stTextInput'] input:disabled, "
        "[data-testid='stNumberInput'] input:disabled, "
        "[data-testid='stDateInput'] input:disabled, "
        "[data-testid='stTimeInput'] input:disabled {"
        "text-align: center !important; "
        "font-weight: 800 !important; "
        "font-size: 14.5px !important; "
        "color: #0f4c5c !important; "
        "-webkit-text-fill-color: #0f4c5c !important; "
        "opacity: 1 !important; "
        "}"
        "input::placeholder, textarea::placeholder {"
        "text-align: center !important; "
        "font-weight: 700 !important; "
        "color: #64748b !important; "
        "-webkit-text-fill-color: #64748b !important; "
        "opacity: 1 !important; "
        "}"
        "[data-baseweb='select'] > div, "
        "[data-baseweb='select'] [class*='valueContainer'], "
        "[data-baseweb='select'] [class*='singleValue'], "
        "[data-baseweb='select'] span {"
        "text-align: center !important; "
        "justify-content: center !important; "
        "font-weight: 800 !important; "
        "color: #0f172a !important; "
        "}"
        "[data-testid='stIconMaterial'], span[data-testid='stIconMaterial'] {"
        "font-family: 'Material Symbols Rounded', 'Material Icons', sans-serif !important; "
        "direction: ltr !important; "
        "}"
        "</style>"
    )
    st.markdown(rtl_css, unsafe_allow_html=True)

def build_report_excel_bytes(
    table_rows: List[Dict[str, Any]],
    summary_rows: Optional[List[Tuple[str, str]]] = None,
) -> bytes:
    """توليد ملف Excel منسق لجدول التقييم وملخص الفترة."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        if table_rows:
            pd.DataFrame(table_rows).to_excel(writer, index=False, sheet_name="KPI_Report")
        if summary_rows:
            sum_df = pd.DataFrame([{"البند": k, "القيمة": v} for k, v in summary_rows])
            sum_df.to_excel(writer, index=False, sheet_name="Period_Summary")
    return buf.getvalue()


def get_emp_identifiers(emp: Dict[str, Any]) -> Set[str]:
    ids: Set[str] = set()
    if emp.get("id"):
        ids.add(str(emp["id"]))
    if emp.get("team_user_id"):
        ids.add(str(emp["team_user_id"]))
    return ids


def map_job_title_to_self_tab(emp: Dict[str, Any]) -> str:
    jt = str(emp.get("job_title") or "").strip().lower()
    role = str(emp.get("role") or "").strip().lower()

    if "مدير مباشر" in jt or role == "manager":
        return "مدير مباشر"
    if "senior" in jt or "سينيور" in jt or role == "senior":
        return "سينيور"
    if "كيميائي" in jt or "كيميائ" in jt:
        return "كيميائيين"
    if "خدمة عملاء" in jt or "كول" in jt:
        return "كول سنتر"
    if "سحب" in jt:
        return "استقبال وسحب عينات"
    if "خدمات" in jt:
        return "خدمات"
    if "سائق" in jt:
        return "سائق"
    if "استقبال" in jt:
        return "استقبال"
    return "استقبال"


def normalize_questions_list(raw_list: Any, fallback_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(raw_list, list):
        return [dict(x) for x in fallback_list]
    cleaned: List[Dict[str, Any]] = []
    for item in raw_list:
        if isinstance(item, dict):
            q_str = str(item.get("question") or item.get("text") or "").strip()
            try:
                pts = float(item.get("points") if item.get("points") is not None else 10.0)
            except (ValueError, TypeError):
                pts = 10.0
            if q_str:
                cleaned.append({"question": q_str, "points": max(0.5, round_half_up_2(pts))})
        elif isinstance(item, str) and item.strip():
            cleaned.append({"question": item.strip(), "points": 10.0})
    return cleaned if cleaned else [dict(x) for x in fallback_list]


def compute_score_percentage(earned_total: float, max_possible: float) -> float:
    max_p = float(max_possible or 0.0)
    if max_p <= 0.0:
        return 0.0
    return round_half_up_2((float(earned_total or 0.0) / max_p) * 100.0)


def build_peer_matrix_table(
    question_items: List[Dict[str, Any]],
    raters_scores: Dict[str, Dict[str, float]],
) -> Dict[str, Any]:
    q_names = [str(x.get("question") or "") for x in question_items if str(x.get("question") or "").strip()]
    q_pts_map: Dict[str, float] = {
        str(x.get("question") or "").strip(): round_half_up_2(float(x.get("points") or 0.0))
        for x in question_items
        if str(x.get("question") or "").strip()
    }
    rater_names = list(raters_scores.keys())

    for rn in rater_names:
        for k_s in (raters_scores[rn] or {}).keys():
            if str(k_s) not in q_names:
                q_names.append(str(k_s))

    matrix_rows: List[Dict[str, Any]] = []
    rater_totals: Dict[str, float] = {rn: 0.0 for rn in rater_names}
    max_total = 0.0
    avg_total = 0.0

    for qn in q_names:
        item_max = round_half_up_2(float(q_pts_map.get(qn) or 0.0))
        max_total = round_half_up_2(max_total + item_max)
        row_d: Dict[str, Any] = {"البند": qn, "درجة البند": item_max}
        vals_this_row: List[float] = []
        for rn in rater_names:
            val_r = round_half_up_2(float((raters_scores[rn] or {}).get(qn) or 0.0))
            row_d[rn] = val_r
            vals_this_row.append(val_r)
            rater_totals[rn] = round_half_up_2(rater_totals[rn] + val_r)
        row_avg = round_half_up_2(sum(vals_this_row) / len(vals_this_row)) if vals_this_row else 0.0
        row_d["متوسط الدرجة"] = row_avg
        avg_total = round_half_up_2(avg_total + row_avg)
        matrix_rows.append(row_d)

    grand_total = round_half_up_2(sum(rater_totals.values()))
    avg_pct = compute_score_percentage(avg_total, max_total)
    if rater_names:
        tot_row: Dict[str, Any] = {"البند": "الإجمالي", "درجة البند": max_total}
        for rn in rater_names:
            tot_row[rn] = rater_totals[rn]
        tot_row["متوسط الدرجة"] = avg_total
        matrix_rows.append(tot_row)

    return {
        "rows": matrix_rows,
        "rater_totals": rater_totals,
        "grand_total": grand_total,
        "max_total": max_total,
        "avg_total": avg_total,
        "avg_pct": avg_pct,
    }


def build_full_employee_kpi_report_data(
    emp: Dict[str, Any],
    start_date: date,
    end_date: date,
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    overtime_requires_approval: bool = True,
) -> Dict[str, Any]:
    emp_ids = get_emp_identifiers(emp)
    emp_id_primary = str(emp.get("id") or "")

    casual_days = 0.0
    regular_days = 0.0
    other_leave_days = 0.0
    leave_details: List[Dict[str, Any]] = []
    leaves_by_month: Dict[str, float] = {}

    for lr in leave_requests:
        req_e = str(lr.get("employee_id") or "")
        req_u = str(lr.get("employee_user_id") or "")
        if req_e not in emp_ids and (not req_u or req_u not in emp_ids):
            continue
        if str(lr.get("status") or "").strip().lower() != "approved":
            continue
        s_dt = parse_date_safe(lr.get("start_date"))
        e_dt = parse_date_safe(lr.get("end_date")) or s_dt
        if not s_dt or not (start_date <= s_dt <= end_date):
            continue

        d_val = float(lr.get("days") or 0)
        t_name = str(lr.get("type_name") or lr.get("type_code") or "إجازة").strip()
        t_code = str(lr.get("type_code") or "").strip().lower()
        bf = str(lr.get("balance_field") or "").strip().lower()

        if "عارض" in t_name or t_code == "casual" or bf == "casual":
            casual_days = round_half_up_2(casual_days + d_val)
        elif "اعتياد" in t_name or "سنو" in t_name or t_code in ("regular", "annual") or bf == "annual":
            regular_days = round_half_up_2(regular_days + d_val)
        else:
            other_leave_days = round_half_up_2(other_leave_days + d_val)

        ym_k = s_dt.strftime("%Y-%m")
        leaves_by_month[ym_k] = round_half_up_2(leaves_by_month.get(ym_k, 0.0) + d_val)
        leave_details.append({
            "نوع الإجازة": t_name,
            "الشهر": ym_k,
            "من": s_dt.isoformat(),
            "إلى": (e_dt or s_dt).isoformat(),
            "الأيام": d_val,
            "السبب": lr.get("reason") or "—",
        })

    rewards_list: List[Dict[str, Any]] = []
    penalties_list: List[Dict[str, Any]] = []
    rewards_by_month: Dict[str, int] = {}
    penalties_by_month: Dict[str, int] = {}

    for pr in penalties_rewards:
        if str(pr.get("employee_id") or "") not in emp_ids:
            continue
        if str(pr.get("status") or "").strip().lower() != "approved":
            continue
        i_dt = parse_date_safe(pr.get("issue_date"))
        if not i_dt or not (start_date <= i_dt <= end_date):
            continue
        ym_p = str(pr.get("payroll_month") or i_dt.strftime("%Y-%m"))[:7]
        etype = str(pr.get("entry_type") or "").strip().lower()
        amt_p = round_half_up_2(float(pr.get("calculated_amount") or 0))
        if etype == "reward":
            rewards_by_month[ym_p] = rewards_by_month.get(ym_p, 0) + 1
            rewards_list.append({
                "الشهر": ym_p,
                "التاريخ": i_dt.isoformat(),
                "القيمة (ج)": amt_p,
                "السبب": pr.get("reason") or pr.get("title") or "—",
            })
        elif etype == "penalty":
            penalties_by_month[ym_p] = penalties_by_month.get(ym_p, 0) + 1
            penalties_list.append({
                "الشهر": ym_p,
                "التاريخ": i_dt.isoformat(),
                "القيمة (ج)": amt_p,
                "السبب": pr.get("reason") or pr.get("title") or "—",
            })

    advances_list: List[Dict[str, Any]] = []
    advances_by_month: Dict[str, float] = {}
    advances_total_amt = 0.0

    for adv in advances:
        if str(adv.get("employee_id") or "") != emp_id_primary and str(adv.get("employee_id") or "") not in emp_ids:
            continue
        if str(adv.get("status") or "").strip().lower() in ("rejected", "cancelled"):
            continue
        r_dt = parse_date_safe(adv.get("request_date"))
        if not r_dt or not (start_date <= r_dt <= end_date):
            continue
        amt_a = round_half_up_2(float(adv.get("total_amount") or 0))
        ym_a = str(adv.get("start_payroll_month") or r_dt.strftime("%Y-%m"))[:7]
        advances_by_month[ym_a] = round_half_up_2(advances_by_month.get(ym_a, 0.0) + amt_a)
        advances_total_amt = round_half_up_2(advances_total_amt + amt_a)
        advances_list.append({
            "الشهر": ym_a,
            "التاريخ": r_dt.isoformat(),
            "الإجمالي (ج)": amt_a,
            "المتبقي (ج)": round_half_up_2(float(adv.get("remaining_amount") or 0)),
            "السبب": adv.get("reason") or "—",
        })

    ot_list: List[Dict[str, Any]] = []
    late_list: List[Dict[str, Any]] = []
    ot_days_by_month: Dict[str, Set[str]] = {}
    ot_mins_by_month: Dict[str, int] = {}
    late_cnt_by_month: Dict[str, int] = {}
    all_ot_days: Set[str] = set()
    total_ot_mins = 0
    total_late_cnt = 0

    for att in attendance_logs:
        if str(att.get("employee_id") or "") not in emp_ids:
            continue
        w_dt = parse_date_safe(att.get("work_date"))
        if not w_dt or not (start_date <= w_dt <= end_date):
            continue
        ym_w = w_dt.strftime("%Y-%m")

        ot_m = int(att.get("overtime_minutes") or 0)
        ot_st_k = str(att.get("overtime_status") or "").strip().lower()
        ot_ok_k = (ot_st_k == "approved") if overtime_requires_approval else (ot_st_k != "rejected")
        if ot_m > 0 and ot_ok_k:
            all_ot_days.add(w_dt.isoformat())
            total_ot_mins += ot_m
            ot_mins_by_month[ym_w] = ot_mins_by_month.get(ym_w, 0) + ot_m
            ot_days_by_month.setdefault(ym_w, set()).add(w_dt.isoformat())
            ot_list.append({
                "الشهر": ym_w,
                "التاريخ": w_dt.isoformat(),
                "الوقت الإضافي (دقيقة)": ot_m,
            })

        lm = int(att.get("late_minutes") or 0)
        if lm > 0:
            total_late_cnt += 1
            late_cnt_by_month[ym_w] = late_cnt_by_month.get(ym_w, 0) + 1
            late_list.append({
                "الشهر": ym_w,
                "التاريخ": w_dt.isoformat(),
                "تأخير (دقيقة)": lm,
            })

    months_sorted = sorted(
        set(leaves_by_month.keys())
        | set(rewards_by_month.keys())
        | set(penalties_by_month.keys())
        | set(advances_by_month.keys())
        | set(ot_days_by_month.keys())
        | set(late_cnt_by_month.keys())
    )

    monthly_summary_rows = [
        {
            "الشهر": ym_i,
            "الإجازات (يوم)": leaves_by_month.get(ym_i, 0.0),
            "المكافآت (عدد)": rewards_by_month.get(ym_i, 0),
            "الجزاءات (عدد)": penalties_by_month.get(ym_i, 0),
            "السلف (ج)": advances_by_month.get(ym_i, 0.0),
            "الإضافي (أيام / دقيقة)": f"{len(ot_days_by_month.get(ym_i, set()))} يوم / {ot_mins_by_month.get(ym_i, 0)} د",
            "التأخيرات (مرات)": late_cnt_by_month.get(ym_i, 0),
        }
        for ym_i in months_sorted
    ]

    return {
        "casual_days": casual_days,
        "regular_days": regular_days,
        "other_leave_days": other_leave_days,
        "total_leave_days": round_half_up_2(casual_days + regular_days + other_leave_days),
        "leave_details": leave_details,
        "rewards_list": rewards_list,
        "rewards_count": len(rewards_list),
        "penalties_list": penalties_list,
        "penalties_count": len(penalties_list),
        "advances_list": advances_list,
        "advances_total_amt": advances_total_amt,
        "ot_list": ot_list,
        "total_ot_days": len(all_ot_days),
        "total_ot_mins": total_ot_mins,
        "late_list": late_list,
        "total_late_cnt": total_late_cnt,
        "monthly_summary_rows": monthly_summary_rows,
    }


_ORG_SETTINGS_EXT_FILE = "/tmp/osama_lab_org_settings_ext.json"


def _read_org_ext_file() -> Dict[str, Any]:
    try:
        import json as _json_org
        if os.path.exists(_ORG_SETTINGS_EXT_FILE):
            with open(_ORG_SETTINGS_EXT_FILE, "r", encoding="utf-8") as f:
                data = _json_org.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _write_org_ext_file(patch: Dict[str, Any]) -> None:
    try:
        import json as _json_org
        merged = _read_org_ext_file()
        merged.update(patch)
        with open(_ORG_SETTINGS_EXT_FILE, "w", encoding="utf-8") as f:
            _json_org.dump(merged, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_effective_org_state(org_settings: Dict[str, Any]) -> Dict[str, Any]:
    base = dict(org_settings or {})
    ext_saved = _read_org_ext_file()
    if ext_saved:
        for k, v in ext_saved.items():
            if k not in base or base[k] is None:
                base[k] = v
            elif k in ("overtime_requires_approval", "payslip_visible_months", "fixed_allowance_types", "kpi_cycle_type", "kpi_start_date", "kpi_end_date", "kpi_evaluation_active", "kpi_self_questions", "kpi_peer_questions_v2"):
                base[k] = v
    if "overtime_requires_approval" in st.session_state and st.session_state["overtime_requires_approval"] is not None:
        base["overtime_requires_approval"] = bool(st.session_state["overtime_requires_approval"])
    live_patch = st.session_state.get("live_org_patch")
    if isinstance(live_patch, dict):
        base.update(live_patch)
    return base


def save_org_settings_patch(patch: Dict[str, Any]) -> None:
    cur_live = dict(st.session_state.get("live_org_patch") or {})
    cur_live.update(patch)
    st.session_state["live_org_patch"] = cur_live
    if "overtime_requires_approval" in patch:
        st.session_state["overtime_requires_approval"] = bool(patch["overtime_requires_approval"])
    _write_org_ext_file(patch)
    if "overtime_requires_approval" in patch:
        try:
            write_audit_log(
                "org_settings",
                "save_ot_approval_mode",
                "إعدادات",
                "1" if bool(patch["overtime_requires_approval"]) else "0",
            )
        except Exception:
            pass
    if "payslip_visible_months" in patch:
        try:
            import json as _json_pm_save
            _pm_val = patch.get("payslip_visible_months")
            if isinstance(_pm_val, list):
                write_audit_log(
                    "org_settings",
                    "save_payslip_visible_months_json",
                    "إعدادات",
                    _json_pm_save.dumps(_pm_val, ensure_ascii=False),
                )
        except Exception:
            pass
    try:
        existing_rows = fetch_table("org_settings", limit=5)
        if existing_rows and existing_rows[0].get("id") is not None:
            rec_id = existing_rows[0]["id"]
            update_record("org_settings", rec_id, patch)
        else:
            upsert_record("org_settings", {"id": "main", **patch}, on_conflict="id")
    except Exception:
        pass


def get_all_self_questions(org_settings: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    eff_org = get_effective_org_state(org_settings)
    saved = eff_org.get("kpi_self_questions")
    out: Dict[str, List[Dict[str, Any]]] = {}
    for tab_k in KPI_SELF_TABS:
        fb = DEFAULT_SELF_QUESTIONS_BY_TAB.get(tab_k, [])
        if isinstance(saved, dict) and tab_k in saved:
            out[tab_k] = normalize_questions_list(saved.get(tab_k), fb)
        else:
            out[tab_k] = [dict(x) for x in fb]
    return out


def get_all_peer_questions(org_settings: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    eff_org = get_effective_org_state(org_settings)
    saved = eff_org.get("kpi_peer_questions_v2")
    out: Dict[str, List[Dict[str, Any]]] = {}
    for key_p in ("senior", "manager", "gm"):
        fb = DEFAULT_PEER_QUESTIONS_BY_TARGET.get(key_p, [])
        if isinstance(saved, dict) and key_p in saved:
            out[key_p] = normalize_questions_list(saved.get(key_p), fb)
        else:
            out[key_p] = [dict(x) for x in fb]
    return out


def _render_q_editor_block(
    section_title: str,
    q_list: List[Dict[str, Any]],
    form_key: str,
    del_prefix: str,
    on_change_callback: Any,
) -> None:
    st.markdown(f"##### {section_title}")
    tot_pts = round_half_up_2(sum(float(x.get("points") or 0) for x in q_list))
    st.caption(f"عدد الأسئلة: **{len(q_list)}** | إجمالي درجات الأسئلة: **{tot_pts:g}**")

    edit_state_key = f"editing_q_idx_{del_prefix}"
    editing_idx = st.session_state.get(edit_state_key)

    if q_list:
        for idx_q, item in enumerate(q_list):
            if editing_idx == idx_q:
                with st.form(f"edit_form_{del_prefix}_{idx_q}"):
                    ec1, ec2, ec3, ec4 = st.columns([3.4, 1.2, 0.9, 0.9])
                    with ec1:
                        new_q_txt = st.text_input(
                            "نص السؤال",
                            value=str(item.get("question") or ""),
                            key=f"edit_q_txt_{del_prefix}_{idx_q}",
                            label_visibility="collapsed",
                        )
                    with ec2:
                        new_q_pts = st.number_input(
                            "الدرجة",
                            min_value=0.5,
                            max_value=100.0,
                            value=float(item.get("points") or 10.0),
                            step=0.5,
                            key=f"edit_q_pts_{del_prefix}_{idx_q}",
                            label_visibility="collapsed",
                        )
                    with ec3:
                        save_ed = st.form_submit_button("💾 حفظ", type="primary", use_container_width=True)
                    with ec4:
                        cancel_ed = st.form_submit_button("إلغاء", use_container_width=True)

                    if save_ed:
                        clean_nq = str(new_q_txt or "").strip()
                        if clean_nq:
                            updated = [dict(x) for x in q_list]
                            updated[idx_q] = {"question": clean_nq, "points": float(new_q_pts)}
                            on_change_callback(updated)
                            st.session_state.pop(edit_state_key, None)
                            st.success(f"✅ تم تعديل السؤال رقم {idx_q + 1} بنجاح.")
                            st.rerun()
                        else:
                            st.warning("يرجى كتابة نص السؤال.")
                    elif cancel_ed:
                        st.session_state.pop(edit_state_key, None)
                        st.rerun()
            else:
                c_txt, c_pts, c_edit, c_del = st.columns([3.7, 1.1, 0.85, 0.85])
                c_txt.write(f"**{idx_q + 1}.** {item.get('question')}")
                c_pts.write(f"`{float(item.get('points') or 0):g} درجة`")
                if c_edit.button("✏️ تعديل", key=f"edit_btn_{del_prefix}_{idx_q}", use_container_width=True):
                    st.session_state[edit_state_key] = idx_q
                    st.rerun()
                if c_del.button("حذف", key=f"{del_prefix}_{idx_q}", use_container_width=True):
                    if editing_idx == idx_q:
                        st.session_state.pop(edit_state_key, None)
                    updated = [dict(x) for j, x in enumerate(q_list) if j != idx_q]
                    on_change_callback(updated)
                    st.rerun()
    else:
        st.info("لا توجد أسئلة مضافة في هذا القسم حالياً.")

    with st.form(form_key, clear_on_submit=True):
        f1, f2, f3 = st.columns([3.5, 1.3, 1.2])
        with f1:
            q_txt_inp = st.text_input("نص السؤال", placeholder="اكتب السؤال هنا")
        with f2:
            q_pts_inp = st.number_input("درجة السؤال", min_value=0.5, max_value=100.0, value=10.0, step=0.5)
        with f3:
            st.write("")
            st.write("")
            sub_btn = st.form_submit_button("➕ إضافة سؤال", type="primary")

        if sub_btn:
            clean_q = q_txt_inp.strip()
            if clean_q:
                updated = [dict(x) for x in q_list] + [{"question": clean_q, "points": float(q_pts_inp)}]
                on_change_callback(updated)
                st.success(f"✅ تمت إضافة السؤال ({clean_q}) بدرجة ({q_pts_inp:g}).")
                st.rerun()
            else:
                st.warning("يرجى كتابة نص السؤال أولاً.")


def _render_printable_and_excel_actions(
    doc_title: str,
    table_rows: List[Dict[str, Any]],
    excel_file_name: str,
    summary_rows: Optional[List[Tuple[str, str]]],
    key_suffix: str,
    extra_sections: Optional[List[Tuple[str, List[Dict[str, Any]]]]] = None,
    average_row: Optional[Tuple[str, str]] = None,
) -> None:
    if not table_rows and not extra_sections:
        return

    def _build_html_table(
        r_list: List[Dict[str, Any]],
        highlight_tot: bool = False,
        avg_row: Optional[Tuple[str, str]] = None,
    ) -> str:
        if not r_list:
            return ''
        c_keys = list(r_list[0].keys())
        h_html = ''.join(f'<th>{ck}</th>' for ck in c_keys)
        b_parts: List[str] = []
        for idx_r, r_it in enumerate(r_list):
            is_t = highlight_tot and idx_r == len(r_list) - 1
            t_cls = " class='tot-row'" if is_t else ''
            c_html = ''.join(f"<td>{r_it.get(ck) if r_it.get(ck) not in (None, '') else '—'}</td>" for ck in c_keys)
            b_parts.append(f'<tr{t_cls}>{c_html}</tr>')
        if avg_row and len(c_keys) > 1:
            avg_lbl, avg_val = avg_row
            span_cnt = len(c_keys) - 1
            b_parts.append(
                f"<tr class='avg-row'><td>{avg_lbl}</td><td colspan='{span_cnt}'>{avg_val}</td></tr>"
            )
        return f'<table><thead><tr>{h_html}</tr></thead><tbody>{"".join(b_parts)}</tbody></table>'

    main_tbl_html = _build_html_table(table_rows, highlight_tot=True, avg_row=average_row) if table_rows else ''

    extra_blocks_html: List[str] = []
    if extra_sections:
        for sec_heading, sec_rows in extra_sections:
            if sec_rows:
                sec_t_html = _build_html_table(sec_rows, highlight_tot=False)
                extra_blocks_html.append(f"<div class='sec-hdr'>{sec_heading}</div>{sec_t_html}")

    print_html_doc = (
        f"<!DOCTYPE html><html dir='rtl' lang='ar'><head><meta charset='utf-8'><title>{doc_title}</title>"
        '<style>'
        'body{font-family:"Cairo",Tahoma,sans-serif;direction:rtl;margin:24px;color:#0f172a;}'
        '.hdr{font-size:19px;font-weight:800;margin-bottom:14px;padding-bottom:8px;border-bottom:2px solid #0f4c5c;text-align:center;}'
        '.sec-hdr{font-size:16px;font-weight:800;color:#0f4c5c;margin:18px 0 8px 0;text-align:center;}'
        'table{width:100%;border-collapse:collapse;margin-top:8px;margin-bottom:12px;}'
        'th,td{border:1px solid #334155;padding:9px;text-align:center;font-size:13.5px;font-weight:700;}'
        'th{background:#dbeafe;font-weight:800;color:#0f172a;}'
        '.tot-row td{background:#e2e8f0;font-weight:800;font-size:14.5px;}'
        '.avg-row td{background:#eff6ff;font-weight:800;font-size:14.5px;color:#0f4c5c;}'
        '@media print{body{margin:12px;}}'
        '</style></head><body>'
        f"<div class='hdr'>{doc_title}</div>"
        f'{main_tbl_html}'
        f'{"".join(extra_blocks_html)}'
        '</body></html>'
    )
    b64_html = base64.b64encode(print_html_doc.encode('utf-8')).decode('ascii')
    excel_bytes = build_report_excel_bytes(table_rows=table_rows, summary_rows=summary_rows)

    if average_row:
        avg_lbl_ui, avg_val_ui = average_row
        st.markdown(
            f"<div style='background:#eff6ff;border:1.5px solid #93c5fd;border-radius:8px;padding:9px 14px;margin:6px 0 12px 0;display:flex;justify-content:space-between;align-items:center;font-weight:800;color:#0f4c5c;direction:rtl;'>"
            f"<span>{avg_lbl_ui}</span><span>{avg_val_ui}</span></div>",
            unsafe_allow_html=True,
        )
    p_col_a, p_col_b = st.columns([1.5, 1.5])
    with p_col_a:
        btn_html = (
            "<div style='direction:rtl;text-align:right;'>"
            f"<button data-b64='{b64_html}' onclick=\"var txt=decodeURIComponent(escape(atob(this.getAttribute('data-b64'))));var w=window.open('','_blank','width=980,height=740');w.document.write(txt);w.document.close();w.focus();setTimeout(function(){{w.print();}},300);\" "
            "style='background:#0f4c5c;color:#fff;border:none;border-radius:8px;padding:8px 20px;font-family:Cairo,sans-serif;font-size:14px;font-weight:800;cursor:pointer;'>"
            '🖨️ طباعة'
            '</button>'
            '</div>'
        )
        st.components.v1.html(btn_html, height=50)
    with p_col_b:
        st.download_button(
            '📥 تحميل التقرير Excel',
            data=excel_bytes,
            file_name=excel_file_name,
            mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            key=f'dl_kpi_xl_{key_suffix}',
        )

def render_kpi_settings_tab(org_settings: Dict[str, Any]) -> None:
    apply_full_rtl_styles()
    eff_org = get_effective_org_state(org_settings)
    st.markdown("#### ⚙️ إعدادات الـ KPIs")

    cur_cycle_val = str(eff_org.get("kpi_cycle_type") or "نصف سنوي")
    cur_start_dt = parse_date_safe(eff_org.get("kpi_start_date")) or date(date.today().year, 1, 1)
    cur_end_dt = parse_date_safe(eff_org.get("kpi_end_date")) or date.today()
    cur_active_val = bool(eff_org.get("kpi_evaluation_active", False))

    kc1, kc2, kc3, kc4 = st.columns([1.8, 1.8, 1.8, 1.3])
    with kc1:
        sel_cycle = st.selectbox(
            "نوع التقييم",
            ["نصف سنوي", "سنوي"],
            index=0 if cur_cycle_val != "سنوي" else 1,
            key="kpi_cfg_cycle_sel",
        )
    with kc2:
        sel_kpi_start = st.date_input("تاريخ بداية التقييم", value=cur_start_dt, key="kpi_cfg_start_dt")
    with kc3:
        sel_kpi_end = st.date_input("تاريخ انتهاء التقييم", value=cur_end_dt, key="kpi_cfg_end_dt")
    with kc4:
        st.write("")
        st.write("")
        sel_kpi_active = st.checkbox("تفعيل التقييم", value=cur_active_val, key="kpi_cfg_active_chk")

    if st.button("💾 حفظ إعدادات فترة التقييم", type="primary", key="save_kpi_cfg_period_btn"):
        save_org_settings_patch({
            "kpi_cycle_type": sel_cycle,
            "kpi_period_label": f"{sel_cycle} ({sel_kpi_start.isoformat()} إلى {sel_kpi_end.isoformat()})",
            "kpi_start_date": sel_kpi_start.isoformat(),
            "kpi_end_date": sel_kpi_end.isoformat(),
            "kpi_evaluation_active": bool(sel_kpi_active),
        })
        st.success("✅ تم حفظ إعدادات فترة التقييم.")
        st.rerun()

    st.divider()
    with st.expander("🔓 فتح إعادة تقييم (موظف محدد أو للكل)", expanded=False):
        try:
            _emps_cfg = [
                e for e in (fetch_table("employees", order_by="employee_no", limit=1500) or [])
                if (e.get("status") or "active") == "active"
            ]
        except Exception:
            _emps_cfg = []
        _cur_user_cfg = st.session_state.get("current_user") or {}
        _actor_name_cfg = str(_cur_user_cfg.get("name_ar") or "")
        _actor_uid_cfg = str(_cur_user_cfg.get("id") or "")
        _emp_map_cfg = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in _emps_cfg}
        uc1, uc2, uc3 = st.columns([2.2, 1.4, 1.4])
        with uc1:
            unlock_lbl_cfg = st.selectbox(
                "اختر الموظف لإعادة فتح تقييمه",
                ["الكل"] + list(_emp_map_cfg.keys()),
                key="cfg_unlock_eval_emp_sel",
            )
        with uc2:
            st.write("")
            st.write("")
            if st.button("🔓 فتح للموظف المحدد", key="cfg_unlock_one_eval_btn", use_container_width=True):
                if unlock_lbl_cfg == "الكل":
                    cnt_u = _unlock_eval_records("__ALL__", actor_name=_actor_name_cfg, actor_user_id=_actor_uid_cfg)
                    st.success(f"✅ تم فتح إعادة التقييم للكل ({cnt_u} سجل).")
                else:
                    u_emp = _emp_map_cfg[unlock_lbl_cfg]
                    cnt_u = _unlock_eval_records(u_emp["id"], actor_name=_actor_name_cfg, actor_user_id=_actor_uid_cfg)
                    st.success(f"✅ تم فتح إعادة التقييم للموظف ({u_emp.get('name_ar')}) ({cnt_u} سجل).")
                st.rerun()
        with uc3:
            st.write("")
            st.write("")
            if st.button("🔓 فتح للكل (جميع السجلات)", key="cfg_unlock_all_eval_btn", type="secondary", use_container_width=True):
                cnt_u = _unlock_eval_records("__ALL__", actor_name=_actor_name_cfg, actor_user_id=_actor_uid_cfg)
                st.success(f"✅ تم فتح إعادة التقييم للكل ({cnt_u} سجل).")
                st.rerun()

    st.divider()
    st.markdown("#### 📝 أسئلة التقييم")

    self_q_all = get_all_self_questions(eff_org)
    peer_q_all = get_all_peer_questions(eff_org)

    st.markdown(
        """
        <style>
            .kpi-cfg-hdr-center {
                font-size: 20px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 6px 0 14px 0 !important;
            }
            .st-key-kpi_cfg_role_btns [data-testid="stHorizontalBlock"] {
                display: flex !important;
                flex-wrap: wrap !important;
                justify-content: center !important;
                align-items: center !important;
                gap: 8px !important;
                margin: 4px auto 18px auto !important;
            }
            .st-key-kpi_cfg_role_btns [data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                flex: 0 0 auto !important;
                width: auto !important;
                min-width: fit-content !important;
                padding: 0 !important;
                margin: 0 !important;
            }
            .st-key-kpi_cfg_role_btns .stButton > button {
                min-height: 40px !important;
                padding: 0.42rem 1.05rem !important;
                border-radius: 10px !important;
                font-size: 14.5px !important;
                font-weight: 800 !important;
                white-space: nowrap !important;
                border: 1.5px solid #0f4c5c !important;
            }
            .st-key-kpi_cfg_role_btns .stButton > button[kind="secondary"] {
                background: #ffffff !important;
                color: #0f4c5c !important;
            }
            .st-key-kpi_cfg_role_btns .stButton > button[kind="secondary"] p,
            .st-key-kpi_cfg_role_btns .stButton > button[kind="secondary"] span {
                color: #0f4c5c !important;
                font-weight: 800 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="kpi-cfg-hdr-center">📝 أسئلة التقييم</div>', unsafe_allow_html=True)

    if st.session_state.get("kpi_cfg_active_role") not in KPI_CONFIG_TABS:
        st.session_state["kpi_cfg_active_role"] = KPI_CONFIG_TABS[0]

    with st.container(key="kpi_cfg_role_btns"):
        role_cols = st.columns(len(KPI_CONFIG_TABS))
        for idx_t, t_name in enumerate(KPI_CONFIG_TABS):
            is_sel = st.session_state["kpi_cfg_active_role"] == t_name
            with role_cols[idx_t]:
                if st.button(
                    t_name,
                    key=f"kpi_cfg_role_btn_{idx_t}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["kpi_cfg_active_role"] = t_name
                    st.rerun()

    t_name = str(st.session_state.get("kpi_cfg_active_role") or KPI_CONFIG_TABS[0])
    if t_name in ("استقبال", "استقبال وسحب عينات", "كول سنتر", "كيميائيين", "خدمات", "سائق"):
        _render_q_editor_block(
            section_title=f"أسئلة تقييم ({t_name}) لنفسه",
            q_list=list(self_q_all.get(t_name) or []),
            form_key=f"add_self_q_form_{t_name}",
            del_prefix=f"del_self_q_{t_name}",
            on_change_callback=lambda upd, s_all=self_q_all, tk=t_name: save_org_settings_patch(
                {"kpi_self_questions": {**s_all, tk: upd}}
            ),
        )
    elif t_name == "سينيور":
        _render_q_editor_block(
            section_title="أسئلة تقييم السينيور لنفسه (وتقييم الإدارة له)",
            q_list=list(self_q_all.get("سينيور") or []),
            form_key="add_self_q_form_senior",
            del_prefix="del_self_q_senior",
            on_change_callback=lambda upd, s_all=self_q_all: save_org_settings_patch(
                {"kpi_self_questions": {**s_all, "سينيور": upd}}
            ),
        )
        st.divider()
        _render_q_editor_block(
            section_title="الأسئلة الخاصة بتقييم الموظفين للسينيور",
            q_list=list(peer_q_all.get("senior") or []),
            form_key="add_sen_peer_q_form_tab",
            del_prefix="del_sen_peer_q_tab",
            on_change_callback=lambda upd, p_all=peer_q_all: save_org_settings_patch(
                {"kpi_peer_questions_v2": {**p_all, "senior": upd}}
            ),
        )
    elif t_name == "مدير مباشر":
        _render_q_editor_block(
            section_title="أسئلة تقييم المدير المباشر لنفسه (وتقييم المدير العام له)",
            q_list=list(self_q_all.get("مدير مباشر") or []),
            form_key="add_self_q_form_manager",
            del_prefix="del_self_q_manager",
            on_change_callback=lambda upd, s_all=self_q_all: save_org_settings_patch(
                {"kpi_self_questions": {**s_all, "مدير مباشر": upd}}
            ),
        )
        st.divider()
        _render_q_editor_block(
            section_title="الأسئلة الخاصة بتقييم الموظفين للمدير المباشر",
            q_list=list(peer_q_all.get("manager") or []),
            form_key="add_mgr_peer_q_form_tab",
            del_prefix="del_mgr_peer_q_tab",
            on_change_callback=lambda upd, p_all=peer_q_all: save_org_settings_patch(
                {"kpi_peer_questions_v2": {**p_all, "manager": upd}}
            ),
        )
    elif t_name == "مدير عام":
        _render_q_editor_block(
            section_title="الأسئلة الخاصة بتقييم الموظفين للمدير العام",
            q_list=list(peer_q_all.get("gm") or []),
            form_key="add_gm_peer_q_form_tab",
            del_prefix="del_gm_peer_q_tab",
            on_change_callback=lambda upd, p_all=peer_q_all: save_org_settings_patch(
                {"kpi_peer_questions_v2": {**p_all, "gm": upd}}
            ),
        )




def _unlock_eval_records(
    employee_id: str,
    period_label_exact: Optional[str] = None,
    manager_id: Optional[str] = None,
    actor_name: str = "",
    actor_user_id: str = "",
) -> int:
    """حذف/إلغاء قفل سجلات التقييم المطابقة من قاعدة البيانات لإعادة فتح التقييم لموظف محدد أو للكل."""
    eid_s = str(employee_id or "").strip()
    pl_s = str(period_label_exact or "").strip() if period_label_exact else None
    mid_s = str(manager_id or "").strip() if manager_id else None

    existing = fetch_table("kpi_evaluations", limit=3000) or []
    removed_cnt = 0
    for ev in existing:
        if not isinstance(ev, dict):
            continue
        ev_id = ev.get("id")
        if ev_id is None:
            continue
        if eid_s and eid_s != "__ALL__" and str(ev.get("employee_id") or "").strip() != eid_s:
            continue
        if pl_s and str(ev.get("period_label") or "").strip() != pl_s:
            continue
        if mid_s and str(ev.get("manager_id") or "").strip() != mid_s:
            continue
        try:
            from db import delete_record
            delete_record("kpi_evaluations", ev_id)
            removed_cnt += 1
        except Exception:
            try:
                update_record("kpi_evaluations", ev_id, {"status": "unlocked_for_reeval"})
                removed_cnt += 1
            except Exception:
                pass

    try:
        write_audit_log(
            "kpi_evaluations",
            "unlock_kpi_evaluation",
            "فتح_تقييم",
            f"إعادة فتح التقييم ({eid_s or 'الكل'}) للفترة {pl_s or 'الحالية'} — عدد السجلات: {removed_cnt}",
            by_name=actor_name,
            by_user_id=actor_user_id,
        )
    except Exception:
        pass
    return removed_cnt


def _has_submitted_eval(
    kpi_evaluations: List[Dict[str, Any]],
    employee_id: str,
    period_label_exact: str,
    manager_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """التحقق مما إذا كان التقييم قد تم إرساله بالفعل لنفس الفترة والنوع لمنع إعادة التقييم أو التعديل."""
    eid_s = str(employee_id or "").strip()
    pl_s = str(period_label_exact or "").strip()
    mid_s = str(manager_id or "").strip() if manager_id else None
    for ev in kpi_evaluations or []:
        if not isinstance(ev, dict):
            continue
        if str(ev.get("employee_id") or "").strip() != eid_s:
            continue
        if str(ev.get("period_label") or "").strip() != pl_s:
            continue
        if mid_s and str(ev.get("manager_id") or "").strip() != mid_s:
            continue
        return ev
    return None


def _render_locked_eval_card(title: str, period_lbl: str, pct_val: Optional[float] = None) -> None:
    """عرض كارت تأكيد يفيد بأن التقييم قد تم إرساله ومقفل حالياً لنفس الفترة."""
    pct_html = (
        f"<div style='font-size:15px;font-weight:800;color:#0f4c5c;margin-top:6px;'>النسبة المسجلة: {float(pct_val):g}%</div>"
        if pct_val is not None
        else ""
    )
    st.markdown(
        f"""
        <div style="background:#f0fdf4;border:1.5px solid #86efac;border-right:6px solid #16a34a;border-radius:12px;padding:18px 20px;margin:14px 0;direction:rtl;text-align:center;">
            <div style="font-size:17px;font-weight:800;color:#14532d;margin-bottom:6px;">🔒 تم إرسال {title} وإقفاله</div>
            <div style="font-size:14.5px;font-weight:700;color:#1e293b;">
                الفترة: <strong>{period_lbl}</strong><br/>
                لا يمكن إعادة التقييم أو التعديل إلا بعد تفعيل فترة/دورة تقييم جديدة من الإعدادات.
            </div>
            {pct_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_slider_rating_form(
    q_items: List[Dict[str, Any]],
    key_prefix: str,
    save_btn_label: str,
    save_btn_key: str,
    on_save_callback: Any,
) -> None:
    max_possible = round_half_up_2(sum(float(item.get("points") or 0) for item in q_items))
    scores: Dict[str, float] = {}

    st.markdown(
        """
        <style>
            .kpi-q-header-row {
                display: flex !important;
                justify-content: space-between !important;
                align-items: center !important;
                width: 100% !important;
                margin: 12px 0 2px 0 !important;
                padding: 0 2px !important;
            }
            .kpi-q-text-bold {
                font-size: 15px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: right !important;
            }
            .kpi-q-pts-left {
                font-size: 14.5px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: left !important;
                white-space: nowrap !important;
            }
            .kpi-summary-tbl-wrap {
                max-width: 440px !important;
                margin: 18px auto 14px auto !important;
                direction: rtl !important;
            }
            .kpi-summary-tbl {
                width: 100% !important;
                border-collapse: collapse !important;
                direction: rtl !important;
                font-family: 'Cairo', sans-serif !important;
                background: #ffffff !important;
                border-radius: 10px !important;
                overflow: hidden !important;
                box-shadow: 0 2px 8px rgba(15, 76, 92, 0.08) !important;
            }
            .kpi-summary-tbl th {
                width: 52% !important;
                background: #dbeafe !important;
                color: #0f172a !important;
                font-weight: 800 !important;
                font-size: 14.5px !important;
                padding: 10px 12px !important;
                border: 1px solid #cbd5e1 !important;
                text-align: center !important;
            }
            .kpi-summary-tbl td {
                width: 48% !important;
                background: #ffffff !important;
                color: #0f172a !important;
                font-weight: 800 !important;
                font-size: 15px !important;
                padding: 10px 12px !important;
                border: 1px solid #cbd5e1 !important;
                text-align: center !important;
            }
            .kpi-save-btn-center {
                max-width: 280px !important;
                margin: 10px auto 6px auto !important;
            }
            .kpi-save-btn-center .stButton > button {
                width: 100% !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    for idx_q, item in enumerate(q_items):
        q_label = str(item.get("question") or "")
        q_pts = max(0.5, float(item.get("points") or 10.0))
        st.markdown(
            f"<div class='kpi-q-header-row'>"
            f"<span class='kpi-q-text-bold'>{q_label}</span>"
            f"<span class='kpi-q-pts-left'>الدرجة: {q_pts:g}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )
        val_q = st.slider(
            q_label,
            min_value=0.0,
            max_value=float(q_pts),
            value=float(min(q_pts, round_half_up_2(q_pts * 0.8))),
            step=0.5,
            key=f"{key_prefix}_{idx_q}",
            label_visibility="collapsed",
        )
        scores[q_label] = float(val_q)

    earned_total = round_half_up_2(sum(scores.values()))
    pct = compute_score_percentage(earned_total, max_possible)

    summary_html = (
        "<div class='kpi-summary-tbl-wrap'>"
        "<table class='kpi-summary-tbl'>"
        "<tbody>"
        f"<tr><th>مجموع الدرجات</th><td>{max_possible:g}</td></tr>"
        f"<tr><th>الدرجة النهائية</th><td>{earned_total:g}</td></tr>"
        f"<tr><th>النسبة المئوية</th><td>{pct:g}%</td></tr>"
        "</tbody>"
        "</table>"
        "</div>"
    )
    st.markdown(summary_html, unsafe_allow_html=True)

    st.markdown('<div class="kpi-save-btn-center">', unsafe_allow_html=True)
    if st.button(save_btn_label, type="primary", key=save_btn_key, use_container_width=True):
        on_save_callback(scores, earned_total, max_possible, pct)
    st.markdown("</div>", unsafe_allow_html=True)


def render_kpis_module(
    current_user: Dict[str, Any],
    employees: List[Dict[str, Any]],
    leave_requests: List[Dict[str, Any]],
    attendance_logs: List[Dict[str, Any]],
    penalties_rewards: List[Dict[str, Any]],
    advances: List[Dict[str, Any]],
    kpi_evaluations: List[Dict[str, Any]],
    org_settings: Dict[str, Any],
) -> None:
    apply_full_rtl_styles()
    user_id = str(current_user.get("id"))
    user_role = (current_user.get("role") or "employee").strip().lower()
    emp_by_any_id: Dict[str, Dict[str, Any]] = {}
    for e in employees:
        for k in get_emp_identifiers(e):
            emp_by_any_id[k] = e

    eff_org = get_effective_org_state(org_settings)
    kpi_active = bool(eff_org.get("kpi_evaluation_active", False))
    ot_req_app_kpi = bool(eff_org.get("overtime_requires_approval", True))
    eval_cycle_type = str(eff_org.get("kpi_cycle_type") or "نصف سنوي")
    kpi_start_dt = parse_date_safe(eff_org.get("kpi_start_date")) or date(date.today().year, 1, 1)
    kpi_end_dt = parse_date_safe(eff_org.get("kpi_end_date")) or date.today()
    period_lbl = f"{eval_cycle_type} ({kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()})"

    if not kpi_active and user_role not in ("general_manager", "hr"):
        st.warning("فترة تقييم الأداء (KPIs) غير مفعّلة حالياً.")
        return

    self_q_by_tab = get_all_self_questions(eff_org)
    peer_q_by_target = get_all_peer_questions(eff_org)

    if user_role == "general_manager":
        gm_tab_defs: List[Tuple[str, str]] = [
            ("rate_emps", "👥 تقييم الموظفين"),
            ("rep_emp", "📄 تقرير الموظف"),
            ("rep_sen", "👨‍🔬 تقرير السينيور"),
            ("rep_mgr", "👔 تقرير المدير المباشر"),
            ("rep_gm", "🏢 تقرير المدير العام"),
        ]
        valid_gm_keys = [k for k, _ in gm_tab_defs]
        if st.session_state.get("kpi_gm_active_sub_btn") not in valid_gm_keys:
            st.session_state["kpi_gm_active_sub_btn"] = valid_gm_keys[0]

        with st.container(key="subtabs_pill_kpis"):
            gm_cols = st.columns(len(gm_tab_defs))
            for idx_gt, (gt_key, gt_lbl) in enumerate(gm_tab_defs):
                is_sel = st.session_state["kpi_gm_active_sub_btn"] == gt_key
                with gm_cols[idx_gt]:
                    if st.button(
                        gt_lbl,
                        key=f"kpi_gm_sub_btn_{gt_key}",
                        type="primary" if is_sel else "secondary",
                    ):
                        st.session_state["kpi_gm_active_sub_btn"] = gt_key
                        st.rerun()

        active_gm_tab = str(st.session_state.get("kpi_gm_active_sub_btn") or valid_gm_keys[0])

        if active_gm_tab == "rate_emps":
            rateable_emps = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and str(e.get("role") or "").strip().lower() != "general_manager"
            ]
            if not rateable_emps:
                st.info("لا يوجد موظفون متاحون للتقييم حالياً.")
            else:
                st.markdown(
                    """
                    <style>
                        .kpi-emp-pick-lbl {
                            font-size: 15px !important;
                            font-weight: 800 !important;
                            color: #0f172a !important;
                            text-align: center !important;
                            width: 100% !important;
                            display: block !important;
                            margin: 6px 0 6px 0 !important;
                        }
                        .kpi-emp-job-box {
                            background: #f0f9ff;
                            border: 1.5px solid #0f4c5c;
                            border-radius: 10px;
                            padding: 9px 14px;
                            font-size: 15px !important;
                            font-weight: 800 !important;
                            color: #0f4c5c !important;
                            text-align: center !important;
                            min-height: 42px;
                            display: flex;
                            align-items: center;
                            justify-content: center;
                        }
                        .kpi-emp-pick-row [data-baseweb="select"] > div,
                        .kpi-emp-pick-row [data-baseweb="select"] span {
                            text-align: center !important;
                            justify-content: center !important;
                            font-weight: 800 !important;
                        }
                    </style>
                    """,
                    unsafe_allow_html=True,
                )

                remp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in rateable_emps}

                st.markdown('<div class="kpi-emp-pick-row">', unsafe_allow_html=True)
                p_col1, p_col2 = st.columns([2.2, 1.4])
                with p_col1:
                    st.markdown('<div class="kpi-emp-pick-lbl">اسم الموظف</div>', unsafe_allow_html=True)
                    sel_remp_lbl = st.selectbox(
                        "اسم الموظف",
                        list(remp_map.keys()),
                        key="gm_rate_emp_sel",
                        label_visibility="collapsed",
                    )
                picked_remp = remp_map[sel_remp_lbl]
                remp_tab_cat = map_job_title_to_self_tab(picked_remp)
                with p_col2:
                    st.markdown('<div class="kpi-emp-pick-lbl">الدرجة الوظيفية</div>', unsafe_allow_html=True)
                    st.markdown(f'<div class="kpi-emp-job-box">{remp_tab_cat}</div>', unsafe_allow_html=True)
                st.markdown("</div>", unsafe_allow_html=True)

                gm_emp_pl = f"{period_lbl} | مدير مباشر ({remp_tab_cat})"
                existing_gm_emp_ev = _has_submitted_eval(
                    kpi_evaluations, picked_remp["id"], gm_emp_pl, manager_id=user_id
                )
                if existing_gm_emp_ev:
                    _render_locked_eval_card(
                        f"تقييم الموظف ({picked_remp.get('name_ar')})",
                        period_lbl,
                        existing_gm_emp_ev.get("manager_percentage"),
                    )
                else:
                    def _save_gm_emp_eval(sc_map: Dict[str, float], _tot: float, _max: float, pct_v: float) -> None:
                        upsert_record(
                            "kpi_evaluations",
                            {
                                "employee_id": picked_remp["id"],
                                "manager_id": user_id,
                                "period_label": gm_emp_pl,
                                "period_start": kpi_start_dt.isoformat(),
                                "period_end": kpi_end_dt.isoformat(),
                                "manager_scores": sc_map,
                                "manager_percentage": pct_v,
                                "status": "peer_manager_evaluated",
                            },
                            on_conflict="employee_id,period_label",
                        )
                        st.session_state["kpi_gm_active_sub_btn"] = "rep_emp"
                        st.success(f"✅ تم حفظ تقييم ({picked_remp.get('name_ar')}) بنجاح.")
                        st.rerun()

                    _render_slider_rating_form(
                        q_items=self_q_by_tab.get(remp_tab_cat) or [],
                        key_prefix=f"gm_rate_sl_{picked_remp['id']}",
                        save_btn_label="💾 حفظ التقييم",
                        save_btn_key=f"save_gm_rate_emp_{picked_remp['id']}",
                        on_save_callback=_save_gm_emp_eval,
                    )

        elif active_gm_tab == "rep_emp":
            report_emps = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and str(e.get("role") or "").strip().lower() != "general_manager"
            ]
            if not report_emps:
                st.info("لا توجد بيانات موظفين متاحة.")
            else:
                st.markdown(
                    """
                    <style>
                        .kpi-rep-lbl-center {
                            font-size: 15px !important;
                            font-weight: 800 !important;
                            color: #0f172a !important;
                            text-align: center !important;
                            width: 100% !important;
                            display: block !important;
                            margin: 8px 0 6px 0 !important;
                        }
                        .kpi-rep-emp-name-center {
                            font-size: 18px !important;
                            font-weight: 800 !important;
                            color: #0f4c5c !important;
                            text-align: center !important;
                            width: 100% !important;
                            display: block !important;
                            margin: 12px 0 10px 0 !important;
                        }
                        .kpi-rep-sec-center {
                            font-size: 16.5px !important;
                            font-weight: 800 !important;
                            color: #0f4c5c !important;
                            text-align: center !important;
                            width: 100% !important;
                            display: block !important;
                            margin: 12px 0 8px 0 !important;
                        }
                        .kpi-rep-picker-wrap {
                            max-width: 440px !important;
                            margin: 0 auto 8px auto !important;
                        }
                        .kpi-rep-picker-wrap [data-baseweb="select"] > div,
                        .kpi-rep-picker-wrap [data-baseweb="select"] span {
                            text-align: center !important;
                            justify-content: center !important;
                            font-weight: 800 !important;
                        }
                        .kpi-rtl-tbl-wrap {
                            width: 100% !important;
                            overflow-x: auto !important;
                            direction: rtl !important;
                            margin: 8px 0 14px 0 !important;
                        }
                        .kpi-rtl-tbl {
                            width: 100% !important;
                            border-collapse: collapse !important;
                            direction: rtl !important;
                            font-family: 'Cairo', sans-serif !important;
                            background: #ffffff !important;
                            border-radius: 10px !important;
                            overflow: hidden !important;
                        }
                        .kpi-rtl-tbl th {
                            background: #dbeafe !important;
                            color: #0f172a !important;
                            font-weight: 800 !important;
                            font-size: 14.5px !important;
                            padding: 10px 10px !important;
                            border: 1px solid #cbd5e1 !important;
                            text-align: center !important;
                            white-space: nowrap !important;
                        }
                        .kpi-rtl-tbl td {
                            padding: 9px 10px !important;
                            border: 1px solid #e2e8f0 !important;
                            font-size: 14.5px !important;
                            font-weight: 800 !important;
                            color: #0f172a !important;
                            text-align: center !important;
                        }
                        .kpi-rtl-tbl tbody tr:nth-child(even) td {
                            background: #f8fafc !important;
                        }
                        .kpi-rtl-tbl tbody tr.kpi-tot-row td {
                            background: #e2e8f0 !important;
                            font-weight: 800 !important;
                            font-size: 15px !important;
                        }
                        .kpi-rep-metrics-center [data-testid="stMetricLabel"],
                        .kpi-rep-metrics-center [data-testid="stMetricLabel"] p,
                        .kpi-rep-metrics-center [data-testid="stMetricValue"] {
                            font-weight: 800 !important;
                            text-align: center !important;
                            justify-content: center !important;
                            width: 100% !important;
                        }
                    </style>
                    """,
                    unsafe_allow_html=True,
                )

                def _render_kpi_centered_table(rows_list: List[Dict[str, Any]], cols_rtl: List[str], highlight_last_total: bool = False) -> None:
                    if not rows_list:
                        return
                    th_html = "".join(f"<th>{c}</th>" for c in cols_rtl)
                    tr_parts: List[str] = []
                    for idx_r, r_obj in enumerate(rows_list):
                        is_tot = highlight_last_total and idx_r == len(rows_list) - 1
                        cls_attr = " class='kpi-tot-row'" if is_tot else ""
                        tds = "".join(f"<td>{r_obj.get(c) if r_obj.get(c) not in (None, '') else '—'}</td>" for c in cols_rtl)
                        tr_parts.append(f"<tr{cls_attr}>{tds}</tr>")
                    st.markdown(
                        f"<div class='kpi-rtl-tbl-wrap'><table class='kpi-rtl-tbl'>"
                        f"<thead><tr>{th_html}</tr></thead>"
                        f"<tbody>{''.join(tr_parts)}</tbody>"
                        f"</table></div>",
                        unsafe_allow_html=True,
                    )

                rep_emp_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in report_emps}
                st.markdown('<div class="kpi-rep-picker-wrap">', unsafe_allow_html=True)
                st.markdown('<div class="kpi-rep-lbl-center">اختر الموظف</div>', unsafe_allow_html=True)
                sel_rep_emp_lbl = st.selectbox("اختر الموظف", list(rep_emp_map.keys()), key="gm_kpi_rep_emp_sel", label_visibility="collapsed")
                st.markdown("</div>", unsafe_allow_html=True)

                target_rep_emp = rep_emp_map[sel_rep_emp_lbl]
                t_emp_ids = get_emp_identifiers(target_rep_emp)

                self_eval_rec: Optional[Dict[str, Any]] = None
                sen_eval_rec: Optional[Dict[str, Any]] = None
                mgr_eval_rec: Optional[Dict[str, Any]] = None
                gm_eval_rec: Optional[Dict[str, Any]] = None

                for ev in kpi_evaluations:
                    if str(ev.get("employee_id") or "") not in t_emp_ids:
                        continue
                    st_ev = str(ev.get("status") or "").strip().lower()
                    lbl_ev = str(ev.get("period_label") or "")
                    rater_obj = emp_by_any_id.get(str(ev.get("manager_id") or "").strip()) or {}
                    rater_role = str(rater_obj.get("role") or "").strip().lower()
                    if st_ev == "submitted_by_employee" or "ذاتي" in lbl_ev:
                        if self_eval_rec is None:
                            self_eval_rec = ev
                    elif "سينيور (" in lbl_ev or (st_ev == "peer_senior_evaluated" and "بواسطة" not in lbl_ev):
                        if sen_eval_rec is None:
                            sen_eval_rec = ev
                    elif "مدير عام (" in lbl_ev or rater_role == "general_manager":
                        if gm_eval_rec is None:
                            gm_eval_rec = ev
                    elif ("مدير مباشر (" in lbl_ev or st_ev == "peer_manager_evaluated") and "بواسطة" not in lbl_ev:
                        if mgr_eval_rec is None:
                            mgr_eval_rec = ev

                self_scores_map: Dict[str, float] = (self_eval_rec or {}).get("self_scores") or {}
                sen_scores_map: Dict[str, float] = (sen_eval_rec or {}).get("manager_scores") or {}
                mgr_scores_map: Dict[str, float] = (mgr_eval_rec or {}).get("manager_scores") or {}
                gm_scores_map: Dict[str, float] = (gm_eval_rec or {}).get("manager_scores") or {}

                has_sen_col = bool(str(target_rep_emp.get("senior_id") or "").strip()) or bool(sen_eval_rec)
                has_gm_col = bool(gm_eval_rec)

                cat_for_emp = map_job_title_to_self_tab(target_rep_emp)
                emp_q_objs = [
                    x for x in (self_q_by_tab.get(cat_for_emp) or [])
                    if str(x.get("question") or "").strip()
                ]

                rows_data: List[Dict[str, Any]] = []
                tot_max_val = 0.0
                tot_self_val = 0.0
                tot_sen_val = 0.0
                tot_mgr_val = 0.0
                tot_gm_val = 0.0
                tot_avg_val = 0.0

                for q_obj in emp_q_objs:
                    crit_q = str(q_obj.get("question") or "")
                    q_max_pts = round_half_up_2(float(q_obj.get("points") or 0.0))
                    tot_max_val = round_half_up_2(tot_max_val + q_max_pts)
                    s_val = round_half_up_2(float(self_scores_map.get(crit_q) or 0.0))
                    tot_self_val = round_half_up_2(tot_self_val + s_val)
                    vals_for_avg = [s_val]
                    r_d_emp: Dict[str, Any] = {
                        "البند": crit_q,
                        "درجة البند": q_max_pts,
                        "تقييم الموظف لنفسه": s_val,
                    }
                    if has_sen_col:
                        sn_val = round_half_up_2(float(sen_scores_map.get(crit_q) or 0.0))
                        tot_sen_val = round_half_up_2(tot_sen_val + sn_val)
                        r_d_emp["تقييم السينيور"] = sn_val
                        vals_for_avg.append(sn_val)
                    m_val = round_half_up_2(float(mgr_scores_map.get(crit_q) or 0.0))
                    tot_mgr_val = round_half_up_2(tot_mgr_val + m_val)
                    r_d_emp["تقييم المدير المباشر"] = m_val
                    vals_for_avg.append(m_val)
                    if has_gm_col:
                        g_val = round_half_up_2(float(gm_scores_map.get(crit_q) or 0.0))
                        tot_gm_val = round_half_up_2(tot_gm_val + g_val)
                        r_d_emp["تقييم المدير العام"] = g_val
                        vals_for_avg.append(g_val)
                    row_avg_v = round_half_up_2(sum(vals_for_avg) / len(vals_for_avg)) if vals_for_avg else 0.0
                    tot_avg_val = round_half_up_2(tot_avg_val + row_avg_v)
                    r_d_emp["متوسط الدرجة"] = row_avg_v
                    rows_data.append(r_d_emp)

                _emp_avg_pct = compute_score_percentage(tot_avg_val, tot_max_val)
                total_row: Dict[str, Any] = {
                    "البند": "الإجمالي",
                    "درجة البند": tot_max_val,
                    "تقييم الموظف لنفسه": tot_self_val,
                }
                eval_cols_rtl = ["البند", "درجة البند", "تقييم الموظف لنفسه"]
                if has_sen_col:
                    total_row["تقييم السينيور"] = tot_sen_val
                    eval_cols_rtl.append("تقييم السينيور")
                total_row["تقييم المدير المباشر"] = tot_mgr_val
                eval_cols_rtl.append("تقييم المدير المباشر")
                if has_gm_col:
                    total_row["تقييم المدير العام"] = tot_gm_val
                    eval_cols_rtl.append("تقييم المدير العام")
                total_row["متوسط الدرجة"] = tot_avg_val
                eval_cols_rtl.append("متوسط الدرجة")

                st.markdown(f"<div class='kpi-rep-emp-name-center'>{target_rep_emp.get('name_ar') or '—'}</div>", unsafe_allow_html=True)
                _render_kpi_centered_table(rows_data + [total_row], eval_cols_rtl, highlight_last_total=True)
                st.markdown(
                    f"<div style='background:#eff6ff;border:1.5px solid #93c5fd;border-radius:10px;padding:10px 16px;margin:8px 0 14px 0;display:flex;justify-content:space-around;align-items:center;font-weight:800;font-size:15px;color:#0f4c5c;direction:rtl;'>"
                    f"<span>الدرجة النهائية</span>"
                    f"<span>متوسط الدرجة: {tot_avg_val:g} / {tot_max_val:g}</span>"
                    f"<span>النسبة المئوية: {_emp_avg_pct:g}%</span>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

                det = build_full_employee_kpi_report_data(
                    emp=target_rep_emp,
                    start_date=kpi_start_dt,
                    end_date=kpi_end_dt,
                    leave_requests=leave_requests,
                    attendance_logs=attendance_logs,
                    penalties_rewards=penalties_rewards,
                    advances=advances,
                    overtime_requires_approval=ot_req_app_kpi,
                )

                st.divider()
                st.markdown('<div class="kpi-rep-sec-center">السجل التفصيلي</div>', unsafe_allow_html=True)

                st.markdown('<div class="kpi-rep-metrics-center">', unsafe_allow_html=True)
                m_top1, m_top2, m_top3, m_top4, m_top5 = st.columns(5)
                m_top1.metric("الإجازات (أيام)", det["total_leave_days"])
                m_top2.metric("المكافآت (مرات)", det["rewards_count"])
                m_top3.metric("الجزاءات (مرات)", det["penalties_count"])
                m_top4.metric("السلف (ج)", f"{det['advances_total_amt']:,.2f}")
                m_top5.metric("الإضافي / التأخيرات", f"{det['total_ot_days']} ي / {det['total_late_cnt']} ت")
                st.markdown("</div>", unsafe_allow_html=True)

                st.markdown('<div class="kpi-rep-sec-center">تفاصيل الإجازات</div>', unsafe_allow_html=True)
                leave_summary_rows = [
                    {
                        "الشهر": r_m.get("الشهر") or "—",
                        "الإجازات (يوم)": r_m.get("الإجازات (يوم)") if r_m.get("الإجازات (يوم)") is not None else 0,
                        "المكافآت (عدد)": r_m.get("المكافآت (عدد)") if r_m.get("المكافآت (عدد)") is not None else 0,
                        "الجزاءات (عدد)": r_m.get("الجزاءات (عدد)") if r_m.get("الجزاءات (عدد)") is not None else 0,
                        "السلف (ج)": r_m.get("السلف (ج)") if r_m.get("السلف (ج)") is not None else 0,
                        "الإضافي (أيام / دقيقة)": r_m.get("الإضافي (أيام / دقيقة)") or "—",
                        "التأخيرات (مرات)": r_m.get("التأخيرات (مرات)") if r_m.get("التأخيرات (مرات)") is not None else 0,
                    }
                    for r_m in (det["monthly_summary_rows"] or [])
                ]
                if not leave_summary_rows:
                    leave_summary_rows = [{
                        "الشهر": "—",
                        "الإجازات (يوم)": det["total_leave_days"],
                        "المكافآت (عدد)": det["rewards_count"],
                        "الجزاءات (عدد)": det["penalties_count"],
                        "السلف (ج)": det["advances_total_amt"],
                        "الإضافي (أيام / دقيقة)": f"{det['total_ot_days']} ي / {det['total_ot_mins']} د",
                        "التأخيرات (مرات)": det["total_late_cnt"],
                    }]
                _render_kpi_centered_table(
                    leave_summary_rows,
                    ["الشهر", "الإجازات (يوم)", "المكافآت (عدد)", "الجزاءات (عدد)", "السلف (ج)", "الإضافي (أيام / دقيقة)", "التأخيرات (مرات)"],
                )

                if det["leave_details"]:
                    _render_kpi_centered_table(
                        det["leave_details"],
                        ["نوع الإجازة", "الشهر", "من", "إلى", "الأيام", "السبب"],
                    )

                if det["rewards_list"]:
                    st.markdown('<div class="kpi-rep-sec-center">تفاصيل المكافآت</div>', unsafe_allow_html=True)
                    _render_kpi_centered_table(det["rewards_list"], ["الشهر", "التاريخ", "القيمة (ج)", "السبب"])

                if det["penalties_list"]:
                    st.markdown('<div class="kpi-rep-sec-center">تفاصيل الجزاءات</div>', unsafe_allow_html=True)
                    _render_kpi_centered_table(det["penalties_list"], ["الشهر", "التاريخ", "القيمة (ج)", "السبب"])

                st.markdown('<div class="kpi-rep-sec-center">تفاصيل السلف</div>', unsafe_allow_html=True)
                if det["advances_list"]:
                    _render_kpi_centered_table(
                        det["advances_list"],
                        ["الشهر", "التاريخ", "الإجمالي (ج)", "المتبقي (ج)", "السبب"],
                    )
                else:
                    st.info("لا توجد سلف مسجلة للموظف في هذه الفترة.")

                if det["ot_list"]:
                    st.markdown('<div class="kpi-rep-sec-center">تفاصيل الوقت الإضافي</div>', unsafe_allow_html=True)
                    _render_kpi_centered_table(det["ot_list"], ["الشهر", "التاريخ", "الوقت الإضافي (دقيقة)"])

                if det["late_list"]:
                    st.markdown('<div class="kpi-rep-sec-center">تفاصيل التأخيرات</div>', unsafe_allow_html=True)
                    _render_kpi_centered_table(det["late_list"], ["الشهر", "التاريخ", "تأخير (دقيقة)"])

                emp_summary_xl: List[Tuple[str, str]] = [
                    ("الاسم", str(target_rep_emp.get("name_ar") or "")),
                    ("الرقم الوظيفي", str(target_rep_emp.get("employee_no") or "")),
                    ("الفترة", period_lbl),
                    ("الإجازات (أيام)", f"{det['total_leave_days']} (عارضة: {det['casual_days']} | اعتيادي: {det['regular_days']})"),
                    ("المكافآت (مرات)", str(det["rewards_count"])),
                    ("الجزاءات (مرات)", str(det["penalties_count"])),
                    ("السلف (ج)", f"{det['advances_total_amt']:,.2f}"),
                    ("الإضافي (أيام / دقيقة)", f"{det['total_ot_days']} يوم / {det['total_ot_mins']} دقيقة"),
                    ("التأخيرات (مرات)", str(det["total_late_cnt"])),
                ]

                _emp_print_extra = []
                if leave_summary_rows:
                    _emp_print_extra.append(('تفاصيل الإجازات', leave_summary_rows))
                if det['leave_details']:
                    _emp_print_extra.append(('بيان الإجازات التفصيلي', det['leave_details']))
                if det['rewards_list']:
                    _emp_print_extra.append(('تفاصيل المكافآت', det['rewards_list']))
                if det['penalties_list']:
                    _emp_print_extra.append(('تفاصيل الجزاءات', det['penalties_list']))
                if det['advances_list']:
                    _emp_print_extra.append(('تفاصيل السلف', det['advances_list']))
                if det['ot_list']:
                    _emp_print_extra.append(('تفاصيل الوقت الإضافي', det['ot_list']))
                if det['late_list']:
                    _emp_print_extra.append(('تفاصيل التأخيرات', det['late_list']))

                _render_printable_and_excel_actions(
                    doc_title=f"{target_rep_emp.get('name_ar')} — تقييم عن الفترة من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}",
                    table_rows=rows_data + [total_row],
                    excel_file_name=f"kpi_employee_{target_rep_emp.get('employee_no', 'emp')}.xlsx",
                    summary_rows=emp_summary_xl + [("متوسط الدرجة", f"{tot_avg_val:g} / {tot_max_val:g}"), ("النسبة المئوية", f"{_emp_avg_pct:g}%")],
                    key_suffix=f"emp_{target_rep_emp['id']}",
                    extra_sections=_emp_print_extra,
                    average_row=("الدرجة النهائية", f"متوسط الدرجة: {tot_avg_val:g} / {tot_max_val:g}  |  النسبة المئوية: {_emp_avg_pct:g}%"),
                )

        elif active_gm_tab == "rep_sen":
            seniors_only = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and str(e.get("role") or "").strip().lower() == "senior"
            ]
            if not seniors_only:
                st.info("لا يوجد سينيور مسجل في النظام حالياً.")
            else:
                sen_sel_map = {f"{s.get('name_ar')} (#{s.get('employee_no')})": s for s in seniors_only}
                picked_sen_lbl = st.selectbox("اختر السينيور", list(sen_sel_map.keys()), key="gm_rep_sen_filter_sel")
                picked_sen_obj = sen_sel_map[picked_sen_lbl]
                picked_sen_ids = get_emp_identifiers(picked_sen_obj)
                st.markdown(f"<div style='font-size:18px;font-weight:800;color:#0f4c5c;text-align:center;margin:10px 0;'>تقييم الموظفين للسينيور: {picked_sen_obj.get('name_ar') or '—'}</div>", unsafe_allow_html=True)

                rater_cols_sen: Dict[str, Dict[str, float]] = {}
                rater_counter_s = 0
                for ev in kpi_evaluations:
                    if str(ev.get("employee_id") or "") not in picked_sen_ids:
                        continue
                    lbl_e = str(ev.get("period_label") or "")
                    st_e = str(ev.get("status") or "").strip().lower()
                    if "تقييم سينيور" not in lbl_e and st_e != "peer_senior_evaluated":
                        continue
                    if "بواسطة" not in lbl_e and st_e == "peer_senior_evaluated":
                        continue
                    rater_counter_s += 1
                    r_emp = emp_by_any_id.get(str(ev.get("manager_id") or ""))
                    r_disp_name = f"موظف {rater_counter_s} ({r_emp.get('name_ar')})" if r_emp else f"موظف {rater_counter_s}"
                    sc_d = ev.get("manager_scores") or {}
                    if isinstance(sc_d, dict) and r_disp_name not in rater_cols_sen:
                        rater_cols_sen[r_disp_name] = {str(k): float(v or 0.0) for k, v in sc_d.items()}

                if not rater_cols_sen:
                    st.info(f"لا توجد تقييمات مسجلة من الموظفين للسينيور ({picked_sen_obj.get('name_ar')}) بعد.")
                else:
                    mat_s = build_peer_matrix_table(peer_q_by_target.get("senior") or [], rater_cols_sen)
                    cols_s = list(mat_s["rows"][0].keys())
                    th_s = "".join(f"<th>{c}</th>" for c in cols_s)
                    tr_s = "".join("<tr>" + "".join(f"<td>{r.get(c)}</td>" for c in cols_s) + "</tr>" for r in mat_s["rows"])
                    st.markdown(
                        "<style>"
                        ".kpi-gm-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
                        ".kpi-gm-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:10px;overflow:hidden;}"
                        ".kpi-gm-tbl th{background:#dbeafe;color:#0f172a;font-weight:800;font-size:14.5px;padding:10px 10px;border:1px solid #cbd5e1;text-align:center;}"
                        ".kpi-gm-tbl td{padding:9px 10px;border:1px solid #e2e8f0;font-size:14.5px;font-weight:800;color:#0f172a;text-align:center;}"
                        ".kpi-gm-tbl tbody tr:last-child td{background:#e2e8f0;font-size:15px;}"
                        "</style>"
                        f"<div class='kpi-gm-tbl-wrap'><table class='kpi-gm-tbl'><thead><tr>{th_s}</tr></thead><tbody>{tr_s}</tbody></table></div>",
                        unsafe_allow_html=True,
                    )
                    _render_printable_and_excel_actions(
                        doc_title=f"{picked_sen_obj.get('name_ar')} — تقييم عن الفترة من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}",
                        table_rows=mat_s["rows"],
                        excel_file_name="kpi_senior_report.xlsx",
                        summary_rows=[
                            ("السينيور", str(picked_sen_obj.get("name_ar") or "")),
                            ("الفترة", f"من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}"),
                            ("متوسط الدرجة", f"{mat_s['avg_total']:g} / {mat_s['max_total']:g}"),
                            ("النسبة المئوية", f"{mat_s['avg_pct']:g}%"),
                        ],
                        key_suffix="senior_rep",
                        average_row=("الدرجة النهائية", f"متوسط الدرجة: {mat_s['avg_total']:g} / {mat_s['max_total']:g}  |  النسبة المئوية: {mat_s['avg_pct']:g}%"),
                    )

        elif active_gm_tab == "rep_mgr":
            managers_only = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and str(e.get("role") or "").strip().lower() == "manager"
            ]
            if not managers_only:
                st.info("لا يوجد مدير مباشر مسجل في النظام حالياً.")
            else:
                mgr_sel_map = {f"{m.get('name_ar')} (#{m.get('employee_no')})": m for m in managers_only}
                picked_mgr_lbl = st.selectbox("اختر المدير المباشر", list(mgr_sel_map.keys()), key="gm_rep_mgr_filter_sel")
                picked_mgr_obj = mgr_sel_map[picked_mgr_lbl]
                picked_mgr_ids = get_emp_identifiers(picked_mgr_obj)
                st.markdown(f"<div style='font-size:18px;font-weight:800;color:#0f4c5c;text-align:center;margin:10px 0;'>تقييم الموظفين للمدير المباشر: {picked_mgr_obj.get('name_ar') or '—'}</div>", unsafe_allow_html=True)

                rater_cols_mgr: Dict[str, Dict[str, float]] = {}
                rater_counter_m = 0
                for ev in kpi_evaluations:
                    if str(ev.get("employee_id") or "") not in picked_mgr_ids:
                        continue
                    lbl_e = str(ev.get("period_label") or "")
                    st_e = str(ev.get("status") or "").strip().lower()
                    if "تقييم مدير مباشر" not in lbl_e and st_e != "peer_manager_evaluated":
                        continue
                    if "بواسطة" not in lbl_e and st_e == "peer_manager_evaluated":
                        continue
                    rater_counter_m += 1
                    r_emp = emp_by_any_id.get(str(ev.get("manager_id") or ""))
                    r_disp_name = f"موظف {rater_counter_m} ({r_emp.get('name_ar')})" if r_emp else f"موظف {rater_counter_m}"
                    sc_d = ev.get("manager_scores") or {}
                    if isinstance(sc_d, dict) and r_disp_name not in rater_cols_mgr:
                        rater_cols_mgr[r_disp_name] = {str(k): float(v or 0.0) for k, v in sc_d.items()}

                if not rater_cols_mgr:
                    st.info(f"لا توجد تقييمات مسجلة من الموظفين للمدير المباشر ({picked_mgr_obj.get('name_ar')}) بعد.")
                else:
                    mat_m = build_peer_matrix_table(peer_q_by_target.get("manager") or [], rater_cols_mgr)
                    cols_m = list(mat_m["rows"][0].keys())
                    th_m = "".join(f"<th>{c}</th>" for c in cols_m)
                    tr_m = "".join("<tr>" + "".join(f"<td>{r.get(c)}</td>" for c in cols_m) + "</tr>" for r in mat_m["rows"])
                    st.markdown(
                        "<style>"
                        ".kpi-gm-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
                        ".kpi-gm-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:10px;overflow:hidden;}"
                        ".kpi-gm-tbl th{background:#dbeafe;color:#0f172a;font-weight:800;font-size:14.5px;padding:10px 10px;border:1px solid #cbd5e1;text-align:center;}"
                        ".kpi-gm-tbl td{padding:9px 10px;border:1px solid #e2e8f0;font-size:14.5px;font-weight:800;color:#0f172a;text-align:center;}"
                        ".kpi-gm-tbl tbody tr:last-child td{background:#e2e8f0;font-size:15px;}"
                        "</style>"
                        f"<div class='kpi-gm-tbl-wrap'><table class='kpi-gm-tbl'><thead><tr>{th_m}</tr></thead><tbody>{tr_m}</tbody></table></div>",
                        unsafe_allow_html=True,
                    )
                    _render_printable_and_excel_actions(
                        doc_title=f"{picked_mgr_obj.get('name_ar')} — تقييم عن الفترة من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}",
                        table_rows=mat_m["rows"],
                        excel_file_name="kpi_manager_report.xlsx",
                        summary_rows=[
                            ("المدير المباشر", str(picked_mgr_obj.get("name_ar") or "")),
                            ("الفترة", f"من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}"),
                            ("متوسط الدرجة", f"{mat_m['avg_total']:g} / {mat_m['max_total']:g}"),
                            ("النسبة المئوية", f"{mat_m['avg_pct']:g}%"),
                        ],
                        key_suffix="manager_rep",
                        average_row=("الدرجة النهائية", f"متوسط الدرجة: {mat_m['avg_total']:g} / {mat_m['max_total']:g}  |  النسبة المئوية: {mat_m['avg_pct']:g}%"),
                    )

        elif active_gm_tab == "rep_gm":
            gm_emp_rep = next((e for e in employees if str(e.get("role") or "").strip().lower() == "general_manager"), None)
            gm_name_rep = (gm_emp_rep or {}).get("name_ar") or "المدير العام"
            st.markdown(f"<div style='font-size:18px;font-weight:800;color:#0f4c5c;text-align:center;margin:10px 0;'>{gm_name_rep}</div>", unsafe_allow_html=True)

            rater_cols_gm: Dict[str, Dict[str, float]] = {}
            rater_counter_g = 0
            for ev in kpi_evaluations:
                lbl_e = str(ev.get("period_label") or "")
                st_e = str(ev.get("status") or "").strip().lower()
                if "تقييم مدير عام" not in lbl_e and st_e != "peer_gm_evaluated":
                    continue
                rater_counter_g += 1
                r_emp = emp_by_any_id.get(str(ev.get("manager_id") or ""))
                r_disp_name = f"موظف {rater_counter_g} ({r_emp.get('name_ar')})" if r_emp else f"موظف {rater_counter_g}"
                sc_d = ev.get("manager_scores") or {}
                if isinstance(sc_d, dict) and r_disp_name not in rater_cols_gm:
                    rater_cols_gm[r_disp_name] = {str(k): float(v or 0.0) for k, v in sc_d.items()}

            if not rater_cols_gm:
                st.info("لا توجد تقييمات مسجلة من الموظفين للمدير العام بعد.")
            else:
                mat_g = build_peer_matrix_table(peer_q_by_target.get("gm") or [], rater_cols_gm)
                cols_g = list(mat_g["rows"][0].keys())
                th_g = "".join(f"<th>{c}</th>" for c in cols_g)
                tr_g = "".join("<tr>" + "".join(f"<td>{r.get(c)}</td>" for c in cols_g) + "</tr>" for r in mat_g["rows"])
                st.markdown(
                    "<style>"
                    ".kpi-gm-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
                    ".kpi-gm-tbl{width:100%;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:10px;overflow:hidden;}"
                    ".kpi-gm-tbl th{background:#dbeafe;color:#0f172a;font-weight:800;font-size:14.5px;padding:10px 10px;border:1px solid #cbd5e1;text-align:center;}"
                    ".kpi-gm-tbl td{padding:9px 10px;border:1px solid #e2e8f0;font-size:14.5px;font-weight:800;color:#0f172a;text-align:center;}"
                    ".kpi-gm-tbl tbody tr:last-child td{background:#e2e8f0;font-size:15px;}"
                    "</style>"
                    f"<div class='kpi-gm-tbl-wrap'><table class='kpi-gm-tbl'><thead><tr>{th_g}</tr></thead><tbody>{tr_g}</tbody></table></div>",
                    unsafe_allow_html=True,
                )
                _render_printable_and_excel_actions(
                    doc_title=f"{gm_name_rep} — تقييم عن الفترة من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}",
                    table_rows=mat_g["rows"],
                    excel_file_name="kpi_gm_report.xlsx",
                    summary_rows=[
                        ("الفترة", f"من {kpi_start_dt.isoformat()} إلى {kpi_end_dt.isoformat()}"),
                        ("متوسط الدرجة", f"{mat_g['avg_total']:g} / {mat_g['max_total']:g}"),
                        ("النسبة المئوية", f"{mat_g['avg_pct']:g}%"),
                    ],
                    key_suffix="gm_rep",
                    average_row=("الدرجة النهائية", f"متوسط الدرجة: {mat_g['avg_total']:g} / {mat_g['max_total']:g}  |  النسبة المئوية: {mat_g['avg_pct']:g}%"),
                )
        return

    my_ids = get_emp_identifiers(current_user)
    has_my_senior = bool(str(current_user.get("senior_id") or "").strip())
    my_mgr_id_str = str(current_user.get("direct_manager_id") or "").strip()
    my_mgr_emp = emp_by_any_id.get(my_mgr_id_str)
    mgr_is_gm = bool(my_mgr_emp and str(my_mgr_emp.get("role") or "").strip().lower() == "general_manager")

    user_sub_tab_defs: List[Tuple[str, str]] = [("self_eval", "🙋 تقييم نفسي")]
    if has_my_senior:
        user_sub_tab_defs.append(("rate_sen", "👨‍🔬 تقييم السينيور"))
    if user_role in ("senior", "manager"):
        user_sub_tab_defs.append(("rate_subs", "👥 تقييم الموظفين"))
    if not mgr_is_gm and my_mgr_emp:
        user_sub_tab_defs.append(("rate_mgr", "👔 تقييم المدير المباشر"))
    user_sub_tab_defs.append(("rate_gm", "🏢 تقييم المدير العام"))

    valid_usr_keys = [k for k, _ in user_sub_tab_defs]
    if st.session_state.get("kpi_usr_active_sub_btn") not in valid_usr_keys:
        st.session_state["kpi_usr_active_sub_btn"] = valid_usr_keys[0]

    with st.container(key="subtabs_pill_kpis_user"):
        usr_cols = st.columns(len(user_sub_tab_defs))
        for idx_ut, (ut_key, ut_lbl) in enumerate(user_sub_tab_defs):
            is_sel = st.session_state["kpi_usr_active_sub_btn"] == ut_key
            with usr_cols[idx_ut]:
                if st.button(
                    ut_lbl,
                    key=f"kpi_usr_sub_btn_{ut_key}",
                    type="primary" if is_sel else "secondary",
                ):
                    st.session_state["kpi_usr_active_sub_btn"] = ut_key
                    st.rerun()

    active_usr_tab = str(st.session_state.get("kpi_usr_active_sub_btn") or valid_usr_keys[0])

    if active_usr_tab == "self_eval":
        mapped_tab = map_job_title_to_self_tab(current_user)
        st.markdown(f"#### التقييم الذاتي — **{mapped_tab}**")

        det_self = build_full_employee_kpi_report_data(
            emp=current_user,
            start_date=kpi_start_dt,
            end_date=kpi_end_dt,
            leave_requests=leave_requests,
            attendance_logs=attendance_logs,
            penalties_rewards=penalties_rewards,
            advances=advances,
            overtime_requires_approval=ot_req_app_kpi,
        )

        def _save_self_eval(sc_map: Dict[str, float], earned_t: float, max_p: float, pct_v: float) -> None:
            auto_sum = build_employee_period_summary(
                employee=current_user,
                start_date=kpi_start_dt,
                end_date=kpi_end_dt,
                leave_requests=leave_requests,
                attendance_logs=attendance_logs,
                penalties_rewards=penalties_rewards,
                advances=advances,
                overtime_requires_approval=ot_req_app_kpi,
            )
            upsert_record(
                "kpi_evaluations",
                {
                    "employee_id": current_user["id"],
                    "manager_id": user_id,
                    "period_label": f"{period_lbl} | ذاتي ({mapped_tab})",
                    "period_start": kpi_start_dt.isoformat(),
                    "period_end": kpi_end_dt.isoformat(),
                    "self_scores": sc_map,
                    "self_percentage": pct_v,
                    "auto_summary": auto_sum,
                    "status": "submitted_by_employee",
                },
                on_conflict="employee_id,period_label",
            )
            write_audit_log(
                "kpi_evaluations",
                "save_kpi_self",
                "تقييم",
                f"حفظ تقييم ذاتي ({earned_t:g}/{max_p:g} = {pct_v:g}%) للموظف {current_user.get('name_ar')}",
                by_name=current_user.get("name_ar", ""),
                by_user_id=user_id,
            )
            st.success("✅ تم حفظ التقييم الذاتي بنجاح.")
            st.rerun()

        self_pl = f"{period_lbl} | ذاتي ({mapped_tab})"
        existing_self_ev = _has_submitted_eval(kpi_evaluations, current_user["id"], self_pl)
        if existing_self_ev:
            _render_locked_eval_card("التقييم الذاتي", period_lbl, existing_self_ev.get("self_percentage"))
        else:
            _render_slider_rating_form(
                q_items=self_q_by_tab.get(mapped_tab) or [],
                key_prefix=f"kpi_self_sl_{user_id}_{mapped_tab}",
                save_btn_label="💾 حفظ التقييم الذاتي",
                save_btn_key="save_kpi_self_btn",
                on_save_callback=_save_self_eval,
            )

        st.divider()
        st.markdown("##### 📊 السجل الآلي لفترة التقييم")
        s1, s2, s3, s4, s5, s6 = st.columns(6)
        s1.metric("الإجازات (أيام)", det_self["total_leave_days"])
        s2.metric("المكافآت (مرات)", det_self["rewards_count"])
        s3.metric("الجزاءات (مرات)", det_self["penalties_count"])
        s4.metric("السلف (ج)", f"{det_self['advances_total_amt']:,.2f}")
        s5.metric("الإضافي (أيام)", det_self["total_ot_days"])
        s6.metric("التأخيرات (مرات)", det_self["total_late_cnt"])

    elif active_usr_tab == "rate_sen" and has_my_senior:
        sen_emp = emp_by_any_id.get(str(current_user.get("senior_id") or "").strip())
        if sen_emp:
            st.markdown(f"#### تقييم السينيور: **{sen_emp.get('name_ar')}**")

            def _save_sen_eval(sc_map: Dict[str, float], _tot: float, _max: float, pct_v: float) -> None:
                upsert_record(
                    "kpi_evaluations",
                    {
                        "employee_id": sen_emp["id"],
                        "manager_id": user_id,
                        "period_label": f"{period_lbl} | تقييم سينيور بواسطة {current_user.get('name_ar')}",
                        "period_start": kpi_start_dt.isoformat(),
                        "period_end": kpi_end_dt.isoformat(),
                        "manager_scores": sc_map,
                        "manager_percentage": pct_v,
                        "status": "peer_senior_evaluated",
                    },
                    on_conflict="employee_id,period_label",
                )
                st.success("✅ تم حفظ تقييم السينيور بنجاح.")
                st.rerun()

            sen_pl = f"{period_lbl} | تقييم سينيور بواسطة {current_user.get('name_ar')}"
            existing_sen_ev = _has_submitted_eval(kpi_evaluations, sen_emp["id"], sen_pl, manager_id=user_id)
            if existing_sen_ev:
                _render_locked_eval_card(f"تقييم السينيور ({sen_emp.get('name_ar')})", period_lbl, existing_sen_ev.get("manager_percentage"))
            else:
                _render_slider_rating_form(
                    q_items=peer_q_by_target.get("senior") or [],
                    key_prefix=f"kpi_rate_sen_{user_id}_{sen_emp['id']}",
                    save_btn_label="💾 حفظ تقييم السينيور",
                    save_btn_key="save_kpi_rate_sen_btn",
                    on_save_callback=_save_sen_eval,
                )

    elif active_usr_tab == "rate_subs" and user_role in ("senior", "manager"):
        st.markdown("#### تقييم الموظفين التابعين")
        excluded_roles = {"general_manager", "chairman", "vice_chairman"}
        if user_role == "senior":
            subs_list = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and not (get_emp_identifiers(e) & my_ids)
                and str(e.get("role") or "").strip().lower() not in excluded_roles
                and str(e.get("senior_id") or "").strip() in my_ids
            ]
        else:
            subs_list = [
                e for e in employees
                if (e.get("status") or "active") == "active"
                and not (get_emp_identifiers(e) & my_ids)
                and str(e.get("role") or "").strip().lower() not in excluded_roles
                and str(e.get("direct_manager_id") or "").strip() in my_ids
            ]
        if not subs_list:
            st.info("لا يوجد موظفون تابعون لك لتقييمهم حالياً.")
        else:
            sub_map = {f"{e.get('name_ar')} (#{e.get('employee_no')})": e for e in subs_list}
            sel_sub_lbl = st.selectbox("اختر الموظف", list(sub_map.keys()), key="mgr_rate_sub_emp_sel")
            picked_sub_emp = sub_map[sel_sub_lbl]
            auto_sub_cat = map_job_title_to_self_tab(picked_sub_emp)
            st.caption(f"الموظف: **{picked_sub_emp.get('name_ar')}** — الفئة: **`{auto_sub_cat}`**")

            def _save_mgr_sub_eval(sc_map: Dict[str, float], earned_t: float, max_p: float, pct_v: float) -> None:
                role_lbl = "سينيور" if user_role == "senior" else "مدير مباشر"
                status_lbl = "peer_senior_evaluated" if user_role == "senior" else "peer_manager_evaluated"
                upsert_record(
                    "kpi_evaluations",
                    {
                        "employee_id": picked_sub_emp["id"],
                        "manager_id": user_id,
                        "period_label": f"{period_lbl} | {role_lbl} ({auto_sub_cat})",
                        "period_start": kpi_start_dt.isoformat(),
                        "period_end": kpi_end_dt.isoformat(),
                        "manager_scores": sc_map,
                        "manager_percentage": pct_v,
                        "status": status_lbl,
                    },
                    on_conflict="employee_id,period_label",
                )
                write_audit_log(
                    "kpi_evaluations",
                    "save_kpi_mgr_sub",
                    "تقييم",
                    f"تقييم {role_lbl} للموظف {picked_sub_emp.get('name_ar')} ({earned_t:g}/{max_p:g})",
                    by_name=current_user.get("name_ar", ""),
                    by_user_id=user_id,
                )
                st.success(f"✅ تم حفظ تقييم الموظف {picked_sub_emp.get('name_ar')} بنجاح.")
                st.rerun()

            _sub_role_lbl = "سينيور" if user_role == "senior" else "مدير مباشر"
            sub_pl = f"{period_lbl} | {_sub_role_lbl} ({auto_sub_cat})"
            existing_sub_ev = _has_submitted_eval(kpi_evaluations, picked_sub_emp["id"], sub_pl, manager_id=user_id)
            if existing_sub_ev:
                _render_locked_eval_card(f"تقييم الموظف ({picked_sub_emp.get('name_ar')})", period_lbl, existing_sub_ev.get("manager_percentage"))
            else:
                _render_slider_rating_form(
                    q_items=self_q_by_tab.get(auto_sub_cat) or [],
                    key_prefix=f"mgr_rate_sub_sl_{picked_sub_emp['id']}_{auto_sub_cat}",
                    save_btn_label="💾 حفظ تقييم الموظف",
                    save_btn_key=f"save_mgr_rate_sub_{picked_sub_emp['id']}",
                    on_save_callback=_save_mgr_sub_eval,
                )

    elif active_usr_tab == "rate_mgr" and (not mgr_is_gm and my_mgr_emp):
        st.markdown(f"#### تقييم المدير المباشر: **{my_mgr_emp.get('name_ar')}**")

        def _save_mgr_eval(sc_map: Dict[str, float], _tot: float, _max: float, pct_v: float) -> None:
            upsert_record(
                "kpi_evaluations",
                {
                    "employee_id": my_mgr_emp["id"],
                    "manager_id": user_id,
                    "period_label": f"{period_lbl} | تقييم مدير مباشر بواسطة {current_user.get('name_ar')}",
                    "period_start": kpi_start_dt.isoformat(),
                    "period_end": kpi_end_dt.isoformat(),
                    "manager_scores": sc_map,
                    "manager_percentage": pct_v,
                    "status": "peer_manager_evaluated",
                },
                on_conflict="employee_id,period_label",
            )
            st.success("✅ تم حفظ تقييم المدير المباشر بنجاح.")
            st.rerun()

        mgr_pl = f"{period_lbl} | تقييم مدير مباشر بواسطة {current_user.get('name_ar')}"
        existing_mgr_ev = _has_submitted_eval(kpi_evaluations, my_mgr_emp["id"], mgr_pl, manager_id=user_id)
        if existing_mgr_ev:
            _render_locked_eval_card(f"تقييم المدير المباشر ({my_mgr_emp.get('name_ar')})", period_lbl, existing_mgr_ev.get("manager_percentage"))
        else:
            _render_slider_rating_form(
                q_items=peer_q_by_target.get("manager") or [],
                key_prefix=f"kpi_rate_mgr_{user_id}_{my_mgr_emp['id']}",
                save_btn_label="💾 حفظ تقييم المدير المباشر",
                save_btn_key="save_kpi_rate_mgr_btn",
                on_save_callback=_save_mgr_eval,
            )

    elif active_usr_tab == "rate_gm":
        gm_emp = next((e for e in employees if str(e.get("role") or "").lower() == "general_manager"), None)
        gm_target_id = gm_emp["id"] if gm_emp else None
        gm_name = gm_emp.get("name_ar") if gm_emp else "المدير العام"

        st.markdown(f"#### تقييم المدير العام: **{gm_name}**")

        def _save_gm_eval(sc_map: Dict[str, float], _tot: float, _max: float, pct_v: float) -> None:
            if not gm_target_id:
                return
            upsert_record(
                "kpi_evaluations",
                {
                    "employee_id": gm_target_id,
                    "manager_id": user_id,
                    "period_label": f"{period_lbl} | تقييم مدير عام بواسطة {current_user.get('name_ar')}",
                    "period_start": kpi_start_dt.isoformat(),
                    "period_end": kpi_end_dt.isoformat(),
                    "manager_scores": sc_map,
                    "manager_percentage": pct_v,
                    "status": "peer_gm_evaluated",
                },
                on_conflict="employee_id,period_label",
            )
            st.success("✅ تم حفظ تقييم المدير العام بنجاح.")
            st.rerun()

        gm_pl = f"{period_lbl} | تقييم مدير عام بواسطة {current_user.get('name_ar')}"
        existing_gm_ev = _has_submitted_eval(kpi_evaluations, gm_target_id, gm_pl, manager_id=user_id) if gm_target_id else None
        if existing_gm_ev:
            _render_locked_eval_card(f"تقييم المدير العام ({gm_name})", period_lbl, existing_gm_ev.get("manager_percentage"))
        else:
            _render_slider_rating_form(
                q_items=peer_q_by_target.get("gm") or [],
                key_prefix=f"kpi_rate_gm_{user_id}",
                save_btn_label="💾 حفظ تقييم المدير العام",
                save_btn_key="save_kpi_rate_gm_btn",
                on_save_callback=_save_gm_eval,
            )


import base64 as _b64_logo
import os as _os_logo

_DEFAULT_LOGO_FILE = _os_logo.path.join(_os_logo.path.dirname(_os_logo.path.abspath(__file__)), "lab_logo.png")
_CUSTOM_LOGO_PERSIST_FILE = "/tmp/osama_lab_custom_logo.png"


def get_lab_logo_bytes(org_settings: Optional[Dict[str, Any]] = None) -> bytes:
    """إرجاع بايتات لوجو المعمل المخصّص إن وُجد، وإلا اللوجو الافتراضي المرفق مع النظام."""
    live_b64 = st.session_state.get("live_lab_logo_b64")
    if isinstance(live_b64, str) and live_b64.strip():
        try:
            return _b64_logo.b64decode(live_b64.strip())
        except Exception:
            pass

    eff_org = get_effective_org_state(org_settings or {})
    cfg_b64 = eff_org.get("lab_logo_b64")
    if isinstance(cfg_b64, str) and cfg_b64.strip():
        try:
            return _b64_logo.b64decode(cfg_b64.strip())
        except Exception:
            pass

    if _os_logo.path.exists(_CUSTOM_LOGO_PERSIST_FILE):
        try:
            with open(_CUSTOM_LOGO_PERSIST_FILE, "rb") as f_c:
                b_c = f_c.read()
                if b_c:
                    return b_c
        except Exception:
            pass

    if _os_logo.path.exists(_DEFAULT_LOGO_FILE):
        with open(_DEFAULT_LOGO_FILE, "rb") as f_d:
            return f_d.read()

    return b""


def get_lab_logo_data_uri(org_settings: Optional[Dict[str, Any]] = None) -> str:
    """إرجاع Data URI للوجو المعمل للاستخدام داخل عناصر HTML/CSS."""
    raw_b = get_lab_logo_bytes(org_settings)
    if not raw_b:
        return ""
    mime = "image/png"
    if raw_b[:3] == b"\xff\xd8\xff":
        mime = "image/jpeg"
    elif raw_b[:4] == b"RIFF" and raw_b[8:12] == b"WEBP":
        mime = "image/webp"
    encoded = _b64_logo.b64encode(raw_b).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def save_lab_logo_bytes(img_bytes: bytes) -> None:
    """حفظ اللوجو الجديد وتحديث الكاش والملف المؤقت وقاعدة البيانات إن أمكن."""
    if not img_bytes:
        return
    b64_str = _b64_logo.b64encode(img_bytes).decode("ascii")
    st.session_state["live_lab_logo_b64"] = b64_str
    try:
        with open(_CUSTOM_LOGO_PERSIST_FILE, "wb") as f_w:
            f_w.write(img_bytes)
    except Exception:
        pass
    try:
        save_org_settings_patch({"lab_logo_b64": b64_str})
    except Exception:
        pass
