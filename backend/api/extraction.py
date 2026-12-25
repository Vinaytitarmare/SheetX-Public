import json
import os
import tempfile
import logging
import concurrent.futures
import time
from typing import Any
import cv2
import numpy as np
import fitz  # PyMuPDF
from google import genai
from google.genai import types
from dotenv import load_dotenv
from api.key_manager import gemini_pool

load_dotenv()
logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """
You are a Computer Vision specialist for 'SheetX'. Your task is to extract university Gazette data using a STRICT TWO-PASS PROTOCOL for absolute accuracy.

**Two-Pass Anchor-Based Scan Protocol**

**Pass 1 (Anchor Lock):**
1. Identify the 'Roll No' or 'Identification' column block.
2. Scan horizontally to lock the exact sequence of 'Subject Headers'.
3. Locate the 'Total' or 'Result' boundary column to mark the end of the data row.
4. **Identify Max Marks:** Look for a 'MAX' row or indicators in headers to determine if a subject is out of 100 or 50 marks.

**Pass 2 (Mapping):**
1. Scan horizontally across each student row.
2. For each identified subject header from Pass 1, strictly map the numbers found directly beneath it.
3. If a column is blank, return 'AA' or 0. DO NOT SHIFT columns. The exact spatial position must be maintained.
4. Extract all numeric marks (Internal/External components and Subtotals) as exactly seen. Extract the Subtotal for each subject if present.

**Critical Rules for Absolute Accuracy:**
- **Exclude Non-Credit/Audit/Incentive Subjects:** Completely IGNORE subjects that do not count toward the grand total (e.g., Audit courses, Incentive, E/S, C/U-P, etc.) or subjects where the marks are given as letter grades (like O, A+, A, B) instead of numeric marks. Do NOT include them in your output.
- **CRITICAL OCR WARNING - SGPA DIGIT 6 vs 4:** The document font frequently causes the digit '6' to look almost exactly like a '4' (e.g., the value 7.65 is extremely commonly misread as 7.45). Look incredibly closely at the left-side curve. The digit '6' has a rounded, curved left side, whereas '4' has a sharp, straight diagonal line. Pay extra attention to the SGPA value. If you extract a '4' in the SGPA, zoom in and triple-check the curvature—it is highly likely to be a '6'.
- **Math Verification & Self-Correction:** The sum of all individual subject `total` marks MUST mathematically equal the printed "Grand_Total". Before finalizing the JSON, verify this math. If your extracted subject totals do not sum up to the Grand Total, you have likely misread a digit (e.g., confusing 5 and 6, 1 and 7, 3 and 8, or missing a subject). Re-examine the image to locate the OCR hallucination and correct the specific subject score so that the sum perfectly matches the printed Grand Total.
- **PASSING CRITERIA:**
  - Subjects with 100 marks: Passing score is 45.
  - Subjects with 50 marks: Combined passing score is 22.
  - A student's overall 'Result' should be 'FAIL' if any subject is below these thresholds.
- **MAX MARKS EXTRACTION:** Identify the max marks for each subject (often in a 'MAX' row or header). Include this as `"max": 50` or `"max": 100` inside the subject's JSON object.
- **Name Extraction & OCR Artifacts:** Extract names carefully. The font may cause the letter 'S' to look like 'B' or 'K' to look like 'N'. Use contextual common sense to correct obvious OCR misreads of common Indian surnames (e.g., correct "BHUNLA" to "SHUKLA", and "BAHA" to "SAHA"). HOWEVER, do NOT aggressively autocorrect genuinely rare names or similar-looking names (e.g., preserve "RONIT", do not change to "ROHIT"; preserve "BAMBAL", do not change to "BANSAL"; preserve "MEDHAJ", do not change to "MEGHAJ" or "MEDHA").
- **Table Borders vs Numbers:** BE EXTREMELY CAREFUL not to misinterpret vertical separator lines, borders, or artifacts as the number "1". If a subject column is blank or empty, output "AA" or 0. Never guess a "1" unless you clearly see the digit.
- Do NOT reorder data.
- The JSON output keys must exactly match the visual sequence: [Identity] -> [Subject Marks 1 to N] -> [Total/Result/SGPA].

**Output Format (Strict Array):**
[
  {
    "Roll_Number": "...",
    "Name": "...",
    "Mother_Name": "...",
    "Marks": {
      "SUBJECT_1": {
        "marks": [internal, external],
        "total": subtotal,
        "max": 100
      }
    },
    "Grand_Total": 546,
    "Result": "PASS",
    "SGPA": 7.78
  }
]
"""

