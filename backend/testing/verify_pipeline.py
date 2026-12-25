import logging
import sys
import os
from dotenv import load_dotenv
from pipeline.pipeline_orchestrator import PipelineOrchestrator

# Load environment variables from .env
load_dotenv()

# Configure logging to see the pipeline stages
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("PipelineVerifier")

def verify():
    # 1. Setup paths for batch testing
    test_files = [
        {
            "input": r"D:\SHEETX\Final List Open Elective-I (CBCS) 08_12_2025.pdf",
            "output": r"d:\SHEETX\SHEETX\jpg_2_output2.xlsx"
        },
        {
            "input": r"d:\SHEETX\IMG-20260308-WA0016.pdf",
            "output": r"d:\SHEETX\SHEETX\IMG_WA0016_output.xlsx"
        }
    ]
    
    orchestrator = PipelineOrchestrator(use_ocr=True)
    
    for test in test_files:
        sample_pdf = test["input"]
        output_excel = test["output"]
        
        if not os.path.exists(sample_pdf):
            logger.error(f"File not found: {sample_pdf}")
            continue
            
        logger.info(f"--- Starting Processing: {os.path.basename(sample_pdf)} ---")
        success = orchestrator.run(sample_pdf, output_excel)
        
        if success:
            print(f"[SUCCESS] {os.path.basename(sample_pdf)} -> {output_excel}")
        else:
            print(f"[FAILURE] {os.path.basename(sample_pdf)} failed.")

if __name__ == "__main__":
    verify()
