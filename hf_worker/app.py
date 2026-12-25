from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse
import os
import shutil
import uuid
from pipeline.pipeline_orchestrator import PipelineOrchestrator
import logging

app = FastAPI(title="Docling PDF-to-Excel Worker")
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Global cache for lazy loading
_orchestrator = None

def get_orchestrator():
    global _orchestrator
    if _orchestrator is None:
        logger.info("Lazy Loading AI Engines (Docling + EasyOCR). This may take a minute on first run...")
        _orchestrator = PipelineOrchestrator(use_ocr=True)
    return _orchestrator

@app.post("/convert")
async def convert_pdf(file: UploadFile = File(...)):
    """
    Receives a PDF file, processes it through the multi-stage pipeline,
    and returns the refined Excel file.
    """
    job_id = str(uuid.uuid4())
    temp_dir = f"temp/{job_id}"
    os.makedirs(temp_dir, exist_ok=True)
    
    pdf_path = f"{temp_dir}/input.pdf"
    excel_path = f"{temp_dir}/output.xlsx"
    
    try:
        # 1. Save uploaded PDF
        with open(pdf_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
            
        # 2. Run Pipeline (Lazy Load)
        logger.info(f"Starting conversion job: {job_id}")
        orch = get_orchestrator()
        success = orch.run(pdf_path, excel_path)
        
        if not success:
            raise HTTPException(status_code=500, detail="Pipeline processing failed.")
            
        # 3. Return the result
        return FileResponse(
            path=excel_path,
            filename=f"converted_{file.filename.replace('.pdf', '.xlsx')}",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        
    except Exception as e:
        logger.error(f"Error during job {job_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    # Note: In production, you'd add a cleanup task to delete the temp folder after the response.

@app.get("/")
async def health_check():
    return {"status": "ready", "engine": "docling"}

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 7860))
    uvicorn.run(app, host="0.0.0.0", port=port)
