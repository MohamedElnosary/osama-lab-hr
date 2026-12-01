from datetime import date
from typing import Any, Dict, List, Optional, Tuple
import io
import os
import pandas as pd
import streamlit as st

from db import fetch_table, insert_record, update_record, write_audit_log
from kpi_module import apply_full_rtl_styles, save_org_settings_patch
import ast as _reg_ast
from rules_engine import get_effective_permissions, parse_date_safe

import json as _reg_json

_SHARED_REG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "regulations_store_shared.json")
_TMP_REG_FILE = "/tmp/osama_lab_regulations_store.json"


def _read_shared_reg_file() -> List[Dict[str, Any]]:
    for p_item in (_SHARED_REG_FILE, _TMP_REG_FILE):
        try:
            if p_item and os.path.exists(p_item):
                with open(p_item, "r", encoding="utf-8") as f:
                    data = _reg_json.load(f)
                if isinstance(data, list) and data:
                    return [dict(x) for x in data if isinstance(x, dict)]
        except Exception:
            pass
    return []


def _write_shared_reg_file(items: List[Dict[str, Any]]) -> None:
    sanitized: List[Dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict):
            row_c = dict(it)
            eff_d = row_c.get("effective_date")
            if isinstance(eff_d, date):
                row_c["effective_date"] = eff_d.isoformat()
            sanitized.append(row_c)
    for p_item in (_SHARED_REG_FILE, _TMP_REG_FILE):
        try:
            with open(p_item, "w", encoding="utf-8") as f:
                _reg_json.dump(sanitized, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    try:
        save_org_settings_patch({"saved_regulations_list": sanitized})
    except Exception:
        pass


def _shape_ar_reg(text_val: Any) -> str:
    s = str(text_val if text_val is not None else "—")
    if not s.strip():
        return "—"
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(s))
    except Exception:
        pass

    forms = {
        "ء": ("\uFE80", "\uFE80", "\uFE80", "\uFE80"),
        "آ": ("\uFE81", "\uFE82", "\uFE81", "\uFE82"),
        "أ": ("\uFE83", "\uFE84", "\uFE83", "\uFE84"),
        "ؤ": ("\uFE85", "\uFE86", "\uFE85", "\uFE86"),
        "إ": ("\uFE87", "\uFE88", "\uFE87", "\uFE88"),
        "ئ": ("\uFE89", "\uFE8A", "\uFE8B", "\uFE8C"),
        "ا": ("\uFE8D", "\uFE8E", "\uFE8D", "\uFE8E"),
        "ب": ("\uFE8F", "\uFE90", "\uFE91", "\uFE92"),
        "ة": ("\uFE93", "\uFE94", "\uFE93", "\uFE94"),
        "ت": ("\uFE95", "\uFE96", "\uFE97", "\uFE98"),
        "ث": ("\uFE99", "\uFE9A", "\uFE9B", "\uFE9C"),
        "ج": ("\uFE9D", "\uFE9E", "\uFE9F", "\uFEA0"),
        "ح": ("\uFEA1", "\uFEA2", "\uFEA3", "\uFEA4"),
        "خ": ("\uFEA5", "\uFEA6", "\uFEA7", "\uFEA8"),
        "د": ("\uFEA9", "\uFEAA", "\uFEA9", "\uFEAA"),
        "ذ": ("\uFEAB", "\uFEAC", "\uFEAB", "\uFEAC"),
        "ر": ("\uFEAD", "\uFEAE", "\uFEAD", "\uFEAE"),
        "ز": ("\uFEAF", "\uFEB0", "\uFEAF", "\uFEB0"),
        "س": ("\uFEB1", "\uFEB2", "\uFEB3", "\uFEB4"),
        "ش": ("\uFEB5", "\uFEB6", "\uFEB7", "\uFEB8"),
        "ص": ("\uFEB9", "\uFEBA", "\uFEBB", "\uFEBC"),
        "ض": ("\uFEBD", "\uFEBE", "\uFEBF", "\uFEC0"),
        "ط": ("\uFEC1", "\uFEC2", "\uFEC3", "\uFEC4"),
        "ظ": ("\uFEC5", "\uFEC6", "\uFEC7", "\uFEC8"),
        "ع": ("\uFEC9", "\uFECA", "\uFECB", "\uFECC"),
        "غ": ("\uFECD", "\uFECE", "\uFECF", "\uFED0"),
        "ف": ("\uFED1", "\uFED2", "\uFED3", "\uFED4"),
        "ق": ("\uFED5", "\uFED6", "\uFED7", "\uFED8"),
        "ك": ("\uFED9", "\uFEDA", "\uFEDB", "\uFEDC"),
        "ل": ("\uFEDD", "\uFEDE", "\uFEDF", "\uFEE0"),
        "م": ("\uFEE1", "\uFEE2", "\uFEE3", "\uFEE4"),
        "ن": ("\uFEE5", "\uFEE6", "\uFEE7", "\uFEE8"),
        "ه": ("\uFEE9", "\uFEEA", "\uFEEB", "\uFEEC"),
        "و": ("\uFEED", "\uFEEE", "\uFEED", "\uFEEE"),
        "ى": ("\uFEEF", "\uFEF0", "\uFEEF", "\uFEF0"),
        "ي": ("\uFEF1", "\uFEF2", "\uFEF3", "\uFEF4"),
    }
    non_join_next = set("ءآأؤإادذرزوةى")
    la_ligatures = {
        "آ": ("\uFEF5", "\uFEF6"),
        "أ": ("\uFEF7", "\uFEF8"),
        "إ": ("\uFEF9", "\uFEFA"),
        "ا": ("\uFEFB", "\uFEFC"),
    }
    if not any("\u0600" <= ch <= "\u06FF" for ch in s):
        return s

    merged: List[str] = []
    i = 0
    while i < len(s):
        if s[i] == "ل" and i + 1 < len(s) and s[i + 1] in la_ligatures:
            merged.append("LA_" + s[i + 1])
            i += 2
        else:
            merged.append(s[i])
            i += 1

    shaped_chars: List[str] = []
    for idx, tok in enumerate(merged):
        prev_tok = merged[idx - 1] if idx > 0 else ""
        next_tok = merged[idx + 1] if idx + 1 < len(merged) else ""
        prev_connects = bool(
            prev_tok and (not prev_tok.startswith("LA_") and prev_tok in forms and prev_tok not in non_join_next)
        )
        next_connects = bool(next_tok and (next_tok.startswith("LA_") or next_tok in forms))
        if tok.startswith("LA_"):
            alef_ch = tok[3:]
            iso_f, fin_f = la_ligatures[alef_ch]
            shaped_chars.append(fin_f if prev_connects else iso_f)
        elif tok in forms:
            iso_f, fin_f, ini_f, med_f = forms[tok]
            can_next = next_connects and (tok not in non_join_next)
            if prev_connects and can_next:
                shaped_chars.append(med_f)
            elif prev_connects:
                shaped_chars.append(fin_f)
            elif can_next:
                shaped_chars.append(ini_f)
            else:
                shaped_chars.append(iso_f)
        else:
            shaped_chars.append(tok)

    shaped_str = "".join(shaped_chars)
    runs: List[Tuple[bool, str]] = []
    for ch in shaped_str:
        is_ltr = ("0" <= ch <= "9") or ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ch in "/.-:#"
        if runs and runs[-1][0] == is_ltr:
            runs[-1] = (is_ltr, runs[-1][1] + ch)
        else:
            runs.append((is_ltr, ch))
    return "".join((seg if is_ltr else seg[::-1]) for is_ltr, seg in reversed(runs))


