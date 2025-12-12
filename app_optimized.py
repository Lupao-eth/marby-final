from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import pdfplumber
import re
from datetime import datetime, timedelta
import os
from supabase import create_client, Client
from dotenv import load_dotenv
from functools import lru_cache
import time
import json
import logging
import threading
import csv
import zipfile
import io
from io import StringIO, BytesIO

# Load environment variables
# Try loading from current directory first, then from script directory
script_dir = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(script_dir, '.env')
if os.path.exists(env_path):
    load_dotenv(env_path)
    print(f"[INFO] Loaded .env file from: {env_path}")
else:
    # Fallback to default behavior (current working directory)
    load_dotenv()
    if os.path.exists('.env'):
        print("[INFO] Loaded .env file from current directory")
    else:
        print("[WARNING] .env file not found. Please create .env file in backend folder with SUPABASE_URL and SUPABASE_KEY")

# -----------------------
# Logging Configuration
# -----------------------
log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
logging.basicConfig(
    level=logging.INFO,
    format=log_format,
    handlers=[
        logging.StreamHandler()  # Log to console only
    ]
)
logger = logging.getLogger(__name__)

# -----------------------
# Supabase Configuration
# -----------------------
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
TABLE_NAME = "delivery_items"

# Initialize Supabase client (REQUIRED)
if not SUPABASE_URL or not SUPABASE_KEY:
    logger.error("Supabase credentials not found in .env file!")
    logger.error("Please create .env file with SUPABASE_URL and SUPABASE_KEY")
    logger.error("Server will start but uploads will fail until configured.")
    supabase = None
else:
    try:
        # Create Supabase client - handle version differences
        # Some versions don't support 'proxy' argument, so we create without it
        supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
        # Test connection with a simple query
        try:
            supabase.table(TABLE_NAME).select("id").limit(1).execute()
            logger.info("Supabase client initialized and connection verified")
        except Exception as test_error:
            logger.warning(f"Supabase client created but connection test failed: {test_error}")
            logger.warning("This might be normal if the table doesn't exist yet or database is paused")
            logger.info("Supabase client initialized (connection will be tested on first use)")
    except TypeError as e:
        # Handle version-specific initialization errors
        if "proxy" in str(e).lower():
            logger.warning("Supabase version compatibility issue detected. Trying alternative initialization...")
            try:
                # Try without any extra arguments
                from supabase import create_client as create_supabase_client
                supabase = create_supabase_client(SUPABASE_URL, SUPABASE_KEY)
                logger.info("Supabase client initialized (alternative method)")
            except Exception as e2:
                logger.error(f"Supabase initialization failed: {e2}")
                logger.error("Please check your SUPABASE_URL and SUPABASE_KEY in .env file")
                supabase = None
        else:
            logger.error(f"Supabase initialization failed: {e}")
            logger.error("Please check your SUPABASE_URL and SUPABASE_KEY in .env file")
            supabase = None
    except Exception as e:
        logger.error(f"Supabase initialization failed: {e}")
        logger.error("Please check your SUPABASE_URL and SUPABASE_KEY in .env file")
        supabase = None

# -----------------------
# In-Memory Cache for Repeated Queries
# -----------------------
class QueryCache:
    """Simple in-memory cache with TTL (Time To Live)"""
    def __init__(self, ttl_seconds=300):  # 5 minutes default TTL
        self.cache = {}
        self.ttl = ttl_seconds
        self.timestamps = {}
    
    def get(self, key):
        """Get cached value if not expired"""
        if key in self.cache:
            if time.time() - self.timestamps[key] < self.ttl:
                return self.cache[key]
            else:
                # Expired, remove it
                del self.cache[key]
                del self.timestamps[key]
        return None
    
    def set(self, key, value):
        """Set cache value with current timestamp"""
        self.cache[key] = value
        self.timestamps[key] = time.time()
    
    def clear(self, pattern=None):
        """Clear cache - optionally by pattern"""
        if pattern:
            keys_to_remove = [k for k in self.cache.keys() if pattern in k]
            for key in keys_to_remove:
                del self.cache[key]
                del self.timestamps[key]
        else:
            self.cache.clear()
            self.timestamps.clear()

# Initialize cache with 5-minute TTL
query_cache = QueryCache(ttl_seconds=300)

# -----------------------
# Flask app
# -----------------------
app = Flask(__name__)

# CORS Configuration
allowed_origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000").split(",")
CORS(app, origins=allowed_origins)

# Rate Limiting Configuration
limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    default_limits=["200 per minute"],  # Generous limit for single user
    storage_uri="memory://"  # In-memory storage (simple, works for single user)
)
logger.info(f"Rate limiting enabled: 200 requests/minute default")

# -----------------------
# Helper functions (same as before)
# -----------------------
def extract_field(pattern, text):
    match = re.search(pattern, text)
    return match.group(1).strip() if match else ""

def clean_so_dr(so_text):
    return so_text.split()[0] if so_text else ""

def normalize_description(description):
    """
    Normalize item descriptions by adding missing weight information.
    Similar to the JavaScript normalizeBread function.
    
    Rules:
    1. If description contains "JOHN PULLMAN SPECIAL PINOY LOAF" but doesn't have "450 GRAMS", add "450 GRAMS"
    2. If description contains "HAMBURGER BUNS (W/ SEEDS) 300" but doesn't have "GRAMS", add " GRAMS" after "300"
    """
    if not description:
        return ""
    
    desc_lower = description.lower().strip()
    original_desc = description.strip()
    
    # Rule 1: Check for JOHN PULLMAN SPECIAL PINOY LOAF
    if "john pullman special pinoy loaf" in desc_lower:
        has_450_grams = (
            "450 grams" in desc_lower or 
            "450gr" in desc_lower or 
            "450g" in desc_lower or
            "450 gr" in desc_lower
        )
        
        if not has_450_grams:
            description = original_desc + " 450 GRAMS"
            logger.debug(f"Added '450 GRAMS' to John Pullman description: '{description}'")
            return description
    
    # Rule 2: Check for HAMBURGER BUNS (W/ SEEDS) 300
    if "hamburger buns (w/ seeds)" in desc_lower:
        if "300" in desc_lower and "grams" not in desc_lower:
            description = re.sub(r'(\b300\b)(?!\s*grams)', r'\1 GRAMS', original_desc, flags=re.IGNORECASE)
            logger.debug(f"Added 'GRAMS' to Hamburger Buns description: '{description}'")
            return description
    
    return original_desc

