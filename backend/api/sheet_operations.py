"""
Sheet Operations Module
All database operations that the AI chat can trigger.
Each function returns a dict with 'success' and 'message' keys.
"""
import ast
import json
import math
import operator
import os
import re
from typing import Any
from api.security import SupabaseProxy

supabase = SupabaseProxy()


# --- Internal Helpers ---

def _parse_schema(raw_schema: Any) -> list[dict]:
    """Safely parse columns_schema from DB into a list of valid column dicts."""
    if isinstance(raw_schema, str):
        try:
            raw_schema = json.loads(raw_schema)
        except Exception:
            return []
    if not isinstance(raw_schema, list):
        return []
    return [c for c in raw_schema if isinstance(c, dict) and c.get("key")]


def _parse_row_data(raw_data: Any) -> dict:
    """Safely parse row_data JSON/dict into a fresh dict copy."""
    if isinstance(raw_data, str):
        try:
            parsed = json.loads(raw_data)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    if isinstance(raw_data, dict):
        return dict(raw_data)
    return {}


def _is_row_empty(row_data: dict) -> bool:
    """Return True if a row dict has no meaningful values."""
    if not row_data:
        return True
    return all(v is None or (isinstance(v, str) and v.strip() == "") for v in row_data.values())


def _resolve_column_key(columns_schema: list[dict], column_ref: str) -> tuple[str | None, str | None]:
    """Resolve a column reference (either key like 'col_0' or display name like 'Name').
    Returns (column_key, column_name) or (None, None) if not found.
    """
    if not column_ref:
        return None, None
    ref = str(column_ref).strip()
    ref_lower = ref.lower()

    # 1. Exact key match
    for col in columns_schema:
        if col.get("key") == ref:
            return col["key"], col.get("name", col["key"])

    # 2. Case-insensitive key match
    for col in columns_schema:
        if str(col.get("key", "")).lower() == ref_lower:
            return col["key"], col.get("name", col["key"])

    # 3. Exact display name match (case-insensitive)
    for col in columns_schema:
        if str(col.get("name", "")).strip().lower() == ref_lower:
            return col["key"], col.get("name", col["key"])

    return None, None


def _remap_row_dict(columns_schema: list[dict], row_dict: Any) -> tuple[dict, list[str]]:
    """Remap keys in a row dict from display names (or keys) to canonical column keys.
    Returns (remapped_dict, unknown_keys).
    """
    if isinstance(row_dict, str):
        try:
            row_dict = json.loads(row_dict)
        except Exception:
            return {}, ["<invalid JSON>"]
    if not isinstance(row_dict, dict):
        return {}, ["<not an object>"]

    remapped = {}
    unknown = []
    for k, v in row_dict.items():
        resolved_key, _ = _resolve_column_key(columns_schema, k)
        if resolved_key:
            remapped[resolved_key] = v
        else:
            unknown.append(str(k))
    return remapped, unknown


def _get_sheet_metadata(sheet_id: str) -> tuple[dict | None, list[dict]]:
    """Fetch sheet metadata row and parsed columns_schema."""
    meta_resp = supabase.table("sheets_metadata").select("*").eq("id", sheet_id).execute()
    if not meta_resp.data:
        return None, []
    meta = meta_resp.data[0]
    return meta, _parse_schema(meta.get("columns_schema"))


def _get_all_rows_with_ids(sheet_id: str) -> list[dict]:
    """Fetch ALL rows (including id) for a sheet using pagination to bypass Supabase 1000-row cap."""
    page_size = 1000
    start = 0
    all_rows = []
    while True:
        resp = (
            supabase.table("sheet_rows")
            .select("id, sheet_id, row_index, row_data")
            .eq("sheet_id", sheet_id)
            .order("row_index")
            .range(start, start + page_size - 1)
            .execute()
        )
        data = resp.data or []
        all_rows.extend(data)
        if len(data) < page_size:
            break
        start += page_size
    return all_rows


def _bulk_upsert_rows(rows: list[dict], batch_size: int = 500) -> None:
    """Upsert rows to sheet_rows in batches."""
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        supabase.table("sheet_rows").upsert(batch).execute()


