import os
import pandas as pd
import numpy as np
from dotenv import load_dotenv
from supabase import create_client, Client

# 1. Load Environment Variables
load_dotenv()
url: str = os.environ.get("SUPABASE_URL")
key: str = os.environ.get("SUPABASE_KEY")

# 2. Initialize Supabase Connection
if not url or not key:
    print("❌ Error: Missing SUPABASE_URL or SUPABASE_KEY in .env file")
    exit()

supabase: Client = create_client(url, key)

def upload_excel(file_path):
    """Reads Excel, creates Metadata, and uploads rows in batches."""
    
    # --- Step 0: Check for Duplicates ---
    file_name = os.path.basename(file_path)
    
    try:
        # Check if a file with this name already exists
        existing = supabase.table("sheets_metadata").select("id").eq("file_name", file_name).execute()
        
        if existing.data:
            print(f"\n⚠️  Warning: A sheet named '{file_name}' already exists.")
            choice = input("Do you want to overwrite it? (y/n): ").strip().lower()
            
            if choice == 'y':
                old_id = existing.data[0]['id']
                print(f"Deleting old version (ID: {old_id})...")
                # Cascade delete in SQL ensures rows are also deleted
                supabase.table("sheets_metadata").delete().eq("id", old_id).execute()
                print("Old version deleted. Proceeding with new upload...")
            else:
                print("❌ Upload cancelled.")
                return
    except Exception as e:
        print(f"Error checking duplicates: {e}")
        return

    print(f"Reading file: {file_path}...")
    
    try:
        # Read Excel file using Pandas
        df = pd.read_excel(file_path)
        
        # --- FIX: Convert Date/Timestamp objects to Strings ---
        for col in df.columns:
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = df[col].astype(str).replace('NaT', None)
        
        # Handle empty cells (NaN) by converting them to None (null in JSON)
        df = df.replace({np.nan: None})
        
    except Exception as e:
        print(f"Error reading file: {e}")
        return

    # --- Step A: Generate Schema ---
    columns_schema = []
    rename_map = {}
    
    for idx, col_name in enumerate(df.columns):
        key = f"col_{idx}"
        rename_map[col_name] = key
        columns_schema.append({
            "key": key,
            "name": str(col_name),
            "type": "text" 
        })

    # Rename dataframe columns to match our database keys (col_0, col_1...)
    df.rename(columns=rename_map, inplace=True)
    
    # (file_name is already extracted at Step 0)

    print("Creating Metadata...")
    
    # --- Step B: Insert Metadata ---
    try:
        meta_response = supabase.table("sheets_metadata").insert({
            "file_name": file_name,
            "columns_schema": columns_schema
        }).execute()
        
        # Get the ID of the newly created sheet
        sheet_id = meta_response.data[0]['id']
        print(f"Sheet created with ID: {sheet_id}")

    except Exception as e:
        print(f"Error creating metadata: {e}")
        return

    # --- Step C: Prepare and Insert Rows ---
    print("Preparing rows for upload...")
    
    rows_to_insert = []
    for index, row in df.iterrows():
        row_data = row.to_dict()
        rows_to_insert.append({
            "sheet_id": sheet_id,
            "row_index": index + 1,
            "row_data": row_data
        })

    # --- Step D: Batch Insert ---
    batch_size = 1000
    total_rows = len(rows_to_insert)
    print(f"Uploading {total_rows} rows in batches of {batch_size}...")

    for i in range(0, total_rows, batch_size):
        batch = rows_to_insert[i:i + batch_size]
        try:
            supabase.table("sheet_rows").insert(batch).execute()
            print(f"Uploaded rows {i} to {i + len(batch)}")
        except Exception as e:
            print(f"Error uploading batch starting at {i}: {e}")
            return

    print("✅ Upload Complete!")

def delete_sheet(file_name):
    """Finds a sheet by name and deletes it (Cascade deletes rows)."""
    print(f"Searching for sheet: {file_name}...")
    
    try:
        response = supabase.table("sheets_metadata").select("id").eq("file_name", file_name).execute()
        
        if not response.data:
            print("❌ Sheet not found.")
            return

        sheet_id = response.data[0]['id']
        
        supabase.table("sheets_metadata").delete().eq("id", sheet_id).execute()
        print(f"✅ Successfully deleted '{file_name}' and all its data.")
        
    except Exception as e:
        print(f"Error deleting sheet: {e}")

def show_sheet(file_name, limit):
    """Fetches and displays the first N rows of a sheet."""
    print(f"Fetching '{file_name}' (Limit: {limit} rows)...")
    
    try:
        # 1. Get Metadata (to find ID and Column Names)
        meta_response = supabase.table("sheets_metadata").select("*").eq("file_name", file_name).execute()
        
        if not meta_response.data:
            print("❌ Sheet not found.")
            return

        metadata = meta_response.data[0]
        sheet_id = metadata['id']
        total_rows = metadata['total_rows']
        columns_schema = metadata['columns_schema']
        
        print(f"Found Sheet. Total Rows in DB: {total_rows}")

        # 2. Fetch Rows from Data Table
        # We order by row_index to get them in the correct sequence
        rows_response = supabase.table("sheet_rows")\
            .select("row_index, row_data")\
            .eq("sheet_id", sheet_id)\
            .order("row_index")\
            .limit(limit)\
            .execute()
            
        rows = rows_response.data
        
        if not rows:
            print("Sheet is empty.")
            return

        # 3. Format for Display
        # Extract just the 'row_data' JSON to a list
        data_list = [r['row_data'] for r in rows]
        
        # Create DataFrame
        df_display = pd.DataFrame(data_list)
        
        # Restore original column names using schema
        # Schema format: [{"key": "col_0", "name": "Date"}, ...]
        header_map = {col['key']: col['name'] for col in columns_schema}
        df_display.rename(columns=header_map, inplace=True)
        
        print("\n--- Sheet Preview ---")
        # to_string() makes sure it prints nicely in terminal
        print(df_display.to_string(index=False)) 
        
        displayed_count = len(rows)
        print(f"\n(Showing {displayed_count} of {total_rows} rows)")

    except Exception as e:
        print(f"Error fetching sheet: {e}")

def main():
    while True:
        print("\n--- SheetX Database Manager ---")
        print("1. Add New Sheet (Upload .xlsx)")
        print("2. Delete Sheet (By File Name)")
        print("3. Show Sheet Rows (Preview)")
        print("4. Exit")
        
        choice = input("Select option (1-4): ")
        
        if choice == '1':
            path = input("Enter full path to .xlsx file: ").strip().replace('"', '')
            if os.path.exists(path):
                upload_excel(path)
            else:
                print("❌ File path does not exist.")
                
        elif choice == '2':
            name = input("Enter exact file name to delete (e.g., data.xlsx): ").strip()
            delete_sheet(name)

        elif choice == '3':
            name = input("Enter exact file name to view: ").strip()
            try:
                lines_str = input("How many lines to display? (Default 5): ").strip()
                # If user just hits enter, default to 5
                limit = int(lines_str) if lines_str else 5
                show_sheet(name, limit)
            except ValueError:
                print("❌ Invalid number. Showing 5 rows.")
                show_sheet(name, 5)
            
        elif choice == '4':
            print("Exiting...")
            break
        else:
            print("Invalid option.")

if __name__ == "__main__":
    main()