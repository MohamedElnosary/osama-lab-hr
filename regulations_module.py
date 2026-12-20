from datetime import date, datetime
from typing import Any, Dict, List, Optional
import base64
import json
import os
import streamlit as st

from db import fetch_table, write_audit_log
from kpi_module import apply_full_rtl_styles, get_effective_org_state, save_org_settings_patch

_PDF_REGS_CACHE_FILE = "/tmp/osama_lab_pdf_regulations.json"


def _load_pdf_regs_cache() -> List[Dict[str, Any]]:
    """استرجاع اللوائح المرفقة (PDF) من audit_log ثم دمج الكاش المحلي مع دعم الحذف."""
    by_id: Dict[str, Dict[str, Any]] = {}
    deleted_ids = set()

    # 1) قراءة من audit_log (الأكثر ثباتاً بعد Reboot)
    try:
        logs = fetch_table("audit_log", order_by="created_at", desc=True, limit=1000)
        for row in reversed(logs or []):
            if not isinstance(row, dict):
                continue
            action = str(row.get("action") or "").strip()
            raw = str(row.get("details") or "").strip()
            if action == "delete_pdf_regulation" and raw:
                deleted_ids.add(raw)
                by_id.pop(raw, None)
                continue
            if action != "save_pdf_regulation" or not raw.startswith("{"):
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if isinstance(obj, dict):
                rid = str(obj.get("id") or "").strip()
                if rid and rid not in deleted_ids:
                    by_id[rid] = obj
    except Exception:
        pass

    # 2) دمج الكاش المحلي إن وُجد (لا يعيد المحذوف)
    try:
        if os.path.exists(_PDF_REGS_CACHE_FILE):
            with open(_PDF_REGS_CACHE_FILE, "r", encoding="utf-8") as f:
                local_data = json.load(f)
            if isinstance(local_data, list):
                for obj in local_data:
                    if isinstance(obj, dict):
                        rid = str(obj.get("id") or "").strip()
                        if rid and rid not in deleted_ids and rid not in by_id:
                            by_id[rid] = obj
    except Exception:
        pass

    items = list(by_id.values())
    items.sort(key=lambda x: str(x.get("uploaded_at") or ""), reverse=True)
    return items


def _save_pdf_regulation(rec: Dict[str, Any]) -> None:
    current = _load_pdf_regs_cache()
    filtered = [x for x in current if str(x.get("id") or "") != str(rec.get("id") or "")]
    filtered.insert(0, rec)

    try:
        with open(_PDF_REGS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(filtered, f, ensure_ascii=False)
    except Exception:
        pass

    try:
        write_audit_log(
            "regulations",
            "save_pdf_regulation",
            "إرفاق PDF",
            json.dumps(rec, ensure_ascii=False),
            by_name=str(rec.get("uploaded_by") or ""),
        )
    except Exception:
        pass

    try:
        save_org_settings_patch({"pdf_regulations_count": len(filtered)})
    except Exception:
        pass


def _delete_pdf_regulation(reg_id: str, actor_name: str = "") -> None:
    current = _load_pdf_regs_cache()
    filtered = [x for x in current if str(x.get("id") or "") != str(reg_id)]

    try:
        with open(_PDF_REGS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(filtered, f, ensure_ascii=False)
    except Exception:
        pass

    try:
        write_audit_log(
            "regulations",
            "delete_pdf_regulation",
            "حذف PDF",
            str(reg_id),
            by_name=str(actor_name or ""),
        )
    except Exception:
        pass


def render_regulations_module(
    current_user: Dict[str, Any],
    org_settings: Optional[Dict[str, Any]] = None,
) -> None:
    apply_full_rtl_styles()
    _ = get_effective_org_state(org_settings or {})

    role = str(current_user.get("role") or "employee").strip().lower()
    can_manage = role in ("general_manager", "vice_chairman")

    st.markdown(
        """
        <style>
            .reg-title-center {
                font-size: 18px !important;
                font-weight: 800 !important;
                color: #0f4c5c !important;
                text-align: center !important;
                margin: 4px 0 14px 0 !important;
            }
            .reg-card-title {
                font-size: 16px !important;
                font-weight: 800 !important;
                color: #0f172a !important;
                margin-bottom: 4px !important;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown('<div class="reg-title-center">📜 لوائح المعمل (PDF)</div>', unsafe_allow_html=True)

    if can_manage:
        with st.expander("📎 إرفاق لائحة PDF جديدة", expanded=False):
            with st.form("upload_pdf_regulation_form", clear_on_submit=True):
                c1, c2 = st.columns([2.2, 1.2])
                with c1:
                    reg_title = st.text_input("اسم اللائحة", placeholder="مثال: لائحة الإجازات")
                with c2:
                    eff_date = st.date_input("تاريخ السريان", value=date.today())

                pdf_file = st.file_uploader("اختر ملف اللائحة (PDF)", type=["pdf"])
                submitted = st.form_submit_button(
                    "💾 حفظ وإرفاق اللائحة",
                    type="primary",
                    use_container_width=True,
                )

                if submitted:
                    clean_title = str(reg_title or "").strip()
                    if not clean_title:
                        st.error("يرجى إدخال اسم اللائحة.")
                    elif pdf_file is None:
                        st.error("يرجى اختيار ملف PDF.")
                    else:
                        raw_bytes = pdf_file.getvalue()
                        rec = {
                            "id": f"reg_pdf_{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}",
                            "title": clean_title,
                            "effective_date": eff_date.isoformat(),
                            "filename": pdf_file.name,
                            "pdf_b64": base64.b64encode(raw_bytes).decode("ascii"),
                            "uploaded_by": str(current_user.get("name_ar") or ""),
                            "uploaded_at": datetime.utcnow().isoformat() + "Z",
                        }
                        _save_pdf_regulation(rec)
                        st.success(f"✅ تم إرفاق ({clean_title}) بنجاح.")
                        st.rerun()

    regs = _load_pdf_regs_cache()
    if not regs:
        st.info("لا توجد لوائح PDF مرفقة حالياً.")
        return

    for idx, r in enumerate(regs, start=1):
        rid = str(r.get("id") or f"idx_{idx}")
        title = str(r.get("title") or f"لائحة {idx}")
        eff = str(r.get("effective_date") or "—")
        fname = str(r.get("filename") or "regulation.pdf")
        b64_data = str(r.get("pdf_b64") or "")

        with st.container(border=True):
            if can_manage:
                col_info, col_dl, col_del = st.columns([3.6, 1.2, 1.0])
            else:
                col_info, col_dl = st.columns([4.4, 1.4])
                col_del = None

            with col_info:
                st.markdown(f'<div class="reg-card-title">{idx}. {title}</div>', unsafe_allow_html=True)
                st.caption(f"تاريخ السريان: {eff} | الملف: {fname}")

            with col_dl:
                if b64_data:
                    try:
                        pdf_bytes = base64.b64decode(b64_data)
                        st.download_button(
                            "📥 تحميل PDF",
                            data=pdf_bytes,
                            file_name=fname if fname.lower().endswith(".pdf") else f"{title}.pdf",
                            mime="application/pdf",
                            key=f"dl_reg_pdf_{rid}_{idx}",
                            use_container_width=True,
                        )
                    except Exception:
                        st.warning("خطأ بالملف")

            if can_manage and col_del is not None:
                with col_del:
                    if st.button("🗑️ حذف", key=f"del_reg_pdf_{rid}_{idx}", use_container_width=True):
                        _delete_pdf_regulation(rid, actor_name=str(current_user.get("name_ar") or ""))
                        st.success(f"تم حذف ({title}).")
                        st.rerun()