def _safe_float(val: Any) -> float:
    """Parse a numeric or currency string into float, defaulting to 0.0."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val) if math.isfinite(float(val)) else 0.0
    s = str(val).strip()
    if not s:
        return 0.0
    # Match optional minus, digits with optional commas, and optional decimal part
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", s)
    if not m:
        return 0.0
    try:
        num = float(m.group(0).replace(",", ""))
        return num if math.isfinite(num) else 0.0
    except ValueError:
        return 0.0


def _clear_math_conflict(row_data: dict) -> None:
    if row_data.get("Math_Conflict") == "TRUE":
        row_data["Math_Conflict"] = "FALSE"
        if "Error_Details" in row_data:
            row_data["Error_Details"] = "Resolved manually"


# Safe AST evaluator for formulas
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_CMP_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


MAX_FORMULA_NODES = 200
MAX_POWER_EXPONENT = 1000
MAX_POWER_BASE = 1e12


def _safe_eval_node(node: ast.AST, env: dict, funcs: dict) -> Any:
    if isinstance(node, ast.Expression):
        return _safe_eval_node(node.body, env, funcs)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str, bool)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise ValueError(f"Unknown identifier: {node.id}")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _safe_eval_node(node.left, env, funcs)
        right = _safe_eval_node(node.right, env, funcs)
        if isinstance(node.op, ast.Pow):
            try:
                if abs(float(right)) > MAX_POWER_EXPONENT or abs(float(left)) > MAX_POWER_BASE:
                    raise ValueError("Exponent or base too large")
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Invalid power operands")
        result = _BIN_OPS[type(node.op)](left, right)
        if isinstance(result, (int, float)) and not isinstance(result, bool):
            if abs(float(result)) > 1e150:
                raise ValueError("Numeric result overflow")
        return result
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        operand = _safe_eval_node(node.operand, env, funcs)
        return _UNARY_OPS[type(node.op)](operand)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        op_type = type(node.ops[0])
        if op_type in _CMP_OPS:
            left = _safe_eval_node(node.left, env, funcs)
            right = _safe_eval_node(node.comparators[0], env, funcs)
            return _CMP_OPS[op_type](left, right)
    if isinstance(node, ast.IfExp):
        cond = _safe_eval_node(node.test, env, funcs)
        return _safe_eval_node(node.body if cond else node.orelse, env, funcs)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn_name = node.func.id
        fn = funcs.get(fn_name) or funcs.get(fn_name.upper()) or funcs.get(fn_name.lower())
        if fn is None:
            raise ValueError(f"Unsupported function: {fn_name}")
        args = [_safe_eval_node(a, env, funcs) for a in node.args]
        return fn(*args)
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_safe_eval_node(el, env, funcs) for el in node.elts]
    raise ValueError(f"Unsupported expression syntax: {type(node).__name__}")


# --- Public Operations ---

def get_sheet_context(
    sheet_id: str,
    preloaded_meta: dict | None = None,
    include_sample: bool = True,
) -> dict:
    """
    Fetch column schema + optional sample rows so the AI has context.
    - Reuses `preloaded_meta` from auth check to avoid a duplicate sheets_metadata query.
    - Uses a single PostgREST query with `count="exact"` to fetch sample rows + total count together.
    - Skips sample/count queries completely when `include_sample=False` (active UI selection).
    """
    if preloaded_meta and "columns_schema" in preloaded_meta:
        metadata = preloaded_meta
        columns_schema = _parse_schema(preloaded_meta.get("columns_schema"))
    else:
        metadata, columns_schema = _get_sheet_metadata(sheet_id)
        if not metadata:
            return {"error": "Sheet not found"}

    if not include_sample:
        return {
            "file_name": metadata["file_name"],
            "columns_schema": columns_schema,
            "total_rows": metadata.get("total_rows", 0),
            "sample_rows": [],
        }

    # Single query returns both first 50 rows AND exact total count
    rows_resp = (
        supabase.table("sheet_rows")
        .select("row_index, row_data", count="exact")
        .eq("sheet_id", sheet_id)
        .order("row_index")
        .limit(50)
        .execute()
    )
    actual_total = rows_resp.count if rows_resp.count is not None else metadata.get("total_rows", 0)

    return {
        "file_name": metadata["file_name"],
        "columns_schema": columns_schema,
        "total_rows": actual_total,
        "sample_rows": rows_resp.data or [],
    }


def update_cell(sheet_id: str, row_index: int, column_key: str, new_value: Any) -> dict:
    """Update a single cell in a row."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, col_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            valid = ", ".join([f"{c['key']} ({c.get('name', '')})" for c in columns_schema])
            return {"success": False, "message": f"Column '{column_key}' not found. Valid columns: {valid}."}

        # Fetch the existing row
        row_resp = (
            supabase.table("sheet_rows")
            .select("id, row_data")
            .eq("sheet_id", sheet_id)
            .eq("row_index", int(row_index))
            .execute()
        )

        if not row_resp.data:
            return {"success": False, "message": f"Row {row_index} not found."}

        row = row_resp.data[0]
        row_data = _parse_row_data(row["row_data"])

        # Normalize value
        val = "" if new_value is None else str(new_value)
        row_data[resolved_key] = val
        _clear_math_conflict(row_data)

        # Write back
        update_resp = supabase.table("sheet_rows").update({"row_data": row_data}).eq("id", row["id"]).execute()

        # Verify the update actually happened (RLS might silently block it)
        if not update_resp.data:
            return {"success": False, "message": "Update failed — Supabase may have blocked the write. Check RLS policies on sheet_rows table."}

        return {"success": True, "message": f"Updated row {row_index}, column '{col_name}' ({resolved_key}) to '{val}'."}

    except Exception as e:
        return {"success": False, "message": f"Error updating cell: {str(e)}"}


