import pandas as pd
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.utils import get_column_letter
import logging

logger = logging.getLogger(__name__)

class ExcelExporter:
    """
    Exports refined DataFrames to Excel with premium styling.
    """
    
    def export(self, dataframes: list[pd.DataFrame], output_path: str):
        """
        Creates a multi-sheet Excel workbook.
        """
        try:
            with pd.ExcelWriter(output_path, engine='openpyxl') as writer:
                for i, df in enumerate(dataframes):
                    sheet_name = f"Table_{i+1}"
                    df.to_excel(writer, sheet_name=sheet_name, index=False)
                    
                    # Apply styling
                    self._apply_styling(writer.sheets[sheet_name], df)
            
            logger.info(f"Successfully exported to {output_path}")
            return True
        except Exception as e:
            logger.error(f"Excel export failed: {str(e)}")
            return False

    def _apply_styling(self, worksheet, df):
        """
        Applies bold headers, autofit, and alignment.
        """
        # 1. Style Headers
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid")
        
        for cell in worksheet[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")

        # 2. Auto-fit Columns
        for i, column in enumerate(df.columns):
            column_name = str(column)
            
            # Calculate max length of data in column
            if not df.empty:
                # Safer: Convert all values to string, then find max length
                # Handling NaN values by converting them to "nan" or "None"
                # .astype(str) is usually safe but .apply(str) is more robust for mixed types
                try:
                    data_max_len = df[column].apply(lambda x: len(str(x)) if pd.notnull(x) else 0).max()
                except Exception:
                    data_max_len = 0
            else:
                data_max_len = 0
            
            # Ensure data_max_len is a valid number (handle NaN result from max() on empty/all-null)
            if pd.isna(data_max_len):
                data_max_len = 0
                
            max_len = max(int(data_max_len), len(column_name)) + 2
            worksheet.column_dimensions[get_column_letter(i + 1)].width = min(max_len, 50)

        # 3. Freeze top row
        worksheet.freeze_panes = "A2"
