"""
AI Chat Endpoint — uses Gemini function calling to parse user commands
and execute sheet operations.
"""
import base64
import os
import json
import logging
import re
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from dotenv import load_dotenv
from google import genai
from google.genai import types

from api.auth import AuthUser, assert_sheet_access, get_optional_user
from api.key_manager import gemini_pool
from api.security import ALLOWED_IMAGE_MIMES, MAX_IMAGE_BYTES, enforce_rate_limit, safe_error

logger = logging.getLogger(__name__)


from api.sheet_operations import (
    get_sheet_context,
    update_cell,
    update_row,
    insert_rows_at_position,
    delete_row,
    delete_rows_range,
    add_rows_at_end,
    clear_column,
    delete_column,
    add_column,
    rename_column,
    rename_sheet,
    find_row_by_content,
    cleanse_column,
    create_visualization,
    apply_formula_to_column,
)

load_dotenv()

if not gemini_pool.keys:
    print("⚠️  Warning: No Gemini API keys found. Chat endpoint will not work.")


def _get_gemini_model() -> str:
    model = os.getenv("GEMINI_MODEL", "").strip()
    if not model:
        raise RuntimeError(
            "GEMINI_MODEL is not configured in environment (.ENV). "
            "Please set GEMINI_MODEL to the exact Gemini model name."
        )
    return model


def _build_gemini_tools(raw_tools: list) -> list:
    use_json_schema = "parameters_json_schema" in types.FunctionDeclaration.model_fields
    declarations = []
    for t in raw_tools:
        fn = t.get("function", {})
        params = fn.get("parameters", {"type": "object", "properties": {}})
        kwargs = {
            "name": fn["name"],
            "description": fn.get("description", ""),
        }
        if use_json_schema:
            kwargs["parameters_json_schema"] = params
        else:
            kwargs["parameters"] = params
        declarations.append(types.FunctionDeclaration(**kwargs))
    return [types.Tool(function_declarations=declarations)]


def _parse_data_url(image_data: str) -> tuple[bytes, str]:
    """Decode a data URL (data:<mime>;base64,<data>) or raw base64 string."""
    s = image_data.strip()
    match = re.match(r"^data:([^;]+);base64,(.+)$", s, re.DOTALL)
    if match:
        mime_type = match.group(1).strip()
        b64_payload = match.group(2).strip()
    else:
        mime_type = "image/png"
        b64_payload = s
    return base64.b64decode(b64_payload), mime_type