def update_row(sheet_id: str, row_index: int, updates: dict) -> dict:
    """Update multiple cells in a single row simultaneously."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        remapped, unknown = _remap_row_dict(columns_schema, updates)
        if not remapped:
            valid = ", ".join([f"{c['key']} ({c.get('name', '')})" for c in columns_schema])
            return {
                "success": False,
                "message": f"No valid columns in updates (unknown: {', '.join(unknown)}). Valid columns: {valid}."
            }

        row_resp = (
            supabase.table("sheet_rows")
            .select("id, row_data")
            .eq("sheet_id", sheet_id)
            .eq("row_index", int(row_index))
            .execute()
        )
        if not row_resp.data:
            return {"success": False, "message": f"Row {row_index} not found."}

        row = row_resp.data[0]
        row_data = _parse_row_data(row["row_data"])

        for k, v in remapped.items():
            row_data[k] = "" if v is None else str(v)

        _clear_math_conflict(row_data)

        update_resp = supabase.table("sheet_rows").update({"row_data": row_data}).eq("id", row["id"]).execute()
        if not update_resp.data:
            return {"success": False, "message": "Update failed — Supabase may have blocked the write."}

        msg = f"Updated {len(remapped)} column(s) in row {row_index}."
        if unknown:
            msg += f" Ignored unknown column(s): {', '.join(unknown)}."
        return {"success": True, "message": msg}
    except Exception as e:
        return {"success": False, "message": f"Error updating row: {str(e)}"}


def insert_rows_at_position(sheet_id: str, start_row_index: int, rows_data: list) -> dict:
    """Insert one or more rows at a specific position, shifting existing rows down."""
    try:
        start_row_index = int(start_row_index)
        if start_row_index < 1:
            return {"success": False, "message": "start_row_index must be >= 1."}

        if isinstance(rows_data, str):
            rows_data = json.loads(rows_data)
        if not isinstance(rows_data, list) or len(rows_data) == 0:
            return {"success": False, "message": "rows_data must be a non-empty list of row objects."}

        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        # Remap each row's keys to canonical column keys
        cleaned_rows = []
        all_unknown = set()
        for rd in rows_data:
            remapped, unknown = _remap_row_dict(columns_schema, rd)
            cleaned_rows.append(remapped)
            all_unknown.update(unknown)

        count = len(cleaned_rows)

        # Paginated fetch of all rows at or after start_row_index
        all_rows = _get_all_rows_with_ids(sheet_id)
        rows_to_shift = [r for r in all_rows if r["row_index"] >= start_row_index]

        if rows_to_shift:
            updated_rows = []
            for r in rows_to_shift:
                updated_rows.append({
                    "id": r["id"],
                    "sheet_id": sheet_id,
                    "row_index": r["row_index"] + count,
                    "row_data": _parse_row_data(r["row_data"]),
                })
            _bulk_upsert_rows(updated_rows)

        # Insert all new rows
        rows_to_insert = []
        for i, rd in enumerate(cleaned_rows):
            rows_to_insert.append({
                "sheet_id": sheet_id,
                "row_index": start_row_index + i,
                "row_data": rd,
            })

        supabase.table("sheet_rows").insert(rows_to_insert).execute()

        msg = f"Inserted {count} row(s) starting at position {start_row_index}. Existing rows shifted down."
        if all_unknown:
            msg += f" Ignored unknown column(s): {', '.join(sorted(all_unknown))}."
        return {"success": True, "message": msg}

    except Exception as e:
        return {"success": False, "message": f"Error inserting row: {str(e)}"}


def delete_row(sheet_id: str, row_index: int) -> dict:
    """Delete a single row and shift remaining rows up."""
    try:
        row_index = int(row_index)
        existing = (
            supabase.table("sheet_rows")
            .select("id")
            .eq("sheet_id", sheet_id)
            .eq("row_index", row_index)
            .execute()
        )
        if not existing.data:
            return {"success": False, "message": f"Row {row_index} not found."}

        supabase.table("sheet_rows").delete().eq("sheet_id", sheet_id).eq("row_index", row_index).execute()
        supabase.rpc("shift_rows_up", {"p_sheet_id": sheet_id, "p_from_index": row_index}).execute()
        return {"success": True, "message": f"Deleted row {row_index} and re-indexed remaining rows."}
    except Exception as e:
        return {"success": False, "message": f"Error deleting row: {str(e)}"}


def delete_rows_range(sheet_id: str, start_row_index: int, end_row_index: int) -> dict:
    """Delete a range of rows (inclusive) and shift remaining rows up correctly."""
    try:
        start_row_index = int(start_row_index)
        end_row_index = int(end_row_index)
        if start_row_index < 1:
            return {"success": False, "message": "start_row_index must be >= 1."}
        if end_row_index < start_row_index:
            return {"success": False, "message": "end_row_index must be >= start_row_index."}

        all_rows = _get_all_rows_with_ids(sheet_id)
        to_delete = [r for r in all_rows if start_row_index <= r["row_index"] <= end_row_index]
        if not to_delete:
            return {"success": False, "message": f"No rows found in range {start_row_index} to {end_row_index}."}

        count = len(to_delete)

        # Delete all rows in the range at once
        supabase.table("sheet_rows").delete()\
            .eq("sheet_id", sheet_id)\
            .gte("row_index", start_row_index)\
            .lte("row_index", end_row_index)\
            .execute()

        # Shift remaining rows (those above end_row_index) down by 'count' using bulk upsert
        rows_above = [r for r in all_rows if r["row_index"] > end_row_index]
        if rows_above:
            updated_rows = [
                {
                    "id": r["id"],
                    "sheet_id": sheet_id,
                    "row_index": r["row_index"] - count,
                    "row_data": _parse_row_data(r["row_data"]),
                }
                for r in rows_above
            ]
            _bulk_upsert_rows(updated_rows)

        return {"success": True, "message": f"Deleted rows {start_row_index} to {end_row_index} ({count} row(s)) and re-indexed remaining rows."}

    except Exception as e:
        return {"success": False, "message": f"Error deleting rows: {str(e)}"}


def add_rows_at_end(sheet_id: str, rows_data: list) -> dict:
    """Append one or more rows at the end of the sheet, filling existing trailing empty rows if available."""
    try:
        if isinstance(rows_data, str):
            rows_data = json.loads(rows_data)
        if not isinstance(rows_data, list) or len(rows_data) == 0:
            return {"success": False, "message": "rows_data must be a non-empty list of row objects."}

        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        # Check if caller explicitly wants to append blank row(s) (e.g. '+' button in UI)
        raw_is_empty = all(not rd for rd in rows_data)

        cleaned_rows = []
        all_unknown = set()
        if raw_is_empty:
            cleaned_rows = [{} for _ in rows_data]
        else:
            for rd in rows_data:
                remapped, unknown = _remap_row_dict(columns_schema, rd)
                cleaned_rows.append(remapped)
                all_unknown.update(unknown)

        all_rows = _get_all_rows_with_ids(sheet_id)
        max_existing_index = max((r["row_index"] for r in all_rows), default=0)
        start_index = max_existing_index + 1
        overwrite_rows = []

        if not raw_is_empty and all_rows:
            trailing_empty_count = 0
            for r in reversed(all_rows):
                rd = _parse_row_data(r["row_data"])
                if _is_row_empty(rd):
                    trailing_empty_count += 1
                else:
                    break

            if trailing_empty_count > 0:
                overwrite_rows = all_rows[-trailing_empty_count:]
                start_index = overwrite_rows[0]["row_index"]

        updates = []
        inserts = []

        current_idx = start_index
        for i, rd in enumerate(cleaned_rows):
            if i < len(overwrite_rows):
                target = overwrite_rows[i]
                updates.append({
                    "id": target["id"],
                    "sheet_id": sheet_id,
                    "row_index": target["row_index"],
                    "row_data": rd,
                })
                current_idx = target["row_index"] + 1
            else:
                inserts.append({
                    "sheet_id": sheet_id,
                    "row_index": current_idx,
                    "row_data": rd,
                })
                current_idx += 1

        if updates:
            _bulk_upsert_rows(updates)

        if inserts:
            batch_size = 500
            for i in range(0, len(inserts), batch_size):
                supabase.table("sheet_rows").insert(inserts[i:i + batch_size]).execute()

        count = len(cleaned_rows)
        msg = f"Added {count} row(s) at the end of the sheet (started at index {start_index})."
        if all_unknown:
            msg += f" Ignored unknown column(s): {', '.join(sorted(all_unknown))}."
        return {"success": True, "message": msg}

    except Exception as e:
        return {"success": False, "message": f"Error adding rows: {str(e)}"}


def clear_column(sheet_id: str, column_key: str) -> dict:
    """Clear all data in a specific column (remove key from row_data) while keeping the column in the schema."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, col_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            return {"success": False, "message": f"Column '{column_key}' not found in schema."}

        all_rows = _get_all_rows_with_ids(sheet_id)
        if not all_rows:
            return {"success": True, "message": f"No rows to clear for column '{col_name}'."}

        updated_rows = []
        for row in all_rows:
            row_data = _parse_row_data(row["row_data"])
            if resolved_key in row_data:
                del row_data[resolved_key]
                updated_rows.append({
                    "id": row["id"],
                    "sheet_id": sheet_id,
                    "row_index": row["row_index"],
                    "row_data": row_data,
                })

        if updated_rows:
            _bulk_upsert_rows(updated_rows)

        return {"success": True, "message": f"Cleared data in column '{col_name}' ({resolved_key}) across {len(updated_rows)} row(s). Column still exists in schema."}

    except Exception as e:
        return {"success": False, "message": f"Error clearing column: {str(e)}"}


