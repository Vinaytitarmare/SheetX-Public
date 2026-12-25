import io
import json
import logging
import os
import re
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.auth import AuthUser, assert_sheet_access, get_optional_user
from api.security import (
    MAX_UPLOAD_BYTES,
    SupabaseProxy,
    enforce_rate_limit,
    safe_error,
    sanitize_filename,
)
from api.sheet_operations import (
    delete_row,
    delete_column,
    clear_column,
    add_rows_at_end,
    add_column,
    rename_column,
    apply_formula_to_column,
)

logger = logging.getLogger("sheetx.routes")
supabase = SupabaseProxy()

router = APIRouter()


def _dedupe_filename(base_name: str, existing_names: set[str], preserve_ext: bool = True) -> str:
    """Ensure a unique sheet name within the caller's scope without deleting existing sheets."""
    if base_name not in existing_names:
        return base_name
    stem, ext = os.path.splitext(base_name) if preserve_ext else (base_name, "")
    counter = 1
    while True:
        candidate = f"{stem} ({counter}){ext}"
        if candidate not in existing_names:
            return candidate
        counter += 1


def _list_scoped_filenames(user: AuthUser | None) -> set[str]:
    query = supabase.table("sheets_metadata").select("file_name")
    if user:
        query = query.eq("owner_id", user.id)
    else:
        query = query.eq("is_public", True)
    resp = query.execute()
    return {row["file_name"] for row in (resp.data or []) if row.get("file_name")}


@router.get("/sheets")
async def get_all_sheets(user: AuthUser | None = Depends(get_optional_user)):
    """Fetch public demo sheets plus the signed-in user's private sheets."""
    try:
        query = supabase.table("sheets_metadata").select("*")
        if user:
            query = query.or_(f"is_public.eq.true,owner_id.eq.{user.id}")
        else:
            query = query.eq("is_public", True)
        response = query.order("created_at", desc=True).execute()
        return response.data
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "get_all_sheets failed", e, public_message="Failed to fetch sheets.")


@router.get("/sheets/{sheet_id}/rows")
async def get_sheet_rows(sheet_id: str, user: AuthUser | None = Depends(get_optional_user)):
    """Fetch all rows for a specific authorized sheet."""
    meta = assert_sheet_access(sheet_id, user)
    try:
        response = supabase.table("sheet_rows").select("*").eq("sheet_id", meta["id"]).order("row_index").execute()
        return response.data
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "get_sheet_rows failed", e, public_message="Failed to fetch sheet rows.")


@router.patch("/sheets/{sheet_id}/rows/{row_index}")
async def update_sheet_row(
    sheet_id: str,
    row_index: int,
    payload: dict,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Update specific keys in a row's row_data column."""
    meta = assert_sheet_access(sheet_id, user)
    if row_index < 1:
        raise HTTPException(status_code=400, detail="row_index must be >= 1.")
    try:
        existing = (
            supabase.table("sheet_rows")
            .select("row_data")
            .eq("sheet_id", meta["id"])
            .eq("row_index", row_index)
            .execute()
        )
        if not existing.data:
            raise HTTPException(status_code=404, detail="Row not found")

        current_data = existing.data[0].get("row_data", {})
        if isinstance(current_data, str):
            try:
                current_data = json.loads(current_data)
            except Exception:
                current_data = {}

        # Merge new updates
        for k, v in payload.items():
            current_data[k] = v

        response = (
            supabase.table("sheet_rows")
            .update({"row_data": current_data})
            .eq("sheet_id", meta["id"])
            .eq("row_index", row_index)
            .execute()
        )
        return {"success": True, "data": response.data}
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "update_sheet_row failed", e, public_message="Failed to update row.")