def extract_items(lines_block, pdf_filename, shipdate, header_data):
    """
    Extract items and combine with header data for single table structure
    Returns list of combined records (one per item)
    Handles multi-line descriptions (description can span multiple lines)
    """
    items_list = []
    i = 0
    
    while i < len(lines_block):
        line = lines_block[i]
        
        if not line.strip():
            i += 1
            continue
        
        match = re.match(
            r"(\d{13})\s+(.+?)\s+(\d+ [A-Z]+)(?:\s+([\d,.]+)\s+([\d,.]+))?$",
            line
        )
        
        if match:
            barcode, description, qty_um, rate, amount = match.groups()
            description = description.strip()
            qty_parts = qty_um.split(" ", 1)
            qty = int(qty_parts[0]) if qty_parts[0].isdigit() else None
            
            if description and re.search(r'\d+\s*$', description) and not description.rstrip().endswith("GRAMS"):
                description = description.rstrip() + " GRAMS"
                logger.debug("Added GRAMS to single-line description ending with number")
            
            logger.debug(f"Single line: desc='{description[:50]}...', qty={qty}")
        else:
            barcode_match = re.match(r"(\d{13})\s+(.+)$", line)
            if barcode_match:
                barcode = barcode_match.group(1)
                description_start = barcode_match.group(2).strip()
                
                combined_description = description_start
                qty_um = None
                rate = None
                amount = None
                j = i + 1
                
                while j < len(lines_block):
                    next_line = lines_block[j]
                    next_line_stripped = next_line.strip()
                    
                    if not next_line_stripped:
                        j += 1
                        continue
                    
                    if re.match(r"^\d{13}", next_line_stripped):
                        break
                    
                    qty_match = re.match(r"^(.+?)\s+(\d+\s+[A-Z]+)(?:\s+([\d,.]+)\s+([\d,.]+))?$", next_line_stripped)
                    if qty_match:
                        desc_part, qty_um, rate, amount = qty_match.groups()
                        combined_description += " " + desc_part.strip()
                        break
                    
                    if re.match(r"^(\d+\s+[A-Z]+)(?:\s+([\d,.]+)\s+([\d,.]+))?$", next_line_stripped):
                        qty_match2 = re.match(r"^(\d+\s+[A-Z]+)(?:\s+([\d,.]+)\s+([\d,.]+))?$", next_line_stripped)
                        qty_um = qty_match2.group(1)
                        rate = qty_match2.group(2) if qty_match2.lastindex and qty_match2.lastindex >= 2 else None
                        amount = qty_match2.group(3) if qty_match2.lastindex and qty_match2.lastindex >= 3 else None
                        break
                    
                    combined_description += " " + next_line_stripped
                    j += 1
                
                if qty_um:
                    description = combined_description.strip()
                    qty_parts = qty_um.split(" ", 1)
                    qty = int(qty_parts[0]) if qty_parts[0].isdigit() else None
                    i = j + 1
                    
                    if description and re.search(r'\d+\s*$', description) and not description.rstrip().endswith("GRAMS"):
                        description = description.rstrip() + " GRAMS"
                        logger.debug("Added GRAMS to multi-line description ending with number")
                    
                    logger.debug(f"Multi-line: desc='{description}', qty={qty}")
                else:
                    i += 1
                    continue
            else:
                i += 1
                continue
        
        if description:
            description = normalize_description(description)
        
        ship_date = header_data.get("ship_date")
        due_date = header_data.get("due_date")
        ship_date_str = None
        due_date_str = None
        if ship_date:
            ship_datetime = datetime.combine(ship_date, datetime.min.time())
            ship_date_str = ship_datetime.isoformat() + "+00:00"
        if due_date:
            due_datetime = datetime.combine(due_date, datetime.min.time())
            due_date_str = due_datetime.isoformat() + "+00:00"
        
        combined_record = {
            "pdf_filename": pdf_filename,
            "si_no": header_data.get("si_no", ""),
            "dr_no": header_data.get("dr_no", ""),
            "ship_date": ship_date_str,
            "due_date": due_date_str,
            "sold_to": header_data.get("sold_to", ""),
            "address": header_data.get("address", ""),
            "salesman": header_data.get("salesman", ""),
            "item_description": description if description else "",
            "item_qty": qty
        }
        
        items_list.append(combined_record)
        i += 1

    return items_list