def _find_reg_font() -> Tuple[Optional[str], Optional[str]]:
    try:
        candidates = [
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf"),
            ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
        ]
        for reg_p, bold_p in candidates:
            if os.path.exists(reg_p):
                return reg_p, (bold_p if os.path.exists(bold_p) else reg_p)
    except Exception:
        pass
    return None, None


def _compute_pdf_col_widths(cols_visual: List[str], total_w: float = 535.0) -> List[float]:
    if not cols_visual:
        return [total_w]
    weights: List[float] = []
    for c_lbl in cols_visual:
        low_c = str(c_lbl or "").strip()
        if "مسلسل" in low_c or low_c in ("#", "م"):
            weights.append(0.85)
        elif "مقدار" in low_c or "قيمة" in low_c or "عدد" in low_c:
            weights.append(1.55)
        elif "بند" in low_c or "بيان" in low_c or "وصف" in low_c:
            weights.append(3.8)
        else:
            weights.append(1.8)
    w_sum = sum(weights) or float(len(cols_visual))
    return [total_w * (w / w_sum) for w in weights]


def build_regulation_pdf_bytes(
    org_name: str,
    reg_title: str,
    effective_date_str: str,
    columns_rtl: List[str],
    rows_list: List[Dict[str, Any]],
) -> Optional[bytes]:
    """توليد ملف PDF للائحة محددة بجدولها المنظم."""
    reg_font_path, bold_font_path = _find_reg_font()
    if reg_font_path:
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import ParagraphStyle
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

            pdfmetrics.registerFont(TTFont("RegAr", reg_font_path))
            pdfmetrics.registerFont(TTFont("RegArBold", bold_font_path or reg_font_path))

            buf = io.BytesIO()
            doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=28, leftMargin=28, topMargin=28, bottomMargin=28)
            story: List[Any] = []

            st_title = ParagraphStyle("RegT", fontName="RegArBold", fontSize=15, leading=21, alignment=1, textColor=colors.HexColor("#0f4c5c"))
            st_sub = ParagraphStyle("RegS", fontName="RegArBold", fontSize=12, leading=18, alignment=1, textColor=colors.HexColor("#0f172a"))
            st_meta = ParagraphStyle("RegM", fontName="RegArBold", fontSize=10.5, leading=16, alignment=1, textColor=colors.HexColor("#334155"))

            story.append(Paragraph(_shape_ar_reg(org_name), st_title))
            story.append(Spacer(1, 6))
            story.append(Paragraph(_shape_ar_reg(f"لائحة: {reg_title}"), st_sub))
            story.append(Spacer(1, 4))
            story.append(Paragraph(_shape_ar_reg(f"تاريخ السريان: {effective_date_str}"), st_meta))
            story.append(Spacer(1, 12))

            cols_visual = list(reversed(columns_rtl))
            serial_col_name = columns_rtl[0] if columns_rtl else "مسلسل"
            tbl_rows = [[_shape_ar_reg(c) for c in cols_visual]]
            for r_i, r in enumerate(rows_list, start=1):
                row_vals = []
                for c in cols_visual:
                    if c == serial_col_name:
                        raw_s = str(r.get(c) or "").strip()
                        v_cell = raw_s if raw_s else str(r_i)
                    else:
                        v_cell = str(r.get(c) or "—")
                    row_vals.append(_shape_ar_reg(v_cell))
                tbl_rows.append(row_vals)

            if len(tbl_rows) == 1:
                tbl_rows.append([_shape_ar_reg("1" if c == serial_col_name else "—") for c in cols_visual])

            col_w = _compute_pdf_col_widths(cols_visual, total_w=535.0)
            t = Table(tbl_rows, colWidths=col_w, repeatRows=1)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dbeafe")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("FONTNAME", (0, 0), (-1, 0), "RegArBold"),
                ("FONTSIZE", (0, 0), (-1, 0), 10.5),
                ("FONTNAME", (0, 1), (-1, -1), "RegArBold"),
                ("FONTSIZE", (0, 1), (-1, -1), 10),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.7, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            story.append(t)
            doc.build(story)
            return buf.getvalue()
        except Exception:
            pass

    def _safe_ascii(v: Any) -> str:
        s = str(v if v is not None else "--").strip() or "--"
        out_chars: List[str] = []
        for ch in s:
            code_p = ord(ch)
            if code_p == 92:
                out_chars.append(chr(92) + chr(92))
            elif code_p == 40:
                out_chars.append(chr(92) + "(")
            elif code_p == 41:
                out_chars.append(chr(92) + ")")
            elif 32 <= code_p <= 126:
                out_chars.append(ch)
            else:
                out_chars.append("*")
        return "".join(out_chars)

    nl = chr(10)
    p_ops = [
        "0.059 0.298 0.361 rg",
        "36 775 523 36 re f",
        f"BT /F2 12 Tf 1 1 1 rg 52 789 Td (Regulation: {_safe_ascii(reg_title)} | Effective: {_safe_ascii(effective_date_str)}) Tj ET",
    ]
    cur_y = 740
    n_c = max(1, len(columns_rtl))
    cw = 523.0 / n_c
    p_ops.append("0.859 0.918 0.996 rg 0.796 0.835 0.882 RG 0.7 w")
    p_ops.append(f"36 {cur_y - 6} 523 22 re B")
    for idx_c, c_lbl in enumerate(columns_rtl):
        x_c = 36 + idx_c * cw + 5
        p_ops.append(f"BT /F2 9 Tf 0.059 0.090 0.165 rg {x_c:.1f} {cur_y} Td ({_safe_ascii(c_lbl)}) Tj ET")
    cur_y -= 22
    for r_idx, r_map in enumerate(rows_list, start=1):
        if cur_y < 60:
            break
        p_ops.append("0.973 0.980 0.988 rg" if r_idx % 2 == 0 else "1 1 1 rg")
        p_ops.append("0.886 0.910 0.941 RG 0.6 w")
        p_ops.append(f"36 {cur_y - 6} 523 20 re B")
        for idx_c, c_lbl in enumerate(columns_rtl):
            x_c = 36 + idx_c * cw + 5
            val_disp = str(r_map.get(c_lbl) or (str(r_idx) if idx_c == 0 else "--"))
            p_ops.append(f"BT /F2 8.5 Tf 0.059 0.090 0.165 rg {x_c:.1f} {cur_y} Td ({_safe_ascii(val_disp)}) Tj ET")
        cur_y -= 20

    s_bytes = nl.join(p_ops).encode("latin-1", "replace")
    objs_map: Dict[int, bytes] = {
        1: ("1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj" + nl).encode("ascii"),
        2: ("2 0 obj << /Type /Pages /Kids [5 0 R] /Count 1 >> endobj" + nl).encode("ascii"),
        3: ("3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj" + nl).encode("ascii"),
        4: ("4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj" + nl).encode("ascii"),
        5: ("5 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 6 0 R >> endobj" + nl).encode("ascii"),
        6: ("6 0 obj << /Length " + str(len(s_bytes)) + " >> stream" + nl).encode("ascii") + s_bytes + (nl + "endstream endobj" + nl).encode("ascii"),
    }
    out_buf = io.BytesIO()
    out_buf.write(("%PDF-1.4" + nl).encode("ascii"))
    offsets: Dict[int, int] = {}
    for oid in range(1, 7):
        offsets[oid] = out_buf.tell()
        out_buf.write(objs_map[oid])
    xref_pos = out_buf.tell()
    out_buf.write(("xref" + nl + "0 7" + nl).encode("ascii"))
    out_buf.write(("0000000000 65535 f " + nl).encode("ascii"))
    for oid in range(1, 7):
        out_buf.write((f"{offsets[oid]:010d} 00000 n " + nl).encode("ascii"))
    out_buf.write(("trailer << /Size 7 /Root 1 0 R >>" + nl + "startxref" + nl + str(xref_pos) + nl + "%%EOF" + nl).encode("ascii"))
    return out_buf.getvalue()


