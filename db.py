from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional
import streamlit as st
from supabase import Client, create_client


def _clean_supabase_url(raw_url: str) -> str:
    """تنظيف رابط Supabase لضمان خلوه من مسارات REST الإضافية."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if "/rest/v1" in cleaned:
        cleaned = cleaned.split("/rest/v1")[0].rstrip("/")
    return cleaned


@st.cache_resource
def get_supabase_client() -> Client:
    """إنشاء عميل اتصال بـ Supabase باستخدام Streamlit Secrets مع التخزين المؤقت."""
    url = _clean_supabase_url(st.secrets.get("SUPABASE_URL", ""))
    key = (st.secrets.get("SUPABASE_KEY", "") or "").strip()
    if not url or not key:
        raise RuntimeError(
            "يرجى ضبط SUPABASE_URL و SUPABASE_KEY داخل إعدادات Secrets في Streamlit."
        )
    return create_client(url, key)


def get_storage_bucket() -> str:
    """إرجاع اسم حاوية المرفقات في Supabase Storage."""
    bucket = (st.secrets.get("SUPABASE_STORAGE_BUCKET", "hr-attachments") or "").strip()
    return bucket or "hr-attachments"


@st.cache_data(ttl=60, show_spinner=False)
def fetch_table(
    table_name: str,
    columns: str = "*",
    order_by: Optional[str] = None,
    desc: bool = False,
    limit: int = 2000,
) -> List[Dict[str, Any]]:
    """قراءة بيانات جدول من Supabase مع دعم حتى 1,000+ موظف وسجلات كثيفة."""
    client = get_supabase_client()
    query = client.table(table_name).select(columns).limit(limit)
    if order_by:
        query = query.order(order_by, desc=desc)
    response = query.execute()
    return response.data or []


def clear_data_cache() -> None:
    """مسح الكاش المؤقت بعد أي عملية إضافة أو تعديل أو حذف."""
    st.cache_data.clear()


def _extract_missing_column(err_text: str) -> Optional[str]:
    """استخراج اسم العمود غير الموجود من رسالة خطأ PostgREST إن وُجد."""
    m1 = re.search(r"column ['\"]([^'\"]+)['\"] of relation", err_text, re.IGNORECASE)
    if m1:
        return m1.group(1)
    m2 = re.search(r"Could not find the ['\"]([^'\"]+)['\"] column", err_text, re.IGNORECASE)
    if m2:
        return m2.group(1)
    return None


def insert_record(table_name: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """إضافة سجل جديد في جدول محدد مع تجاهل أي حقل غير موجود أو توليد id تلقائياً إذا كان مطلوباً."""
    import uuid as _uuid_mod
    client = get_supabase_client()
    working_payload = dict(payload)
    id_retry_done = False

    for _ in range(14):
        try:
            response = client.table(table_name).insert(working_payload).execute()
            clear_data_cache()
            return response.data[0] if response.data else {}
        except Exception as exc:
            err_s = str(exc)
            if (
                not id_retry_done
                and "null value in column" in err_s
                and '"id"' in err_s
                and "not-null constraint" in err_s
            ):
                id_retry_done = True
                if not working_payload.get("id"):
                    working_payload["id"] = str(_uuid_mod.uuid4())
                continue
            missing_col = _extract_missing_column(err_s)
            if not missing_col:
                m_any = re.search(r"([a-zA-Z0-9_]+)\s+column", err_s)
                if m_any and m_any.group(1) in working_payload:
                    missing_col = m_any.group(1)
            if missing_col and missing_col in working_payload:
                working_payload.pop(missing_col, None)
                continue
            raise

    response = client.table(table_name).insert(working_payload).execute()
    clear_data_cache()
    return response.data[0] if response.data else {}


def update_record(table_name: str, record_id: Any, updates: Dict[str, Any]) -> Dict[str, Any]:
    """تحديث سجل قائم عبر المعرف id مع تجاهل أي عمود غير موجود تلقائياً."""
    client = get_supabase_client()
    working_updates = {
        **updates,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    for _ in range(10):
        try:
            response = client.table(table_name).update(working_updates).eq("id", record_id).execute()
            clear_data_cache()
            return response.data[0] if response.data else {}
        except Exception as exc:
            missing_col = _extract_missing_column(str(exc))
            if missing_col and missing_col in working_updates:
                working_updates.pop(missing_col, None)
                continue
            raise

    response = client.table(table_name).update(working_updates).eq("id", record_id).execute()
    clear_data_cache()
    return response.data[0] if response.data else {}


def delete_record(table_name: str, record_id: Any) -> bool:
    """حذف سجل عبر المعرف id."""
    client = get_supabase_client()
    client.table(table_name).delete().eq("id", record_id).execute()
    clear_data_cache()
    return True


def upsert_record(
    table_name: str,
    payload: Dict[str, Any],
    on_conflict: str = "id",
) -> Dict[str, Any]:
    """
    إضافة أو تحديث سجل بشكل مضمون حتى بدون وجود قيد UNIQUE مركب في قاعدة البيانات:
    يفحص أولاً السجل المطابق لأعمدة on_conflict، فإن وُجد يحدّثه، وإلا يضيف سجلاً جديداً.
    """
    client = get_supabase_client()
    conflict_cols = [c.strip() for c in (on_conflict or "id").split(",") if c.strip()]
    can_lookup = all(col in payload and payload[col] is not None for col in conflict_cols)

    if can_lookup:
        query = client.table(table_name).select("id").limit(1)
        for col in conflict_cols:
            query = query.eq(col, payload[col])
        existing_res = query.execute()
        if existing_res.data:
            existing_id = existing_res.data[0]["id"]
            updates = {k: v for k, v in payload.items() if k != "id"}
            return update_record(table_name, existing_id, updates)

    return insert_record(table_name, payload)


def upload_attachment(file_bytes: bytes, filename: str, content_type: str = "application/octet-stream") -> Optional[str]:
    """رفع مرفق (مثل تقرير إجازة مرضية) إلى Supabase Storage وإرجاع الرابط العام."""
    if not file_bytes or not filename:
        return None
    client = get_supabase_client()
    bucket = get_storage_bucket()
    safe_name = filename.replace(" ", "_")
    storage_path = f"leaves/{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{safe_name}"
    client.storage.from_(bucket).upload(
        path=storage_path,
        file=file_bytes,
        file_options={"content-type": content_type, "upsert": "true"},
    )
    return client.storage.from_(bucket).get_public_url(storage_path)


def write_audit_log(
    table_name: str,
    action: str,
    op_type: str,
    details: str,
    by_name: str = "النظام",
    by_user_id: Optional[str] = None,
) -> None:
    """تسجيل حركة في جدول audit_log للمراجعة والرقابة."""
    try:
        client = get_supabase_client()
        payload = {
            "table_name": table_name,
            "action": action,
            "op_type": op_type,
            "details": details,
            "by_name": by_name,
            "by_user_id": by_user_id,
            "created_by": by_user_id,
        }
        client.table("audit_log").insert(payload).execute()
        clear_data_cache()
    except Exception:
        pass