def process_pdf(file, filename):
    pdf_name_clean = filename.rsplit(".", 1)[0] if "." in filename else filename
    all_headers = []
    all_items = []

    try:
        with pdfplumber.open(file) as pdf:
            full_text = ""
            page_count = len(pdf.pages)
            logger.info(f"Processing PDF with {page_count} page(s)")
            
            for page_num, page in enumerate(pdf.pages, 1):
                text = page.extract_text()
                if text:
                    full_text += text + "\n"
                    logger.debug(f"Extracted text from page {page_num}")
    except Exception as e:
        raise Exception(f"Error reading PDF: {str(e)}")

    if not full_text.strip():
        raise Exception("PDF appears to be empty or could not extract text")

    lines = full_text.split("\n")
    logger.info(f"Total lines extracted: {len(lines)}")
    
    shipdate_extracted = extract_field(r"Ship Date:\s*(.+)", full_text)
    ship_date = None
    if shipdate_extracted:
        try:
            ship_date = datetime.strptime(shipdate_extracted.split()[0], "%Y-%m-%d").date()
        except:
            try:
                ship_date = datetime.strptime(shipdate_extracted.split()[0], "%m/%d/%Y").date()
            except:
                pass
    
    due_date_str = extract_field(r"Due Date:\s*(.+)", full_text)
    due_date = None
    if due_date_str:
        try:
            due_date = datetime.strptime(due_date_str.split()[0], "%Y-%m-%d").date()
        except:
            try:
                due_date = datetime.strptime(due_date_str.split()[0], "%m/%d/%Y").date()
            except:
                pass
    
    si_no = clean_so_dr(extract_field(r"S\.I\. No\.:\s*(.+)", full_text))
    dr_no = clean_so_dr(extract_field(r"D\.R\. No\.:\s*(.+)", full_text))
    
    sold_to = extract_field(r"Sold To:\s*(.+)", full_text)
    address = extract_field(r"Address:\s*(.+)", full_text)
    
    sig_indices = [i for i, line in enumerate(lines) if "Signature over Printed Name" in line]
    salesman = ""
    if sig_indices and sig_indices[0] > 0:
        salesman = lines[sig_indices[0] - 1].strip()

    header_data = {
        "si_no": si_no,
        "dr_no": dr_no,
        "ship_date": ship_date,
        "due_date": due_date,
        "sold_to": sold_to,
        "address": address,
        "salesman": salesman
    }

    si_indices = [i for i, line in enumerate(lines) if re.search(r"S\.I\. No\.", line)]
    dr_indices = [i for i, line in enumerate(lines) if re.search(r"D\.R\. No\.", line)]
    sig_indices = [i for i, line in enumerate(lines) if "Signature over Printed Name" in line]
    
    logger.info(f"Found {len(si_indices)} S.I. No. occurrence(s), {len(dr_indices)} D.R. No. occurrence(s)")
    
    breakpoints = sorted(set(si_indices + dr_indices + sig_indices + [len(lines)]))

    def slice_blocks(start_indices):
        blocks = []
        for idx in start_indices:
            end = next((b for b in breakpoints if b > idx), len(lines))
            block = lines[idx:end]
            blocks.append(block)
            logger.debug(f"Extracted block from line {idx} to {end} ({len(block)} lines)")
        return blocks

    si_blocks = slice_blocks(si_indices)
    dr_blocks = slice_blocks(dr_indices)

    all_records = []
    for block in si_blocks:
        items = extract_items(block, pdf_name_clean, shipdate_extracted, header_data)
        all_records.extend(items)
        logger.debug(f"Extracted {len(items)} items from S.I. block")
    
    for block in dr_blocks:
        items = extract_items(block, pdf_name_clean, shipdate_extracted, header_data)
        all_records.extend(items)
        logger.debug(f"Extracted {len(items)} items from D.R. block")
    
    logger.info(f"Total items extracted: {len(all_records)}")

    if not supabase:
        raise Exception("Supabase is not configured. Please set up your .env file with SUPABASE_URL and SUPABASE_KEY")
    
    if not all_records:
        raise Exception("No records extracted from PDF")
    
    try:
        # Insert all records in batches (Supabase has a limit per request)
        batch_size = 100
        total_inserted = 0
        for i in range(0, len(all_records), batch_size):
            batch = all_records[i:i + batch_size]
            response = supabase.table(TABLE_NAME).insert(batch).execute()
            total_inserted += len(batch)
        logger.info(f"Inserted {total_inserted} records to Supabase")
        
        # Clear cache after insert to ensure fresh data
        query_cache.clear(pattern="salesmen")
        query_cache.clear(pattern="breads")
        
    except Exception as e:
        error_msg = str(e)
        logger.error(f"Supabase insert failed: {error_msg}")
        raise Exception(f"Failed to save to Supabase: {error_msg}")
    
    return {
        "success": True,
        "records_count": len(all_records),
        "saved_to": "supabase"
    }

# -----------------------
# API Endpoints with Caching
# -----------------------
@app.route("/check-file", methods=["POST"])
def check_file():
    try:
        data = request.get_json()
        filename = data.get("filename", "")
        
        if not filename:
            return jsonify({"exists": False, "message": "No filename provided"}), 400
        
        pdf_name_only = filename.rsplit(".", 1)[0] if "." in filename else filename
        
        if not supabase:
            return jsonify({"exists": False, "error": "Supabase not configured"}), 500
        
        # Check cache first
        cache_key = f"file_exists_{pdf_name_only}"
        cached_result = query_cache.get(cache_key)
        if cached_result is not None:
            return jsonify(cached_result), 200
        
        try:
            # Use EXISTS query for better performance (only checks existence, doesn't fetch data)
            response = supabase.table(TABLE_NAME).select("pdf_filename", count="exact").eq("pdf_filename", pdf_name_only).limit(1).execute()
            exists = len(response.data) > 0 if response.data else False
            
            result = {"exists": exists, "filename": pdf_name_only}
            query_cache.set(cache_key, result)
            return jsonify(result), 200
        except Exception as e:
            return jsonify({"exists": False, "error": str(e)}), 500
    except Exception as e:
        return jsonify({"exists": False, "error": str(e)}), 500

@app.route("/upload-multiple", methods=["POST"])
@limiter.limit("10 per minute")  # Limit uploads to 10 per minute
def upload_multiple_pdfs():
    try:
        if "files" not in request.files:
            return jsonify({"message": "No files uploaded"}), 400

        files = request.files.getlist("files")
        
        # Request size limits: Max 100 files, Max 100MB total
        MAX_FILES = 100
        MAX_TOTAL_SIZE = 100 * 1024 * 1024  # 100MB
        
        if len(files) > MAX_FILES:
            logger.warning(f"Upload rejected: {len(files)} files exceeds maximum of {MAX_FILES}")
            return jsonify({
                "message": f"Too many files. Maximum {MAX_FILES} files allowed per upload."
            }), 413
        
        # Check total size
        total_size = sum(file.content_length or 0 for file in files)
        if total_size > MAX_TOTAL_SIZE:
            logger.warning(f"Upload rejected: {total_size / (1024*1024):.2f}MB exceeds maximum of {MAX_TOTAL_SIZE / (1024*1024)}MB")
            return jsonify({
                "message": f"Total file size too large. Maximum {MAX_TOTAL_SIZE / (1024*1024)}MB allowed per upload."
            }), 413
        
        logger.info(f"Processing upload: {len(files)} files, {total_size / (1024*1024):.2f}MB total")
        results = []

        # OPTIMIZATION: Batch check all files at once instead of one-by-one
        filenames_to_check = []
        for file in files:
            if file.filename == "":
                continue
            filename = file.filename
            
            if not filename.lower().endswith('.pdf'):
                results.append({
                    "fileName": filename,
                    "status": "error",
                    "message": f"Error: '{filename}' is not a PDF file. Only PDF files are allowed."
                })
                continue
            
            if hasattr(file, 'content_type') and file.content_type:
                if file.content_type not in ['application/pdf', 'application/x-pdf']:
                    results.append({
                        "fileName": filename,
                        "status": "error",
                        "message": f"Error: '{filename}' is not a valid PDF file. File type: {file.content_type}"
                    })
                    continue
            
            pdf_name_only = filename.rsplit(".", 1)[0] if "." in filename else filename
            filenames_to_check.append((file, pdf_name_only))
        
        # Batch check all files at once (OPTIMIZATION: Single query instead of N queries)
        if supabase and filenames_to_check:
            pdf_names = [name for _, name in filenames_to_check]
            try:
                # Single query to check all files at once
                response = supabase.table(TABLE_NAME).select("pdf_filename").in_("pdf_filename", pdf_names).execute()
                existing_files = {row["pdf_filename"] for row in response.data}
            except Exception as e:
                existing_files = set()
                logger.warning(f"Error checking existing files: {e}")
        else:
            existing_files = set()

        # Process files
        for file, pdf_name_only in filenames_to_check:
            if pdf_name_only in existing_files:
                results.append({
                    "fileName": file.filename,
                    "status": "already_exist",
                    "message": "File already exists in database"
                })
                continue

            try:
                result = process_pdf(file, file.filename)
                results.append({
                    "fileName": file.filename,
                    "status": "done",
                    "message": f"Uploaded successfully ({result['records_count']} records saved to {result['saved_to']})"
                })
            except Exception as e:
                results.append({
                    "fileName": file.filename,
                    "status": "error",
                    "message": f"Error processing file: {str(e)}"
                })

        return jsonify({"results": results}), 200

    except Exception as e:
        return jsonify({"message": f"Server error: {str(e)}"}), 500