HEADER_INJECTION_PROMPT_TEMPLATE = """
CRITICAL INSTRUCTION — SCHEMA LOCK:
The headers for this document have already been determined from the first page.
You MUST use EXACTLY these subject column names in your output, in this EXACT order:
{headers_json}

Do NOT invent new column names. Do NOT reorder them. Map data spatially to these headers.
If a subject column has no data for a student on this page, use "AA" or 0.
CRITICAL: Do NOT extract or include any extra non-credit, audit, or incentive subjects (like E/S) that only have letter grades.
"""


def enhance_image_for_extraction(image_path: str) -> str:
    """
    Applies OpenCV high-res upscaling to simulate 600 DPI for better OCR yields.
    Skips binary thresholding to prevent destroying shadowed smartphone captures.
    Returns path to the newly saved enhanced image.
    """
    img = cv2.imread(image_path)
    if img is None:
        return image_path
        
    # Prevent massive API payloads by capping the upscale if the photo is already huge
    (h, w) = img.shape[:2]
    max_dim = 4000
    scale = 2.5
    if max(h, w) * scale > max_dim:
        scale = max_dim / max(h, w)
        if scale < 1.0: scale = 1.0 # Guarantee we never downscale
        
    if scale > 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    
    # Save as high-quality JPEG to keep payload lightweight (under 20MB)
    fd, temp_path = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    cv2.imwrite(temp_path, img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    
    return temp_path

def convert_pdf_to_images(pdf_path: str, dpi: int = 400) -> list[str]:
    """Converts a PDF into a list of image paths at the given DPI."""
    doc = fitz.open(pdf_path)
    image_paths = []
    
    zoom = dpi / 72  # Default PDF resolution is 72 DPI
    matrix = fitz.Matrix(zoom, zoom)
    
    for i in range(len(doc)):
        page = doc.load_page(i)
        pix = page.get_pixmap(matrix=matrix)
        fd, temp_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        pix.save(temp_path)
        image_paths.append(temp_path)
        
    doc.close()
    return image_paths


def _process_single_page(image_path: str, api_key: str, page_index: int, injected_headers: list | None = None, max_retries: int = 10) -> list[dict]:
    """
    Processes a single gazette page image through Gemini.
    Uses the provided api_key and retries with a new key on both 429 rate-limit and 503 server overload errors.
    Implements aggressive backoff strategy (up to 60s) for server overload.
    Returns a list of raw record dicts for this page.
    """
    current_key = api_key
    enhanced_path = None
    
    for attempt in range(max_retries):
        uploaded_file = None
        client = None
        try:
            # Create a thread-safe local client with the current key
            client = genai.Client(api_key=current_key)
            
            # Enhance image (only on first attempt)
            if enhanced_path is None:
                enhanced_path = enhance_image_for_extraction(image_path)
            
            # Upload to Gemini using the new SDK
            uploaded_file = client.files.upload(file=enhanced_path)
            
            # Build prompt
            prompt_text = "Parse this specific university gazette page and return the JSON array exactly as requested."
            if injected_headers:
                prompt_text = HEADER_INJECTION_PROMPT_TEMPLATE.format(
                    headers_json=json.dumps(injected_headers)
                ) + "\n" + prompt_text
            
            logger.info(f"Page {page_index + 1}: Sending to Gemini (key ...{current_key[-4:]}) - attempt {attempt + 1}/{max_retries}")
            
            response = client.models.generate_content(
                model=os.getenv("GEMINI_MODEL", "").strip() or "gemini-flash-latest",
                contents=[uploaded_file, prompt_text],
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type='application/json',
                    temperature=0.0,
                    safety_settings=[
                        types.SafetySetting(category=types.HarmCategory.HARM_CATEGORY_HARASSMENT, threshold=types.HarmBlockThreshold.BLOCK_NONE),
                        types.SafetySetting(category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH, threshold=types.HarmBlockThreshold.BLOCK_NONE),
                        types.SafetySetting(category=types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT, threshold=types.HarmBlockThreshold.BLOCK_NONE),
                        types.SafetySetting(category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT, threshold=types.HarmBlockThreshold.BLOCK_NONE),
                    ]
                )
            )
            
            raw_output = response.text.strip() if response and response.text else ""
            records = json.loads(raw_output) if raw_output else []
            logger.info(f"Page {page_index + 1}: Extracted {len(records)} records successfully.")
            return records
            
        except Exception as e:
            error_str = str(e).lower()
            logger.error(f"Page {page_index + 1} - Full Error Detail: {str(e)}")
            
            is_rate_limit = "429" in error_str or "resource_exhausted" in error_str or "rate" in error_str or "quota" in error_str
            is_server_overload = "503" in error_str or "unavailable" in error_str or "service" in error_str
            
            if attempt < max_retries - 1:
                if is_rate_limit:
                    logger.warning(f"Page {page_index + 1}: Rate limited on key ...{current_key[-4:]} (attempt {attempt + 1}/{max_retries}). Switching key...")
                    gemini_pool.mark_rate_limited(current_key)
                    current_key = gemini_pool.get_key()
                    # Small delay before retrying with new key
                    time.sleep(0.5)
                elif is_server_overload:
                    # Aggressive backoff for 503 errors: 3s, 5s, 8s, 13s, 21s, 34s, 55s
                    sleep_time = min(60, (1.6 ** attempt) + 2)
                    # Add small random jitter (0-2s) to prevent thundering herd
                    jitter = __import__('random').uniform(0, 2)
                    total_sleep = sleep_time + jitter
                    logger.warning(f"Page {page_index + 1}: Server overloaded (503). Switching key and retrying in {total_sleep:.1f}s... (attempt {attempt + 1}/{max_retries})")
                    # Also switch keys on 503 to spread load across different quota buckets
                    gemini_pool.mark_rate_limited(current_key)
                    current_key = gemini_pool.get_key()
                    time.sleep(total_sleep)
                else:
                    # Generic backoff for other errors
                    sleep_time = 2 * (attempt + 1)
                    logger.warning(f"Page {page_index + 1}: Error (attempt {attempt + 1}/{max_retries}): {e}. Retrying in {sleep_time}s...")
                    time.sleep(sleep_time)
            else:
                logger.error(f"Page {page_index + 1}: FAILED after {max_retries} attempts: {e}")
                raise
        finally:
            # Cleanup uploaded file from Gemini storage after each attempt
            if client and uploaded_file and uploaded_file.name:
                try:
                    client.files.delete(name=uploaded_file.name)
                except Exception:
                    pass
    
    return []  # Should not reach here


