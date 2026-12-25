import logging
import os
import requests
from pathlib import Path
from typing import Optional, Any
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class DoclingProcessor:
    """
    Handles the initial parsing of PDFs.
    Mode: 
    1. Local: if HF_WORKER_URL is not set.
    2. Hybrid: Calls Hugging Face API if HF_WORKER_URL is set.
    """
    
    def __init__(self, use_ocr: bool = True):
        self.worker_url = os.getenv("HF_WORKER_URL")
        self.hf_token = os.getenv("HF_TOKEN")
        self.use_ocr = use_ocr
        
        if not self.worker_url:
            logger.info("Initializing Local Docling Engine...")
            pipeline_options = PdfPipelineOptions()
            pipeline_options.do_ocr = use_ocr
            pipeline_options.do_table_structure = True
            
            if use_ocr:
                pipeline_options.table_structure_options.mode = "accurate"
            
            self.converter = DocumentConverter(
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
                }
            )
        else:
            logger.info(f"Using Hybrid Mode: Remote Worker at {self.worker_url}")

    def process(self, pdf_path: str) -> Optional[Any]:
        """
        Parses the PDF and returns the document representation.
        """
        if self.worker_url:
            return self._process_remote(pdf_path)
            
        try:
            logger.info(f"Starting Local Docling conversion: {pdf_path}")
            source = Path(pdf_path)
            result = self.converter.convert(source)
            return result.document
        except Exception as e:
            logger.error(f"Local Docling failed: {str(e)}")
            return None

    def _process_remote(self, pdf_path: str):
        """
        Calls the Hugging Face Space endpoint.
        """
        try:
            logger.info(f"Sending PDF to remote worker: {self.worker_url}")
            headers = {}
            if self.hf_token:
                headers["Authorization"] = f"Bearer {self.hf_token}"
                
            with open(pdf_path, "rb") as f:
                response = requests.post(
                    f"{self.worker_url}/convert",
                    headers=headers,
                    files={"file": f},
                    timeout=1800
                )
            
            if response.status_code == 200:
                return response.content 
            else:
                logger.error(f"Remote worker returned error: {response.text}")
                return None
        except Exception as e:
            logger.error(f"Failed to reach remote worker: {str(e)}")
            return None

if __name__ == "__main__":
    processor = DoclingProcessor(use_ocr=False)