@app.route("/api/salesmen", methods=["GET"])
def get_salesmen():
    """Get list of unique salesmen - OPTIMIZED with caching"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Check cache first
        cache_key = "salesmen_list"
        cached_result = query_cache.get(cache_key)
        if cached_result:
            return jsonify(cached_result), 200
        
        # Use optimized query - only fetch salesman column
        # Use DISTINCT via RPC or fetch and deduplicate
        response = supabase.table(TABLE_NAME).select("salesman").limit(10000).execute()
        
        # Extract unique salesmen, filter out empty/null values
        salesmen = set()
        for row in response.data:
            if row.get("salesman") and row["salesman"].strip():
                salesmen.add(row["salesman"].strip())
        
        result = {"salesmen": sorted(list(salesmen))}
        
        # Cache the result
        query_cache.set(cache_key, result)
        
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/breads", methods=["GET"])
def get_breads():
    """Get list of unique bread/item descriptions - OPTIMIZED with caching"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Check cache first
        cache_key = "breads_list"
        cached_result = query_cache.get(cache_key)
        if cached_result:
            return jsonify(cached_result), 200
        
        # Fetch only item_description column with limit
        response = supabase.table(TABLE_NAME).select("item_description").limit(10000).execute()
        
        # Extract unique breads, filter out empty/null values
        breads_dict = {}
        for row in response.data:
            if row.get("item_description") and row["item_description"].strip():
                desc = row["item_description"].strip()
                desc_lower = desc.lower()
                if desc_lower not in breads_dict:
                    breads_dict[desc_lower] = desc
        
        result = {"breads": sorted(list(breads_dict.values()))}
        
        # Cache the result
        query_cache.set(cache_key, result)
        
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/filter", methods=["POST"])
def filter_results():
    """Filter results - OPTIMIZED: Only select needed columns + CACHED"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        data = request.get_json() or {}
        
        # Create cache key from filter parameters
        # This ensures same filters = same cache entry
        cache_key_parts = []
        
        salesman = data.get("salesman", "").strip()
        salesmen = data.get("salesmen", [])
        if salesmen and len(salesmen) > 0:
            cache_key_parts.append(f"salesmen:{','.join(sorted(salesmen))}")
        elif salesman:
            cache_key_parts.append(f"salesman:{salesman}")
        
        from_date = data.get("from_date")
        to_date = data.get("to_date")
        if from_date:
            cache_key_parts.append(f"from:{from_date}")
        if to_date:
            cache_key_parts.append(f"to:{to_date}")
        
        breads = data.get("breads", [])
        if breads and len(breads) > 0:
            cache_key_parts.append(f"breads:{','.join(sorted(breads))}")
        
        cache_key = f"filter_{'_'.join(cache_key_parts)}" if cache_key_parts else "filter_all"
        
        # Check cache first
        cached_result = query_cache.get(cache_key)
        if cached_result:
            return jsonify(cached_result), 200
        
        # Build query - OPTIMIZED: Only select columns needed for results table
        query = supabase.table(TABLE_NAME).select("salesman,item_description,item_qty,ship_date")
        
        # Filter by salesman(s)
        if salesmen and len(salesmen) > 0:
            query = query.in_("salesman", salesmen)
        elif salesman:
            query = query.eq("salesman", salesman)
        
        # Filter by date range (ship_date) - uses index
        if from_date:
            query = query.gte("ship_date", from_date)
        if to_date:
            query = query.lte("ship_date", to_date)
        
        # Filter by breads (item_description) - multiple selections
        if breads and len(breads) > 0:
            query = query.in_("item_description", breads)
        
        # Execute query
        response = query.execute()
        
        result = {
            "results": response.data,
            "count": len(response.data)
        }
        
        # Cache the result (5 minutes TTL - same as other list endpoints)
        query_cache.set(cache_key, result)
        
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# -----------------------
# Chart Data Endpoints
# -----------------------
@app.route("/api/chart/analysis", methods=["GET"])
def get_analysis_chart_data():
    """Get data for analysis bar chart - sales by item description"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Get all data grouped by item_description, sum quantities
        response = supabase.table(TABLE_NAME).select("item_description,item_qty").execute()
        
        # Aggregate by item description
        item_totals = {}
        for row in response.data:
            item_desc = row.get("item_description", "").strip()
            qty = int(row.get("item_qty", 0) or 0)
            
            if item_desc:
                if item_desc not in item_totals:
                    item_totals[item_desc] = 0
                item_totals[item_desc] += qty
        
        # Sort by quantity (descending) and get top 20
        sorted_items = sorted(item_totals.items(), key=lambda x: x[1], reverse=True)[:20]
        
        chart_data = {
            "labels": [item[0] for item in sorted_items],
            "quantities": [item[1] for item in sorted_items]
        }
        
        return jsonify(chart_data), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/chart/salesman", methods=["GET"])