def delete_column(sheet_id: str, column_key: str) -> dict:
    """Completely remove a column — delete from schema AND remove the key from all row data."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, col_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            return {"success": False, "message": f"Column '{column_key}' not found in schema."}

        new_schema = [col for col in columns_schema if col["key"] != resolved_key]
        supabase.table("sheets_metadata").update({"columns_schema": new_schema}).eq("id", sheet_id).execute()

        all_rows = _get_all_rows_with_ids(sheet_id)
        updated_rows = []
        for row in all_rows:
            row_data = _parse_row_data(row["row_data"])
            if resolved_key in row_data:
                del row_data[resolved_key]
                updated_rows.append({
                    "id": row["id"],
                    "sheet_id": sheet_id,
                    "row_index": row["row_index"],
                    "row_data": row_data,
                })

        if updated_rows:
            _bulk_upsert_rows(updated_rows)

        return {"success": True, "message": f"Completely removed column '{col_name}' ({resolved_key}) from schema and {len(updated_rows)} row(s)."}

    except Exception as e:
        return {"success": False, "message": f"Error deleting column: {str(e)}"}


def add_column(sheet_id: str, column_name: str, default_value: str = None, position: int = None) -> dict:
    """Add a new column to the sheet schema and optionally set a default value in all existing rows.
    If position is given (0-based), insert at that index; otherwise append at the end."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        existing_keys = [col["key"] for col in columns_schema]
        max_idx = -1
        for k in existing_keys:
            try:
                idx = int(str(k).split("_")[1])
                if idx > max_idx:
                    max_idx = idx
            except (IndexError, ValueError):
                pass
        new_key = f"col_{max_idx + 1}"

        new_col = {
            "key": new_key,
            "name": column_name,
            "type": "text"
        }
        if position is not None:
            pos = int(position)
            if 0 <= pos <= len(columns_schema):
                columns_schema.insert(pos, new_col)
                pos_msg = f" at position {pos}"
            else:
                columns_schema.append(new_col)
                pos_msg = " at the end"
        else:
            columns_schema.append(new_col)
            pos_msg = " at the end"

        supabase.table("sheets_metadata").update({"columns_schema": columns_schema}).eq("id", sheet_id).execute()

        updated_count = 0
        if default_value is not None:
            all_rows = _get_all_rows_with_ids(sheet_id)
            updated_rows = []
            for row in all_rows:
                row_data = _parse_row_data(row["row_data"])
                row_data[new_key] = str(default_value)
                updated_rows.append({
                    "id": row["id"],
                    "sheet_id": sheet_id,
                    "row_index": row["row_index"],
                    "row_data": row_data,
                })
            if updated_rows:
                _bulk_upsert_rows(updated_rows)
            updated_count = len(updated_rows)

        msg = f"Added new column '{column_name}' ({new_key}){pos_msg} of the sheet."
        if default_value is not None:
            msg += f" Set default value '{default_value}' in {updated_count} existing row(s)."
        return {"success": True, "message": msg, "column_key": new_key}

    except Exception as e:
        return {"success": False, "message": f"Error adding column: {str(e)}"}


