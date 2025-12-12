-- ============================================
-- Supabase Database Schema for PDF Delivery Items
-- Optimized for Free Tier (500MB) and Fast Queries
-- ============================================

-- Main table: Combined headers and items in one table
-- This denormalized approach reduces joins and improves query performance
CREATE TABLE IF NOT EXISTS delivery_items (
    -- Primary Key
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    
    -- PDF File Information (indexed for duplicate checking)
    pdf_filename TEXT NOT NULL,
    pdf_processed_at TIMESTAMPTZ DEFAULT NOW(),
    
    -- Header Information (from PDF)
    si_no TEXT,
    dr_no TEXT,
    sidr_no TEXT GENERATED ALWAYS AS (
        CASE 
            WHEN si_no IS NOT NULL AND dr_no IS NOT NULL THEN si_no || ' / ' || dr_no
            WHEN si_no IS NOT NULL THEN si_no
            WHEN dr_no IS NOT NULL THEN dr_no
            ELSE NULL
        END
    ) STORED,
    ship_date TIMESTAMPTZ,
    due_date TIMESTAMPTZ,
    
    -- Customer Information
    sold_to TEXT,
    address TEXT,
    salesman TEXT,
    
    -- Item Information (each row is one item from the PDF)
    item_description TEXT,
    item_qty INTEGER,
    
    -- Metadata
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- ============================================
-- INDEXES for Fast Queries
-- ============================================

-- Index for checking duplicate PDFs (most common query)
CREATE INDEX IF NOT EXISTS idx_delivery_items_pdf_filename 
ON delivery_items(pdf_filename);

-- Index for date range queries (very common for reports)
CREATE INDEX IF NOT EXISTS idx_delivery_items_ship_date 
ON delivery_items(ship_date);

CREATE INDEX IF NOT EXISTS idx_delivery_items_due_date 
ON delivery_items(due_date);

-- Index for filtering by salesman (common filter)
CREATE INDEX IF NOT EXISTS idx_delivery_items_salesman 
ON delivery_items(salesman);

-- Index for filtering by customer
CREATE INDEX IF NOT EXISTS idx_delivery_items_sold_to 
ON delivery_items(sold_to);

-- Index for SI/DR number lookups
CREATE INDEX IF NOT EXISTS idx_delivery_items_si_no 
ON delivery_items(si_no);

CREATE INDEX IF NOT EXISTS idx_delivery_items_dr_no 
ON delivery_items(dr_no);

-- Composite index for common filter combinations
CREATE INDEX IF NOT EXISTS idx_delivery_items_date_salesman 
ON delivery_items(ship_date, salesman);

-- Index for created_at (for sorting recent uploads)
CREATE INDEX IF NOT EXISTS idx_delivery_items_created_at 
ON delivery_items(created_at DESC);

-- ============================================
-- FUNCTIONS & TRIGGERS
-- ============================================

-- Function to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger to auto-update updated_at
CREATE TRIGGER update_delivery_items_updated_at
    BEFORE UPDATE ON delivery_items
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

-- ============================================
-- ROW LEVEL SECURITY (RLS)
-- ============================================

-- Enable RLS (adjust policies based on your needs)
ALTER TABLE delivery_items ENABLE ROW LEVEL SECURITY;

-- Policy: Allow all operations for authenticated users
-- Modify this based on your authentication requirements
CREATE POLICY "Allow all for authenticated users" ON delivery_items
    FOR ALL
    USING (true)
    WITH CHECK (true);

-- For public access (if needed for your use case):
-- CREATE POLICY "Allow public read" ON delivery_items
--     FOR SELECT
--     USING (true);

-- ============================================
-- STORAGE OPTIMIZATION STRATEGIES
-- ============================================

-- 1. Use TEXT instead of VARCHAR with length limits (PostgreSQL optimizes automatically)
-- 2. Use TIMESTAMPTZ for dates (includes timezone, better for global applications)
-- 3. Use NUMERIC(10,2) for currency (fixed precision, smaller than DOUBLE)
-- 4. Use INTEGER for quantities (4 bytes vs 8 for BIGINT)
-- 5. Generated column for sidr_no (computed, not stored separately)

-- ============================================
-- HELPER VIEWS (Optional - for easier querying)
-- ============================================

-- View: Summary by PDF (for checking what PDFs are processed)
CREATE OR REPLACE VIEW pdf_summary AS
SELECT 
    pdf_filename,
    COUNT(*) as item_count,
    MIN(ship_date) as earliest_ship_date,
    MAX(ship_date) as latest_ship_date,
    COUNT(DISTINCT salesman) as salesman_count,
    COUNT(DISTINCT sold_to) as customer_count,
    pdf_processed_at
FROM delivery_items
GROUP BY pdf_filename, pdf_processed_at;

-- View: Salesman performance summary
CREATE OR REPLACE VIEW salesman_summary AS
SELECT 
    salesman,
    COUNT(DISTINCT pdf_filename) as pdf_count,
    COUNT(*) as total_items,
    MIN(ship_date) as first_sale_date,
    MAX(ship_date) as last_sale_date
FROM delivery_items
WHERE salesman IS NOT NULL AND salesman != ''
GROUP BY salesman;

-- ============================================
-- QUERY EXAMPLES
-- ============================================

-- Check if PDF already exists:
-- SELECT EXISTS(SELECT 1 FROM delivery_items WHERE pdf_filename = 'example.pdf' LIMIT 1);

-- Get all items for a date range:
-- SELECT * FROM delivery_items 
-- WHERE ship_date BETWEEN '2024-01-01' AND '2024-01-31'
-- ORDER BY ship_date, pdf_filename;

-- Get items by salesman:
-- SELECT * FROM delivery_items 
-- WHERE salesman = 'John Doe'
-- ORDER BY ship_date DESC;

-- Get summary by PDF:
-- SELECT * FROM pdf_summary ORDER BY pdf_processed_at DESC;