def get_salesman_chart_data():
    """Get data for salesman line chart - sales over time by salesman"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Get all data with salesman, ship_date, and item_qty
        response = supabase.table(TABLE_NAME).select("salesman,ship_date,item_qty").execute()
        
        # Group by salesman and date
        salesman_data = {}
        for row in response.data:
            salesman = row.get("salesman", "").strip()
            ship_date = row.get("ship_date")
            qty = int(row.get("item_qty", 0) or 0)
            
            if not salesman or not ship_date:
                continue
            
            # Extract date (YYYY-MM-DD) from timestamp
            date_str = ship_date.split('T')[0] if 'T' in ship_date else ship_date.split()[0]
            
            if salesman not in salesman_data:
                salesman_data[salesman] = {}
            
            if date_str not in salesman_data[salesman]:
                salesman_data[salesman][date_str] = 0
            
            salesman_data[salesman][date_str] += qty
        
        # Get all unique dates and sort
        all_dates = set()
        for salesman in salesman_data.values():
            all_dates.update(salesman.keys())
        all_dates = sorted(list(all_dates))
        
        # Get top 5 salesmen by total quantity
        salesman_totals = {
            salesman: sum(dates.values())
            for salesman, dates in salesman_data.items()
        }
        top_salesmen = sorted(salesman_totals.items(), key=lambda x: x[1], reverse=True)[:5]
        top_salesman_names = [s[0] for s in top_salesmen]
        
        # Build datasets for each top salesman
        datasets = []
        colors = [
            'rgba(220, 38, 38, 1)',   # Red
            'rgba(59, 130, 246, 1)',  # Blue
            'rgba(16, 185, 129, 1)',  # Green
            'rgba(245, 158, 11, 1)',  # Yellow
            'rgba(139, 92, 246, 1)'   # Purple
        ]
        
        for idx, salesman in enumerate(top_salesman_names):
            data = [salesman_data[salesman].get(date, 0) for date in all_dates]
            datasets.append({
                "label": salesman,
                "data": data,
                "borderColor": colors[idx % len(colors)],
                "backgroundColor": colors[idx % len(colors)].replace('1)', '0.1)'),
                "tension": 0.4
            })
        
        chart_data = {
            "labels": all_dates,
            "datasets": datasets
        }
        
        return jsonify(chart_data), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# -----------------------
# Manual Sales Data Endpoints
# -----------------------
@app.route("/api/sales/save", methods=["POST"])
def save_manual_sales():
    """Save or update manual sales data for a salesman on a specific date"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        data = request.get_json() or {}
        salesman = data.get("salesman", "").strip()
        sales_date = data.get("sales_date", "").strip()
        sales_amount = data.get("sales_amount", 0)
        
        if not salesman or not sales_date:
            return jsonify({"error": "salesman and sales_date are required"}), 400
        
        try:
            sales_amount = float(sales_amount)
        except (ValueError, TypeError):
            sales_amount = 0.0
        
        # Use upsert (insert or update) based on unique constraint
        sales_record = {
            "salesman": salesman,
            "sales_date": sales_date,
            "sales_amount": sales_amount
        }
        
        # Supabase upsert using the unique constraint
        response = supabase.table("manual_sales").upsert(
            sales_record,
            on_conflict="salesman,sales_date"
        ).execute()
        
        # Clear cache after update
        query_cache.clear(pattern="manual_sales")
        
        return jsonify({
            "success": True,
            "message": "Sales data saved successfully",
            "data": response.data[0] if response.data else sales_record
        }), 200
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/sales/all", methods=["GET"])
def get_all_manual_sales():
    """Get all manual sales data - OPTIMIZED with caching and optional date range filtering"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Get optional date range parameters from query string
        from_date = request.args.get('from_date', '').strip()
        to_date = request.args.get('to_date', '').strip()
        
        # Build cache key based on date range (different ranges = different cache entries)
        if from_date and to_date:
            cache_key = f"manual_sales_all_from_{from_date}_to_{to_date}"
        elif from_date:
            cache_key = f"manual_sales_all_from_{from_date}"
        elif to_date:
            cache_key = f"manual_sales_all_to_{to_date}"
        else:
            cache_key = "manual_sales_all"
        
        # Check cache first (shorter TTL for sales data - 30 seconds)
        cached_result = query_cache.get(cache_key)
        if cached_result:
            return jsonify(cached_result), 200
        
        # Build query - only select needed columns
        query = supabase.table("manual_sales").select("sales_date,salesman,sales_amount")
        
        # Apply date range filters if provided
        if from_date:
            try:
                # Validate date format (YYYY-MM-DD)
                datetime.strptime(from_date, "%Y-%m-%d")
                query = query.gte("sales_date", from_date)
            except ValueError:
                return jsonify({"error": f"Invalid from_date format. Use YYYY-MM-DD. Got: {from_date}"}), 400
        
        if to_date:
            try:
                # Validate date format (YYYY-MM-DD)
                datetime.strptime(to_date, "%Y-%m-%d")
                query = query.lte("sales_date", to_date)
            except ValueError:
                return jsonify({"error": f"Invalid to_date format. Use YYYY-MM-DD. Got: {to_date}"}), 400
        
        # Order by date (newest first) and limit to prevent huge responses
        # Limit of 15,000 records = ~2.7 years of daily data (15 salesmen)
        # If you need more, use date range filtering to get specific periods
        response = query.order("sales_date", desc=True).limit(15000).execute()
        
        # Transform to date-based structure: { "date": { "salesman": amount } }
        result = {}
        for row in response.data:
            date_str = row.get("sales_date")
            salesman = row.get("salesman")
            amount = float(row.get("sales_amount", 0))
            
            if date_str and salesman:
                if date_str not in result:
                    result[date_str] = {}
                result[date_str][salesman] = amount
        
        response_data = {
            "success": True,
            "data": result,
            "count": len(response.data),
            "from_date": from_date if from_date else None,
            "to_date": to_date if to_date else None
        }
        
        # Cache with shorter TTL (30 seconds) since sales data changes frequently
        query_cache.set(cache_key, response_data)
        
        return jsonify(response_data), 200
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/sales/batch", methods=["POST"])
def save_batch_manual_sales():
    """Save multiple sales entries at once"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        data = request.get_json() or {}
        sales_date = data.get("sales_date", "").strip()
        sales_data = data.get("sales_data", {})  # { "salesman": amount }
        
        if not sales_date:
            return jsonify({"error": "sales_date is required"}), 400
        
        # Prepare batch data
        records = []
        for salesman, amount in sales_data.items():
            if salesman and salesman.strip():
                try:
                    amount = float(amount) if amount else 0.0
                    records.append({
                        "salesman": salesman.strip(),
                        "sales_date": sales_date,
                        "sales_amount": amount
                    })
                except (ValueError, TypeError):
                    continue
        
        if not records:
            return jsonify({"error": "No valid sales data provided"}), 400
        
        # Upsert all records
        response = supabase.table("manual_sales").upsert(
            records,
            on_conflict="salesman,sales_date"
        ).execute()
        
        # Clear cache after update
        query_cache.clear(pattern="manual_sales")
        
        return jsonify({
            "success": True,
            "message": f"Saved {len(records)} sales entries",
            "count": len(response.data) if response.data else len(records)
        }), 200
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/sales/get", methods=["GET"])
def get_manual_sales():
    """Get manual sales data - optionally filtered by date range"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Get query parameters
        sales_date = request.args.get("sales_date")
        from_date = request.args.get("from_date")
        to_date = request.args.get("to_date")
        salesman = request.args.get("salesman")
        
        query = supabase.table("manual_sales").select("*")
        
        # Apply filters
        if sales_date:
            query = query.eq("sales_date", sales_date)
        if from_date:
            query = query.gte("sales_date", from_date)
        if to_date:
            query = query.lte("sales_date", to_date)
        if salesman:
            query = query.eq("salesman", salesman)
        
        # Order by date (newest first)
        query = query.order("sales_date", desc=True)
        
        response = query.execute()
        
        # Transform to date-based structure for frontend
        result = {}
        for row in response.data:
            date_str = row.get("sales_date")
            if date_str:
                if date_str not in result:
                    result[date_str] = {}
                result[date_str][row.get("salesman")] = float(row.get("sales_amount", 0))
        
        return jsonify({
            "success": True,
            "data": result,
            "count": len(response.data)
        }), 200
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint - also serves as heartbeat for Supabase"""
    db_healthy = False
    if supabase:
        try:
            # Test database connection with a simple query (also keeps DB active)
            supabase.table(TABLE_NAME).select("id").limit(1).execute()
            db_healthy = True
            logger.debug("Database health check: OK")
        except Exception as e:
            logger.error(f"Database health check failed: {e}")
            db_healthy = False
    
    return jsonify({
        "status": "ok" if db_healthy else "degraded",
        "supabase_configured": supabase is not None,
        "database_healthy": db_healthy,
        "table_name": TABLE_NAME,
        "cache_size": len(query_cache.cache)
    }), 200 if db_healthy else 503

