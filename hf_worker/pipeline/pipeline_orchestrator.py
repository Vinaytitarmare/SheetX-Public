import logging
import os
from .docling_processor import DoclingProcessor
from .structural_refiner import StructuralRefiner
from .excel_exporter import ExcelExporter

logger = logging.getLogger(__name__)

class PipelineOrchestrator:
    """
    Orchestrates the multi-stage conversion pipeline.
    Stages:
    1. Parsing (Docling)
    2. Refinement (Structural Cleanup)
    3. Export (Excel Generation)
    """
    
    def __init__(self, use_ocr: bool = True):
        self.processor = DoclingProcessor(use_ocr=use_ocr)
        self.refiner = StructuralRefiner()
        self.exporter = ExcelExporter()

    def run(self, input_pdf: str, output_excel: str) -> bool:
        """
        Executes the full pipeline for a single file.
        """
        try:
            # Stage 1: Parsing (or Remote Hybrid Call)
            logger.info("Stage 1: Parsing document...")
            process_result = self.processor.process(input_pdf)
            
            if not process_result:
                raise ValueError("Processing failed.")

            # HYBRID BYPASS: If result is bytes, it's a finished Excel from HF
            if isinstance(process_result, bytes):
                logger.info("Hybrid Mode Detected: Saving remote result directly.")
                os.makedirs(os.path.dirname(output_excel), exist_ok=True)
                with open(output_excel, "wb") as f:
                    f.write(process_result)
                return True

            # Stage 2: Refinement (Local Mode)
            logger.info("Stage 2: Refining structure (Local)...")
            refined_tables = self.refiner.refine_document(process_result)
            if not refined_tables:
                logger.warning("No tables found in the document.")
                return False

            # Stage 3: Export (Local Mode)
            logger.info("Stage 3: Exporting to Excel (Local)...")
            os.makedirs(os.path.dirname(output_excel), exist_ok=True)
            success = self.exporter.export(refined_tables, output_excel)
            
            return success

        except Exception as e:
            logger.error(f"Pipeline execution failed: {str(e)}")
            return False

if __name__ == "__main__":
    # Example usage
    orchestrator = PipelineOrchestrator(use_ocr=False)
    # orchestrator.run("sample.pdf", "output.xlsx")
