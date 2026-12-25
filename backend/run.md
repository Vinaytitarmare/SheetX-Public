## Run

cd d:\mini_project\GITHUB\SHEETX\frontend
npm run dev

cd d:\mini_project\GITHUB\SHEETX\backend
uvicorn main:app --reload --host 127.0.0.1 --port 8000

<!-- Sql Query -->
SELECT id, source_url, metadata->>'title' AS title, content
FROM documents
WHERE metadata->>'original_lang' = 'ja';