@router.delete("/sheets/{sheet_id}")
async def delete_sheet(sheet_id: str, user: AuthUser | None = Depends(get_optional_user)):
    """Delete a private sheet owned by the signed-in user. Public demo sheets cannot be deleted."""
    meta = assert_sheet_access(sheet_id, user, require_owner=True)
    try:
        supabase.table("sheets_metadata").delete().eq("id", meta["id"]).execute()
        return {"message": "Sheet deleted successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "delete_sheet failed", e, public_message="Failed to delete sheet.")


@router.delete("/sheets/{sheet_id}/rows/{row_index}")
async def delete_sheet_row(
    sheet_id: str,
    row_index: int,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Delete a specific row from an authorized sheet."""
    meta = assert_sheet_access(sheet_id, user)
    res = delete_row(meta["id"], row_index)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to delete row."))
    return res


@router.delete("/sheets/{sheet_id}/columns/{column_key}")
async def delete_sheet_column(
    sheet_id: str,
    column_key: str,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Delete a column from an authorized sheet."""
    meta = assert_sheet_access(sheet_id, user)
    res = delete_column(meta["id"], column_key)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to delete column."))
    return res


@router.post("/sheets/{sheet_id}/columns/{column_key}/clear")
async def clear_sheet_column(
    sheet_id: str,
    column_key: str,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Clear all data from a column in an authorized sheet."""
    meta = assert_sheet_access(sheet_id, user)
    res = clear_column(meta["id"], column_key)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to clear column."))
    return res


@router.post("/sheets/upload")
async def upload_sheet(
    request: Request,
    file: UploadFile = File(...),
    header_rows: int = Form(1),
    user: AuthUser | None = Depends(get_optional_user),
):
    """Uploads an Excel file, extracts structure, and inserts into Supabase without overwriting existing sheets."""
    enforce_rate_limit(request, "upload", user.id if user else None, auth_max=30, anon_max=8, window_seconds=60)

    clean_name = sanitize_filename(file.filename or "")
    if not clean_name.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="Invalid file type. Only Excel files are supported.")
    if header_rows < 1 or header_rows > 5:
        raise HTTPException(status_code=400, detail="header_rows must be between 1 and 5.")

    try:
        # Read at most MAX_UPLOAD_BYTES + 1 to prevent unbounded memory consumption
        contents = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(contents) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")

        # Never delete existing sheets on filename match; deduplicate within caller scope
        existing_names = _list_scoped_filenames(user)
        file_name = _dedupe_filename(clean_name, existing_names, preserve_ext=True)

        header_arg = 0 if header_rows <= 1 else list(range(header_rows))
        df = pd.read_excel(io.BytesIO(contents), header=header_arg)
        
        # Flatten MultiIndex columns if multiple header rows were used
        if header_rows > 1 and isinstance(df.columns, pd.MultiIndex):
            new_cols = []
            for col_tuple in df.columns.values:
                # Filter out "Unnamed:" levels and empty strings
                parts = []
                for level in col_tuple:
                    s = str(level).strip()
                    if not s.startswith('Unnamed:') and s.lower() != 'nan' and s != '':
                        parts.append(s)
                
                # De-duplicate parts (e.g. if both levels have the same name)
                seen = set()
                unique_parts = []
                for p in parts:
                    if p not in seen:
                        unique_parts.append(p)
                        seen.add(p)
                
                name = " ".join(unique_parts).strip()
                if not name:
                    name = f"Col_{len(new_cols)}"
                new_cols.append(name)
            df.columns = new_cols

        for col in df.columns:
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = df[col].astype(str).replace('NaT', None)
        
        df = df.replace([np.inf, -np.inf], None)
        df = df.where(pd.notnull(df), None)
        
        columns_schema = []
        col_keys = []
        for idx, col_name in enumerate(df.columns):
            key = f"col_{idx}"
            col_keys.append(key)
            # Safe name should handle potentially duplicate names after flattening
            safe_name = str(col_name) if not str(col_name).startswith("Unnamed:") else f"Col_{idx}"
            columns_schema.append({"key": key, "name": safe_name.strip(), "type": "text"})

        # Positional rename avoids colliding/dropping duplicate column names
        df.columns = col_keys

        # Insert total_rows=0 because DB trigger trg_update_sheet_count increments per inserted row
        meta_response = supabase.table("sheets_metadata").insert({
            "file_name": file_name,
            "columns_schema": columns_schema,
            "total_rows": 0,
            "owner_id": user.id if user else None,
            "is_public": user is None,
        }).execute()

        sheet_id = meta_response.data[0]['id']

        def _json_safe(val):
            if val is None or (isinstance(val, float) and np.isnan(val)):
                return None
            if hasattr(val, "item"):
                try:
                    return val.item()
                except Exception:
                    return str(val)
            if isinstance(val, (str, int, float, bool)):
                return val
            return str(val)

        rows_to_insert = []
        for row_num, (_, row) in enumerate(df.iterrows(), start=1):
            row_dict = row.to_dict()
            row_data = {}
            for k in col_keys:
                v = row_dict.get(k)
                if pd.notna(v):
                    safe_v = _json_safe(v)
                    if safe_v is not None:
                        row_data[k] = safe_v
            rows_to_insert.append({
                "sheet_id": sheet_id,
                "row_index": row_num,
                "row_data": row_data
            })

        batch_size = 1000
        for i in range(0, len(rows_to_insert), batch_size):
            supabase.table("sheet_rows").insert(rows_to_insert[i:i + batch_size]).execute()

        return JSONResponse(content={"message": "File uploaded successfully", "sheet_id": sheet_id, "id": sheet_id, "file_name": file_name})
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "upload_sheet failed", e, public_message="Failed to upload spreadsheet. Check file format and try again.")

@router.post("/sheets/convert-pdf")
async def convert_pdf(file: UploadFile = File(...), user: AuthUser | None = Depends(get_optional_user)):
    """Receives PDF or Image, runs high-accuracy conversion pipeline, and ingests result."""
    raise HTTPException(status_code=501, detail="PDF conversion is currently disabled.")

@router.post("/sheets/upload-gazette")
async def upload_gazette(file: UploadFile = File(...), user: AuthUser | None = Depends(get_optional_user)):
    """Uploads an image/PDF, extracts data via Gemini, and inserts into Supabase."""
    raise HTTPException(status_code=501, detail="Gazette upload is currently disabled.")

@router.post("/sheets/new")
async def create_empty_sheet(request: Request, user: AuthUser | None = Depends(get_optional_user)):
    """Create a new, blank sheet with a 7x7 grid (private for signed-in users, public for guests)."""
    enforce_rate_limit(request, "create_sheet", user.id if user else None, auth_max=30, anon_max=10, window_seconds=60)
    try:
        columns_schema = [{"key": f"col_{i}", "name": chr(65 + i), "type": "text"} for i in range(7)]
        existing_names = _list_scoped_filenames(user)
        new_name = _dedupe_filename("Untitled Sheet", existing_names, preserve_ext=False)

        # Insert total_rows=0 because DB trigger trg_update_sheet_count increments per inserted row
        meta_response = supabase.table("sheets_metadata").insert({
            "file_name": new_name,
            "columns_schema": columns_schema,
            "total_rows": 0,
            "owner_id": user.id if user else None,
            "is_public": user is None,
        }).execute()

        sheet_id = meta_response.data[0]["id"]
        rows_to_insert = [{"sheet_id": sheet_id, "row_index": i, "row_data": {}} for i in range(1, 8)]
        supabase.table("sheet_rows").insert(rows_to_insert).execute()
        return JSONResponse(content={"message": "Empty sheet created successfully", "sheet_id": sheet_id, "id": sheet_id})
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "create_empty_sheet failed", e, public_message="Failed to create new sheet.")

@router.post("/sheets/{sheet_id}/rows")
async def add_sheet_row(sheet_id: str, user: AuthUser | None = Depends(get_optional_user)):
    meta = assert_sheet_access(sheet_id, user)
    res = add_rows_at_end(meta["id"], [{}])
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to add row."))
    return res

@router.post("/sheets/{sheet_id}/columns")
async def add_sheet_column(sheet_id: str, user: AuthUser | None = Depends(get_optional_user)):
    meta = assert_sheet_access(sheet_id, user)
    res = add_column(meta["id"], column_name="New Column")
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to add column."))
    return res

class TitleUpdate(BaseModel):
    new_name: str = Field(..., min_length=1, max_length=120)

@router.patch("/sheets/{sheet_id}/name")
async def rename_sheet(
    sheet_id: str,
    title_update: TitleUpdate,
    user: AuthUser | None = Depends(get_optional_user),
):
    meta = assert_sheet_access(sheet_id, user)
    cleaned_name = sanitize_filename(title_update.new_name, fallback="Untitled Sheet")
    try:
        response = supabase.table("sheets_metadata").update({"file_name": cleaned_name}).eq("id", meta["id"]).execute()
        if not response.data:
            raise HTTPException(status_code=404, detail="Sheet not found")
        return {"success": True, "message": "Sheet renamed successfully"}
    except HTTPException:
        raise
    except Exception as e:
        raise safe_error(logger, "rename_sheet failed", e, public_message="Failed to rename sheet.")

class ColumnUpdate(BaseModel):
    new_name: str = Field(..., min_length=1, max_length=100)

@router.patch("/sheets/{sheet_id}/columns/{column_key}/rename")
async def rename_sheet_column(
    sheet_id: str,
    column_key: str,
    col_update: ColumnUpdate,
    user: AuthUser | None = Depends(get_optional_user),
):
    meta = assert_sheet_access(sheet_id, user)
    res = rename_column(meta["id"], column_key, col_update.new_name.strip())
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to rename column."))
    return res

@router.post("/sheets/{sheet_id}/analyze")
async def analyze_sheet(
    sheet_id: str,
    request: Request,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Triggers AI anomaly detection for an authorized sheet."""
    enforce_rate_limit(request, "analyze", user.id if user else None, auth_max=15, anon_max=4, window_seconds=60)
    meta = assert_sheet_access(sheet_id, user)
    from api.anomaly import analyze_sheet_anomalies
    result = analyze_sheet_anomalies(meta["id"])
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("message", "Analysis failed"))
    return result


class FormulaApplyRequest(BaseModel):
    column_key: str = Field(..., min_length=1, max_length=64)
    formula: str = Field(..., min_length=1, max_length=500)


@router.post("/sheets/{sheet_id}/apply-formula")
async def apply_formula(
    sheet_id: str,
    payload: FormulaApplyRequest,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Apply formula to a column for all rows in an authorized sheet."""
    meta = assert_sheet_access(sheet_id, user)
    res = apply_formula_to_column(meta["id"], payload.column_key, payload.formula)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("message", "Failed to apply formula."))
    return res
