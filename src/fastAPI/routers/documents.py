"""
Documents Router
================
Handles upload, validation, and extraction endpoints.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Dict, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.controller import ExtractionService, LoggerService
from src.fastAPI.dependencies import (
    get_db_session,
    get_extraction_service,
    get_logger_service,
)
from src.model import ColumnMapping

router = APIRouter(prefix="/documents", tags=["Documents"])


class MappingResponse(BaseModel):
    target_field: str
    patterns: List[str]
    data_type: str
    field_category: str | None
    required: bool


class DocumentSummary(BaseModel):
    document_name: str
    document_type: str
    reference: str = Field(..., description="Temporary storage reference")
    row_count: int
    columns: List[str]
    data: List[Dict]
    preview: List[Dict]
    message: str | None = None


class DocumentUploadResponse(BaseModel):
    batch_id: str
    document_type: str
    total_files: int
    documents: List[DocumentSummary]
    received_at: datetime


@router.get("/health", tags=["Health"])
def health_check() -> Dict[str, str]:
    return {"status": "ok", "service": "documents"}


@router.get("/mappings", response_model=List[MappingResponse])
def list_column_mappings(
    session: Session = Depends(get_db_session),
) -> List[MappingResponse]:
    mappings = (
        session.query(ColumnMapping)
        .order_by(ColumnMapping.field_category, ColumnMapping.display_order)
        .all()
    )
    return [
        MappingResponse(
            target_field=mapping.target_field,
            patterns=_safe_json_list(mapping.source_patterns),
            data_type=mapping.data_type,
            field_category=mapping.field_category,
            required=mapping.is_required,
        )
        for mapping in mappings
    ]


@router.post("/upload", response_model=DocumentUploadResponse)
async def upload_documents(
    *,
    files: List[UploadFile] = File(...),
    document_type: str = Form("invoice"),
    transaction_type: str = Form("sales"),
    session: Session = Depends(get_db_session),
    extraction_service: ExtractionService = Depends(get_extraction_service),
    logger: LoggerService = Depends(get_logger_service),
) -> DocumentUploadResponse:
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required.")

    logger.info(f"\n{'='*80}")
    logger.info(f"UPLOAD STARTED - Transaction Type: {transaction_type.upper()} ({document_type})")
    logger.info(f"{'='*80}")

    mappings = (
        session.query(ColumnMapping)
        .order_by(ColumnMapping.field_category, ColumnMapping.display_order)
        .all()
    )
    batch_id = str(uuid.uuid4())
    documents: List[DocumentSummary] = []

    for upload in files:
        try:
            stored_path = await extraction_service.persist_upload(upload, transaction_type=transaction_type)
            result = extraction_service.extract(
                stored_path, 
                mappings=mappings,
                transaction_type=transaction_type
            )

            # Only include spreadsheet files in the extracted data preview
            # Binary files (PDFs, images) are saved as attachments and don't have extractable data
            if result.document_type == "spreadsheet":
                documents.append(
                    DocumentSummary(
                        document_name=result.document_name,
                        document_type=result.document_type,
                        reference=result.stored_path,
                        row_count=result.row_count,
                        columns=result.columns,
                        data=result.data,
                        preview=result.preview,
                        message=result.message,
                    )
                )
            else:
                # Log attachment files but don't include in response
                logger.info(f"Attachment file saved: {result.document_name} ({result.document_type})")
                
        except ValueError as exc:
            logger.warning("Upload validation failed", error=str(exc))
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # pragma: no cover - defensive
            import traceback
            logger.error(f"Unexpected extraction error: {str(exc)}")
            logger.error(f"Traceback: {traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=f"Extraction failed: {str(exc)}") from exc

    logger.info(f"\n{'='*80}")
    logger.info(f"UPLOAD COMPLETED - Processed {len(files)} files ({len(documents)} spreadsheets, {len(files) - len(documents)} attachments)")
    logger.info(f"{'='*80}\n")

    response = DocumentUploadResponse(
        batch_id=batch_id,
        document_type=document_type,
        total_files=len(documents),
        documents=documents,
        received_at=datetime.now(timezone.utc),
    )
    return response


def _safe_json_list(raw_value: str | None) -> List[str]:
    if not raw_value:
        return []
    try:
        import json

        data = json.loads(raw_value)
        return [str(value) for value in data]
    except Exception:
        return [raw_value]
