"""
QuickBooks Router
=================
OAuth2 handshake and submission endpoints.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.controller import AuthService, LoggerService, SubmissionService
from src.controller.quickbooks_service import QuickBooksService
from src.fastAPI.dependencies import (
    get_auth_service,
    get_auth_service_required,
    get_db_session,
    get_logger_service,
    get_submission_service,
)

router = APIRouter(prefix="/quickbooks", tags=["QuickBooks"])


class AuthorizationResponse(BaseModel):
    authorization_url: str
    state: str
    expires_at: str


class TokenStatusResponse(BaseModel):
    has_token: bool
    expires_at: Optional[datetime]
    realm_id: Optional[str]
    scope: Optional[str]


class SubmissionDocument(BaseModel):
    document_name: str
    document_type: str = "spreadsheet"
    data: List[Dict[str, Any]] = Field(default_factory=list)
    preview: List[Dict[str, Any]] = Field(default_factory=list)
    message: Optional[str] = None


class SubmissionRequest(BaseModel):
    documents: List[SubmissionDocument]
    entity_type: str = Field(default="Invoice", pattern="^(Invoice|Bill|CreditMemo|JournalEntry|SalesReceipt|BillPayment)$")


class SubmissionResponse(BaseModel):
    batch_id: str
    status: str
    total_items: int
    successful_items: int
    failed_items: int
    details: List[Dict[str, Any]]
    pending_payments: Optional[List[Dict[str, Any]]] = None
    pending_bill_payments: Optional[List[Dict[str, Any]]] = None


class CreateCustomerRequest(BaseModel):
    """Request model for creating a new customer in QuickBooks."""
    DisplayName: str = Field(..., description="Customer display name (required)")
    GivenName: Optional[str] = Field(None, description="First name")
    MiddleName: Optional[str] = Field(None, description="Middle name")
    FamilyName: Optional[str] = Field(None, description="Last name")
    Suffix: Optional[str] = Field(None, description="Name suffix")
    Title: Optional[str] = Field(None, description="Title (Mr., Ms., etc.)")
    CompanyName: Optional[str] = Field(None, description="Company name")
    PrimaryEmailAddr: Optional[str] = Field(None, description="Primary email address")
    PrimaryPhone: Optional[str] = Field(None, description="Primary phone number")
    Mobile: Optional[str] = Field(None, description="Mobile phone number")
    Fax: Optional[str] = Field(None, description="Fax number")
    WebAddr: Optional[str] = Field(None, description="Website URL")
    Notes: Optional[str] = Field(None, description="Customer notes")
    ResaleNum: Optional[str] = Field(None, description="Tax Registration Number (TRN)")
    # Address fields
    BillAddr_Line1: Optional[str] = Field(None, description="Billing address line 1")
    BillAddr_Line2: Optional[str] = Field(None, description="Billing address line 2")
    BillAddr_City: Optional[str] = Field(None, description="Billing city")
    BillAddr_CountrySubDivisionCode: Optional[str] = Field(None, description="Billing state/province")
    BillAddr_PostalCode: Optional[str] = Field(None, description="Billing postal code")
    BillAddr_Country: Optional[str] = Field(None, description="Billing country")


class CreateVendorRequest(BaseModel):
    """Request model for creating a new vendor in QuickBooks."""
    DisplayName: str = Field(..., description="Vendor display name (required)")
    GivenName: Optional[str] = Field(None, description="First name")
    FamilyName: Optional[str] = Field(None, description="Last name")
    CompanyName: Optional[str] = Field(None, description="Company name")
    PrimaryEmailAddr: Optional[str] = Field(None, description="Primary email address")
    PrimaryPhone: Optional[str] = Field(None, description="Primary phone number")
    CurrencyRef: Optional[str] = Field(None, description="Currency code (e.g., USD, EUR, AED)")
    # Address fields
    BillAddr_Line1: Optional[str] = Field(None, description="Billing address line 1")
    BillAddr_Line2: Optional[str] = Field(None, description="Billing address line 2")
    BillAddr_City: Optional[str] = Field(None, description="Billing city")
    BillAddr_CountrySubDivisionCode: Optional[str] = Field(None, description="Billing state/province")
    BillAddr_PostalCode: Optional[str] = Field(None, description="Billing postal code")
    BillAddr_Country: Optional[str] = Field(None, description="Billing country")


@router.get("/authorize", response_model=AuthorizationResponse)
def authorize(
    request: Request,
    session: Session = Depends(get_db_session),
    logger: LoggerService = Depends(get_logger_service),
) -> AuthorizationResponse:
    """Generate QuickBooks authorization URL."""
    try:
        from src.config import Config
        from src.controller import UserAuthService
        
        logger.info(f"Generating authorization URL with redirect URI: {Config.QB_REDIRECT_URI}")
        
        # Get current user from session cookie
        session_token = request.cookies.get("session_token")
        user_id = None
        
        if session_token:
            user_auth_service = UserAuthService(session)
            user = user_auth_service.validate_session(session_token)
            if user:
                user_id = user.id
                logger.info(f"User {user.username} (ID: {user_id}) initiating QB authorization")
        
        auth_service = AuthService(session, user_id=user_id)
        payload = auth_service.generate_authorization_url(user_id=user_id)
        
        # Ensure the state is committed to the database before returning
        session.commit()
        
        logger.info(f"Generated authorization URL: {payload.get('authorization_url')[:100]}...")
        return AuthorizationResponse(**payload)
    except Exception as e:
        session.rollback()
        logger.error(f"Error generating authorization URL: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to generate authorization URL: {str(e)}")


@router.get("/callback")
def callback(
    *,
    code: str,
    state: str,
    realmId: str,
    session: Session = Depends(get_db_session),
    logger: LoggerService = Depends(get_logger_service),
) -> RedirectResponse:
    """Handle QuickBooks OAuth callback and redirect to application."""
    try:
        from src.controller import UserAuthService
        from src.model import OAuthState, UserSession
        
        logger.info(f"Received callback with state: {state}, realmId: {realmId}")
        
        # Get the OAuth state to retrieve user_id
        oauth_state = session.query(OAuthState).filter(
            OAuthState.state == state,
            OAuthState.is_used == False
        ).first()
        
        # Create user-scoped AuthService using the user_id from OAuth state
        callback_user_id = oauth_state.user_id if oauth_state else None
        auth_service = AuthService(session, user_id=callback_user_id)
        token = auth_service.handle_callback(code=code, state=state, realm_id=realmId, user_id=callback_user_id)
        logger.info(f"Successfully stored tokens for realm: {realmId}")
        
        # Create redirect response
        response = RedirectResponse(
            url=f"/?auth=success&realm_id={realmId}&expires_at={token.expires_at.isoformat()}",
            status_code=303
        )
        
        # If we have a user_id from the OAuth state, restore their session cookie
        if oauth_state and oauth_state.user_id:
            logger.info(f"Restoring session for user_id: {oauth_state.user_id}")
            
            # Find an active session for this user
            user_session = session.query(UserSession).filter(
                UserSession.user_id == oauth_state.user_id,
                UserSession.is_active == True,
                UserSession.expires_at > datetime.utcnow()
            ).order_by(UserSession.last_activity_at.desc()).first()
            
            if user_session:
                # Set the session cookie - secure flag based on environment
                from src.config import Config
                is_production = Config.APP_ENV == "production"
                
                response.set_cookie(
                    key="session_token",
                    value=user_session.session_token,
                    httponly=True,
                    max_age=24 * 60 * 60,  # 24 hours
                    samesite="none" if is_production else "lax",  # 'none' required for cross-site in production
                    secure=is_production,  # True in production with HTTPS
                )
                logger.info(f"Session cookie restored for user_id: {oauth_state.user_id} (secure={is_production})")
        
        return response
        
    except ValueError as e:
        logger.error(f"State validation error: {str(e)}")
        # Redirect with error message
        return RedirectResponse(
            url=f"/?auth=error&message={str(e)}",
            status_code=303
        )
    except Exception as e:
        logger.error(f"Callback error: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        # Redirect with error message
        return RedirectResponse(
            url=f"/?auth=error&message=Failed to complete authorization",
            status_code=303
        )


@router.get("/token", response_model=TokenStatusResponse)
def token_status(
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> TokenStatusResponse:
    token = auth_service.get_active_token()
    if not token:
        logger.warning("Token status check: No active token found")
        return TokenStatusResponse(has_token=False, expires_at=None, realm_id=None, scope=None)
    
    # Log token details for debugging
    logger.info(f"Token status check: has_token=True, realm_id={token.realm_id}, expires_at={token.expires_at}")
    
    # Return expires_at as UTC ISO string with 'Z' suffix for proper JS parsing
    return TokenStatusResponse(
        has_token=True,
        expires_at=token.expires_at,
        realm_id=token.realm_id,
        scope=token.scope,
    )


@router.post("/refresh", response_model=TokenStatusResponse)
def refresh_token(
    auth_service: AuthService = Depends(get_auth_service),
) -> TokenStatusResponse:
    token = auth_service.refresh_active_token()
    if not token:
        raise HTTPException(status_code=400, detail="No token available to refresh.")
    return TokenStatusResponse(
        has_token=True,
        expires_at=token.expires_at,
        realm_id=token.realm_id,
        scope=token.scope,
    )


@router.post("/disconnect")
def disconnect_quickbooks(
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """Disconnect from QuickBooks by deactivating all tokens."""
    try:
        deleted_count = auth_service.deactivate_all_tokens()
        logger.info(f"QuickBooks disconnected - deactivated {deleted_count} token(s)")
        
        return {
            "message": "Successfully disconnected from QuickBooks",
            "deactivated_tokens": deleted_count
        }
    except Exception as e:
        logger.error(f"Disconnect error: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to disconnect: {str(e)}"
        )


@router.post("/cleanup-tokens")
def cleanup_tokens(
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """Remove all tokens except the last one and encrypt it if needed."""
    try:
        result = auth_service.cleanup_and_encrypt_tokens()
        logger.info(f"Token cleanup complete: {result}")
        return {
            "success": True,
            "deleted_count": result["deleted"],
            "encrypted": result["encrypted"],
            "remaining_token_id": result["remaining_token_id"],
            "message": result["message"]
        }
    except Exception as e:
        logger.error(f"Token cleanup error: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to cleanup tokens: {str(e)}"
        )


@router.get("/company")
async def get_company_info(
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """Get company information from QuickBooks."""
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        # Get decrypted access token
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token. Please disconnect and reconnect to QuickBooks."
            )
        
        logger.info(f"Using access token for company info (length: {len(access_token)})")
        
        # Create QuickBooks service
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        # Fetch company info
        company_info = await qb_service.get_company_info()
        logger.info(f"Retrieved company info for: {company_info.get('company_name')}")
        
        return {
            "success": True,
            "company": company_info
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get company info: {str(e)}", exc_info=True)
        import traceback
        logger.error(f"Full traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to retrieve company information: {str(e)}"
        )


@router.post("/customer")
async def create_customer(
    payload: CreateCustomerRequest,
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """Create a new customer in QuickBooks."""
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        # Get decrypted access token
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token. Please disconnect and reconnect to QuickBooks."
            )
        
        # Create QuickBooks service
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        # Build customer data from request
        customer_data = {
            "DisplayName": payload.DisplayName,
        }
        
        # Optional fields
        if payload.GivenName:
            customer_data["GivenName"] = payload.GivenName
        if payload.MiddleName:
            customer_data["MiddleName"] = payload.MiddleName
        if payload.FamilyName:
            customer_data["FamilyName"] = payload.FamilyName
        if payload.Suffix:
            customer_data["Suffix"] = payload.Suffix
        if payload.Title:
            customer_data["Title"] = payload.Title
        if payload.CompanyName:
            customer_data["CompanyName"] = payload.CompanyName
        if payload.PrimaryEmailAddr:
            customer_data["PrimaryEmailAddr"] = payload.PrimaryEmailAddr
        if payload.PrimaryPhone:
            customer_data["PrimaryPhone"] = payload.PrimaryPhone
        if payload.Mobile:
            customer_data["Mobile"] = payload.Mobile
        if payload.Fax:
            customer_data["Fax"] = payload.Fax
        if payload.WebAddr:
            customer_data["WebAddr"] = payload.WebAddr
        if payload.Notes:
            customer_data["Notes"] = payload.Notes
        if payload.ResaleNum:
            customer_data["ResaleNum"] = payload.ResaleNum
        
        # Build billing address if any address field is provided
        bill_addr = {}
        if payload.BillAddr_Line1:
            bill_addr["Line1"] = payload.BillAddr_Line1
        if payload.BillAddr_Line2:
            bill_addr["Line2"] = payload.BillAddr_Line2
        if payload.BillAddr_City:
            bill_addr["City"] = payload.BillAddr_City
        if payload.BillAddr_CountrySubDivisionCode:
            bill_addr["CountrySubDivisionCode"] = payload.BillAddr_CountrySubDivisionCode
        if payload.BillAddr_PostalCode:
            bill_addr["PostalCode"] = payload.BillAddr_PostalCode
        if payload.BillAddr_Country:
            bill_addr["Country"] = payload.BillAddr_Country
        
        if bill_addr:
            customer_data["BillAddr"] = bill_addr
        
        logger.info(f"Creating customer: {payload.DisplayName}")
        
        # Create customer
        result = await qb_service.create_customer(customer_data)
        
        logger.info(f"Created customer: {result.get('name')} (ID: {result.get('id')})")
        
        return {
            "success": True,
            "customer": result
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create customer: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create customer: {str(e)}"
        )


@router.post("/vendor")
async def create_vendor(
    payload: CreateVendorRequest,
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """Create a new vendor in QuickBooks."""
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        # Get decrypted access token
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token. Please disconnect and reconnect to QuickBooks."
            )
        
        # Create QuickBooks service
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        # Build vendor data from request
        vendor_data = {
            "DisplayName": payload.DisplayName,
        }
        
        # Optional fields
        if payload.GivenName:
            vendor_data["GivenName"] = payload.GivenName
        if payload.FamilyName:
            vendor_data["FamilyName"] = payload.FamilyName
        if payload.CompanyName:
            vendor_data["CompanyName"] = payload.CompanyName
        if payload.PrimaryEmailAddr:
            vendor_data["PrimaryEmailAddr"] = payload.PrimaryEmailAddr
        if payload.PrimaryPhone:
            vendor_data["PrimaryPhone"] = payload.PrimaryPhone
        if payload.CurrencyRef:
            vendor_data["CurrencyRef"] = payload.CurrencyRef
        
        # Build billing address if any address field is provided
        bill_addr = {}
        if payload.BillAddr_Line1:
            bill_addr["Line1"] = payload.BillAddr_Line1
        if payload.BillAddr_Line2:
            bill_addr["Line2"] = payload.BillAddr_Line2
        if payload.BillAddr_City:
            bill_addr["City"] = payload.BillAddr_City
        if payload.BillAddr_CountrySubDivisionCode:
            bill_addr["CountrySubDivisionCode"] = payload.BillAddr_CountrySubDivisionCode
        if payload.BillAddr_PostalCode:
            bill_addr["PostalCode"] = payload.BillAddr_PostalCode
        if payload.BillAddr_Country:
            bill_addr["Country"] = payload.BillAddr_Country
        
        if bill_addr:
            vendor_data["BillAddr"] = bill_addr
        
        logger.info(f"Creating vendor: {payload.DisplayName}")
        
        # Create vendor
        result = await qb_service.create_vendor(vendor_data)
        
        logger.info(f"Created vendor: {result.get('name')} (ID: {result.get('id')})")
        
        return {
            "success": True,
            "vendor": result
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create vendor: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create vendor: {str(e)}"
        )


@router.post("/submit", response_model=SubmissionResponse)
async def submit_documents(
    payload: SubmissionRequest,
    request: Request,
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    submission_service: SubmissionService = Depends(get_submission_service),
    logger: LoggerService = Depends(get_logger_service),
) -> SubmissionResponse:
    token = auth_service.get_active_token()
    if not token:
        raise HTTPException(
            status_code=400,
            detail="Authorize QuickBooks before submitting records.",
        )

    try:
        # Extract all data from documents
        all_data = []
        logger.info(f"Processing {len(payload.documents)} documents for submission")
        
        for doc in payload.documents:
            logger.info(f"Document: {doc.document_name}, type: {doc.document_type}, data rows: {len(doc.data) if doc.data else 0}")
            if doc.document_type == 'spreadsheet' and doc.data:
                all_data.extend(doc.data)
        
        logger.info(f"Total data rows extracted: {len(all_data)}")
        
        if not all_data:
            raise HTTPException(
                status_code=400,
                detail="No data to submit"
            )
        
        # Log sample data
        if all_data:
            import json
            logger.info(f"Sample data keys: {list(all_data[0].keys()) if all_data else 'None'}")
            logger.info(f"Total rows for submission: {len(all_data)}")
        
        # Get decrypted access token
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token. Please disconnect and reconnect to QuickBooks."
            )
        
        logger.info(f"Calling submission_service.submit with {len(all_data)} records")
        
        # Get the authenticated user's ID from the auth_service
        submit_user_id = auth_service.user_id or token.user_id
        
        # Submit to QuickBooks
        result = await submission_service.submit(
            user_id=submit_user_id,
            realm_id=token.realm_id,
            access_token=access_token,
            extracted_data=all_data,
            entity_type=payload.entity_type,
            session=session,
        )
        
        # Format response
        response_data = SubmissionResponse(
            batch_id="batch_" + str(int(datetime.now().timestamp())),
            status="completed" if result["failed"] == 0 else "partial",
            total_items=result["total"],
            successful_items=result["successful"],
            failed_items=result["failed"],
            details=[
                {
                    "status": "success",
                    "message": detail.get("message") or _format_success_message(detail, payload.entity_type),
                    "document_name": detail.get("doc_number", "Unknown"),
                    "is_pending_match": detail.get("is_pending_match", False),
                    "pending_bill_payment": detail.get("pending_bill_payment"),
                }
                for detail in result.get("success_details", [])
            ] + [
                {
                    "status": "error",
                    "message": error.get("message") or error.get("error", "Unknown error"),
                    "record_index": error.get("record_index"),
                    "document_name": error.get("doc_number", "Unknown")
                }
                for error in result.get("errors", [])
            ] + [
                {
                    "status": "verification_failed",
                    "message": vf.get("message") or vf.get("reason", "Verification failed"),
                    "record_index": vf.get("record_index"),
                    "document_name": vf.get("doc_number", "Unknown")
                }
                for vf in result.get("verification_failed", [])
            ],
            pending_payments=result.get("pending_payments"),
            pending_bill_payments=result.get("pending_bill_payments"),
        )
        
        logger.info(f"Submission response: pending_payments={len(result.get('pending_payments', []))} payment(s) awaiting invoice matching")
        logger.info(f"Submission response: pending_bill_payments={len(result.get('pending_bill_payments', []))} bill payment(s) awaiting bill matching")
        return response_data
    
    except HTTPException:
        raise
    except ValueError as exc:
        logger.error("Submission validation failed", error=str(exc))
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - defensive logging
        import traceback
        error_traceback = traceback.format_exc()
        logger.error("Unexpected submission error", error=str(exc))
        logger.error(f"Traceback: {error_traceback}")
        raise HTTPException(status_code=500, detail=f"QuickBooks submission failed: {str(exc)}") from exc


def _format_success_message(detail: Dict[str, Any], entity_type: str) -> str:
    """
    Format success message for created invoice/bill/journal entry.
    
    Args:
        detail: Success detail dictionary
        entity_type: Type of entity (Invoice, Bill, JournalEntry, etc.)
    
    Returns:
        Formatted message string
    """
    doc_number = detail.get("qb_doc_number") or detail.get("doc_number", "N/A")
    
    # Build base message
    if entity_type == "Invoice":
        customer_name = detail.get("customer_name", "Unknown Customer")
        base_msg = f"Created Invoice ({doc_number}) with {customer_name}"
    elif entity_type == "Bill":
        vendor_name = detail.get("vendor_name", "Unknown Vendor")
        base_msg = f"Created Bill ({doc_number}) with {vendor_name}"
    elif entity_type == "SalesReceipt":
        if detail.get("is_payment"):
            customer_name = detail.get("customer_name", "Unknown Customer")
            deposited_to = detail.get("deposited_to", "Undeposited Funds")
            base_msg = (
                f"Created Receive Payment ({doc_number}) for {customer_name}. "
                f"Unapplied and awaiting invoice mapping (Deposited to: {deposited_to})"
            )
        elif detail.get("is_suspense"):
            bank_account = detail.get("bank_account", "Unknown Bank Account")
            suspense_account = detail.get("suspense_account", "Suspense")
            base_msg = (
                f"Created Deposit ({doc_number}) to {bank_account} "
                f"balanced against {suspense_account}"
            )
        elif detail.get("is_coa_deposit"):
            bank_account = detail.get("bank_account", "Unknown Bank Account")
            coa_account = detail.get("coa_account", "Unknown Account")
            base_msg = (
                f"Created Deposit ({doc_number}) to {bank_account} "
                f"balanced against CoA account {coa_account}"
            )
        else:
            customer_name = detail.get("customer_name", "Unknown Customer")
            base_msg = f"Created SalesReceipt ({doc_number}) with {customer_name}"
    elif entity_type == "BillPayment":
        if detail.get("is_pending_match"):
            vendor_name = detail.get("vendor_name", "Unknown Vendor")
            base_msg = (
                f"Bill Payment ({doc_number}) for {vendor_name}. "
                f"Unapplied and awaiting bill mapping"
            )
        elif detail.get("is_suspense"):
            bank_account = detail.get("bank_account", "Unknown Bank Account")
            suspense_account = detail.get("suspense_account", "Suspense")
            base_msg = (
                f"Created Bill Payment ({doc_number}) to {bank_account} "
                f"balanced against {suspense_account}"
            )
        elif detail.get("is_coa_direct"):
            bank_account = detail.get("bank_account", "Unknown Bank Account")
            coa_account = detail.get("coa_account", "Unknown Account")
            base_msg = (
                f"Created Bill Payment ({doc_number}) to {bank_account} "
                f"against CoA account {coa_account}"
            )
        else:
            vendor_name = detail.get("vendor_name", "Unknown Vendor")
            base_msg = f"Created BillPayment ({doc_number}) with {vendor_name}"
    elif entity_type == "JournalEntry":
        line_items = detail.get("line_items_count", 0)
        base_msg = f"Created Journal Entry ({doc_number}) with {line_items} line(s)"
    else:
        base_msg = f"Created {entity_type} ({doc_number})"
    
    # Add attachment info if available
    if detail.get("attachment_filename"):
        if detail.get("attachment_uploaded"):
            base_msg += f" [Attachment: {detail.get('attachment_filename')} uploaded]"
        elif detail.get("attachment_found") is False:
            base_msg += f" [Attachment: {detail.get('attachment_filename')} not found]"
        elif detail.get("attachment_error"):
            base_msg += f" [Attachment upload failed: {detail.get('attachment_error')}]"
    
    return base_msg


# =============================================================================
# RECEIVE PAYMENT → INVOICE MAPPING ENDPOINTS
# =============================================================================


class PaymentInvoiceMapping(BaseModel):
    """Single invoice mapping for a payment."""
    invoice_id: str = Field(..., description="QuickBooks Invoice ID")
    doc_number: str = Field(default="", description="Invoice document number")
    amount: float = Field(..., description="Amount to apply to this invoice")
    balance: float = Field(default=0, description="Current invoice balance")


class PaymentToInvoicesItem(BaseModel):
    """Single payment-to-invoices mapping for applying payments."""
    payment_qb_id: str = Field(..., description="QuickBooks Payment ID")
    sync_token: str = Field(..., description="SyncToken from payment creation (required for updates)")
    payment_amount: float = Field(..., description="Total payment amount")
    deposit_to_account: str = Field(default="", description="Bank account name to deposit into after linking")
    customer_id: str = Field(default="", description="Customer QB ID")
    customer_name: str = Field(default="", description="Customer display name")
    description: str = Field(default="", description="Extracted description/memo from source document")
    currency: str = Field(default="", description="Transaction currency code (e.g. USD, AED) from extracted data")
    exchange_rate: Optional[float] = Field(default=None, description="Exchange rate from extracted data for foreign currency transactions")
    reference_number: str = Field(default="", description="Payment reference number (PaymentRefNum) to preserve on update")
    matched_invoices: List[PaymentInvoiceMapping] = Field(
        default_factory=list,
        description="List of invoices to apply this payment to"
    )


class ApplyPaymentsRequest(BaseModel):
    """Request model for applying payments to invoices."""
    payments: List[PaymentToInvoicesItem] = Field(
        ..., description="List of payment-to-invoice mappings"
    )


class SuspensePaymentItem(BaseModel):
    """Single payment to be sent to suspense account."""
    payment_qb_id: str = Field(..., description="QuickBooks Payment ID")
    sync_token: str = Field(..., description="SyncToken from payment creation")
    doc_number: str = Field(default="", description="Payment reference number")
    reference_number: str = Field(default="", description="Extracted Reference Number column value")
    total_amount: float = Field(..., description="Payment total amount")
    txn_date: str = Field(default="", description="Transaction date")
    deposit_to_account: str = Field(default="", description="Bank account name")
    customer_name: str = Field(default="", description="Customer display name")
    customer_id: str = Field(default="", description="Customer QB ID")
    currency: str = Field(default="", description="Transaction currency code")
    exchange_rate: Optional[float] = Field(default=None, description="Exchange rate for foreign currency transactions")


class SendToSuspenseRequest(BaseModel):
    """Request model for sending unmatched payments to suspense account."""
    payments: List[SuspensePaymentItem] = Field(
        ..., description="List of payments to send to suspense"
    )


@router.get("/customer/{customer_id}/open-invoices")
async def get_customer_open_invoices(
    customer_id: str,
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Fetch all open (unpaid) invoices for a specific customer.
    
    Used by the Receipt-to-Invoice mapping popup to show invoices
    that can be matched against newly created sales receipts.
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )
        
        logger.info(f"[RECEIPT MAPPING] Fetching open invoices for customer ID: {customer_id}")
        
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        open_invoices = await qb_service.get_customer_open_invoices(customer_id)
        
        logger.info(f"[RECEIPT MAPPING] Found {len(open_invoices)} open invoice(s) for customer {customer_id}")
        
        # Format invoice data for the frontend
        formatted_invoices = []
        for inv in open_invoices:
            currency_ref = inv.get("CurrencyRef", {})
            formatted_invoices.append({
                "id": inv.get("Id"),
                "doc_number": inv.get("DocNumber", "N/A"),
                "total_amount": float(inv.get("TotalAmt", 0)),
                "balance": float(inv.get("Balance", 0)),
                "txn_date": inv.get("TxnDate", ""),
                "due_date": inv.get("DueDate", ""),
                "customer_name": inv.get("CustomerRef", {}).get("name", ""),
                "currency": currency_ref.get("value", "") if isinstance(currency_ref, dict) else "",
                "exchange_rate": float(inv.get("ExchangeRate", 0)) if inv.get("ExchangeRate") else None,
            })
        
        return {
            "success": True,
            "customer_id": customer_id,
            "open_invoices": formatted_invoices,
            "count": len(formatted_invoices)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[RECEIPT MAPPING] Failed to fetch open invoices for customer {customer_id}: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch open invoices: {str(e)}"
        )


@router.post("/apply-payments-to-invoices")
async def apply_payments_to_invoices(
    payload: ApplyPaymentsRequest,
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Apply unapplied Receive Payments to selected invoices.
    
    This endpoint is called from the Payment-to-Invoice mapping popup after
    the user has mapped payments to open invoices. Each Payment is updated
    via QuickBooks sparse update to add LinkedTxn references to the selected
    invoices, which reduces their balance accordingly.
    
    QuickBooks Workflow:
    1. Payment was created as unapplied (no invoice links)
    2. User maps payment to invoices via popup
    3. This endpoint updates each Payment with invoice LinkedTxn
    4. Invoice balances decrease by the applied amounts
    5. Optionally, Payment is deposited to specified bank account
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )
        
        logger.info(f"[APPLY PAYMENTS] Applying {len(payload.payments)} payment(s) to invoices")
        
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        results = {
            "total": len(payload.payments),
            "successful": 0,
            "failed": 0,
            "payment_details": [],
            "errors": []
        }
        
        for item in payload.payments:
            try:
                logger.info(
                    f"[APPLY PAYMENTS] Processing Payment {item.payment_qb_id} "
                    f"(SyncToken: {item.sync_token}, Amount: {item.payment_amount})"
                )
                
                if not item.matched_invoices:
                    logger.warning(f"[APPLY PAYMENTS] Payment {item.payment_qb_id} has no matched invoices, skipping")
                    results["failed"] += 1
                    results["errors"].append({
                        "payment_qb_id": item.payment_qb_id,
                        "error": "No invoices mapped to this payment"
                    })
                    continue
                
                # Build invoice links with amount capping (safety net)
                linked_invoices = []
                remaining_payment = item.payment_amount
                for inv in item.matched_invoices:
                    # Cap each invoice amount to remaining payment
                    capped_amount = min(inv.amount, remaining_payment)
                    if capped_amount <= 0:
                        logger.warning(
                            f"[APPLY PAYMENTS]   Invoice {inv.doc_number} skipped — "
                            f"no remaining payment to apply"
                        )
                        continue
                    capped_amount = round(capped_amount, 2)
                    remaining_payment = round(remaining_payment - capped_amount, 2)
                    linked_invoices.append({
                        "invoice_id": inv.invoice_id,
                        "amount": capped_amount,
                        "doc_number": inv.doc_number
                    })
                    logger.info(
                        f"[APPLY PAYMENTS]   Invoice {inv.doc_number} (ID: {inv.invoice_id}): "
                        f"applying ${capped_amount:.2f}"
                        f"{' (capped from $' + f'{inv.amount:.2f}' + ')' if capped_amount < inv.amount else ''}"
                    )
                
                if remaining_payment > 0.005:
                    logger.info(
                        f"[APPLY PAYMENTS]   Unapplied credit remaining: ${remaining_payment:.2f}"
                    )
                
                if not linked_invoices:
                    logger.warning(f"[APPLY PAYMENTS] Payment {item.payment_qb_id} has no valid invoice allocations after capping")
                    results["failed"] += 1
                    results["errors"].append({
                        "payment_qb_id": item.payment_qb_id,
                        "error": "No valid invoice allocations (payment amount may be zero)"
                    })
                    continue
                
                # Update the Payment in QuickBooks with invoice links
                update_response = await qb_service.update_payment_with_invoices(
                    payment_id=item.payment_qb_id,
                    sync_token=item.sync_token,
                    linked_invoices=linked_invoices,
                    customer_id=item.customer_id,
                    deposit_to_account=item.deposit_to_account,
                    extracted_description=item.description,
                    currency=item.currency,
                    exchange_rate=item.exchange_rate,
                    payment_ref_num=item.reference_number,
                )
                
                if update_response.get("success"):
                    results["successful"] += 1
                    results["payment_details"].append({
                        "payment_qb_id": item.payment_qb_id,
                        "new_sync_token": update_response.get("sync_token"),
                        "total_amount": update_response.get("total_amount"),
                        "unapplied_amount": update_response.get("unapplied_amount", 0),
                        "deposit_to_account": update_response.get("deposit_to_account", ""),
                        "customer_name": item.customer_name,
                        "invoices_linked": update_response.get("invoices_linked", 0),
                        "total_applied": update_response.get("total_applied", 0),
                        "memo_message": update_response.get("memo_message", ""),
                        "matched_invoice_numbers": update_response.get("matched_invoice_numbers", []),
                        "matched_invoices": [
                            {
                                "invoice_id": inv.get("invoice_id", ""),
                                "doc_number": inv.get("doc_number", ""),
                                "amount": inv.get("amount", 0)
                            }
                            for inv in linked_invoices
                        ]
                    })
                    
                    logger.info(
                        f"[APPLY PAYMENTS] SUCCESS - Payment {item.payment_qb_id} updated. "
                        f"Invoices linked: {update_response.get('invoices_linked', 0)}, "
                        f"Applied: ${update_response.get('total_applied', 0):.2f}, "
                        f"Unapplied: ${update_response.get('unapplied_amount', 0):.2f}, "
                        f"Deposit Account: {update_response.get('deposit_to_account', 'Undeposited Funds')}"
                    )
                else:
                    raise ValueError("Payment update failed")
                
            except Exception as payment_error:
                logger.error(
                    f"[APPLY PAYMENTS] Failed to update Payment {item.payment_qb_id}: {str(payment_error)}"
                )
                import traceback
                logger.error(f"Traceback: {traceback.format_exc()}")
                results["failed"] += 1
                results["errors"].append({
                    "payment_qb_id": item.payment_qb_id,
                    "customer_name": item.customer_name,
                    "error": str(payment_error)
                })
        
        logger.info(
            f"[APPLY PAYMENTS] COMPLETE - "
            f"Total: {results['total']}, "
            f"Successful: {results['successful']}, "
            f"Failed: {results['failed']}"
        )
        
        return {
            "success": results["failed"] == 0,
            "results": results
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[APPLY PAYMENTS] Unexpected error: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to apply payments to invoices: {str(e)}"
        )


@router.post("/send-payments-to-suspense")
async def send_payments_to_suspense(
    payload: SendToSuspenseRequest,
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Send unmatched payments to the appropriate account based on validation.

    Validation hierarchy for each payment:
    1. No account name (empty) → Suspense account
    2. Account name present:
       a. Check if it's a Customer in QuickBooks → ERROR (valid customer,
          user should map to invoices instead)
       b. Check if it's in Chart of Accounts (non-bank) → deposit to that
          CoA account
       c. Not a Customer AND not in CoA → ERROR (unrecognized account name)
    3. Delete the original unapplied Receive Payment
    4. Create a Deposit (Debit: Bank, Credit: target account)
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )

        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )

        logger.info(f"[SUSPENSE] Processing {len(payload.payments)} payment(s) with account validation")

        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )

        # Resolve suspense account once for the batch (used when name is empty)
        suspense_account = await qb_service.get_or_create_suspense_account()
        logger.info(f"[SUSPENSE] Fallback Suspense account: {suspense_account['name']} (ID: {suspense_account['id']})")

        results = {
            "total": len(payload.payments),
            "successful": 0,
            "failed": 0,
            "details": [],
            "errors": []
        }

        seen_reference_numbers = set()

        for item in payload.payments:
            try:
                logger.info(
                    f"[SUSPENSE] Processing Payment {item.payment_qb_id} "
                    f"(Doc#: {item.doc_number}, Amount: {item.total_amount}, "
                    f"Customer/Account: '{item.customer_name}')"
                )

                # ── Step 0: Duplicate guard by extracted Reference Number ───
                reference_number = str(item.reference_number or item.doc_number or "").strip()
                if reference_number:
                    ref_key = reference_number.lower()

                    if ref_key in seen_reference_numbers:
                        logger.warning(
                            f"[SUSPENSE] Duplicate Reference Number in request batch: {reference_number}"
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "payment_qb_id": item.payment_qb_id,
                            "doc_number": item.doc_number,
                            "reference_number": reference_number,
                            "customer_name": item.customer_name,
                            "error": (
                                f"Duplicate Reference Number '{reference_number}' found in current request. "
                                "Deposit not created."
                            ),
                            "error_type": "duplicate_reference"
                        })
                        continue

                    existing_deposit = await qb_service.find_deposit_by_doc_number(reference_number)
                    if existing_deposit:
                        logger.warning(
                            f"[SUSPENSE] Reference Number already exists in QuickBooks Deposit: "
                            f"{reference_number} (ID: {existing_deposit.get('id')})"
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "payment_qb_id": item.payment_qb_id,
                            "doc_number": item.doc_number,
                            "reference_number": reference_number,
                            "customer_name": item.customer_name,
                            "error": (
                                f"Deposit with Reference Number '{reference_number}' already exists "
                                f"in QuickBooks (ID: {existing_deposit.get('id')})."
                            ),
                            "error_type": "duplicate_reference"
                        })
                        continue

                    seen_reference_numbers.add(ref_key)

                # ── Step 1: Resolve bank account ────────────────────────────
                bank_account = None
                if item.deposit_to_account:
                    bank_account = await qb_service.verify_bank_account(item.deposit_to_account)

                if not bank_account:
                    logger.warning(
                        f"[SUSPENSE] No valid bank account for Payment {item.payment_qb_id}, "
                        "using Undeposited Funds as deposit target"
                    )
                    undeposited = await qb_service.find_account("Undeposited Funds")
                    if undeposited:
                        bank_account = {"id": undeposited["id"], "name": undeposited["name"]}
                    else:
                        raise ValueError(
                            "Cannot determine deposit account and Undeposited Funds not found"
                        )

                # ── Step 2: Validate account name ───────────────────────────
                account_name = (item.customer_name or "").strip()
                target_account = None
                route_type = ""  # "suspense" | "coa" | "customer_error" | "not_found_error"

                if not account_name:
                    # No account name → Suspense
                    target_account = suspense_account
                    route_type = "suspense"
                    logger.info(
                        f"[SUSPENSE] Payment {item.payment_qb_id}: No account name — routing to Suspense"
                    )
                else:
                    # 2a. Check if it's a Customer
                    customer = await qb_service.find_customer(account_name)
                    if customer:
                        # Valid customer — should NOT be sent to suspense
                        route_type = "customer_error"
                        logger.warning(
                            f"[SUSPENSE] Payment {item.payment_qb_id}: '{account_name}' is a valid "
                            f"Customer (ID: {customer['id']}). Cannot send to suspense — "
                            f"user should map to invoices instead."
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "payment_qb_id": item.payment_qb_id,
                            "doc_number": item.doc_number,
                            "customer_name": item.customer_name,
                            "error": (
                                f"'{account_name}' is a valid Customer in QuickBooks "
                                f"(ID: {customer['id']}). Please map this payment to invoices "
                                f"instead of sending to suspense."
                            ),
                            "error_type": "customer_found"
                        })
                        continue

                    # 2b. Not a customer → check Chart of Accounts (non-bank)
                    coa_account = await qb_service.find_non_bank_account(account_name)
                    if coa_account:
                        target_account = coa_account
                        route_type = "coa"
                        logger.info(
                            f"[SUSPENSE] Payment {item.payment_qb_id}: '{account_name}' matched "
                            f"CoA account: {coa_account['name']} (ID: {coa_account['id']}, "
                            f"Type: {coa_account.get('account_type', 'N/A')})"
                        )
                    else:
                        # 2c. Not a customer AND not in CoA → Error
                        route_type = "not_found_error"
                        logger.warning(
                            f"[SUSPENSE] Payment {item.payment_qb_id}: '{account_name}' is neither "
                            f"a Customer nor a Chart of Accounts entry in QuickBooks."
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "payment_qb_id": item.payment_qb_id,
                            "doc_number": item.doc_number,
                            "customer_name": item.customer_name,
                            "error": (
                                f"'{account_name}' is not found as a Customer or in the "
                                f"Chart of Accounts (non-bank) in QuickBooks. "
                                f"Please verify the account name."
                            ),
                            "error_type": "not_found"
                        })
                        continue

                # ── Step 3: Void the original unapplied Payment ────────────
                await qb_service.void_payment(
                    payment_id=item.payment_qb_id,
                    sync_token=item.sync_token
                )
                logger.info(f"[SUSPENSE] Voided original Payment {item.payment_qb_id}")

                # ── Step 4: Create Deposit ──────────────────────────────────
                is_coa_match = route_type == "coa"
                if is_coa_match:
                    memo = (
                        f"Deposited to {target_account['name']} — payment #{reference_number or item.doc_number} "
                        f"from {item.customer_name or 'Unknown'}"
                    )
                else:
                    memo = (
                        f"Suspense — unmatched payment #{reference_number or item.doc_number} "
                        f"from {item.customer_name or 'Unknown'}"
                    )

                deposit_result = await qb_service.create_suspense_deposit(
                    amount=item.total_amount,
                    bank_account_ref=bank_account,
                    suspense_account_ref=target_account,
                    txn_date=item.txn_date or datetime.now().strftime("%Y-%m-%d"),
                    memo=memo,
                    doc_number=reference_number,
                    currency=item.currency,
                    exchange_rate=item.exchange_rate
                )

                results["successful"] += 1
                results["details"].append({
                    "payment_qb_id": item.payment_qb_id,
                    "doc_number": item.doc_number,
                    "reference_number": reference_number,
                    "total_amount": item.total_amount,
                    "customer_name": item.customer_name,
                    "deposit_qb_id": deposit_result.get("qb_id"),
                    "deposit_to_account": bank_account["name"],
                    "target_account": target_account["name"],
                    "target_account_type": target_account.get("account_type", ""),
                    "is_coa_match": is_coa_match,
                    "route_type": route_type,
                    "memo": memo,
                    "status": "success"
                })

                account_label = (
                    f"CoA: {target_account['name']}" if is_coa_match
                    else f"Suspense ({target_account['name']})"
                )
                logger.info(
                    f"[SUSPENSE] SUCCESS — Payment {item.payment_qb_id} → "
                    f"Deposit {deposit_result.get('qb_id')} to {bank_account['name']} "
                    f"via {account_label}"
                )

            except Exception as payment_error:
                logger.error(
                    f"[SUSPENSE] Failed to process Payment {item.payment_qb_id}: {str(payment_error)}"
                )
                import traceback
                logger.error(f"Traceback: {traceback.format_exc()}")
                results["failed"] += 1
                results["errors"].append({
                    "payment_qb_id": item.payment_qb_id,
                    "doc_number": item.doc_number,
                    "customer_name": item.customer_name,
                    "error": str(payment_error)
                })

        logger.info(
            f"[SUSPENSE] COMPLETE — Total: {results['total']}, "
            f"Successful: {results['successful']}, Failed: {results['failed']}"
        )

        return {
            "success": results["failed"] == 0,
            "results": results
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[SUSPENSE] Unexpected error: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to send payments to suspense: {str(e)}"
        )


# =============================================================================
# BILL PAYMENT → BILL MAPPING ENDPOINTS
# =============================================================================


class BillMapping(BaseModel):
    """Single bill mapping for a bill payment."""
    bill_id: str = Field(..., description="QuickBooks Bill ID")
    doc_number: str = Field(default="", description="Bill document number")
    amount: float = Field(..., description="Amount to apply to this bill")
    balance: float = Field(default=0, description="Current bill balance")


class BillPaymentToBillsItem(BaseModel):
    """Single bill payment to be created with linked bills."""
    doc_number: str = Field(default="", description="Bill payment document reference")
    reference_number: str = Field(default="", description="Extracted Reference Number column value")
    vendor_name: str = Field(default="", description="Vendor display name")
    vendor_id: str = Field(..., description="Vendor QB ID")
    total_amount: float = Field(..., description="Total bill payment amount")
    txn_date: str = Field(default="", description="Transaction date")
    bank_account: str = Field(default="", description="Bank account name")
    payment_method: str = Field(default="", description="Payment method name")
    cheque_no: str = Field(default="", description="Cheque/Check number")
    description: str = Field(default="", description="Description/Memo")
    currency: str = Field(default="", description="Vendor/effective currency code for the bill payment")
    exchange_rate: Optional[float] = Field(default=None, description="Exchange rate for vendor currency (vendor currency → home currency)")
    bank_currency: str = Field(default="", description="Bank currency code from spreadsheet")
    bank_exchange_rate: Optional[float] = Field(default=None, description="Bank currency exchange rate from spreadsheet")
    bank_amount: Optional[float] = Field(default=None, description="Original amount in bank currency before conversion")
    matched_bills: List[BillMapping] = Field(
        default_factory=list,
        description="List of bills to apply this payment to"
    )
    header: Dict[str, Any] = Field(default_factory=dict, description="Original header row data")
    line_items: List[Dict[str, Any]] = Field(default_factory=list, description="Original line items data")


class ApplyBillPaymentsRequest(BaseModel):
    """Request model for creating bill payments with matched bills."""
    bill_payments: List[BillPaymentToBillsItem] = Field(
        ..., description="List of bill payment-to-bill mappings"
    )


class BillSuspensePaymentItem(BaseModel):
    """Single bill payment to be sent to suspense account."""
    doc_number: str = Field(default="", description="Bill payment document reference")
    reference_number: str = Field(default="", description="Extracted Reference Number column value")
    vendor_name: str = Field(default="", description="Vendor display name")
    vendor_id: str = Field(default="", description="Vendor QB ID")
    total_amount: float = Field(..., description="Total bill payment amount")
    txn_date: str = Field(default="", description="Transaction date")
    bank_account: str = Field(default="", description="Bank account name")
    payment_method: str = Field(default="", description="Payment method name")
    cheque_no: str = Field(default="", description="Cheque/Check number")
    description: str = Field(default="", description="Description/Memo")
    currency: str = Field(default="", description="Transaction currency code")
    exchange_rate: Optional[float] = Field(default=None, description="Exchange rate for foreign currency transactions")
    header: Dict[str, Any] = Field(default_factory=dict, description="Original header row data")
    line_items: List[Dict[str, Any]] = Field(default_factory=list, description="Original line items data")


class SendBillPaymentsToSuspenseRequest(BaseModel):
    """Request model for sending unmatched bill payments to suspense account."""
    bill_payments: List[BillSuspensePaymentItem] = Field(
        ..., description="List of bill payments to send to suspense"
    )


@router.get("/vendor/{vendor_id}/open-bills")
async def get_vendor_open_bills(
    vendor_id: str,
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Fetch all open (unpaid) bills for a specific vendor.
    
    Used by the Bill Payment-to-Bill mapping popup to show bills
    that can be matched against bill payments.
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )
        
        logger.info(f"[BILL PAYMENT MAPPING] Fetching open bills for vendor ID: {vendor_id}")
        
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        open_bills = await qb_service.get_vendor_open_bills(vendor_id)
        
        logger.info(f"[BILL PAYMENT MAPPING] Found {len(open_bills)} open bill(s) for vendor {vendor_id}")
        
        # Format bill data for the frontend
        formatted_bills = []
        for bill in open_bills:
            formatted_bills.append({
                "id": bill.get("Id"),
                "doc_number": bill.get("DocNumber", "N/A"),
                "total_amount": float(bill.get("TotalAmt", 0)),
                "balance": float(bill.get("Balance", 0)),
                "txn_date": bill.get("TxnDate", ""),
                "due_date": bill.get("DueDate", ""),
                "vendor_name": bill.get("VendorRef", {}).get("name", ""),
            })
        
        return {
            "success": True,
            "vendor_id": vendor_id,
            "open_bills": formatted_bills,
            "count": len(formatted_bills)
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[BILL PAYMENT MAPPING] Failed to fetch open bills for vendor {vendor_id}: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch open bills: {str(e)}"
        )


@router.post("/apply-bill-payments-to-bills")
async def apply_bill_payments_to_bills(
    payload: ApplyBillPaymentsRequest,
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Create Bill Payments in QuickBooks linked to the user-selected open bills.
    
    This endpoint is called from the Bill Payment-to-Bill mapping popup after
    the user has mapped bill payments to open bills. Each BillPayment is created
    with LinkedTxn references to the selected bills.
    
    Workflow:
    1. User extracts bill payment data from CSV/file
    2. Backend resolves vendor and queues for bill mapping
    3. Frontend shows popup with extracted data + vendor's open bills
    4. User maps bill payments to bills
    5. This endpoint creates each BillPayment in QuickBooks with linked bills
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )
        
        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )
        
        logger.info(f"[APPLY BILL PAYMENTS] Creating {len(payload.bill_payments)} bill payment(s) with matched bills")
        
        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )
        
        results = {
            "total": len(payload.bill_payments),
            "successful": 0,
            "failed": 0,
            "bill_payment_details": [],
            "errors": []
        }
        seen_bp_reference_keys = set()
        
        for item in payload.bill_payments:
            try:
                logger.info(
                    f"[APPLY BILL PAYMENTS] Processing bill payment for vendor '{item.vendor_name}' "
                    f"(ID: {item.vendor_id}, Amount: {item.total_amount}, Doc: {item.doc_number})"
                )

                reference_number = (
                    item.reference_number or
                    item.header.get("Reference Number") or
                    item.header.get("Reference number") or
                    item.header.get("reference number") or
                    item.header.get("Reference No") or
                    item.header.get("ReferenceNo") or
                    item.header.get("Reference no") or
                    item.header.get("reference_number") or
                    item.header.get("reference_no") or
                    item.header.get("Ref Number") or
                    item.header.get("Ref No") or
                    item.header.get("RefNo") or
                    item.header.get("ref_number") or
                    item.header.get("ref_no") or
                    ""
                )
                reference_number = str(reference_number or "").strip()
                reference_account_name = str(
                    item.vendor_name or
                    item.header.get("Account") or
                    item.header.get("account") or
                    item.bank_account or
                    ""
                ).strip()

                if reference_number:
                    bp_reference_key = (reference_number.lower(), reference_account_name.lower())
                    if bp_reference_key in seen_bp_reference_keys:
                        logger.warning(
                            f"[APPLY BILL PAYMENTS] Duplicate Ref+Account in request: "
                            f"Ref='{reference_number}', Account='{reference_account_name or 'N/A'}'"
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": item.doc_number,
                            "vendor_name": item.vendor_name,
                            "error": (
                                f"Duplicate Bill Payment reference '{reference_number}' for account "
                                f"'{reference_account_name or 'N/A'}' in current request."
                            )
                        })
                        continue

                    existing_bp = await qb_service.find_bill_payment_by_doc_number_and_account(
                        reference_number,
                        reference_account_name
                    )
                    if existing_bp:
                        logger.warning(
                            f"[APPLY BILL PAYMENTS] Existing BillPayment found for Ref+Account: "
                            f"Ref='{reference_number}', Account='{reference_account_name or 'N/A'}', "
                            f"QB ID={existing_bp.get('id')}"
                        )
                        results["failed"] += 1
                        results["errors"].append({
                            "doc_number": item.doc_number,
                            "vendor_name": item.vendor_name,
                            "error": (
                                f"Bill Payment with reference '{reference_number}' already exists "
                                f"for account '{reference_account_name or 'N/A'}' in QuickBooks "
                                f"(ID: {existing_bp.get('id')})."
                            )
                        })
                        continue

                    seen_bp_reference_keys.add(bp_reference_key)
                
                if not item.matched_bills:
                    logger.warning(f"[APPLY BILL PAYMENTS] Bill payment '{item.doc_number}' has no matched bills, skipping")
                    results["failed"] += 1
                    results["errors"].append({
                        "doc_number": item.doc_number,
                        "vendor_name": item.vendor_name,
                        "error": "No bills mapped to this bill payment"
                    })
                    continue
                
                # Build linked bills list with amount capping
                linked_bills = []
                remaining_payment = item.total_amount
                for bill in item.matched_bills:
                    capped_amount = min(bill.amount, remaining_payment)
                    if capped_amount <= 0:
                        logger.warning(
                            f"[APPLY BILL PAYMENTS]   Bill {bill.doc_number} skipped — "
                            f"no remaining payment to apply"
                        )
                        continue
                    capped_amount = round(capped_amount, 2)
                    remaining_payment = round(remaining_payment - capped_amount, 2)
                    linked_bills.append({
                        "Id": bill.bill_id,
                        "DocNumber": bill.doc_number,
                        "Balance": bill.balance,
                        "_apply_amount": capped_amount
                    })
                    logger.info(
                        f"[APPLY BILL PAYMENTS]   Bill {bill.doc_number} (ID: {bill.bill_id}): "
                        f"applying ${capped_amount:.2f}"
                        f"{' (capped from $' + f'{bill.amount:.2f}' + ')' if capped_amount < bill.amount else ''}"
                    )
                
                if not linked_bills:
                    logger.warning(f"[APPLY BILL PAYMENTS] No valid bill allocations for '{item.doc_number}'")
                    results["failed"] += 1
                    results["errors"].append({
                        "doc_number": item.doc_number,
                        "vendor_name": item.vendor_name,
                        "error": "No valid bill allocations (payment amount may be zero)"
                    })
                    continue
                
                # Build vendor reference
                vendor_ref = {
                    "id": item.vendor_id,
                    "name": item.vendor_name,
                }
                
                # Format bill payment data using QBService
                header_for_format = dict(item.header or {})
                if reference_number:
                    header_for_format["Reference Number"] = reference_number
                if item.payment_method and not (
                    header_for_format.get("Payment Method")
                    or header_for_format.get("PaymentMethod")
                    or header_for_format.get("payment_method")
                ):
                    header_for_format["Payment Method"] = item.payment_method
                if item.description and not (
                    header_for_format.get("Description")
                    or header_for_format.get("description")
                    or header_for_format.get("Memo")
                    or header_for_format.get("memo")
                    or header_for_format.get("PrivateNote")
                ):
                    header_for_format["Description"] = item.description

                # Inject txn_date so format_bill_payment_data uses the extracted date.
                # Always override the header – item.txn_date was already
                # validated / formatted in Phase 1 of submission, whereas
                # the raw header value may be unparseable and would cause
                # format_bill_payment_data to fall back to today's date.
                if item.txn_date:
                    header_for_format["DATE"] = item.txn_date
                    header_for_format["Date"] = item.txn_date
                    header_for_format["TxnDate"] = item.txn_date
                    logger.info(f"[APPLY BILL PAYMENTS] Set txn_date '{item.txn_date}' in header for '{item.doc_number}'")

                # ── Multicurrency: inject converted amount and vendor currency ──
                # When the bank currency differs from the vendor currency, the
                # total_amount was already converted during validation (Phase 3).
                # Override the header so format_bill_payment_data uses the
                # vendor-currency amount and the correct exchange rate.
                if item.currency:
                    header_for_format["Currency"] = item.currency
                    logger.info(
                        f"[APPLY BILL PAYMENTS] Injected vendor currency '{item.currency}' "
                        f"into header for '{item.doc_number}'"
                    )
                if item.exchange_rate is not None:
                    header_for_format["ExchangeRate"] = item.exchange_rate
                    logger.info(
                        f"[APPLY BILL PAYMENTS] Injected exchange rate {item.exchange_rate} "
                        f"into header for '{item.doc_number}'"
                    )
                # Override Payment with the (possibly converted) total_amount
                header_for_format["Payment"] = item.total_amount

                payload_data = await qb_service.format_bill_payment_data(
                    header_for_format,
                    item.line_items,
                    vendor_ref,
                    linked_bills=linked_bills
                )
                
                # Create the bill payment in QuickBooks
                qb_response = await qb_service.create_bill_payment(payload_data)
                
                if qb_response.get("success"):
                    results["successful"] += 1
                    matched_bill_numbers = [b.doc_number for b in item.matched_bills if b.doc_number]
                    results["bill_payment_details"].append({
                        "doc_number": item.doc_number,
                        "qb_id": qb_response.get("qb_id"),
                        "vendor_name": item.vendor_name,
                        "total_amount": qb_response.get("total_amount", item.total_amount),
                        "bills_paid": qb_response.get("bills_paid", []),
                        "bank_account": qb_response.get("bank_account", ""),
                        "pay_type": qb_response.get("pay_type", "Check"),
                        "matched_bill_numbers": matched_bill_numbers,
                    })
                    
                    logger.info(
                        f"[APPLY BILL PAYMENTS] SUCCESS - Bill Payment created. "
                        f"QB ID: {qb_response.get('qb_id')}, "
                        f"Vendor: {item.vendor_name}, "
                        f"Bills Paid: {qb_response.get('bills_paid', [])}, "
                        f"Bank Account: {qb_response.get('bank_account', '')}"
                    )
                else:
                    raise ValueError(f"Bill Payment creation failed: {qb_response.get('error', 'Unknown error')}")
                
            except Exception as bp_error:
                logger.error(
                    f"[APPLY BILL PAYMENTS] Failed to create Bill Payment for '{item.doc_number}': {str(bp_error)}"
                )
                import traceback
                logger.error(f"Traceback: {traceback.format_exc()}")
                results["failed"] += 1
                results["errors"].append({
                    "doc_number": item.doc_number,
                    "vendor_name": item.vendor_name,
                    "error": str(bp_error)
                })
        
        logger.info(
            f"[APPLY BILL PAYMENTS] COMPLETE - "
            f"Total: {results['total']}, "
            f"Successful: {results['successful']}, "
            f"Failed: {results['failed']}"
        )
        
        return {
            "success": results["failed"] == 0,
            "results": results
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[APPLY BILL PAYMENTS] Unexpected error: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create bill payments: {str(e)}"
        )


@router.post("/send-bill-payments-to-suspense")
async def send_bill_payments_to_suspense(
    payload: SendBillPaymentsToSuspenseRequest,
    session: Session = Depends(get_db_session),
    auth_service: AuthService = Depends(get_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Dict[str, Any]:
    """
    Send unmatched bill payments directly to Suspense account.

    Used from the Bill Payment-to-Bill mapping popup when users choose
    not to map selected bill payments to open bills.
    """
    try:
        token = auth_service.get_active_token()
        if not token:
            raise HTTPException(
                status_code=401,
                detail="No active QuickBooks authorization. Please connect first."
            )

        access_token = auth_service.get_decrypted_access_token()
        if not access_token:
            raise HTTPException(
                status_code=401,
                detail="Failed to decrypt access token."
            )

        logger.info(f"[BP SUSPENSE] Processing {len(payload.bill_payments)} bill payment(s) for suspense")

        qb_service = QuickBooksService(
            access_token=access_token,
            realm_id=token.realm_id
        )

        suspense_account = await qb_service.get_or_create_suspense_account()
        logger.info(
            f"[BP SUSPENSE] Using suspense account: {suspense_account['name']} "
            f"(ID: {suspense_account['id']})"
        )

        # Preload existing Purchase/Check records for duplicate detection by effective DocNumber
        all_effective_doc_numbers: List[str] = []
        for item in payload.bill_payments:
            reference_number = (
                item.reference_number or
                item.header.get("Reference Number") or
                item.header.get("Reference number") or
                item.header.get("reference number") or
                item.header.get("Reference No") or
                item.header.get("ReferenceNo") or
                item.header.get("Reference no") or
                item.header.get("reference_number") or
                item.header.get("reference_no") or
                item.header.get("Ref Number") or
                item.header.get("Ref No") or
                item.header.get("RefNo") or
                item.header.get("ref_number") or
                item.header.get("ref_no") or
                ""
            )
            effective_doc_number = qb_service._sanitize_doc_number(str(reference_number or ""))
            if not effective_doc_number:
                effective_doc_number = qb_service._sanitize_doc_number(str(item.doc_number or ""))
            if effective_doc_number:
                all_effective_doc_numbers.append(effective_doc_number)

        existing_purchases = await qb_service.find_purchases_by_doc_numbers_batch(all_effective_doc_numbers)
        existing_purchases_lower = {
            str(ref or "").strip().lower(): data
            for ref, data in existing_purchases.items()
            if str(ref or "").strip()
        }
        seen_effective_doc_numbers: set[str] = set()

        results = {
            "total": len(payload.bill_payments),
            "successful": 0,
            "failed": 0,
            "details": [],
            "errors": []
        }

        for item in payload.bill_payments:
            try:
                logger.info(
                    f"[BP SUSPENSE] Processing bill payment '{item.doc_number}' "
                    f"for vendor '{item.vendor_name}' amount {item.total_amount}"
                )

                reference_number = (
                    item.reference_number or
                    item.header.get("Reference Number") or
                    item.header.get("Reference number") or
                    item.header.get("reference number") or
                    item.header.get("Reference No") or
                    item.header.get("ReferenceNo") or
                    item.header.get("Reference no") or
                    item.header.get("reference_number") or
                    item.header.get("reference_no") or
                    item.header.get("Ref Number") or
                    item.header.get("Ref No") or
                    item.header.get("RefNo") or
                    item.header.get("ref_number") or
                    item.header.get("ref_no") or
                    ""
                )
                reference_number = str(reference_number or "").strip()
                effective_doc_number = qb_service._sanitize_doc_number(reference_number)
                if not effective_doc_number:
                    effective_doc_number = qb_service._sanitize_doc_number(str(item.doc_number or ""))

                if effective_doc_number:
                    doc_key = effective_doc_number.lower()
                    if doc_key in seen_effective_doc_numbers:
                        raise ValueError(
                            f"Duplicate Reference Number '{reference_number or effective_doc_number}' found in current request."
                        )

                    existing_purchase = (
                        existing_purchases.get(effective_doc_number)
                        or existing_purchases_lower.get(doc_key)
                    )
                    if existing_purchase:
                        raise ValueError(
                            f"Check/Purchase with Reference Number '{reference_number or effective_doc_number}' "
                            f"already exists in QuickBooks (ID: {existing_purchase.get('id')})."
                        )

                    seen_effective_doc_numbers.add(doc_key)

                amount = float(item.total_amount or 0)
                if amount <= 0:
                    raise ValueError("Invalid bill payment amount (must be greater than zero)")

                bank_account_name = (
                    item.bank_account or
                    item.header.get("Deposit to Account Ref") or
                    item.header.get("DepositToAccountRef") or
                    item.header.get("deposit_to_account") or
                    item.header.get("Bank Account") or
                    item.header.get("bank_account") or
                    "Checking"
                )

                bank_account = await qb_service.verify_bank_account(bank_account_name)
                if not bank_account:
                    raise ValueError(f"Bank Account '{bank_account_name}' not found in QuickBooks")

                txn_date = (
                    item.txn_date or
                    item.header.get("DATE") or
                    item.header.get("Date") or
                    item.header.get("TxnDate") or
                    item.header.get("date") or
                    datetime.now().strftime("%Y-%m-%d")
                )

                memo = str(
                    item.description
                    or item.header.get("Description")
                    or item.header.get("description")
                    or item.header.get("Memo")
                    or item.header.get("memo")
                    or item.header.get("PrivateNote")
                    or ""
                ).strip()

                qb_response = await qb_service.create_suspense_check(
                    amount=amount,
                    bank_account_ref=bank_account,
                    suspense_account_ref=suspense_account,
                    txn_date=txn_date,
                    memo=memo,
                    doc_number=reference_number or item.doc_number or "",
                    currency=(
                        item.currency
                        or item.header.get("Currency")
                        or item.header.get("currency")
                        or item.header.get("currency_code")
                        or item.header.get("CurrencyCode")
                        or item.header.get("CurrencyRef")
                    ),
                    exchange_rate=(
                        item.exchange_rate
                        or item.header.get("ExchangeRate")
                        or item.header.get("Exchange Rate")
                        or item.header.get("exchange_rate")
                        or item.header.get("exchange rate")
                        or item.header.get("Exchange rate")
                    )
                )

                results["successful"] += 1
                results["details"].append({
                    "doc_number": reference_number or item.doc_number,
                    "reference_number": reference_number,
                    "vendor_name": item.vendor_name,
                    "total_amount": amount,
                    "qb_id": qb_response.get("qb_id"),
                    "bank_account": bank_account.get("name", ""),
                    "suspense_account": suspense_account.get("name", "Suspense"),
                    "status": "success"
                })

                logger.info(
                    f"[BP SUSPENSE] SUCCESS - Doc '{reference_number or item.doc_number}' -> "
                    f"Check ID {qb_response.get('qb_id')}"
                )

            except Exception as bp_error:
                logger.error(
                    f"[BP SUSPENSE] Failed for bill payment '{item.doc_number}': {str(bp_error)}"
                )
                import traceback
                logger.error(f"Traceback: {traceback.format_exc()}")
                results["failed"] += 1
                results["errors"].append({
                    "doc_number": reference_number or item.doc_number,
                    "reference_number": reference_number,
                    "vendor_name": item.vendor_name,
                    "error": str(bp_error)
                })

        logger.info(
            f"[BP SUSPENSE] COMPLETE - Total: {results['total']}, "
            f"Successful: {results['successful']}, Failed: {results['failed']}"
        )

        return {
            "success": results["failed"] == 0,
            "results": results
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"[BP SUSPENSE] Unexpected error: {str(e)}")
        import traceback
        logger.error(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to send bill payments to suspense: {str(e)}"
        )
