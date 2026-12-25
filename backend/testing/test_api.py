import requests

# Let's see what the API actually says
try:
    # Get sheets to find an ID
    res = requests.get("http://127.0.0.1:8000/api/sheets")
    sheets = res.json()
    if not sheets:
        print("No sheets found")
    else:
        sheet_id = sheets[0]["id"]
        print(f"Testing on sheet: {sheet_id}")
        
        # Test DELETE row API
        del_res = requests.delete(f"http://127.0.0.1:8000/api/sheets/{sheet_id}/rows/1")
        print("DELETE ROW:", del_res.status_code, del_res.text)

        # Test DELETE col API
        col_res = requests.delete(f"http://127.0.0.1:8000/api/sheets/{sheet_id}/columns/col_0")
        print("DELETE COL:", col_res.status_code, col_res.text)

except Exception as e:
    print("Error:", e)