def extract_gazette_data(file_path: str) -> list:
    """
    Extracts structured data from a Gazette image/PDF using Gemini.
    
    For single images: processes with one key.
    For PDFs: processes each page in parallel with a unique key per page,
    using schema-lock to maintain column consistency across pages.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    # Verify we have keys available
    if not gemini_pool.keys:
        raise ValueError("No Gemini API Keys configured. Set GEMINI_API_KEY_1 through GEMINI_API_KEY_20 (or GEMINI_API_KEY as fallback).")

    image_paths = []
    is_pdf = file_path.lower().endswith('.pdf')
    
    if is_pdf:
        logger.info(f"Decoding PDF {file_path} to images ")
        image_paths = convert_pdf_to_images(file_path)
        logger.info(f"PDF has {len(image_paths)} pages.")
    else:
        image_paths = [file_path]

    all_records_raw = []
    
    try:
        if len(image_paths) == 1:
            # ── Single page: simple processing ──
            key = gemini_pool.get_key()
            records = _process_single_page(image_paths[0], key, page_index=0)
            all_records_raw = records
        else:
            # ── Multi-page PDF: parallel processing with 1 key per page ──
            n_pages = len(image_paths)
            keys = gemini_pool.get_available_keys(n_pages)
            
            # PASS 1: Process page 1 first to establish schema lock
            logger.info("Pass 1: Processing page 1 to establish schema lock...")
            page1_records = _process_single_page(image_paths[0], keys[0], page_index=0)
            all_records_raw.extend(page1_records)
            
            # Extract headers from page 1 for schema lock
            schema_headers = None
            if page1_records:
                first_record = page1_records[0]
                marks = first_record.get("Marks", {})
                if marks:
                    schema_headers = list(marks.keys())
                    logger.info(f"Schema lock established with {len(schema_headers)} subjects: {schema_headers}")
            
            # PASS 2: Process remaining pages in parallel with header injection
            if n_pages > 1:
                remaining_pages = list(range(1, n_pages))
                remaining_keys = keys[1:]
                
                max_workers = 3  # Keep at 1 to avoid 503 "Server Overloaded" errors
                logger.info(f"Pass 2: Processing {len(remaining_pages)} remaining pages with {max_workers} parallel worker(s)...")
                
                # Dict to hold results keyed by page index for ordered assembly
                page_results = {}
                
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                    future_to_page = {}
                    for i, page_idx in enumerate(remaining_pages):
                        # Stagger the start of each worker by 3s to spread load and avoid thundering herd
                        if i > 0:
                            time.sleep(3.0)
                            
                        future = executor.submit(
                            _process_single_page,
                            image_paths[page_idx],
                            remaining_keys[i % len(remaining_keys)],  # Round-robin key assignment
                            page_idx,
                            schema_headers
                        )
                        future_to_page[future] = page_idx
                    
                    for future in concurrent.futures.as_completed(future_to_page):
                        page_idx = future_to_page[future]
                        try:
                            records = future.result()
                            page_results[page_idx] = records
                            logger.info(f"Page {page_idx + 1}: Completed with {len(records)} records.")
                        except Exception as e:
                            logger.error(f"Page {page_idx + 1}: FAILED - {e}")
                            page_results[page_idx] = [{"Roll_Number": f"--- PAGE {page_idx + 1} FAILED ---", "Name": str(e), "Marks": {}}]
                
                # Assemble results in page order
                for page_idx in sorted(page_results.keys()):
                    all_records_raw.extend(page_results[page_idx])
        
        # ── Post-Processing: Flatten JSON to tabular rows ──
        flattened_records = []
        subject_max_marks = {}  # Track max marks for each subject to use in stats

        for record in all_records_raw:
            flat_row = {
                "Roll_Number": record.get("Roll_Number", ""),
                "Name": record.get("Name", ""),
                "Mother_Name": record.get("Mother_Name", ""),
                "Result": record.get("Result", ""),
                "SGPA": record.get("SGPA", 0.0)
            }
            
            # Calculate Percentage (SGPA * 9.5)
            try:
                sgpa_val = float(flat_row["SGPA"])
                flat_row["Percentage"] = round(sgpa_val * 9.5, 2)
            except:
                flat_row["Percentage"] = ""
            
            grand_total_calculated = 0
            math_conflict = False
            error_details = []
            
            marks = record.get("Marks", {})
            for subj_key, subj_vals in marks.items():
                short_subj = subj_key[:30]
                
                if isinstance(subj_vals, dict):
                    components = subj_vals.get("marks", [])
                    subtotal = subj_vals.get("total")
                    subj_max = subj_vals.get("max")
                    
                    if subj_max:
                        try:
                            subject_max_marks[short_subj] = int(subj_max)
                        except: pass

                    comp_sum = 0
                    for i, val in enumerate(components):
                        flat_row[f"{short_subj}_M{i+1}"] = val
                        if str(val).isdigit():
                            comp_sum += int(val)
                        elif str(val).upper() in ['AA','AB']:
                            math_conflict = True
                            error_details.append(f"{short_subj} has {val}")
                    
                    if subtotal is not None and str(subtotal).isdigit():
                        flat_row[f"{short_subj}_Total"] = subtotal
                        grand_total_calculated += int(subtotal)
                        if comp_sum != int(subtotal) and len(components) > 0:
                            math_conflict = True
                            error_details.append(f"{short_subj} Math Error ({comp_sum}!={subtotal})")
                    else:
                        if subtotal is not None:
                            flat_row[f"{short_subj}_Total"] = subtotal
                        else:
                            flat_row[f"{short_subj}_Total"] = comp_sum
                        grand_total_calculated += comp_sum
                
                elif isinstance(subj_vals, list):
                    subj_sum = 0
                    if len(subj_vals) > 1:
                        components = subj_vals[:-1]
                        subtotal = subj_vals[-1]
                        
                        comp_sum = 0
                        for i, val in enumerate(components):
                            flat_row[f"{short_subj}_M{i+1}"] = val
                            if str(val).isdigit():
                                comp_sum += int(val)
                            elif str(val).upper() in ['AA','AB']:
                                math_conflict = True
                                error_details.append(f"{short_subj} has {val}")
                        
                        flat_row[f"{short_subj}_Total"] = subtotal
                        if str(subtotal).isdigit():
                            grand_total_calculated += int(subtotal)
                            if comp_sum != int(subtotal):
                                math_conflict = True
                                error_details.append(f"{short_subj} Math Error ({comp_sum}!={subtotal})")
                        else:
                            grand_total_calculated += comp_sum
                    else:
                        for i, val in enumerate(subj_vals):
                            flat_row[f"{short_subj}_M{i+1}"] = val
                            if str(val).isdigit():
                                grand_total_calculated += int(val)
                else:
                    flat_row[f"{short_subj}_Marks"] = subj_vals
                    if str(subj_vals).isdigit():
                        grand_total_calculated += int(subj_vals)

            extracted_total = record.get("Grand_Total", record.get("Total_Obtained", 0))
            flat_row["Total_Extracted"] = extracted_total

            try:
                ext_total_int = int(extracted_total)
            except:
                ext_total_int = 0

            if grand_total_calculated != ext_total_int:
                math_conflict = True
                error_details.append(f"Grand Total Error ({grand_total_calculated}!={ext_total_int})")

            flat_row["Math_Conflict"] = "TRUE" if math_conflict else "FALSE"
            if error_details:
                flat_row["Error_Details"] = " | ".join(error_details)
            else:
                flat_row["Error_Details"] = ""
            
            flattened_records.append(flat_row)
            
        # Calculate subject-wise AND overall statistical analysis
        if flattened_records:
            # Include subject totals, single-mark subjects, AND the overall student 'Percentage' column
            total_cols = [c for c in flattened_records[0].keys() if c.endswith("_Total") or c.endswith("_Marks") or c == "Percentage"]
            stats: dict[str, dict[str, Any]] = {
                "Total": {"Roll_Number": "Total", "Name": ""},
                "Fail": {"Roll_Number": "Fail", "Name": ""},
                "Pass": {"Roll_Number": "pass", "Name": ""},
                "Percentage": {"Roll_Number": "Percentage ,", "Name": ""},
                "Above90": {"Roll_Number": "Scored Above 90", "Name": ""},
                "Above80": {"Roll_Number": "Scored Above 80 % and below 90", "Name": ""},
                "Above70": {"Roll_Number": "Scored Above 70% and below 80", "Name": ""},
                "Above60": {"Roll_Number": "Scored Above 60 % and below 70", "Name": ""},
                "Above50": {"Roll_Number": "Scored Above 50 % and below 60", "Name": ""},
                "Above40": {"Roll_Number": "Scored Above 40 % and below 50", "Name": ""}
            }
            
            # Initialize all columns for each stat category with 0
            for stat_key in stats.keys():
                for col in total_cols:
                    stats[stat_key][col] = 0
            
            for col in total_cols:
                valid_scores_with_result = []
                
                for row in flattened_records:
                    # Skip the summary rows themselves if they somehow got in, though they shouldn't be here yet
                    if str(row.get("Roll_Number", "")) in ["Total", "Fail", "pass", "Percentage ,"]:
                        continue
                        
                    val = str(row.get(col, "")).strip()
                    # Can be float for Percentage, so check if it's numeric
                    try:
                        s = float(val) if "." in val else int(val)
                        result_str = str(row.get("Result", "")).strip().upper()
                        valid_scores_with_result.append((s, result_str))
                    except ValueError:
                        pass
                
                if not valid_scores_with_result:
                    continue
                
                valid_scores = [item[0] for item in valid_scores_with_result]
                
                if col == "Percentage":
                    assumed_max = 100
                else:
                    # Determine assumed max marks for this subject
                    subj_key = col.replace("_Total", "").replace("_Marks", "")
                    if subj_key in subject_max_marks:
                        assumed_max = subject_max_marks[subj_key]
                    else:
                        # Fallback heuristic
                        max_score = max(valid_scores)
                        if max_score <= 50:
                            assumed_max = 50
                        else:
                            assumed_max = 100
                
                fail_count = 0
                for s, result_str in valid_scores_with_result:
                    if col == "Percentage":
                        if "FAIL" in result_str:
                            fail_count += 1
                    else:
                        # Subject-wise fail counting using fixed thresholds
                        if assumed_max == 50:
                            if s < 22:
                                fail_count += 1
                        elif assumed_max == 100:
                            if s < 45:
                                fail_count += 1
                        else:
                            # Generic fallback (40%) if max marks are unusual
                            if s < (assumed_max * 0.4):
                                fail_count += 1
                
                pass_count = len(valid_scores) - fail_count
                
                above90 = 0
                above80 = 0
                above70 = 0
                above60 = 0
                above50 = 0
                above40 = 0
                
                for s in valid_scores:
                    pct = (s / assumed_max) * 100
                    if pct >= 90: above90 += 1
                    elif pct >= 80: above80 += 1
                    elif pct >= 70: above70 += 1
                    elif pct >= 60: above60 += 1
                    elif pct >= 50: above50 += 1
                    elif pct >= 40: above40 += 1

                stats["Total"][col] = len(valid_scores)
                stats["Fail"][col] = fail_count
                stats["Pass"][col] = pass_count
                stats["Percentage"][col] = round((pass_count / len(valid_scores)) * 100, 5) if len(valid_scores) > 0 else 0
                stats["Above90"][col] = above90
                stats["Above80"][col] = above80
                stats["Above70"][col] = above70
                stats["Above60"][col] = above60
                stats["Above50"][col] = above50
                stats["Above40"][col] = above40
            
            # Append empty row for visual separation
            flattened_records.append({"Roll_Number": "", "Name": ""})
            flattened_records.append(stats["Total"])
            flattened_records.append(stats["Fail"])
            flattened_records.append(stats["Pass"])
            flattened_records.append(stats["Percentage"])
            flattened_records.append(stats["Above90"])
            flattened_records.append(stats["Above80"])
            flattened_records.append(stats["Above70"])
            flattened_records.append(stats["Above60"])
            flattened_records.append(stats["Above50"])
            flattened_records.append(stats["Above40"])

        logger.info(f"Successfully extracted {len(flattened_records)} total flattened records.")
        return flattened_records

    finally:
        # Clean up PDF-exported images
        if is_pdf:
            for f in image_paths:
                try:
                    os.remove(f)
                except:
                    pass