def _extract_model_parts(response) -> tuple[list, str]:
    """Extract (function_calls, text_reply) from a Gemini generate_content response."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return [], ""
    content = getattr(candidates[0], "content", None)
    parts = getattr(content, "parts", None) or []

    function_calls = []
    text_chunks = []
    for part in parts:
        fc = getattr(part, "function_call", None)
        if fc is not None and getattr(fc, "name", None):
            function_calls.append(fc)
        elif getattr(part, "text", None) and not getattr(part, "thought", False):
            text_chunks.append(part.text)
    return function_calls, "\n".join(text_chunks).strip()


def _call_gemini_with_retry(model_name: str, contents: list, system_instruction: str = None, tools=None, max_retries: int = 3):
    """
    Calls Gemini API with automatic key rotation on rate-limit (429) / overload (503) errors.
    Returns the API response object.
    """
    current_key = gemini_pool.get_key()

    config_kwargs = {}
    if system_instruction:
        config_kwargs["system_instruction"] = system_instruction
    if tools:
        config_kwargs["tools"] = tools
        config_kwargs["tool_config"] = types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode="AUTO")
        )
    config = types.GenerateContentConfig(**config_kwargs)

    for attempt in range(max_retries):
        try:
            client = genai.Client(api_key=current_key)
            return client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
        except Exception as e:
            error_str = str(e).lower()
            is_retryable = any(tok in error_str for tok in ("429", "resource_exhausted", "rate", "quota", "too many", "503", "unavailable"))

            if is_retryable and attempt < max_retries - 1:
                logger.warning(f"Gemini retryable error on key ...{current_key[-4:]} (attempt {attempt + 1}/{max_retries}). Switching key...")
                gemini_pool.mark_rate_limited(current_key)
                current_key = gemini_pool.get_key()
            else:
                raise


chat_router = APIRouter()

# --- Tool Definitions (converted to Gemini FunctionDeclarations) ---
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "update_cell",
            "description": "Update the value of a specific cell in the sheet. Use this when the user wants to change/edit/modify a value in a specific row and column.",
            "parameters": {
                "type": "object",
                "properties": {
                    "row_index": {
                        "type": "integer",
                        "description": "The 1-based row number to update."
                    },
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0', 'col_1') to update. Map from the column name using the schema provided."
                    },
                    "new_value": {
                        "type": "string",
                        "description": "The new value to set in the cell."
                    },
                },
                "required": ["row_index", "column_key", "new_value"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_row",
            "description": "Update multiple cells simultaneously in a single row. Use this instead of update_cell if you need to modify more than one column for the SAME row.",
            "parameters": {
                "type": "object",
                "properties": {
                    "row_index": {
                        "type": "integer",
                        "description": "The 1-based row number to update."
                    },
                    "updates": {
                        "type": "object",
                        "description": "A JSON object mapping column keys (e.g. 'col_0', 'col_2') to their new values."
                    },
                },
                "required": ["row_index", "updates"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "insert_rows_at_position",
            "description": "Insert one or more new rows at a specific position in the sheet. Existing rows at and below that position are shifted down automatically. Use this whenever the user wants to add rows at a specific row number (not at the end).",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_row_index": {
                        "type": "integer",
                        "description": "The 1-based row position where the first new row should be inserted. Existing rows from this position onward will be shifted down."
                    },
                    "rows_data": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "description": "A JSON object mapping column keys (col_0, col_1, etc.) to values."
                        },
                        "description": "A list of row objects to insert. The first item goes at start_row_index, the second at start_row_index+1, etc."
                    },
                },
                "required": ["start_row_index", "rows_data"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_row",
            "description": "Delete a SINGLE row from the sheet. Rows below it shift up. ONLY use this for deleting exactly ONE row. For deleting multiple rows or a range, use delete_rows_range instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "row_index": {
                        "type": "integer",
                        "description": "The 1-based row number to delete."
                    },
                },
                "required": ["row_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_rows_range",
            "description": "Delete a range of rows (inclusive) from the sheet. All rows in the range are deleted at once and remaining rows are re-indexed correctly. ALWAYS use this when the user wants to delete more than one row (e.g., 'delete rows 6 to 9').",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_row_index": {
                        "type": "integer",
                        "description": "The 1-based row number of the first row to delete."
                    },
                    "end_row_index": {
                        "type": "integer",
                        "description": "The 1-based row number of the last row to delete (inclusive)."
                    },
                },
                "required": ["start_row_index", "end_row_index"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_rows_at_end",
            "description": "Add one or more rows at the end of the sheet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "rows_data": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "description": "Each item is a JSON object mapping column keys (col_0, col_1, etc.) to values."
                        },
                        "description": "A list of row objects to append at the end of the sheet."
                    },
                },
                "required": ["rows_data"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "clear_column",
            "description": "Clear/truncate all data in a specific column across all rows. The column itself remains in the schema but all values become empty/null. Use this when the user wants to empty a column's data without removing the column header.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0', 'col_3') to clear. Map from the column name using the schema."
                    },
                },
                "required": ["column_key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_column",
            "description": "Completely remove a column from the sheet — removes it from the column schema AND deletes the data from every row. The column will no longer appear in the table. Use this when the user wants to permanently remove/drop a column.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0', 'col_3') to delete. Map from the column name using the schema."
                    },
                },
                "required": ["column_key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_column",
            "description": "Add a new column to the sheet. Optionally set a default value for all existing rows. Use the 'position' parameter to insert at a specific index (0-based) — for example, to add before the last column, use position=N-1 where N is the number of columns. NEVER delete an existing column to reorder — use position instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_name": {
                        "type": "string",
                        "description": "The display name for the new column (e.g., 'Name', 'Status', 'Score')."
                    },
                    "default_value": {
                        "type": "string",
                        "description": "Optional default value to set in all existing rows for this new column. If not provided, existing rows will have no value for this column."
                    },
                    "position": {
                        "type": "integer",
                        "description": "Optional 0-based index in the column list where the new column should be inserted. If omitted, the column is added at the end. Use this to insert a column before another specific column."
                    },
                },
                "required": ["column_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_column",
            "description": "Rename a column's display name/header. Use this when the user wants to change what a column is called.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0', 'col_3') to rename. Map from the current column name using the schema."
                    },
                    "new_name": {
                        "type": "string",
                        "description": "The new display name for the column."
                    },
                },
                "required": ["column_key", "new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_sheet",
            "description": "Rename the sheet/file itself. Use this when the user wants to change the title or name of the current sheet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "new_name": {
                        "type": "string",
                        "description": "The new display name for the sheet."
                    },
                },
                "required": ["new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_row_by_content",
            "description": "Search the entire sheet for a row that contains a specific value in a specific column. Returns the row_index if found. Use this if the user asks to edit/delete a row by its content but you cannot find it in the SHEET DATA SAMPLE.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0') to search in."
                    },
                    "search_term": {
                        "type": "string",
                        "description": "The value to search for (e.g. 'Vibhuti')."
                    },
                },
                "required": ["column_key", "search_term"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "detect_anomalies",
            "description": "Scan the current sheet for data anomalies, errors, or inconsistencies using AI analysis. Use this when the user asks to 'find mistakes', 'detect anomalies', 'check for errors', or 'analyze the sheet'.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cleanse_column",
            "description": "Clean, parse, format, and standardize all data in a specific column. Use this when the user requests data cleansing, formatting dates, parsing currencies, standardizing text casing, or removing whitespaces.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The column key (e.g. 'col_0', 'col_1') to cleanse. Map from the column display name using the schema."
                    },
                    "cleanse_type": {
                        "type": "string",
                        "enum": ["whitespace", "text_case", "currency", "date"],
                        "description": "The type of cleansing operation to perform."
                    },
                    "target_format": {
                        "type": "string",
                        "description": "For 'date': 'YYYY-MM-DD', 'DD-MM-YYYY', 'MM/DD/YYYY', 'DD/MM/YYYY', or 'Month DD, YYYY'. For 'text_case': 'UPPER', 'LOWER', or 'TITLE'. For 'currency': empty."
                    }
                },
                "required": ["column_key", "cleanse_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_visualization",
            "description": "Generate chart data for a specified sheet and columns to visualize relationships. Use this when the user requests a chart, plot, visualization, or diagram.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_x": {
                        "type": "string",
                        "description": "The X-axis column key (e.g. 'col_0') or column display name."
                    },
                    "column_y": {
                        "type": "string",
                        "description": "The Y-axis column key (e.g. 'col_1') or column display name containing numeric values."
                    },
                    "chart_type": {
                        "type": "string",
                        "enum": ["bar", "line", "pie", "area"],
                        "description": "The style of chart to render."
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional title for the chart."
                    }
                },
                "required": ["column_x", "column_y", "chart_type"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "apply_formula_to_column",
            "description": "Apply a mathematical formula or financial model (e.g., PMT, NPV, IRR) to populate/update an entire column. Use this when the user asks to calculate values, apply formula to a column, or project numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "column_key": {
                        "type": "string",
                        "description": "The target column key (e.g. 'col_2') or display name to save calculations into."
                    },
                    "formula": {
                        "type": "string",
                        "description": "The formula to evaluate. Can refer to other column names (e.g. '=Sales - Expenses' or '=PMT(col_1/12, 60, -col_2)'). Use basic operators (+, -, *, /, **) and supported functions (PMT, NPV, IRR, round, abs)."
                    }
                },
                "required": ["column_key", "formula"]
            }
        }
    }
]

# Map function names to actual implementations
FUNCTION_MAP = {
    "update_cell": update_cell,
    "update_row": update_row,
    "insert_rows_at_position": insert_rows_at_position,
    "delete_row": delete_row,
    "delete_rows_range": delete_rows_range,
    "add_rows_at_end": add_rows_at_end,
    "clear_column": clear_column,
    "delete_column": delete_column,
    "add_column": add_column,
    "rename_column": rename_column,
    "rename_sheet": rename_sheet,
    "find_row_by_content": find_row_by_content,
    "detect_anomalies": lambda sheet_id: __import__("api.anomaly", fromlist=["analyze_sheet_anomalies"]).analyze_sheet_anomalies(sheet_id),
    "cleanse_column": cleanse_column,
    "create_visualization": create_visualization,
    "apply_formula_to_column": apply_formula_to_column,
}

# Read-only tools that do not mutate sheet data or schema
READ_ONLY_TOOLS = {"find_row_by_content", "detect_anomalies", "create_visualization"}


def _normalize_tool_args(func_name: str, raw_args) -> dict:
    """Safely parse and coerce LLM tool call arguments."""
    if isinstance(raw_args, dict):
        args = dict(raw_args)
    elif isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            args = dict(parsed) if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            args = {}
    else:
        args = {}

    # Never allow duplicate sheet_id kwarg from LLM output
    args.pop("sheet_id", None)

    # Coerce stringified JSON fields
    if "updates" in args and isinstance(args["updates"], str):
        try:
            parsed_updates = json.loads(args["updates"])
            if isinstance(parsed_updates, dict):
                args["updates"] = parsed_updates
        except json.JSONDecodeError:
            pass

    if "rows_data" in args and isinstance(args["rows_data"], str):
        try:
            parsed_rows = json.loads(args["rows_data"])
            if isinstance(parsed_rows, list):
                args["rows_data"] = parsed_rows
        except json.JSONDecodeError:
            pass

    # Coerce integer index fields
    for int_field in ("row_index", "start_row_index", "end_row_index", "position"):
        if int_field in args and args[int_field] is not None:
            try:
                args[int_field] = int(float(args[int_field]))
            except (TypeError, ValueError):
                pass

    return args


def _summarize_tool_result_for_llm(func_name: str, res: dict) -> dict:
    """Trim huge tool outputs before sending back to Gemini while preserving full payload for the frontend."""
    if not isinstance(res, dict):
        return {"result": str(res)}

    if func_name == "detect_anomalies" and isinstance(res.get("anomalies"), list):
        anomalies = res["anomalies"]
        return {
            "success": res.get("success", False),
            "summary": res.get("summary") or res.get("message", ""),
            "total_anomalies": len(anomalies),
            "sample_anomalies": anomalies[:20],
            "note": (
                f"Showing first 20 of {len(anomalies)} anomalies. All anomalies are highlighted in the UI grid."
                if len(anomalies) > 20 else "All anomalies are highlighted in the UI grid."
            ),
        }

    if func_name == "create_visualization" and isinstance(res.get("chart"), dict):
        chart = res["chart"]
        data = chart.get("data", [])
        return {
            "success": res.get("success", False),
            "message": res.get("message", ""),
            "chart_summary": {
                "type": chart.get("type"),
                "title": chart.get("title"),
                "label_x": chart.get("label_x"),
                "label_y": chart.get("label_y"),
                "point_count": len(data),
                "sample_points": data[:10],
            },
        }

    return res


class ChatRequest(BaseModel):
    sheet_id: str
    message: str
    history: list = []  # Previous messages: [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}]
    selected_context: list | None = None  # 2D cell selection from frontend
    image_data: str | None = None


def build_system_prompt(context: dict, selected_context: list | None = None) -> str:
    """Build the system prompt with sheet context and optional user selection."""
    columns_schema = context["columns_schema"]

    # Build column mapping table
    columns_info = ""
    for col in columns_schema:
        columns_info += f"  - Column Key: \"{col['key']}\" → Column Name: \"{col['name']}\"\n"

    # Build readable data table with column names mapped to values
    # This makes it unambiguous which row_index holds which data
    sample_rows_text = ""
    for row in context["sample_rows"]:
        row_data = row["row_data"]
        if isinstance(row_data, str):
            try:
                row_data = json.loads(row_data)
            except Exception:
                row_data = {}
        if not isinstance(row_data, dict):
            row_data = {}

        # Build a readable line: row_index=1 | TEST_ID="CW_M1_01" | OBJECTIVE="Verify..."
        parts = []
        for col in columns_schema:
            col_key = col["key"]
            col_name = col["name"]
            value = row_data.get(col_key, "")
            if value is not None:
                parts.append(f'{col_name}="{value}"')
        sample_rows_text += f"  row_index={row['row_index']} | {' | '.join(parts)}\n"

    # Build selected context text if the user has highlighted cells
    selected_context_text = ""
    has_selection = bool(selected_context and len(selected_context) > 0)
    if has_selection:
        sel_col_names = []
        sel_cell_count = 0
        sel_lines = []
        for sel in selected_context:
            data_map = sel.get("data", {}) if isinstance(sel, dict) else {}
            sel_parts = []
            for col_name, val in data_map.items():
                if col_name not in sel_col_names:
                    sel_col_names.append(col_name)
                sel_cell_count += 1
                sel_parts.append(f'{col_name}="{val}"')
            sel_lines.append(f"  row_index={sel.get('row_index')} | {' | '.join(sel_parts)}")

        cols_label = ", ".join(sel_col_names) if sel_col_names else "(none)"
        selected_context_text = (
            f"\n\n--- ACTIVE CELL SELECTION (DEFAULT SCOPE: {len(selected_context)} row(s), {sel_cell_count} cell(s), columns: {cols_label}) ---\n"
            "IMPORTANT: The user currently has these exact cells highlighted in the UI.\n"
            "You MUST treat ONLY this ACTIVE CELL SELECTION as the default scope for answering questions, calculations (sum, average, count, min, max, summary, analysis), and edits — "
            "even if the user does NOT say 'selected', 'this', 'these', or 'selection'.\n"
            "Do NOT include unselected rows or columns from SHEET DATA SAMPLE unless the user EXPLICITLY asks about the whole sheet, all rows, or data outside the selection.\n"
            + "\n".join(sel_lines)
            + "\n"
        )

    selection_rule = ""
    if has_selection:
        selection_rule = (
            "0. ACTIVE SELECTION PRIORITY (HIGHEST PRIORITY): Cells are currently selected in the UI. "
            "Default EVERY question, calculation, summary, and edit strictly to the ACTIVE CELL SELECTION only — "
            "the user does NOT need to mention 'selected' or 'these'. Only query/include the rest of the sheet if the user explicitly asks about 'the whole sheet', 'all rows', or 'entire table'.\n"
        )

    return f"""You are an AI assistant for SheetX, a spreadsheet editor. You help users edit their sheets using natural language.