def rename_column(sheet_id: str, column_key: str, new_name: str) -> dict:
    """Rename a column's display name in the schema."""
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, old_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            return {"success": False, "message": f"Column '{column_key}' not found in schema."}

        for col in columns_schema:
            if col["key"] == resolved_key:
                col["name"] = new_name
                break

        supabase.table("sheets_metadata").update({"columns_schema": columns_schema}).eq("id", sheet_id).execute()

        return {"success": True, "message": f"Renamed column '{resolved_key}' from '{old_name}' to '{new_name}'."}

    except Exception as e:
        return {"success": False, "message": f"Error renaming column: {str(e)}"}


def rename_sheet(sheet_id: str, new_name: str) -> dict:
    """Rename the sheet's display name (file_name) in sheets_metadata."""
    try:
        cleaned = str(new_name or "").strip()
        if not cleaned:
            return {"success": False, "message": "New sheet name cannot be empty."}
        response = supabase.table("sheets_metadata").update({"file_name": cleaned}).eq("id", sheet_id).execute()
        if not response.data:
            return {"success": False, "message": "Sheet not found."}
        return {"success": True, "message": f"Renamed sheet to '{cleaned}'."}
    except Exception as e:
        return {"success": False, "message": f"Error renaming sheet: {str(e)}"}


