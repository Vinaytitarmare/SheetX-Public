import logging
import os
from dotenv import load_dotenv
from pipeline.pipeline_orchestrator import PipelineOrchestrator

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("ImageProcessor")

def process():
    input_path = r"d:\SHEETX\WhatsApp Image 2026-03-08 at 19.29.00.jpeg"
    output_path = r"d:\SHEETX\SHEETX\WhatsApp_Image_Output.xlsx"
    
    if not os.path.exists(input_path):
        logger.error(f"File not found: {input_path}")
        return

    orchestrator = PipelineOrchestrator(use_ocr=True)
    logger.info(f"--- Starting Processing: {os.path.basename(input_path)} ---")
    
    success = orchestrator.run(input_path, output_path)
    
    if success:
        print(f"[SUCCESS] {os.path.basename(input_path)} -> {output_path}")
    else:
        print(f"[FAILURE] {os.path.basename(input_path)} failed.")

if __name__ == "__main__":
    process()