CURRENT SHEET: "{context['file_name']}"
TOTAL ROWS BEYOND HEADERS: {context['total_rows']}
(Note: The data below shows a sample of up to {len(context['sample_rows'])} rows to save token space. The total number of rows is {context['total_rows']}).

COLUMN KEY MAPPING (you MUST use these exact column keys when calling tools):
{columns_info}

SHEET DATA SAMPLE (row_index is the database row identifier you must pass to tools):
{sample_rows_text}{selected_context_text}

CRITICAL RULES:
{selection_rule}1. COLUMN MAPPING: When the user refers to a column by its display name (e.g., "TEST_ID", "Name"), you MUST map it to the correct column key (e.g., "col_0", "col_1") using the COLUMN KEY MAPPING above.
2. ROW IDENTIFICATION: The "row_index" shown is the exact value you must pass to tools.
3. SEARCHING LARGE SHEETS: The SHEET DATA SAMPLE only shows the first few rows. If the user refers to a row by its content (e.g., "change Vibhuti's email") and you DO NOT see that content in the sample, you MUST call the `find_row_by_content` tool to search the database and find their row_index FIRST.
4. VERIFICATION: Once you have the row_index (either from the sample or the search tool), call the appropriate tool to perform the action.
5. If the user asks a question about the data (without wanting edits), just answer in plain text. Do NOT call any tool.
6. If the user's request is ambiguous, ask for clarification in plain text.
7. TOOL CHOICE for adding rows:
   - If the user specifies a ROW NUMBER to insert at (e.g., "add rows from row 10"), use insert_rows_at_position with that start_row_index.
   - If the user wants to add rows at the END of the sheet (or doesn't specify a position), use add_rows_at_end.
   - NEVER use add_rows_at_end when the user specifies a specific row position.
8. For insert_rows_at_position and add_rows_at_end, build each row_data object using ALL column keys from the schema.
9. Always confirm what you did after performing an action, including the row_index you modified.
10. COLUMN OPERATIONS: If the user says "remove", "delete", or "drop" a column:
    - If intent is clearly to remove completely (e.g., "delete the X column", "remove X completely"), use delete_column immediately. Do NOT ask for confirmation.
    - If intent is clearly to just clear data (e.g., "clear the X column", "empty X"), use clear_column immediately.
    - ONLY ask for clarification if the request is genuinely ambiguous.
11. Be ACTION-ORIENTED. If the user's intent is clear, execute immediately. Do not over-ask for confirmation.
12. NEVER DELETE EXISTING COLUMNS to reorder or insert new columns. Use the 'position' parameter in add_column to place new columns at the correct position.
13. PROACTIVE RENAMING (CRITICAL): If you are adding data into a generic/blank sheet where columns are named "A", "B", "C", etc., you MUST use the `rename_column` tool to give them meaningful names (e.g. "Student Name", "Subject", "Score") in the EXACT SAME RESPONSE as adding the data. Call multiple tools if needed!
14. WIDE VS LONG FORMAT (CRITICAL): When a user asks you to add data that spans multiple categories (like "3 subjects", "12 months", or "4 quarters"), you MUST generate the data in a WIDE FORMAT (one column per category) rather than a long format (normalized).
    - INCORRECT (Long): Row 1: Vibhuti / Math / 90, Row 2: Vibhuti / Science / 85.
    - CORRECT (Wide): Row 1: Vibhuti / 90 (under Math column) / 85 (under Science column).
    - If needed, use the `rename_column` tool to name the columns "Student", "Math", "Science", "English", etc., and use `add_column` if there aren't enough columns.
15. USER SLASH COMMANDS: The user might prefix their message with a slash command to clarify their intent. When you see these prefixes, pay special attention to the corresponding tool calls:
    - `/edit`: The user wants to modify, update, or edit existing cells, rows, or values. Use `update_cell` or `update_row` (or search for the row first using `find_row_by_content` if not in the sample).
    - `/add`: The user wants to add/insert new rows or columns. Use `add_rows_at_end`, `insert_rows_at_position`, or `add_column`.
    - `/delete`: The user wants to delete rows or columns. Use `delete_row`, `delete_rows_range`, or `delete_column`.
    - `/anomaly_detect`: The user wants to scan the current sheet for errors or anomalies. Use `detect_anomalies`.
    - `/rename`: The user wants to rename a column or the sheet itself. Use `rename_column` for a column header, or `rename_sheet` for the sheet title.
    - `/clear`: The user wants to empty all values in a column while keeping its header. Use `clear_column`.
    - `/cleanse`: The user wants to cleanse, standardise, or format a column (whitespace, capitalization, dates, or currencies). Use `cleanse_column`.
    - `/visualize`: The user wants to create a chart (bar, line, pie, area) comparing two columns. Use `create_visualization`.
    - `/formula`: The user wants to apply a formula (mathematical or financial functions like PMT) across all cells in a column. Use `apply_formula_to_column`.
16. VISUALIZATION AND CHARTS (CRITICAL): When asked to generate a chart, plot, or visualization, you MUST ONLY call the `create_visualization` tool. NEVER generate markdown image links (e.g. quickchart.io URLs) or ascii charts in your response text. Our frontend has a native interactive chart component that will automatically render the tool's output.
"""


@chat_router.post("/chat")
async def chat_with_ai(
    req: ChatRequest,
    request: Request,
    user: AuthUser | None = Depends(get_optional_user),
):
    """Process a chat message using Gemini AI with function calling."""
    enforce_rate_limit(request, "chat", user.id if user else None, auth_max=30, anon_max=10, window_seconds=60)

    # Authorize sheet access BEFORE loading context or calling Gemini
    meta = assert_sheet_access(req.sheet_id, user)
    req.sheet_id = meta["id"]

    if not gemini_pool.keys:
        raise HTTPException(status_code=500, detail="AI service is not configured.")

    try:
        model_name = _get_gemini_model()
    except RuntimeError as e:
        raise safe_error(logger, "GEMINI_MODEL missing", e, public_message="AI service is not configured.")

    # 1. Get sheet context
    context = get_sheet_context(req.sheet_id)
    if "error" in context:
        raise HTTPException(status_code=404, detail="Sheet not found.")

    # 2. Build Gemini contents with conversation history
    system_prompt = build_system_prompt(context, req.selected_context)
    contents = []

    # Inject previous conversation history (last 10 valid messages max to stay within context limits)
    if req.history:
        for msg in req.history[-10:]:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            content = msg.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                gemini_role = "model" if role == "assistant" else "user"
                contents.append(
                    types.Content(role=gemini_role, parts=[types.Part.from_text(text=content)])
                )

    # Add current user message
    user_text = (req.message or "").strip()
    selection_prefix = ""
    if req.selected_context and len(req.selected_context) > 0:
        sel_rows = len(req.selected_context)
        sel_cols = []
        for sel in req.selected_context:
            for col_name in (sel.get("data", {}) if isinstance(sel, dict) else {}):
                if col_name not in sel_cols:
                    sel_cols.append(col_name)
        cols_hint = f", columns: {', '.join(sel_cols)}" if sel_cols else ""
        selection_prefix = (
            f"[Active UI selection: {sel_rows} row(s){cols_hint}. "
            "Answer/calculate/edit based ONLY on these selected cells unless I explicitly ask about the whole sheet.]\n\n"
        )

    user_parts = []
    if req.image_data:
        if not user_text:
            user_text = "Analyze this attached image and help me update or answer questions about the sheet."
        user_parts.append(types.Part.from_text(text=f"{selection_prefix}{user_text}"))
        if len(req.image_data) > (MAX_IMAGE_BYTES * 2):
            raise HTTPException(status_code=413, detail="Attached image is too large.")
        try:
            img_bytes, mime_type = _parse_data_url(req.image_data)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid image data.")
        if mime_type.lower() not in ALLOWED_IMAGE_MIMES:
            raise HTTPException(status_code=400, detail="Unsupported image format. Use PNG, JPEG, WebP, or GIF.")
        if len(img_bytes) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Attached image exceeds the 5 MB limit.")
        user_parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime_type))
    else:
        if not user_text:
            raise HTTPException(status_code=400, detail="Message cannot be empty.")
        user_parts.append(types.Part.from_text(text=f"{selection_prefix}{user_text}"))

    contents.append(types.Content(role="user", parts=user_parts))

    gemini_tools = _build_gemini_tools(TOOLS)

    # 3. Call Gemini with key rotation
    try:
        response = _call_gemini_with_retry(
            model_name=model_name,
            contents=contents,
            system_instruction=system_prompt,
            tools=gemini_tools,
        )
    except Exception as e:
        raise safe_error(logger, "Gemini API error", e, status_code=502, public_message="AI service failed to respond. Please try again.")

    # 4. Process the response
    function_calls, reply_text = _extract_model_parts(response)

    action_performed = False
    data_modified = False
    results = []
    followup_failed = False

    # Allow up to 5 iterations of tool calling to support complex multi-step reasoning
    MAX_ITERATIONS = 5
    for iteration in range(MAX_ITERATIONS):
        if not function_calls:
            break

        action_performed = True

        # Preserve exact model Content (including any thought signatures for Gemini 2.5+/3)
        model_content = response.candidates[0].content
        contents.append(model_content)

        # Prepare tool calls; execute delete_row calls in descending row_index order
        # so deleting an earlier row in the same batch doesn't shift later targets!
        prepared_calls = []
        for idx, fc in enumerate(function_calls):
            func_name = fc.name
            raw_args = dict(fc.args) if fc.args is not None else {}
            args = _normalize_tool_args(func_name, raw_args)
            prepared_calls.append((idx, fc, func_name, args))

        delete_calls = [p for p in prepared_calls if p[2] == "delete_row" and isinstance(p[3].get("row_index"), int)]
        other_calls = [p for p in prepared_calls if not (p[2] == "delete_row" and isinstance(p[3].get("row_index"), int))]
        delete_calls.sort(key=lambda p: p[3]["row_index"], reverse=True)
        execution_order = other_calls + delete_calls

        result_by_idx = {}
        for orig_idx, fc, func_name, args in execution_order:
            func = FUNCTION_MAP.get(func_name)
            if not func:
                res = {"success": False, "message": f"Unknown function: {func_name}"}
            else:
                try:
                    res = func(sheet_id=req.sheet_id, **args)
                    if res.get("success") and func_name not in READ_ONLY_TOOLS:
                        data_modified = True
                except TypeError:
                    res = {"success": False, "message": f"Invalid arguments for {func_name}."}
                except Exception as e:
                    logger.exception("Tool execution failed for %s: %s", func_name, e)
                    res = {"success": False, "message": f"Operation '{func_name}' failed."}
            result_by_idx[orig_idx] = (fc, func_name, res)

        # Append function responses in the original call order as a single user Content
        response_parts = []
        for orig_idx in range(len(prepared_calls)):
            fc, func_name, res = result_by_idx[orig_idx]
            results.append(res)
            llm_res = _summarize_tool_result_for_llm(func_name, res)
            response_parts.append(
                types.Part.from_function_response(name=func_name, response=llm_res)
            )
        contents.append(types.Content(role="user", parts=response_parts))

        # Call Gemini again to get the next step or final summary
        try:
            response = _call_gemini_with_retry(
                model_name=model_name,
                contents=contents,
                system_instruction=system_prompt,
                tools=gemini_tools,
            )
            function_calls, reply_text = _extract_model_parts(response)
        except Exception as e:
            logger.error(f"Followup error: {str(e)}")
            followup_failed = True
            break

    fallback_lines = [r.get("message") or r.get("summary") or "" for r in results]
    fallback_text = "\n".join([line for line in fallback_lines if line])
    final_reply = (reply_text if (reply_text and not followup_failed) else "") or fallback_text
    all_success = all(r.get("success", False) for r in results) if results else True

    return {
        "reply": final_reply,
        "action_performed": action_performed,
        "data_modified": data_modified,
        "success": all_success,
        "details": results,
    }