def _parse_stored_rows_and_cols(rec: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]]]:
    cols = list(rec.get("columns_rtl") or [])
    rows = list(rec.get("rows_data") or [])
    if not cols:
        summ = str(rec.get("summary_ar") or "")
        if summ.startswith("columns:"):
            parsed_c = [c.strip() for c in summ[len("columns:"):].split("|") if c.strip()]
            if parsed_c:
                cols = parsed_c
    if not cols:
        cols = ["مسلسل", "البند", "المقدار"]
    if not rows and rec.get("content_ar"):
        try:
            raw_parsed = _reg_ast.literal_eval(str(rec.get("content_ar")))
            if isinstance(raw_parsed, list):
                rows = [dict(x) for x in raw_parsed if isinstance(x, dict)]
        except Exception:
            pass
    return cols, rows


def _load_saved_regulations_safe(org_settings: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    merged_list: List[Dict[str, Any]] = []
    seen_uids = set()
    seen_titles = set()

    def _add_candidate(raw_item: Dict[str, Any], prefix: str, idx_num: int) -> None:
        item = dict(raw_item)
        cols_p, rows_p = _parse_stored_rows_and_cols(item)
        item["columns_rtl"] = cols_p
        item["rows_data"] = rows_p
        tit = str(item.get("title_ar") or "").strip()
        uid = str(item.get("_reg_uid") or item.get("id") or f"{prefix}_{idx_num}_{tit}").strip()
        item["_reg_uid"] = uid
        if item.get("active") is None:
            item["active"] = True
        else:
            item["active"] = bool(item["active"])

        if uid and uid in seen_uids:
            return
        if tit and tit in seen_titles:
            return
        merged_list.append(item)
        if uid:
            seen_uids.add(uid)
        if tit:
            seen_titles.add(tit)

    if isinstance(st.session_state.get("local_regulations_store"), list):
        for i_l, r_l in enumerate(st.session_state["local_regulations_store"]):
            if isinstance(r_l, dict):
                _add_candidate(r_l, "local", i_l)

    for i_s, r_s in enumerate(_read_shared_reg_file()):
        _add_candidate(r_s, "shared", i_s)

    try:
        db_regs = fetch_table("regulations", order_by="created_at", desc=True, limit=500)
        for i_d, r_d in enumerate(db_regs):
            if isinstance(r_d, dict):
                _add_candidate(r_d, "db", i_d)
    except Exception:
        pass

    if isinstance(org_settings, dict):
        org_regs = org_settings.get("saved_regulations_list")
        if isinstance(org_regs, list):
            for i_o, r_o in enumerate(org_regs):
                if isinstance(r_o, dict):
                    _add_candidate(r_o, "org", i_o)

    return merged_list


def _get_col_width_pct(col_name: str, total_cols: int) -> str:
    c_s = str(col_name or "").strip()
    if "مسلسل" in c_s or c_s in ("#", "م"):
        return "11%"
    if "مقدار" in c_s or "قيمة" in c_s or "عدد" in c_s:
        return "22%"
    if "بند" in c_s or "بيان" in c_s or "وصف" in c_s:
        return "47%"
    return f"{max(12, int(65 / max(1, total_cols)))}%"


def _render_reg_html_table(rows_list: List[Dict[str, Any]], cols_rtl: List[str]) -> None:
    serial_col = cols_rtl[0] if cols_rtl else "مسلسل"
    th_html = "".join(
        f"<th style='width:{_get_col_width_pct(c, len(cols_rtl))};'>{c}</th>"
        for c in cols_rtl
    )
    body_tr: List[str] = []
    for r_idx, r in enumerate(rows_list, start=1):
        tds = []
        for c in cols_rtl:
            if c == serial_col:
                raw_s = str(r.get(c) or "").strip()
                disp = raw_s if raw_s else str(r_idx)
            else:
                val = r.get(c)
                disp = "—" if val is None or str(val).strip() == "" else str(val)
            tds.append(f"<td style='width:{_get_col_width_pct(c, len(cols_rtl))};'>{disp}</td>")
        body_tr.append(f"<tr>{''.join(tds)}</tr>")

    html_out = (
        "<style>"
        ".reg-tbl-wrap{width:100%;overflow-x:auto;direction:rtl;margin:8px 0 14px 0;}"
        ".reg-tbl{width:100%;table-layout:fixed;border-collapse:collapse;direction:rtl;font-family:'Cairo',sans-serif;background:#ffffff;border-radius:8px;overflow:hidden;}"
        ".reg-tbl th{background:#dbeafe;color:#0f172a;font-weight:800 !important;font-size:14.5px !important;padding:10px 8px;border:1px solid #cbd5e1;text-align:center !important;}"
        ".reg-tbl td{padding:9px 8px;border:1px solid #e2e8f0;font-size:14px !important;font-weight:800;color:#0f172a;text-align:center !important;word-break:break-word;}"
        ".reg-tbl tbody tr:nth-child(even) td{background:#f8fafc;}"
        "</style>"
        f"<div class='reg-tbl-wrap'><table class='reg-tbl'><thead><tr>{th_html}</tr></thead><tbody>{''.join(body_tr)}</tbody></table></div>"
    )
    st.markdown(html_out, unsafe_allow_html=True)


def render_regulations_module(
    current_user: Dict[str, Any],
    org_settings: Dict[str, Any],
) -> None:
    apply_full_rtl_styles()
    perms = get_effective_permissions(current_user)
    user_role = (current_user.get("role") or "employee").strip().lower()
    user_id = str(current_user.get("id") or "")

    can_manage_reg = (str(current_user.get("role") or "").strip().lower() == "general_manager") and not perms.get("is_monitor_only")

    org_name = str(org_settings.get("org_name") or "معامل ا.د أسامة عبد المتعال منصور").strip()

    st.markdown(
        """
        <style>
            .reg-lbl-bold-center {
                font-size: 14.5px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 8px 0 4px 0 !important;
            }
            .reg-sec-bold-center {
                font-size: 16.5px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 14px 0 8px 0 !important;
            }
            .reg-saved-card-title {
                font-size: 16px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                width: 100% !important;
                display: block !important;
                margin: 4px 0 6px 0 !important;
            }
            .reg-center-box input,
            .reg-center-box textarea,
            .reg-center-box [data-testid="stDateInput"] input {
                text-align: center !important;
                font-weight: 800 !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    if "reg_cols_list" not in st.session_state:
        st.session_state["reg_cols_list"] = ["مسلسل", "البند", "المقدار"]
    if "reg_draft_rows" not in st.session_state:
        st.session_state["reg_draft_rows"] = []
    if "reg_editing_uid" not in st.session_state:
        st.session_state["reg_editing_uid"] = None
    if "reg_form_version" not in st.session_state:
        st.session_state["reg_form_version"] = 0

    # تطبيق القيم المعلقة قبل إنشاء عناصر الإدخال لتجنب StreamlitWidgetAlreadyInstantiatedError
    if "reg_pending_title" in st.session_state:
        st.session_state["reg_main_title_inp"] = st.session_state.pop("reg_pending_title")
    if "reg_pending_eff_dt" in st.session_state:
        st.session_state["reg_main_eff_date_inp"] = st.session_state.pop("reg_pending_eff_dt")

    saved_regs = _load_saved_regulations_safe(org_settings)

    if not can_manage_reg:
        st.markdown('<div class="reg-sec-bold-center">لوائح المعمل</div>', unsafe_allow_html=True)
        emp_visible_regs = [
            r for r in saved_regs
            if bool(r.get("active", True)) and bool(r.get("is_active_reg", True))
        ]
        if not emp_visible_regs:
            st.info("لا توجد لوائح نشطة متاحة للتحميل حالياً.")
            return

        for idx_r, reg_item in enumerate(emp_visible_regs):
            r_title = str(reg_item.get("title_ar") or f"لائحة #{idx_r + 1}").strip()
            r_eff_d = parse_date_safe(reg_item.get("effective_date"))
            r_eff_str = r_eff_d.strftime("%d/%m/%Y") if r_eff_d else str(reg_item.get("effective_date") or "—")
            r_cols, r_rows = _parse_stored_rows_and_cols(reg_item)

            with st.container(border=True):
                st.markdown(f'<div class="reg-saved-card-title">{r_title}</div>', unsafe_allow_html=True)
                st.caption(f"تاريخ السريان: {r_eff_str}")
                if r_rows:
                    _render_reg_html_table(r_rows, r_cols)
                pdf_b = build_regulation_pdf_bytes(org_name, r_title, r_eff_str, r_cols, r_rows)
                if pdf_b:
                    _, d_mid, _ = st.columns([1.5, 2.0, 1.5])
                    with d_mid:
                        st.download_button(
                            "تحميل اللائحة",
                            data=pdf_b,
                            file_name=f"regulation_{idx_r + 1}.pdf",
                            mime="application/pdf",
                            type="primary",
                            use_container_width=True,
                            key=f"emp_dl_reg_pdf_{idx_r}",
                        )
        return

    st.markdown('<div class="reg-center-box">', unsafe_allow_html=True)

    # صف اسم اللائحة وتاريخ السريان (كلاهما بخط بولد وفي منتصف البوكس)
    top_c1, top_c2 = st.columns([2.4, 1.2])
    with top_c1:
        st.markdown('<div class="reg-lbl-bold-center">اسم اللائحة</div>', unsafe_allow_html=True)
        reg_title_val = st.text_input(
            "اسم اللائحة",
            key="reg_main_title_inp",
            placeholder="اكتب اسم اللائحة هنا",
            label_visibility="collapsed",
        )
    with top_c2:
        st.markdown('<div class="reg-lbl-bold-center">تاريخ السريان</div>', unsafe_allow_html=True)
        reg_eff_dt = st.date_input(
            "تاريخ السريان",
            key="reg_main_eff_date_inp",
            label_visibility="collapsed",
        )

    st.divider()

    # صف إدراج عمود جديد وحذف عمود من الجدول
    cur_cols: List[str] = list(st.session_state["reg_cols_list"])
    f_ver = int(st.session_state.get("reg_form_version") or 0)

    col_add_box, col_del_box = st.columns([1.4, 1.2])
    with col_add_box:
        st.markdown('<div class="reg-lbl-bold-center">إضافة عمود</div>', unsafe_allow_html=True)
        ac1, ac2 = st.columns([2.2, 1.0])
        with ac1:
            new_col_name = st.text_input(
                "إضافة عمود جديد للجدول",
                key=f"reg_new_col_name_inp_{f_ver}",
                placeholder="مثال: ملاحظات",
                label_visibility="collapsed",
            )
        with ac2:
            if st.button("+ إدراج عمود", key="reg_insert_col_btn", use_container_width=True):
                clean_new_c = str(new_col_name or "").strip()
                if clean_new_c and clean_new_c not in cur_cols:
                    cur_cols.append(clean_new_c)
                    st.session_state["reg_cols_list"] = cur_cols
                    for r_item in st.session_state["reg_draft_rows"]:
                        r_item.setdefault(clean_new_c, "")
                    st.session_state["reg_form_version"] = f_ver + 1
                    st.rerun()

    with col_del_box:
        st.markdown('<div class="reg-lbl-bold-center">حذف عمود</div>', unsafe_allow_html=True)
        removable_cols = [c for idx_c, c in enumerate(cur_cols) if idx_c > 0]
        if removable_cols:
            dc1, dc2 = st.columns([2.2, 1.0])
            with dc1:
                col_to_del = st.selectbox(
                    "اختر العمود لحذفه",
                    removable_cols,
                    key=f"reg_del_col_sel_{f_ver}",
                    label_visibility="collapsed",
                )
            with dc2:
                if st.button("🗑️ حذف عمود", key="reg_del_col_btn", use_container_width=True):
                    if col_to_del in cur_cols:
                        cur_cols.remove(col_to_del)
                        st.session_state["reg_cols_list"] = cur_cols
                        for r_item in st.session_state["reg_draft_rows"]:
                            r_item.pop(col_to_del, None)
                        st.session_state["reg_form_version"] = f_ver + 1
                        st.rerun()
        else:
            st.caption("لا توجد أعمدة إضافية قابلة للحذف.")

    # الجدول التفاعلي الملوّن: تعديل مباشر لأي خلية (مسلسل، البند، المقدار، أو أي عمود) بالضغط و Enter
    active_cols: List[str] = list(st.session_state["reg_cols_list"])
    serial_col_name = active_cols[0] if active_cols else "مسلسل"
    draft_rows: List[Dict[str, Any]] = list(st.session_state["reg_draft_rows"])

    seed_df_rows: List[Dict[str, str]] = []
    for r_idx, r_dict in enumerate(draft_rows, start=1):
        row_entry: Dict[str, str] = {}
        for c_name in active_cols:
            if c_name == serial_col_name:
                raw_s = str(r_dict.get(c_name) or "").strip()
                row_entry[c_name] = raw_s if raw_s else str(r_idx)
            else:
                row_entry[c_name] = str(r_dict.get(c_name) or "").strip()
        seed_df_rows.append(row_entry)

    df_editor_seed = pd.DataFrame(seed_df_rows, columns=active_cols) if seed_df_rows else pd.DataFrame(columns=active_cols)

    col_cfg_map: Dict[str, Any] = {}
    for c_name in active_cols:
        low_c = str(c_name or "").strip()
        if c_name == serial_col_name or "مسلسل" in low_c:
            col_cfg_map[c_name] = st.column_config.TextColumn(c_name, width="small")
        elif "بند" in low_c or "بيان" in low_c or "وصف" in low_c:
            col_cfg_map[c_name] = st.column_config.TextColumn(c_name, width="large")
        else:
            col_cfg_map[c_name] = st.column_config.TextColumn(c_name, width="medium")

    edited_df = st.data_editor(
        df_editor_seed,
        column_config=col_cfg_map,
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        key=f"reg_colored_table_editor_{f_ver}",
    )

    if edited_df is not None:
        synced_rows: List[Dict[str, Any]] = []
        for idx_ed, ed_r in edited_df.iterrows():
            r_obj: Dict[str, Any] = {}
            for c_name in active_cols:
                val_raw = ed_r.get(c_name, "")
                if pd.isna(val_raw):
                    val_str = ""
                else:
                    val_str = str(val_raw).strip()
                if c_name == serial_col_name and not val_str:
                    val_str = str(int(idx_ed) + 1)
                r_obj[c_name] = val_str
            synced_rows.append(r_obj)
        st.session_state["reg_draft_rows"] = synced_rows

    # إدخال بند جديد داخل الجدول (المسلسل تلقائي، والبند يأخذ العرض الأكبر، والمقدار أصغر)
    non_serial_cols = [c for c in active_cols if c != serial_col_name]
    next_serial_num = str(len(st.session_state["reg_draft_rows"]) + 1)

    st.markdown('<div class="reg-lbl-bold-center">إضافة بند جديد إلى الجدول</div>', unsafe_allow_html=True)
    with st.form(f"reg_add_item_row_form_{f_ver}", clear_on_submit=True):
        entered_vals: Dict[str, str] = {}
        if non_serial_cols:
            ratios: List[float] = []
            for cn in non_serial_cols:
                low_cn = str(cn or "").strip()
                if "بند" in low_cn or "بيان" in low_cn or "وصف" in low_cn:
                    ratios.append(3.8)
                elif "مقدار" in low_cn or "قيمة" in low_cn:
                    ratios.append(1.4)
                else:
                    ratios.append(1.6)
            row_cols_ui = st.columns(ratios)
            for idx_ac, c_nm in enumerate(non_serial_cols):
                with row_cols_ui[idx_ac]:
                    st.markdown(f'<div class="reg-lbl-bold-center">{c_nm}</div>', unsafe_allow_html=True)
                    entered_vals[c_nm] = st.text_input(
                        c_nm,
                        key=f"reg_row_inp_{f_ver}_{c_nm}",
                        label_visibility="collapsed",
                    )

        _, mid_add_row_col, _ = st.columns([1.5, 2.0, 1.5])
        with mid_add_row_col:
            add_row_clicked = st.form_submit_button("➕ إضافة بند للجدول", use_container_width=True)

        if add_row_clicked:
            new_row_obj: Dict[str, Any] = {serial_col_name: next_serial_num}
            for c_nm in non_serial_cols:
                new_row_obj[c_nm] = str(entered_vals.get(c_nm) or "").strip()
            st.session_state["reg_draft_rows"].append(new_row_obj)
            st.session_state["reg_form_version"] = f_ver + 1
            st.rerun()

    # زر حفظ اللائحة الرئيسي
    _, mid_save_col, _ = st.columns([1.5, 2.0, 1.5])
    with mid_save_col:
        save_reg_clicked = st.button("💾 حفظ اللائحة", type="primary", key="reg_save_main_btn", use_container_width=True)

    if save_reg_clicked:
        clean_title = str(reg_title_val or "").strip()
        if not clean_title:
            st.error("❌ يرجى كتابة اسم اللائحة أولاً.")
        else:
            populated_rows = [
                r for r in st.session_state["reg_draft_rows"]
                if any(str(r.get(c) or "").strip() for c in non_serial_cols) or str(r.get(serial_col_name) or "").strip()
            ]
            for r_i, r_o in enumerate(populated_rows, start=1):
                if not str(r_o.get(serial_col_name) or "").strip():
                    r_o[serial_col_name] = str(r_i)

            editing_uid = st.session_state.get("reg_editing_uid")
            reg_uid_final = str(editing_uid) if editing_uid else f"reg_{len(saved_regs) + 1}_{clean_title}"

            new_reg_record: Dict[str, Any] = {
                "_reg_uid": reg_uid_final,
                "title_ar": clean_title,
                "effective_date": reg_eff_dt.isoformat(),
                "columns_rtl": list(active_cols),
                "rows_data": populated_rows,
                "created_by": user_id,
            }

            if "local_regulations_store" not in st.session_state or not isinstance(st.session_state["local_regulations_store"], list):
                st.session_state["local_regulations_store"] = []

            replaced_in_local = False
            if editing_uid:
                for idx_l, item_l in enumerate(st.session_state["local_regulations_store"]):
                    if str(item_l.get("_reg_uid") or "") == str(editing_uid) or str(item_l.get("title_ar") or "").strip() == clean_title:
                        if item_l.get("id"):
                            new_reg_record["id"] = item_l["id"]
                        st.session_state["local_regulations_store"][idx_l] = new_reg_record
                        _write_shared_reg_file(st.session_state["local_regulations_store"])
                        replaced_in_local = True
                        break
            if not replaced_in_local:
                st.session_state["local_regulations_store"].insert(0, new_reg_record)
            _write_shared_reg_file(st.session_state["local_regulations_store"])

            st.session_state["reg_editing_uid"] = None

            try:
                db_payload = {
                    "title_ar": clean_title,
                    "category_ar": "لائحة المعمل",
                    "effective_date": reg_eff_dt.isoformat(),
                    "summary_ar": f"columns:{'|'.join(active_cols)}",
                    "content_ar": str(populated_rows),
                    "active": True,
                    "created_by": user_id,
                }
                if new_reg_record.get("id"):
                    update_record("regulations", new_reg_record["id"], db_payload)
                else:
                    insert_record("regulations", db_payload)
            except Exception:
                pass

            write_audit_log(
                "regulations",
                "save_regulation",
                "حفظ",
                f"حفظ لائحة ({clean_title}) بتاريخ سريان {reg_eff_dt.isoformat()}",
                by_name=current_user.get("name_ar", ""),
                by_user_id=user_id,
            )

            st.session_state["reg_draft_rows"] = []
            st.session_state["reg_cols_list"] = ["مسلسل", "البند", "المقدار"]
            st.session_state["reg_pending_title"] = ""
            st.session_state["reg_pending_eff_dt"] = date.today()
            st.session_state["reg_form_version"] = f_ver + 1
            st.success(f"✅ تم حفظ اللائحة ({clean_title}).")
            st.rerun()

    st.markdown("</div>", unsafe_allow_html=True)

    # عرض اللوائح المحفوظة أسفل الشاشة مع زري (تعديل اللائحة) و (تحميل اللائحة)
    st.divider()
    st.markdown('<div class="reg-sec-bold-center">اللوائح المحفوظة</div>', unsafe_allow_html=True)
    all_saved_now = _load_saved_regulations_safe(org_settings)

    if not all_saved_now:
        st.info("لم يتم حفظ أي لوائح بعد.")
    else:
        for idx_s, reg_rec in enumerate(all_saved_now):
            r_uid_s = str(reg_rec.get("_reg_uid") or reg_rec.get("id") or f"reg_idx_{idx_s}")
            r_title_s = str(reg_rec.get("title_ar") or f"لائحة #{idx_s + 1}").strip()
            r_dt_obj = parse_date_safe(reg_rec.get("effective_date"))
            r_dt_txt = r_dt_obj.strftime("%d/%m/%Y") if r_dt_obj else str(reg_rec.get("effective_date") or "—")
            r_cols_s, r_rows_s = _parse_stored_rows_and_cols(reg_rec)

            with st.container(border=True):
                st.markdown(f'<div class="reg-saved-card-title">{r_title_s}</div>', unsafe_allow_html=True)
                st.caption(f"تاريخ السريان: {r_dt_txt}")
                if r_rows_s:
                    _render_reg_html_table(r_rows_s, r_cols_s)

                pdf_bytes_s = build_regulation_pdf_bytes(org_name, r_title_s, r_dt_txt, r_cols_s, r_rows_s)
                cur_act_flag = bool(reg_rec.get("active", True))
                act_c1, act_c2, act_c3 = st.columns([1.4, 1.3, 1.3])
                with act_c1:
                    if pdf_bytes_s:
                        st.download_button(
                            "تحميل اللائحة",
                            data=pdf_bytes_s,
                            file_name=f"regulation_{idx_s + 1}.pdf",
                            mime="application/pdf",
                            type="primary",
                            use_container_width=True,
                            key=f"reg_dl_pdf_btn_{idx_s}_{r_uid_s}",
                        )
                with act_c2:
                    new_act_flag = st.checkbox(
                        "نشط (ظاهر للموظفين)",
                        value=cur_act_flag,
                        key=f"reg_active_chk_{idx_s}_{r_uid_s}",
                    )
                    if new_act_flag != cur_act_flag:
                        if not isinstance(st.session_state.get("local_regulations_store"), list):
                            st.session_state["local_regulations_store"] = list(all_saved_now)
                        updated_store_list: List[Dict[str, Any]] = []
                        found_u = False
                        for item_s in st.session_state["local_regulations_store"]:
                            c_item = dict(item_s)
                            if str(c_item.get("_reg_uid") or c_item.get("id") or "") == r_uid_s or str(c_item.get("title_ar") or "").strip() == r_title_s:
                                c_item["_reg_uid"] = r_uid_s
                                c_item["active"] = new_act_flag
                                updated_store_list.append(c_item)
                                found_u = True
                            else:
                                updated_store_list.append(c_item)
                        if not found_u:
                            rec_new_st = dict(reg_rec)
                            rec_new_st["_reg_uid"] = r_uid_s
                            rec_new_st["active"] = new_act_flag
                            updated_store_list.append(rec_new_st)
                        st.session_state["local_regulations_store"] = updated_store_list
                        _write_shared_reg_file(updated_store_list)
                        try:
                            if reg_rec.get("id"):
                                update_record("regulations", reg_rec["id"], {"active": new_act_flag})
                        except Exception:
                            pass
                        st.rerun()
                with act_c3:
                    if st.button("تعديل اللائحة", key=f"reg_edit_after_chk_{idx_s}_{r_uid_s}", use_container_width=True):
                        if not isinstance(st.session_state.get("local_regulations_store"), list):
                            st.session_state["local_regulations_store"] = list(all_saved_now)
                        if not any(str(x.get("_reg_uid") or "") == r_uid_s for x in st.session_state["local_regulations_store"]):
                            rec_copy = dict(reg_rec)
                            rec_copy["_reg_uid"] = r_uid_s
                            rec_copy["columns_rtl"] = list(r_cols_s)
                            rec_copy["rows_data"] = [dict(x) for x in r_rows_s]
                            st.session_state["local_regulations_store"].append(rec_copy)
                        st.session_state["reg_editing_uid"] = r_uid_s
                        st.session_state["reg_cols_list"] = list(r_cols_s)
                        st.session_state["reg_draft_rows"] = [dict(x) for x in r_rows_s]
                        st.session_state["reg_pending_title"] = r_title_s
                        st.session_state["reg_pending_eff_dt"] = r_dt_obj or date.today()
                        st.session_state["reg_form_version"] = int(st.session_state.get("reg_form_version") or 0) + 1
                        st.rerun()