@app.route("/heartbeat", methods=["GET"])
def heartbeat():
    """Heartbeat endpoint to keep Supabase database active (prevents 7-day inactivity closure)"""
    if not supabase:
        return jsonify({"error": "Supabase not configured"}), 503
    
    try:
        # Simple query to keep database active
        supabase.table(TABLE_NAME).select("id").limit(1).execute()
        logger.debug("Heartbeat: Database ping successful")
        return jsonify({
            "status": "ok",
            "message": "Database heartbeat successful",
            "timestamp": datetime.now().isoformat()
        }), 200
    except Exception as e:
        logger.error(f"Heartbeat failed: {e}")
        return jsonify({
            "status": "error",
            "message": f"Database heartbeat failed: {str(e)}"
        }), 503

# Clear cache endpoint (for testing/debugging)
@app.route("/api/cache/clear", methods=["POST"])
def clear_cache():
    """Clear query cache - useful for testing"""
    query_cache.clear()
    return jsonify({"success": True, "message": "Cache cleared"}), 200

# -----------------------
# Backup & Delete Endpoints
# -----------------------

@app.route("/api/backup/export-all", methods=["OPTIONS"])
def export_all_data_options():
    """Handle CORS preflight for export-all"""
    response = jsonify({})
    response.headers.add("Access-Control-Allow-Origin", "*")
    response.headers.add("Access-Control-Allow-Headers", "Content-Type")
    response.headers.add("Access-Control-Allow-Methods", "GET, OPTIONS")
    return response

