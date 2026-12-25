import os
import json
import logging
import re
from google import genai
from google.genai import types

from api.sheet_operations import get_sheet_context, get_all_rows
from api.key_manager import gemini_pool

logger = logging.getLogger(__name__)

def analyze_sheet_anomalies(sheet_id: str):
    """
    Fetches a sample of data, uses Gemini AI to infer strict rules,
    and then programmatically scans the ENTIRE sheet against those rules.
    Returns a list of anomalies with severity and message.
    """
    if not gemini_pool.keys:
        return {"success": False, "message": "No Gemini API keys configured"}

    model_name = os.getenv("GEMINI_MODEL", "").strip()
    if not model_name:
        return {"success": False, "message": "GEMINI_MODEL is not configured in environment (.ENV). Please set GEMINI_MODEL to the exact Gemini model name."}

    # 1. Fetch Schema and Sample Rows for Rule Generation
    context = get_sheet_context(sheet_id)
    if "error" in context:
        return {"success": False, "message": context["error"]}

    columns_schema = context["columns_schema"]
    sample_rows = context["sample_rows"]
    
    sheet_sample = []
    for row in sample_rows:
        row_data = row["row_data"]
        if isinstance(row_data, str):
            try:
                row_data = json.loads(row_data)
            except:
                row_data = {}
        sheet_sample.append({
            "row_index": row["row_index"],
            "data": row_data
        })

    prompt = f"""You are a data integrity rule-generation engine.
Analyze the following spreadsheet sample and generate a strict JSON ruleset to validate the REST of the spreadsheet programmatically.

SHEET NAME: {context['file_name']}
COLUMNS: {json.dumps(columns_schema)}

SAMPLE DATA (first 50 rows):
{json.dumps(sheet_sample, indent=2)}

INSTRUCTIONS:
For every column, determine the expected pattern. Create a rule configuration that a Python script will execute.
Look for:
- EXPECTED TYPE (number, string, email, categorical, boolean)
- ALLOWED VALUES: If a column has only a specific set of distinct categorical values (like "yes", "no" or "true", "false"), list them strictly in lower case.
- REGEX PATTERN: A python regex. EXTREMELY IMPORTANT: For Date columns, YOU MUST provide a regex like "^\\d{{4}}-\\d{{2}}-\\d{{2}}$" (for YYYY-MM-DD). For Email columns, provide an email regex. For Amount/Price columns that must be positive, provide a regex like "^[0-9]+(\\.[0-9]+)?$". 
- NO REPEATED WORDS: If a column like "Name" should not have duplicate consecutive words (e.g., "vinay vinay titarmare"), set this to `true`.

IMPORTANT: You are also responsible for deciding the SEVERITY if this rule fails. 
Use "error" (red error) for blatant math/type errors (text in numbers column) or unexpected categorical values (e.g., "hoooo" instead of "yes"/"no") or completely invalid dates.
Use "warning" (yellow typo) for potential typos, strange name formats, or minor numeric anomalies (e.g., negative amounts when positive is expected, if it's not a fatal error).

RETURN ONLY A JSON OBJECT with the following strict structure:
{{
  "rules": {{
    "col_0": {{
      "type": "string" | "number" | "email" | "categorical" | "boolean",
      "allowed_values": ["yes", "no"], 
      "regex_pattern": "^[0-9]+@domain\\\\.com$", 
      "regex_description": "Explanation of what this regex expects",
      "no_repeated_words": true | false,
      "severity_if_failed": "error" | "warning"
    }}
  }}
}}
Make sure to escape regex slashes properly for JSON! 
If a column doesn't need a regex, set `regex_pattern` to null.
If a column isn't categorical, set `allowed_values` to null.
"""

    # 2. Ask Gemini for Rules (with key rotation)
    try:
        current_key = gemini_pool.get_key()
        max_retries = 3
        result_json = None

        for attempt in range(max_retries):
            try:
                client = genai.Client(api_key=current_key)
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                content = (response.text if response and response.text else "{}").strip()
                parsed = json.loads(content)
                result_json = parsed if isinstance(parsed, dict) else {}
                break
            except Exception as e:
                error_str = str(e).lower()
                is_retryable = any(tok in error_str for tok in ("429", "resource_exhausted", "rate", "quota", "too many", "503", "unavailable"))

                if is_retryable and attempt < max_retries - 1:
                    logger.warning(f"Gemini retryable error on key ...{current_key[-4:]} (attempt {attempt + 1}/{max_retries}). Switching key...")
                    gemini_pool.mark_rate_limited(current_key)
                    current_key = gemini_pool.get_key()
                else:
                    raise

        rules = result_json.get("rules", {}) if isinstance(result_json, dict) else {}
        if not isinstance(rules, dict):
            rules = {}
    except Exception as e:
        logger.error(f"Rule generation failed: {str(e)}")
        return {"success": False, "message": f"Rule generation failed: {str(e)}"}

    # 3. Validation Phase - Fetch ALL rows
    all_rows = get_all_rows(sheet_id)
    anomalies = []
    
    for row in all_rows:
        row_idx = row["row_index"]
        rd = row["row_data"]
        if isinstance(rd, str):
            try:
                rd = json.loads(rd)
            except:
                rd = {}
                
        for col_key, rule in rules.items():
            # Apply programmatic checking
            raw_val = rd.get(col_key)
            if raw_val is None:
                continue # Ignore null/missing cells
            val = str(raw_val).strip()
            if not val:
                continue # Ignore empty cells for now 
                
            expected_type = rule.get("type", "string")
            allowed_values = rule.get("allowed_values")
            regex_pattern = rule.get("regex_pattern")
            regex_desc = rule.get("regex_description", "Invalid pattern")
            no_repeated = rule.get("no_repeated_words", False)
            severity = rule.get("severity_if_failed", "warning")
            
            is_valid = True
            message = ""
            
            # Type Test
            if expected_type == "number":
                try:
                    float(val)
                except ValueError:
                    is_valid = False
                    message = f"Expected number, found text: '{val}'"
            
            # Categorical Test
            if is_valid and allowed_values and isinstance(allowed_values, list):
                if val.lower() not in [str(v).lower() for v in allowed_values]:
                    is_valid = False
                    message = f"Value '{val}' not in allowed list: {', '.join([str(v) for v in allowed_values])}"
            
            # Repeated Words Test
            if is_valid and no_repeated:
                words = val.lower().split()
                if any(words[i] == words[i+1] for i in range(len(words)-1)):
                    is_valid = False
                    message = f"Repeated word detected in '{val}'"
                    
            # Regex Test
            if is_valid and regex_pattern:
                try:
                    if not re.search(regex_pattern, val):
                        is_valid = False
                        message = f"Failed Pattern ({regex_desc}): '{val}'"
                except re.error:
                    pass # ignore broken regexes generated by LLM
                    
            if not is_valid:
                anomalies.append({
                    "row_index": row_idx,
                    "column_key": col_key,
                    "severity": severity,
                    "message": message
                })

    summary = f"Generated rules and scanned {len(all_rows)} rows. Found {len(anomalies)} anomalies."
    return {
        "success": True,
        "anomalies": anomalies,
        "summary": summary,
        "message": summary,
    }
