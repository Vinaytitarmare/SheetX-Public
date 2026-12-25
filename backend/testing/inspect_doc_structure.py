import sys
import os
from docling.document_converter import DocumentConverter
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions

def inspect_doc():
    pdf_path = r"d:\SHEETX\SHEETX\CSE 5 SEM_USER DETAILS.pdf"
    if not os.path.exists(pdf_path):
        print("PDF not found")
        return

    pipeline_options = PdfPipelineOptions()
    pipeline_options.do_table_structure = True
    converter = DocumentConverter()
    
    result = converter.convert(pdf_path)
    doc = result.document
    
    for i, table in enumerate(doc.tables):
        print(f"\n--- Table {i} ---")
        print(f"BBox: {table.self_ref}") # Might show location
        # Inspect cells
        for j, cell in enumerate(table.data.cells):
            if j > 5: break # only first few
            print(f"Cell {cell.row_index},{cell.col_index}: '{cell.text}' Bbox: {cell.bbox}")

if __name__ == "__main__":
    inspect_doc()
