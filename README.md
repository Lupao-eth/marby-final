# Python Backend for PDF Processing

This backend processes PDF files and extracts data to Supabase database.

## Setup

1. Install Python dependencies:
```bash
cd backend
pip install -r requirements.txt
```

2. Configure Supabase:
- Create `.env` file in `backend/` folder
- Add your Supabase credentials:
  ```
  SUPABASE_URL=https://your-project-id.supabase.co
  SUPABASE_KEY=your-anon-key-here
  ```

3. Run database schema:
- Execute `supabase_schema.sql` in Supabase SQL Editor
- Execute `manual_sales_schema.sql` for manual sales table

## Running the Server

```bash
python app_optimized.py
```

The server will run on `http://localhost:5000`

## API Endpoints

### POST `/upload-multiple`
Upload multiple PDF files for processing.

**Request:**
- Content-Type: `multipart/form-data`
- Body: `files` (array of PDF files)

**Response:**
```json
{
  "results": [
    {
      "fileName": "example.pdf",
      "status": "done",
      "message": "Uploaded successfully",
      "excel_path": "C:\\trydata\\example.xlsx"
    }
  ]
}
```

**Status values:**
- `done`: File processed successfully
- `already_exist`: File already exists in output directory
- `error`: Error processing file

### POST `/check-file`
Check if a file already exists.

**Request:**
```json
{
  "filename": "example.pdf"
}
```

**Response:**
```json
{
  "exists": true,
  "filename": "example"
}
```

### GET `/health`
Health check endpoint.

## Extracted Data

The backend extracts the following fields from PDFs:

- **S.I. No. / D.R. No.**: Sales Invoice / Delivery Receipt number
- **Ship Date**: Shipping date
- **Sold To**: Customer name
- **Address**: Customer address
- **Description**: Item descriptions
- **QTY**: Item quantities
- **Salesman**: Salesman name (line above "Signature over Printed Name")

## Output

Excel files are saved to `C:\trydata` with:
- Sheet 1: "Headers" - Contains header information
- Sheet 2: "Items" - Contains item details

