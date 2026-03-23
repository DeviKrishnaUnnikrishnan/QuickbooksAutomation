"""
Test Extraction Service
=======================
Tests for data extraction functionality.

Version: 1.0
Created: January 14, 2026
"""

import pytest
from src.controller.extraction_service import ExtractionService


class TestExtractionService:
    """Tests for ExtractionService."""
    
    def test_extract_from_csv(self, db_session, sample_csv_file):
        """Test extraction from CSV file."""
        service = ExtractionService(db_session)
        result = service.extract_from_file(str(sample_csv_file))
        
        assert result.success is True
        assert len(result.invoices) == 2  # Two unique invoices
        assert result.processed_rows == 3
        
        # Check first invoice
        inv1 = next((inv for inv in result.invoices if inv.invoice_number == "INV-001"), None)
        assert inv1 is not None
        assert inv1.customer_name == "Acme Corp"
        assert len(inv1.line_items) == 2
        assert inv1.total == 1500.00
    
    def test_extract_from_xlsx(self, db_session, sample_xlsx_file):
        """Test extraction from XLSX file."""
        service = ExtractionService(db_session)
        result = service.extract_from_file(str(sample_xlsx_file))
        
        assert result.success is True
        assert len(result.invoices) == 2  # Two unique invoices
    
    def test_extract_nonexistent_file(self, db_session):
        """Test extraction from non-existent file."""
        service = ExtractionService(db_session)
        result = service.extract_from_file("/nonexistent/file.csv")
        
        assert result.success is False
        assert len(result.errors) > 0
        assert "FILE_NOT_FOUND" in result.errors[0]["code"]
    
    def test_extract_unsupported_format(self, db_session, temp_upload_dir):
        """Test extraction from unsupported file format."""
        # Create a text file
        txt_file = temp_upload_dir / "test.txt"
        txt_file.write_text("Hello World")
        
        service = ExtractionService(db_session)
        result = service.extract_from_file(str(txt_file))
        
        assert result.success is False
        assert "UNSUPPORTED_FORMAT" in result.errors[0]["code"]
    
    def test_preview_extraction(self, db_session, sample_csv_file):
        """Test extraction preview."""
        service = ExtractionService(db_session)
        preview = service.preview_extraction(str(sample_csv_file), max_rows=1)
        
        assert preview["success"] is True
        assert preview["total_invoices"] == 2
        assert len(preview["sample_invoices"]) <= 1


class TestLineItemCalculations:
    """Tests for line item calculations."""
    
    def test_line_item_amount_calculation(self):
        """Test line item amount calculation."""
        from src.controller.extraction_service import LineItem
        
        item = LineItem(
            description="Test Item",
            quantity=5,
            unit_price=10.00,
            amount=0,  # Should be calculated
        )
        
        assert item.calculate_amount() == 50.00
    
    def test_line_item_with_explicit_amount(self):
        """Test line item with explicit amount."""
        from src.controller.extraction_service import LineItem
        
        item = LineItem(
            description="Test Item",
            quantity=5,
            unit_price=10.00,
            amount=100.00,  # Explicit amount
        )
        
        assert item.calculate_amount() == 100.00  # Uses explicit amount


class TestInvoiceCalculations:
    """Tests for invoice calculations."""
    
    def test_invoice_totals(self):
        """Test invoice total calculations."""
        from src.controller.extraction_service import ExtractedInvoice, LineItem
        
        invoice = ExtractedInvoice(
            invoice_number="TEST-001",
            customer_name="Test Customer",
            line_items=[
                LineItem(description="Item 1", quantity=2, unit_price=50.00),
                LineItem(description="Item 2", quantity=1, unit_price=100.00, tax_rate=10.0),
            ]
        )
        
        invoice.calculate_totals()
        
        assert invoice.subtotal == 200.00
        assert invoice.tax_amount == 10.00  # 10% of 100
        assert invoice.total == 210.00