def find_row_by_content(sheet_id: str, column_key: str, search_term: str) -> dict:
    """
    Search the entire database for a row that contains `search_term` in the specified `column_key`.
    Returns the row_index and a snippet of the data if found.
    """
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, col_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            return {"success": False, "message": f"Column '{column_key}' not found in schema."}

        search_filter = f"%{search_term}%"

        rows_resp = (
            supabase.table("sheet_rows")
            .select("row_index, row_data")
            .eq("sheet_id", sheet_id)
            .ilike(f"row_data->>{resolved_key}", search_filter)
            .limit(10)
            .execute()
        )

        if not rows_resp.data:
            return {
                "success": False,
                "message": f"Could not find '{search_term}' in column '{col_name}' ({resolved_key}). Try checking a different column or spelling."
            }

        matches = []
        for row in rows_resp.data:
            rd = _parse_row_data(row["row_data"])
            val = rd.get(resolved_key, "")
            snippet = {col.get("name", col["key"]): rd.get(col["key"], "") for col in columns_schema[:8] if rd.get(col["key"]) is not None}
            matches.append({"row_index": row["row_index"], "matched_value": val, "row_snippet": snippet})

        matches_text = "; ".join([f"row {m['row_index']} (value: '{m['matched_value']}', data: {json.dumps(m['row_snippet'])})" for m in matches])

        return {
            "success": True,
            "matches": matches,
            "message": f"Found {len(matches)} match(es) for '{search_term}' in '{col_name}': {matches_text}. You can now use these row indices for your operation."
        }

    except Exception as e:
        return {"success": False, "message": f"Error searching: {str(e)}"}


def get_all_rows(sheet_id: str) -> list:
    """Fetch all rows for a sheet (used for programmatic anomaly detection)."""
    try:
        page_size = 1000
        start = 0
        all_rows = []

        while True:
            resp = (
                supabase.table("sheet_rows")
                .select("row_index, row_data")
                .eq("sheet_id", sheet_id)
                .order("row_index")
                .range(start, start + page_size - 1)
                .execute()
            )
            data = resp.data or []
            all_rows.extend(data)

            if len(data) < page_size:
                break
            start += page_size

        return all_rows
    except Exception as e:
        print(f"Error fetching all rows: {e}")
        return []


