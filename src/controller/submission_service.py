"""
QuickBooks Submission Service
=============================
Handles submission of financial data to QuickBooks Online API.

Implements:
- FR-020 to FR-025: Data submission to QuickBooks
- LLR-018 to LLR-022: QuickBooks API integration
- NFR-008: API integration reliability

Version: 1.1
Created: January 14, 2026
Updated: February 4, 2026 - Added optimized batch processing and parallel attachments
"""

import httpx
import re
import asyncio
from typing import Dict, List, Optional, Any, Tuple, Set
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import time

from src.model.base import (
    QBSyncHistory,
    QBBatchSubmission,
    get_session,
    Notification,
    UserQBCredentials
)
from src.controller.logger_service import LoggerService
from src.controller.quickbooks_service import QuickBooksService
from src.config import BASE_DIR


class SubmissionService:
    """
    Service for submitting financial data to QuickBooks Online API.
    
    Responsibilities:
    - Transform extracted data to QuickBooks format
    - Submit invoices, bills, credit notes to QuickBooks
    - Handle API errors and retries
    - Track submission history
    - Manage batch submissions
    - Upload attachments linked to invoices/bills (parallel upload)
    
    Optimizations (v1.1):
    - File cache for attachment lookups
    - Parallel attachment uploads via thread pool
    - Batch API support for entity creation (max 30 per batch)
    """
    
    # Default folder for uploaded attachment files
    UPLOADED_FILES_FOLDER = BASE_DIR / "uploaded_files"
    
    # File cache for faster attachment lookups
    _file_cache: Dict[str, Path] = {}
    _file_cache_timestamp: float = 0
    _FILE_CACHE_TTL: float = 30.0  # Cache TTL in seconds

    # Comprehensive exchange rate column name variations.
    # Must stay in sync with QuickBooksService._extract_currency_exchange_values.
    _EXCHANGE_RATE_KEYS = [
        "ExchangeRate", "Exchange Rate", "exchange_rate",
        "exchange rate", "Exchange rate", "Exchange_Rate",
        "FX Rate", "FXRate", "Rate of Exchange",
    ]

    @staticmethod
    def _extract_exchange_rate_value(header: Dict[str, Any]):
        """Extract the raw exchange rate value from a header dict.

        Iterates through all known column-name variations using explicit
        ``is not None`` / ``!= ''`` checks so that falsy-but-valid values
        (e.g. ``0``, ``0.0``) are never silently skipped by a Python
        ``or``-chain.

        Returns the first non-None, non-empty value found, or ``None``.
        """
        for key in SubmissionService._EXCHANGE_RATE_KEYS:
            val = header.get(key)
            if val is not None and val != "":
                return val
        return None
    
    def __init__(self):
        """Initialize submission service."""
        self.logger = LoggerService()
        self.qb_api_base_url = "https://sandbox-quickbooks.api.intuit.com/v3/company"
        self.timeout = 30.0

    @staticmethod
    def _parse_amount(value) -> float:
        """Parse a numeric value that may contain comma thousand-separators."""
        if value is None:
            return 0.0
        s = str(value).strip().replace(",", "")
        if not s:
            return 0.0
        try:
            return float(s)
        except (ValueError, TypeError):
            return 0.0
    
    def _refresh_file_cache(self, force: bool = False) -> Dict[str, Path]:
        """
        Build or refresh the file cache for faster attachment lookups.
        
        The cache maps various filename variations to their actual file paths.
        This avoids repeated directory scans during batch processing.
        
        Args:
            force: If True, force cache refresh regardless of TTL
            
        Returns:
            The file cache dictionary
        """
        current_time = time.time()
        
        # Check if cache needs refresh
        if not force and (current_time - self._file_cache_timestamp) < self._FILE_CACHE_TTL:
            return self._file_cache
        
        self.logger.info("Refreshing file cache for attachment lookups...")
        self._file_cache = {}
        
        if not self.UPLOADED_FILES_FOLDER.exists():
            self.logger.warning(f"Uploaded files folder not found: {self.UPLOADED_FILES_FOLDER}")
            self._file_cache_timestamp = current_time
            return self._file_cache
        
        # Scan directory and build cache with multiple lookup keys
        file_count = 0
        for file_path in self.UPLOADED_FILES_FOLDER.iterdir():
            if file_path.is_file():
                file_count += 1
                filename_lower = file_path.name.lower()
                
                # Store exact filename
                self._file_cache[filename_lower] = file_path
                
                # Store sanitized version
                sanitized = self._sanitize_filename(filename_lower)
                self._file_cache[sanitized] = file_path
                
                # Store without timestamp prefix if present
                # Pattern: YYYYMMDDHHMMSS_filename.ext
                if len(filename_lower) > 15 and filename_lower[14] == '_':
                    filename_no_timestamp = filename_lower[15:]
                    self._file_cache[filename_no_timestamp] = file_path
                    
                    # Also store sanitized version without timestamp
                    sanitized_no_ts = self._sanitize_filename(filename_no_timestamp)
                    self._file_cache[sanitized_no_ts] = file_path
        
        self._file_cache_timestamp = current_time
        self.logger.info(f"File cache refreshed: {file_count} files indexed with {len(self._file_cache)} lookup keys")
        
        return self._file_cache
    
    def _sanitize_filename(self, filename: str) -> str:
        """
        Sanitize filename by replacing special characters with underscores.
        This matches the sanitization done in extraction_service.py.
        
        Args:
            filename: Original filename
            
        Returns:
            Sanitized filename
        """
        name = Path(filename).name
        return re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    
    def find_attachment_file(self, filename: str, use_cache: bool = True) -> Optional[Path]:
        """
        Find an attachment file in the uploaded_files folder.
        
        OPTIMIZED: Uses file cache for faster lookups during batch processing.
        The cache is automatically refreshed after TTL expires.
        
        Searches for the file by matching the filename (case-insensitive).
        The files in uploaded_files have spaces and special chars replaced with underscores,
        and may have a timestamp prefix (YYYYMMDDHHMMSS_).
        
        Args:
            filename: The filename from the invoice/bill data (e.g., "eco 302 - amal.png")
            use_cache: If True, use cached file list for faster lookup (default True)
            
        Returns:
            Path to the file if found, None otherwise
        """
        if not filename or not filename.strip():
            return None
        
        filename = filename.strip()
        
        # Check if the folder exists
        if not self.UPLOADED_FILES_FOLDER.exists():
            self.logger.warning(f"Uploaded files folder not found: {self.UPLOADED_FILES_FOLDER}")
            return None
        
        # Normalize filename for comparison (lowercase, strip whitespace)
        target_filename_lower = filename.lower()
        
        # Also create a sanitized version (spaces and special chars → underscores)
        sanitized_target = self._sanitize_filename(filename).lower()
        
        # OPTIMIZATION: Use cache for faster lookups
        if use_cache:
            file_cache = self._refresh_file_cache()
            
            # Direct cache lookups (O(1) instead of O(n) directory scan)
            # Try exact match
            if target_filename_lower in file_cache:
                self.logger.debug(f"Cache hit (exact): {filename}")
                return file_cache[target_filename_lower]
            
            # Try sanitized match
            if sanitized_target in file_cache:
                self.logger.debug(f"Cache hit (sanitized): {filename}")
                return file_cache[sanitized_target]
            
            # If no extension, try with common extensions
            if '.' not in filename:
                for ext in ['.pdf', '.png', '.jpg', '.jpeg', '.xlsx', '.xls', '.docx', '.doc']:
                    key_with_ext = target_filename_lower + ext
                    if key_with_ext in file_cache:
                        self.logger.debug(f"Cache hit (with extension): {filename}{ext}")
                        return file_cache[key_with_ext]
                    
                    sanitized_with_ext = sanitized_target + ext
                    if sanitized_with_ext in file_cache:
                        self.logger.debug(f"Cache hit (sanitized with extension): {filename}{ext}")
                        return file_cache[sanitized_with_ext]
            
            # Search for timestamped variations in cache
            for cached_name, file_path in file_cache.items():
                # Check if cache key ends with our target (handles timestamp prefix)
                if cached_name.endswith(f"_{target_filename_lower}") or cached_name.endswith(f"_{sanitized_target}"):
                    self.logger.debug(f"Cache hit (timestamped): {filename}")
                    return file_path
            
            self.logger.warning(f"Attachment file not found in cache: {filename}")
            return None
        
        # Fallback: Full directory scan (original logic)
        self.logger.info(f"Searching for attachment file (no cache): {filename}")
        
        # If no extension in target, prepare variations to search for
        target_has_extension = '.' in filename
        if not target_has_extension:
            possible_extensions = ['.pdf', '.png', '.jpg', '.jpeg', '.xlsx', '.xls', '.docx', '.doc']
            target_variations = [target_filename_lower + ext for ext in possible_extensions]
            sanitized_variations = [sanitized_target + ext for ext in possible_extensions]
        else:
            target_variations = [target_filename_lower]
            sanitized_variations = [sanitized_target]
        
        # Search for matching files
        for file_path in self.UPLOADED_FILES_FOLDER.iterdir():
            if file_path.is_file():
                stored_filename = file_path.name.lower()
                
                # Check for exact match with original filename (with or without extension)
                if stored_filename == target_filename_lower:
                    self.logger.info(f"Found exact match: {file_path}")
                    return file_path
                
                # Check for exact match with sanitized filename
                if stored_filename == sanitized_target:
                    self.logger.info(f"Found exact match (sanitized): {file_path}")
                    return file_path
                
                # Check if stored file ends with target (for timestamped files)
                for variation in target_variations:
                    if stored_filename.endswith(f"_{variation}"):
                        self.logger.info(f"Found timestamped match: {file_path}")
                        return file_path
                
                # Check if stored file ends with sanitized target
                for variation in sanitized_variations:
                    if stored_filename.endswith(f"_{variation}"):
                        self.logger.info(f"Found timestamped match (sanitized): {file_path}")
                        return file_path
                
                # Check without timestamp prefix
                parts = stored_filename.split('_', 1)
                if len(parts) > 1:
                    filename_part = parts[1]
                    if filename_part in target_variations or filename_part in sanitized_variations:
                        self.logger.info(f"Found match after timestamp: {file_path}")
                        return file_path
                
                # Fallback: Check if the base name matches
                target_base = Path(sanitized_target).stem.lower()
                stored_base = file_path.stem.lower()
                if len(stored_base) > 15 and stored_base[14] == '_':
                    stored_base_no_timestamp = stored_base[15:]
                else:
                    stored_base_no_timestamp = stored_base
                
                if stored_base_no_timestamp == target_base:
                    self.logger.info(f"Found base name match: {file_path}")
                    return file_path
                
                target_base_original = Path(target_filename_lower).stem.lower()
                if stored_base_no_timestamp == target_base_original:
                    self.logger.info(f"Found base name match (original): {file_path}")
                    return file_path
        
        self.logger.warning(f"Attachment file not found: {filename}")
        return None
    
    def get_attachment_filename_from_data(self, header_row: Dict[str, Any]) -> Optional[str]:
        """
        Extract the attachment filename from invoice/bill data.
        
        Looks for common field names that might contain the filename.
        
        Args:
            header_row: The header row data from the invoice/bill
            
        Returns:
            The filename if found, None otherwise
        """
        # Try various field name patterns for filename
        filename = (
            header_row.get("Filename") or
            header_row.get("FileName") or
            header_row.get("filename") or
            header_row.get("File Name") or
            header_row.get("file_name") or
            header_row.get("Attachment") or
            header_row.get("attachment") or
            header_row.get("AttachmentFile") or
            header_row.get("attachment_file") or
            ""
        )
        
        if filename and isinstance(filename, str) and filename.strip():
            return filename.strip()
        
        return None
        
    async def submit(
        self,
        user_id: int,
        realm_id: str,
        access_token: str,
        extracted_data: List[Dict[str, Any]],
        entity_type: str = "Invoice",
        batch_id: Optional[int] = None,
        session: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        Submit extracted financial data to QuickBooks Online.
        
        Args:
            user_id: User identifier
            realm_id: QuickBooks company/realm ID
            access_token: Valid OAuth access token
            extracted_data: List of extracted financial records
            entity_type: Type of entity (Invoice, Bill, CreditNote, etc.)
            batch_id: Optional batch submission ID for tracking
            session: SQLAlchemy session (injected from FastAPI dependency)
            
        Returns:
            Dict containing submission results with success/failure details
            
        Implements: FR-020, FR-021, LLR-018, LLR-019
        """
        results = {
            "total": len(extracted_data),
            "successful": 0,
            "failed": 0,
            "errors": [],
            "qb_ids": [],
            "success_details": [],
            "verification_failed": [],
            "attachments": {
                "total": 0,
                "uploaded": 0,
                "failed": 0,
                "not_found": 0
            },
            # Deposit tracking for Sales Receipts
            "deposits": {
                "created": 0,
                "failed": 0,
                "details": []
            }
        }
        
        # Track created payments (Receive Payments) for invoice mapping
        # After creation, these will be shown in the popup for user to map to invoices
        pending_payments_for_matching = []
        seen_payment_refs_in_batch: Set[str] = set()
        seen_deposit_refs_in_batch: Set[str] = set()
        seen_bill_payment_refs_in_batch: Set[Tuple[str, str]] = set()
        
        # Track bill payments (vendor-based) for bill mapping via popup
        pending_bill_payments_for_matching: List[Dict[str, Any]] = []
        
        # OPTIMIZATION: Collect attachments for parallel upload after entity creation
        # Each entry: {doc_number, qb_entity_id, attachment_filename, attachment_path, entity_type}
        pending_attachments: List[Dict[str, Any]] = []
        
        # Map doc_number -> qb_entity_id for attachment entity verification
        created_entities: Dict[str, str] = {}
        
        # Session should be passed from router - don't create here
        
        # Pre-refresh file cache before processing batch
        self._refresh_file_cache(force=True)
        
        try:
            # Log incoming data for debugging
            self.logger.info(f"Starting submission: {len(extracted_data)} records, entity_type={entity_type}")
            if extracted_data:
                self.logger.info(f"Sample record keys: {list(extracted_data[0].keys())}")
                self.logger.info(f"First 2 records: {json.dumps(extracted_data[:2], indent=2, default=str)}")
            
            # Create QuickBooks service instance
            qb_service = QuickBooksService(
                access_token=access_token,
                realm_id=realm_id
            )
            
            # Create batch submission record if batch_id provided
            if batch_id:
                batch_record = session.query(QBBatchSubmission).filter_by(
                    id=batch_id
                ).first()
                if batch_record:
                    batch_record.status = "processing"
                    batch_record.started_at = datetime.now(timezone.utc)
                    session.commit()
            
            # Group records by invoice/bill number
            grouped_records = self._group_by_document_number(extracted_data, entity_type)
            
            self.logger.info(f"Grouped {len(extracted_data)} rows into {len(grouped_records)} documents")
            
            # Update total to reflect grouped documents
            results["total"] = len(grouped_records)
            
            # =============================================================================
            # OPTIMIZED: Use Batch API for Invoice and Bill submissions
            # =============================================================================
            if entity_type == "Invoice":
                # Use batch submission for invoices (more efficient)
                await self._submit_invoices_batch(
                    qb_service=qb_service,
                    grouped_records=grouped_records,
                    results=results,
                    pending_attachments=pending_attachments,
                    created_entities=created_entities,
                    user_id=user_id,
                    session=session
                )
                # Skip the individual processing loop for invoices
                # Jump directly to attachment upload and finalization
            elif entity_type == "Bill":
                # Use batch submission for bills (more efficient)
                await self._submit_bills_batch(
                    qb_service=qb_service,
                    grouped_records=grouped_records,
                    results=results,
                    pending_attachments=pending_attachments,
                    created_entities=created_entities,
                    user_id=user_id,
                    session=session
                )
                # Skip the individual processing loop for bills
                # Jump directly to attachment upload and finalization
            elif entity_type == "SalesReceipt":
                # Use batch submission for receive payments (more efficient)
                await self._submit_receive_payments_batch(
                    qb_service=qb_service,
                    grouped_records=grouped_records,
                    results=results,
                    pending_payments_for_matching=pending_payments_for_matching,
                    seen_payment_refs_in_batch=seen_payment_refs_in_batch,
                    seen_deposit_refs_in_batch=seen_deposit_refs_in_batch,
                    pending_attachments=pending_attachments,
                    created_entities=created_entities,
                    user_id=user_id,
                    session=session
                )
                # Skip the individual processing loop for SalesReceipts
                # Jump directly to attachment upload and finalization
            elif entity_type == "BillPayment":
                # Use batch validation for bill payments (more efficient)
                await self._submit_bill_payments_batch(
                    qb_service=qb_service,
                    grouped_records=grouped_records,
                    results=results,
                    pending_bill_payments_for_matching=pending_bill_payments_for_matching,
                    seen_bill_payment_refs_in_batch=seen_bill_payment_refs_in_batch,
                    pending_attachments=pending_attachments,
                    created_entities=created_entities,
                    user_id=user_id,
                    session=session
                )
                # Skip the individual processing loop for BillPayments
                # Jump directly to attachment upload and finalization
            else:
                # Process each grouped document (JournalEntry, others)
                # Fetch home currency once for multicurrency support
                home_currency = await qb_service.get_home_currency()

                for doc_number, doc_data in grouped_records.items():
                    try:
                        self.logger.info(f"Processing document: {doc_number} with {len(doc_data['line_items'])} line items")
                        
                        # JournalEntry processing
                        if entity_type == "JournalEntry":
                            # =============================================================
                            # JOURNAL ENTRY WORKFLOW
                            # =============================================================
                            payload = await qb_service.format_journal_entry_data(
                                doc_data.get("header", {}),
                                doc_data.get("line_items", []),
                                doc_number=doc_number,
                                home_currency=home_currency
                            )
                            qb_response = await qb_service.create_journal_entry(payload)

                            self.logger.info(f"=== Journal Entry Created: {qb_response.get('doc_number', doc_number)} ===")


                        else:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": f"Unsupported entity_type '{entity_type}'",
                                "line_items": len(doc_data.get("line_items", []))
                            })
                            results["failed"] += 1
                            continue
                        
                        # Process successful submission
                        if qb_response.get("success"):
                            qb_entity_id = qb_response.get("qb_id")
                            results["successful"] += 1
                            results["qb_ids"].append(qb_entity_id)
                        
                            # Store detailed success information
                            success_detail = {
                                "doc_number": doc_number,
                                "qb_id": qb_entity_id,
                                "qb_doc_number": qb_response.get("doc_number"),
                                "entity_type": entity_type,
                                "line_items_count": len(doc_data["line_items"])
                            }
                            
                            if entity_type == "Invoice":
                                success_detail["customer_name"] = doc_data.get("customer_name", "Unknown Customer")
                            elif entity_type == "Bill":
                                success_detail["vendor_name"] = doc_data.get("vendor_name", "Unknown Vendor")
                            # Track created entity for attachment upload
                            created_entities[doc_number] = qb_entity_id
                            
                            # OPTIMIZATION: Collect attachment info for parallel upload later
                            # For journal entries, the attachment might be listed in any line item
                            attachment_filename = self.get_attachment_filename_from_data(doc_data["header"])
                            if not attachment_filename:
                                for line in doc_data.get("line_items", []):
                                    attachment_filename = self.get_attachment_filename_from_data(line)
                                    if attachment_filename:
                                        break
                                        
                            if attachment_filename:
                                results["attachments"]["total"] += 1
                                success_detail["attachment_filename"] = attachment_filename
                                attachment_path = self.find_attachment_file(attachment_filename)
                                if attachment_path:
                                    success_detail["attachment_found"] = True
                                    success_detail["attachment_pending"] = True  # Mark as pending
                                    # Queue for parallel upload after all entities are created
                                    pending_attachments.append({
                                        "doc_number": doc_number,
                                        "file_path": str(attachment_path),
                                        "file_name": attachment_filename,
                                        "entity_type": entity_type,
                                        "entity_id": qb_entity_id
                                    })
                                    self.logger.info(f"Queued attachment '{attachment_filename}' for parallel upload to {entity_type} ID: {qb_entity_id}")
                                else:
                                    results["attachments"]["not_found"] += 1
                                    success_detail["attachment_found"] = False
                                    self.logger.warning(f"Attachment file not found in uploaded_files: {attachment_filename}")
                            
                            results["success_details"].append(success_detail)
                            
                            # Persist sync history
                            self._persist_history(
                                session=session,
                                user_id=user_id,
                                entity_type=entity_type,
                                entity_id=qb_entity_id,
                                status="success",
                                response_data=qb_response
                            )
                            
                            # Log success
                            self.logger.log_audit(
                                session=session,
                                action=f"QB_{entity_type.upper()}_CREATED",
                                entity_type=entity_type,
                                user_id=user_id,
                                entity_id=qb_entity_id,
                                description=f"Document: {doc_number}, Lines: {len(doc_data['line_items'])}"
                            )
                        else:
                            raise ValueError("QuickBooks response indicates failure")
                        
                    except Exception as record_error:
                        results["failed"] += 1
                        error_detail = {
                            "doc_number": doc_number,
                            "error": str(record_error),
                            "line_items": len(doc_data.get("line_items", []))
                        }
                        results["errors"].append(error_detail)
                        
                        # Log detailed error information
                        self.logger.error(f"Failed to submit document {doc_number}: {str(record_error)}")
                        self.logger.error(f"Error type: {type(record_error).__name__}")
                        if hasattr(record_error, '__traceback__'):
                            import traceback
                            self.logger.error(f"Traceback: {traceback.format_exc()}")
                        
                        # Persist failed sync history
                        self._persist_history(
                            session=session,
                            user_id=user_id,
                            entity_type=entity_type,
                            entity_id=None,
                            status="failed",
                            error_message=str(record_error)
                        )
                        
                        # Log error
                        self.logger.log_error(
                            session=session,
                            error_code="QB_SUBMISSION_ERROR",
                            error_message=str(record_error),
                            user_id=user_id,
                            error_type="QB_SUBMISSION_ERROR",
                            context_data={"doc_number": doc_number, "entity_type": entity_type}
                        )
            
            # =============================================================================
            # PENDING PAYMENTS: Return payment data for manual invoice matching
            # =============================================================================
            # Instead of auto-matching or creating deposits, we return the unapplied
            # payments so the frontend can show a mapping popup where users manually
            # match payments to open invoices. When mapped, each Payment is updated
            # via the QuickBooks API to link to the selected invoices.
            # =============================================================================
            if entity_type == "SalesReceipt" and pending_payments_for_matching:
                self.logger.info(f"[PENDING PAYMENTS] {len(pending_payments_for_matching)} payment(s) awaiting manual invoice matching")
                self.logger.info(f"[PENDING PAYMENTS] Payments are unapplied. User must map to invoices via popup.")
                
                results["pending_payments"] = pending_payments_for_matching
                
                for pmt in pending_payments_for_matching:
                    self.logger.info(
                        f"[PENDING PAYMENT] Payment QB ID: {pmt.get('payment_qb_id')}, "
                        f"SyncToken: {pmt.get('sync_token')}, "
                        f"Doc#: {pmt.get('doc_number')}, "
                        f"Amount: {pmt.get('total_amount')}, "
                        f"Customer: {pmt.get('customer_name')} (ID: {pmt.get('customer_id')}), "
                        f"Target Bank: {pmt.get('deposit_to_account')}"
                    )
            
            # =============================================================================
            # PENDING BILL PAYMENTS: Return bill payment data for bill mapping
            # =============================================================================
            if entity_type == "BillPayment" and pending_bill_payments_for_matching:
                self.logger.info(f"[PENDING BILL PAYMENTS] {len(pending_bill_payments_for_matching)} bill payment(s) awaiting bill mapping")
                self.logger.info(f"[PENDING BILL PAYMENTS] User must map to vendor open bills via popup.")
                
                results["pending_bill_payments"] = pending_bill_payments_for_matching
                
                for bp in pending_bill_payments_for_matching:
                    self.logger.info(
                        f"[PENDING BILL PAYMENT] Doc#: {bp.get('doc_number')}, "
                        f"Vendor: {bp.get('vendor_name')} (ID: {bp.get('vendor_id')}), "
                        f"Amount: {bp.get('total_amount')}, "
                        f"Bank: {bp.get('bank_account')}"
                    )
            
            # =============================================================================
            # PARALLEL ATTACHMENT UPLOAD
            # =============================================================================
            # Upload all collected attachments in parallel using multiple concurrent workers.
            # This is done AFTER all entities are created to ensure:
            # 1. The entity (invoice/bill) exists before uploading its attachment
            # 2. We can process all attachments efficiently in parallel
            # =============================================================================
            if pending_attachments:
                self.logger.info(f"")
                self.logger.info(f"{'='*70}")
                self.logger.info(f"PARALLEL ATTACHMENT UPLOAD: {len(pending_attachments)} files")
                self.logger.info(f"{'='*70}")
                
                # Upload attachments in parallel
                attachment_results = await qb_service.upload_attachments_parallel(
                    attachments=pending_attachments,
                    created_entities=created_entities,
                    max_workers=5  # Number of parallel upload threads
                )
                
                # Update results with attachment upload outcomes
                results["attachments"]["uploaded"] = attachment_results.get("uploaded", 0)
                results["attachments"]["failed"] = attachment_results.get("failed", 0)
                
                # Update success_details with attachment info
                for detail in attachment_results.get("details", []):
                    doc_number = detail.get("doc_number")
                    # Find the corresponding success_detail and update it
                    for success_detail in results["success_details"]:
                        if success_detail.get("doc_number") == doc_number:
                            if detail.get("status") == "uploaded":
                                success_detail["attachment_uploaded"] = True
                                success_detail["attachment_id"] = detail.get("attachment_id")
                                success_detail.pop("attachment_pending", None)
                            elif detail.get("status") == "failed":
                                success_detail["attachment_uploaded"] = False
                                success_detail["attachment_error"] = detail.get("error")
                                success_detail.pop("attachment_pending", None)
                            elif detail.get("status") == "skipped":
                                success_detail["attachment_uploaded"] = False
                                success_detail["attachment_skipped"] = True
                                success_detail["attachment_error"] = detail.get("reason")
                                success_detail.pop("attachment_pending", None)
                            break
                
                self.logger.info(f"")
                self.logger.info(f"ATTACHMENT UPLOAD SUMMARY:")
                self.logger.info(f"  - Total: {results['attachments']['total']}")
                self.logger.info(f"  - Uploaded: {results['attachments']['uploaded']}")
                self.logger.info(f"  - Failed: {results['attachments']['failed']}")
                self.logger.info(f"  - Not Found: {results['attachments']['not_found']}")
                self.logger.info(f"{'='*70}")
            
            # Update batch submission record
            if batch_id and batch_record:
                batch_record.status = "completed" if results["failed"] == 0 else "partial"
                batch_record.total_records = results["total"]
                batch_record.successful_records = results["successful"]
                batch_record.failed_records = results["failed"]
                batch_record.completed_at = datetime.now(timezone.utc)
                session.commit()
            
            # Create notification for user
            self._create_notification(
                session=session,
                user_id=user_id,
                results=results,
                entity_type=entity_type
            )
            
            return results
            
        except Exception as e:
            self.logger.error(f"Submission failed with exception: {type(e).__name__}: {str(e)}")
            import traceback
            self.logger.error(f"Full traceback: {traceback.format_exc()}")
            self.logger.log_exception(
                session=session,
                exception=e,
                user_id=user_id,
                context_data={"entity_type": entity_type, "total_records": len(extracted_data)}
            )
            raise
        # Session is managed by FastAPI dependency - don't close here
    
    def _group_by_document_number(self, extracted_data: List[Dict[str, Any]], entity_type: str) -> Dict[str, Dict[str, Any]]:
        """
        Group rows by invoice/bill/receipt number to combine line items.
        
        If multiple rows have the same document number, they will be combined
        as line items of a single document. Rows with unique numbers become
        separate documents.
        
        Args:
            extracted_data: List of extracted rows
            entity_type: 'Invoice', 'Bill', or 'SalesReceipt'
            
        Returns:
            Dictionary with document number as key and grouped data as value
        """
        grouped = {}

        # Journal entries often come without an explicit document number.
        # When that happens we group by (date, narration/memo) and assign a stable JE_####.
        journal_group_key_to_doc: Dict[tuple, str] = {}
        journal_group_counter = 0
        
        for idx, row in enumerate(extracted_data):
            # Get document number - try multiple field name variations
            if entity_type == "Invoice":
                doc_number = (
                    row.get("InvoiceNo") or 
                    row.get("Invoice No") or 
                    row.get("Invoice Number") or
                    row.get("invoice_no") or
                    row.get("invoice_number") or
                    f"AUTO_{idx+1:04d}"
                )
                customer_name = (
                    row.get("customer_name") or
                    row.get("Customer") or 
                    row.get("Customer Name") or
                    row.get("CustomerName") or
                    row.get("Account") or
                    row.get("Account it refers to")
                )
            elif entity_type == "Bill":
                doc_number = (
                    row.get("BillNo") or 
                    row.get("Bill No") or 
                    row.get("Bill Number") or 
                    row.get("Bill_no") or
                    row.get("bill_no") or
                    row.get("InvoiceNo") or
                    row.get("invoice_no") or
                    f"AUTO_{idx+1:04d}"
                )
                customer_name = (
                    row.get("vendor_name") or
                    row.get("Vendor") or 
                    row.get("Vendor Name") or
                    row.get("VendorName") or
                    row.get("Supplier") or
                    row.get("supplier") or
                    row.get("Supplier Name") or
                    row.get("SupplierName")
                )
            elif entity_type == "SalesReceipt":
                # Receipt field contains the receipt number/doc number
                doc_number = (
                    row.get("Receipt") or 
                    row.get("ReceiptNo") or 
                    row.get("Receipt No") or
                    row.get("DocNumber") or
                    row.get("receipt") or
                    row.get("receipt_no") or
                    f"AUTO_{idx+1:04d}"
                )
                customer_name = (
                    row.get("customer_name") or
                    row.get("Customer") or 
                    row.get("Customer Name") or
                    row.get("CustomerName") or
                    row.get("Account") or
                    row.get("Account it refers to")
                )
            elif entity_type == "BillPayment":
                # Bill Payment - prefer explicit Reference Number columns for grouping.
                # Avoid using Description/Reference generic text as document key.
                # Account field is used for payment account mapping/validation.
                doc_number = self._get_value_by_aliases(
                    row,
                    [
                        "Reference Number", "Reference number", "reference number",
                        "Reference No", "ReferenceNo", "Reference no",
                        "reference_number", "reference_no",
                        "Ref Number", "Ref No", "RefNo",
                        "ref_number", "ref_no",
                        "PaymentRef", "payment_ref",
                        "DocNumber"
                    ]
                ) or f"BILLPAY_{idx+1:04d}"
                # Vendor name comes from vendor-specific fields
                customer_name = (
                    row.get("Vendor") or 
                    row.get("Vendor Name") or
                    row.get("vendor_name") or
                    row.get("VendorName")
                )
            elif entity_type == "JournalEntry":
                explicit_doc_number = self._get_value_by_aliases(
                    row,
                    [
                        "Journal Number", "journal number", "JournalNumber", "journal_number",
                        "Journal No", "JournalNo", "journal no", "journal_no",
                        "Journal Entry No", "JournalEntryNo", "journal entry no", "journal_entry_no",
                        "Entry No", "EntryNo", "entry no", "entry_no",
                        "DocNumber",
                        "Reference", "reference"
                    ]
                )

                if explicit_doc_number:
                    doc_number = explicit_doc_number
                else:
                    # Best-effort grouping key: date + narration/memo/description
                    raw_date = (
                        row.get("invoice_date") or
                        row.get("InvoiceDate") or
                        row.get("Invoice Date") or
                        row.get("DATE") or
                        row.get("Date") or
                        row.get("TxnDate") or
                        row.get("date") or
                        ""
                    )
                    raw_date_str = str(raw_date).strip() if raw_date else ""
                    # Normalize ISO datetime (YYYY-MM-DDTHH:MM:SS)
                    if "T" in raw_date_str:
                        raw_date_str = raw_date_str.split("T")[0]

                    narration = (
                        row.get("Narration") or
                        row.get("narration") or
                        row.get("Memo") or
                        row.get("memo") or
                        row.get("Description") or
                        row.get("description") or
                        ""
                    )
                    narration_str = str(narration).strip() if narration else ""

                    group_key = (raw_date_str, narration_str)
                    if group_key not in journal_group_key_to_doc:
                        journal_group_counter += 1
                        journal_group_key_to_doc[group_key] = f"JE_{journal_group_counter:04d}"

                    doc_number = journal_group_key_to_doc[group_key]

                customer_name = None
            else:
                doc_number = f"AUTO_{idx+1:04d}"
                customer_name = None
            
            # Clean up document number (strip whitespace)
            doc_number = str(doc_number).strip() if doc_number else f"AUTO_{idx+1:04d}"
            
            # Initialize group if first occurrence
            if doc_number not in grouped:
                self.logger.info(f"Creating new group for document: {doc_number}, customer/vendor: {customer_name}")
                grouped[doc_number] = {
                    "header": row,  # Store first row as header
                    "line_items": [],
                    "customer_name" if entity_type in ["Invoice", "SalesReceipt"] else "vendor_name": customer_name
                }
            else:
                self.logger.info(f"Adding line item to existing document: {doc_number}")
            
            # Add row as line item
            grouped[doc_number]["line_items"].append(row)
        
        return grouped

    def _get_value_by_aliases(self, row: Dict[str, Any], aliases: List[str]) -> Any:
        """Fetch a value from a row using flexible alias matching (case/space/underscore tolerant)."""
        if not isinstance(row, dict) or not aliases:
            return None

        for alias in aliases:
            value = row.get(alias)
            if value not in (None, ""):
                return value

        def _norm_key(value: Any) -> str:
            return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())

        normalized_aliases = {_norm_key(alias) for alias in aliases if str(alias or "").strip()}
        if not normalized_aliases:
            return None

        for key, value in row.items():
            if value in (None, ""):
                continue
            if _norm_key(key) in normalized_aliases:
                return value

        return None

    def _extract_bill_reference_candidates(
        self,
        header_row: Dict[str, Any],
        line_items: List[Dict[str, Any]]
    ) -> List[str]:
        """Extract potential bill/invoice doc references from bill payment data."""
        candidate_sources: List[str] = []

        header_fields = [
            "Description", "description",
            "PaymentRef", "payment_ref", "Payment Reference", "payment reference",
            "Reference", "reference",
            "DocNumber", "doc_number"
        ]

        for field in header_fields:
            value = header_row.get(field)
            if value:
                candidate_sources.append(str(value))

        for line in line_items or []:
            for field in ["Description", "description", "PaymentRef", "Reference", "DocNumber"]:
                value = line.get(field)
                if value:
                    candidate_sources.append(str(value))

        references: List[str] = []
        seen = set()

        def _add_reference(raw_ref: str) -> None:
            normalized = re.sub(r"\s+", "", str(raw_ref)).strip().upper()
            if not normalized:
                return
            if normalized in seen:
                return
            seen.add(normalized)
            references.append(normalized)

        for raw_text in candidate_sources:
            text = str(raw_text).strip()
            if not text:
                continue

            # Labeled patterns: Bill No, Invoice #, Inv Ref, etc.
            labeled_matches = re.findall(
                r"(?:bill|invoice|inv)\s*(?:number|num|no|#|ref)?\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9_\-/]{1,40})",
                text,
                flags=re.IGNORECASE
            )
            for match in labeled_matches:
                _add_reference(match)

            # Direct value that looks like a doc number
            compact = re.sub(r"\s+", "", text)
            if len(compact) <= 45 and re.search(r"\d", compact) and re.match(r"^[A-Za-z0-9_\-/]+$", compact):
                _add_reference(compact)

        return references

    def _match_open_bills_by_references(
        self,
        open_bills: List[Dict[str, Any]],
        reference_candidates: List[str]
    ) -> List[Dict[str, Any]]:
        """Match vendor open bills against extracted reference candidates."""
        if not open_bills or not reference_candidates:
            return []

        matched_bills: List[Dict[str, Any]] = []
        seen_bill_ids = set()

        def _normalize_doc(doc_number: Any) -> str:
            return re.sub(r"\s+", "", str(doc_number or "")).upper()

        for reference in reference_candidates:
            ref_norm = _normalize_doc(reference)
            if not ref_norm:
                continue

            for bill in open_bills:
                bill_id = str(bill.get("Id") or "")
                bill_doc_norm = _normalize_doc(bill.get("DocNumber"))

                if not bill_doc_norm:
                    continue

                is_match = bill_doc_norm == ref_norm
                if not is_match:
                    is_match = (
                        len(ref_norm) >= 4 and
                        len(bill_doc_norm) >= 4 and
                        (ref_norm.endswith(bill_doc_norm) or bill_doc_norm.endswith(ref_norm))
                    )

                if is_match and bill_id not in seen_bill_ids:
                    matched_bills.append(bill)
                    seen_bill_ids.add(bill_id)

        return matched_bills
    
    def _build_invoice_payload(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """
        Build QuickBooks Invoice payload from extracted data.
        
        Implements: LLR-020
        """
        line_items = []
        
        # Build line items
        for item in record.get("line_items", []):
            line_items.append({
                "DetailType": "SalesItemLineDetail",
                "Amount": float(item.get("amount", 0)),
                "SalesItemLineDetail": {
                    "Qty": float(item.get("quantity", 1)),
                    "UnitPrice": float(item.get("unit_price", 0)),
                    "ItemRef": {
                        "value": item.get("item_id", "1"),  # Default item
                        "name": item.get("description", "Service")
                    }
                },
                "Description": item.get("description", "")
            })
        
        # Build invoice payload
        payload = {
            "DocNumber": record.get("invoice_number", ""),
            "TxnDate": record.get("invoice_date", datetime.now().strftime("%Y-%m-%d")),
            "DueDate": record.get("due_date", ""),
            "CustomerRef": {
                "value": record.get("customer_id", "1"),
                "name": record.get("customer_name", "Unknown Customer")
            },
            "Line": line_items,
            "TotalAmt": float(record.get("total_amount", 0)),
            "Balance": float(record.get("total_amount", 0))
        }
        
        # Add optional fields
        if record.get("currency_code"):
            payload["CurrencyRef"] = {"value": record["currency_code"]}
        
        if record.get("memo"):
            payload["CustomerMemo"] = {"value": record["memo"]}
        
        return payload
    
    def _build_bill_payload(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """
        Build QuickBooks Bill payload from extracted data.
        
        Implements: LLR-020
        """
        line_items = []
        
        for item in record.get("line_items", []):
            line_items.append({
                "DetailType": "AccountBasedExpenseLineDetail",
                "Amount": float(item.get("amount", 0)),
                "AccountBasedExpenseLineDetail": {
                    "AccountRef": {
                        "value": item.get("account_id", "1")
                    }
                },
                "Description": item.get("description", "")
            })
        
        payload = {
            "DocNumber": record.get("bill_number", ""),
            "TxnDate": record.get("bill_date", datetime.now().strftime("%Y-%m-%d")),
            "DueDate": record.get("due_date", ""),
            "VendorRef": {
                "value": record.get("vendor_id", "1"),
                "name": record.get("vendor_name", "Unknown Vendor")
            },
            "Line": line_items,
            "TotalAmt": float(record.get("total_amount", 0)),
            "Balance": float(record.get("total_amount", 0))
        }
        
        return payload
    
    def _build_credit_note_payload(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """
        Build QuickBooks Credit Memo payload from extracted data.
        
        Implements: LLR-020
        """
        line_items = []
        
        for item in record.get("line_items", []):
            line_items.append({
                "DetailType": "SalesItemLineDetail",
                "Amount": float(item.get("amount", 0)),
                "SalesItemLineDetail": {
                    "Qty": float(item.get("quantity", 1)),
                    "UnitPrice": float(item.get("unit_price", 0)),
                    "ItemRef": {
                        "value": item.get("item_id", "1")
                    }
                },
                "Description": item.get("description", "")
            })
        
        payload = {
            "DocNumber": record.get("credit_note_number", ""),
            "TxnDate": record.get("date", datetime.now().strftime("%Y-%m-%d")),
            "CustomerRef": {
                "value": record.get("customer_id", "1"),
                "name": record.get("customer_name", "Unknown Customer")
            },
            "Line": line_items,
            "TotalAmt": float(record.get("total_amount", 0))
        }
        
        return payload
    
    async def _submit_to_quickbooks(
        self,
        realm_id: str,
        access_token: str,
        entity_type: str,
        payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Submit entity to QuickBooks API.
        
        Implements: FR-021, LLR-019
        """
        url = f"{self.qb_api_base_url}/{realm_id}/{entity_type.lower()}"
        
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json"
        }
        
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                url,
                json=payload,
                headers=headers
            )
            
            if response.status_code == 200:
                return response.json()
            elif response.status_code == 401:
                raise ValueError("Access token expired or invalid")
            else:
                error_detail = response.json() if response.text else {}
                raise ValueError(
                    f"QuickBooks API error: {response.status_code} - {error_detail}"
                )
    
    def _persist_history(
        self,
        session,
        user_id: int,
        entity_type: str,
        entity_id: Optional[str],
        status: str,
        response_data: Optional[Dict] = None,
        error_message: Optional[str] = None
    ):
        """
        Persist QuickBooks sync history to database.
        
        Implements: FR-024, LLR-021
        """
        history = QBSyncHistory(
            user_id=user_id,
            entity_type=entity_type,
            qb_entity_id=entity_id or "N/A",
            sync_action="CREATE",
            sync_status=status.upper(),
            error_message=error_message,
            response_payload=json.dumps(response_data) if response_data else None,
            synced_at=datetime.now(timezone.utc)
        )
        session.add(history)
        session.commit()
    
    def _create_notification(
        self,
        session,
        user_id: int,
        results: Dict[str, Any],
        entity_type: str
    ):
        """
        Create user notification about submission results.
        
        Implements: FR-026, LLR-023
        """
        if results["failed"] == 0:
            notification_type = "success"
            title = f"{entity_type} Submission Successful"
            message = (
                f"Successfully submitted {results['successful']} {entity_type}(s) "
                f"to QuickBooks"
            )
        elif results["successful"] == 0:
            notification_type = "error"
            title = f"{entity_type} Submission Failed"
            message = (
                f"Failed to submit {results['failed']} {entity_type}(s) to QuickBooks"
            )
        else:
            notification_type = "warning"
            title = f"{entity_type} Submission Partial Success"
            message = (
                f"Partial success: {results['successful']} succeeded, "
                f"{results['failed']} failed for {entity_type}(s)"
            )
        
        notification = Notification(
            user_id=user_id,
            type=notification_type,
            title=title,
            message=message,
            category="submission",
            reference_type=entity_type,
            data=json.dumps(results)
        )
        session.add(notification)
        session.commit()

    # =============================================================================
    # BATCH INVOICE SUBMISSION
    # =============================================================================
    
    async def _submit_invoices_batch(
        self,
        qb_service: QuickBooksService,
        grouped_records: Dict[str, Dict[str, Any]],
        results: Dict[str, Any],
        pending_attachments: List[Dict[str, Any]],
        created_entities: Dict[str, str],
        user_id: int,
        session: Any
    ) -> None:
        """
        Submit invoices using QuickBooks Batch API for improved performance.
        
        This method:
        1. Validates all invoices (customer exists, no duplicates) using BATCH lookups
        2. Builds payloads for valid invoices
        3. Submits in batches (max 30 per batch per QB limits)
        4. Processes results and queues attachments for parallel upload
        
        OPTIMIZATION: Validation uses batch API calls instead of individual lookups:
        - find_invoices_by_doc_numbers_batch: Single query for all duplicate checks
        - find_customers_batch: Single query for all customer lookups
        This reduces validation from O(2N) API calls to O(2) API calls.
        
        Args:
            qb_service: QuickBooks service instance
            grouped_records: Grouped invoice records by doc_number
            results: Results dict to update
            pending_attachments: List to collect attachment info
            created_entities: Dict to track doc_number -> qb_entity_id
            user_id: User ID for history tracking
            session: Database session
        """
        self.logger.info(f"")
        self.logger.info(f"{'='*70}")
        self.logger.info(f"BATCH INVOICE SUBMISSION: {len(grouped_records)} invoices")
        self.logger.info(f"{'='*70}")
        
        # =============================================================================
        # OPTIMIZED PHASE 1: Batch Validation & Pre-fetching
        # =============================================================================
        # Instead of validating each invoice individually (O(2N + 2L) API calls),
        # we perform batch lookups (O(6) API calls total):
        # 1. Batch check for duplicate invoices (single query)
        # 2. Batch check for customer existence (single query)
        # 3. Batch fetch all items used in line items (single query)
        # 4. Batch fetch all tax codes used in line items (single query)
        # 5. Batch fetch all terms used in invoice headers (single query)
        # 6. Batch fetch all sales locations/departments used in headers (single query)
        # All 6 queries run in PARALLEL using asyncio.gather()
        # =============================================================================
        
        self.logger.info("Phase 1: Batch Validation & Pre-fetching (optimized)")
        
        # Step 1.1: Collect all data needed for batch lookups
        all_doc_numbers: List[str] = []
        all_customer_names: List[str] = []
        all_item_names: List[str] = []
        all_tax_names: List[str] = []
        all_term_names: List[str] = []
        all_location_names: List[str] = []
        records_with_customer: Dict[str, Dict[str, Any]] = {}  # doc_number -> {doc_data, customer_name}
        
        for doc_number, doc_data in grouped_records.items():
            customer_name = doc_data.get("customer_name") or ""
            
            # Local validation: Customer name required
            if not customer_name:
                self.logger.warning(f"Missing customer name for invoice: {doc_number}")
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Customer name is required for Invoice '{doc_number}'. Please create a customer.",
                    "line_items": len(doc_data["line_items"]),
                    "missing_customer": True
                })
                results["failed"] += 1
                continue
            
            # Store for batch validation
            all_doc_numbers.append(doc_number)
            all_customer_names.append(customer_name)
            records_with_customer[doc_number] = {
                "doc_data": doc_data,
                "customer_name": customer_name
            }

            header_row = doc_data.get("header", {})
            term_name = (
                header_row.get("Terms")
                or header_row.get("Term")
                or header_row.get("terms")
                or header_row.get("Payment Terms")
                or header_row.get("PaymentTerms")
                or header_row.get("payment_terms")
                or ""
            )
            if term_name:
                all_term_names.append(str(term_name).strip())

            location_name = (
                header_row.get("Location")
                or header_row.get("location")
                or header_row.get("Sale Location")
                or header_row.get("SaleLocation")
                or header_row.get("sale_location")
                or header_row.get("Sales Location")
                or header_row.get("SalesLocation")
                or header_row.get("sales_location")
                or header_row.get("Invoice Location")
                or header_row.get("InvoiceLocation")
                or header_row.get("invoice_location")
                or header_row.get("Department")
                or header_row.get("department")
                or ""
            )
            if location_name:
                all_location_names.append(str(location_name).strip())
            
            # Collect item names and tax codes from all line items
            for line_item in doc_data.get("line_items", []):
                item_name = (
                    line_item.get("Item(Product/Service)") or 
                    line_item.get("Item") or 
                    line_item.get("Product/Service") or 
                    ""
                )
                if isinstance(item_name, str):
                    item_name = item_name.strip()
                if item_name and item_name.lower() != "services":
                    all_item_names.append(item_name)
                
                tax_name = (
                    line_item.get("TaxName") or
                    line_item.get("Tax Name") or
                    line_item.get("tax_name") or
                    line_item.get("tax name") or
                    ""
                )
                if tax_name:
                    all_tax_names.append(tax_name)
        
        if not records_with_customer:
            self.logger.info("No valid invoices after local validation (missing customer names)")
            return
        
        self.logger.info(f"Local validation passed: {len(records_with_customer)} invoices ready for batch API validation")
        self.logger.info(
            f"Collected: {len(set(all_item_names))} unique items, "
            f"{len(set(all_tax_names))} unique tax codes, "
            f"{len(set(all_term_names))} unique terms, "
            f"{len(set(all_location_names))} unique sales locations"
        )
        
        # Step 1.2: Batch API lookups (ALL run in parallel)
        self.logger.info("Running batch lookups in parallel (duplicates, customers, items, accounts, tax codes, terms, locations)...")
        
        existing_invoices, customer_refs, items_cache, accounts_cache, tax_codes_cache, terms_cache, departments_cache, home_currency = await asyncio.gather(
            qb_service.find_invoices_by_doc_numbers_batch(all_doc_numbers),
            qb_service.find_customers_batch(all_customer_names),
            qb_service.find_items_batch(all_item_names),
            qb_service.find_accounts_batch(all_item_names),
            qb_service.find_tax_codes_batch(all_tax_names),
            qb_service.find_terms_batch(all_term_names),
            qb_service.find_departments_batch(all_location_names),
            qb_service.get_home_currency()
        )
        
        self.logger.info(f"Batch validation complete:")
        self.logger.info(f"  - Duplicates found: {len(existing_invoices)}")
        self.logger.info(f"  - Customers found: {len(customer_refs)}")
        self.logger.info(f"  - Items cached: {len(items_cache)}")
        self.logger.info(f"  - Tax codes cached: {len(tax_codes_cache)}")
        self.logger.info(f"  - Terms cached: {len(terms_cache)}")
        self.logger.info(f"  - Sales locations cached: {len(departments_cache)}")
        
        # Step 1.3: Process validation results and build payloads
        validated_invoices: List[Dict[str, Any]] = []
        invoice_metadata: Dict[str, Dict[str, Any]] = {}  # Maps batch_id to metadata
        batch_idx = 0
        
        for doc_number, record_info in records_with_customer.items():
            doc_data = record_info["doc_data"]
            customer_name = record_info["customer_name"]
            
            try:
                # Check 1: Duplicate invoice
                if doc_number in existing_invoices:
                    self.logger.warning(f"Duplicate invoice detected: DocNumber={doc_number}")
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Duplicate entry: Invoice with DocNumber '{doc_number}' already exists in QuickBooks",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue
                
                # Check 2: Customer exists
                customer_ref = customer_refs.get(customer_name)
                if not customer_ref:
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Customer '{customer_name}' not found in QuickBooks",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue
                
                # Build invoice payload using CACHED method (no API calls)
                invoice_warnings = []
                payload = qb_service.format_invoice_data_with_lines_cached(
                    doc_data["header"],
                    doc_data["line_items"],
                    customer_ref,
                    items_cache,
                    tax_codes_cache,
                    terms_cache,
                    departments_cache,
                    home_currency,
                    accounts_cache,
                    invoice_warnings
                )
                
                # Store payload with batch tracking ID
                batch_id_str = str(batch_idx)
                validated_invoices.append(payload)
                
                # Store metadata for result processing
                invoice_metadata[batch_id_str] = {
                    "doc_number": doc_number,
                    "doc_data": doc_data,
                    "customer_name": customer_name,
                    "payload_index": batch_idx,
                    "warnings": invoice_warnings
                }
                
                batch_idx += 1
                
            except Exception as e:
                self.logger.error(f"Error preparing invoice {doc_number}: {str(e)}")
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Preparation error: {str(e)}",
                    "line_items": len(doc_data.get("line_items", []))
                })
                results["failed"] += 1
        
        if not validated_invoices:
            self.logger.info("No valid invoices to submit after validation")
            return
        
        self.logger.info(f"Validated {len(validated_invoices)} invoices for batch submission")
        
        # =============================================================================
        # Phase 2: Submit using Batch API
        # =============================================================================
        self.logger.info(f"Submitting {len(validated_invoices)} invoices via Batch API...")
        
        batch_results = await qb_service.batch_create(
            entity_type="Invoice",
            payloads=validated_invoices
        )
        
        self.logger.info(f"Batch API Results: {batch_results['successful']} succeeded, {batch_results['failed']} failed")
        
        # Phase 3: Process batch results
        for item_result in batch_results.get("items", []):
            batch_id_str = item_result.get("batch_id", "")
            metadata = invoice_metadata.get(batch_id_str, {})
            doc_number = metadata.get("doc_number", f"Unknown-{batch_id_str}")
            doc_data = metadata.get("doc_data", {})
            customer_name = metadata.get("customer_name", "Unknown")
            
            if item_result.get("success"):
                qb_entity_id = item_result.get("qb_id")
                
                results["successful"] += 1
                results["qb_ids"].append(qb_entity_id)
                
                # Track created entity for attachment upload
                created_entities[doc_number] = qb_entity_id
                
                # Build success detail
                success_detail = {
                    "doc_number": doc_number,
                    "qb_id": qb_entity_id,
                    "qb_doc_number": item_result.get("doc_number"),
                    "entity_type": "Invoice",
                    "line_items_count": len(doc_data.get("line_items", [])),
                    "customer_name": customer_name,
                    "batch_submitted": True
                }
                
                warnings = metadata.get("warnings", [])
                if warnings:
                    success_detail["message"] = f"Created successfully, but with warnings: {'; '.join(warnings)}"
                
                # Check for attachment and queue for parallel upload
                attachment_filename = self.get_attachment_filename_from_data(doc_data.get("header", {}))
                if not attachment_filename:
                    for line in doc_data.get("line_items", []):
                        attachment_filename = self.get_attachment_filename_from_data(line)
                        if attachment_filename:
                            break
                            
                if attachment_filename:
                    results["attachments"]["total"] += 1
                    success_detail["attachment_filename"] = attachment_filename
                    attachment_path = self.find_attachment_file(attachment_filename)
                    if attachment_path:
                        success_detail["attachment_found"] = True
                        success_detail["attachment_pending"] = True
                        pending_attachments.append({
                            "doc_number": doc_number,
                            "file_path": str(attachment_path),
                            "file_name": attachment_filename,
                            "entity_type": "Invoice",
                            "entity_id": qb_entity_id
                        })
                        self.logger.info(f"Queued attachment '{attachment_filename}' for Invoice ID: {qb_entity_id}")
                    else:
                        results["attachments"]["not_found"] += 1
                        success_detail["attachment_found"] = False
                        self.logger.warning(f"Attachment file not found: {attachment_filename}")
                
                results["success_details"].append(success_detail)
                
                # Persist sync history
                self._persist_history(
                    session=session,
                    user_id=user_id,
                    entity_type="Invoice",
                    entity_id=qb_entity_id,
                    status="success",
                    response_data=item_result
                )
                
                # Log success
                self.logger.log_audit(
                    session=session,
                    action="QB_INVOICE_CREATED",
                    entity_type="Invoice",
                    user_id=user_id,
                    entity_id=qb_entity_id,
                    description=f"Document: {doc_number}, Lines: {len(doc_data.get('line_items', []))}, Batch: True"
                )
                
                self.logger.info(f"✓ Invoice {doc_number} created (QB ID: {qb_entity_id})")
                
            else:
                # Handle failure
                error_msg = item_result.get("error", "Unknown batch error")
                
                results["failed"] += 1
                results["errors"].append({
                    "doc_number": doc_number,
                    "error": error_msg,
                    "line_items": len(doc_data.get("line_items", [])),
                    "batch_error": True
                })
                
                # Persist failed sync history
                self._persist_history(
                    session=session,
                    user_id=user_id,
                    entity_type="Invoice",
                    entity_id=None,
                    status="failed",
                    error_message=error_msg
                )
                
                self.logger.error(f"✗ Invoice {doc_number} failed: {error_msg}")
        
        self.logger.info(f"")
        self.logger.info(f"BATCH INVOICE SUBMISSION COMPLETE:")
        self.logger.info(f"  - Submitted: {len(validated_invoices)}")
        self.logger.info(f"  - Succeeded: {batch_results['successful']}")
        self.logger.info(f"  - Failed: {batch_results['failed']}")
        self.logger.info(f"{'='*70}")

    # =============================================================================
    # BATCH BILL SUBMISSION
    # =============================================================================
    
    async def _submit_bills_batch(
        self,
        qb_service: QuickBooksService,
        grouped_records: Dict[str, Dict[str, Any]],
        results: Dict[str, Any],
        pending_attachments: List[Dict[str, Any]],
        created_entities: Dict[str, str],
        user_id: int,
        session: Any
    ) -> None:
        """
        Submit bills using QuickBooks Batch API for improved performance.
        
        OPTIMIZATION: Uses batch lookups and cached payload building:
        - find_bills_by_doc_numbers_batch: Single query for all duplicate checks
        - find_vendors_batch: Single query for all vendor lookups
        - find_accounts_batch: Single query for all account lookups
        - find_items_batch: Single query for all item lookups
        - find_tax_codes_batch: Single query for all tax code lookups
        All queries run in PARALLEL using asyncio.gather()
        
        Args:
            qb_service: QuickBooks service instance
            grouped_records: Grouped bill records by doc_number
            results: Results dict to update
            pending_attachments: List to collect attachment info
            created_entities: Dict to track doc_number -> qb_entity_id
            user_id: User ID for history tracking
            session: Database session
        """
        self.logger.info(f"")
        self.logger.info(f"{'='*70}")
        self.logger.info(f"BATCH BILL SUBMISSION: {len(grouped_records)} bills")
        self.logger.info(f"{'='*70}")
        
        # =============================================================================
        # OPTIMIZED PHASE 1: Batch Validation & Pre-fetching
        # =============================================================================
        
        self.logger.info("Phase 1: Batch Validation & Pre-fetching (optimized)")
        
        # Step 1.1: Collect all data needed for batch lookups
        all_doc_numbers: List[str] = []
        all_vendor_names: List[str] = []
        all_account_names: List[str] = []
        all_item_names: List[str] = []
        all_tax_names: List[str] = []
        all_term_names: List[str] = []
        all_location_names: List[str] = []
        records_with_vendor: Dict[str, Dict[str, Any]] = {}
        
        for doc_number, doc_data in grouped_records.items():
            vendor_name = doc_data.get("vendor_name") or ""
            
            # Local validation: Vendor name required
            if not vendor_name:
                self.logger.warning(f"Missing vendor name for bill: {doc_number}")
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Vendor name is required for Bill '{doc_number}'. Please create a vendor.",
                    "line_items": len(doc_data["line_items"]),
                    "missing_vendor": True
                })
                results["failed"] += 1
                continue
            
            # Store for batch validation
            all_doc_numbers.append(doc_number)
            all_vendor_names.append(vendor_name)
            records_with_vendor[doc_number] = {
                "doc_data": doc_data,
                "vendor_name": vendor_name
            }

            header_row = doc_data.get("header", {})
            term_name = (
                header_row.get("Terms")
                or header_row.get("Term")
                or header_row.get("terms")
                or header_row.get("Payment Terms")
                or header_row.get("PaymentTerms")
                or header_row.get("payment_terms")
                or ""
            )
            if term_name:
                all_term_names.append(str(term_name).strip())

            location_name = (
                header_row.get("Location")
                or header_row.get("location")
                or header_row.get("Purchase Location")
                or header_row.get("PurchaseLocation")
                or header_row.get("purchase_location")
                or header_row.get("Sale Location")
                or header_row.get("SaleLocation")
                or header_row.get("sale_location")
                or header_row.get("Bill Location")
                or header_row.get("BillLocation")
                or header_row.get("bill_location")
                or header_row.get("Department")
                or header_row.get("department")
                or ""
            )
            if location_name:
                all_location_names.append(str(location_name).strip())
            
            # Collect accounts, items, and tax codes from all line items
            for line_item in doc_data.get("line_items", []):
                account_name = line_item.get("Account") or line_item.get("Expense Account") or line_item.get("ExpenseAccount") or ""
                if account_name:
                    all_account_names.append(account_name)
                
                item_name = line_item.get("Item(Product/Service)") or line_item.get("Item") or line_item.get("Product/Service") or ""
                if isinstance(item_name, str):
                    item_name = item_name.strip()
                if item_name and item_name.lower() != "services":
                    all_item_names.append(item_name)
                
                tax_name = (
                    line_item.get("TaxName") or
                    line_item.get("Tax Name") or
                    line_item.get("tax_name") or
                    line_item.get("tax name") or
                    ""
                )
                if tax_name:
                    all_tax_names.append(tax_name)
        
        if not records_with_vendor:
            self.logger.info("No valid bills after local validation (missing vendor names)")
            return
        
        self.logger.info(f"Local validation passed: {len(records_with_vendor)} bills ready for batch API validation")
        self.logger.info(
            f"Collected: {len(set(all_account_names))} accounts, "
            f"{len(set(all_item_names))} items, "
            f"{len(set(all_tax_names))} tax codes, "
            f"{len(set(all_term_names))} terms, "
            f"{len(set(all_location_names))} purchase locations"
        )
        
        # Step 1.2: Batch API lookups (ALL run in parallel)
        self.logger.info("Running batch lookups in parallel (duplicates, vendors, accounts, items, tax codes, terms, locations)...")
        
        existing_bills, vendor_refs, accounts_cache, items_cache, tax_codes_cache, terms_cache, departments_cache, home_currency = await asyncio.gather(
            qb_service.find_bills_by_doc_numbers_batch(all_doc_numbers),
            qb_service.find_vendors_batch(all_vendor_names),
            qb_service.find_accounts_batch(all_account_names),
            qb_service.find_items_batch(all_item_names),
            qb_service.find_tax_codes_batch(all_tax_names),
            qb_service.find_terms_batch(all_term_names),
            qb_service.find_departments_batch(all_location_names),
            qb_service.get_home_currency()
        )
        
        self.logger.info(f"Batch validation complete:")
        self.logger.info(f"  - Duplicates found: {len(existing_bills)}")
        self.logger.info(f"  - Vendors found: {len(vendor_refs)}")
        self.logger.info(f"  - Accounts cached: {len(accounts_cache)}")
        self.logger.info(f"  - Items cached: {len(items_cache)}")
        self.logger.info(f"  - Tax codes cached: {len(tax_codes_cache)}")
        self.logger.info(f"  - Terms cached: {len(terms_cache)}")
        self.logger.info(f"  - Departments cached: {len(departments_cache)}")
        
        # Step 1.3: Process validation results and build payloads
        validated_bills: List[Dict[str, Any]] = []
        bill_metadata: Dict[str, Dict[str, Any]] = {}
        batch_idx = 0
        
        for doc_number, record_info in records_with_vendor.items():
            doc_data = record_info["doc_data"]
            vendor_name = record_info["vendor_name"]
            
            try:
                # Check 1: Duplicate bill
                if doc_number in existing_bills:
                    self.logger.warning(f"Duplicate bill detected: DocNumber={doc_number}")
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Duplicate entry: Bill with DocNumber '{doc_number}' already exists in QuickBooks",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue
                
                # Check 2: Vendor exists
                vendor_ref = vendor_refs.get(vendor_name)
                if not vendor_ref:
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Vendor '{vendor_name}' not found in QuickBooks",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue
                
                # Build bill payload using CACHED method (no API calls)
                payload = qb_service.format_bill_data_with_lines_cached(
                    doc_data["header"],
                    doc_data["line_items"],
                    vendor_ref,
                    accounts_cache,
                    items_cache,
                    tax_codes_cache,
                    terms_cache,
                    departments_cache,
                    home_currency
                )
                
                # Store payload with batch tracking ID
                batch_id_str = str(batch_idx)
                validated_bills.append(payload)
                
                # Store metadata for result processing
                bill_metadata[batch_id_str] = {
                    "doc_number": doc_number,
                    "doc_data": doc_data,
                    "vendor_name": vendor_name,
                    "payload_index": batch_idx
                }
                
                batch_idx += 1
                
            except Exception as e:
                self.logger.error(f"Error preparing bill {doc_number}: {str(e)}")
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Preparation error: {str(e)}",
                    "line_items": len(doc_data.get("line_items", []))
                })
                results["failed"] += 1
        
        if not validated_bills:
            self.logger.info("No valid bills to submit after validation")
            return
        
        self.logger.info(f"Validated {len(validated_bills)} bills for batch submission")
        
        # =============================================================================
        # Phase 2: Submit using Batch API
        # =============================================================================
        self.logger.info(f"Submitting {len(validated_bills)} bills via Batch API...")
        
        batch_results = await qb_service.batch_create(
            entity_type="Bill",
            payloads=validated_bills
        )
        
        self.logger.info(f"Batch API Results: {batch_results['successful']} succeeded, {batch_results['failed']} failed")
        
        # Phase 3: Process batch results
        for item_result in batch_results.get("items", []):
            batch_id_str = item_result.get("batch_id", "")
            metadata = bill_metadata.get(batch_id_str, {})
            doc_number = metadata.get("doc_number", f"Unknown-{batch_id_str}")
            doc_data = metadata.get("doc_data", {})
            vendor_name = metadata.get("vendor_name", "Unknown")
            
            if item_result.get("success"):
                qb_entity_id = item_result.get("qb_id")
                
                results["successful"] += 1
                results["qb_ids"].append(qb_entity_id)
                
                # Track created entity for attachment upload
                created_entities[doc_number] = qb_entity_id
                
                # Build success detail
                success_detail = {
                    "doc_number": doc_number,
                    "qb_id": qb_entity_id,
                    "qb_doc_number": item_result.get("doc_number"),
                    "entity_type": "Bill",
                    "line_items_count": len(doc_data.get("line_items", [])),
                    "vendor_name": vendor_name,
                    "batch_submitted": True
                }
                
                # Check for attachment and queue for parallel upload
                attachment_filename = self.get_attachment_filename_from_data(doc_data.get("header", {}))
                if not attachment_filename:
                    for line in doc_data.get("line_items", []):
                        attachment_filename = self.get_attachment_filename_from_data(line)
                        if attachment_filename:
                            break
                            
                if attachment_filename:
                    results["attachments"]["total"] += 1
                    success_detail["attachment_filename"] = attachment_filename
                    attachment_path = self.find_attachment_file(attachment_filename)
                    if attachment_path:
                        success_detail["attachment_found"] = True
                        success_detail["attachment_pending"] = True
                        pending_attachments.append({
                            "doc_number": doc_number,
                            "file_path": str(attachment_path),
                            "file_name": attachment_filename,
                            "entity_type": "Bill",
                            "entity_id": qb_entity_id
                        })
                        self.logger.info(f"Queued attachment '{attachment_filename}' for Bill ID: {qb_entity_id}")
                    else:
                        results["attachments"]["not_found"] += 1
                        success_detail["attachment_found"] = False
                        self.logger.warning(f"Attachment file not found: {attachment_filename}")
                
                results["success_details"].append(success_detail)
                
                # Persist sync history
                self._persist_history(
                    session=session,
                    user_id=user_id,
                    entity_type="Bill",
                    entity_id=qb_entity_id,
                    status="success",
                    response_data=item_result
                )
                
                # Log success
                self.logger.log_audit(
                    session=session,
                    action="QB_BILL_CREATED",
                    entity_type="Bill",
                    user_id=user_id,
                    entity_id=qb_entity_id,
                    description=f"Document: {doc_number}, Lines: {len(doc_data.get('line_items', []))}, Batch: True"
                )
                
                self.logger.info(f"✓ Bill {doc_number} created (QB ID: {qb_entity_id})")
                
            else:
                # Handle failure
                error_msg = item_result.get("error", "Unknown batch error")
                
                results["failed"] += 1
                results["errors"].append({
                    "doc_number": doc_number,
                    "error": error_msg,
                    "line_items": len(doc_data.get("line_items", [])),
                    "batch_error": True
                })
                
                # Persist failed sync history
                self._persist_history(
                    session=session,
                    user_id=user_id,
                    entity_type="Bill",
                    entity_id=None,
                    status="failed",
                    error_message=error_msg
                )
                
                self.logger.error(f"✗ Bill {doc_number} failed: {error_msg}")
        
        self.logger.info(f"")
        self.logger.info(f"BATCH BILL SUBMISSION COMPLETE:")
        self.logger.info(f"  - Submitted: {len(validated_bills)}")
        self.logger.info(f"  - Succeeded: {batch_results['successful']}")
        self.logger.info(f"  - Failed: {batch_results['failed']}")
        self.logger.info(f"{'='*70}")

    # =============================================================================
    # BATCH RECEIVE PAYMENT SUBMISSION
    # =============================================================================

    async def _submit_receive_payments_batch(
        self,
        qb_service: QuickBooksService,
        grouped_records: Dict[str, Dict[str, Any]],
        results: Dict[str, Any],
        pending_payments_for_matching: List[Dict[str, Any]],
        seen_payment_refs_in_batch: Set[str],
        seen_deposit_refs_in_batch: Set[str],
        pending_attachments: List[Dict[str, Any]],
        created_entities: Dict[str, str],
        user_id: int,
        session: Any
    ) -> None:
        """
        Submit receive payments using batch API for improved performance.

        This method handles the full SalesReceipt entity_type flow:
        - Suspense deposits (no customer name)
        - CoA fallback deposits (customer name is a Chart of Accounts entry)
        - Normal Receive Payment creation (customer exists)

        OPTIMIZATION: Validation uses batch API calls instead of individual lookups:
        - find_customers_batch: Single query for all customer lookups
        - find_non_bank_accounts_batch: Single query for CoA fallback checks
        - verify_bank_accounts_batch: Single query for all bank account verifications
        - find_payments_by_ref_numbers_batch: Single query for all duplicate checks
        - find_deposits_by_doc_numbers_batch: Single query for deposit duplicate checks
        - find_payment_methods_batch: Single query for all payment method lookups
        Then Receive Payments are created via batch_create (max 30 per batch).

        Args:
            qb_service: QuickBooks service instance
            grouped_records: Grouped receipt records by doc_number
            results: Results dict to update
            pending_payments_for_matching: List to collect payment info for invoice matching popup
            seen_payment_refs_in_batch: Set tracking duplicate payment refs within this upload
            seen_deposit_refs_in_batch: Set tracking duplicate deposit refs within this upload
            pending_attachments: List to collect attachment info
            created_entities: Dict to track doc_number -> qb_entity_id
            user_id: User ID for history tracking
            session: Database session
        """
        self.logger.info(f"")
        self.logger.info(f"{'='*70}")
        self.logger.info(f"BATCH RECEIVE PAYMENT SUBMISSION: {len(grouped_records)} records")
        self.logger.info(f"{'='*70}")

        # =============================================================================
        # PHASE 1: Collect all data needed for batch lookups
        # =============================================================================
        self.logger.info("Phase 1: Collecting data for batch lookups")

        all_customer_names: List[str] = []
        all_deposit_account_names: List[str] = []
        all_payment_ref_numbers: List[str] = []
        all_payment_method_names: List[str] = []
        all_deposit_ref_numbers: List[str] = []  # For suspense/CoA deposit duplicate checks

        # Intermediate storage: records keyed by doc_number with pre-extracted fields
        record_infos: Dict[str, Dict[str, Any]] = {}

        for doc_number, doc_data in grouped_records.items():
            customer_name = doc_data.get("customer_name") or ""
            header = doc_data.get("header", {})

            # Extract payment amount
            payment_val = (
                header.get("Payment") or header.get("payment") or
                header.get("TotalAmt") or header.get("Amount") or 0
            )
            payment_amount = self._parse_amount(payment_val)

            # Extract deposit account
            deposit_account = (
                header.get("Deposit to Account Ref") or
                header.get("DepositToAccountRef") or
                header.get("deposit_to_account") or ""
            )
            deposit_account = str(deposit_account or "").strip()

            # Extract payment method
            payment_method_name = (
                header.get("Payment Method") or
                header.get("PaymentMethod") or
                header.get("payment_method") or ""
            )

            # Extract payment reference number
            payment_reference_no = (
                header.get("Reference Number") or
                header.get("Reference number") or
                header.get("Reference no") or
                header.get("Reference No") or
                header.get("ReferenceNo") or
                header.get("reference_number") or
                header.get("reference_no") or
                header.get("Reference") or
                header.get("reference") or
                header.get("Receipt") or
                header.get("ReceiptNo") or
                header.get("DocNumber") or ""
            )
            payment_reference_no = str(payment_reference_no or "").strip()
            payment_reference_doc_no = (
                qb_service._sanitize_doc_number(payment_reference_no)
                if payment_reference_no else ""
            )
            fallback_doc_no = qb_service._sanitize_doc_number(doc_number)
            effective_deposit_doc_no = payment_reference_doc_no or fallback_doc_no

            # Extract transaction date — try all known column name variations
            raw_txn_date = (
                header.get("DATE") or header.get("Date") or
                header.get("TxnDate") or header.get("date") or
                header.get("Transaction Date") or header.get("transaction_date") or
                header.get("invoice_date") or header.get("InvoiceDate") or
                header.get("Invoice Date") or header.get("Payment Date") or
                header.get("payment_date") or
                ""
            )
            self.logger.info(
                f"Receive Payment '{doc_number}': raw date value='{raw_txn_date}' "
                f"(type={type(raw_txn_date).__name__})"
            )
            txn_date = qb_service._format_date(raw_txn_date)
            if not txn_date:
                txn_date = datetime.now().strftime("%Y-%m-%d")
                self.logger.warning(
                    f"Receive Payment '{doc_number}': No valid date found (raw='{raw_txn_date}'), defaulting to today"
                )

            record_infos[doc_number] = {
                "doc_data": doc_data,
                "customer_name": customer_name,
                "payment_amount": payment_amount,
                "deposit_account": deposit_account,
                "payment_method_name": str(payment_method_name or "").strip(),
                "payment_reference_no": payment_reference_no,
                "payment_reference_doc_no": payment_reference_doc_no,
                "effective_deposit_doc_no": effective_deposit_doc_no,
                "txn_date": txn_date,
                "header": header,
            }

            # Collect for batch lookups
            if customer_name:
                all_customer_names.append(customer_name)
            if deposit_account:
                all_deposit_account_names.append(deposit_account)
            if payment_method_name and str(payment_method_name).strip():
                all_payment_method_names.append(str(payment_method_name).strip())
            if payment_reference_no:
                all_payment_ref_numbers.append(payment_reference_no)
            if effective_deposit_doc_no:
                all_deposit_ref_numbers.append(effective_deposit_doc_no)

        self.logger.info(
            f"Collected: {len(set(all_customer_names))} customers, "
            f"{len(set(all_deposit_account_names))} deposit accounts, "
            f"{len(set(all_payment_ref_numbers))} payment refs, "
            f"{len(set(all_payment_method_names))} payment methods"
        )

        # =============================================================================
        # PHASE 2: Batch API lookups (ALL run in parallel)
        # =============================================================================
        self.logger.info("Phase 2: Running batch lookups in parallel...")

        (
            customer_refs,
            non_bank_accounts_cache,
            bank_accounts_cache,
            existing_payments,
            existing_deposits,
            payment_methods_cache,
            suspense_account,
            home_currency,
        ) = await asyncio.gather(
            qb_service.find_customers_batch(all_customer_names),
            qb_service.find_non_bank_accounts_batch(all_customer_names),
            qb_service.verify_bank_accounts_batch(all_deposit_account_names),
            qb_service.find_payments_by_ref_numbers_batch(all_payment_ref_numbers),
            qb_service.find_deposits_by_doc_numbers_batch(all_deposit_ref_numbers),
            qb_service.find_payment_methods_batch(all_payment_method_names),
            qb_service.get_or_create_suspense_account(),
            qb_service.get_home_currency(),
        )

        self.logger.info(f"Batch validation complete:")
        self.logger.info(f"  - Customers found: {len(customer_refs)}")
        self.logger.info(f"  - Non-bank accounts: {len(non_bank_accounts_cache)}")
        self.logger.info(f"  - Bank accounts verified: {len(bank_accounts_cache)}")
        self.logger.info(f"  - Existing payments (duplicates): {len(existing_payments)}")
        self.logger.info(f"  - Existing deposits (duplicates): {len(existing_deposits)}")
        self.logger.info(f"  - Payment methods found: {len(payment_methods_cache)}")

        existing_payments_lower = {
            str(ref or "").strip().lower(): data
            for ref, data in existing_payments.items()
            if str(ref or "").strip()
        }

        # =============================================================================
        # PHASE 3: Validate and categorize records
        # =============================================================================
        self.logger.info("Phase 3: Validating and categorizing records")

        def _lookup_cache_entry(cache: Dict[str, Any], raw_key: str) -> Any:
            """Lookup helper that tolerates case/whitespace differences in cache keys."""
            if not cache:
                return None
            if raw_key in cache:
                return cache[raw_key]
            normalized_raw = str(raw_key or "").strip().lower()
            if not normalized_raw:
                return None
            for key, value in cache.items():
                if str(key or "").strip().lower() == normalized_raw:
                    return value
            return None

        # Records that will become Receive Payments (batch-created)
        payment_payloads: List[Dict[str, Any]] = []
        payment_metadata: Dict[str, Dict[str, Any]] = {}  # batch_id -> metadata

        # Records that need individual handling (suspense/CoA deposits)
        suspense_records: List[tuple] = []  # (doc_number, info)
        coa_deposit_records: List[tuple] = []  # (doc_number, info, coa_account)

        batch_idx = 0

        for doc_number, info in record_infos.items():
            customer_name = info["customer_name"]
            payment_amount = info["payment_amount"]
            deposit_account = info["deposit_account"]
            payment_method_name = info["payment_method_name"]
            payment_reference_no = info["payment_reference_no"]
            payment_reference_doc_no = info.get("payment_reference_doc_no", "")
            effective_deposit_doc_no = info.get("effective_deposit_doc_no", "")
            txn_date = info["txn_date"]
            doc_data = info["doc_data"]
            header = info["header"]

            try:
                self.logger.info(
                    f"[COA DUP CHECK][RECEIVE][ENTRY] Doc={doc_number}, "
                    f"Customer='{customer_name or 'N/A'}', "
                    f"Reference='{payment_reference_no or 'N/A'}', "
                    f"EffectiveDocNumber='{effective_deposit_doc_no or 'N/A'}'"
                )

                # =============================================================
                # SUSPENSE FLOW: No customer name
                # =============================================================
                if not customer_name:
                    self.logger.info(
                        f"[COA DUP CHECK][RECEIVE] Doc={doc_number} -> Suspense flow (customer missing)"
                    )
                    if payment_amount <= 0:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Cannot process: No customer name AND invalid payment amount ({payment_amount})",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    # Deposit duplicate check (reference number)
                    if effective_deposit_doc_no:
                        deposit_ref_key = effective_deposit_doc_no.lower()
                        if deposit_ref_key in seen_deposit_refs_in_batch:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Duplicate Reference Number '{payment_reference_no or effective_deposit_doc_no}' found in upload. "
                                    "Deposit not created."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                    # Reference duplicate check against existing Receive Payments
                    if payment_reference_no:
                        payment_ref_key = payment_reference_no.lower()
                        if payment_ref_key in seen_payment_refs_in_batch:
                            self.logger.warning(
                                f"[COA DUP CHECK][RECEIVE] Duplicate payment reference in upload batch: "
                                f"Reference='{payment_reference_no}' (Doc={doc_number})"
                            )
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Duplicate Payment Reference '{payment_reference_no}' found in upload. "
                                    "Suspense deposit not created."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        existing_pmt = existing_payments_lower.get(payment_ref_key)
                        if existing_pmt:
                            self.logger.warning(
                                f"[COA DUP CHECK][RECEIVE] Reference already exists as Payment in QuickBooks: "
                                f"Reference='{payment_reference_no}', QBPaymentId={existing_pmt.get('id')}"
                            )
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Receive Payment with Reference '{payment_reference_no}' already exists "
                                    f"in QuickBooks (ID: {existing_pmt.get('id')}). "
                                    "Suspense deposit not created."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        seen_payment_refs_in_batch.add(payment_ref_key)

                        existing_dep = existing_deposits.get(effective_deposit_doc_no)
                        if existing_dep:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Deposit with Reference Number '{payment_reference_no or effective_deposit_doc_no}' already exists "
                                    f"in QuickBooks (ID: {existing_dep.get('id')})."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        seen_deposit_refs_in_batch.add(deposit_ref_key)

                    # Queue for individual suspense deposit creation
                    suspense_records.append((doc_number, info))
                    continue

                # =============================================================
                # CUSTOMER LOOKUP
                # =============================================================
                customer_ref = _lookup_cache_entry(customer_refs, customer_name)

                if not customer_ref:
                    # COA FALLBACK: Check if "customer name" is actually a Chart of Accounts entry
                    coa_account = _lookup_cache_entry(non_bank_accounts_cache, customer_name)
                    if coa_account:
                        self.logger.info(
                            f"[COA DUP CHECK][RECEIVE] Doc={doc_number}, "
                            f"CoA='{coa_account.get('name', customer_name)}', "
                            f"Reference='{payment_reference_no or 'N/A'}', "
                            f"EffectiveDocNumber='{effective_deposit_doc_no or 'N/A'}'"
                        )
                        # Validate amount
                        if payment_amount <= 0:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": f"Cannot create deposit for CoA '{customer_name}': Invalid amount ({payment_amount})",
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        # Reference duplicate check against existing Receive Payments
                        if payment_reference_no:
                            payment_ref_key = payment_reference_no.lower()
                            if payment_ref_key in seen_payment_refs_in_batch:
                                self.logger.warning(
                                    f"[COA DUP CHECK][RECEIVE] Duplicate payment reference in upload batch: "
                                    f"Reference='{payment_reference_no}' (Doc={doc_number})"
                                )
                                results["verification_failed"].append({
                                    "doc_number": doc_number,
                                    "reason": (
                                        f"Duplicate Payment Reference '{payment_reference_no}' found in upload. "
                                        "CoA deposit not created."
                                    ),
                                    "line_items": len(doc_data["line_items"])
                                })
                                results["failed"] += 1
                                continue

                            existing_pmt = existing_payments_lower.get(payment_ref_key)
                            if existing_pmt:
                                self.logger.warning(
                                    f"[COA DUP CHECK][RECEIVE] Reference already exists as Payment in QuickBooks: "
                                    f"Reference='{payment_reference_no}', QBPaymentId={existing_pmt.get('id')}"
                                )
                                results["verification_failed"].append({
                                    "doc_number": doc_number,
                                    "reason": (
                                        f"Receive Payment with Reference '{payment_reference_no}' already exists "
                                        f"in QuickBooks (ID: {existing_pmt.get('id')}). "
                                        "CoA deposit not created."
                                    ),
                                    "line_items": len(doc_data["line_items"])
                                })
                                results["failed"] += 1
                                continue

                            seen_payment_refs_in_batch.add(payment_ref_key)

                        # Deposit duplicate check for CoA flow
                        coa_ref_no = effective_deposit_doc_no
                        if coa_ref_no:
                            coa_ref_key = coa_ref_no.lower()
                            if coa_ref_key in seen_deposit_refs_in_batch:
                                self.logger.warning(
                                    f"[COA DUP CHECK][RECEIVE] Duplicate in upload batch for "
                                    f"EffectiveDocNumber='{coa_ref_no}' (Doc={doc_number})"
                                )
                                results["verification_failed"].append({
                                    "doc_number": doc_number,
                                    "reason": (
                                        f"Duplicate Reference Number '{payment_reference_no or coa_ref_no}' found in upload. "
                                        "CoA deposit not created."
                                    ),
                                    "line_items": len(doc_data["line_items"])
                                })
                                results["failed"] += 1
                                continue

                            if coa_ref_no in existing_deposits:
                                existing_dep = existing_deposits[coa_ref_no]
                                self.logger.warning(
                                    f"[COA DUP CHECK][RECEIVE] Duplicate in QuickBooks for "
                                    f"EffectiveDocNumber='{coa_ref_no}' (Doc={doc_number}, "
                                    f"QBDepositId={existing_dep.get('id')})"
                                )
                                results["verification_failed"].append({
                                    "doc_number": doc_number,
                                    "reason": (
                                        f"Deposit with Reference Number '{payment_reference_no or coa_ref_no}' already exists "
                                        f"in QuickBooks (ID: {existing_dep.get('id')})."
                                    ),
                                    "line_items": len(doc_data["line_items"])
                                })
                                results["failed"] += 1
                                continue

                            seen_deposit_refs_in_batch.add(coa_ref_key)
                            self.logger.info(
                                f"[COA DUP CHECK][RECEIVE] Passed duplicate check for "
                                f"EffectiveDocNumber='{coa_ref_no}' (Doc={doc_number})"
                            )

                        # Queue for individual CoA deposit creation
                        coa_deposit_records.append((doc_number, info, coa_account))
                        continue

                    self.logger.info(
                        f"[COA DUP CHECK][RECEIVE] Doc={doc_number} -> No customer match and no CoA fallback for '{customer_name}'"
                    )

                    # Not a customer AND not a CoA account → fail
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Customer '{customer_name}' not found in QuickBooks",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue

                self.logger.info(
                    f"[COA DUP CHECK][RECEIVE] Doc={doc_number} -> Customer match found ({customer_ref.get('name', customer_name)}), CoA flow skipped"
                )

                # =============================================================
                # RECEIVE PAYMENT VALIDATION
                # =============================================================
                if payment_amount <= 0:
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Cannot create payment: Invalid amount ({payment_amount})",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue

                if not deposit_account:
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": "Deposit to Account Ref is required for Payment creation",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue

                # Validate bank account exists
                bank_account = bank_accounts_cache.get(deposit_account)
                if not bank_account:
                    # Bank account not found in batch cache — individual lookup required
                    # (may be name variation not caught by exact matching)
                    bank_account = await qb_service.verify_bank_account(deposit_account)
                    if not bank_account:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Deposit account '{deposit_account}' not found in QuickBooks.",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                # Duplicate validation for Receive Payment by reference number
                if payment_reference_no:
                    reference_key = payment_reference_no.lower()
                    if reference_key in seen_payment_refs_in_batch:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": (
                                f"Duplicate Payment Reference '{payment_reference_no}' found in upload. "
                                "Receive Payment not created."
                            ),
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    existing_pmt = existing_payments_lower.get(reference_key)
                    if existing_pmt:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": (
                                f"Receive Payment with Reference '{payment_reference_no}' already exists "
                                f"in QuickBooks (ID: {existing_pmt.get('id')})."
                            ),
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    seen_payment_refs_in_batch.add(reference_key)

                # Build Receive Payment payload
                extracted_description = (
                    header.get("Description") or
                    header.get("description") or
                    header.get("Memo") or
                    header.get("memo") or
                    header.get("PrivateNote") or
                    header.get("private_note") or
                    ""
                )
                extracted_description = str(extracted_description or "").strip()

                # Format date to YYYY-MM-DD for QuickBooks
                # txn_date was already formatted in Phase 1, but re-validate just in case
                formatted_txn_date = qb_service._format_date(txn_date)
                if not formatted_txn_date:
                    formatted_txn_date = datetime.now().strftime("%Y-%m-%d")
                    self.logger.warning(
                        f"Receive Payment '{doc_number}': Could not parse date '{txn_date}', using today's date"
                    )
                self.logger.info(
                    f"Receive Payment '{doc_number}': TxnDate for payload = '{formatted_txn_date}' (from Phase1 txn_date='{txn_date}')"
                )

                payment_payload = {
                    "CustomerRef": {
                        "value": customer_ref["id"],
                        "name": customer_ref["name"]
                    },
                    "TotalAmt": payment_amount,
                    "TxnDate": formatted_txn_date,
                    "DepositToAccountRef": {
                        "value": bank_account["id"],
                        "name": bank_account["name"]
                    },
                }

                if extracted_description:
                    payment_payload["PrivateNote"] = extracted_description[:4000]

                # ── Multicurrency handling ──────────────────────────────
                # input_currency_code = bank currency from the spreadsheet
                #   (the currency the bank actually received)
                # customer_currency   = the customer's currency in QB
                #   (QB requires Payment CurrencyRef to match this)
                # When they differ the spreadsheet exchange rate is for
                # the bank currency and CANNOT be used directly; we must
                # fetch the customer-currency rate from QB instead.
                customer_currency = customer_ref.get("currency_code", "")
                currency_value = (
                    header.get("Currency")
                    or header.get("currency")
                    or header.get("currency_code")
                    or header.get("CurrencyRef")
                    or ""
                )
                input_currency_code = str(currency_value).strip().upper() if currency_value else ""

                # The spreadsheet exchange rate is always for the bank
                # currency → home currency conversion.
                bank_exchange_rate_value = self._extract_exchange_rate_value(header)
                parsed_bank_exchange_rate = qb_service._clean_numeric(bank_exchange_rate_value, 0)

                # effective_currency is what QB will record on the Payment
                effective_currency = customer_currency or input_currency_code

                if effective_currency and input_currency_code and effective_currency != input_currency_code:
                    self.logger.warning(
                        f"Payment '{doc_number}': Bank currency '{input_currency_code}' differs "
                        f"from customer currency '{effective_currency}' in QuickBooks. "
                        f"Using customer currency for CurrencyRef; will fetch its exchange rate from QB."
                    )

                # Track whether we converted the amount so metadata
                # can store both the original bank amount and the
                # converted customer-currency amount.
                original_bank_amount = payment_amount
                converted_amount = None  # set when conversion happens

                if effective_currency:
                    payment_payload["CurrencyRef"] = {"value": effective_currency}
                    home_currency_upper = str(home_currency).strip().upper() if home_currency else ""

                    if not home_currency_upper or effective_currency != home_currency_upper:
                        # Foreign-currency transaction – determine the correct rate.
                        # Always prefer the rate from the spreadsheet if available.
                        if parsed_bank_exchange_rate and parsed_bank_exchange_rate > 0:
                            payment_payload["ExchangeRate"] = parsed_bank_exchange_rate
                            customer_rate = parsed_bank_exchange_rate
                        else:
                            customer_rate = qb_service.get_exchange_rate_sync(
                                effective_currency, as_of_date=formatted_txn_date
                            )
                            if customer_rate and customer_rate > 0:
                                payment_payload["ExchangeRate"] = customer_rate
                            else:
                                customer_rate = 1.0
                                # Do NOT forcefully set 1.0; let QB natively default the ExchangeRate
                                self.logger.warning(
                                    f"No valid exchange rate available for '{effective_currency}' on {formatted_txn_date}. "
                                    f"Omitting ExchangeRate to let QB natively default."
                                )

                        if (
                            customer_currency
                            and input_currency_code
                            and customer_currency != input_currency_code
                        ):
                            # Bank currency ≠ customer currency: we need to convert the amount
                            # ── Convert TotalAmt from bank currency to
                            # customer currency ──
                            # QB ExchangeRate = 1 foreign = X home.
                            # Step 1: bank amount → home amount
                            #   If bank currency IS the home currency,
                            #   bank_rate is effectively 1.0.
                            #   Otherwise use the bank rate from QB/sheet.
                            if input_currency_code == home_currency_upper:
                                home_amount = payment_amount  # already in home
                            else:
                                # Bank currency differs from home — fetch its
                                # actual rate from QB.  Do NOT reuse
                                # parsed_bank_exchange_rate here: it was already
                                # assigned to customer_rate above and represents
                                # the customer-currency rate, not the
                                # bank-currency rate.
                                bank_rate = qb_service.get_exchange_rate_sync(
                                    input_currency_code,
                                    as_of_date=formatted_txn_date,
                                ) or 1.0
                                home_amount = payment_amount * bank_rate

                            # Step 2: home amount → customer currency
                            converted_amount = round(home_amount / customer_rate, 2)
                            payment_payload["TotalAmt"] = converted_amount
                            payment_amount = converted_amount  # update for downstream use

                            self.logger.info(
                                f"Payment '{doc_number}': Converted bank amount "
                                f"{input_currency_code} {original_bank_amount} → "
                                f"{customer_currency} {converted_amount} "
                                f"(customer rate {customer_rate}). "
                                f"Bank rate from spreadsheet was "
                                f"{parsed_bank_exchange_rate or 'N/A'}."
                            )
                    else:
                        # Home-currency transaction – no ExchangeRate needed.
                        payment_payload.pop("ExchangeRate", None)

                # Add PaymentRefNum
                if payment_reference_no:
                    payment_payload["PaymentRefNum"] = payment_reference_no

                # Add PaymentMethodRef from batch cache
                if payment_method_name:
                    pm_data = payment_methods_cache.get(payment_method_name)
                    if pm_data:
                        payment_payload["PaymentMethodRef"] = {
                            "value": pm_data["id"],
                            "name": pm_data["name"]
                        }

                batch_id_str = str(batch_idx)
                payment_payloads.append(payment_payload)

                payment_metadata[batch_id_str] = {
                    "doc_number": doc_number,
                    "doc_data": doc_data,
                    "customer_name": customer_ref["name"],
                    "customer_id": customer_ref["id"],
                    "payment_amount": payment_amount,
                    "payment_reference_no": payment_reference_no,
                    "description": extracted_description,
                    "deposit_account": deposit_account,
                    "target_deposit_account": deposit_account,
                    "payment_method_name": payment_method_name,
                    "bank_account": bank_account,
                    "payload_index": batch_idx,
                    "txn_date": formatted_txn_date,
                    # Customer currency + its exchange rate (used for QB Payment
                    # and for the invoice matching step later).
                    "currency": effective_currency or (
                        str(home_currency).strip().upper() if home_currency else ""
                    ),
                    "exchange_rate": payment_payload.get("ExchangeRate"),
                    # Bank currency + bank rate from the spreadsheet (kept for
                    # display / audit purposes).
                    "bank_currency": input_currency_code,
                    "bank_exchange_rate": (
                        parsed_bank_exchange_rate if parsed_bank_exchange_rate > 0 else None
                    ),
                    # Original amount from bank statement (before conversion).
                    # When bank currency == customer currency this equals
                    # payment_amount; when they differ it is the unconverted
                    # bank-side figure.
                    "bank_amount": original_bank_amount,
                }

                batch_idx += 1

                self.logger.info(
                    f"[RECEIVE PAYMENT] Validated: {doc_number}, "
                    f"Customer: {customer_ref['name']}, Amount: {payment_amount}, "
                    f"Ref: {payment_reference_no or 'None'}"
                )

            except Exception as e:
                self.logger.error(f"Error validating receive payment {doc_number}: {str(e)}")
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Validation error: {str(e)}",
                    "line_items": len(doc_data.get("line_items", []))
                })
                results["failed"] += 1

        # =============================================================================
        # PHASE 4a: Handle suspense deposits (individual — cannot be batch-created)
        # =============================================================================
        if suspense_records:
            self.logger.info(f"Processing {len(suspense_records)} suspense deposit(s) individually...")

            for doc_number, info in suspense_records:
                try:
                    doc_data = info["doc_data"]
                    payment_amount = info["payment_amount"]
                    payment_reference_no = info["payment_reference_no"]
                    payment_reference_doc_no = info.get("payment_reference_doc_no", "")
                    effective_deposit_doc_no = info.get("effective_deposit_doc_no", "")
                    header = info["header"]

                    deposit_account_name = (
                        header.get("Deposit to Account Ref") or
                        header.get("DepositToAccountRef") or
                        header.get("deposit_to_account") or "Checking"
                    )

                    bank_account = bank_accounts_cache.get(deposit_account_name)
                    if not bank_account:
                        bank_account = await qb_service.verify_bank_account(deposit_account_name)
                    if not bank_account:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Cannot book to Suspense: Bank Account '{deposit_account_name}' not found",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    txn_date = info["txn_date"]
                    reference_for_deposit = effective_deposit_doc_no or doc_number
                    original_desc = header.get("Description") or header.get("description") or ""
                    memo = f"[SUSPENSE - Unknown Customer] Ref: {payment_reference_no or reference_for_deposit}. {original_desc}".strip()

                    qb_response = await qb_service.create_suspense_deposit(
                        amount=payment_amount,
                        bank_account_ref=bank_account,
                        suspense_account_ref=suspense_account,
                        txn_date=txn_date,
                        memo=memo,
                        doc_number=reference_for_deposit,
                        currency=(
                            header.get("Currency")
                            or header.get("currency")
                            or header.get("currency_code")
                            or header.get("CurrencyCode")
                            or header.get("CurrencyRef")
                        ),
                        exchange_rate=self._extract_exchange_rate_value(header)
                    )

                    if qb_response.get("success"):
                        results["successful"] += 1
                        results["qb_ids"].append(qb_response.get("qb_id"))
                        results["success_details"].append({
                            "doc_number": doc_number,
                            "qb_id": qb_response.get("qb_id"),
                            "qb_doc_number": qb_response.get("doc_number"),
                            "entity_type": "Deposit (Suspense)",
                            "line_items_count": 0,
                            "customer_name": "N/A (Suspense - Unknown Customer)",
                            "is_suspense": True,
                            "suspense_account": suspense_account["name"],
                            "bank_account": bank_account["name"]
                        })
                        self._persist_history(
                            session=session, user_id=user_id,
                            entity_type="Deposit", entity_id=qb_response.get("qb_id"),
                            status="success", response_data=qb_response
                        )
                    else:
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": doc_number,
                            "error": "Suspense deposit creation failed"
                        })
                except Exception as e:
                    self.logger.error(f"Suspense deposit failed for {doc_number}: {str(e)}")
                    results["failed"] += 1
                    results["errors"].append({"doc_number": doc_number, "error": str(e)})

        # =============================================================================
        # PHASE 4b: Handle CoA fallback deposits (individual)
        # =============================================================================
        if coa_deposit_records:
            self.logger.info(f"Processing {len(coa_deposit_records)} CoA deposit(s) individually...")

            for doc_number, info, coa_account in coa_deposit_records:
                try:
                    doc_data = info["doc_data"]
                    payment_amount = info["payment_amount"]
                    payment_reference_no = info["payment_reference_no"]
                    payment_reference_doc_no = info.get("payment_reference_doc_no", "")
                    effective_deposit_doc_no = info.get("effective_deposit_doc_no", "")
                    customer_name = info["customer_name"]
                    header = info["header"]

                    coa_deposit_account_name = (
                        header.get("Deposit to Account Ref") or
                        header.get("DepositToAccountRef") or
                        header.get("deposit_to_account") or "Checking"
                    )

                    coa_bank_account = bank_accounts_cache.get(coa_deposit_account_name)
                    if not coa_bank_account:
                        coa_bank_account = await qb_service.verify_bank_account(coa_deposit_account_name)
                    if not coa_bank_account:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Cannot create CoA deposit: Bank Account '{coa_deposit_account_name}' not found",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    txn_date = info["txn_date"]
                    coa_reference_for_deposit = effective_deposit_doc_no or doc_number
                    coa_original_desc = header.get("Description") or header.get("description") or ""
                    coa_memo = f"[COA Deposit - {customer_name}] Ref: {payment_reference_no or coa_reference_for_deposit}. {coa_original_desc}".strip()

                    qb_response = await qb_service.create_suspense_deposit(
                        amount=payment_amount,
                        bank_account_ref=coa_bank_account,
                        suspense_account_ref={"id": coa_account["id"], "name": coa_account["name"]},
                        txn_date=txn_date,
                        memo=coa_memo,
                        doc_number=coa_reference_for_deposit,
                        currency=(
                            header.get("Currency")
                            or header.get("currency")
                            or header.get("currency_code")
                            or header.get("CurrencyCode")
                            or header.get("CurrencyRef")
                        ),
                        exchange_rate=self._extract_exchange_rate_value(header)
                    )

                    if qb_response.get("success"):
                        results["successful"] += 1
                        results["qb_ids"].append(qb_response.get("qb_id"))
                        results["success_details"].append({
                            "doc_number": doc_number,
                            "qb_id": qb_response.get("qb_id"),
                            "qb_doc_number": qb_response.get("doc_number"),
                            "entity_type": "Deposit (CoA)",
                            "line_items_count": 0,
                            "customer_name": f"{customer_name} (CoA: {coa_account['name']})",
                            "is_coa_deposit": True,
                            "coa_account": coa_account["name"],
                            "bank_account": coa_bank_account["name"]
                        })
                        self._persist_history(
                            session=session, user_id=user_id,
                            entity_type="Deposit", entity_id=qb_response.get("qb_id"),
                            status="success", response_data=qb_response
                        )
                    else:
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": doc_number,
                            "error": f"CoA deposit creation failed for '{customer_name}'"
                        })
                except Exception as e:
                    self.logger.error(f"CoA deposit failed for {doc_number}: {str(e)}")
                    results["failed"] += 1
                    results["errors"].append({"doc_number": doc_number, "error": str(e)})

        # =============================================================================
        # PHASE 5: Batch create Receive Payments via Batch API
        # =============================================================================
        if not payment_payloads:
            self.logger.info("No valid Receive Payments to submit after validation")
        else:
            self.logger.info(f"Submitting {len(payment_payloads)} Receive Payments via Batch API...")

            batch_results = await qb_service.batch_create(
                entity_type="Payment",
                payloads=payment_payloads
            )

            self.logger.info(
                f"Batch API Results: {batch_results['successful']} succeeded, "
                f"{batch_results['failed']} failed"
            )

            # Process batch results
            for item_result in batch_results.get("items", []):
                batch_id_str = item_result.get("batch_id", "")
                metadata = payment_metadata.get(batch_id_str, {})
                doc_number = metadata.get("doc_number", f"Unknown-{batch_id_str}")
                doc_data = metadata.get("doc_data", {})
                customer_name = metadata.get("customer_name", "Unknown")
                customer_id = metadata.get("customer_id", "")
                payment_reference_no = metadata.get("payment_reference_no", "")
                deposit_account = metadata.get("deposit_account", "")
                target_deposit_account = metadata.get("target_deposit_account", "")

                if item_result.get("success"):
                    qb_entity_id = item_result.get("qb_id")
                    qb_doc_number = item_result.get("doc_number")
                    total_amount = item_result.get("total_amount")

                    results["successful"] += 1
                    results["qb_ids"].append(qb_entity_id)

                    # Track created entity
                    created_entities[doc_number] = qb_entity_id

                    success_detail = {
                        "doc_number": doc_number,
                        "qb_id": qb_entity_id,
                        "qb_doc_number": qb_doc_number,
                        "entity_type": "SalesReceipt",
                        "line_items_count": len(doc_data.get("line_items", [])),
                        "customer_name": customer_name,
                        "is_payment": True,
                        "unapplied_amount": total_amount or 0,
                        "deposited_to": deposit_account,
                        "batch_submitted": True,
                    }
                    results["success_details"].append(success_detail)

                    # Queue payment for manual invoice matching via popup
                    pending_payments_for_matching.append({
                        "payment_qb_id": qb_entity_id,
                        "sync_token": "0",  # Will be fetched from QB if needed for update
                        "doc_number": qb_doc_number or doc_number,
                        "reference_number": qb_doc_number or payment_reference_no or doc_number,
                        "total_amount": total_amount,
                        "txn_date": metadata.get("txn_date", ""),
                        "deposit_to_account": target_deposit_account,
                        "customer_name": customer_name,
                        "customer_id": customer_id,
                        "unapplied_amount": total_amount or 0,
                        "description": metadata.get("description", ""),
                        # Customer currency + rate (for the invoice matching update)
                        "currency": metadata.get("currency", ""),
                        "exchange_rate": metadata.get("exchange_rate"),
                        # Bank currency + rate (for display / reference)
                        "bank_currency": metadata.get("bank_currency", ""),
                        "bank_exchange_rate": metadata.get("bank_exchange_rate"),
                        # Original bank-statement amount (before conversion)
                        "bank_amount": metadata.get("bank_amount"),
                    })

                    self._persist_history(
                        session=session, user_id=user_id,
                        entity_type="Payment", entity_id=qb_entity_id,
                        status="success", response_data=item_result
                    )

                    self.logger.log_audit(
                        session=session,
                        action="QB_PAYMENT_CREATED",
                        entity_type="Payment",
                        user_id=user_id,
                        entity_id=qb_entity_id,
                        description=f"Document: {doc_number}, Customer: {customer_name}, Batch: True"
                    )

                    self.logger.info(
                        f"✓ Payment {doc_number} created (QB ID: {qb_entity_id})"
                    )
                else:
                    error_msg = item_result.get("error", "Unknown batch error")
                    results["failed"] += 1
                    results["errors"].append({
                        "doc_number": doc_number,
                        "error": error_msg,
                        "line_items": len(doc_data.get("line_items", [])),
                        "batch_error": True
                    })
                    self._persist_history(
                        session=session, user_id=user_id,
                        entity_type="Payment", entity_id=None,
                        status="failed", error_message=error_msg
                    )
                    self.logger.error(f"✗ Payment {doc_number} failed: {error_msg}")

        self.logger.info(f"")
        self.logger.info(f"BATCH RECEIVE PAYMENT SUBMISSION COMPLETE:")
        self.logger.info(f"  - Total records: {len(grouped_records)}")
        self.logger.info(f"  - Payments submitted: {len(payment_payloads)}")
        self.logger.info(f"  - Suspense deposits: {len(suspense_records)}")
        self.logger.info(f"  - CoA deposits: {len(coa_deposit_records)}")
        self.logger.info(f"{'='*70}")

    # =============================================================================
    # BATCH BILL PAYMENT SUBMISSION (Validation Only — creation after popup)
    # =============================================================================

    async def _submit_bill_payments_batch(
        self,
        qb_service: QuickBooksService,
        grouped_records: Dict[str, Dict[str, Any]],
        results: Dict[str, Any],
        pending_bill_payments_for_matching: List[Dict[str, Any]],
        seen_bill_payment_refs_in_batch: Set[Tuple[str, str]],
        pending_attachments: List[Dict[str, Any]],
        created_entities: Dict[str, str],
        user_id: int,
        session: Any
    ) -> None:
        """
        Validate bill payments using batch API calls for improved performance.

        Bill payments are NOT created in this step — they are queued for bill
        mapping via a popup. The user selects which open bills to pay, and
        actual BillPayment creation happens after the mapping.

        OPTIMIZATION: Validation uses batch API calls instead of individual lookups:
        - find_vendors_batch: Single query for all vendor lookups
        - verify_bank_accounts_batch: Single query for bank account verification
        - find_accounts_batch: Single query for chart of accounts lookups
        - find_payment_methods_batch: Single query for payment method mapping
        - find_bill_payments_by_doc_numbers_batch: Single query for duplicate checks

        Args:
            qb_service: QuickBooks service instance
            grouped_records: Grouped bill payment records by doc_number
            results: Results dict to update
            pending_bill_payments_for_matching: List to collect pending bill payment info
            seen_bill_payment_refs_in_batch: Set tracking duplicate bill payment refs
            pending_attachments: List to collect attachment info
            created_entities: Dict to track doc_number -> qb_entity_id
            user_id: User ID for history tracking
            session: Database session
        """
        self.logger.info(f"")
        self.logger.info(f"{'='*70}")
        self.logger.info(f"BATCH BILL PAYMENT VALIDATION: {len(grouped_records)} records")
        self.logger.info(f"{'='*70}")

        # =============================================================================
        # PHASE 1: Collect data for batch lookups
        # =============================================================================
        self.logger.info("Phase 1: Collecting data for batch lookups")

        all_account_inputs: List[str] = []
        all_bank_account_names: List[str] = []
        all_payment_method_names: List[str] = []
        all_bp_ref_numbers: List[str] = []
        all_check_doc_numbers: List[str] = []

        record_infos: Dict[str, Dict[str, Any]] = {}

        for doc_number, doc_data in grouped_records.items():
            header = doc_data.get("header", {})

            account_input = (
                header.get("Account") or header.get("account") or ""
            )
            account_input = str(account_input).strip() if account_input else ""

            payment_val = (
                header.get("Payment") or header.get("payment") or
                header.get("TotalAmt") or header.get("Amount") or 0
            )
            payment_amount = self._parse_amount(payment_val)

            raw_txn_date = (
                header.get("DATE") or header.get("Date") or
                header.get("TxnDate") or header.get("date") or
                header.get("Transaction Date") or header.get("transaction_date") or
                header.get("Payment Date") or header.get("payment_date") or
                header.get("invoice_date") or header.get("InvoiceDate") or
                ""
            )
            self.logger.info(
                f"Bill Payment '{doc_number}': raw date value='{raw_txn_date}' "
                f"(type={type(raw_txn_date).__name__})"
            )
            txn_date = qb_service._format_date(raw_txn_date)
            if not txn_date:
                txn_date = datetime.now().strftime("%Y-%m-%d")
                self.logger.warning(
                    f"Bill Payment '{doc_number}': No valid date found (raw='{raw_txn_date}'), defaulting to today"
                )

            bank_account_name = (
                header.get("Deposit to Account Ref") or
                header.get("DepositToAccountRef") or
                header.get("deposit_to_account") or
                header.get("Bank Account") or
                header.get("bank_account") or ""
            )

            payment_method_name = (
                header.get("Payment Method") or
                header.get("PaymentMethod") or
                header.get("payment_method") or
                header.get("Type") or ""
            )

            cheque_no = (
                header.get("Cheque No") or header.get("ChequeNo") or
                header.get("cheque_no") or header.get("Check No") or
                header.get("Reference") or header.get("reference") or ""
            )

            description = (
                header.get("Description") or header.get("description") or
                header.get("Memo") or header.get("memo") or ""
            )

            bill_payment_reference_no = self._get_value_by_aliases(
                header,
                [
                    "Reference Number", "Reference number", "reference number",
                    "Reference No", "ReferenceNo", "Reference no",
                    "reference_number", "reference_no",
                    "Ref Number", "Ref No", "RefNo",
                    "ref_number", "ref_no"
                ]
            ) or ""
            bill_payment_reference_no = str(bill_payment_reference_no or "").strip()
            bill_payment_doc_no = qb_service._sanitize_doc_number(bill_payment_reference_no)
            fallback_doc_no = qb_service._sanitize_doc_number(doc_number)
            effective_check_doc_no = bill_payment_doc_no or fallback_doc_no

            record_infos[doc_number] = {
                "doc_data": doc_data,
                "account_input": account_input,
                "payment_amount": payment_amount,
                "txn_date": txn_date,
                "bank_account_name": str(bank_account_name or "").strip(),
                "payment_method_name": str(payment_method_name or "").strip(),
                "cheque_no": str(cheque_no or "").strip(),
                "description": str(description or "").strip(),
                "bill_payment_reference_no": bill_payment_reference_no,
                "bill_payment_doc_no": bill_payment_doc_no,
                "effective_check_doc_no": effective_check_doc_no,
                "header": header,
            }

            if account_input:
                all_account_inputs.append(account_input)
            if bank_account_name and str(bank_account_name).strip():
                all_bank_account_names.append(str(bank_account_name).strip())
            if payment_method_name and str(payment_method_name).strip():
                all_payment_method_names.append(str(payment_method_name).strip())
            if bill_payment_reference_no:
                all_bp_ref_numbers.append(bill_payment_reference_no)
            if effective_check_doc_no:
                all_check_doc_numbers.append(effective_check_doc_no)

        self.logger.info(
            f"Collected: {len(set(all_account_inputs))} account inputs, "
            f"{len(set(all_bank_account_names))} bank accounts, "
            f"{len(set(all_payment_method_names))} payment methods, "
            f"{len(set(all_bp_ref_numbers))} reference numbers"
        )

        # =============================================================================
        # PHASE 2: Batch API lookups (ALL run in parallel)
        # =============================================================================
        self.logger.info("Phase 2: Running batch lookups in parallel...")

        (
            vendor_refs,
            bank_accounts_cache,
            accounts_cache,
            payment_methods_cache,
            existing_bill_payments,
            existing_purchases,
            home_currency,
        ) = await asyncio.gather(
            qb_service.find_vendors_batch(all_account_inputs),
            qb_service.verify_bank_accounts_batch(
                list(set(all_bank_account_names + all_account_inputs))
            ),
            qb_service.find_accounts_batch(all_account_inputs),
            qb_service.find_payment_methods_batch(all_payment_method_names),
            qb_service.find_bill_payments_by_doc_numbers_batch(all_bp_ref_numbers),
            qb_service.find_purchases_by_doc_numbers_batch(all_check_doc_numbers),
            qb_service.get_home_currency(),
        )

        self.logger.info(f"Batch validation complete:")
        self.logger.info(f"  - Vendors found: {len(vendor_refs)}")
        self.logger.info(f"  - Bank accounts verified: {len(bank_accounts_cache)}")
        self.logger.info(f"  - Accounts found: {len(accounts_cache)}")
        self.logger.info(f"  - Payment methods found: {len(payment_methods_cache)}")
        self.logger.info(f"  - Existing bill payments: {len(existing_bill_payments)}")
        self.logger.info(f"  - Existing checks/purchases: {len(existing_purchases)}")

        existing_purchases_lower = {
            str(ref or "").strip().lower(): data
            for ref, data in existing_purchases.items()
            if str(ref or "").strip()
        }

        # =============================================================================
        # PHASE 3: Validate each record and queue for bill mapping
        # =============================================================================
        self.logger.info("Phase 3: Validating and queuing bill payments")

        # Track suspense and account-based records for individual processing
        suspense_bp_records: List[tuple] = []
        account_based_bp_records: List[tuple] = []
        seen_check_doc_numbers_in_batch: Set[str] = set()

        for doc_number, info in record_infos.items():
            doc_data = info["doc_data"]
            account_input = info["account_input"]
            payment_amount = info["payment_amount"]
            txn_date = info["txn_date"]
            bank_account_name = info["bank_account_name"]
            payment_method_name = info["payment_method_name"]
            mapped_payment_method_name = payment_method_name
            if payment_method_name:
                mapped_payment_method = payment_methods_cache.get(payment_method_name)
                if mapped_payment_method:
                    mapped_payment_method_name = mapped_payment_method.get("name", payment_method_name)
            cheque_no = info["cheque_no"]
            description = info["description"]
            bill_payment_reference_no = info["bill_payment_reference_no"]
            bill_payment_doc_no = info.get("bill_payment_doc_no", "")
            effective_check_doc_no = info.get("effective_check_doc_no", "")
            header = info["header"]

            try:
                # Resolve account_input against vendor and accounts caches
                resolved_vendor_ref = None
                resolved_account_ref = None

                if account_input:
                    resolved_vendor_ref = vendor_refs.get(account_input)
                    if resolved_vendor_ref:
                        self.logger.info(
                            f"Bill Payment Account resolved as Vendor: '{account_input}'"
                        )

                    resolved_bank = bank_accounts_cache.get(account_input)
                    if resolved_bank:
                        resolved_account_ref = {
                            "id": resolved_bank.get("id", ""),
                            "name": resolved_bank.get("name", account_input)
                        }
                    else:
                        chart_account = accounts_cache.get(account_input)
                        if chart_account:
                            resolved_account_ref = {
                                "id": chart_account.get("id", ""),
                                "name": chart_account.get("name", account_input)
                            }

                    if not resolved_vendor_ref and not resolved_account_ref:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": (
                                f"Vendor '{account_input}' not found in QuickBooks and not found in Chart of Accounts. "
                                "Create Vendor to proceed with Bill Payment."
                            ),
                            "line_items": len(doc_data["line_items"]),
                            "missing_account": True,
                            "missing_vendor": True,
                            "vendor_name": account_input,
                        })
                        results["failed"] += 1
                        continue

                # =============================================================
                # SUSPENSE FLOW: No Account value
                # =============================================================
                if not account_input:
                    if payment_amount <= 0:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Cannot process: No Account value AND invalid payment amount ({payment_amount})",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    if effective_check_doc_no:
                        doc_ref_key = effective_check_doc_no.lower()
                        if doc_ref_key in seen_check_doc_numbers_in_batch:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Duplicate Reference Number '{bill_payment_reference_no or effective_check_doc_no}' found in upload. "
                                    "Suspense check not created."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        existing_purchase = (
                            existing_purchases.get(effective_check_doc_no)
                            or existing_purchases_lower.get(doc_ref_key)
                        )
                        if existing_purchase:
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Check/Purchase with Reference Number '{bill_payment_reference_no or effective_check_doc_no}' already exists "
                                    f"in QuickBooks (ID: {existing_purchase.get('id')})."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        seen_check_doc_numbers_in_batch.add(doc_ref_key)

                    suspense_bp_records.append((doc_number, info))
                    continue

                # =============================================================
                # ACCOUNT-BASED FLOW: Account exists but is NOT a vendor
                # =============================================================
                vendor_name = ""
                if resolved_vendor_ref:
                    vendor_name = resolved_vendor_ref.get("name", account_input)

                if not vendor_name:
                    self.logger.info(
                        f"[COA DUP CHECK][BILL] Doc={doc_number}, "
                        f"Account='{resolved_account_ref.get('name', account_input) if resolved_account_ref else account_input}', "
                        f"Reference='{bill_payment_reference_no or 'N/A'}', "
                        f"EffectiveDocNumber='{effective_check_doc_no or 'N/A'}'"
                    )
                    if payment_amount <= 0:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Invalid payment amount ({payment_amount})",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue
                    if not resolved_account_ref:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": (
                                f"Vendor '{account_input}' not found in QuickBooks and not found in Chart of Accounts. "
                                "Create Vendor to proceed with Bill Payment."
                            ),
                            "line_items": len(doc_data["line_items"]),
                            "missing_account": True,
                            "missing_vendor": True,
                            "vendor_name": account_input,
                        })
                        results["failed"] += 1
                        continue

                    if effective_check_doc_no:
                        doc_ref_key = effective_check_doc_no.lower()
                        if doc_ref_key in seen_check_doc_numbers_in_batch:
                            self.logger.warning(
                                f"[COA DUP CHECK][BILL] Duplicate in upload batch for "
                                f"EffectiveDocNumber='{effective_check_doc_no}' (Doc={doc_number})"
                            )
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Duplicate Reference Number '{bill_payment_reference_no or effective_check_doc_no}' found in upload. "
                                    "Account-based check not created."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        existing_purchase = (
                            existing_purchases.get(effective_check_doc_no)
                            or existing_purchases_lower.get(doc_ref_key)
                        )
                        if existing_purchase:
                            self.logger.warning(
                                f"[COA DUP CHECK][BILL] Duplicate in QuickBooks for "
                                f"EffectiveDocNumber='{effective_check_doc_no}' (Doc={doc_number}, "
                                f"QBPurchaseId={existing_purchase.get('id')})"
                            )
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Check/Purchase with Reference Number '{bill_payment_reference_no or effective_check_doc_no}' already exists "
                                    f"in QuickBooks (ID: {existing_purchase.get('id')})."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            continue

                        seen_check_doc_numbers_in_batch.add(doc_ref_key)
                        self.logger.info(
                            f"[COA DUP CHECK][BILL] Passed duplicate check for "
                            f"EffectiveDocNumber='{effective_check_doc_no}' (Doc={doc_number})"
                        )

                    account_based_bp_records.append((doc_number, info, resolved_account_ref))
                    continue

                # =============================================================
                # NORMAL FLOW: Vendor exists — validate and queue
                # =============================================================
                vendor_ref = resolved_vendor_ref

                if payment_amount <= 0:
                    results["verification_failed"].append({
                        "doc_number": doc_number,
                        "reason": f"Invalid payment amount ({payment_amount}) for Bill Payment '{doc_number}'",
                        "line_items": len(doc_data["line_items"])
                    })
                    results["failed"] += 1
                    continue

                # Duplicate validation by reference + account
                reference_account_name = str(
                    account_input or vendor_ref.get("name", "") or bank_account_name or ""
                ).strip()

                if bill_payment_reference_no:
                    bp_reference_key = (
                        bill_payment_reference_no.lower(),
                        reference_account_name.lower()
                    )

                    if bp_reference_key in seen_bill_payment_refs_in_batch:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": (
                                f"Duplicate Bill Payment reference '{bill_payment_reference_no}' "
                                f"for account '{reference_account_name or 'N/A'}' found in upload."
                            ),
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    # Check existing bill payments from batch lookup
                    existing_bps_for_doc = existing_bill_payments.get(
                        bill_payment_reference_no, []
                    )
                    duplicate_found = False
                    normalized_account = reference_account_name.lower()
                    for existing_bp in existing_bps_for_doc:
                        existing_acct = str(
                            existing_bp.get("account_name") or ""
                        ).strip().lower()
                        existing_vendor = str(
                            existing_bp.get("vendor_name") or ""
                        ).strip().lower()
                        if (
                            not normalized_account or
                            normalized_account == existing_acct or
                            normalized_account == existing_vendor
                        ):
                            results["verification_failed"].append({
                                "doc_number": doc_number,
                                "reason": (
                                    f"Bill Payment with reference '{bill_payment_reference_no}' already exists "
                                    f"for account '{reference_account_name or 'N/A'}' in QuickBooks "
                                    f"(ID: {existing_bp.get('id')})."
                                ),
                                "line_items": len(doc_data["line_items"])
                            })
                            results["failed"] += 1
                            duplicate_found = True
                            break

                    if duplicate_found:
                        continue

                    seen_bill_payment_refs_in_batch.add(bp_reference_key)

                # ── Multicurrency handling ──────────────────────────────
                # input_currency_code = bank currency from the spreadsheet
                #   (the currency the bank actually paid in)
                # vendor_currency     = the vendor's currency in QB
                #   (QB requires BillPayment CurrencyRef to match this)
                # When they differ the spreadsheet exchange rate is for
                # the bank currency and CANNOT be used directly; we must
                # fetch the vendor-currency rate from QB instead.
                vendor_currency = vendor_ref.get("currency", "")
                currency_value = (
                    header.get("Currency")
                    or header.get("currency")
                    or header.get("currency_code")
                    or header.get("CurrencyRef")
                    or ""
                )
                input_currency_code = str(currency_value).strip().upper() if currency_value else ""

                # The spreadsheet exchange rate is always for the bank
                # currency → home currency conversion.
                bank_exchange_rate_value = self._extract_exchange_rate_value(header)
                parsed_bank_exchange_rate = qb_service._clean_numeric(bank_exchange_rate_value, 0)

                # effective_currency is what QB will record on the BillPayment
                effective_currency = vendor_currency or input_currency_code

                if effective_currency and input_currency_code and effective_currency != input_currency_code:
                    self.logger.warning(
                        f"Bill Payment '{doc_number}': Bank currency '{input_currency_code}' differs "
                        f"from vendor currency '{effective_currency}' in QuickBooks. "
                        f"Using vendor currency for CurrencyRef; will fetch its exchange rate from QB."
                    )

                # Track whether we converted the amount so metadata
                # can store both the original bank amount and the
                # converted vendor-currency amount.
                original_bank_amount = payment_amount
                converted_amount = None  # set when conversion happens
                effective_exchange_rate = None

                if effective_currency:
                    home_currency_upper = str(home_currency).strip().upper() if home_currency else ""

                    if not home_currency_upper or effective_currency != home_currency_upper:
                        # Foreign-currency transaction – determine the correct rate.
                        # Always prefer the rate from the spreadsheet if available.
                        if parsed_bank_exchange_rate and parsed_bank_exchange_rate > 0:
                            effective_exchange_rate = parsed_bank_exchange_rate
                            vendor_rate = parsed_bank_exchange_rate
                        else:
                            vendor_rate = qb_service.get_exchange_rate_sync(
                                effective_currency, as_of_date=txn_date
                            )
                            if vendor_rate and vendor_rate > 0:
                                effective_exchange_rate = vendor_rate
                            else:
                                vendor_rate = 1.0
                                effective_exchange_rate = None
                                self.logger.warning(
                                    f"Bill Payment '{doc_number}': No valid rate for '{effective_currency}'. "
                                    f"Omitting exchange rate to let QB natively default."
                                )

                        if (
                            vendor_currency
                            and input_currency_code
                            and vendor_currency != input_currency_code
                        ):
                            # Bank currency ≠ vendor currency: we need to convert the amount
                            # ── Convert TotalAmt from bank currency to
                            # vendor currency ──
                            # QB ExchangeRate = 1 foreign = X home.
                            # Step 1: bank amount → home amount
                            if input_currency_code == home_currency_upper:
                                home_amount = payment_amount  # already in home
                            else:
                                # Bank currency differs from home — fetch its
                                # actual rate from QB.  Do NOT reuse
                                # parsed_bank_exchange_rate here: it was already
                                # assigned to vendor_rate above and represents
                                # the vendor-currency rate, not the
                                # bank-currency rate.
                                bank_rate = qb_service.get_exchange_rate_sync(
                                    input_currency_code,
                                    as_of_date=txn_date,
                                ) or 1.0
                                home_amount = payment_amount * bank_rate

                            # Step 2: home amount → vendor currency
                            converted_amount = round(home_amount / vendor_rate, 2)
                            payment_amount = converted_amount

                            self.logger.info(
                                f"Bill Payment '{doc_number}': Converted bank amount "
                                f"{input_currency_code} {original_bank_amount} → "
                                f"{vendor_currency} {converted_amount} "
                                f"(vendor rate {vendor_rate}). "
                                f"Bank rate from spreadsheet was "
                                f"{parsed_bank_exchange_rate or 'N/A'}."
                            )

                # Queue for bill mapping popup
                pending_bill_payments_for_matching.append({
                    "doc_number": doc_number,
                    "reference_number": bill_payment_reference_no,
                    "vendor_name": vendor_ref["name"],
                    "vendor_id": vendor_ref["id"],
                    "total_amount": payment_amount,
                    "txn_date": txn_date,
                    "bank_account": bank_account_name,
                    "payment_method": mapped_payment_method_name,
                    "cheque_no": cheque_no,
                    "description": description,
                    "header": header,
                    "line_items": doc_data["line_items"],
                    # Multicurrency metadata
                    "currency": effective_currency or (
                        str(home_currency).strip().upper() if home_currency else ""
                    ),
                    "exchange_rate": effective_exchange_rate,
                    "bank_currency": input_currency_code,
                    "bank_exchange_rate": (
                        parsed_bank_exchange_rate if parsed_bank_exchange_rate > 0 else None
                    ),
                    "bank_amount": original_bank_amount,
                })

                pending_bill_payment_payload = {
                    "doc_number": doc_number,
                    "reference_number": bill_payment_reference_no,
                    "vendor_name": vendor_ref["name"],
                    "vendor_id": vendor_ref["id"],
                    "total_amount": payment_amount,
                    "txn_date": txn_date,
                    "bank_account": bank_account_name,
                    "payment_method": mapped_payment_method_name,
                    "cheque_no": cheque_no,
                    "description": description,
                    "header": header,
                    "line_items": doc_data["line_items"],
                    # Multicurrency metadata
                    "currency": effective_currency or (
                        str(home_currency).strip().upper() if home_currency else ""
                    ),
                    "exchange_rate": effective_exchange_rate,
                    "bank_currency": input_currency_code,
                    "bank_exchange_rate": (
                        parsed_bank_exchange_rate if parsed_bank_exchange_rate > 0 else None
                    ),
                    "bank_amount": original_bank_amount,
                }

                results["successful"] += 1
                results["success_details"].append({
                    "doc_number": doc_number,
                    "qb_id": "pending_bill_match",
                    "entity_type": "BillPayment",
                    "vendor_name": vendor_ref["name"],
                    "vendor_id": vendor_ref["id"],
                    "is_bill_payment": True,
                    "is_pending_match": True,
                    "total_amount": payment_amount,
                    "pending_bill_payment": pending_bill_payment_payload,
                    "batch_submitted": True,
                })

                self.logger.info(
                    f"✓ Bill Payment {doc_number} validated and queued "
                    f"(Vendor: {vendor_ref['name']}, Amount: {payment_amount})"
                )

            except Exception as e:
                self.logger.error(
                    f"Error validating bill payment {doc_number}: {str(e)}"
                )
                results["verification_failed"].append({
                    "doc_number": doc_number,
                    "reason": f"Validation error: {str(e)}",
                    "line_items": len(doc_data.get("line_items", []))
                })
                results["failed"] += 1

        # =============================================================================
        # PHASE 4a: Handle suspense bill payments (individual)
        # =============================================================================
        if suspense_bp_records:
            self.logger.info(
                f"Processing {len(suspense_bp_records)} suspense bill payment(s)..."
            )

            suspense_account = await qb_service.get_or_create_suspense_account()

            for doc_number, info in suspense_bp_records:
                try:
                    doc_data = info["doc_data"]
                    payment_amount = info["payment_amount"]
                    bill_payment_doc_no = info.get("bill_payment_doc_no", "")
                    effective_check_doc_no = info.get("effective_check_doc_no", "")
                    bill_payment_reference_no = info.get("bill_payment_reference_no", "")
                    header = info["header"]

                    bp_bank_name = (
                        header.get("Deposit to Account Ref") or
                        header.get("DepositToAccountRef") or
                        header.get("deposit_to_account") or
                        header.get("Bank Account") or
                        header.get("bank_account") or "Checking"
                    )

                    bank_account = bank_accounts_cache.get(bp_bank_name)
                    if not bank_account:
                        bank_account = await qb_service.verify_bank_account(bp_bank_name)
                    if not bank_account:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Cannot book to Suspense: Bank Account '{bp_bank_name}' not found",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    txn_date = info["txn_date"]
                    extracted_description = str(
                        info.get("description")
                        or header.get("Description")
                        or header.get("description")
                        or header.get("Memo")
                        or header.get("memo")
                        or ""
                    ).strip()
                    reference_for_check = effective_check_doc_no or doc_number
                    memo = extracted_description

                    qb_response = await qb_service.create_suspense_check(
                        amount=payment_amount,
                        bank_account_ref=bank_account,
                        suspense_account_ref=suspense_account,
                        txn_date=txn_date,
                        memo=memo,
                        doc_number=reference_for_check,
                        currency=(
                            header.get("Currency")
                            or header.get("currency")
                            or header.get("currency_code")
                            or header.get("CurrencyCode")
                            or header.get("CurrencyRef")
                        ),
                        exchange_rate=self._extract_exchange_rate_value(header)
                    )

                    if qb_response.get("success"):
                        results["successful"] += 1
                        results["qb_ids"].append(qb_response.get("qb_id"))
                        results["success_details"].append({
                            "doc_number": doc_number,
                            "qb_id": qb_response.get("qb_id"),
                            "qb_doc_number": qb_response.get("doc_number"),
                            "entity_type": "Check (Suspense)",
                            "line_items_count": 0,
                            "vendor_name": "N/A (Suspense - Unknown Vendor)",
                            "is_suspense": True,
                            "suspense_account": suspense_account["name"],
                            "bank_account": bank_account["name"]
                        })
                        self._persist_history(
                            session=session, user_id=user_id,
                            entity_type="Check", entity_id=qb_response.get("qb_id"),
                            status="success", response_data=qb_response
                        )
                    else:
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": doc_number,
                            "error": "Suspense check creation failed"
                        })
                except Exception as e:
                    self.logger.error(
                        f"Suspense bill payment failed for {doc_number}: {str(e)}"
                    )
                    results["failed"] += 1
                    results["errors"].append({"doc_number": doc_number, "error": str(e)})

        # =============================================================================
        # PHASE 4b: Handle account-based bill payments (individual)
        # =============================================================================
        if account_based_bp_records:
            self.logger.info(
                f"Processing {len(account_based_bp_records)} account-based bill payment(s)..."
            )

            for doc_number, info, resolved_account_ref in account_based_bp_records:
                try:
                    doc_data = info["doc_data"]
                    payment_amount = info["payment_amount"]
                    bill_payment_doc_no = info.get("bill_payment_doc_no", "")
                    effective_check_doc_no = info.get("effective_check_doc_no", "")
                    bill_payment_reference_no = info.get("bill_payment_reference_no", "")
                    header = info["header"]

                    bp_bank_name = (
                        header.get("Deposit to Account Ref") or
                        header.get("DepositToAccountRef") or
                        header.get("deposit_to_account") or
                        header.get("Bank Account") or
                        header.get("bank_account") or "Checking"
                    )

                    bank_account = bank_accounts_cache.get(bp_bank_name)
                    if not bank_account:
                        bank_account = await qb_service.verify_bank_account(bp_bank_name)
                    if not bank_account:
                        results["verification_failed"].append({
                            "doc_number": doc_number,
                            "reason": f"Bank Account '{bp_bank_name}' not found in QuickBooks",
                            "line_items": len(doc_data["line_items"])
                        })
                        results["failed"] += 1
                        continue

                    txn_date = info["txn_date"]
                    extracted_description = str(
                        info.get("description")
                        or header.get("Description")
                        or header.get("description")
                        or header.get("Memo")
                        or header.get("memo")
                        or ""
                    ).strip()
                    reference_for_check = effective_check_doc_no or doc_number
                    memo = extracted_description

                    qb_response = await qb_service.create_suspense_check(
                        amount=payment_amount,
                        bank_account_ref=bank_account,
                        suspense_account_ref=resolved_account_ref,
                        txn_date=txn_date,
                        memo=memo,
                        doc_number=reference_for_check,
                        currency=(
                            header.get("Currency")
                            or header.get("currency")
                            or header.get("currency_code")
                            or header.get("CurrencyCode")
                            or header.get("CurrencyRef")
                        ),
                        exchange_rate=self._extract_exchange_rate_value(header),
                        payment_type="Cash"
                    )

                    if qb_response.get("success"):
                        results["successful"] += 1
                        results["qb_ids"].append(qb_response.get("qb_id"))
                        results["success_details"].append({
                            "doc_number": doc_number,
                            "qb_id": qb_response.get("qb_id"),
                            "qb_doc_number": qb_response.get("doc_number"),
                            "entity_type": "Expense (Account-based)",
                            "line_items_count": 0,
                            "vendor_name": "N/A (No Vendor)",
                            "is_suspense": False,
                            "expense_account": resolved_account_ref["name"],
                            "bank_account": bank_account["name"]
                        })
                        self._persist_history(
                            session=session, user_id=user_id,
                            entity_type="Check", entity_id=qb_response.get("qb_id"),
                            status="success", response_data=qb_response
                        )
                    else:
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": doc_number,
                            "error": "Account-based check creation failed"
                        })
                except Exception as e:
                    self.logger.error(
                        f"Account-based bill payment failed for {doc_number}: {str(e)}"
                    )
                    results["failed"] += 1
                    results["errors"].append({"doc_number": doc_number, "error": str(e)})

        # Build detailed user-facing messages for Bill Payment submission results.
        def _bill_payment_context(doc_number: str) -> str:
            info = record_infos.get(doc_number, {}) if doc_number else {}
            reference_no = str(info.get("bill_payment_reference_no") or "").strip() or "N/A"
            effective_doc_no = str(info.get("effective_check_doc_no") or "").strip() or "N/A"
            account_name = str(info.get("account_input") or "").strip() or "N/A"
            bank_name = str(info.get("bank_account_name") or "").strip() or "N/A"
            amount_value = info.get("payment_amount")
            try:
                amount_text = f"{float(amount_value):.2f}"
            except (TypeError, ValueError):
                amount_text = "N/A"
            return (
                f"Doc: {doc_number or 'N/A'}, Ref: {reference_no}, EffectiveDoc: {effective_doc_no}, "
                f"Account: {account_name}, Bank: {bank_name}, Amount: {amount_text}"
            )

        for detail in results.get("success_details", []):
            doc_number = str(detail.get("doc_number") or "")
            context = _bill_payment_context(doc_number)
            if detail.get("is_pending_match"):
                detail["message"] = (
                    f"Bill Payment validated and queued for bill mapping. "
                    f"Vendor: {detail.get('vendor_name', 'Unknown Vendor')}. {context}"
                )
            elif detail.get("is_suspense"):
                detail["message"] = (
                    f"Bill Payment posted to Suspense successfully. "
                    f"QB ID: {detail.get('qb_id', 'N/A')}. {context}"
                )
            elif detail.get("entity_type") == "Check (Account-based)":
                detail["message"] = (
                    f"Bill Payment posted as account-based Check successfully. "
                    f"QB ID: {detail.get('qb_id', 'N/A')}, Expense Account: {detail.get('expense_account', 'N/A')}. {context}"
                )

        for item in results.get("errors", []):
            doc_number = str(item.get("doc_number") or "")
            base_error = item.get("error", "Unknown error")
            item["message"] = f"{base_error} [{_bill_payment_context(doc_number)}]"

        for item in results.get("verification_failed", []):
            doc_number = str(item.get("doc_number") or "")
            base_reason = item.get("reason", "Verification failed")
            item["message"] = f"{base_reason} [{_bill_payment_context(doc_number)}]"

        self.logger.info(f"")
        self.logger.info(f"BATCH BILL PAYMENT VALIDATION COMPLETE:")
        self.logger.info(f"  - Total records: {len(grouped_records)}")
        self.logger.info(f"  - Queued for bill mapping: {len(pending_bill_payments_for_matching)}")
        self.logger.info(f"  - Suspense checks: {len(suspense_bp_records)}")
        self.logger.info(f"  - Account-based checks: {len(account_based_bp_records)}")
        self.logger.info(f"{'='*70}")
