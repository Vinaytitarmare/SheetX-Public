import pandas as pd
import re
import os
from typing import List, Dict, Any, Optional
import logging
try:
    from google import genai
except ImportError:
    genai = None


logger = logging.getLogger(__name__)

class StructuralRefiner:
    """
    Refines Docling output into clean Pandas DataFrames with high accuracy.
    """
    
    def __init__(self):
        self.gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY_1") or os.getenv("GOOGLE_API_KEY")
        self.model_name = os.getenv("GEMINI_MODEL", "").strip()
        self.client = genai.Client(api_key=self.gemini_key) if (genai and self.gemini_key and self.model_name) else None
        
        # Domain dictionaries for Header Normalization
        self.header_map = {
            "sr.no": "Sr. No", "s.no": "Sr. No", "sn": "Sr. No",
            "txt": "Txt", "customerid": "Customer Id", "cust id": "Customer Id",
            "customer number": "Customer Number", "cust no": "Customer Number",
            "invoice": "Invoice Number", "inv no": "Invoice Number",
            "field1": "Field1", "field2": "Field2", "field3": "Field3",
            "field4": "Field4", "field5": "Field5", "field6": "Field6",
            "qnt": "Quantity", "qty": "Quantity"
        }
    
    def refine_document(self, docling_doc: Any) -> List[pd.DataFrame]:
        """
        Converts DoclingDocument tables into refined Pandas DataFrames.
        """
        refined_tables = []
        
        # 1. Process explicit tables detected by Docling
        for table in getattr(docling_doc, 'tables', []):
            try:
                # 1. Spatial Geometry Validation
                table = self._spatial_validation(table)
                
                # 2. Convert to DataFrame
                df = table.export_to_dataframe()
                
                # 3. Handle Multi-Headers
                df = self._merge_hierarchical_headers(df)
                
                # 4. Semantic Refinement (Regex based column split/move)
                df = self._semantic_refinement(df)
                
                # 5. Structural Repair (Spatial-based column shifting)
                df = self._structural_repair(df, table)
                
                # 6. LLM-Assisted Reconciliation
                if self.client and not df.empty:
                    df = self._llm_reconciliation(df)
                
                # 7. Schema Guardrails
                df = self._apply_schema_guardrails(df)
                
                # 8. Domain Intelligence
                df = self._enforce_domain_patterns(df)
                
                # 9. Clean Noise
                df = self._clean_gazette_noise(df)
                
                refined_tables.append(df)
            except Exception as e:
                logger.error(f"Failed to refine table: {str(e)}")
        
        # 2. Discover "Lost" Tables (Layout Discovery)
        # If Docling missed a table but OCR found structured blocks
        discovered = self._layout_discovery(docling_doc)
        refined_tables.extend(discovered)
                
        return self._stitch_tables(refined_tables)

    def _layout_discovery(self, doc: Any) -> List[pd.DataFrame]:
        """
        Reconstructs 'ghost tables' from unassigned text blocks.
        """
        discovered = []
        pages = getattr(doc, 'pages', [])
        if not pages: 
            return discovered
            
        # Get all table bboxes to avoid re-clustering them
        table_bboxes = []
        for table in getattr(doc, 'tables', []):
            if hasattr(table, 'prov') and table.prov:
                table_bboxes.extend([p.bbox for p in table.prov if hasattr(p, 'bbox')])

        # Handle pages being either a list or a dict (Docling v2 uses dict)
        pages_to_iterate = pages.values() if isinstance(pages, dict) else pages

        for page in pages_to_iterate:
            # Ensure we have a valid page_no
            current_page_no = getattr(page, 'page_no', None)
            if current_page_no is None:
                continue

            # 1. Filter text items NOT in any table
            page_items = [it for it in getattr(doc, 'texts', []) 
                         if hasattr(it, 'prov') and it.prov and it.prov[0].page_no == current_page_no]
            
            lost_items = []
            for item in page_items:
                is_in_table = False
                if not item.prov or not item.prov[0].bbox:
                    continue
                item_bbox = item.prov[0].bbox
                for tb in table_bboxes:
                    # Simple overlap check
                    if (item_bbox.l >= tb.l and item_bbox.r <= tb.r and 
                        item_bbox.t >= tb.t and item_bbox.b <= tb.b):
                        is_in_table = True
                        break
                if not is_in_table:
                    lost_items.append(item)

            if not lost_items: continue

            # 2. Cluster items into rows by Y-coordinate
            rows = {}
            for item in lost_items:
                bbox = item.prov[0].bbox
                y_center = (bbox.t + bbox.b) / 2
                found_row = False
                for r_y in rows.keys():
                    if abs(r_y - y_center) < 8:
                        rows[r_y].append(item)
                        found_row = True
                        break
                if not found_row:
                    rows[y_center] = [item]

            # 3. Filter clusters that look like table rows (multi-column)
            table_rows = []
            for y in sorted(rows.keys()):
                row_items = sorted(rows[y], key=lambda x: x.prov[0].bbox.l)
                if len(row_items) >= 3: 
                    table_rows.append([it.text for it in row_items])

            if table_rows:
                logger.info(f"Phase 4: Discovered Ghost Table with {len(table_rows)} rows on Page {current_page_no}")
                df = pd.DataFrame(table_rows)
                # Ensure all columns are named as strings (avoids integer column names which can cause friction in some exporters)
                df.columns = [str(c) for c in df.columns]
                discovered.append(df)
                
        return discovered

    def _enforce_domain_patterns(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Enforce numeric patterns for IDs and checks field consistency.
        """
        id_cols = [c for c in df.columns if any(k in str(c).lower() for k in ["id", "number", "invoice"])]
        
        for col in id_cols:
            def fix_id(val):
                s = str(val).strip()
                # Remove common OCR errors in numbers
                s = s.replace('O', '0').replace('I', '1').replace('l', '1').replace('B', '8').replace('S', '5')
                # Keep only digits
                digits = re.sub(r'\D', '', s)
                if len(digits) >= 3:
                    # Pad to 5 digits if it looks like a Customer ID (000xx)
                    if "customer" in str(col).lower():
                        return digits.zfill(5)
                return digits if digits else val
                
            df[col] = df[col].apply(fix_id)
            
        return df

    def _structural_repair(self, df: pd.DataFrame, table: Any) -> pd.DataFrame:
        """
        Performs 'Row Shift' to restore grid if cells were merged.
        """
        if not hasattr(table, 'data') or not hasattr(table.data, 'cells'):
            return df

        # Map spatial splits to the DataFrame
        # Dataframe index might differ if headers were merged, but we try to align via row/col
        for cell in table.data.cells:
            if hasattr(cell, 'metadata') and "intended_split" in cell.metadata:
                r, c = cell.row_index, cell.col_index
                val1, val2 = cell.metadata["intended_split"]
                
                # Try to find this row in the dataframe
                # Note: Table headers might consume row 0/1
                df_row_idx = r - (len(table.data.cells[0].text.split('\n')) - 1 if r > 0 else 0) 
                # Better: exact value match if possible
                
                # Iterate rows to find match
                for idx in range(len(df)):
                    if str(df.iloc[idx, c]).strip().startswith(val1[:5]):
                        # Found it! Perform the shift
                        row_vals = list(df.iloc[idx])
                        # Replace merged col with part 1
                        row_vals[c] = val1
                        # Insert part 2 at next col and shift rest
                        if c + 1 < len(row_vals):
                            # Check if Part 2 is already in c+1 (Docling sometimes duplicates)
                            if str(row_vals[c+1]).strip() != val2:
                                row_vals.insert(c + 1, val2)
                                # Pop last to keep column count
                                row_vals.pop()
                                logger.info(f"Structural Repair: Shifted row {idx} at col {c}")
                                df.iloc[idx] = row_vals
                        break
        
        return df

    def _llm_reconciliation(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Uses LLM to detect shifted data in complex cases.
        """
        if len(df) > 50: # Only run on reasonable chunks for speed
            logger.warning("Table too large for LLM reconciliation, skipping.")
            return df
            
        try:
            # Convert sample of rows to string for context
            csv_sample = df.head(10).to_csv(index=False)
            prompt = f"""
            Analyze this extracted table data. Some columns might be shifted or merged.
            Fix the structure so that types match the headers. 
            Return only the corrected rows in the SAME CSV format.
            
            Headers: {df.columns.tolist()}
            Data:
            {csv_sample}
            """
            
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt
            )
            
            # Active correction logic: parsing CSV to apply mathematical/structural fixes directly
            content = response.text or ""
            
            import io
            csv_match = re.search(r"```(?:csv)?\n(.*?)\n```", content, re.DOTALL)
            csv_str = csv_match.group(1) if csv_match else content.strip()
            
            try:
                new_df = pd.read_csv(io.StringIO(csv_str))
                # Validate the shape matches closely to prevent data loss or completely broken formatting
                if len(new_df) >= len(df) * 0.9 and list(new_df.columns) == list(df.columns):
                    logger.info("Phase 6 LLM active reconciliation successfully verified and applied.")
                    return new_df
                else:
                    logger.warning("LLM reconciliation output columns mismatched. Discarding AI corrections.")
            except Exception as e:
                logger.error(f"Failed to parse LLM reconciliation CSV: {str(e)}")
            
        except Exception as e:
            logger.error(f"Phase 4 LLM reconciliation failed: {str(e)}")
            
        return df

    def _apply_schema_guardrails(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Forces data types and cleans noise from specific columns.
        """
        for col in df.columns:
            col_lower = str(col).lower()
            if "id" in col_lower or "number" in col_lower:
                # Force ID columns to be cleaned strings (no spaces)
                df[col] = df[col].astype(str).str.replace(r"\s+", "", regex=True)
            elif "field" in col_lower or "value" in col_lower:
                # Force numeric columns, preserve NaN for empty
                df[col] = pd.to_numeric(df[col], errors='coerce')
                
        return df

    def _spatial_validation(self, table: Any) -> Any:
        """
        Detects and marks cells that likely contain concatenated columns based on geometry.
        """
        if not hasattr(table, 'data') or not hasattr(table.data, 'cells'):
            return table

        # Step 1: Profile the grid
        col_widths = {}
        for cell in table.data.cells:
            if not cell.bbox: continue
            col = cell.col_index
            w = cell.bbox.width() if hasattr(cell.bbox, 'width') else (cell.bbox.r - cell.bbox.l)
            col_widths.setdefault(col, []).append(w)
        
        median_widths = {c: sorted(w)[len(w)//2] for c, w in col_widths.items() if w}
        
        # Step 2: Identify and 'Soft-Split' anomalies
        # We look for cells that host both Alpha and Numeric data separated by space
        for cell in table.data.cells:
            if not cell.bbox: continue
            text = cell.text.strip()
            
            # Pattern: [TEXT] [NUMBER] or [NUMBER] [TEXT]
            # This is common when OCR merges a name and a count
            split_match = re.search(r'^([a-zA-Z\s]{3,})\s+(\d+)$', text)
            if not split_match:
                split_match = re.search(r'^(\d+)\s+([a-zA-Z\s]{3,})$', text)
                
            if split_match:
                part1, part2 = split_match.groups()
                curr_w = cell.bbox.width() if hasattr(cell.bbox, 'width') else (cell.bbox.r - cell.bbox.l)
                median_w = median_widths.get(cell.col_index, curr_w)
                
                if curr_w > median_w * 1.4:
                    logger.info(f"Spatial Repair: Splitting merged data '{text}' at ({cell.row_index}, {cell.col_index})")
                    # We store the intended split in a temporary attribute that _semantic_refinement can use
                    cell.metadata = {"intended_split": [part1, part2]}
        
        return table

    def _semantic_refinement(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Clean merged emails and ID leakage.
        """
        if df.empty:
            return df

        # Regex patterns
        email_pattern = r"([a-zA-Z0-9._%+-]+@gcoen\.com)"
        id_pattern = r"(\d{7})"

        def refine_row(row):
            new_row = row.copy()
            row_text = " ".join(row.astype(str))
            
            # 1. Clean merged Emails/Names
            for i, val in enumerate(row):
                val_str = str(val)
                match_email = re.search(email_pattern, val_str, re.IGNORECASE)
                if match_email:
                    email_val = match_email.group(1)
                    cleaned_val = val_str.replace(email_val, "").strip()
                    new_row.iloc[i] = cleaned_val
                    # Ensure email is in the correct column (usually index 2 or where @ exists)
                    for j in range(len(new_row)):
                        if j == 2 or "@" in str(new_row.iloc[j]):
                            new_row.iloc[j] = email_val
                            break
            
            # 2. Split merged IDs (e.g. "4298450 4298483")
            for i, val in enumerate(new_row):
                val_str = str(val)
                found_ids = re.findall(id_pattern, val_str)
                if len(found_ids) > 1:
                    # If multiple IDs in Col 0, keep only the first one (assuming the other is noise or a shift)
                    # Use a more sophisticated approach: take the first ID and move the rest if needed
                    new_row.iloc[i] = found_ids[0]
                    # If the next column is empty, move the second ID there? 
                    # For this specific PDF, it seems they are just duplicates or merged headers.
            
            return new_row

        return df.apply(refine_row, axis=1)

    def _merge_hierarchical_headers(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Many Gazettes have headers split across 2-3 rows.
        """
        if df.empty or len(df) < 2:
            return df
            
        # Optimization: Detect if first row is mostly empty/NaN
        if df.iloc[0].isnull().sum() > len(df.columns) / 2:
            df = df.iloc[1:].reset_index(drop=True)

        header_rows = df.iloc[:1] # Currently just taking row 0
        new_columns = []
        for i, col in enumerate(df.columns):
            original = str(col).strip().lower()
            # Phase 3: Header Normalization lookup
            normalized = self.header_map.get(original, str(col).strip())
            if not normalized or normalized.startswith("Unnamed"):
                normalized = f"Col_{i}"
            new_columns.append(normalized)
        
        df.columns = new_columns
        return df

    def _clean_gazette_noise(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Removes typical Gazette noise like 'Page X', 'Signature', etc.
        """
        noise_keywords = ["Page", "Signature", "Dated", "http", "www", "USER DETAILS"]
        
        def is_noise(row):
            row_str = " ".join(row.astype(str)).lower()
            return any(kw.lower() in row_str for kw in noise_keywords)
            
        df = df.dropna(how='all')
        mask = df.apply(lambda row: not is_noise(row), axis=1)
        return df[mask]

    def _stitch_tables(self, tables: List[pd.DataFrame]) -> List[pd.DataFrame]:
        """
        Stitches tables split across pages based on column overlap.
        """
        if not tables:
            return []
            
        stitched = []
        current_table = tables[0]
        
        for next_table in tables[1:]:
            # Phase 6: Continuity Check
            # If same column count AND first row of next doesn't look like a new unrelated header
            if len(current_table.columns) == len(next_table.columns):
                # Verify if headers are identical (strong signal to merge)
                if list(current_table.columns) == list(next_table.columns):
                    current_table = pd.concat([current_table, next_table], ignore_index=True)
                else:
                    # Partial overlap? 
                    current_table = pd.concat([current_table, next_table], ignore_index=True)
            else:
                stitched.append(current_table)
                current_table = next_table
                
        stitched.append(current_table)
        return stitched