def cleanse_column(sheet_id: str, column_key: str, cleanse_type: str, target_format: str = None) -> dict:
    """
    Clean and format data in a column across all rows in bulk.
    cleanse_type can be: 'whitespace', 'text_case', 'currency', 'date'.
    """
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found."}

        resolved_key, col_name = _resolve_column_key(columns_schema, column_key)
        if not resolved_key:
            return {"success": False, "message": f"Column '{column_key}' not found in schema."}

        all_rows = _get_all_rows_with_ids(sheet_id)
        if not all_rows:
            return {"success": True, "message": "No rows found to cleanse."}

        import pandas as pd

        fmt_map = {
            "yyyy-mm-dd": "%Y-%m-%d",
            "dd-mm-yyyy": "%d-%m-%Y",
            "mm/dd/yyyy": "%m/%d/%Y",
            "dd/mm/yyyy": "%d/%m/%Y",
            "month dd, yyyy": "%B %d, %Y",
        }

        updated_rows = []
        success_count = 0
        error_count = 0

        for r in all_rows:
            row_data = _parse_row_data(r["row_data"])
            val = row_data.get(resolved_key)
            if val is None or str(val).strip() == "":
                continue

            val_str = str(val)
            new_val = val_str

            try:
                if cleanse_type == "whitespace":
                    new_val = " ".join(val_str.strip().split())
                elif cleanse_type == "text_case":
                    fmt = (target_format or "title").strip().lower()
                    if fmt == "upper":
                        new_val = val_str.upper()
                    elif fmt == "lower":
                        new_val = val_str.lower()
                    else:
                        new_val = val_str.title()
                elif cleanse_type == "currency":
                    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", val_str)
                    if m:
                        cleaned = m.group(0).replace(",", "")
                        new_val = f"{float(cleaned):.2f}"
                    else:
                        raise ValueError("No numeric value found")
                elif cleanse_type == "date":
                    try:
                        parsed_dt = pd.to_datetime(val_str, format="mixed", errors="coerce")
                    except (TypeError, ValueError):
                        parsed_dt = pd.to_datetime(val_str, errors="coerce")
                    if pd.notnull(parsed_dt):
                        fmt_key = (target_format or "YYYY-MM-DD").strip().lower()
                        strftime_fmt = fmt_map.get(fmt_key, "%Y-%m-%d")
                        new_val = parsed_dt.strftime(strftime_fmt)
                    else:
                        raise ValueError("Unrecognized date format")
                else:
                    return {"success": False, "message": f"Unsupported cleanse_type: '{cleanse_type}'."}

                row_data[resolved_key] = new_val
                updated_rows.append({
                    "id": r["id"],
                    "sheet_id": sheet_id,
                    "row_index": r["row_index"],
                    "row_data": row_data
                })
                success_count += 1
            except Exception:
                error_count += 1

        if updated_rows:
            _bulk_upsert_rows(updated_rows)

        msg = f"Cleansed and standardized {success_count} cell(s) in column '{col_name}' using '{cleanse_type}'."
        if error_count > 0:
            msg += f" Skipped {error_count} cell(s) due to formatting errors."
        return {"success": True, "message": msg}

    except Exception as e:
        return {"success": False, "message": f"Error cleansing column: {str(e)}"}


def create_visualization(sheet_id: str, column_x: str, column_y: str, chart_type: str = "bar", title: str = None):
    """
    Fetch sheet data and structure it for rendering a chart in the frontend.
    """
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found"}

        col_x_key, col_x_name = _resolve_column_key(columns_schema, column_x)
        col_y_key, col_y_name = _resolve_column_key(columns_schema, column_y)

        if not col_x_key:
            return {"success": False, "message": f"Column X '{column_x}' not found in sheet schema."}
        if not col_y_key:
            return {"success": False, "message": f"Column Y '{column_y}' not found in sheet schema."}

        all_rows = _get_all_rows_with_ids(sheet_id)

        chart_data = []
        for r in all_rows:
            row_data = _parse_row_data(r.get("row_data", {}))
            if _is_row_empty(row_data):
                continue
            val_x = row_data.get(col_x_key, "")
            val_y = row_data.get(col_y_key, "")
            float_y = _safe_float(val_y)

            chart_data.append({
                "x": str(val_x) if val_x is not None else "",
                "y": float_y
            })

        # Limit to 100 data points to avoid crowding
        chart_data = chart_data[:100]

        allowed_types = {"bar", "line", "pie", "area"}
        norm_type = (chart_type or "bar").strip().lower()
        if norm_type not in allowed_types:
            norm_type = "bar"

        return {
            "success": True,
            "message": f"Generated data for {norm_type} chart of {col_y_name} by {col_x_name} ({len(chart_data)} points).",
            "chart": {
                "type": norm_type,
                "title": title or f"{col_y_name} vs {col_x_name}",
                "data": chart_data,
                "label_x": col_x_name,
                "label_y": col_y_name
            }
        }
    except Exception as e:
        return {"success": False, "message": f"Error generating chart data: {str(e)}"}


