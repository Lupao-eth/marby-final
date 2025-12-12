-- ============================================
-- Manual Sales Data Table
-- Stores daily sales entries for each salesman
-- ============================================

CREATE TABLE IF NOT EXISTS manual_sales (
    -- Primary Key
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    
    -- Sales Information
    salesman TEXT NOT NULL,
    sales_date DATE NOT NULL,
    sales_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
    
    -- Metadata
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    
    -- Unique constraint: one entry per salesman per date
    UNIQUE(salesman, sales_date)
);

-- ============================================
-- INDEXES for Fast Queries
-- ============================================

-- Index for date queries (very common)
CREATE INDEX IF NOT EXISTS idx_manual_sales_sales_date 
ON manual_sales(sales_date);

-- Index for salesman queries
CREATE INDEX IF NOT EXISTS idx_manual_sales_salesman 
ON manual_sales(salesman);

-- Composite index for common queries (salesman + date)
CREATE INDEX IF NOT EXISTS idx_manual_sales_salesman_date 
ON manual_sales(salesman, sales_date);

-- Index for created_at (for sorting)
CREATE INDEX IF NOT EXISTS idx_manual_sales_created_at 
ON manual_sales(created_at DESC);

-- ============================================
-- FUNCTIONS & TRIGGERS
-- ============================================

-- Function to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_manual_sales_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger to auto-update updated_at
CREATE TRIGGER update_manual_sales_updated_at
    BEFORE UPDATE ON manual_sales
    FOR EACH ROW
    EXECUTE FUNCTION update_manual_sales_updated_at();

-- ============================================
-- ROW LEVEL SECURITY (RLS)
-- ============================================

-- Enable RLS
ALTER TABLE manual_sales ENABLE ROW LEVEL SECURITY;

-- Policy: Allow all operations (adjust based on your needs)
CREATE POLICY "Allow all for manual sales" ON manual_sales
    FOR ALL
    USING (true)
    WITH CHECK (true);

-- ============================================
-- HELPER VIEWS
-- ============================================

-- View: Daily sales summary
CREATE OR REPLACE VIEW daily_sales_summary AS
SELECT 
    sales_date,
    COUNT(DISTINCT salesman) as salesman_count,
    SUM(sales_amount) as total_sales,
    AVG(sales_amount) as avg_sales_per_salesman,
    MIN(sales_amount) as min_sales,
    MAX(sales_amount) as max_sales
FROM manual_sales
GROUP BY sales_date
ORDER BY sales_date DESC;

-- View: Salesman total sales
CREATE OR REPLACE VIEW salesman_total_sales AS
SELECT 
    salesman,
    COUNT(DISTINCT sales_date) as days_with_sales,
    SUM(sales_amount) as total_sales,
    AVG(sales_amount) as avg_daily_sales,
    MIN(sales_date) as first_sale_date,
    MAX(sales_date) as last_sale_date
FROM manual_sales
GROUP BY salesman
ORDER BY total_sales DESC;