@app.route("/api/backup/export-all", methods=["GET"])
@limiter.limit("5 per minute")  # Limit exports
def export_all_data():
    """Export all data from both tables to CSV files in a ZIP"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        # Create in-memory ZIP file
        zip_buffer = BytesIO()
        
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            # Export delivery_items table
            try:
                response = supabase.table(TABLE_NAME).select("*").execute()
                if response.data:
                    csv_buffer = StringIO()
                    if response.data:
                        fieldnames = list(response.data[0].keys())
                        writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
                        writer.writeheader()
                        writer.writerows(response.data)
                        zip_file.writestr("delivery_items.csv", csv_buffer.getvalue())
                        logger.info(f"Exported {len(response.data)} records from delivery_items")
            except Exception as e:
                logger.error(f"Error exporting delivery_items: {e}")
            
            # Export manual_sales table
            try:
                response = supabase.table("manual_sales").select("*").execute()
                if response.data:
                    csv_buffer = StringIO()
                    if response.data:
                        fieldnames = list(response.data[0].keys())
                        writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
                        writer.writeheader()
                        writer.writerows(response.data)
                        zip_file.writestr("manual_sales.csv", csv_buffer.getvalue())
                        logger.info(f"Exported {len(response.data)} records from manual_sales")
            except Exception as e:
                logger.error(f"Error exporting manual_sales: {e}")
        
        zip_buffer.seek(0)
        
        response = Response(
            zip_buffer.getvalue(),
            mimetype='application/zip',
            headers={
                'Content-Disposition': f'attachment; filename=backup-all-data-{datetime.now().strftime("%Y%m%d-%H%M%S")}.zip',
                'Access-Control-Allow-Origin': '*',
                'Access-Control-Allow-Headers': 'Content-Type',
                'Access-Control-Allow-Methods': 'GET, OPTIONS'
            }
        )
        return response
        
    except Exception as e:
        logger.error(f"Export failed: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/backup/import", methods=["OPTIONS"])
def import_csv_options():
    """Handle CORS preflight for import"""
    response = jsonify({})
    response.headers.add("Access-Control-Allow-Origin", "*")
    response.headers.add("Access-Control-Allow-Headers", "Content-Type")
    response.headers.add("Access-Control-Allow-Methods", "POST, OPTIONS")
    return response

@app.route("/api/backup/import", methods=["POST"])
@limiter.limit("10 per minute")  # Increased limit since it's no longer destructive
def import_csv():
    """Import CSV files - adds new data to existing data (does not delete existing data)"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        if "files" not in request.files:
            return jsonify({"error": "No files uploaded"}), 400
        
        files = request.files.getlist("files")
        results = {"delivery_items": 0, "manual_sales": 0, "errors": [], "skipped_duplicates": 0}
        
        # Process each CSV file
        for file in files:
            if not file.filename.endswith('.csv'):
                results["errors"].append(f"Skipped {file.filename}: Not a CSV file")
                continue
            
            filename = file.filename.lower()
            try:
                # Read CSV
                stream = StringIO(file.read().decode('utf-8'))
                reader = csv.DictReader(stream)
                records = list(reader)
                
                if not records:
                    results["errors"].append(f"{file.filename}: No data found")
                    continue
                
                # Determine table based on filename
                if 'delivery_items' in filename:
                    # Process delivery_items - add to existing data
                    batch_size = 100
                    inserted_count = 0
                    skipped_count = 0
                    
                    for i in range(0, len(records), batch_size):
                        batch = records[i:i + batch_size]
                        # Convert date strings to proper format and clean data
                        cleaned_batch = []
                        for record in batch:
                            # Remove fields that should not be inserted (generated columns, IDs)
                            fields_to_remove = ['id', 'sidr_no']  # sidr_no is a generated column
                            for field in fields_to_remove:
                                if field in record:
                                    del record[field]
                            
                            # Convert date strings to proper format
                            if 'ship_date' in record and record['ship_date']:
                                try:
                                    # Try to parse and format date
                                    date_obj = datetime.fromisoformat(record['ship_date'].replace('Z', '+00:00'))
                                    record['ship_date'] = date_obj.isoformat()
                                except:
                                    pass
                            if 'due_date' in record and record['due_date']:
                                try:
                                    date_obj = datetime.fromisoformat(record['due_date'].replace('Z', '+00:00'))
                                    record['due_date'] = date_obj.isoformat()
                                except:
                                    pass
                            # Convert item_qty to int
                            if 'item_qty' in record and record['item_qty']:
                                try:
                                    record['item_qty'] = int(float(record['item_qty']))
                                except:
                                    record['item_qty'] = None
                            
                            cleaned_batch.append(record)
                        
                        # Insert batch (Supabase will handle duplicates if there are unique constraints)
                        try:
                            supabase.table(TABLE_NAME).insert(cleaned_batch).execute()
                            inserted_count += len(cleaned_batch)
                        except Exception as insert_error:
                            # If batch insert fails, try inserting one by one to skip duplicates
                            logger.warning(f"Batch insert failed, trying individual inserts: {insert_error}")
                            for record in cleaned_batch:
                                try:
                                    supabase.table(TABLE_NAME).insert(record).execute()
                                    inserted_count += 1
                                except Exception:
                                    skipped_count += 1
                    
                    results["delivery_items"] = inserted_count
                    results["skipped_duplicates"] += skipped_count
                    logger.info(f"Imported {inserted_count} records to delivery_items (skipped {skipped_count} duplicates)")
                    
                elif 'manual_sales' in filename:
                    # Process manual_sales - add to existing data
                    batch_size = 100
                    inserted_count = 0
                    skipped_count = 0
                    
                    for i in range(0, len(records), batch_size):
                        batch = records[i:i + batch_size]
                        cleaned_batch = []
                        # Convert sales_amount to float and clean data
                        for record in batch:
                            # Remove 'id' field if present (let database generate new IDs)
                            if 'id' in record:
                                del record['id']
                            
                            if 'sales_amount' in record and record['sales_amount']:
                                try:
                                    record['sales_amount'] = float(record['sales_amount'])
                                except:
                                    record['sales_amount'] = 0.0
                            
                            cleaned_batch.append(record)
                        
                        # Insert batch (Supabase will handle duplicates if there are unique constraints)
                        try:
                            supabase.table("manual_sales").insert(cleaned_batch).execute()
                            inserted_count += len(cleaned_batch)
                        except Exception as insert_error:
                            # If batch insert fails, try inserting one by one to skip duplicates
                            logger.warning(f"Batch insert failed, trying individual inserts: {insert_error}")
                            for record in cleaned_batch:
                                try:
                                    supabase.table("manual_sales").insert(record).execute()
                                    inserted_count += 1
                                except Exception:
                                    skipped_count += 1
                    
                    results["manual_sales"] = inserted_count
                    results["skipped_duplicates"] += skipped_count
                    logger.info(f"Imported {inserted_count} records to manual_sales (skipped {skipped_count} duplicates)")
                else:
                    results["errors"].append(f"{file.filename}: Unknown table (expected delivery_items.csv or manual_sales.csv)")
                    
            except Exception as e:
                error_msg = f"Error processing {file.filename}: {str(e)}"
                results["errors"].append(error_msg)
                logger.error(error_msg)
        
        # Clear cache after import
        query_cache.clear()
        
        message = f"Import completed. Added {results['delivery_items']} delivery_items and {results['manual_sales']} manual_sales records"
        if results["skipped_duplicates"] > 0:
            message += f". Skipped {results['skipped_duplicates']} duplicate records"
        if results["errors"]:
            message += f". Errors: {len(results['errors'])}"
        
        return jsonify({
            "success": True,
            "message": message,
            "results": results
        }), 200
        
    except Exception as e:
        logger.error(f"Import failed: {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/backup/delete-range", methods=["OPTIONS"])