def apply_formula_to_column(sheet_id: str, column_key: str, formula: str):
    """
    Evaluate a formula (basic math or Excel functions like PMT, NPV, IRR) across all rows for a target column.
    """
    try:
        meta, columns_schema = _get_sheet_metadata(sheet_id)
        if not meta:
            return {"success": False, "message": "Sheet not found"}

        target_col_key, target_col_name = _resolve_column_key(columns_schema, column_key)
        if not target_col_key:
            return {"success": False, "message": f"Target column '{column_key}' not found."}

        all_rows = _get_all_rows_with_ids(sheet_id)
        if not all_rows:
            return {"success": True, "message": "No rows to update."}

        # Clean formula string
        expr = str(formula or "").strip()
        if expr.startswith("="):
            expr = expr[1:].strip()
        if not expr:
            return {"success": False, "message": "Formula cannot be empty."}

        # Custom Excel functions (standard Excel sign conventions)
        def PMT(rate, nper, pv):
            rate = float(rate)
            nper = float(nper)
            pv = float(pv)
            if nper == 0:
                raise ZeroDivisionError("nper cannot be 0")
            if rate == 0:
                return -pv / nper
            return -(rate * pv) / (1 - (1 + rate) ** (-nper))

        def NPV(rate, *values):
            rate = float(rate)
            total = 0.0
            for i, v in enumerate(values):
                total += float(v) / ((1 + rate) ** (i + 1))
            return total

        def IRR(*values):
            if len(values) == 1 and isinstance(values[0], (list, tuple)):
                values = values[0]
            vals = [float(v) for v in values]
            r = 0.1
            for _ in range(100):
                npv_val = sum(v / ((1 + r) ** t) for t, v in enumerate(vals))
                derivative = sum(-t * v / ((1 + r) ** (t + 1)) for t, v in enumerate(vals))
                if derivative == 0:
                    break
                new_r = r - npv_val / derivative
                if abs(new_r - r) < 1e-6:
                    return new_r
                r = new_r
            return r

        def _sum_fn(*values):
            if len(values) == 1 and isinstance(values[0], (list, tuple)):
                return sum(values[0])
            return sum(values)

        eval_funcs = {
            "PMT": PMT,
            "NPV": NPV,
            "IRR": IRR,
            "abs": abs,
            "round": round,
            "min": min,
            "max": max,
            "sum": _sum_fn,
            "SUM": _sum_fn,
            "AVG": lambda *v: _sum_fn(*v) / (len(v[0]) if len(v) == 1 and isinstance(v[0], (list, tuple)) else max(len(v), 1)),
            "AVERAGE": lambda *v: _sum_fn(*v) / (len(v[0]) if len(v) == 1 and isinstance(v[0], (list, tuple)) else max(len(v), 1)),
            "IF": lambda cond, t, f: t if cond else f,
        }

        # Map column display names in formula to col_X keys using a single longest-first regex
        # so replacements never cascade into each other or into existing col_X keys.
        reserved_names = {k.lower() for k in eval_funcs.keys()}
        name_to_key = {}
        for col in columns_schema:
            cname = str(col.get("name", "")).strip()
            ckey = col["key"]
            if cname and cname.lower() not in reserved_names and cname != ckey:
                name_to_key[cname.lower()] = ckey

        if name_to_key:
            sorted_names = sorted(name_to_key.keys(), key=len, reverse=True)
            # Only match when not adjacent to word/identifier chars (and not immediately followed by '(' for function calls)
            pattern = r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(n) for n in sorted_names) + r")(?![A-Za-z0-9_])(?!\s*\()"
            expr = re.sub(
                pattern,
                lambda m: name_to_key[m.group(1).lower()],
                expr,
                flags=re.IGNORECASE,
            )

        try:
            parsed_ast = ast.parse(expr, mode="eval")
        except SyntaxError as se:
            return {"success": False, "message": f"Invalid formula syntax '{formula}': {str(se)}"}

        if sum(1 for _ in ast.walk(parsed_ast)) > MAX_FORMULA_NODES:
            return {"success": False, "message": "Formula is too complex."}

        updated_rows = []
        success_count = 0
        error_count = 0
        col_keys = [col["key"] for col in columns_schema]

        for r in all_rows:
            row_data = _parse_row_data(r.get("row_data", {}))
            if _is_row_empty(row_data):
                continue

            row_env = {col_k: _safe_float(row_data.get(col_k)) for col_k in col_keys}

            try:
                result = _safe_eval_node(parsed_ast, row_env, eval_funcs)
                if isinstance(result, float):
                    if not math.isfinite(result):
                        raise ValueError("Non-finite result")
                    result = round(result, 2)
                row_data[target_col_key] = str(result)
                success_count += 1
            except Exception:
                row_data[target_col_key] = "#VALUE!"
                error_count += 1

            updated_rows.append({
                "id": r["id"],
                "sheet_id": sheet_id,
                "row_index": r["row_index"],
                "row_data": row_data
            })

        if updated_rows:
            _bulk_upsert_rows(updated_rows)

        msg = f"Applied formula '{formula}' to column '{target_col_name}' ({target_col_key}) for {success_count} row(s)."
        if error_count > 0:
            msg += f" {error_count} row(s) resulted in #VALUE! errors."
        return {"success": True, "message": msg}

    except Exception as e:
        return {"success": False, "message": f"Error applying formula: {str(e)}"}
