"""
Extraction Service
==================
Handles secure file ingestion and spreadsheet extraction workflows.

Implements: FR-001 to FR-010, LLR-001 to LLR-010, NFR-005, NFR-009.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import aiofiles
import pandas as pd
from fastapi import UploadFile

from src.config import Config
from src.config import BASE_DIR
from src.controller.logger_service import LoggerService
from src.model import ColumnMapping


_SPREADSHEET_EXTENSIONS = {"xlsx", "xls", "csv"}
_BINARY_EXTENSIONS = {"pdf", "jpg", "jpeg", "png"}


@dataclass
class ExtractionResult:
    """Normalized extraction response."""

    document_name: str
    document_type: str
    stored_path: str
    row_count: int
    columns: List[str]
    data: List[Dict]
    preview: List[Dict]
    status: str = "ready"
    message: Optional[str] = None

    def to_dict(self) -> Dict:
        """Serialize to dictionary for JSON responses."""
        payload = asdict(self)
        # Hide absolute paths for security
        payload["stored_path"] = str(Path(self.stored_path).name)
        return payload


class ExtractionService:
    """File validation and data extraction pipeline."""

    chunk_size = 1024 * 1024

    def __init__(self, temp_folder: Optional[Path] = None) -> None:
        self._logger = LoggerService()
        self._temp_folder = Path(temp_folder or Config.TEMP_UPLOAD_FOLDER)
        self._temp_folder.mkdir(parents=True, exist_ok=True)

    async def persist_upload(self, upload: UploadFile, transaction_type: str = "sales") -> Path:
        """Validate and persist an uploaded document."""
        self._validate_filename(upload.filename)
        self._validate_size(upload)

        sanitized = self._sanitize_filename(upload.filename)
        extension = upload.filename.split(".")[-1].lower()
        
        # Determine storage location based on file type
        if extension in _SPREADSHEET_EXTENSIONS:
            # Spreadsheets go to temp folder for extraction
            unique_name = f"{datetime.utcnow():%Y%m%d%H%M%S}_{uuid.uuid4().hex}_{sanitized}"
            destination = self._temp_folder / unique_name
        else:
            # Non-spreadsheet files (attachments) go to uploaded_files folder
            uploaded_files_folder = BASE_DIR / "uploaded_files"
            uploaded_files_folder.mkdir(parents=True, exist_ok=True)
            unique_name = f"{datetime.utcnow():%Y%m%d%H%M%S}_{sanitized}"
            destination = uploaded_files_folder / unique_name

        await upload.seek(0)
        async with aiofiles.open(destination, "wb") as buffer:
            while True:
                chunk = await upload.read(self.chunk_size)
                if not chunk:
                    break
                await buffer.write(chunk)

        await upload.seek(0)
        self._logger.info(
            "Stored upload",
            uploaded_file=upload.filename,
            destination=str(destination),
            transaction_type=transaction_type,
        )
        return destination

    def extract(
        self,
        file_path: Path,
        *,
        mappings: Sequence[ColumnMapping] | None = None,
        transaction_type: str = "sales",
    ) -> ExtractionResult:
        """Extract normalized data based on file type."""
        try:
            extension = file_path.suffix.lower().lstrip(".")
            document_type = self._resolve_document_type(extension)

            if extension in _SPREADSHEET_EXTENSIONS:
                rows, columns, preview = self._extract_spreadsheet(file_path, mappings)
                message = f"Spreadsheet parsed successfully for {transaction_type}."
                
                # Print extracted data to terminal
                try:
                    print(f"\n{'='*80}")
                    print(f"EXTRACTED DATA FROM: {file_path.name}")
                    print(f"Transaction Type: {transaction_type.upper()}")
                    print(f"Document Type: {document_type}")
                    print(f"{'='*80}")
                    print(f"\nCOLUMNS ({len(columns)} total):")
                    print(f"   {', '.join(columns)}")
                    print(f"\nROWS ({len(rows)} total):\n")
                    
                    # Print data in a formatted table
                    if rows:
                        # Print first 5 rows as sample
                        for idx, row in enumerate(rows[:5], 1):
                            print(f"   Row {idx}:")
                            for key, value in row.items():
                                print(f"      {key}: {value}")
                            print()
                        
                        if len(rows) > 5:
                            print(f"   ... and {len(rows) - 5} more rows\n")
                    else:
                        print("   (No data extracted)\n")
                    
                    print(f"{'='*80}\n")
                except Exception as print_error:
                    self._logger.warning(f"Failed to print extraction data: {print_error}")
            else:
                rows, columns, preview = [], [], []
                message = f"Attachment saved to uploaded_files folder."
                
                try:
                    print(f"\nATTACHMENT SAVED: {file_path.name}")
                    print(f"   Location: {file_path}")
                    print(f"   Transaction Type: {transaction_type.upper()}\n")
                except Exception as print_error:
                    self._logger.warning(f"Failed to print attachment info: {print_error}")

            return ExtractionResult(
                document_name=file_path.name,
                document_type=document_type,
                stored_path=str(file_path),
                row_count=len(rows),
                columns=columns,
                data=rows,
                preview=preview,
                status="ready",
                message=message,
            )
        except Exception as e:
            self._logger.error(f"Extraction failed for {file_path}: {str(e)}")
            import traceback
            self._logger.error(traceback.format_exc())
            raise

    # ---------------------------------------------------------------------#
    # Helpers
    # ---------------------------------------------------------------------#
    def _extract_spreadsheet(
        self,
        file_path: Path,
        mappings: Sequence[ColumnMapping] | None,
    ) -> Tuple[List[Dict], List[str], List[Dict]]:
        """Parse CSV/XLSX content into normalized dictionaries."""
        if file_path.suffix.lower() == ".csv":
            # Try multiple encodings for CSV files
            encodings = ['utf-8', 'utf-8-sig', 'latin-1', 'cp1252', 'iso-8859-1']
            dataframe = None
            last_error = None
            
            for encoding in encodings:
                try:
                    dataframe = pd.read_csv(file_path, encoding=encoding)
                    self._logger.info(f"Successfully read CSV with {encoding} encoding")
                    break
                except UnicodeDecodeError as e:
                    last_error = e
                    continue
                except Exception as e:
                    last_error = e
                    continue
            
            if dataframe is None:
                raise ValueError(f"Failed to read CSV file with any supported encoding. Last error: {last_error}")
        else:
            dataframe = pd.read_excel(file_path)

        # 1. Strip column names first
        dataframe.columns = [str(col).strip() for col in dataframe.columns]
        
        # 2. Rename columns to standard mapped names
        dataframe = self._rename_columns(dataframe, mappings)

        # 3. Detect explicitly named date fields and enforce robust parsing
        for col in dataframe.columns:
            col_lower = str(col).lower()
            if "date" in col_lower or col in ["TxnDate", "ServiceDate"]:
                try:
                    # Use format='mixed' to cleanly handle a mix of datetime objects and strings
                    # without needing string manipulations that break valid ISO dates.
                    dataframe[col] = pd.to_datetime(
                        dataframe[col],
                        format="mixed",
                        dayfirst=True,
                        errors="coerce"
                    )
                    self._logger.info(f"Successfully parsed column '{col}' as native datetime")
                except Exception as eval_err:
                    self._logger.warning(f"Failed to parse datetime for column '{col}': {eval_err}")

        # 4. Fill NaNs (using empty string for text, but keeping NaT for dates and replacing with None)
        for col in dataframe.columns:
            if not pd.api.types.is_datetime64_any_dtype(dataframe[col]):
                # Safe to fill strings/numbers with ""
                dataframe[col] = dataframe[col].fillna("")
            else:
                # Replace invalid/missing parses (NaT) with proper Python None
                dataframe[col] = dataframe[col].replace({pd.NaT: None})

        ordered_columns = list(dataframe.columns)
        rows = dataframe.to_dict(orient="records")
        preview = rows[:10]
        return rows, ordered_columns, preview

    def _clean_dataframe(self, dataframe: pd.DataFrame) -> pd.DataFrame:
        """Trim column names and normalize values."""
        dataframe.columns = [str(col).strip() for col in dataframe.columns]
        dataframe = dataframe.fillna("")
        return dataframe

    def _rename_columns(
        self,
        dataframe: pd.DataFrame,
        mappings: Sequence[ColumnMapping] | None,
    ) -> pd.DataFrame:
        """Rename columns based on mapping configuration."""
        if not mappings:
            return dataframe

        rename_index: Dict[str, str] = {}
        for mapping in mappings:
            try:
                candidates: Iterable[str] = json.loads(mapping.source_patterns)
            except Exception:
                candidates = []
            for candidate in candidates:
                rename_index[candidate.strip().lower()] = mapping.target_field

        rename_map = {}
        for column in dataframe.columns:
            normalized = rename_index.get(column.strip().lower())
            if normalized:
                rename_map[column] = normalized

        dataframe = dataframe.rename(columns=rename_map)
        return dataframe

    def _validate_filename(self, filename: Optional[str]) -> None:
        if not filename:
            raise ValueError("Uploaded file must have a filename.")
        extension = filename.split(".")[-1].lower()
        if extension not in Config.ALLOWED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file extension '{extension}'. Allowed: {Config.ALLOWED_EXTENSIONS}"
            )

    def _validate_size(self, upload: UploadFile) -> None:
        upload.file.seek(0, os.SEEK_END)
        size = upload.file.tell()
        upload.file.seek(0)

        if size > Config.MAX_FILE_SIZE_BYTES:
            raise ValueError(
                f"File exceeds maximum size of {Config.MAX_FILE_SIZE_MB} MB."
            )

    def _sanitize_filename(self, filename: str) -> str:
        name = Path(filename).name
        return re.sub(r"[^A-Za-z0-9_.-]", "_", name)

    def _resolve_document_type(self, extension: str) -> str:
        if extension in _SPREADSHEET_EXTENSIONS:
            return "spreadsheet"
        if extension in _BINARY_EXTENSIONS:
            return "binary"
        return "unknown"