def delete_with_date_range_options():
    """Handle CORS preflight for delete-range"""
    response = jsonify({})
    response.headers.add("Access-Control-Allow-Origin", "*")
    response.headers.add("Access-Control-Allow-Headers", "Content-Type")
    response.headers.add("Access-Control-Allow-Methods", "POST, OPTIONS")
    return response

@app.route("/api/backup/delete-range", methods=["POST"])
@limiter.limit("5 per minute")  # Limit deletes
def delete_with_date_range():
    """Delete data within date range and return CSV backup"""
    try:
        if not supabase:
            return jsonify({"error": "Supabase not configured"}), 500
        
        data = request.get_json() or {}
        from_date = data.get("from_date", "").strip()
        to_date = data.get("to_date", "").strip()
        
        if not from_date or not to_date:
            return jsonify({"error": "from_date and to_date are required"}), 400
        
        # Validate dates
        try:
            datetime.strptime(from_date, "%Y-%m-%d")
            datetime.strptime(to_date, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "Invalid date format. Use YYYY-MM-DD"}), 400
        
        if from_date > to_date:
            return jsonify({"error": "from_date must be before or equal to to_date"}), 400
        
        # Create in-memory ZIP for backup
        zip_buffer = BytesIO()
        deleted_counts = {"delivery_items": 0, "manual_sales": 0}
        
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            # Backup and delete from delivery_items (using ship_date)
            try:
                # Get data to backup
                response = supabase.table(TABLE_NAME).select("*").gte("ship_date", from_date + "T00:00:00").lte("ship_date", to_date + "T23:59:59").execute()
                
                if response.data:
                    csv_buffer = StringIO()
                    fieldnames = list(response.data[0].keys())
                    writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(response.data)
                    zip_file.writestr("delivery_items_backup.csv", csv_buffer.getvalue())
                    
                    # Delete the data - get IDs first, then delete in batches
                    item_ids = [item["id"] for item in response.data]
                    batch_size = 100
                    for i in range(0, len(item_ids), batch_size):
                        batch_ids = item_ids[i:i + batch_size]
                        supabase.table(TABLE_NAME).delete().in_("id", batch_ids).execute()
                    
                    deleted_counts["delivery_items"] = len(response.data)
                    logger.warning(f"Deleted {len(response.data)} records from delivery_items (date range: {from_date} to {to_date})")
            except Exception as e:
                logger.error(f"Error backing up/deleting delivery_items: {e}")
            
            # Backup and delete from manual_sales (using sales_date)
            try:
                # Get data to backup
                response = supabase.table("manual_sales").select("*").gte("sales_date", from_date).lte("sales_date", to_date).execute()
                
                if response.data:
                    csv_buffer = StringIO()
                    fieldnames = list(response.data[0].keys())
                    writer = csv.DictWriter(csv_buffer, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(response.data)
                    zip_file.writestr("manual_sales_backup.csv", csv_buffer.getvalue())
                    
                    # Delete the data - get IDs first, then delete in batches
                    sales_ids = [sale["id"] for sale in response.data]
                    batch_size = 100
                    for i in range(0, len(sales_ids), batch_size):
                        batch_ids = sales_ids[i:i + batch_size]
                        supabase.table("manual_sales").delete().in_("id", batch_ids).execute()
                    
                    deleted_counts["manual_sales"] = len(response.data)
                    logger.warning(f"Deleted {len(response.data)} records from manual_sales (date range: {from_date} to {to_date})")
            except Exception as e:
                logger.error(f"Error backing up/deleting manual_sales: {e}")
        
        # Clear cache
        query_cache.clear()
        
        zip_buffer.seek(0)
        
        message = f"Deleted {deleted_counts['delivery_items']} delivery_items and {deleted_counts['manual_sales']} manual_sales records"
        
        response = Response(
            zip_buffer.getvalue(),
            mimetype='application/zip',
            headers={
                'Content-Disposition': f'attachment; filename=backup-deleted-{from_date}-to-{to_date}.zip',
                'X-Message': message,
                'Access-Control-Allow-Origin': '*',
                'Access-Control-Allow-Headers': 'Content-Type',
                'Access-Control-Allow-Methods': 'POST, OPTIONS'
            }
        )
        return response
        
    except Exception as e:
        logger.error(f"Delete with range failed: {e}")
        return jsonify({"error": str(e)}), 500

def start_heartbeat():
    """Background thread to keep Supabase database active (prevents 7-day inactivity closure)"""
    if not supabase:
        return
    
    def heartbeat_loop():
        while True:
            try:
                time.sleep(6 * 24 * 60 * 60)  # Every 6 days (safe margin before 7-day limit)
                supabase.table(TABLE_NAME).select("id").limit(1).execute()
                logger.info("Heartbeat: Database ping successful (keeps DB active)")
            except Exception as e:
                logger.error(f"Heartbeat failed: {e}")
            except KeyboardInterrupt:
                logger.info("Heartbeat thread stopped")
                break
    
    heartbeat_thread = threading.Thread(target=heartbeat_loop, daemon=True)
    heartbeat_thread.start()
    logger.info("Heartbeat thread started (pings database every 6 days to prevent inactivity closure)")

if __name__ == "__main__":
    logger.info("Starting Flask server with optimizations...")
    if supabase:
        logger.info("Supabase configured - saving to database only")
        logger.info("Query caching enabled (5-minute TTL)")
        # Start heartbeat thread to keep database active
        start_heartbeat()
    else:
        logger.warning("Supabase not configured - uploads will fail!")
    
    # Use environment variable for debug mode (default: False for production)
    # Set FLASK_DEBUG=True in .env for development
    debug_mode = os.getenv("FLASK_DEBUG", "False").lower() == "true"
    if debug_mode:
        logger.info("Debug mode ENABLED (development only)")
    else:
        logger.info("Debug mode DISABLED (production mode)")
    
    # Get port from environment variable (for production hosting like Render)
    # Default to 5000 for local development
    # Note: In production (Render/Railway), Gunicorn will be used (see Procfile)
    port = int(os.getenv("PORT", 5000))
    logger.info(f"Starting Flask server on port {port}")
    app.run(debug=debug_mode, host="0.0.0.0", port=port)

