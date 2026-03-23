"""
QuickBooks Service
==================
Handles direct interactions with QuickBooks Online API.

Implements:
- Company information retrieval
- Customer/Vendor verification
- Invoice/Bill creation
- API authentication and error handling
- Batch API operations (max 30 per batch, ~1MB payload)
- Parallel attachment uploads via thread pool

Version: 1.1
Created: January 16, 2026
Updated: February 4, 2026 - Added batch API and parallel attachment support
"""

from typing import Dict, List, Optional, Any, Tuple
from datetime import datetime
import json
import re
import httpx
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from src.controller.logger_service import LoggerService
from src.config import Config


# =============================================================================
# BATCH API CONSTANTS (QuickBooks Limits)
# =============================================================================
QB_BATCH_MAX_OPERATIONS = 30  # Max operations per batch request
QB_BATCH_MAX_PAYLOAD_SIZE = 1_000_000  # ~1MB max payload size
ATTACHMENT_UPLOAD_WORKERS = 5  # Number of parallel threads for attachment uploads


class QuickBooksService:
    """Service for interacting with QuickBooks Online API."""
    
    def __init__(self, access_token: str, realm_id: str):
        """
        Initialize QuickBooks service.
        
        Args:
            access_token: OAuth 2.0 access token
            realm_id: QuickBooks company/realm ID
        """
        self.access_token = access_token
        self.realm_id = realm_id
        self.logger = LoggerService()
        self.base_url = f"{Config.get_qb_base_url()}/v3/company/{realm_id}"
        self.timeout = 30.0
        self._home_currency_code: Optional[str] = None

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
    
    def _format_date(self, date_value: Any) -> str:
        """
        Convert various date formats to QuickBooks format (YYYY-MM-DD).
        
        Handles:
        - "D/M/YYYY" format (e.g., "24/1/2025")
        - "DD/MM/YYYY" format (e.g., "24/01/2025")
        - "YYYY-MM-DD" format (already correct)
        - "YYYY-MM-DDTHH:MM:SS" ISO format (e.g., "2025-01-11T00:00:00")
        - "YYYY-MM-DD HH:MM:SS" space-separated datetime (e.g., pandas Timestamp str)
        - Python datetime / pandas Timestamp objects
        - Empty strings
        
        Args:
            date_value: Date in various formats
            
        Returns:
            Date in YYYY-MM-DD format or empty string
        """
        if not date_value:
            return ""
        
        # Handle native datetime / pandas Timestamp objects directly
        if isinstance(date_value, datetime):
            return date_value.strftime("%Y-%m-%d")
        try:
            import pandas as pd
            if isinstance(date_value, pd.Timestamp):
                return date_value.strftime("%Y-%m-%d")
        except ImportError:
            pass
        
        date_str = str(date_value).strip()
        
        if not date_str:
            return ""
        
        self.logger.info(f"_format_date input: '{date_str}' (original type: {type(date_value).__name__})")
        
        # Handle ISO datetime format with T separator (e.g., "2025-01-11T00:00:00")
        if "T" in date_str:
            try:
                date_str = date_str.split("T")[0]  # Take only the date part
            except Exception as e:
                self.logger.warning(f"Failed to parse ISO datetime '{date_str}': {str(e)}")
        
        # Handle space-separated datetime (e.g., "2025-01-15 00:00:00" from pandas str())
        if " " in date_str and "-" in date_str:
            try:
                date_str = date_str.split(" ")[0]  # Take only the date part
            except Exception as e:
                self.logger.warning(f"Failed to parse space-separated datetime '{date_str}': {str(e)}")
        
        # Normalize dashes to slashes to handle both DD-MM-YYYY and DD/MM/YYYY
        if "-" in date_str and len(date_str.split("-")[0]) <= 2:
            # If the first part is 1 or 2 characters, it's not YYYY-MM-DD. Treat dash as separator.
            date_str = date_str.replace("-", "/")

        # Already in correct format (YYYY-MM-DD)
        if "-" in date_str and len(date_str.split("-")[0]) == 4:
            return date_str
        
        # Convert slash-separated dates to YYYY-MM-DD
        # Handles DD/MM/YYYY (expected), MM/DD/YYYY (Excel US-locale CSV export),
        # D/M/YYYY, and YYYY/MM/DD variants
        if "/" in date_str:
            try:
                parts = date_str.split("/")
                if len(parts) == 3:
                    p0, p1, p2 = [p.strip() for p in parts]

                    if len(p0) == 4:
                        # YYYY/MM/DD format
                        year, month, day = p0, p1, p2
                    elif len(p2) == 4:
                        # Two-part ambiguity: DD/MM/YYYY vs MM/DD/YYYY
                        year = p2
                        a, b = int(p0), int(p1)
                        if a > 12:
                            # First part > 12 so it must be the day -> DD/MM/YYYY
                            day, month = str(a), str(b)
                        elif b > 12:
                            # Second part > 12 so it must be the day -> MM/DD/YYYY
                            month, day = str(a), str(b)
                        else:
                            # Both <= 12 — ambiguous; honour documented DD/MM/YYYY
                            day, month = str(a), str(b)
                    else:
                        # Fallback: assume DD/MM/YYYY (e.g. DD/MM/YY)
                        day, month, year = p0, p1, p2

                    month = month.zfill(2)
                    day = day.zfill(2)
                    parsed_date = datetime(int(year), int(month), int(day))
                    return parsed_date.strftime("%Y-%m-%d")
            except Exception as e:
                self.logger.warning(f"Failed to parse date '{date_str}': {str(e)}")
                return ""
        
        return date_str
    
    def _sanitize_doc_number(self, doc_number: str) -> str:
        """
        Sanitize and truncate document number to fit QuickBooks requirements.
        
        QuickBooks has a maximum length of 21 characters for DocNumber.
        This method removes spaces and truncates if necessary.
        
        Args:
            doc_number: Original document number
            
        Returns:
            Sanitized document number (max 21 chars)
        """
        if not doc_number:
            return ""
        
        # Remove extra spaces and replace remaining spaces with hyphens
        sanitized = doc_number.strip().replace(" ", "")
        
        # If still too long, take first 21 characters
        if len(sanitized) > 21:
            self.logger.warning(f"DocNumber '{doc_number}' ({len(sanitized)} chars) truncated to 21 chars: '{sanitized[:21]}'")
            sanitized = sanitized[:21]
        
        return sanitized
    
    def _clean_numeric(self, value: Any, default: float = 0.0) -> float:
        """
        Clean and parse a numeric value, handling various formats.
        
        Handles:
        - Strings with thousand separators (e.g., "2,500.00" -> 2500.0)
        - Strings with currency symbols (e.g., "$1,000" -> 1000.0)
        - Already numeric values (int, float)
        - Empty/None values (returns default)
        
        Args:
            value: The value to parse (string, int, float, or None)
            default: Default value if parsing fails (default: 0.0)
            
        Returns:
            Parsed float value or default
        """
        if value is None or value == "":
            return default
        
        # Already a number
        if isinstance(value, (int, float)):
            return float(value)
        
        # Convert to string and clean
        str_value = str(value).strip()
        
        if not str_value:
            return default
        
        try:
            # Remove currency symbols and whitespace
            cleaned = str_value.replace("$", "").replace("€", "").replace("£", "").replace("¥", "")
            cleaned = cleaned.replace("AED", "").replace("USD", "").replace("EUR", "").replace("GBP", "")
            cleaned = cleaned.strip()
            
            # Remove thousand separators (commas)
            cleaned = cleaned.replace(",", "")
            
            # Handle parentheses for negative numbers (e.g., "(100)" -> "-100")
            if cleaned.startswith("(") and cleaned.endswith(")"):
                cleaned = "-" + cleaned[1:-1]
            
            return float(cleaned) if cleaned else default
        except (ValueError, TypeError):
            return default

    def _compact_lookup_key(self, value: str) -> str:
        """Normalize a lookup string by removing non-alphanumeric characters."""
        return "".join(ch for ch in value.casefold() if ch.isalnum())

    def _normalize_currency_code(self, currency_value: Any) -> str:
        """Normalize currency representations to a 3-letter uppercase code when possible."""
        if isinstance(currency_value, dict):
            currency_value = (
                currency_value.get("value")
                or currency_value.get("name")
                or ""
            )

        if currency_value is None:
            return ""

        currency_code = str(currency_value).strip().upper()
        return currency_code

    def _extract_currency_exchange_values(self, source_row: Dict[str, Any]) -> Tuple[str, Any]:
        """Extract currency and exchange rate from flexible source field names.

        Uses explicit ``is not None`` checks so that valid-but-falsy values
        (e.g. ``0``, ``""``) are preserved instead of being silently skipped
        by a Python ``or``-chain.
        """
        currency_keys = [
            "Currency", "currency", "currency_code",
            "CurrencyCode", "CurrencyRef",
        ]
        currency_value = ""
        for key in currency_keys:
            val = source_row.get(key)
            if val is not None and val != "":
                currency_value = val
                break

        exchange_rate_keys = [
            "ExchangeRate", "Exchange Rate", "exchange_rate",
            "exchange rate", "Exchange rate", "Exchange_Rate",
            "FX Rate", "FXRate", "Rate of Exchange",
        ]
        exchange_rate: Any = None
        for key in exchange_rate_keys:
            val = source_row.get(key)
            if val is not None and val != "":
                exchange_rate = val
                break

        return self._normalize_currency_code(currency_value), exchange_rate

    def _extract_invoice_location(self, source_row: Dict[str, Any]) -> str:
        """Extract invoice location/department from flexible source column names."""
        location = (
            source_row.get("Location")
            or source_row.get("location")
            or source_row.get("Sale Location")
            or source_row.get("SaleLocation")
            or source_row.get("sale_location")
            or source_row.get("Sales Location")
            or source_row.get("SalesLocation")
            or source_row.get("sales_location")
            or source_row.get("Invoice Location")
            or source_row.get("InvoiceLocation")
            or source_row.get("invoice_location")
            or source_row.get("Department")
            or source_row.get("department")
            or ""
        )
        return str(location).strip() if location is not None else ""

    def _parse_exchange_rate(self, exchange_rate: Any) -> Optional[float]:
        """Parse an exchange rate and return None when missing/invalid."""
        if exchange_rate is None:
            return None

        exchange_rate_str = str(exchange_rate).strip()
        if not exchange_rate_str:
            return None

        parsed_exchange_rate = self._clean_numeric(exchange_rate, 0)
        return parsed_exchange_rate if parsed_exchange_rate > 0 else None

    def _get_cached_home_currency(self) -> str:
        """Return cached home currency, or empty string when unknown.

        IMPORTANT: This intentionally does NOT default to 'USD'.  Defaulting
        to USD caused foreign-currency USD transactions (submitted by companies
        whose real home currency is not USD) to silently lose CurrencyRef and
        ExchangeRate.
        """
        return self._normalize_currency_code(self._home_currency_code)

    def _apply_multicurrency_to_payload(
        self,
        payload: Dict[str, Any],
        currency_value: Any,
        exchange_rate: Any,
        home_currency: str,
        *,
        txn_label: str,
        entity_currency: Optional[str] = None,
        txn_date: Optional[str] = None
    ) -> None:
        """Apply CurrencyRef/ExchangeRate according to company home-currency rules.
        
        Args:
            payload: The transaction payload dict to modify.
            currency_value: Currency from spreadsheet input.
            exchange_rate: Exchange rate from spreadsheet input.
            home_currency: Company home currency.
            txn_label: Label for logging.
            entity_currency: Currency of the vendor/customer in QuickBooks.
                If provided, it overrides the spreadsheet currency to ensure
                the transaction currency matches the entity's currency in QB.
            txn_date: Optional transaction date (YYYY-MM-DD) used when
                fetching the exchange rate from QuickBooks as a fallback.
        """
        input_currency_code = self._normalize_currency_code(currency_value)
        entity_currency_code = self._normalize_currency_code(entity_currency) if entity_currency else None

        # When the entity (vendor/customer) has a known currency in QuickBooks,
        # it MUST be used as the transaction currency to avoid QB validation errors.
        if entity_currency_code:
            effective_currency = entity_currency_code
            if input_currency_code and input_currency_code != entity_currency_code:
                self.logger.warning(
                    f"{txn_label}: Input currency '{input_currency_code}' differs from "
                    f"vendor/customer currency '{entity_currency_code}' in QuickBooks. "
                    f"Using QB entity currency '{entity_currency_code}' to avoid validation errors."
                )
        else:
            effective_currency = input_currency_code

        if not effective_currency:
            return

        home_currency_code = self._normalize_currency_code(home_currency)

        # If the home currency could not be determined from the connected
        # company, we CANNOT safely compare it with the effective currency.
        # Treat the transaction as foreign-currency so CurrencyRef and
        # ExchangeRate are always preserved.
        if not home_currency_code:
            self.logger.warning(
                f"{txn_label}: Home currency is unknown (not fetched from QB). "
                f"Treating currency '{effective_currency}' as foreign currency "
                f"to preserve CurrencyRef and ExchangeRate."
            )
            # Fall through to foreign-currency handling below.
        elif effective_currency == home_currency_code:
            # Home-currency transaction: CurrencyRef is unnecessary (QB defaults
            # to home currency) and ExchangeRate is inapplicable.  Explicitly
            # setting CurrencyRef to the home currency in a multicurrency-enabled
            # QB company can trigger exchange-rate validation that is not needed.
            payload.pop("CurrencyRef", None)
            payload.pop("ExchangeRate", None)
            self.logger.info(
                f"{txn_label}: Effective currency '{effective_currency}' matches "
                f"home currency '{home_currency_code}'. Skipping CurrencyRef/ExchangeRate "
                f"(home-currency transaction)."
            )
            return

        # Foreign-currency transaction: set CurrencyRef and ExchangeRate.
        payload["CurrencyRef"] = {"value": effective_currency}

        parsed_exchange_rate = self._parse_exchange_rate(exchange_rate)
        if parsed_exchange_rate is None:
            # Fallback: fetch the current exchange rate from the QB ExchangeRate API
            # instead of silently defaulting to 1.0.
            fetched_rate = self.get_exchange_rate_sync(effective_currency, as_of_date=txn_date)
            if fetched_rate is not None and fetched_rate > 0:
                payload["ExchangeRate"] = fetched_rate
                self.logger.info(
                    f"{txn_label}: No exchange rate in spreadsheet; "
                    f"using QB rate {fetched_rate} for '{effective_currency}'."
                )
            else:
                self.logger.warning(
                    f"No valid exchange rate provided for {txn_label} in currency '{effective_currency}' "
                    f"and QB ExchangeRate API did not return a rate. Omitting ExchangeRate to let QB natively default."
                )
        else:
            payload["ExchangeRate"] = parsed_exchange_rate
            self.logger.info(
                f"{txn_label}: Using spreadsheet exchange rate {parsed_exchange_rate} "
                f"for currency '{effective_currency}'."
            )



    def _resolve_tax_code_from_cache(
        self,
        tax_codes_cache: Dict[str, Dict[str, Any]],
        tax_name: str,
        *,
        prefer_taxable: bool = True
    ) -> Optional[Dict[str, Any]]:
        """Resolve a tax code from pre-fetched cache using exact/normalized/fuzzy matching."""
        if not tax_codes_cache:
            return None

        tax_name_str = str(tax_name or "").strip()
        if tax_name_str:
            compact_tax_name = self._compact_lookup_key(tax_name_str)
            matched = (
                tax_codes_cache.get(tax_name_str)
                or tax_codes_cache.get(tax_name_str.casefold())
                or tax_codes_cache.get(compact_tax_name)
            )
            if matched:
                return matched

            if compact_tax_name:
                candidates: List[Dict[str, Any]] = []
                for cached_value in tax_codes_cache.values():
                    if not isinstance(cached_value, dict):
                        continue
                    cached_name = str(cached_value.get("name", "") or "").strip()
                    if not cached_name:
                        continue
                    cached_compact = self._compact_lookup_key(cached_name)
                    if (
                        compact_tax_name in cached_compact
                        or cached_compact in compact_tax_name
                    ):
                        candidates.append(cached_value)

                if candidates:
                    return min(
                        candidates,
                        key=lambda item: abs(
                            len(self._compact_lookup_key(str(item.get("name", "")))) - len(compact_tax_name)
                        )
                    )

        # Fallbacks when name is not resolvable
        if prefer_taxable:
            taxable_fallback = (
                tax_codes_cache.get("TAX")
                or tax_codes_cache.get("tax")
                or tax_codes_cache.get(self._compact_lookup_key("TAX"))
            )
            if taxable_fallback:
                return taxable_fallback

            for cached_value in tax_codes_cache.values():
                if not isinstance(cached_value, dict):
                    continue
                cached_name = str(cached_value.get("name", "") or "").casefold()
                if any(keyword in cached_name for keyword in ["standard", "rated", "vat", "tax"]):
                    return cached_value

        non_taxable_fallback = (
            tax_codes_cache.get("Out of Scope of Tax")
            or tax_codes_cache.get("out of scope of tax")
            or tax_codes_cache.get(self._compact_lookup_key("Out of Scope of Tax"))
            or tax_codes_cache.get("NON")
            or tax_codes_cache.get("non")
            or tax_codes_cache.get(self._compact_lookup_key("NON"))
        )
        return non_taxable_fallback
        
    async def get_company_info(self) -> Dict[str, Any]:
        """
        Fetch company information from QuickBooks using query API.
        
        Returns:
            Dict containing company details (name, ID, etc.)
        """
        try:
            self.logger.info(f"Fetching company info for realm_id: {self.realm_id}")
            
            # Use query endpoint with SELECT statement
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={
                    "query": "SELECT * FROM CompanyInfo",
                    "minorversion": "75"
                }
            )
            
            self.logger.info(f"Company info response received: {response.keys() if response else 'None'}")
            
            # Parse QueryResponse
            query_response = response.get("QueryResponse", {})
            company_info_list = query_response.get("CompanyInfo", [])
            
            if not company_info_list:
                self.logger.warning(f"No CompanyInfo in QueryResponse. Full response: {response}")
                company_data = {}
            else:
                company_data = company_info_list[0] if isinstance(company_info_list, list) else company_info_list
            
            result = {
                "company_id": self.realm_id,
                "company_name": company_data.get("CompanyName", "Unknown"),
                "legal_name": company_data.get("LegalName", ""),
                "email": company_data.get("Email", {}).get("Address", "") if isinstance(company_data.get("Email"), dict) else "",
                "country": company_data.get("Country", ""),
                "home_currency": self._normalize_currency_code(
                    company_data.get("HomeCurrencyRef", {}).get("value")
                    if isinstance(company_data.get("HomeCurrencyRef"), dict)
                    else ""
                )
            }

            # If HomeCurrencyRef was empty (e.g. single-currency QB company
            # that has multicurrency disabled), log a warning but do NOT
            # default to USD — the actual currency is unknown.
            if not result["home_currency"]:
                self.logger.warning(
                    "HomeCurrencyRef not set in QuickBooks CompanyInfo. "
                    "Home currency is unknown; multicurrency transactions "
                    "will preserve CurrencyRef/ExchangeRate as-is."
                )

            self._home_currency_code = result["home_currency"]
            
            self.logger.info(f"Parsed company info: {result}")
            return result
            
        except Exception as e:
            self.logger.error(f"Failed to fetch company info: {str(e)}", exc_info=True)
            raise

    async def get_home_currency(self, force_refresh: bool = False) -> str:
        """Get company home currency with caching.

        Returns the actual home currency from the connected QB company.
        Returns empty string if the home currency cannot be determined
        (never defaults to USD).
        """
        if self._home_currency_code and not force_refresh:
            return self._normalize_currency_code(self._home_currency_code)

        try:
            company_info = await self.get_company_info()
            home_currency = self._normalize_currency_code(company_info.get("home_currency"))
            self._home_currency_code = home_currency
            return home_currency
        except Exception as e:
            fallback_currency = self._get_cached_home_currency()
            self.logger.warning(
                f"Could not fetch home currency from QuickBooks ({str(e)}). "
                f"Using fallback home currency '{fallback_currency or '(unknown)'}' "
                f"(will NOT default to USD)."
            )
            return fallback_currency

    def get_home_currency_sync(self, force_refresh: bool = False) -> str:
        """Get company home currency synchronously with caching.

        Returns the actual home currency from the connected QB company.
        Returns empty string if the home currency cannot be determined
        (never defaults to USD).
        """
        if self._home_currency_code and not force_refresh:
            return self._normalize_currency_code(self._home_currency_code)

        try:
            query = "SELECT * FROM CompanyInfo"
            url = f"{self.base_url}/query"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params = {
                "query": query,
                "minorversion": "75"
            }

            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            if response.status_code == 200:
                payload = response.json()
                company_info_list = payload.get("QueryResponse", {}).get("CompanyInfo", [])
                if isinstance(company_info_list, list):
                    company_data = company_info_list[0] if company_info_list else {}
                elif isinstance(company_info_list, dict):
                    company_data = company_info_list
                else:
                    company_data = {}

                home_currency = self._normalize_currency_code(
                    company_data.get("HomeCurrencyRef", {}).get("value")
                    if isinstance(company_data.get("HomeCurrencyRef"), dict)
                    else ""
                )
                self._home_currency_code = home_currency
                self.logger.info(f"Resolved home currency (sync): {home_currency or '(not set in QB)'}") 
                return home_currency

            self.logger.warning(
                f"Failed to fetch company info for home currency (sync): HTTP {response.status_code}"
            )
        except Exception as e:
            self.logger.warning(
                f"Could not fetch home currency from QuickBooks (sync) ({str(e)}). "
                f"Using cached/fallback value."
            )

        return self._get_cached_home_currency()

    async def _get_track_departments_pref_async(self) -> Optional[bool]:
        """Return Preferences.AccountingInfoPrefs.TrackDepartments when available."""
        try:
            response = await self._make_request(
                method="GET",
                endpoint="/preferences",
                params={"minorversion": "75"}
            )
            preferences = response.get("Preferences", {}) if isinstance(response, dict) else {}
            accounting_info = preferences.get("AccountingInfoPrefs", {}) if isinstance(preferences, dict) else {}
            track_departments = accounting_info.get("TrackDepartments")

            if isinstance(track_departments, bool):
                return track_departments
            if isinstance(track_departments, str):
                lowered = track_departments.strip().casefold()
                if lowered in {"true", "false"}:
                    return lowered == "true"
            return None
        except Exception as pref_err:
            self.logger.warning(f"Could not read TrackDepartments preference (async): {pref_err}")
            return None

    def _get_track_departments_pref_sync(self) -> Optional[bool]:
        """Return Preferences.AccountingInfoPrefs.TrackDepartments when available (sync)."""
        try:
            url = f"{self.base_url}/preferences"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params = {"minorversion": "75"}
            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)
            if response.status_code != 200:
                self.logger.warning(
                    f"Failed to fetch preferences for TrackDepartments (sync): HTTP {response.status_code}"
                )
                return None

            payload = response.json()
            preferences = payload.get("Preferences", {}) if isinstance(payload, dict) else {}
            accounting_info = preferences.get("AccountingInfoPrefs", {}) if isinstance(preferences, dict) else {}
            track_departments = accounting_info.get("TrackDepartments")

            if isinstance(track_departments, bool):
                return track_departments
            if isinstance(track_departments, str):
                lowered = track_departments.strip().casefold()
                if lowered in {"true", "false"}:
                    return lowered == "true"
            return None
        except Exception as pref_err:
            self.logger.warning(f"Could not read TrackDepartments preference (sync): {pref_err}")
            return None
    
    async def find_customer(self, customer_name: str) -> Optional[Dict[str, Any]]:
        """
        Find customer by name in QuickBooks.
        
        Args:
            customer_name: Name of the customer to search
            
        Returns:
            Customer data if found, None otherwise
        """
        try:
            query = f"SELECT * FROM Customer WHERE DisplayName = '{customer_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            customers = query_response.get("Customer", [])
            
            if customers:
                customer = customers[0]
                self.logger.info(f"Found customer: {customer_name} (ID: {customer.get('Id')})")
                customer_data = {
                    "id": customer.get("Id"),
                    "name": customer.get("DisplayName"),
                    "fully_qualified_name": customer.get("FullyQualifiedName")
                }
                # Include CurrencyRef so invoice/sales-receipt formatters can
                # match the transaction currency to the customer's currency
                # (required in multicurrency-enabled QB companies).
                currency_ref = customer.get("CurrencyRef")
                if isinstance(currency_ref, dict) and currency_ref.get("value"):
                    customer_data["currency_code"] = currency_ref["value"]
                    self.logger.info(f"Customer '{customer_name}' currency: {currency_ref['value']}")
                return customer_data
            
            self.logger.warning(f"Customer not found: {customer_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding customer {customer_name}: {str(e)}")
            return None
    
    async def find_customers_batch(self, customer_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple customers by name in a single query for batch validation.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to fetch all customers at once, reducing API calls from N to 1.
        
        Args:
            customer_names: List of customer names to search
            
        Returns:
            Dict mapping customer_name -> customer_data (or None if not found)
        """
        if not customer_names:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Remove duplicates and empty names
            unique_names = list(set(name for name in customer_names if name))
            
            if not unique_names:
                return {}
            
            self.logger.info(f"Batch customer lookup: {len(unique_names)} unique customers")
            
            # QuickBooks has a limit on query length, so we may need to batch
            # Typically safe with ~50 names per query
            BATCH_SIZE = 50
            all_customers = []
            
            for i in range(0, len(unique_names), BATCH_SIZE):
                batch_names = unique_names[i:i + BATCH_SIZE]
                
                # Build IN clause with escaped names
                escaped_names = [name.replace("'", "\\'") for name in batch_names]
                in_clause = ", ".join(f"'{name}'" for name in escaped_names)
                
                query = f"SELECT * FROM Customer WHERE DisplayName IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query}
                )
                
                query_response = response.get("QueryResponse", {})
                customers = query_response.get("Customer", [])
                all_customers.extend(customers)
            
            # Build result dict
            for customer in all_customers:
                display_name = customer.get("DisplayName", "")
                customer_data = {
                    "id": customer.get("Id"),
                    "name": customer.get("DisplayName"),
                    "fully_qualified_name": customer.get("FullyQualifiedName")
                }
                # Include CurrencyRef so invoice/sales-receipt formatters can
                # match the transaction currency to the customer's currency
                # (required in multicurrency-enabled QB companies).
                currency_ref = customer.get("CurrencyRef")
                if isinstance(currency_ref, dict) and currency_ref.get("value"):
                    customer_data["currency_code"] = currency_ref["value"]
                result[display_name] = customer_data
            
            self.logger.info(f"Batch customer lookup: Found {len(result)}/{len(unique_names)} customers")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch customer lookup: {str(e)}")
            # Fall back to empty dict - individual lookups can be used as fallback
            return result

    async def create_customer(self, customer_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new customer in QuickBooks.
        
        Args:
            customer_data: Customer data with the following fields:
                - DisplayName (required): Customer display name
                - GivenName: First name
                - FamilyName: Last name
                - CompanyName: Company name
                - PrimaryEmailAddr: Email address dict with Address key
                - PrimaryPhone: Phone dict with FreeFormNumber key
                - BillAddr: Billing address dict
                - Notes: Customer notes
                
        Returns:
            Dict containing created customer info with id, name, etc.
        """
        try:
            self.logger.info(f"Creating customer: {customer_data.get('DisplayName')}")
            
            # Build customer payload
            payload = {}
            
            # Required field
            display_name = customer_data.get("DisplayName", "").strip()
            if not display_name:
                raise ValueError("DisplayName is required for creating a customer")
            payload["DisplayName"] = display_name
            
            # Optional name fields
            if customer_data.get("GivenName"):
                payload["GivenName"] = customer_data["GivenName"]
            if customer_data.get("FamilyName"):
                payload["FamilyName"] = customer_data["FamilyName"]
            if customer_data.get("MiddleName"):
                payload["MiddleName"] = customer_data["MiddleName"]
            if customer_data.get("Suffix"):
                payload["Suffix"] = customer_data["Suffix"]
            if customer_data.get("Title"):
                payload["Title"] = customer_data["Title"]
            
            # Company name
            if customer_data.get("CompanyName"):
                payload["CompanyName"] = customer_data["CompanyName"]
            
            # Email
            if customer_data.get("PrimaryEmailAddr"):
                if isinstance(customer_data["PrimaryEmailAddr"], dict):
                    payload["PrimaryEmailAddr"] = customer_data["PrimaryEmailAddr"]
                else:
                    payload["PrimaryEmailAddr"] = {"Address": customer_data["PrimaryEmailAddr"]}
            
            # Phone
            if customer_data.get("PrimaryPhone"):
                if isinstance(customer_data["PrimaryPhone"], dict):
                    payload["PrimaryPhone"] = customer_data["PrimaryPhone"]
                else:
                    payload["PrimaryPhone"] = {"FreeFormNumber": customer_data["PrimaryPhone"]}
            
            # Mobile
            if customer_data.get("Mobile"):
                if isinstance(customer_data["Mobile"], dict):
                    payload["Mobile"] = customer_data["Mobile"]
                else:
                    payload["Mobile"] = {"FreeFormNumber": customer_data["Mobile"]}
            
            # Fax
            if customer_data.get("Fax"):
                if isinstance(customer_data["Fax"], dict):
                    payload["Fax"] = customer_data["Fax"]
                else:
                    payload["Fax"] = {"FreeFormNumber": customer_data["Fax"]}
            
            # Website
            if customer_data.get("WebAddr"):
                if isinstance(customer_data["WebAddr"], dict):
                    payload["WebAddr"] = customer_data["WebAddr"]
                else:
                    payload["WebAddr"] = {"URI": customer_data["WebAddr"]}
            
            # Billing Address
            if customer_data.get("BillAddr"):
                if isinstance(customer_data["BillAddr"], dict):
                    payload["BillAddr"] = customer_data["BillAddr"]
                else:
                    # Parse as simple address line
                    payload["BillAddr"] = {"Line1": customer_data["BillAddr"]}
            
            # Shipping Address
            if customer_data.get("ShipAddr"):
                if isinstance(customer_data["ShipAddr"], dict):
                    payload["ShipAddr"] = customer_data["ShipAddr"]
                else:
                    payload["ShipAddr"] = {"Line1": customer_data["ShipAddr"]}
            
            # Notes
            if customer_data.get("Notes"):
                payload["Notes"] = customer_data["Notes"]
            
            # Tax Registration Number (TRN)
            if customer_data.get("ResaleNum"):
                payload["ResaleNum"] = customer_data["ResaleNum"]
            
            # Print name on check
            if customer_data.get("PrintOnCheckName"):
                payload["PrintOnCheckName"] = customer_data["PrintOnCheckName"]
            
            # Log the payload
            self.logger.info(f"Customer payload: {json.dumps(payload, indent=2)}")
            
            # Make API request
            response = await self._make_request(
                method="POST",
                endpoint="/customer",
                data=payload,
                params={"minorversion": "75"}
            )
            
            customer = response.get("Customer", {})
            
            self.logger.info(f"Created customer: {customer.get('DisplayName')} (ID: {customer.get('Id')})")
            
            return {
                "success": True,
                "id": customer.get("Id"),
                "name": customer.get("DisplayName"),
                "fully_qualified_name": customer.get("FullyQualifiedName"),
                "sync_token": customer.get("SyncToken"),
                "active": customer.get("Active", True)
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create customer: {str(e)}")
            raise
    
    async def find_vendor(self, vendor_name: str) -> Optional[Dict[str, Any]]:
        """
        Find vendor by name in QuickBooks.
        
        Args:
            vendor_name: Name of the vendor to search
            
        Returns:
            Vendor data if found, None otherwise
        """
        try:
            query = f"SELECT * FROM Vendor WHERE DisplayName = '{vendor_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            vendors = query_response.get("Vendor", [])
            
            if vendors:
                vendor = vendors[0]
                self.logger.info(f"Found vendor: {vendor_name} (ID: {vendor.get('Id')})")
                vendor_currency = vendor.get("CurrencyRef", {}).get("value", None)
                return {
                    "id": vendor.get("Id"),
                    "name": vendor.get("DisplayName"),
                    "fully_qualified_name": vendor.get("FullyQualifiedName"),
                    "currency": vendor_currency
                }
            
            self.logger.warning(f"Vendor not found: {vendor_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding vendor {vendor_name}: {str(e)}")
            return None
    
    async def find_vendors_batch(self, vendor_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple vendors by name in a single query for batch validation.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to fetch all vendors at once, reducing API calls from N to 1.
        
        Args:
            vendor_names: List of vendor names to search
            
        Returns:
            Dict mapping vendor_name -> vendor_data (or None if not found)
        """
        if not vendor_names:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Remove duplicates and empty names
            unique_names = list(set(name for name in vendor_names if name))
            
            if not unique_names:
                return {}
            
            self.logger.info(f"Batch vendor lookup: {len(unique_names)} unique vendors")
            
            # QuickBooks has a limit on query length, batch if needed
            BATCH_SIZE = 50
            all_vendors = []
            
            for i in range(0, len(unique_names), BATCH_SIZE):
                batch_names = unique_names[i:i + BATCH_SIZE]
                
                # Build IN clause with escaped names
                escaped_names = [name.replace("'", "\\'") for name in batch_names]
                in_clause = ", ".join(f"'{name}'" for name in escaped_names)
                
                query = f"SELECT * FROM Vendor WHERE DisplayName IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query}
                )
                
                query_response = response.get("QueryResponse", {})
                vendors = query_response.get("Vendor", [])
                all_vendors.extend(vendors)
            
            # Build result dict
            for vendor in all_vendors:
                display_name = vendor.get("DisplayName", "")
                vendor_currency = vendor.get("CurrencyRef", {}).get("value", None)
                result[display_name] = {
                    "id": vendor.get("Id"),
                    "name": vendor.get("DisplayName"),
                    "fully_qualified_name": vendor.get("FullyQualifiedName"),
                    "currency": vendor_currency
                }
            
            self.logger.info(f"Batch vendor lookup: Found {len(result)}/{len(unique_names)} vendors")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch vendor lookup: {str(e)}")
            return result

    async def get_vendor_currency(self, vendor_id: str) -> Optional[str]:
        """
        Fetch the currency assigned to a vendor in QuickBooks.

        Args:
            vendor_id: The QuickBooks Vendor ID.

        Returns:
            The vendor's currency code (e.g. "USD") or None if unavailable.
        """
        try:
            query = f"SELECT CurrencyRef FROM Vendor WHERE Id = '{vendor_id}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            vendors = response.get("QueryResponse", {}).get("Vendor", [])
            if vendors:
                currency_ref = vendors[0].get("CurrencyRef", {})
                currency_code = currency_ref.get("value")
                if currency_code:
                    self.logger.info(f"Vendor {vendor_id} currency: {currency_code}")
                    return currency_code
            self.logger.warning(f"Could not determine currency for vendor {vendor_id}")
            return None
        except Exception as e:
            self.logger.error(f"Error fetching vendor currency for {vendor_id}: {str(e)}")
            return None

    async def get_customer_currency(self, customer_id: str) -> Optional[str]:
        """
        Fetch the currency assigned to a customer in QuickBooks.

        Args:
            customer_id: The QuickBooks Customer ID.

        Returns:
            The customer's currency code (e.g. "USD") or None if unavailable.
        """
        try:
            query = f"SELECT CurrencyRef FROM Customer WHERE Id = '{customer_id}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            customers = response.get("QueryResponse", {}).get("Customer", [])
            if customers:
                currency_ref = customers[0].get("CurrencyRef", {})
                currency_code = currency_ref.get("value")
                if currency_code:
                    self.logger.info(f"Customer {customer_id} currency: {currency_code}")
                    return currency_code
            self.logger.warning(f"Could not determine currency for customer {customer_id}")
            return None
        except Exception as e:
            self.logger.error(f"Error fetching customer currency for {customer_id}: {str(e)}")
            return None

    def get_customer_currency_sync(self, customer_id: str) -> Optional[str]:
        """
        Fetch the currency assigned to a customer in QuickBooks (synchronous version).

        Uses a direct httpx.get call for use in synchronous invoice formatters.

        Args:
            customer_id: The QuickBooks Customer ID.

        Returns:
            The customer's currency code (e.g. "USD") or None if unavailable.
        """
        try:
            query = f"SELECT CurrencyRef FROM Customer WHERE Id = '{customer_id}'"
            url = f"{self.base_url}/query"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params = {"query": query, "minorversion": "75"}

            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            if response.status_code == 200:
                customers = response.json().get("QueryResponse", {}).get("Customer", [])
                if customers:
                    currency_code = customers[0].get("CurrencyRef", {}).get("value")
                    if currency_code:
                        self.logger.info(f"Customer {customer_id} currency (sync): {currency_code}")
                        return currency_code
            else:
                self.logger.warning(f"Failed to fetch customer {customer_id} currency: HTTP {response.status_code}")
            return None
        except Exception as e:
            self.logger.error(f"Error fetching customer currency (sync) for {customer_id}: {str(e)}")
            return None

    def get_vendor_currency_sync(self, vendor_id: str) -> Optional[str]:
        """
        Fetch the currency assigned to a vendor in QuickBooks (synchronous version).

        Uses a direct httpx.get call for use in synchronous bill formatters.

        Args:
            vendor_id: The QuickBooks Vendor ID.

        Returns:
            The vendor's currency code (e.g. "USD") or None if unavailable.
        """
        try:
            query = f"SELECT CurrencyRef FROM Vendor WHERE Id = '{vendor_id}'"
            url = f"{self.base_url}/query"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params = {"query": query, "minorversion": "75"}

            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            if response.status_code == 200:
                vendors = response.json().get("QueryResponse", {}).get("Vendor", [])
                if vendors:
                    currency_code = vendors[0].get("CurrencyRef", {}).get("value")
                    if currency_code:
                        self.logger.info(f"Vendor {vendor_id} currency (sync): {currency_code}")
                        return currency_code
            else:
                self.logger.warning(f"Failed to fetch vendor {vendor_id} currency: HTTP {response.status_code}")
            return None
        except Exception as e:
            self.logger.error(f"Error fetching vendor currency (sync) for {vendor_id}: {str(e)}")
            return None

    def get_exchange_rate_sync(self, source_currency: str, as_of_date: Optional[str] = None) -> Optional[float]:
        """
        Fetch the exchange rate from QuickBooks for a given currency (synchronous).

        Calls the QB ``/exchangerate`` endpoint which returns the rate
        relative to the company's home currency.

        Args:
            source_currency: 3-letter ISO currency code (e.g. ``"USD"``).
            as_of_date: Optional date in ``YYYY-MM-DD`` format.  Defaults to today.

        Returns:
            The exchange rate as a float, or ``None`` on failure.
        """
        if not source_currency:
            return None

        try:
            url = f"{self.base_url}/exchangerate"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params: Dict[str, str] = {
                "sourcecurrencycode": source_currency,
                "minorversion": "75"
            }
            if as_of_date:
                params["asofdate"] = as_of_date

            self.logger.info(
                f"Fetching QB exchange rate for {source_currency}"
                + (f" as of {as_of_date}" if as_of_date else "")
            )

            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            if response.status_code == 200:
                data = response.json()
                rate = data.get("ExchangeRate", {}).get("Rate")
                if rate is not None:
                    rate_float = float(rate)
                    self.logger.info(
                        f"QB exchange rate for {source_currency}: {rate_float}"
                    )
                    return rate_float
                self.logger.warning(
                    f"QB exchangerate response for {source_currency} had no Rate field: {data}"
                )
            else:
                self.logger.warning(
                    f"Failed to fetch exchange rate for {source_currency}: HTTP {response.status_code}"
                )
            return None
        except Exception as e:
            self.logger.error(f"Error fetching exchange rate for {source_currency}: {str(e)}")
            return None

    def _find_tax_code_sync(self, tax_name: str) -> Optional[Dict[str, Any]]:
        """
        Find tax code by name in QuickBooks (synchronous version).

        Used by synchronous bill formatters that cannot use async find_tax_code.

        Args:
            tax_name: Name of the tax code to search.

        Returns:
            Dict with ``id`` and ``name`` keys if found, else ``None``.
        """
        if not tax_name:
            return None

        tax_name = str(tax_name).strip()
        if not tax_name:
            return None

        try:
            query = f"SELECT * FROM TaxCode WHERE Name = '{tax_name}'"
            url = f"{self.base_url}/query"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            params = {"query": query, "minorversion": "75"}

            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            if response.status_code == 200:
                tax_codes = response.json().get("QueryResponse", {}).get("TaxCode", [])
                if tax_codes:
                    tax_code = tax_codes[0]
                    self.logger.info(f"Found tax code (sync): {tax_name} (ID: {tax_code.get('Id')})")
                    return {
                        "id": tax_code.get("Id"),
                        "name": tax_code.get("Name")
                    }
            else:
                self.logger.warning(f"Failed to fetch tax code '{tax_name}': HTTP {response.status_code}")

            self.logger.warning(f"Tax code not found (sync): {tax_name}")
            return None
        except Exception as e:
            self.logger.error(f"Error finding tax code (sync) '{tax_name}': {str(e)}")
            return None

    def _find_department_sync(self, department_name: str) -> Optional[Dict[str, Any]]:
        """
        Find a location by name in QuickBooks (synchronous version).

        QBO API note: The QBO API entity is called "Department" but this
        corresponds to the **Location** (Sale Location) feature in the QBO UI.
        ``DepartmentRef`` on transactions sets the Sale Location field.

        Args:
            department_name: Name of the location to search.

        Returns:
            Dict with ``id``, ``name``, and ``fully_qualified_name`` keys if found, else ``None``.
        """
        if not department_name:
            return None

        department_name = str(department_name).strip()
        if not department_name:
            return None

        try:
            url = f"{self.base_url}/query"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }

            # Department is the canonical API entity for Sale Location in QBO.
            params = {"query": "SELECT * FROM Department MAXRESULTS 1000", "minorversion": "75"}
            response = httpx.get(url, headers=headers, params=params, timeout=self.timeout)

            all_departments = []
            if response.status_code == 200:
                all_departments = response.json().get("QueryResponse", {}).get("Department", [])

            if not all_departments:
                track_departments = self._get_track_departments_pref_sync()
                if track_departments is False:
                    self.logger.warning(
                        "TrackDepartments is disabled in QuickBooks Preferences. "
                        "Enable Locations/Departments in QuickBooks settings to map sale location."
                    )
                elif track_departments is True:
                    self.logger.warning(
                        "TrackDepartments is enabled, but no Department entities were returned. "
                        "Verify Locations are configured and active in QuickBooks."
                    )
                self.logger.warning(f"No Department entities found (sync) for '{department_name}'")
                return None

            requested_lower = department_name.casefold()
            requested_compact = self._compact_lookup_key(department_name)

            # Exact case-insensitive match first
            for dept in all_departments:
                dept_name = str(dept.get("Name", "") or "").strip()
                dept_fqn = str(dept.get("FullyQualifiedName", "") or "").strip()
                if dept_name.casefold() == requested_lower or dept_fqn.casefold() == requested_lower:
                    self.logger.info(f"Found location (sync): {department_name} (ID: {dept.get('Id')})")
                    return {
                        "id": dept.get("Id"),
                        "name": dept.get("Name"),
                        "fully_qualified_name": dept.get("FullyQualifiedName")
                    }

            # Compact/fuzzy match
            if requested_compact:
                for dept in all_departments:
                    dept_name = str(dept.get("Name", "") or "").strip()
                    dept_compact = self._compact_lookup_key(dept_name)
                    if dept_compact and (requested_compact in dept_compact or dept_compact in requested_compact):
                        self.logger.info(f"Found location (sync, fuzzy): {department_name} -> {dept_name} (ID: {dept.get('Id')})")
                        return {
                            "id": dept.get("Id"),
                            "name": dept.get("Name"),
                            "fully_qualified_name": dept.get("FullyQualifiedName")
                        }

            self.logger.warning(f"Department/Location name not found (sync): {department_name}")
            return None
        except Exception as e:
            self.logger.error(f"Error finding department (sync) '{department_name}': {str(e)}")
            return None

    async def create_vendor(self, vendor_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new vendor in QuickBooks.
        
        Args:
            vendor_data: Vendor data with the following fields:
                - DisplayName (required): Vendor display name
                - GivenName: First name
                - FamilyName: Last name
                - CompanyName: Company name
                - PrimaryEmailAddr: Email address
                - PrimaryPhone: Phone number
                - BillAddr: Billing address
                
        Returns:
            Dict containing created vendor info with id, name, etc.
        """
        try:
            self.logger.info(f"Creating vendor: {vendor_data.get('DisplayName')}")
            
            # Build vendor payload
            payload = {}
            
            # Required field
            display_name = vendor_data.get("DisplayName", "").strip()
            if not display_name:
                raise ValueError("DisplayName is required for creating a vendor")
            payload["DisplayName"] = display_name
            
            # Optional name fields
            if vendor_data.get("GivenName"):
                payload["GivenName"] = vendor_data["GivenName"]
            if vendor_data.get("FamilyName"):
                payload["FamilyName"] = vendor_data["FamilyName"]
            
            # Company name
            if vendor_data.get("CompanyName"):
                payload["CompanyName"] = vendor_data["CompanyName"]
            
            # Email
            if vendor_data.get("PrimaryEmailAddr"):
                if isinstance(vendor_data["PrimaryEmailAddr"], dict):
                    payload["PrimaryEmailAddr"] = vendor_data["PrimaryEmailAddr"]
                else:
                    payload["PrimaryEmailAddr"] = {"Address": vendor_data["PrimaryEmailAddr"]}
            
            # Phone
            if vendor_data.get("PrimaryPhone"):
                if isinstance(vendor_data["PrimaryPhone"], dict):
                    payload["PrimaryPhone"] = vendor_data["PrimaryPhone"]
                else:
                    payload["PrimaryPhone"] = {"FreeFormNumber": vendor_data["PrimaryPhone"]}
            
            # Currency (only if multi-currency is enabled and differs from home currency)
            if vendor_data.get("CurrencyRef"):
                currency_code = vendor_data["CurrencyRef"]
                home_currency = await self.get_home_currency()
                if self._normalize_currency_code(currency_code) != home_currency:
                    payload["CurrencyRef"] = {"value": currency_code}
                    self.logger.info(f"Setting vendor currency to: {currency_code}")
                else:
                    self.logger.info(
                        f"Vendor currency '{currency_code}' matches home currency "
                        f"'{home_currency}'. Omitting CurrencyRef."
                    )
            
            # Billing Address
            if vendor_data.get("BillAddr"):
                if isinstance(vendor_data["BillAddr"], dict):
                    payload["BillAddr"] = vendor_data["BillAddr"]
                else:
                    payload["BillAddr"] = {"Line1": vendor_data["BillAddr"]}
            
            # Log the payload
            self.logger.info(f"Vendor payload: {json.dumps(payload, indent=2)}")
            
            # Make API request
            response = await self._make_request(
                method="POST",
                endpoint="/vendor",
                data=payload,
                params={"minorversion": "75"}
            )
            
            vendor = response.get("Vendor", {})
            
            self.logger.info(f"Created vendor: {vendor.get('DisplayName')} (ID: {vendor.get('Id')})")
            
            return {
                "success": True,
                "id": vendor.get("Id"),
                "name": vendor.get("DisplayName"),
                "fully_qualified_name": vendor.get("FullyQualifiedName"),
                "sync_token": vendor.get("SyncToken"),
                "active": vendor.get("Active", True)
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create vendor: {str(e)}")
            raise
    
    async def find_item(self, item_name: str) -> Optional[Dict[str, Any]]:
        """
        Find item/product/service by name in QuickBooks.
        
        Args:
            item_name: Name of the item to search
            
        Returns:
            Item data if found, None otherwise
        """
        try:
            # Try to find by Name first. Use case-insensitive matching logic on our end if we can.
            query = f"SELECT * FROM Item WHERE Name = '{item_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            items = query_response.get("Item", [])
            
            # If standard query doesn't work, maybe it was a minor case/space issue? Note: QBO 'Name' is typically case-insensitive in queries, but trailing spaces might fail.
            if not items and item_name != item_name.strip():
                query = f"SELECT * FROM Item WHERE Name = '{item_name.strip()}'"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query}
                )
                query_response = response.get("QueryResponse", {})
                items = query_response.get("Item", [])
                
            if not items:
                # One last attempt with batch query style
                # Sometimes special characters or case mismatches cause issues in direct equals.
                query = "SELECT * FROM Item MAXRESULTS 1000"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query}
                )
                all_items = response.get("QueryResponse", {}).get("Item", [])
                
                # Manual fallback check
                for item in all_items:
                    if str(item.get("Name", "")).strip().lower() == str(item_name).strip().lower():
                        items = [item]
                        break
            
            if items:
                item = items[0]
                self.logger.info(f"Found item: {item_name} (ID: {item.get('Id')})")
                return {
                    "id": item.get("Id"),
                    "name": item.get("Name"),
                    "type": item.get("Type")
                }
            
            self.logger.warning(f"Item not found: {item_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding item {item_name}: {str(e)}")
            return None
    
    async def find_tax_code(self, tax_name: str) -> Optional[Dict[str, Any]]:
        """
        Find tax code by name in QuickBooks.
        
        Args:
            tax_name: Name of the tax code to search
            
        Returns:
            Tax code data if found, None otherwise
        """
        try:
            if not tax_name:
                return None

            tax_name = str(tax_name).strip()

            # Try to find by Name first
            query = f"SELECT * FROM TaxCode WHERE Name = '{tax_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            tax_codes = query_response.get("TaxCode", [])
            
            if tax_codes:
                tax_code = tax_codes[0]
                self.logger.info(f"Found tax code: {tax_name} (ID: {tax_code.get('Id')})")
                return {
                    "id": tax_code.get("Id"),
                    "name": tax_code.get("Name")
                }
            
            self.logger.warning(f"Tax code not found: {tax_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding tax code {tax_name}: {str(e)}")
            return None
    
    async def find_items_batch(self, item_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple items/products/services by name in a single query.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to fetch all items at once, reducing API calls from N to 1.
        
        Args:
            item_names: List of item names to search
            
        Returns:
            Dict mapping item_name -> item_data (or None if not found)
        """
        if not item_names:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Remove duplicates, empty names, and default "Services"
            unique_names = list(set(name for name in item_names if name and name != "Services"))
            
            if not unique_names:
                return {}
            
            self.logger.info(f"Batch item lookup: {len(unique_names)} unique items")
            
            # QuickBooks has query limits, batch if needed
            BATCH_SIZE = 50
            all_items = []
            
            for i in range(0, len(unique_names), BATCH_SIZE):
                batch_names = unique_names[i:i + BATCH_SIZE]
                
                # Build IN clause with escaped names
                escaped_names = [name.replace("'", "\\'") for name in batch_names]
                in_clause = ", ".join(f"'{name}'" for name in escaped_names)
                
                query = f"SELECT * FROM Item WHERE Name IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query}
                )
                
                query_response = response.get("QueryResponse", {})
                items = query_response.get("Item", [])
                all_items.extend(items)
            
            # Build result dict
            for item in all_items:
                i_name = str(item.get("Name", "")).strip()
                result[i_name] = {
                    "id": item.get("Id"),
                    "name": item.get("Name"),
                    "type": item.get("Type")
                }
                # Add lowercase version for case-insensitive lookup
                result[i_name.lower()] = result[i_name]
            
            self.logger.info(f"Batch item lookup: Found {len(all_items)}/{len(unique_names)} items")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch item lookup: {str(e)}")
            return result
    
    async def find_tax_codes_batch(self, tax_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple tax codes by name in a single query.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to fetch all tax codes at once, reducing API calls from N to 1.
        
        Args:
            tax_names: List of tax code names to search
            
        Returns:
            Dict mapping tax_name -> tax_code_data (or None if not found)
        """
        if not tax_names:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            def _compact_tax_name(value: str) -> str:
                return "".join(ch for ch in value.casefold() if ch.isalnum())

            # Remove duplicates/empties and normalize whitespace
            normalized_input_names = []
            for tax_name in tax_names:
                if tax_name is None:
                    continue
                cleaned_name = str(tax_name).strip()
                if cleaned_name:
                    normalized_input_names.append(cleaned_name)

            unique_names = list(set(normalized_input_names))
            
            if not unique_names:
                return {}
            
            self.logger.info(f"Batch tax code lookup: {len(unique_names)} unique tax codes")

            # Fetch all tax codes once and match locally with normalized keys.
            query = "SELECT * FROM TaxCode MAXRESULTS 1000"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )

            query_response = response.get("QueryResponse", {})
            all_tax_codes = query_response.get("TaxCode", [])

            tax_codes_by_normalized_name: Dict[str, Dict[str, Any]] = {}
            tax_codes_by_compact_name: Dict[str, Dict[str, Any]] = {}
            for tax_code in all_tax_codes:
                qb_tax_name = str(tax_code.get("Name", "") or "").strip()
                if not qb_tax_name:
                    continue
                tax_code_data = {
                    "id": tax_code.get("Id"),
                    "name": tax_code.get("Name")
                }
                normalized_key = qb_tax_name.casefold()
                compact_key = _compact_tax_name(qb_tax_name)

                tax_codes_by_normalized_name[normalized_key] = tax_code_data
                if compact_key:
                    tax_codes_by_compact_name[compact_key] = tax_code_data

            # Build result with both original and normalized keys for robust lookup
            for requested_name in unique_names:
                normalized_requested = requested_name.casefold()
                compact_requested = _compact_tax_name(requested_name)

                matched_tax = (
                    tax_codes_by_normalized_name.get(normalized_requested)
                    or tax_codes_by_compact_name.get(compact_requested)
                )

                # Fallback: fuzzy contains match on compact names
                if not matched_tax and compact_requested:
                    fuzzy_candidates: List[Dict[str, Any]] = []
                    for qb_compact_name, tax_code_data in tax_codes_by_compact_name.items():
                        if compact_requested in qb_compact_name or qb_compact_name in compact_requested:
                            fuzzy_candidates.append(tax_code_data)

                    if fuzzy_candidates:
                        # Deterministic choice: closest name length to requested
                        matched_tax = min(
                            fuzzy_candidates,
                            key=lambda item: abs(len(_compact_tax_name(str(item.get("name", "")))) - len(compact_requested))
                        )
                        self.logger.info(
                            f"Batch tax code fuzzy match: '{requested_name}' -> '{matched_tax.get('name')}'"
                        )

                if matched_tax:
                    result[requested_name] = matched_tax
                    result[normalized_requested] = matched_tax
                    if compact_requested:
                        result[compact_requested] = matched_tax
            
            self.logger.info(f"Batch tax code lookup: Found {len(result)}/{len(unique_names)} tax codes")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch tax code lookup: {str(e)}")
            return result

    async def find_terms_batch(self, term_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple sales terms by name in a single query and map to QuickBooks term IDs.

        Args:
            term_names: List of term names from extracted data

        Returns:
            Dict with multiple lookup keys mapped to term data {id, name}
        """
        if not term_names:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            normalized_input_names = []
            for term_name in term_names:
                if term_name is None:
                    continue
                cleaned_name = str(term_name).strip()
                if cleaned_name:
                    normalized_input_names.append(cleaned_name)

            unique_names = list(set(normalized_input_names))

            if not unique_names:
                return {}

            self.logger.info(f"Batch term lookup: {len(unique_names)} unique terms")

            query = "SELECT * FROM Term MAXRESULTS 1000"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )

            query_response = response.get("QueryResponse", {})
            all_terms = query_response.get("Term", [])

            terms_by_normalized_name: Dict[str, Dict[str, Any]] = {}
            terms_by_compact_name: Dict[str, Dict[str, Any]] = {}
            terms_by_id: Dict[str, Dict[str, Any]] = {}
            terms_by_due_days: Dict[str, Dict[str, Any]] = {}

            for term in all_terms:
                term_name = str(term.get("Name", "") or "").strip()
                if not term_name:
                    continue

                term_data = {
                    "id": term.get("Id"),
                    "name": term.get("Name"),
                    "due_days": term.get("DueDays")
                }

                normalized_key = term_name.casefold()
                compact_key = self._compact_lookup_key(term_name)

                terms_by_normalized_name[normalized_key] = term_data
                if compact_key:
                    terms_by_compact_name[compact_key] = term_data

                term_id = str(term.get("Id", "") or "").strip()
                if term_id:
                    terms_by_id[term_id] = term_data

                due_days_value = term.get("DueDays")
                if due_days_value is not None and str(due_days_value).strip() != "":
                    due_days_str = str(due_days_value).strip()
                    if due_days_str not in terms_by_due_days:
                        terms_by_due_days[due_days_str] = term_data

                    due_days_compact = self._compact_lookup_key(f"net {due_days_str}")
                    if due_days_compact:
                        terms_by_compact_name[due_days_compact] = term_data

            for requested_name in unique_names:
                normalized_requested = requested_name.casefold()
                compact_requested = self._compact_lookup_key(requested_name)
                requested_digits_match = re.search(r"\d+", requested_name)
                requested_due_days = requested_digits_match.group(0) if requested_digits_match else ""

                matched_term = (
                    terms_by_id.get(requested_name)
                    or terms_by_normalized_name.get(normalized_requested)
                    or terms_by_compact_name.get(compact_requested)
                )

                if not matched_term and requested_due_days:
                    matched_term = terms_by_due_days.get(requested_due_days)
                    if matched_term:
                        self.logger.info(
                            f"Batch term due-days match: '{requested_name}' -> '{matched_term.get('name')}'"
                        )

                if not matched_term and compact_requested:
                    fuzzy_candidates: List[Dict[str, Any]] = []
                    for qb_compact_name, term_data in terms_by_compact_name.items():
                        if compact_requested in qb_compact_name or qb_compact_name in compact_requested:
                            fuzzy_candidates.append(term_data)

                    if fuzzy_candidates:
                        matched_term = min(
                            fuzzy_candidates,
                            key=lambda item: abs(
                                len(self._compact_lookup_key(str(item.get("name", "")))) - len(compact_requested)
                            )
                        )
                        self.logger.info(
                            f"Batch term fuzzy match: '{requested_name}' -> '{matched_term.get('name')}'"
                        )

                if matched_term:
                    result[requested_name] = matched_term
                    result[normalized_requested] = matched_term
                    if compact_requested:
                        result[compact_requested] = matched_term
                    if requested_due_days:
                        result[requested_due_days] = matched_term

            self.logger.info(f"Batch term lookup: Found {len(result)}/{len(unique_names)} terms")
            return result

        except Exception as e:
            self.logger.error(f"Error in batch term lookup: {str(e)}")
            return result

    async def find_departments_batch(self, department_names: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple locations (sale locations) by name in a single query.

        QBO API note: The QBO API entity is called "Department" but this
        corresponds to the **Location** (Sale Location) feature in the QBO UI.
        ``DepartmentRef`` on transactions sets the Sale Location field.

        Args:
            department_names: List of location names from extracted data

        Returns:
            Dict with multiple lookup keys mapped to location data {id, name, fully_qualified_name}
        """
        if not department_names:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            normalized_input_names = []
            for department_name in department_names:
                if department_name is None:
                    continue
                cleaned_name = str(department_name).strip()
                if cleaned_name:
                    normalized_input_names.append(cleaned_name)

            unique_names = list(set(normalized_input_names))

            if not unique_names:
                return {}

            self.logger.info(f"Batch department lookup: {len(unique_names)} unique departments")

            # Department is the canonical API entity for Sale Location in QBO.
            query = "SELECT * FROM Department MAXRESULTS 1000"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            query_response = response.get("QueryResponse", {})
            all_departments = query_response.get("Department", [])

            if all_departments:
                dept_names = [str(d.get("Name", "")) for d in all_departments]
                self.logger.info(
                    f"QBO returned {len(all_departments)} Department entities: {dept_names}"
                )
            else:
                track_departments = await self._get_track_departments_pref_async()
                if track_departments is False:
                    self.logger.warning(
                        "TrackDepartments is disabled in QuickBooks Preferences. "
                        "Enable Locations/Departments in QuickBooks settings to map sale location."
                    )
                elif track_departments is True:
                    self.logger.warning(
                        "TrackDepartments is enabled, but no Department entities were returned. "
                        "Verify Locations are configured and active in QuickBooks."
                    )
                self.logger.warning(
                    f"QBO returned 0 Department entities. "
                    f"Requested locations ({unique_names}) cannot be resolved. "
                    f"Ensure locations are configured in QuickBooks under Settings > Locations."
                )

            departments_by_normalized_name: Dict[str, Dict[str, Any]] = {}
            departments_by_compact_name: Dict[str, Dict[str, Any]] = {}

            for department in all_departments:
                department_name = str(department.get("Name", "") or "").strip()
                if not department_name:
                    continue

                department_fqn = str(department.get("FullyQualifiedName", "") or "").strip()
                department_data = {
                    "id": department.get("Id"),
                    "name": department.get("Name"),
                    "fully_qualified_name": department.get("FullyQualifiedName")
                }

                normalized_key = department_name.casefold()
                compact_key = self._compact_lookup_key(department_name)

                departments_by_normalized_name[normalized_key] = department_data
                if compact_key:
                    departments_by_compact_name[compact_key] = department_data

                if department_fqn:
                    fqn_normalized = department_fqn.casefold()
                    fqn_compact = self._compact_lookup_key(department_fqn)
                    departments_by_normalized_name[fqn_normalized] = department_data
                    if fqn_compact:
                        departments_by_compact_name[fqn_compact] = department_data

            for requested_name in unique_names:
                normalized_requested = requested_name.casefold()
                compact_requested = self._compact_lookup_key(requested_name)

                matched_department = (
                    departments_by_normalized_name.get(normalized_requested)
                    or departments_by_compact_name.get(compact_requested)
                )

                if not matched_department and compact_requested:
                    fuzzy_candidates: List[Dict[str, Any]] = []
                    for qb_compact_name, department_data in departments_by_compact_name.items():
                        if compact_requested in qb_compact_name or qb_compact_name in compact_requested:
                            fuzzy_candidates.append(department_data)

                    if fuzzy_candidates:
                        matched_department = min(
                            fuzzy_candidates,
                            key=lambda item: abs(
                                len(self._compact_lookup_key(str(item.get("name", "")))) - len(compact_requested)
                            )
                        )
                        self.logger.info(
                            f"Batch department fuzzy match: '{requested_name}' -> '{matched_department.get('name')}'"
                        )

                if matched_department:
                    result[requested_name] = matched_department
                    result[normalized_requested] = matched_department
                    if compact_requested:
                        result[compact_requested] = matched_department
                else:
                    available_names = [str(d.get("Name", "")) for d in all_departments]
                    self.logger.warning(
                        f"Location '{requested_name}' not matched in QBO Department entities. "
                        f"Available departments: {available_names}"
                    )

            self.logger.info(
                f"Batch department lookup: Found {len(result)}/{len(unique_names)} departments"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch department lookup: {str(e)}")
            return result

    async def find_sales_term(self, term_name: str) -> Optional[Dict[str, Any]]:
        """Find a single sales term by name (or close match) and return QuickBooks term data."""
        if not term_name:
            return None

        term_name_str = str(term_name).strip()
        if not term_name_str:
            return None

        matched_terms = await self.find_terms_batch([term_name_str])
        compact_key = self._compact_lookup_key(term_name_str)
        return (
            matched_terms.get(term_name_str)
            or matched_terms.get(term_name_str.casefold())
            or matched_terms.get(compact_key)
        )

    async def find_department(self, department_name: str) -> Optional[Dict[str, Any]]:
        """Find a single location by name (or close match).

        QBO API note: The API entity is called "Department" but maps to
        the **Location** (Sale Location) feature in the QBO UI.
        """
        if not department_name:
            return None

        department_name_str = str(department_name).strip()
        if not department_name_str:
            return None

        matched_departments = await self.find_departments_batch([department_name_str])
        compact_key = self._compact_lookup_key(department_name_str)
        return (
            matched_departments.get(department_name_str)
            or matched_departments.get(department_name_str.casefold())
            or matched_departments.get(compact_key)
        )
    
    async def find_account(self, account_identifier: str) -> Optional[Dict[str, Any]]:
        """
        Find expense account by name or account number in QuickBooks.
        
        Args:
            account_identifier: Account name or number to search
            
        Returns:
            Account data if found, None otherwise
        """
        try:
            # Try to find by Name first
            query = f"SELECT * FROM Account WHERE Name = '{account_identifier}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            accounts = query_response.get("Account", [])
            
            if accounts:
                account = accounts[0]
                self.logger.info(f"Found account: {account_identifier} (ID: {account.get('Id')})")
                return {
                    "id": account.get("Id"),
                    "name": account.get("Name"),
                    "account_type": account.get("AccountType")
                }
            
            # If not found by name, try searching by AcctNum (account number)
            query = f"SELECT * FROM Account WHERE AcctNum = '{account_identifier}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            accounts = query_response.get("Account", [])
            
            if accounts:
                account = accounts[0]
                self.logger.info(f"Found account by number: {account_identifier} (ID: {account.get('Id')})")
                return {
                    "id": account.get("Id"),
                    "name": account.get("Name"),
                    "account_type": account.get("AccountType")
                }
            
            self.logger.warning(f"Account not found: {account_identifier}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding account {account_identifier}: {str(e)}")
            return None

    async def find_non_bank_account(self, account_name: str) -> Optional[Dict[str, Any]]:
        """
        Find a Chart of Accounts entry by name, excluding Bank-type accounts.
        
        Used to check if a payment's customer name actually corresponds to a GL
        account (e.g. a liability, expense, or equity account) rather than a
        customer.  If found, the payment can be deposited directly to that account
        instead of Suspense.
        
        Args:
            account_name: Name to look up in the Chart of Accounts
            
        Returns:
            Account data dict (id, name, account_type) if found and NOT a Bank
            account, None otherwise
        """
        try:
            if not account_name or not account_name.strip():
                return None

            self.logger.info(f"[COA LOOKUP] Checking if '{account_name}' exists as a non-bank account in Chart of Accounts")
            
            account = await self.find_account(account_name.strip())
            if not account:
                self.logger.info(f"[COA LOOKUP] '{account_name}' not found in Chart of Accounts")
                return None

            account_type = (account.get("account_type") or "").strip()
            if account_type == "Bank":
                self.logger.info(
                    f"[COA LOOKUP] '{account_name}' is a Bank account (type={account_type}), skipping"
                )
                return None

            self.logger.info(
                f"[COA LOOKUP] '{account_name}' found as non-bank account: "
                f"ID={account['id']}, Name={account['name']}, Type={account_type}"
            )
            return account

        except Exception as e:
            self.logger.error(f"[COA LOOKUP] Error checking account '{account_name}': {str(e)}")
            return None
    
    async def find_accounts_batch(self, account_identifiers: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Find multiple accounts by name or number in a single query.
        
        OPTIMIZATION: Instead of N individual queries, this fetches all accounts
        at once and matches locally, reducing API calls from N to 1.
        
        Args:
            account_identifiers: List of account names or numbers to search
            
        Returns:
            Dict mapping account_identifier -> account_data
        """
        if not account_identifiers:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Remove duplicates and empty identifiers
            unique_identifiers = list(set(ident for ident in account_identifiers if ident))
            
            if not unique_identifiers:
                return {}
            
            self.logger.info(f"Batch account lookup: {len(unique_identifiers)} unique accounts")
            
            # Fetch ALL accounts once (accounts are typically < 200)
            query = "SELECT * FROM Account MAXRESULTS 1000"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query}
            )
            
            query_response = response.get("QueryResponse", {})
            all_accounts = query_response.get("Account", [])
            
            # Build lookup dicts for fast matching
            accounts_by_name: Dict[str, Dict[str, Any]] = {}
            accounts_by_number: Dict[str, Dict[str, Any]] = {}
            
            for account in all_accounts:
                acc_name = account.get("Name", "")
                acc_num = account.get("AcctNum", "")
                acc_data = {
                    "id": account.get("Id"),
                    "name": account.get("Name"),
                    "account_type": account.get("AccountType")
                }
                if acc_name:
                    accounts_by_name[acc_name] = acc_data
                if acc_num:
                    accounts_by_number[acc_num] = acc_data
            
            # Match each identifier to an account
            for identifier in unique_identifiers:
                # Try name first
                if identifier in accounts_by_name:
                    result[identifier] = accounts_by_name[identifier]
                # Try account number
                elif identifier in accounts_by_number:
                    result[identifier] = accounts_by_number[identifier]
                # Try extracting number from "#### Account Name" format
                else:
                    parts = identifier.split(maxsplit=1)
                    if parts and parts[0].isdigit():
                        acc_num = parts[0]
                        if acc_num in accounts_by_number:
                            result[identifier] = accounts_by_number[acc_num]
            
            self.logger.info(f"Batch account lookup: Found {len(result)}/{len(unique_identifiers)} accounts")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch account lookup: {str(e)}")
            return result

    async def find_invoice_by_doc_number(self, doc_number: str) -> Optional[Dict[str, Any]]:
        """
        Check if an invoice with the given DocNumber already exists in QuickBooks.
        
        Args:
            doc_number: Invoice document number to search for
            
        Returns:
            Invoice data if found, None otherwise
        """
        try:
            # Sanitize doc_number the same way it would be when creating
            sanitized_doc_number = self._sanitize_doc_number(doc_number)
            
            self.logger.info(f"Checking for existing invoice with DocNumber: {sanitized_doc_number}")
            
            # Query for invoice by DocNumber
            query = f"SELECT * FROM Invoice WHERE DocNumber = '{sanitized_doc_number}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            query_response = response.get("QueryResponse", {})
            invoices = query_response.get("Invoice", [])
            
            if invoices:
                invoice = invoices[0]
                self.logger.info(f"Found existing invoice: DocNumber={sanitized_doc_number}, ID={invoice.get('Id')}")
                return {
                    "id": invoice.get("Id"),
                    "doc_number": invoice.get("DocNumber"),
                    "total_amount": invoice.get("TotalAmt"),
                    "balance": invoice.get("Balance"),
                    "customer_name": invoice.get("CustomerRef", {}).get("name", "")
                }
            
            self.logger.info(f"No existing invoice found with DocNumber: {sanitized_doc_number}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error checking for existing invoice {doc_number}: {str(e)}")
            return None

    async def find_payment_by_ref_number(self, payment_ref_num: str) -> Optional[Dict[str, Any]]:
        """
        Check if a Payment with the given PaymentRefNum already exists in QuickBooks.

        Args:
            payment_ref_num: Payment reference number to search for

        Returns:
            Payment data if found, None otherwise
        """
        try:
            sanitized_ref = str(payment_ref_num or "").strip()
            if not sanitized_ref:
                return None

            escaped_ref = sanitized_ref.replace("'", "\\'")
            self.logger.info(f"Checking for existing payment with PaymentRefNum: {sanitized_ref}")

            query = (
                "SELECT Id, PaymentRefNum, TotalAmt, TxnDate, CustomerRef "
                f"FROM Payment WHERE PaymentRefNum = '{escaped_ref}'"
            )
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            query_response = response.get("QueryResponse", {})
            payments = query_response.get("Payment", [])
            if payments:
                payment = payments[0]
                self.logger.info(
                    f"Found existing payment: PaymentRefNum={payment.get('PaymentRefNum')}, "
                    f"ID={payment.get('Id')}"
                )
                return {
                    "id": payment.get("Id"),
                    "payment_ref_num": payment.get("PaymentRefNum"),
                    "total_amount": payment.get("TotalAmt"),
                    "txn_date": payment.get("TxnDate"),
                    "customer_name": payment.get("CustomerRef", {}).get("name", "")
                }

            self.logger.info(f"No existing payment found with PaymentRefNum: {sanitized_ref}")
            return None

        except Exception as e:
            self.logger.error(f"Error checking payment duplicate for ref '{payment_ref_num}': {str(e)}")
            return None

    async def find_deposit_by_doc_number(self, doc_number: str) -> Optional[Dict[str, Any]]:
        """
        Check if a Deposit with the given DocNumber already exists in QuickBooks.

        Args:
            doc_number: Reference/document number to search as Deposit DocNumber

        Returns:
            Deposit data if found, None otherwise
        """
        try:
            sanitized_doc_number = self._sanitize_doc_number(str(doc_number or ""))
            if not sanitized_doc_number:
                return None

            escaped_doc_number = sanitized_doc_number.replace("'", "\\'")
            self.logger.info(
                f"Checking for existing deposit with DocNumber: {sanitized_doc_number}"
            )

            query = (
                "SELECT Id, DocNumber, TotalAmt, TxnDate, DepositToAccountRef "
                f"FROM Deposit WHERE DocNumber = '{escaped_doc_number}'"
            )
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            query_response = response.get("QueryResponse", {})
            deposits = query_response.get("Deposit", [])

            if deposits:
                deposit = deposits[0]
                self.logger.info(
                    f"Found existing deposit: DocNumber={deposit.get('DocNumber')}, "
                    f"ID={deposit.get('Id')}"
                )
                return {
                    "id": deposit.get("Id"),
                    "doc_number": deposit.get("DocNumber"),
                    "total_amount": deposit.get("TotalAmt"),
                    "txn_date": deposit.get("TxnDate"),
                    "deposit_to_account": deposit.get("DepositToAccountRef", {}).get("name", "")
                }

            self.logger.info(
                f"No existing deposit found with DocNumber: {sanitized_doc_number}"
            )
            return None

        except Exception as e:
            self.logger.error(
                f"Error checking deposit duplicate for doc_number '{doc_number}': {str(e)}"
            )
            return None

    async def find_bill_payment_by_doc_number_and_account(
        self,
        doc_number: str,
        account_name: str = ""
    ) -> Optional[Dict[str, Any]]:
        """
        Check if a BillPayment with the given DocNumber already exists in QuickBooks.

        If account_name is provided, only return a match when the existing BillPayment
        uses the same payment account (CheckPayment.BankAccountRef or
        CreditCardPayment.CCAccountRef).

        Args:
            doc_number: BillPayment reference/document number
            account_name: Optional payment account name for scoped matching

        Returns:
            BillPayment data if found (and account matches when provided), else None
        """
        try:
            sanitized_doc_number = self._sanitize_doc_number(str(doc_number or ""))
            if not sanitized_doc_number:
                return None

            normalized_account = str(account_name or "").strip().lower()
            escaped_doc_number = sanitized_doc_number.replace("'", "\\'")

            self.logger.info(
                f"Checking for existing BillPayment with DocNumber: {sanitized_doc_number} "
                f"(Account: {account_name or 'ANY'})"
            )

            query = (
                "SELECT * FROM BillPayment "
                f"WHERE DocNumber = '{escaped_doc_number}'"
            )
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            query_response = response.get("QueryResponse", {})
            bill_payments = query_response.get("BillPayment", [])

            if isinstance(bill_payments, dict):
                bill_payments = [bill_payments]

            if not bill_payments:
                self.logger.info(
                    f"No existing BillPayment found with DocNumber: {sanitized_doc_number}"
                )
                return None

            for bp in bill_payments:
                check_account = (
                    bp.get("CheckPayment", {})
                    .get("BankAccountRef", {})
                    .get("name", "")
                )
                cc_account = (
                    bp.get("CreditCardPayment", {})
                    .get("CCAccountRef", {})
                    .get("name", "")
                )
                vendor_account = bp.get("VendorRef", {}).get("name", "")
                existing_account = check_account or cc_account

                account_matches = (
                    not normalized_account or
                    normalized_account in {
                        str(existing_account or "").strip().lower(),
                        str(vendor_account or "").strip().lower(),
                    }
                )

                if account_matches:
                    self.logger.info(
                        f"Found existing BillPayment duplicate: DocNumber={bp.get('DocNumber')}, "
                        f"ID={bp.get('Id')}, Account={existing_account or 'N/A'}"
                    )
                    return {
                        "id": bp.get("Id"),
                        "doc_number": bp.get("DocNumber"),
                        "total_amount": bp.get("TotalAmt"),
                        "txn_date": bp.get("TxnDate"),
                        "vendor_name": vendor_account,
                        "account_name": existing_account,
                    }

            self.logger.info(
                f"BillPayment DocNumber '{sanitized_doc_number}' exists, "
                f"but not for account '{account_name}'"
            )
            return None

        except Exception as e:
            self.logger.error(
                f"Error checking BillPayment duplicate for doc_number '{doc_number}': {str(e)}"
            )
            return None

    async def find_payments_by_ref_numbers_batch(
        self, ref_numbers: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch check for existing Payments by PaymentRefNum.

        OPTIMIZATION: Instead of N individual queries this uses a single query
        with IN clause to check all ref numbers at once.

        Args:
            ref_numbers: List of payment reference numbers to search

        Returns:
            Dict mapping ref_number -> payment_data for existing payments
        """
        if not ref_numbers:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            unique_refs = list(set(r for r in ref_numbers if r and str(r).strip()))
            if not unique_refs:
                return {}

            self.logger.info(f"Batch payment duplicate check: {len(unique_refs)} ref numbers")

            BATCH_SIZE = 50
            all_payments = []

            for i in range(0, len(unique_refs), BATCH_SIZE):
                batch_refs = unique_refs[i:i + BATCH_SIZE]
                escaped_refs = [str(r).strip().replace("'", "\\'") for r in batch_refs]
                in_clause = ", ".join(f"'{r}'" for r in escaped_refs)

                query = (
                    "SELECT Id, PaymentRefNum, TotalAmt, TxnDate, CustomerRef "
                    f"FROM Payment WHERE PaymentRefNum IN ({in_clause})"
                )
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )

                payments = response.get("QueryResponse", {}).get("Payment", [])
                if isinstance(payments, dict):
                    payments = [payments]
                all_payments.extend(payments)

            for payment in all_payments:
                ref_num = payment.get("PaymentRefNum", "")
                if ref_num:
                    result[ref_num] = {
                        "id": payment.get("Id"),
                        "payment_ref_num": ref_num,
                        "total_amount": payment.get("TotalAmt"),
                        "txn_date": payment.get("TxnDate"),
                        "customer_name": payment.get("CustomerRef", {}).get("name", "")
                    }

            self.logger.info(
                f"Batch payment check: Found {len(result)} existing payments (duplicates)"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch payment lookup: {str(e)}")
            return result

    async def find_bill_payments_by_doc_numbers_batch(
        self, doc_numbers: List[str]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Batch check for existing BillPayments by DocNumber.

        Returns a mapping of doc_number -> list of BillPayment records.
        Each record includes payment account info so callers can perform
        account-scoped duplicate detection locally.

        Args:
            doc_numbers: List of bill payment document/reference numbers

        Returns:
            Dict mapping doc_number -> list of matching BillPayment dicts
        """
        if not doc_numbers:
            return {}

        result: Dict[str, List[Dict[str, Any]]] = {}

        try:
            sanitized_map: Dict[str, str] = {}
            for doc_num in doc_numbers:
                if doc_num:
                    sanitized = self._sanitize_doc_number(str(doc_num))
                    if sanitized:
                        sanitized_map[sanitized] = doc_num

            unique_doc_numbers = list(sanitized_map.keys())
            if not unique_doc_numbers:
                return {}

            self.logger.info(
                f"Batch bill payment duplicate check: {len(unique_doc_numbers)} doc numbers"
            )

            BATCH_SIZE = 50
            all_bill_payments = []

            for i in range(0, len(unique_doc_numbers), BATCH_SIZE):
                batch_docs = unique_doc_numbers[i:i + BATCH_SIZE]
                escaped_docs = [doc.replace("'", "\\'") for doc in batch_docs]
                in_clause = ", ".join(f"'{doc}'" for doc in escaped_docs)

                query = f"SELECT * FROM BillPayment WHERE DocNumber IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )

                bps = response.get("QueryResponse", {}).get("BillPayment", [])
                if isinstance(bps, dict):
                    bps = [bps]
                all_bill_payments.extend(bps)

            for bp in all_bill_payments:
                doc_num_from_qb = bp.get("DocNumber", "")
                original_doc = sanitized_map.get(doc_num_from_qb, doc_num_from_qb)

                check_account = (
                    bp.get("CheckPayment", {})
                    .get("BankAccountRef", {})
                    .get("name", "")
                )
                cc_account = (
                    bp.get("CreditCardPayment", {})
                    .get("CCAccountRef", {})
                    .get("name", "")
                )
                vendor_account = bp.get("VendorRef", {}).get("name", "")

                entry = {
                    "id": bp.get("Id"),
                    "doc_number": doc_num_from_qb,
                    "total_amount": bp.get("TotalAmt"),
                    "txn_date": bp.get("TxnDate"),
                    "vendor_name": vendor_account,
                    "account_name": check_account or cc_account,
                }

                result.setdefault(original_doc, []).append(entry)

            self.logger.info(
                f"Batch bill payment check: Found {len(result)} doc numbers with existing payments"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch bill payment lookup: {str(e)}")
            return result

    async def verify_bank_accounts_batch(
        self, account_names: List[str]
    ) -> Dict[str, Dict[str, str]]:
        """
        Batch verify multiple bank accounts in a single API call.

        Fetches all Bank-type accounts once and matches locally.

        Args:
            account_names: List of bank account names to verify

        Returns:
            Dict mapping account_name -> {id, name, type} for matched bank accounts
        """
        if not account_names:
            return {}

        result: Dict[str, Dict[str, str]] = {}

        try:
            unique_names = list(set(n for n in account_names if n and str(n).strip()))
            if not unique_names:
                return {}

            self.logger.info(f"Batch bank account verification: {len(unique_names)} accounts")

            query = "SELECT Id, Name, AccountType FROM Account WHERE AccountType = 'Bank' MAXRESULTS 500"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            bank_accounts = response.get("QueryResponse", {}).get("Account", [])

            # Build lookup dicts
            by_name_exact: Dict[str, Dict[str, str]] = {}
            by_name_lower: Dict[str, Dict[str, str]] = {}
            for acct in bank_accounts:
                acct_name = acct.get("Name", "")
                acct_data = {
                    "id": acct.get("Id", ""),
                    "name": acct_name,
                    "type": "Bank"
                }
                by_name_exact[acct_name] = acct_data
                by_name_lower[acct_name.lower()] = acct_data

            for name in unique_names:
                name_stripped = str(name).strip()
                if name_stripped in by_name_exact:
                    result[name] = by_name_exact[name_stripped]
                elif name_stripped.lower() in by_name_lower:
                    result[name] = by_name_lower[name_stripped.lower()]

            self.logger.info(
                f"Batch bank account verification: Found {len(result)}/{len(unique_names)}"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch bank account verification: {str(e)}")
            return result

    async def find_payment_methods_batch(
        self, method_names: List[str]
    ) -> Dict[str, Dict[str, str]]:
        """
        Batch find payment methods with a single API call.

        Fetches all payment methods once and matches locally using
        exact, normalized and fuzzy strategies.

        Args:
            method_names: List of payment method names to resolve

        Returns:
            Dict mapping original_name -> {id, name} for matched methods
        """
        if not method_names:
            return {}

        result: Dict[str, Dict[str, str]] = {}

        try:
            unique_names = list(set(n for n in method_names if n and str(n).strip()))
            if not unique_names:
                return {}

            self.logger.info(f"Batch payment method lookup: {len(unique_names)} methods")

            query = "SELECT * FROM PaymentMethod"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            all_methods = response.get("QueryResponse", {}).get("PaymentMethod", [])
            if not all_methods:
                self.logger.warning("No payment methods found in QuickBooks")
                return {}

            active_methods = [m for m in all_methods if m.get("Active", True)]
            candidate_methods = active_methods if active_methods else all_methods

            # Pre-compute lookup structures
            methods_by_casefold: Dict[str, Dict[str, str]] = {}
            methods_by_compact: Dict[str, Dict[str, str]] = {}
            methods_compact_list = []  # (compact, data) for fuzzy matching

            for method in candidate_methods:
                method_name = str(method.get("Name", "") or "").strip()
                if not method_name:
                    continue
                data = {"id": method.get("Id"), "name": method_name}
                methods_by_casefold[method_name.casefold()] = data
                compact_key = self._compact_lookup_key(method_name)
                methods_by_compact[compact_key] = data
                methods_compact_list.append((compact_key, data))

            for name in unique_names:
                name_stripped = str(name).strip()
                if not name_stripped:
                    continue

                name_cf = name_stripped.casefold()
                name_compact = self._compact_lookup_key(name_stripped)

                # 1) Exact case-insensitive
                if name_cf in methods_by_casefold:
                    result[name] = methods_by_casefold[name_cf]
                    continue

                # 2) Normalized exact
                if name_compact in methods_by_compact:
                    result[name] = methods_by_compact[name_compact]
                    continue

                # 3) Fuzzy contains
                if name_compact:
                    fuzzy_candidates = [
                        (ck, d)
                        for ck, d in methods_compact_list
                        if name_compact in ck or ck in name_compact
                    ]
                    if fuzzy_candidates:
                        best = min(
                            fuzzy_candidates,
                            key=lambda x: abs(len(x[0]) - len(name_compact))
                        )
                        result[name] = best[1]

            self.logger.info(
                f"Batch payment method lookup: Found {len(result)}/{len(unique_names)}"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch payment method lookup: {str(e)}")
            return result

    async def find_non_bank_accounts_batch(
        self, account_names: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch check which names correspond to non-bank Chart of Accounts entries.

        Fetches all accounts once and matches locally, excluding Bank type.

        Args:
            account_names: List of account names to check

        Returns:
            Dict mapping account_name -> account data for matched non-bank accounts
        """
        if not account_names:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            unique_names = list(set(n for n in account_names if n and str(n).strip()))
            if not unique_names:
                return {}

            self.logger.info(f"Batch non-bank account lookup: {len(unique_names)} names")

            query = "SELECT * FROM Account WHERE AccountType != 'Bank' MAXRESULTS 1000"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            all_accounts = response.get("QueryResponse", {}).get("Account", [])

            by_name_exact: Dict[str, Dict[str, Any]] = {}
            by_name_lower: Dict[str, Dict[str, Any]] = {}
            for acct in all_accounts:
                acct_name = acct.get("Name", "")
                acct_data = {
                    "id": acct.get("Id"),
                    "name": acct_name,
                    "account_type": acct.get("AccountType", "")
                }
                by_name_exact[acct_name] = acct_data
                by_name_lower[acct_name.lower()] = acct_data

            for name in unique_names:
                name_stripped = str(name).strip()
                if name_stripped in by_name_exact:
                    result[name] = by_name_exact[name_stripped]
                elif name_stripped.lower() in by_name_lower:
                    result[name] = by_name_lower[name_stripped.lower()]

            self.logger.info(
                f"Batch non-bank account lookup: Found {len(result)}/{len(unique_names)}"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch non-bank account lookup: {str(e)}")
            return result

    async def find_deposits_by_doc_numbers_batch(
        self, doc_numbers: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch check for existing Deposits by DocNumber.

        Args:
            doc_numbers: List of deposit doc numbers to check

        Returns:
            Dict mapping doc_number -> deposit_data for existing deposits
        """
        if not doc_numbers:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            sanitized_map: Dict[str, str] = {}
            for doc_num in doc_numbers:
                if doc_num:
                    sanitized = self._sanitize_doc_number(str(doc_num))
                    if sanitized:
                        sanitized_map[sanitized] = doc_num

            unique_docs = list(sanitized_map.keys())
            if not unique_docs:
                return {}

            self.logger.info(
                f"Batch deposit duplicate check: {len(unique_docs)} doc numbers"
            )

            BATCH_SIZE = 50
            all_deposits = []

            for i in range(0, len(unique_docs), BATCH_SIZE):
                batch_docs = unique_docs[i:i + BATCH_SIZE]
                escaped_docs = [doc.replace("'", "\\'") for doc in batch_docs]
                in_clause = ", ".join(f"'{doc}'" for doc in escaped_docs)

                query = (
                    "SELECT Id, DocNumber, TotalAmt, TxnDate, DepositToAccountRef "
                    f"FROM Deposit WHERE DocNumber IN ({in_clause})"
                )
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )

                deposits = response.get("QueryResponse", {}).get("Deposit", [])
                if isinstance(deposits, dict):
                    deposits = [deposits]
                all_deposits.extend(deposits)

            for deposit in all_deposits:
                doc_num_qb_raw = str(deposit.get("DocNumber", "") or "")
                doc_num_qb_sanitized = self._sanitize_doc_number(doc_num_qb_raw)
                lookup_key = doc_num_qb_sanitized or doc_num_qb_raw
                original_doc = sanitized_map.get(lookup_key, lookup_key)

                deposit_data = {
                    "id": deposit.get("Id"),
                    "doc_number": doc_num_qb_raw,
                    "total_amount": deposit.get("TotalAmt"),
                    "txn_date": deposit.get("TxnDate"),
                    "deposit_to_account": deposit.get(
                        "DepositToAccountRef", {}
                    ).get("name", "")
                }

                result[lookup_key] = deposit_data
                if original_doc and original_doc != lookup_key:
                    result[original_doc] = deposit_data

            self.logger.info(
                f"Batch deposit check: Found {len(result)} existing deposits"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch deposit lookup: {str(e)}")
            return result

    async def find_purchases_by_doc_numbers_batch(
        self, doc_numbers: List[str]
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch check for existing Purchase (Check) transactions by DocNumber.

        Args:
            doc_numbers: List of purchase/check doc numbers to check

        Returns:
            Dict mapping sanitized_doc_number (and original input alias) -> purchase_data
        """
        if not doc_numbers:
            return {}

        result: Dict[str, Dict[str, Any]] = {}

        try:
            sanitized_map: Dict[str, str] = {}
            for doc_num in doc_numbers:
                if doc_num:
                    sanitized = self._sanitize_doc_number(str(doc_num))
                    if sanitized:
                        sanitized_map[sanitized] = str(doc_num)

            unique_docs = list(sanitized_map.keys())
            if not unique_docs:
                return {}

            self.logger.info(
                f"Batch purchase duplicate check: {len(unique_docs)} doc numbers"
            )

            BATCH_SIZE = 50
            all_purchases: List[Dict[str, Any]] = []

            for i in range(0, len(unique_docs), BATCH_SIZE):
                batch_docs = unique_docs[i:i + BATCH_SIZE]
                escaped_docs = [doc.replace("'", "\\'") for doc in batch_docs]
                in_clause = ", ".join(f"'{doc}'" for doc in escaped_docs)

                query = (
                    "SELECT Id, DocNumber, TotalAmt, TxnDate, PaymentType, AccountRef "
                    f"FROM Purchase WHERE DocNumber IN ({in_clause})"
                )
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )

                purchases = response.get("QueryResponse", {}).get("Purchase", [])
                if isinstance(purchases, dict):
                    purchases = [purchases]
                all_purchases.extend(purchases)

            for purchase in all_purchases:
                doc_num_qb_raw = str(purchase.get("DocNumber", "") or "")
                doc_num_qb_sanitized = self._sanitize_doc_number(doc_num_qb_raw)
                lookup_key = doc_num_qb_sanitized or doc_num_qb_raw
                original_doc = sanitized_map.get(lookup_key, lookup_key)

                purchase_data = {
                    "id": purchase.get("Id"),
                    "doc_number": doc_num_qb_raw,
                    "total_amount": purchase.get("TotalAmt"),
                    "txn_date": purchase.get("TxnDate"),
                    "payment_type": purchase.get("PaymentType", ""),
                    "account_name": purchase.get("AccountRef", {}).get("name", ""),
                }

                result[lookup_key] = purchase_data
                if original_doc and original_doc != lookup_key:
                    result[original_doc] = purchase_data

            self.logger.info(
                f"Batch purchase check: Found {len(result)} existing purchases"
            )
            return result

        except Exception as e:
            self.logger.error(f"Error in batch purchase lookup: {str(e)}")
            return result

    async def find_invoices_by_doc_numbers_batch(self, doc_numbers: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Check if invoices with the given DocNumbers already exist in QuickBooks.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to check all doc_numbers at once, reducing API calls from N to 1.
        
        Args:
            doc_numbers: List of invoice document numbers to search for
            
        Returns:
            Dict mapping doc_number -> invoice_data for existing invoices
        """
        if not doc_numbers:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Sanitize and dedupe doc numbers
            sanitized_map: Dict[str, str] = {}  # sanitized -> original
            for doc_num in doc_numbers:
                if doc_num:
                    sanitized = self._sanitize_doc_number(doc_num)
                    sanitized_map[sanitized] = doc_num
            
            unique_doc_numbers = list(sanitized_map.keys())
            
            if not unique_doc_numbers:
                return {}
            
            self.logger.info(f"Batch invoice duplicate check: {len(unique_doc_numbers)} doc numbers")
            
            # QuickBooks has query limits, batch if needed
            BATCH_SIZE = 50
            all_invoices = []
            
            for i in range(0, len(unique_doc_numbers), BATCH_SIZE):
                batch_docs = unique_doc_numbers[i:i + BATCH_SIZE]
                
                # Build IN clause with escaped doc numbers
                escaped_docs = [doc.replace("'", "\\'") for doc in batch_docs]
                in_clause = ", ".join(f"'{doc}'" for doc in escaped_docs)
                
                query = f"SELECT Id, DocNumber, TotalAmt, Balance, CustomerRef FROM Invoice WHERE DocNumber IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                
                query_response = response.get("QueryResponse", {})
                invoices = query_response.get("Invoice", [])
                all_invoices.extend(invoices)
            
            # Build result dict - map back to original doc numbers
            for invoice in all_invoices:
                inv_doc_number = invoice.get("DocNumber", "")
                # Find the original doc number (pre-sanitization)
                original_doc = sanitized_map.get(inv_doc_number, inv_doc_number)
                
                result[original_doc] = {
                    "id": invoice.get("Id"),
                    "doc_number": invoice.get("DocNumber"),
                    "total_amount": invoice.get("TotalAmt"),
                    "balance": invoice.get("Balance"),
                    "customer_name": invoice.get("CustomerRef", {}).get("name", "")
                }
            
            self.logger.info(f"Batch invoice check: Found {len(result)} existing invoices (duplicates)")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch invoice lookup: {str(e)}")
            return result

    async def get_or_create_suspense_account(self) -> Dict[str, str]:
        """
        Find or create a GL Account named 'Suspense' (Other Current Liability).
        
        This account is used to book payments when the customer name is missing.
        The money is recorded in the bank, balanced against Suspense, allowing
        accountants to reclassify it later once they identify the source.
        
        Returns:
            Dictionary with id and name of the Suspense account
        """
        try:
            self.logger.info("=== SUSPENSE LOGIC: Looking for 'Suspense' GL Account ===")
            
            # 1. Try to find existing 'Suspense' account
            suspense = await self.find_account("Suspense")
            if suspense:
                self.logger.info(f"Found existing Suspense account: ID={suspense['id']}, Name={suspense['name']}")
                return suspense

            # 2. Create if not found
            self.logger.info("Suspense account not found. Creating 'Suspense' GL Account...")
            payload = {
                "Name": "Suspense",
                "AccountType": "Other Current Liability", 
                "AccountSubType": "OtherCurrentLiabilities",
                "Description": "Auto-created account for unknown customer payments. Review and reclassify periodically."
            }
            
            response = await self._make_request(
                method="POST",
                endpoint="/account",
                data=payload,
                params={"minorversion": "75"}
            )
            
            account = response.get("Account", {})
            self.logger.info(f"Created Suspense account: ID={account.get('Id')}, Name={account.get('Name')}")
            
            return {
                "id": account.get("Id"),
                "name": account.get("Name")
            }
        except Exception as e:
            self.logger.error(f"Failed to get/create Suspense account: {str(e)}")
            raise

    async def create_suspense_deposit(
        self, 
        amount: float, 
        bank_account_ref: Dict[str, str], 
        suspense_account_ref: Dict[str, str],
        txn_date: str,
        memo: str,
        doc_number: str = "",
        currency: Optional[str] = None,
        exchange_rate: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Create a Deposit transaction that books directly to Suspense Account.
        
        This is used when a payment is received but the customer name is missing.
        The transaction:
        - DEBIT: Bank Account (money received)
        - CREDIT: Suspense Account (liability until identified)
        - NO Customer Name required
        
        Args:
            amount: The payment amount to deposit
            bank_account_ref: Bank account reference (id, name)
            suspense_account_ref: Suspense GL account reference (id, name)
            txn_date: Transaction date
            memo: Description/memo for the transaction
            doc_number: Optional document number for reference
            
        Returns:
            Created deposit response
        """
        try:
            sanitized_doc_number = self._sanitize_doc_number(doc_number)

            self.logger.info("=== SUSPENSE DEPOSIT: Creating Direct Bank Deposit (No Customer) ===")
            self.logger.info(f"Amount: {amount}")
            self.logger.info(f"Bank Account: {bank_account_ref['name']} (ID: {bank_account_ref['id']})")
            self.logger.info(f"Suspense Account: {suspense_account_ref['name']} (ID: {suspense_account_ref['id']})")
            self.logger.info(f"Date: {txn_date}")
            self.logger.info(f"Memo: {memo}")
            
            # Ensure date is in YYYY-MM-DD format for QuickBooks
            formatted_txn_date = self._format_date(txn_date)
            if not formatted_txn_date:
                formatted_txn_date = datetime.now().strftime("%Y-%m-%d")
                self.logger.warning(f"Suspense deposit: Could not parse date '{txn_date}', using today's date")
            
            payload = {
                "DepositToAccountRef": {
                    "value": bank_account_ref["id"],
                    "name": bank_account_ref["name"]
                },
                "TxnDate": formatted_txn_date,
                "PrivateNote": memo,
                "Line": [
                    {
                        "Amount": amount,
                        "DetailType": "DepositLineDetail",
                        "DepositLineDetail": {
                            "AccountRef": {
                                "value": suspense_account_ref["id"],
                                "name": suspense_account_ref["name"]
                            }
                            # NOTE: No Entity/CustomerRef here - this books without a customer
                        },
                        "Description": memo
                    }
                ]
            }

            home_currency = await self.get_home_currency()
            self._apply_multicurrency_to_payload(
                payload,
                currency,
                exchange_rate,
                home_currency,
                txn_label="Suspense Deposit",
                txn_date=txn_date
            )

            if sanitized_doc_number:
                payload["DocNumber"] = sanitized_doc_number
                self.logger.info(f"Using Deposit DocNumber (Reference Number): {sanitized_doc_number}")
            
            self.logger.info(f"Suspense Deposit Payload: {payload}")
            
            response = await self._make_request(
                method="POST",
                endpoint="/deposit",
                data=payload,
                params={"minorversion": "75"}
            )
            
            deposit = response.get("Deposit", {})
            
            self.logger.info("=== SUSPENSE DEPOSIT: Created Successfully ===")
            self.logger.info(f"Deposit ID: {deposit.get('Id')}")
            self.logger.info(f"Total Amount: {deposit.get('TotalAmt')}")
            self.logger.info(f"Deposited To: {bank_account_ref['name']}")
            self.logger.info(f"Balanced Against: {suspense_account_ref['name']} (Suspense)")
            
            return {
                "success": True,
                "qb_id": deposit.get("Id"),
                "doc_number": deposit.get("DocNumber") or sanitized_doc_number or f"SUSP-{deposit.get('Id')}",
                "total_amount": deposit.get("TotalAmt"),
                "txn_date": deposit.get("TxnDate"),
                "deposit_to_account": bank_account_ref["name"],
                "customer_name": "N/A (Suspense - Unknown Customer)",
                "customer_id": "",
                "txn_type": "Deposit",
                "is_suspense": True  # Flag to identify this as a suspense transaction
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create suspense deposit: {str(e)}")
            raise
    
    async def create_suspense_check(
        self, 
        amount: float, 
        bank_account_ref: Dict[str, str], 
        suspense_account_ref: Dict[str, str],
        txn_date: str,
        memo: str,
        doc_number: str = "",
        currency: Optional[str] = None,
        exchange_rate: Optional[Any] = None,
        payment_type: str = "Check",
    ) -> Dict[str, Any]:
        """
        Create a Check transaction that books directly to Suspense Account.
        
        This is used when a bill payment is made but the vendor name is missing.
        The transaction:
        - DEBIT: Suspense Account (expense until identified)
        - CREDIT: Bank Account (money paid out)
        - NO Vendor Name required
        
        Args:
            amount: The payment amount
            bank_account_ref: Bank account reference (id, name)
            suspense_account_ref: Suspense GL account reference (id, name)
            txn_date: Transaction date
            memo: Description/memo for the transaction
            doc_number: Optional document number for reference
            
        Returns:
            Created check response
        """
        try:
            normalized_memo = str(memo or "").strip()
            self.logger.info("=== SUSPENSE CHECK: Creating Direct Bank Payment (No Vendor) ===")
            self.logger.info(f"Amount: {amount}")
            self.logger.info(f"Bank Account: {bank_account_ref['name']} (ID: {bank_account_ref['id']})")
            self.logger.info(f"Suspense Account: {suspense_account_ref['name']} (ID: {suspense_account_ref['id']})")
            self.logger.info(f"Date: {txn_date}")
            self.logger.info(f"Memo: {normalized_memo}")
            
            # Ensure date is in YYYY-MM-DD format for QuickBooks
            formatted_txn_date = self._format_date(txn_date)
            if not formatted_txn_date:
                formatted_txn_date = datetime.now().strftime("%Y-%m-%d")
                self.logger.warning(f"Suspense check: Could not parse date '{txn_date}', using today's date")
            
            # For an expense, we need to use AccountBasedExpenseLineDetail
            # QuickBooks Purchase API requires PaymentType field
            payload = {
                "PaymentType": payment_type,
                "AccountRef": {
                    "value": bank_account_ref["id"]
                },
                "TxnDate": formatted_txn_date,
                "Line": [
                    {
                        "Amount": amount,
                        "DetailType": "AccountBasedExpenseLineDetail",
                        "AccountBasedExpenseLineDetail": {
                            "AccountRef": {
                                "value": suspense_account_ref["id"]
                            }
                            # NOTE: No EntityRef/VendorRef here - this books without a vendor
                        }
                    }
                ]
            }

            if normalized_memo:
                payload["PrivateNote"] = normalized_memo
                payload["Line"][0]["Description"] = normalized_memo

            home_currency = await self.get_home_currency()
            self._apply_multicurrency_to_payload(
                payload,
                currency,
                exchange_rate,
                home_currency,
                txn_label="Suspense Check",
                txn_date=txn_date
            )
            
            # Add DocNumber if provided
            if doc_number:
                payload["DocNumber"] = self._sanitize_doc_number(doc_number)
            
            self.logger.info(f"Suspense Check Payload: {json.dumps(payload, indent=2)}")
            
            response = await self._make_request(
                method="POST",
                endpoint="/purchase",
                data=payload,
                params={"minorversion": "75"}
            )
            
            purchase = response.get("Purchase", {})
            
            self.logger.info("=== SUSPENSE CHECK: Created Successfully ===")
            self.logger.info(f"Purchase/Check ID: {purchase.get('Id')}")
            self.logger.info(f"Total Amount: {purchase.get('TotalAmt')}")
            self.logger.info(f"Paid From: {bank_account_ref['name']}")
            self.logger.info(f"Expense Account: {suspense_account_ref['name']} (Suspense)")
            
            return {
                "success": True,
                "qb_id": purchase.get("Id"),
                "doc_number": purchase.get("DocNumber") or doc_number or f"SUSP-CHECK-{purchase.get('Id')}",
                "total_amount": purchase.get("TotalAmt"),
                "txn_date": purchase.get("TxnDate"),
                "bank_account": bank_account_ref["name"],
                "vendor_name": "N/A (Suspense - Unknown Vendor)",
                "vendor_id": "",
                "txn_type": payment_type,
                "is_suspense": True  # Flag to identify this as a suspense transaction
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create suspense check: {str(e)}")
            raise

    async def get_customer_open_invoices(self, customer_id: str) -> List[Dict[str, Any]]:
        """
        Fetch all open (unpaid) invoices for a specific customer, ordered by date (oldest first).
        
        This is used for the Smart Invoice Matching feature:
        When a payment comes in, we check if there are any open invoices that can be
        closed by this payment amount.
        
        Args:
            customer_id: The QuickBooks customer ID to fetch open invoices for
            
        Returns:
            List of open invoices sorted by transaction date (oldest first)
            Each invoice contains: Id, DocNumber, TotalAmt, Balance, TxnDate, CustomerRef
        """
        try:
            self.logger.info(f"=== SMART MATCH: Fetching open invoices for Customer ID: {customer_id} ===")
            
            # Query for invoices with Balance > 0 (unpaid), ordered by date
            # Include CurrencyRef so the frontend can display invoice currency
            # and the matching logic can compare currencies correctly.
            query = f"SELECT Id, DocNumber, TotalAmt, Balance, TxnDate, CustomerRef, CurrencyRef, ExchangeRate FROM Invoice WHERE CustomerRef = '{customer_id}' AND Balance > '0' ORDERBY TxnDate ASC"
            
            self.logger.info(f"Query: {query}")
            
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            invoices = response.get("QueryResponse", {}).get("Invoice", [])
            
            self.logger.info(f"Found {len(invoices)} open invoice(s) for customer {customer_id}")
            
            # Log details of each open invoice for debugging
            for idx, inv in enumerate(invoices):
                self.logger.info(
                    f"  Open Invoice #{idx + 1}: "
                    f"DocNumber={inv.get('DocNumber')}, "
                    f"Total={inv.get('TotalAmt')}, "
                    f"Balance={inv.get('Balance')}, "
                    f"Date={inv.get('TxnDate')}"
                )
            
            return invoices
            
        except Exception as e:
            self.logger.error(f"Failed to fetch open invoices for customer {customer_id}: {str(e)}")
            return []
    
    async def void_payment(self, payment_id: str, sync_token: str) -> Dict[str, Any]:
        """
        Void a Payment in QuickBooks.
        
        This is used when a payment cannot be matched to any invoice and the user
        chooses to send it to a suspense account. The original payment is voided
        and a Suspense Deposit is created instead.
        
        Args:
            payment_id: QuickBooks Payment ID to void
            sync_token: SyncToken for the Payment (required for updates)
            
        Returns:
            Dict with success flag and voided payment details
        """
        try:
            self.logger.info(f"=== VOID PAYMENT: Voiding Payment {payment_id} (SyncToken: {sync_token}) ===")
            
            void_payload = {
                "Id": str(payment_id),
                "SyncToken": str(sync_token),
                "sparse": True
            }
            
            response = await self._make_request(
                method="POST",
                endpoint="/payment",
                data=void_payload,
                params={"operation": "delete", "minorversion": "75"}
            )
            
            self.logger.info(f"Payment {payment_id} voided/deleted successfully")
            return {"success": True, "payment_id": payment_id}
            
        except Exception as e:
            self.logger.error(f"Failed to void Payment {payment_id}: {str(e)}")
            raise

    async def create_payment(self, payment_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a Payment in QuickBooks to close/partially pay an Invoice.
        
        This is part of the Smart Invoice Matching feature:
        When we detect that a payment amount can close an existing invoice,
        we use this method instead of creating a Sales Receipt.
        
        The Payment will:
        - Close the linked invoice (or reduce its balance)
        - Any excess amount becomes "Unapplied Amount" (customer credit)
        - Funds go DIRECTLY to the bank account (no separate Deposit needed)
        
        Args:
            payment_data: Payment payload containing:
                - CustomerRef: Customer reference
                - TotalAmt: Total payment amount received
                - TxnDate: Transaction date
                - Line: Array with LinkedTxn specifying which invoice(s) to pay
                - PaymentMethodRef: Optional QuickBooks payment method reference
                - _metadata: Internal tracking data (extracted before API call)
                
        Returns:
            Created payment response
        """
        try:
            # Extract metadata before sending to QuickBooks (not part of QB API)
            metadata = payment_data.pop("_metadata", {})
            original_deposit_account = metadata.get("original_deposit_account", "")
            payment_method_name = str(metadata.get("payment_method_name", "") or "").strip()
            
            self.logger.info(f"=== SMART MATCH: Creating Payment ===")
            self.logger.info(f"Customer ID: {payment_data.get('CustomerRef', {}).get('value')}")
            self.logger.info(f"Total Amount: {payment_data.get('TotalAmt')}")
            self.logger.info(f"Target Bank Account: {original_deposit_account}")
            
            # Require DepositToAccountRef from extracted data; do not fallback to Undeposited Funds
            if not original_deposit_account:
                raise ValueError(
                    "Deposit to Account Ref is required for Payment creation. "
                    "Cannot create Payment without DepositToAccountRef."
                )

            bank_account = await self.verify_bank_account(original_deposit_account)
            if not bank_account:
                raise ValueError(
                    f"Deposit account '{original_deposit_account}' not found in QuickBooks. "
                    "Cannot create Payment without a valid DepositToAccountRef."
                )

            payment_data["DepositToAccountRef"] = {
                "value": bank_account["id"],
                "name": bank_account["name"]
            }
            self.logger.info(f"Payment will deposit directly to: {bank_account['name']} (ID: {bank_account['id']})")

            # Add PaymentMethodRef when extracted payment method is available and resolvable in QB
            if not payment_data.get("PaymentMethodRef") and payment_method_name:
                payment_method_data = await self.find_payment_method(payment_method_name)
                if payment_method_data:
                    payment_data["PaymentMethodRef"] = {
                        "value": payment_method_data["id"],
                        "name": payment_method_data["name"]
                    }
                    self.logger.info(
                        f"Using payment method for Payment request: "
                        f"{payment_method_data['name']} (ID: {payment_method_data['id']})"
                    )
                else:
                    self.logger.warning(
                        f"Payment method '{payment_method_name}' not found in QuickBooks. "
                        f"PaymentMethodRef will be omitted."
                    )
            
            # Log linked invoices
            for line in payment_data.get("Line", []):
                for linked in line.get("LinkedTxn", []):
                    self.logger.info(
                        f"Linking to Invoice ID: {linked.get('TxnId')} "
                        f"(Amount to apply: {line.get('Amount')})"
                    )
            
            response = await self._make_request(
                method="POST",
                endpoint="/payment",
                data=payment_data,
                params={"minorversion": "75"}
            )
            
            payment = response.get("Payment", {})
            
            # Get the actual deposit account from the response
            deposit_to_ref = payment.get("DepositToAccountRef", {})
            actual_deposit_account = deposit_to_ref.get("name", original_deposit_account)
            
            self.logger.info(f"=== Payment Created Successfully ===")
            self.logger.info(f"Payment ID: {payment.get('Id')}")
            self.logger.info(f"Payment Ref Number: {payment.get('PaymentRefNum')}")
            self.logger.info(f"Total Amount: {payment.get('TotalAmt')}")
            self.logger.info(f"Payment Method: {payment.get('PaymentMethodRef', {}).get('name', 'N/A')}")
            self.logger.info(f"Deposited To: {actual_deposit_account}")
            self.logger.info(f"Unapplied Amount (Credit): {payment.get('UnappliedAmt', 0)}")
            
            # Get customer info from the response
            customer_ref = payment.get("CustomerRef", {})
            customer_id = customer_ref.get("value", "") or metadata.get("customer_id", "")
            customer_name = customer_ref.get("name", "") or metadata.get("customer_name", "")
            
            return {
                "success": True,
                "qb_id": payment.get("Id"),
                "sync_token": payment.get("SyncToken"),  # Needed for subsequent updates
                "doc_number": payment.get("PaymentRefNum"),
                "total_amount": payment.get("TotalAmt"),
                "balance": 0,  # Payments are fully applied
                "txn_date": payment.get("TxnDate"),
                "deposit_to_account": actual_deposit_account,  # Actual account used
                "target_deposit_account": metadata.get("target_deposit_account", ""),  # Bank account from Excel for later use
                "customer_name": customer_name,
                "customer_id": customer_id,
                "unapplied_amount": payment.get("UnappliedAmt", 0),  # Excess becomes credit
                "is_payment": True,  # Flag to distinguish from Sales Receipt
                "direct_deposit": True  # Flag: Payment went directly to bank, no Deposit needed
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create payment: {str(e)}")
            raise

    async def update_payment_with_invoices(
        self,
        payment_id: str,
        sync_token: str,
        linked_invoices: List[Dict[str, Any]],
        customer_id: str,
        deposit_to_account: str = "",
        extracted_description: str = "",
        currency: str = "",
        exchange_rate: Optional[float] = None,
        payment_ref_num: str = "",
    ) -> Dict[str, Any]:
        """
        Update an existing Payment in QuickBooks to link it to invoices.
        
        Uses sparse update to add Line items with LinkedTxn references.
        When a Payment is linked to an Invoice, the invoice Balance decreases
        by the applied amount. Any remaining amount stays as UnappliedAmt (customer credit).
        
        This is the second step of the Receive Payment workflow:
        1. Create unapplied Payment (no invoice links)
        2. User maps payment to invoices via popup
        3. This method updates the Payment to apply it to selected invoices
        
        Args:
            payment_id: QuickBooks Payment ID to update
            sync_token: SyncToken from the original creation (required for updates)
            linked_invoices: List of invoice mappings, each containing:
                - invoice_id: QuickBooks Invoice ID
                - amount: Amount to apply to this invoice
                - doc_number: Invoice document number (for logging)
            deposit_to_account: Optional bank account name to deposit payment to.
                If provided, payment moves from Undeposited Funds to this bank account.
            currency: The customer's currency code in QuickBooks (e.g. "EUR", "AED").
                NOT the bank currency from the spreadsheet.  CurrencyRef is
                immutable after creation so this is only used to decide
                whether to set ExchangeRate on the update.
            exchange_rate: The customer-currency → home-currency exchange rate
                determined during payment creation (either from the
                spreadsheet when bank currency == customer currency, or
                fetched from QB when they differ).
                
        Returns:
            Updated payment response with success flag and details
        """
        try:
            self.logger.info(f"=== RECEIVE PAYMENT: Updating Payment {payment_id} with invoice links ===")
            self.logger.info(f"SyncToken: {sync_token}")
            self.logger.info(f"Linked Invoices: {len(linked_invoices)}")
            
            # Build Line items with LinkedTxn references
            lines = []
            total_applied = 0
            for inv in linked_invoices:
                amount = float(inv.get("amount", 0))
                total_applied += amount
                lines.append({
                    "Amount": amount,
                    "LinkedTxn": [
                        {
                            "TxnId": str(inv["invoice_id"]),
                            "TxnType": "Invoice"
                        }
                    ]
                })
                self.logger.info(
                    f"  Linking to Invoice ID: {inv['invoice_id']} "
                    f"(Doc#: {inv.get('doc_number', 'N/A')}, Amount: {amount})"
                )
            
            self.logger.info(f"Total amount applied to invoices: {total_applied}")
            normalized_description = str(extracted_description or "").strip()

            matched_doc_numbers = []
            for inv in linked_invoices:
                doc_number = str(inv.get("doc_number", "")).strip()
                if doc_number and doc_number not in matched_doc_numbers:
                    matched_doc_numbers.append(doc_number)
            memo_message = normalized_description[:3900] if normalized_description else ""
            if memo_message:
                self.logger.info("Payment memo update: using extracted description from source data")
            else:
                self.logger.info("Payment memo update: no extracted description provided; keeping existing memo unchanged")
            
            # Build sparse update payload
            update_payload = {
                "Id": str(payment_id),
                "SyncToken": str(sync_token),
                "sparse": True,
                "CustomerRef": {"value": str(customer_id)},
                "Line": lines
            }
            # Preserve PaymentRefNum on the sparse update so QB doesn't
            # clear it when Line items are modified.
            if payment_ref_num:
                update_payload["PaymentRefNum"] = str(payment_ref_num)
            if memo_message:
                update_payload["PrivateNote"] = memo_message
            
            # Set DepositToAccountRef when provided
            if deposit_to_account:
                bank_account = await self.verify_bank_account(deposit_to_account)
                if bank_account:
                    update_payload["DepositToAccountRef"] = {
                        "value": bank_account["id"],
                        "name": bank_account["name"]
                    }
                    self.logger.info(f"Setting deposit account to: {bank_account['name']} (ID: {bank_account['id']})")
                else:
                    raise ValueError(
                        f"Deposit account '{deposit_to_account}' not found in QuickBooks. "
                        "Cannot update Payment with invalid DepositToAccountRef."
                    )

            # ── Multicurrency: set ExchangeRate on the sparse update ──────
            # The Payment was already created with the correct CurrencyRef
            # (= customer's currency), which is immutable after creation.
            # We do NOT re-send CurrencyRef on the update.
            #
            # ``currency`` here is the CUSTOMER's currency (not the bank
            # currency from the spreadsheet).  ``exchange_rate`` is the
            # customer-currency → home-currency rate that was determined
            # during payment creation (either from the spreadsheet when
            # bank currency == customer currency, or fetched from QB when
            # they differ).
            #
            # Setting ExchangeRate on the update ensures the payment is
            # recorded at the correct rate when invoices are linked.
            currency_code = self._normalize_currency_code(currency)
            if currency_code:
                home_currency = self._get_cached_home_currency() or await self.get_home_currency()
                home_currency_code = self._normalize_currency_code(home_currency)
                if not home_currency_code or currency_code != home_currency_code:
                    # Foreign-currency payment → preserve the exchange rate
                    if exchange_rate is not None and exchange_rate > 0:
                        update_payload["ExchangeRate"] = exchange_rate
                        self.logger.info(
                            f"Payment {payment_id}: Setting ExchangeRate={exchange_rate} "
                            f"for customer currency '{currency_code}' on sparse update"
                        )
                    else:
                        self.logger.info(
                            f"Payment {payment_id}: No exchange rate provided for "
                            f"customer currency '{currency_code}'; QB will keep existing rate"
                        )
                else:
                    self.logger.info(
                        f"Payment {payment_id}: Customer currency '{currency_code}' matches "
                        f"home currency '{home_currency_code}', no ExchangeRate needed"
                    )
            
            # Execute sparse update
            response = await self._make_request(
                method="POST",
                endpoint="/payment",
                data=update_payload,
                params={"minorversion": "75"}
            )
            
            payment = response.get("Payment", {})
            
            deposit_to_ref = payment.get("DepositToAccountRef", {})
            actual_deposit_account = deposit_to_ref.get("name", deposit_to_account or "Not Set")
            unapplied = payment.get("UnappliedAmt", 0)
            
            self.logger.info(f"=== Payment Updated Successfully ===")
            self.logger.info(f"Payment ID: {payment.get('Id')}")
            self.logger.info(f"New SyncToken: {payment.get('SyncToken')}")
            self.logger.info(f"Total Amount: {payment.get('TotalAmt')}")
            self.logger.info(f"Unapplied Amount: {unapplied}")
            self.logger.info(f"Deposited To: {actual_deposit_account}")
            
            # Log which invoices were affected
            for line in payment.get("Line", []):
                for linked in line.get("LinkedTxn", []):
                    self.logger.info(
                        f"  Applied ${line.get('Amount', 0)} to {linked.get('TxnType')} "
                        f"ID: {linked.get('TxnId')}"
                    )
            
            customer_ref = payment.get("CustomerRef", {})
            
            return {
                "success": True,
                "qb_id": payment.get("Id"),
                "sync_token": payment.get("SyncToken"),
                "total_amount": payment.get("TotalAmt"),
                "unapplied_amount": unapplied,
                "deposit_to_account": actual_deposit_account,
                "customer_name": customer_ref.get("name", ""),
                "customer_id": customer_ref.get("value", ""),
                "invoices_linked": len(lines),
                "total_applied": total_applied,
                "memo_message": payment.get("PrivateNote") or memo_message,
                "matched_invoice_numbers": matched_doc_numbers
            }
            
        except Exception as e:
            self.logger.error(f"Failed to update payment {payment_id} with invoices: {str(e)}")
            raise
    
    async def find_bill_by_doc_number(self, doc_number: str) -> Optional[Dict[str, Any]]:
        """
        Check if a bill with the given DocNumber already exists in QuickBooks.
        
        Args:
            doc_number: Bill document number to search for
            
        Returns:
            Bill data if found, None otherwise
        """
        try:
            # Sanitize doc_number the same way it would be when creating
            sanitized_doc_number = self._sanitize_doc_number(doc_number)
            
            self.logger.info(f"Checking for existing bill with DocNumber: {sanitized_doc_number}")
            
            # Query for bill by DocNumber
            query = f"SELECT * FROM Bill WHERE DocNumber = '{sanitized_doc_number}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            query_response = response.get("QueryResponse", {})
            bills = query_response.get("Bill", [])
            
            if bills:
                bill = bills[0]
                self.logger.info(f"Found existing bill: DocNumber={sanitized_doc_number}, ID={bill.get('Id')}")
                return {
                    "id": bill.get("Id"),
                    "doc_number": bill.get("DocNumber"),
                    "total_amount": bill.get("TotalAmt"),
                    "balance": bill.get("Balance"),
                    "vendor_name": bill.get("VendorRef", {}).get("name", "")
                }
            
            self.logger.info(f"No existing bill found with DocNumber: {sanitized_doc_number}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error checking for existing bill {doc_number}: {str(e)}")
            return None
    
    async def find_bills_by_doc_numbers_batch(self, doc_numbers: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Check if bills with the given DocNumbers already exist in QuickBooks.
        
        OPTIMIZATION: Instead of N individual queries, this uses a single query
        with IN clause to check all doc_numbers at once, reducing API calls from N to 1.
        
        Args:
            doc_numbers: List of bill document numbers to search for
            
        Returns:
            Dict mapping doc_number -> bill_data for existing bills
        """
        if not doc_numbers:
            return {}
        
        result: Dict[str, Dict[str, Any]] = {}
        
        try:
            # Sanitize and dedupe doc numbers
            sanitized_map: Dict[str, str] = {}  # sanitized -> original
            for doc_num in doc_numbers:
                if doc_num:
                    sanitized = self._sanitize_doc_number(doc_num)
                    sanitized_map[sanitized] = doc_num
            
            unique_doc_numbers = list(sanitized_map.keys())
            
            if not unique_doc_numbers:
                return {}
            
            self.logger.info(f"Batch bill duplicate check: {len(unique_doc_numbers)} doc numbers")
            
            # QuickBooks has query limits, batch if needed
            BATCH_SIZE = 50
            all_bills = []
            
            for i in range(0, len(unique_doc_numbers), BATCH_SIZE):
                batch_docs = unique_doc_numbers[i:i + BATCH_SIZE]
                
                # Build IN clause with escaped doc numbers
                escaped_docs = [doc.replace("'", "\\'") for doc in batch_docs]
                in_clause = ", ".join(f"'{doc}'" for doc in escaped_docs)
                
                query = f"SELECT Id, DocNumber, TotalAmt, Balance, VendorRef FROM Bill WHERE DocNumber IN ({in_clause})"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                
                query_response = response.get("QueryResponse", {})
                bills = query_response.get("Bill", [])
                all_bills.extend(bills)
            
            # Build result dict - map back to original doc numbers
            for bill in all_bills:
                bill_doc_number = bill.get("DocNumber", "")
                # Find the original doc number (pre-sanitization)
                original_doc = sanitized_map.get(bill_doc_number, bill_doc_number)
                
                result[original_doc] = {
                    "id": bill.get("Id"),
                    "doc_number": bill.get("DocNumber"),
                    "total_amount": bill.get("TotalAmt"),
                    "balance": bill.get("Balance"),
                    "vendor_name": bill.get("VendorRef", {}).get("name", "")
                }
            
            self.logger.info(f"Batch bill check: Found {len(result)} existing bills (duplicates)")
            return result
            
        except Exception as e:
            self.logger.error(f"Error in batch bill lookup: {str(e)}")
            return result

    async def create_invoice(self, invoice_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create an invoice in QuickBooks.
        
        Args:
            invoice_data: Invoice data in QuickBooks format
            
        Returns:
            Created invoice response
        """
        try:
            # Shipping address is not required for our invoice flow.
            # Sale Location is mapped via DepartmentRef (QBO API uses "Department"
            # for what the UI calls "Location" / "Sale Location").
            invoice_data.pop("ShipAddr", None)
            invoice_data.pop("ShipFromAddr", None)

            self.logger.info(f"Creating invoice with DocNumber: {invoice_data.get('DocNumber')}")
            response = await self._make_request(
                method="POST",
                endpoint="/invoice",
                data=invoice_data,
                params={"minorversion": "75"}
            )
            
            invoice = response.get("Invoice", {})
            self.logger.info(f"Created invoice: {invoice.get('DocNumber')} (ID: {invoice.get('Id')})")
            
            return {
                "success": True,
                "qb_id": invoice.get("Id"),
                "doc_number": invoice.get("DocNumber"),
                "total_amount": invoice.get("TotalAmt"),
                "balance": invoice.get("Balance")
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create invoice: {str(e)}")
            raise
    
    async def create_bill(self, bill_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a bill in QuickBooks.
        
        Args:
            bill_data: Bill data in QuickBooks format
            
        Returns:
            Created bill response
        """
        try:
            self.logger.info(f"Creating bill with DocNumber: {bill_data.get('DocNumber')}")
            response = await self._make_request(
                method="POST",
                endpoint="/bill",
                data=bill_data,
                params={"minorversion": "75"}
            )
            
            bill = response.get("Bill", {})
            self.logger.info(f"Created bill: {bill.get('DocNumber')} (ID: {bill.get('Id')})")
            
            return {
                "success": True,
                "qb_id": bill.get("Id"),
                "doc_number": bill.get("DocNumber"),
                "total_amount": bill.get("TotalAmt"),
                "balance": bill.get("Balance")
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create bill: {str(e)}")
            raise

    # =========================================================================
    # JOURNAL ENTRY METHODS
    # =========================================================================

    async def format_journal_entry_data(
        self,
        header_row: Dict[str, Any],
        line_items: List[Dict[str, Any]],
        *,
        doc_number: str = "",
        home_currency: str = ""
    ) -> Dict[str, Any]:
        """Format extracted journal entry rows into QuickBooks JournalEntry payload.

        Expected columns (flexible names):
        - Account / Account Name
        - Debit and/or Credit (numeric)
        - Optional Description / Memo
        - Optional Currency / CurrencyCode
        - Optional ExchangeRate / Exchange Rate

        Notes:
        - QuickBooks requires the journal entry to be balanced (total debits == total credits).
        - Multicurrency: when Currency differs from home currency, CurrencyRef and
          ExchangeRate are applied. If exchange rate is missing, it is auto-fetched from QB.
        """

        txn_date = (
            header_row.get("invoice_date") or
            header_row.get("InvoiceDate") or
            header_row.get("Invoice Date") or
            header_row.get("DATE") or
            header_row.get("Date") or
            header_row.get("TxnDate") or
            header_row.get("date") or
            header_row.get("JournalDate") or
            header_row.get("Journal Date") or
            ""
        )
        txn_date = self._format_date(txn_date) or datetime.now().strftime("%Y-%m-%d")

        memo = (
            header_row.get("Memo") or
            header_row.get("memo") or
            header_row.get("Description") or
            header_row.get("description") or
            header_row.get("Narration") or
            header_row.get("narration") or
            header_row.get("Notes") or
            header_row.get("notes") or
            header_row.get("PrivateNote") or
            ""
        )
        memo = str(memo).strip() if memo else ""

        # Extract currency and exchange rate from header row
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)

        lines: List[Dict[str, Any]] = []
        total_debits = 0.0
        total_credits = 0.0

        if not line_items:
            raise ValueError("JournalEntry requires at least 1 line")

        for row in line_items:
            account_name = (
                row.get("Account") or
                row.get("account") or
                row.get("Account Name") or
                row.get("AccountName") or
                row.get("Account code") or
                row.get("Account Code") or
                row.get("account code") or
                row.get("AccountCode") or
                row.get("GL Account") or
                row.get("GLAccount") or
                ""
            )
            account_name = str(account_name).strip() if account_name else ""
            if not account_name:
                raise ValueError("JournalEntry line is missing required Account")

            # Journal spreadsheets often provide account values like
            # "8090 Depreciation" (code + name). Try multiple safe candidates
            # without affecting global account lookup behavior.
            account_candidates: List[str] = [account_name]

            parts = account_name.split(maxsplit=1)
            if parts and parts[0].isdigit():
                account_number = parts[0]
                if len(parts) > 1:
                    name_without_code = parts[1].strip(" -:\t")
                    if name_without_code:
                        account_candidates.append(name_without_code)
                account_candidates.append(account_number)

            # Also handle compact format like "8090Depreciation"
            prefix_digits = ""
            for ch in account_name:
                if ch.isdigit():
                    prefix_digits += ch
                else:
                    break
            if prefix_digits and len(prefix_digits) < len(account_name):
                name_without_prefix = account_name[len(prefix_digits):].strip(" -:\t")
                if name_without_prefix:
                    account_candidates.append(name_without_prefix)
                account_candidates.append(prefix_digits)

            account_ref = None
            seen_candidates = set()
            for candidate in account_candidates:
                if not candidate or candidate in seen_candidates:
                    continue
                seen_candidates.add(candidate)
                account_ref = await self.find_account(candidate)
                if account_ref:
                    break

            if not account_ref:
                raise ValueError(f"Account '{account_name}' not found in QuickBooks")

            debit = self._clean_numeric(
                row.get("Debit") or row.get("debit") or row.get("Dr") or row.get("DR"),
                0.0
            )
            credit = self._clean_numeric(
                row.get("Credit") or row.get("credit") or row.get("Cr") or row.get("CR"),
                0.0
            )

            line_desc = (
                row.get("Narration") or
                row.get("narration") or
                row.get("Description") or
                row.get("description") or
                row.get("Memo") or
                row.get("memo") or
                ""
            )
            line_desc = str(line_desc).strip() if line_desc else ""

            # Some journal templates keep narration/description only on detail rows.
            # Use the first non-empty row description as journal-level PrivateNote fallback.
            if not memo and line_desc:
                memo = line_desc

            if debit <= 0 and credit <= 0:
                # Skip rows with no amounts (common in messy spreadsheets)
                continue

            if debit > 0:
                total_debits += debit
                line = {
                    "Amount": float(debit),
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Debit",
                        "AccountRef": {
                            "value": account_ref["id"],
                            "name": account_ref.get("name", account_name)
                        }
                    }
                }
                if line_desc:
                    line["Description"] = line_desc
                lines.append(line)

            if credit > 0:
                total_credits += credit
                line = {
                    "Amount": float(credit),
                    "DetailType": "JournalEntryLineDetail",
                    "JournalEntryLineDetail": {
                        "PostingType": "Credit",
                        "AccountRef": {
                            "value": account_ref["id"],
                            "name": account_ref.get("name", account_name)
                        }
                    }
                }
                if line_desc:
                    line["Description"] = line_desc
                lines.append(line)

        if not lines:
            raise ValueError("JournalEntry has no valid debit/credit lines")

        # Validate balanced entry (tolerate minor rounding)
        if abs(total_debits - total_credits) > 0.01:
            raise ValueError(
                f"JournalEntry is not balanced: total_debits={total_debits}, total_credits={total_credits}"
            )

        journal_entry_data: Dict[str, Any] = {
            "TxnDate": txn_date,
            "Line": lines
        }

        if memo:
            # JournalEntry supports PrivateNote
            journal_entry_data["PrivateNote"] = str(memo)

        if doc_number:
            journal_entry_data["DocNumber"] = self._sanitize_doc_number(str(doc_number))

        # Multicurrency: apply CurrencyRef and ExchangeRate when currency
        # differs from the company home currency.  If exchange rate is not
        # provided in the data, _apply_multicurrency_to_payload will
        # auto-fetch it from the QuickBooks ExchangeRate API.
        effective_home_currency = (
            self._normalize_currency_code(home_currency)
            or self._get_cached_home_currency()
        )
        self._apply_multicurrency_to_payload(
            journal_entry_data,
            currency,
            exchange_rate,
            effective_home_currency,
            txn_label=f"JournalEntry '{doc_number or 'auto'}'",
            txn_date=txn_date
        )

        # Provide total for downstream logging (not part of QB API)
        journal_entry_data["_metadata"] = {
            "total_debits": total_debits,
            "total_credits": total_credits
        }

        return journal_entry_data

    async def create_journal_entry(self, journal_entry_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a JournalEntry in QuickBooks."""
        try:
            metadata = journal_entry_data.pop("_metadata", {})

            self.logger.info(
                f"Creating journal entry with DocNumber: {journal_entry_data.get('DocNumber', 'auto-generated')}"
            )

            response = await self._make_request(
                method="POST",
                endpoint="/journalentry",
                data=journal_entry_data,
                params={"minorversion": "75"}
            )

            journal_entry = response.get("JournalEntry", {})
            self.logger.info(
                f"Created journal entry: {journal_entry.get('DocNumber')} (ID: {journal_entry.get('Id')})"
            )

            # JournalEntry does not have TotalAmt; return totals from metadata
            total_debits = metadata.get("total_debits")
            total_credits = metadata.get("total_credits")
            if total_debits is None or total_credits is None:
                # Fallback: calculate from request
                total_debits = 0.0
                total_credits = 0.0
                for line in journal_entry_data.get("Line", []):
                    detail = line.get("JournalEntryLineDetail", {})
                    posting = detail.get("PostingType")
                    amt = float(line.get("Amount", 0) or 0)
                    if posting == "Debit":
                        total_debits += amt
                    elif posting == "Credit":
                        total_credits += amt

            return {
                "success": True,
                "qb_id": journal_entry.get("Id"),
                "doc_number": journal_entry.get("DocNumber") or journal_entry_data.get("DocNumber"),
                "txn_date": journal_entry.get("TxnDate"),
                "total_debits": total_debits,
                "total_credits": total_credits
            }

        except Exception as e:
            self.logger.error(f"Failed to create journal entry: {str(e)}")
            raise
    
    def format_invoice_data(self, row: Dict[str, Any], customer_ref: Dict[str, str]) -> Dict[str, Any]:
        """
        Format extracted data to QuickBooks invoice format.
        
        Supports comprehensive field mapping:
        - InvoiceNo, Customer, InvoiceDate, DueDate, Terms
        - Location, Memo, Filename
        - Item(Product/Service), ItemDescription, ItemQuantity, ItemRate, ItemAmount
        - TaxName, ItemTaxAmount, Currency, Service Date
        
        Args:
            row: Extracted row data from spreadsheet
            customer_ref: Customer reference with ID
            
        Returns:
            Formatted invoice data for QuickBooks API
        """
        # Map invoice header fields
        invoice_number = row.get("InvoiceNo") or row.get("Invoice No") or row.get("Invoice Number") or ""
        invoice_date = row.get("InvoiceDate") or row.get("Invoice Date") or row.get("Date") or ""
        due_date = row.get("DueDate") or row.get("Due Date") or ""
        terms = (
            row.get("Terms")
            or row.get("Term")
            or row.get("terms")
            or row.get("Payment Terms")
            or row.get("PaymentTerms")
            or row.get("payment_terms")
            or ""
        )
        location = self._extract_invoice_location(row)
        memo = row.get("Memo") or row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(row)
        service_date = row.get("Service Date") or row.get("ServiceDate") or ""
        
        # Map line item fields
        item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or "Services"
        item_description = row.get("ItemDescription") or row.get("Item Description") or row.get("Description") or ""
        item_quantity = self._clean_numeric(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty"), 1)
        item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice"), 0)
        item_amount = self._clean_numeric(row.get("ItemAmount") or row.get("Item Amount") or row.get("Amount") or row.get("Total"), 0)
        tax_name = row.get("TaxName") or row.get("Tax Name") or ""
        item_tax_amount = self._clean_numeric(row.get("ItemTaxAmount") or row.get("Item Tax Amount") or row.get("Tax Amount"), 0)
        
        # Calculate amount if not provided
        if item_amount == 0 and item_quantity > 0 and item_rate > 0:
            item_amount = item_quantity * item_rate
        
        # Build line item
        line_item = {
            "Amount": item_amount,
            "DetailType": "SalesItemLineDetail",
            "Description": item_description,
            "SalesItemLineDetail": {
                "Qty": item_quantity,
                "UnitPrice": item_rate,
                "ItemRef": {
                    "name": item_name
                }
            }
        }
        
        # Add service date if provided
        if service_date:
            line_item["SalesItemLineDetail"]["ServiceDate"] = service_date
        
        # Add tax if provided
        if tax_name:
            line_item["SalesItemLineDetail"]["TaxCodeRef"] = {
                "value": "TAX"
            }
        
        # Build invoice payload
        invoice_data = {
            "CustomerRef": {
                "value": customer_ref["id"],
                "name": customer_ref["name"]
            },
            "Line": [line_item]
        }
        
        # Add optional fields if provided
        if invoice_number:
            invoice_data["DocNumber"] = self._sanitize_doc_number(invoice_number)
        
        if invoice_date:
            invoice_data["TxnDate"] = invoice_date
        
        if due_date:
            invoice_data["DueDate"] = due_date
        
        if terms:
            terms_str = str(terms).strip()
            if terms_str.isdigit():
                invoice_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Skipping SalesTermRef for invoice '{invoice_number}': synchronous formatter cannot resolve term name '{terms_str}' to Term.Id"
                )
        
        if memo:
            invoice_data["CustomerMemo"] = {
                "value": memo
            }
        
        if location:
            location_str = str(location).strip()
            # QBO API note: The "Sale Location" field in the QBO UI maps to
            # DepartmentRef in the API.  The API entity is called "Department"
            # but it represents Locations (branches/offices) in the UI.
            
            resolved_department = self._find_department_sync(location_str)
            if resolved_department:
                dept_id = resolved_department["id"]
                invoice_data["DepartmentRef"] = {
                    "value": dept_id,
                    "name": resolved_department.get("name")
                }
                invoice_data["purchSaleLocationId"] = int(dept_id) if str(dept_id).isdigit() else dept_id
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using location (DepartmentRef) ID {dept_id} for sale location '{location_str}' (purchSaleLocationId={dept_id})")
            elif location_str.isdigit():
                invoice_data["DepartmentRef"] = {
                    "value": location_str
                }
                invoice_data["purchSaleLocationId"] = int(location_str)
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using numeric location ID {location_str} for sale location (purchSaleLocationId={location_str})")
            else:
                self.logger.warning(
                    f"Sale location '{location_str}' not found in QuickBooks for invoice '{invoice_number}'. DepartmentRef will be omitted."
                )
        
        home_currency = self.get_home_currency_sync()
        self._apply_multicurrency_to_payload(
            invoice_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"invoice '{invoice_number or 'unknown'}'",
            txn_date=invoice_date
        )
        
        # Add tax total if provided
        if item_tax_amount > 0:
            invoice_data["TxnTaxDetail"] = {
                "TotalTax": item_tax_amount
            }
        
        # Shipping address is not required for our invoice flow
        invoice_data.pop("ShipAddr", None)
        invoice_data.pop("ShipFromAddr", None)

        return invoice_data
    
    def format_bill_data(self, row: Dict[str, Any], vendor_ref: Dict[str, str]) -> Dict[str, Any]:
        """
        Format extracted data to QuickBooks bill format.
        
        Supports comprehensive field mapping:
        - BillNo, Vendor, BillDate, DueDate, Terms
        - Location, Memo, Filename
        - Item(Product/Service), ItemDescription, ItemQuantity, ItemRate, ItemAmount
        - TaxName, ItemTaxAmount, Currency, Service Date
        
        Args:
            row: Extracted row data from spreadsheet
            vendor_ref: Vendor reference with ID
            
        Returns:
            Formatted bill data for QuickBooks API
        """
        # Map bill header fields
        bill_number = row.get("BillNo") or row.get("Bill No") or row.get("Bill Number") or row.get("InvoiceNo") or ""
        bill_date = row.get("BillDate") or row.get("Bill Date") or row.get("InvoiceDate") or row.get("Date") or ""
        due_date = row.get("DueDate") or row.get("Due Date") or ""
        terms = (
            row.get("Terms")
            or row.get("Term")
            or row.get("terms")
            or row.get("Payment Terms")
            or row.get("PaymentTerms")
            or row.get("payment_terms")
            or ""
        )
        location = (
            row.get("Location")
            or row.get("location")
            or row.get("Purchase Location")
            or row.get("PurchaseLocation")
            or row.get("purchase_location")
            or row.get("Sale Location")
            or row.get("SaleLocation")
            or row.get("sale_location")
            or row.get("Bill Location")
            or row.get("BillLocation")
            or row.get("bill_location")
            or row.get("Department")
            or row.get("department")
            or ""
        )
        memo = row.get("Memo") or row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(row)
        
        # Map line item fields
        item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or "Expense"
        item_description = row.get("ItemDescription") or row.get("Item Description") or row.get("Description") or ""
        item_quantity = self._parse_amount(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty") or 1)
        item_rate = self._parse_amount(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice") or 0)
        item_amount = self._parse_amount(row.get("ItemAmount") or row.get("Item Amount") or row.get("Amount") or row.get("Total") or 0)
        tax_name = row.get("TaxName") or row.get("Tax Name") or ""
        item_tax_amount = self._parse_amount(row.get("ItemTaxAmount") or row.get("Item Tax Amount") or row.get("Tax Amount") or 0)
        
        # Calculate amount if not provided
        if item_amount == 0 and item_quantity > 0 and item_rate > 0:
            item_amount = item_quantity * item_rate
        
        # Build line item (Bills use ItemBasedExpenseLineDetail for items or AccountBasedExpenseLineDetail for accounts)
        line_item = {
            "Amount": item_amount,
            "DetailType": "ItemBasedExpenseLineDetail",
            "Description": item_description,
            "ItemBasedExpenseLineDetail": {
                "Qty": item_quantity,
                "UnitPrice": item_rate,
                "ItemRef": {
                    "name": item_name
                }
            }
        }
        
        # Add tax if provided, otherwise default to out-of-scope/non-taxable
        has_taxable_line = False
        if tax_name:
            # Try to resolve the tax code from QuickBooks (sync)
            resolved_tax = self._find_tax_code_sync(tax_name)
            if resolved_tax:
                line_item["ItemBasedExpenseLineDetail"]["TaxCodeRef"] = {
                    "value": resolved_tax["id"]
                }
                self.logger.info(f"Using tax code ID {resolved_tax['id']} for '{tax_name}'")
            else:
                line_item["ItemBasedExpenseLineDetail"]["TaxCodeRef"] = {
                    "value": "TAX"
                }
                self.logger.warning(f"Tax code '{tax_name}' not found in QuickBooks, using default 'TAX'")
            has_taxable_line = True
        else:
            line_item["ItemBasedExpenseLineDetail"]["TaxCodeRef"] = {
                "value": "NON"
            }
        
        # Build bill payload
        bill_data = {
            "VendorRef": {
                "value": vendor_ref["id"],
                "name": vendor_ref["name"]
            },
            "Line": [line_item]
        }
        
        # Add optional fields if provided
        if bill_number:
            bill_data["DocNumber"] = self._sanitize_doc_number(bill_number)
        
        if bill_date:
            bill_data["TxnDate"] = bill_date
        
        if due_date:
            bill_data["DueDate"] = due_date
        
        if terms:
            terms_str = str(terms).strip()
            if terms_str.isdigit():
                bill_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Skipping SalesTermRef for bill '{bill_number}': synchronous formatter cannot resolve term name '{terms_str}' to Term.Id"
                )
        
        if memo:
            bill_data["PrivateNote"] = memo
        
        if location:
            location_str = str(location).strip()
            # QBO API note: "Location" in the QBO UI maps to DepartmentRef
            # in the API (applies to both sales and purchase transactions).
            resolved_department = self._find_department_sync(location_str)
            if resolved_department:
                bill_data["DepartmentRef"] = {
                    "value": resolved_department["id"],
                    "name": resolved_department.get("name")
                }
                self.logger.info(f"Using location (DepartmentRef) ID {resolved_department['id']} for location '{location_str}'")
            elif location_str.isdigit():
                bill_data["DepartmentRef"] = {
                    "value": location_str
                }
            else:
                self.logger.warning(
                    f"Location '{location_str}' not found in QuickBooks for bill '{bill_number}'. DepartmentRef will be omitted."
                )
        
        # Fetch vendor currency from QB to ensure CurrencyRef matches vendor's currency
        vendor_currency = self.get_vendor_currency_sync(vendor_ref["id"])
        if vendor_currency:
            self.logger.info(f"Bill '{bill_number or 'unknown'}': Vendor {vendor_ref['id']} currency in QB is '{vendor_currency}'")

        home_currency = self.get_home_currency_sync()
        self._apply_multicurrency_to_payload(
            bill_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"bill '{bill_number or 'unknown'}'",
            entity_currency=vendor_currency,
            txn_date=bill_date
        )
        
        # Set GlobalTaxCalculation for purchase transactions (required for non-US QB)
        # Without this, QB defaults to NotApplicable and ignores all TaxCodeRef on lines
        if has_taxable_line or item_tax_amount > 0:
            bill_data["GlobalTaxCalculation"] = "TaxExcluded"

        # Add tax total if provided
        if item_tax_amount > 0:
            bill_data["TxnTaxDetail"] = {
                "TotalTax": item_tax_amount
            }
        
        return bill_data
    
    async def format_invoice_data_with_lines(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        customer_ref: Dict[str, str]
    ) -> Dict[str, Any]:
        """
        Format invoice with multiple line items from grouped rows.
        
        Args:
            header_row: First row containing header fields (invoice number, date, etc.)
            line_items: List of all rows for this invoice (each becomes a line item)
            customer_ref: Customer reference with ID
            
        Returns:
            Formatted invoice data with all line items
        """
        # Extract header fields from first row
        invoice_number = header_row.get("InvoiceNo") or header_row.get("Invoice No") or header_row.get("Invoice Number") or ""
        invoice_date = header_row.get("InvoiceDate") or header_row.get("Invoice Date") or header_row.get("Date") or ""
        due_date = header_row.get("DueDate") or header_row.get("Due Date") or ""
        terms = (
            header_row.get("Terms")
            or header_row.get("Term")
            or header_row.get("terms")
            or header_row.get("Payment Terms")
            or header_row.get("PaymentTerms")
            or header_row.get("payment_terms")
            or ""
        )
        location = self._extract_invoice_location(header_row)
        memo = header_row.get("Memo") or header_row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)
        
        # Convert date formats from "D/M/YYYY" to "YYYY-MM-DD"
        invoice_date = self._format_date(invoice_date)
        due_date = self._format_date(due_date)
        
        # Build line items from all rows
        lines = []
        total_tax = 0
        
        for row in line_items:
            # Extract line item fields with multiple field name variations
            item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or "Services"
            item_description = (
                row.get("ItemDescription") or 
                row.get("Item Description") or 
                row.get("Description") or 
                row.get("LineDescription") or
                row.get("Memo") or
                ""
            )
            
            # Parse numeric fields using _clean_numeric to handle commas and currency symbols
            item_quantity = self._clean_numeric(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty"), 1)
            item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice"), 0)
            item_amount = self._clean_numeric(row.get("ItemAmount") or row.get("Item Amount") or row.get("LineAmount") or row.get("Amount") or row.get("Total"), 0)
                
            tax_name = (
                row.get("TaxName") or
                row.get("Tax Name") or
                row.get("tax_name") or
                row.get("tax name") or
                ""
            )
            tax_name = str(tax_name).strip() if tax_name else ""
            item_tax_amount = self._clean_numeric(
                row.get("ItemTaxAmount") or
                row.get("Item Tax Amount") or
                row.get("item_tax_amount") or
                row.get("tax_amount") or
                row.get("Tax Amount") or
                row.get("tax amount"),
                0
            )
                
            service_date = row.get("Service Date") or row.get("ServiceDate") or ""
            service_date = self._format_date(service_date)
            
            # Calculate amount if not provided
            if item_amount == 0 and item_quantity > 0 and item_rate > 0:
                item_amount = item_quantity * item_rate
            elif item_amount > 0 and item_rate == 0 and item_quantity > 0:
                # If amount is provided but rate is not, calculate rate
                item_rate = item_amount / item_quantity
            
            # Validate that we have valid amount
            if item_amount <= 0:
                self.logger.warning(f"Skipping line item with invalid amount: {item_amount}")
                continue
            
            self.logger.info(f"Line item: {item_description[:50] if item_description else 'No description'}, Qty: {item_quantity}, Rate: {item_rate}, Amount: {item_amount}, Item: {item_name}")
            
            # Look up item from QuickBooks if item name provided
            if not item_name or str(item_name).strip().lower() in ["services", ""]:
                # For default "Services" if explicitly requested or left blank
                item_data = await self.find_item("Services")
                if item_data:
                    item_ref_value = item_data["id"]
                    self.logger.info(f"Using QuickBooks item ID {item_ref_value} for 'Services'")
                else:
                    self.logger.warning(f"Product or service 'Services' not available in QuickBooks, falling back to ID 1")
                    item_ref_value = "1"
            else:
                clean_item_name = str(item_name).strip()
                item_data = await self.find_item(clean_item_name)
                if item_data:
                    item_ref_value = item_data["id"]
                    self.logger.info(f"Using QuickBooks item ID {item_ref_value} for '{clean_item_name}'")
                else:
                    self.logger.warning(f"Product or service '{clean_item_name}' not available in QuickBooks. Defaulted to standard 'Services' item.")
                    item_ref_value = "1"
            
            # Build SalesItemLineDetail with required ItemRef
            sales_item_detail = {
                "ItemRef": {
                    "value": item_ref_value
                }
            }
            
            # Add Qty and UnitPrice (optional but recommended)
            if item_quantity and item_quantity > 0:
                sales_item_detail["Qty"] = item_quantity
            if item_rate and item_rate > 0:
                sales_item_detail["UnitPrice"] = item_rate
            
            # Add tax code if tax name provided
            if tax_name:
                tax_code_data = await self.find_tax_code(tax_name)
                if tax_code_data:
                    sales_item_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"]
                    }
                    self.logger.info(f"Using tax code ID {tax_code_data['id']} for '{tax_name}'")
                else:
                    self.logger.warning(f"Tax code '{tax_name}' not found in QuickBooks, using default 'TAX'")
                    sales_item_detail["TaxCodeRef"] = {
                        "value": "TAX"
                    }
            
            # Build line item with proper field ordering
            line_item = {
                "DetailType": "SalesItemLineDetail",
                "SalesItemLineDetail": sales_item_detail,
                "Amount": item_amount
            }
            
            # Add description if present
            if item_description:
                line_item["Description"] = item_description
            
            # Add service date if provided
            if service_date:
                line_item["SalesItemLineDetail"]["ServiceDate"] = service_date
            
            lines.append(line_item)
            total_tax += item_tax_amount
        
        # Validate we have at least one line item
        if not lines:
            self.logger.error("No valid line items found for invoice")
            raise ValueError("Invoice must have at least one line item with a valid amount")
        
        # Build invoice payload
        invoice_data = {
            "CustomerRef": {
                "value": customer_ref["id"]
            },
            "Line": lines
        }
        
        # Add optional header fields only if they have values
        if invoice_number:
            invoice_data["DocNumber"] = self._sanitize_doc_number(str(invoice_number))
        
        if invoice_date:
            invoice_data["TxnDate"] = invoice_date
        
        if due_date:
            invoice_data["DueDate"] = due_date
        
        if terms:
            terms_str = str(terms).strip()
            resolved_term = await self.find_sales_term(terms_str)
            if resolved_term:
                invoice_data["SalesTermRef"] = {
                    "value": resolved_term["id"],
                    "name": resolved_term.get("name")
                }
            elif terms_str.isdigit():
                invoice_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Sales term '{terms_str}' not found in QuickBooks for invoice '{invoice_number}'. SalesTermRef will be omitted."
                )
        
        if memo:
            invoice_data["CustomerMemo"] = {
                "value": memo
            }
        
        if location:
            # QBO API note: "Sale Location" in the QBO UI maps to DepartmentRef
            # in the API.  The entity is called "Department" but represents
            # Locations (branches / offices) in the UI.
            location_str = str(location).strip()
            
            resolved_department = await self.find_department(location_str)
            if resolved_department:
                dept_id = resolved_department["id"]
                invoice_data["DepartmentRef"] = {
                    "value": dept_id,
                    "name": resolved_department.get("name")
                }
                invoice_data["purchSaleLocationId"] = int(dept_id) if str(dept_id).isdigit() else dept_id
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using location (DepartmentRef) ID {dept_id} for sale location '{location_str}' (purchSaleLocationId={dept_id})")
            elif location_str.isdigit():
                invoice_data["DepartmentRef"] = {
                    "value": location_str
                }
                invoice_data["purchSaleLocationId"] = int(location_str)
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using numeric location ID {location_str} for sale location (purchSaleLocationId={location_str})")
            else:
                self.logger.warning(
                    f"Sale location '{location_str}' not found in QuickBooks for invoice '{invoice_number}'. DepartmentRef will be omitted."
                )
        
        # Fetch customer currency from QB to ensure CurrencyRef matches customer's currency
        # (required in multicurrency-enabled QB companies to avoid validation errors)
        customer_currency = customer_ref.get("currency_code") or await self.get_customer_currency(customer_ref["id"])
        if customer_currency:
            self.logger.info(f"Invoice '{invoice_number or 'unknown'}': Customer {customer_ref['id']} currency in QB is '{customer_currency}'")

        home_currency = await self.get_home_currency()
        self._apply_multicurrency_to_payload(
            invoice_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"invoice '{invoice_number or 'unknown'}'",
            entity_currency=customer_currency,
            txn_date=invoice_date
        )
        
        # Add total tax if any line has tax
        if total_tax > 0:
            invoice_data["TxnTaxDetail"] = {
                "TotalTax": total_tax
            }
        
        # Shipping address is not required for our invoice flow
        invoice_data.pop("ShipAddr", None)
        invoice_data.pop("ShipFromAddr", None)

        self.logger.info(f"Formatted invoice {invoice_number} with {len(lines)} line items")
        
        # Log the complete payload for debugging
        payload_json = json.dumps(invoice_data, indent=2, default=str)
        self.logger.info(f"\n{'='*80}\nCOMPLETE INVOICE PAYLOAD:\n{'='*80}\n{payload_json}\n{'='*80}")
        
        return invoice_data
    
    def format_invoice_data_with_lines_cached(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        customer_ref: Dict[str, str],
        items_cache: Dict[str, Dict[str, Any]],
        tax_codes_cache: Dict[str, Dict[str, Any]],
        terms_cache: Optional[Dict[str, Dict[str, Any]]] = None,
        departments_cache: Optional[Dict[str, Dict[str, Any]]] = None,
        home_currency: Optional[str] = None,
        accounts_cache: Optional[Dict[str, Dict[str, Any]]] = None,
        warnings_list: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Format invoice with multiple line items using PRE-FETCHED caches.
        
        OPTIMIZATION: This synchronous method uses pre-fetched item and tax code caches
        instead of making API calls per line item. This eliminates O(2L) API calls
        per invoice where L = number of line items.
        
        Args:
            header_row: First row containing header fields (invoice number, date, etc.)
            line_items: List of all rows for this invoice (each becomes a line item)
            customer_ref: Customer reference with ID
            items_cache: Pre-fetched dict of item_name -> item_data
            tax_codes_cache: Pre-fetched dict of tax_name -> tax_code_data
            
        Returns:
            Formatted invoice data with all line items
        """
        # Extract header fields from first row
        invoice_number = header_row.get("InvoiceNo") or header_row.get("Invoice No") or header_row.get("Invoice Number") or ""
        invoice_date = header_row.get("InvoiceDate") or header_row.get("Invoice Date") or header_row.get("Date") or ""
        due_date = header_row.get("DueDate") or header_row.get("Due Date") or ""
        terms = (
            header_row.get("Terms")
            or header_row.get("Term")
            or header_row.get("terms")
            or header_row.get("Payment Terms")
            or header_row.get("PaymentTerms")
            or header_row.get("payment_terms")
            or ""
        )
        location = self._extract_invoice_location(header_row)
        memo = header_row.get("Memo") or header_row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)

        # Debug: log raw exchange-rate values for multicurrency tracing
        self.logger.info(
            f"Invoice '{invoice_number or 'unknown'}' multicurrency extraction (cached formatter): "
            f"currency='{currency}', exchange_rate={exchange_rate!r} "
            f"(type={type(exchange_rate).__name__}). "
            f"Raw header fields: "
            f"{{{', '.join(f'{k!r}: {v!r}' for k, v in header_row.items() if any(w in k.lower() for w in ('rate', 'currency', 'exchange')))}}}"
        )
        
        # Convert date formats from "D/M/YYYY" to "YYYY-MM-DD"
        invoice_date = self._format_date(invoice_date)
        due_date = self._format_date(due_date)
        
        # Build line items from all rows
        lines = []
        total_tax = 0
        
        for row in line_items:
            # Extract line item fields with multiple field name variations
            item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or "Services"
            item_description = (
                row.get("ItemDescription") or 
                row.get("Item Description") or 
                row.get("Description") or 
                row.get("LineDescription") or
                row.get("Memo") or
                ""
            )
            
            # Parse numeric fields using _clean_numeric to handle commas and currency symbols
            item_quantity = self._clean_numeric(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty"), 1)
            item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice"), 0)
            item_amount = self._clean_numeric(row.get("ItemAmount") or row.get("Item Amount") or row.get("LineAmount") or row.get("Amount") or row.get("Total"), 0)
                
            tax_name = row.get("TaxName") or row.get("Tax Name") or ""
            item_tax_amount = self._clean_numeric(row.get("ItemTaxAmount") or row.get("Item Tax Amount") or row.get("Tax Amount"), 0)
                
            service_date = row.get("Service Date") or row.get("ServiceDate") or ""
            service_date = self._format_date(service_date)
            
            # Calculate amount if not provided
            if item_amount == 0 and item_quantity > 0 and item_rate > 0:
                item_amount = item_quantity * item_rate
            elif item_amount > 0 and item_rate == 0 and item_quantity > 0:
                # If amount is provided but rate is not, calculate rate
                item_rate = item_amount / item_quantity
            
            # Validate that we have valid amount
            if item_amount <= 0:
                self.logger.warning(f"Skipping line item with invalid amount: {item_amount}")
                continue
            
            self.logger.info(f"Line item: {item_description[:50] if item_description else 'No description'}, Qty: {item_quantity}, Rate: {item_rate}, Amount: {item_amount}, Item: {item_name}")
            
            # Look up item from CACHE (no API call)
            if not item_name or str(item_name).strip().lower() in ["services", ""]:
                # Also fallback to literal lowercase cache lookup to be safe
                item_data = items_cache.get("Services") or items_cache.get("services")
                if item_data:
                    item_ref_value = item_data["id"]
                    self.logger.info(f"Using cached QuickBooks item ID {item_ref_value} for 'Services'")
                else:
                    self.logger.warning(f"Product or service 'Services' not available in cache, falling back to ID 1")
                    item_ref_value = "1"
            else:
                clean_item_name = str(item_name).strip()
                item_data = items_cache.get(clean_item_name) or items_cache.get(clean_item_name.lower())
                if item_data:
                    item_ref_value = item_data["id"]
                    self.logger.info(f"Using cached QuickBooks item ID {item_ref_value} for '{clean_item_name}'")
                elif accounts_cache and (accounts_cache.get(clean_item_name) or accounts_cache.get(clean_item_name.lower())):
                    # Step 2: Found in Chart of Accounts instead of Items
                    # QuickBooks Invoices strictly require an ItemRef, not an AccountRef.
                    # We default to Services Item but add a warning.
                    item_ref_value = "1"
                    self.logger.warning(f"Found '{clean_item_name}' in Chart of Accounts instead of Products/Services. Defaulted to standard 'Services' item.")
                    if warnings_list is not None:
                        warnings_list.append(f"Product or service '{clean_item_name}' found in Chart of Accounts but not in Products/Services. Defaulted to standard 'Services' item.")
                else:
                    # Step 3: Not found in both Items and Accounts
                    item_ref_value = "1"
                    self.logger.warning(f"Product or service '{clean_item_name}' not available in QuickBooks. Defaulted to standard 'Services' item.")
                    if warnings_list is not None:
                        warnings_list.append(f"Product or service '{clean_item_name}' not available in QuickBooks. Defaulted to standard 'Services' item.")
            
            # Build SalesItemLineDetail with required ItemRef
            sales_item_detail = {
                "ItemRef": {
                    "value": item_ref_value
                }
            }
            
            # Add Qty and UnitPrice (optional but recommended)
            if item_quantity and item_quantity > 0:
                sales_item_detail["Qty"] = item_quantity
            if item_rate and item_rate > 0:
                sales_item_detail["UnitPrice"] = item_rate
            
            # Add tax code if tax name provided (from CACHE)
            if tax_name:
                tax_code_data = tax_codes_cache.get(tax_name)
                if tax_code_data:
                    sales_item_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"]
                    }
                    self.logger.info(f"Using cached tax code ID {tax_code_data['id']} for '{tax_name}'")
                else:
                    self.logger.warning(f"Tax code '{tax_name}' not found in cache, using default 'TAX'")
                    sales_item_detail["TaxCodeRef"] = {
                        "value": "TAX"
                    }
            
            # Build line item with proper field ordering
            line_item = {
                "DetailType": "SalesItemLineDetail",
                "SalesItemLineDetail": sales_item_detail,
                "Amount": item_amount
            }
            
            # Add description if present
            if item_description:
                line_item["Description"] = item_description
            
            # Add service date if provided
            if service_date:
                line_item["SalesItemLineDetail"]["ServiceDate"] = service_date
            
            lines.append(line_item)
            total_tax += item_tax_amount
        
        # Validate we have at least one line item
        if not lines:
            self.logger.error("No valid line items found for invoice")
            raise ValueError("Invoice must have at least one line item with a valid amount")
        
        # Build invoice payload
        invoice_data = {
            "CustomerRef": {
                "value": customer_ref["id"]
            },
            "Line": lines
        }
        
        # Add optional header fields only if they have values
        if invoice_number:
            invoice_data["DocNumber"] = self._sanitize_doc_number(str(invoice_number))
        
        if invoice_date:
            invoice_data["TxnDate"] = invoice_date
        
        if due_date:
            invoice_data["DueDate"] = due_date
        
        if terms:
            terms_str = str(terms).strip()
            compact_terms = self._compact_lookup_key(terms_str)
            resolved_term = (
                (terms_cache or {}).get(terms_str)
                or (terms_cache or {}).get(terms_str.casefold())
                or (terms_cache or {}).get(compact_terms)
            )

            if resolved_term:
                invoice_data["SalesTermRef"] = {
                    "value": resolved_term["id"],
                    "name": resolved_term.get("name")
                }
            elif terms_str.isdigit():
                invoice_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Sales term '{terms_str}' not found in pre-fetched QuickBooks terms for invoice '{invoice_number}'. SalesTermRef will be omitted."
                )
        
        if memo:
            invoice_data["CustomerMemo"] = {
                "value": memo
            }
        
        if location:
            # QBO API note: "Sale Location" in the QBO UI maps to DepartmentRef
            # in the API.  The entity is called "Department" but represents
            # Locations (branches / offices) in the UI.
            location_str = str(location).strip()
            
            compact_location = self._compact_lookup_key(location_str)
            resolved_department = (
                (departments_cache or {}).get(location_str)
                or (departments_cache or {}).get(location_str.casefold())
                or (departments_cache or {}).get(compact_location)
            )

            if resolved_department:
                dept_id = resolved_department["id"]
                invoice_data["DepartmentRef"] = {
                    "value": dept_id,
                    "name": resolved_department.get("name")
                }
                invoice_data["purchSaleLocationId"] = int(dept_id) if str(dept_id).isdigit() else dept_id
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using location (DepartmentRef) ID {dept_id} for sale location '{location_str}' (purchSaleLocationId={dept_id})")
            elif location_str.isdigit():
                invoice_data["DepartmentRef"] = {
                    "value": location_str
                }
                invoice_data["purchSaleLocationId"] = int(location_str)
                invoice_data["enablePurchSaleLocation"] = True
                self.logger.info(f"Using numeric location ID {location_str} for sale location (purchSaleLocationId={location_str})")
            else:
                self.logger.warning(
                    f"Sale location '{location_str}' not found in pre-fetched QuickBooks locations for invoice '{invoice_number}'. DepartmentRef will be omitted."
                )
        
        # Use customer currency from the pre-fetched customer_ref dict, or fall back
        # to a synchronous API call. This ensures the invoice CurrencyRef matches the
        # customer's currency in QB (required in multicurrency-enabled companies).
        customer_currency = customer_ref.get("currency_code") or self.get_customer_currency_sync(customer_ref["id"])
        if customer_currency:
            self.logger.info(f"Invoice '{invoice_number or 'unknown'}': Customer {customer_ref['id']} currency in QB is '{customer_currency}'")

        effective_home_currency = self._normalize_currency_code(home_currency) or self._get_cached_home_currency()
        self._apply_multicurrency_to_payload(
            invoice_data,
            currency,
            exchange_rate,
            effective_home_currency,
            txn_label=f"invoice '{invoice_number or 'unknown'}'",
            entity_currency=customer_currency,
            txn_date=invoice_date
        )
        
        # Add total tax if any line has tax
        if total_tax > 0:
            invoice_data["TxnTaxDetail"] = {
                "TotalTax": total_tax
            }
        
        # Shipping address is not required for our invoice flow
        invoice_data.pop("ShipAddr", None)
        invoice_data.pop("ShipFromAddr", None)

        # Log the complete payload for debugging (same as bill formatter)
        payload_json = json.dumps(invoice_data, indent=2, default=str)
        self.logger.info(f"\n{'='*80}\nCOMPLETE INVOICE PAYLOAD:\n{'='*80}\n{payload_json}\n{'='*80}")
        
        self.logger.info(f"Formatted invoice {invoice_number} with {len(lines)} line items (using cache)")
        
        return invoice_data

    async def format_bill_data_with_lines(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        vendor_ref: Dict[str, str]
    ) -> Dict[str, Any]:
        """
        Format bill with multiple line items from grouped rows.
        
        Args:
            header_row: First row containing header fields (bill number, date, etc.)
            line_items: List of all rows for this bill (each becomes a line item)
            vendor_ref: Vendor reference with ID
            
        Returns:
            Formatted bill data with all line items
        """
        # Extract header fields from first row
        bill_number = header_row.get("BillNo") or header_row.get("Bill No") or header_row.get("Bill Number") or header_row.get("Bill_no") or header_row.get("bill_no") or header_row.get("InvoiceNo") or ""
        bill_date = header_row.get("BillDate") or header_row.get("Bill Date") or header_row.get("InvoiceDate") or header_row.get("Date") or ""
        due_date = header_row.get("DueDate") or header_row.get("Due Date") or ""
        terms = (
            header_row.get("Terms")
            or header_row.get("Term")
            or header_row.get("terms")
            or header_row.get("Payment Terms")
            or header_row.get("PaymentTerms")
            or header_row.get("payment_terms")
            or ""
        )
        location = (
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
        memo = header_row.get("Memo") or header_row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)
        
        # Convert date formats
        bill_date = self._format_date(bill_date)
        due_date = self._format_date(due_date)
        
        # Build line items from all rows
        lines = []
        total_tax = 0
        
        self.logger.info(f"Processing {len(line_items)} line items for bill")
        if line_items:
            self.logger.info(f"Sample line item keys: {list(line_items[0].keys())}")
            self.logger.info(f"Sample line item data: {json.dumps(line_items[0], indent=2, default=str)}")
        
        for row in line_items:
            # Extract line item fields with multiple field name variations
            account_name = row.get("Account") or row.get("Expense Account") or row.get("ExpenseAccount") or ""
            item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or ""
            item_description = (
                row.get("ItemDescription") or 
                row.get("Item Description") or 
                row.get("Description") or 
                row.get("LineDescription") or
                row.get("Memo") or
                ""
            )
            
            # Parse numeric fields using _clean_numeric to handle commas and currency symbols
            item_quantity = self._clean_numeric(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty"), 1)
            item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice"), 0)
            
            # Get raw amount value for logging
            raw_amount = row.get("ItemAmount") or row.get("Item Amount") or row.get("LineAmount") or row.get("Amount") or row.get("Total") or 0
            item_amount = self._clean_numeric(raw_amount, 0)
            self.logger.info(f"Bill line item amount: raw='{raw_amount}' -> parsed={item_amount}")
                
            tax_name = (
                row.get("TaxName") or
                row.get("Tax Name") or
                row.get("tax_name") or
                row.get("tax name") or
                ""
            )
            item_tax_amount = self._clean_numeric(row.get("ItemTaxAmount") or row.get("Item Tax Amount") or row.get("Tax Amount"), 0)
            
            # Calculate amount if not provided
            if item_amount == 0 and item_quantity > 0 and item_rate > 0:
                item_amount = item_quantity * item_rate
            elif item_amount > 0 and item_rate == 0 and item_quantity > 0:
                item_rate = item_amount / item_quantity
            
            # Validate that we have valid amount
            if item_amount <= 0:
                self.logger.warning(f"Skipping bill line item with invalid amount: {item_amount}")
                continue
            
            self.logger.info(f"Bill line item: {item_description[:50] if item_description else 'No description'}, Amount: {item_amount}, Account: {account_name}")
            
            # Determine if we should use Account-based or Item-based expense line
            # Priority: Use Account if available, otherwise use Item
            use_account_based = bool(account_name)
            
            if use_account_based:
                # Use AccountBasedExpenseLineDetail with expense account
                # Extract account number if present (e.g., "8086 Telephone & Internet Expenses" -> find account "8086")
                account_ref_value = None
                
                # Try to find account in QuickBooks by name or number
                account_data = await self.find_account(account_name)
                if account_data:
                    account_ref_value = account_data["id"]
                    self.logger.info(f"Using QuickBooks account ID {account_ref_value} for '{account_name}'")
                else:
                    # Try extracting just the account number if format is "#### Account Name"
                    parts = account_name.split(maxsplit=1)
                    if parts and parts[0].isdigit():
                        account_number = parts[0]
                        account_data = await self.find_account(account_number)
                        if account_data:
                            account_ref_value = account_data["id"]
                            self.logger.info(f"Using QuickBooks account ID {account_ref_value} for account number '{account_number}'")
                
                if not account_ref_value:
                    # Default to a generic expense account (user should update)
                    self.logger.warning(f"Account '{account_name}' not found in QuickBooks. Using default expense account. Please verify the account in QuickBooks.")
                    account_ref_value = "1"  # Default expense account
                
                # Build AccountBasedExpenseLineDetail
                line_detail = {
                    "AccountRef": {
                        "value": account_ref_value
                    }
                }
                
                # Add tax code if tax name provided
                if tax_name:
                    tax_code_data = await self.find_tax_code(tax_name)
                    if tax_code_data:
                        line_detail["TaxCodeRef"] = {
                            "value": tax_code_data["id"]
                        }
                        self.logger.info(f"Using tax code ID {tax_code_data['id']} for '{tax_name}'")
                    else:
                        self.logger.warning(f"Tax code '{tax_name}' not found in QuickBooks, using default 'TAX'")
                        line_detail["TaxCodeRef"] = {
                            "value": "TAX"
                        }
                elif item_tax_amount > 0:
                    # If tax amount is provided but tax name is missing,
                    # use default taxable code so QBO can apply/display tax.
                    line_detail["TaxCodeRef"] = {
                        "value": "TAX"
                    }
                    self.logger.info("Tax amount detected without TaxName for bill line; applying default TaxCodeRef='TAX'")
                else:
                    # Default missing tax to out-of-scope/non-taxable for purchases.
                    # QuickBooks commonly represents non-taxable code as NON.
                    out_of_scope_tax = await self.find_tax_code("Out of Scope of Tax")
                    if not out_of_scope_tax:
                        out_of_scope_tax = await self.find_tax_code("Out of scope of tax")

                    line_detail["TaxCodeRef"] = {
                        "value": out_of_scope_tax["id"] if out_of_scope_tax else "NON"
                    }
                    self.logger.info(
                        "No tax provided for bill line; applying out-of-scope/non-taxable TaxCodeRef"
                    )
                
                # Build line item
                line_item = {
                    "DetailType": "AccountBasedExpenseLineDetail",
                    "AccountBasedExpenseLineDetail": line_detail,
                    "Amount": item_amount
                }
            else:
                # Use ItemBasedExpenseLineDetail with item (fallback)
                # Look up item from QuickBooks if item name provided
                item_ref_value = "1"  # Default item ID
                if item_name:
                    item_data = await self.find_item(item_name)
                    if item_data:
                        item_ref_value = item_data["id"]
                        self.logger.info(f"Using QuickBooks item ID {item_ref_value} for '{item_name}'")
                    else:
                        self.logger.warning(f"Item '{item_name}' not found in QuickBooks, using default item ID")
                
                # Build ItemBasedExpenseLineDetail with required ItemRef
                item_detail = {
                    "ItemRef": {
                        "value": item_ref_value
                    }
                }
                
                # Add Qty and UnitPrice (optional but recommended)
                if item_quantity and item_quantity > 0:
                    item_detail["Qty"] = item_quantity
                if item_rate and item_rate > 0:
                    item_detail["UnitPrice"] = item_rate
                
                # Add tax code if tax name provided
                if tax_name:
                    tax_code_data = await self.find_tax_code(tax_name)
                    if tax_code_data:
                        item_detail["TaxCodeRef"] = {
                            "value": tax_code_data["id"]
                        }
                        self.logger.info(f"Using tax code ID {tax_code_data['id']} for '{tax_name}'")
                    else:
                        self.logger.warning(f"Tax code '{tax_name}' not found in QuickBooks, using default 'TAX'")
                        item_detail["TaxCodeRef"] = {
                            "value": "TAX"
                        }
                elif item_tax_amount > 0:
                    # If tax amount is provided but tax name is missing,
                    # use default taxable code so QBO can apply/display tax.
                    item_detail["TaxCodeRef"] = {
                        "value": "TAX"
                    }
                    self.logger.info("Tax amount detected without TaxName for bill line; applying default TaxCodeRef='TAX'")
                else:
                    # Default missing tax to out-of-scope/non-taxable for purchases.
                    # QuickBooks commonly represents non-taxable code as NON.
                    out_of_scope_tax = await self.find_tax_code("Out of Scope of Tax")
                    if not out_of_scope_tax:
                        out_of_scope_tax = await self.find_tax_code("Out of scope of tax")

                    item_detail["TaxCodeRef"] = {
                        "value": out_of_scope_tax["id"] if out_of_scope_tax else "NON"
                    }
                    self.logger.info(
                        "No tax provided for bill line; applying out-of-scope/non-taxable TaxCodeRef"
                    )
                
                # Build line item with proper field ordering
                line_item = {
                    "DetailType": "ItemBasedExpenseLineDetail",
                    "ItemBasedExpenseLineDetail": item_detail,
                    "Amount": item_amount
                }
            
            # Add description if present
            if item_description:
                line_item["Description"] = item_description
            
            lines.append(line_item)
            total_tax += item_tax_amount
        
        # Check if any line has a taxable TaxCodeRef
        has_taxable_line = any(
            line.get(line["DetailType"], {}).get("TaxCodeRef", {}).get("value", "NON") not in ("NON", "")
            for line in lines
            if "DetailType" in line
        )

        # Validate we have at least one line item
        if not lines:
            self.logger.error("No valid line items found for bill")
            raise ValueError("Bill must have at least one line item with a valid amount")
        
        # Build bill payload
        bill_data = {
            "VendorRef": {
                "value": vendor_ref["id"]
            },
            "Line": lines
        }
        
        # Add optional header fields only if they have values
        if bill_number:
            bill_data["DocNumber"] = self._sanitize_doc_number(str(bill_number))
        
        if bill_date:
            bill_data["TxnDate"] = bill_date
        
        if due_date:
            bill_data["DueDate"] = due_date
        
        if terms:
            terms_str = str(terms).strip()
            resolved_term = await self.find_sales_term(terms_str)
            if resolved_term:
                bill_data["SalesTermRef"] = {
                    "value": resolved_term["id"],
                    "name": resolved_term.get("name")
                }
            elif terms_str.isdigit():
                bill_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Sales term '{terms_str}' not found in QuickBooks for bill '{bill_number}'. SalesTermRef will be omitted."
                )
        
        if memo:
            bill_data["PrivateNote"] = memo
        
        if location:
            # QBO API note: "Location" in the QBO UI maps to DepartmentRef
            # in the API (applies to both sales and purchase transactions).
            location_str = str(location).strip()
            resolved_department = await self.find_department(location_str)
            if resolved_department:
                bill_data["DepartmentRef"] = {
                    "value": resolved_department["id"],
                    "name": resolved_department.get("name")
                }
                self.logger.info(f"Using location (DepartmentRef) ID {resolved_department['id']} for location '{location_str}'")
            elif location_str.isdigit():
                bill_data["DepartmentRef"] = {
                    "value": location_str
                }
            else:
                self.logger.warning(
                    f"Location '{location_str}' not found in QuickBooks for bill '{bill_number}'. DepartmentRef will be omitted."
                )
        
        # Set GlobalTaxCalculation for purchase transactions (required for non-US QB)
        # Without this, QB defaults to NotApplicable and ignores all TaxCodeRef on lines
        if has_taxable_line or total_tax > 0:
            bill_data["GlobalTaxCalculation"] = "TaxExcluded"

        # Fetch vendor currency from QB to ensure CurrencyRef matches vendor's currency
        vendor_currency = await self.get_vendor_currency(vendor_ref["id"])
        if vendor_currency:
            self.logger.info(f"Bill '{bill_number or 'unknown'}': Vendor {vendor_ref['id']} currency in QB is '{vendor_currency}'")

        home_currency = await self.get_home_currency()
        self._apply_multicurrency_to_payload(
            bill_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"bill '{bill_number or 'unknown'}'",
            entity_currency=vendor_currency,
            txn_date=bill_date
        )
        
        # Add total tax if any line has tax
        if total_tax > 0:
            bill_data["TxnTaxDetail"] = {
                "TotalTax": total_tax
            }
        
        self.logger.info(f"Formatted bill {bill_number} with {len(lines)} line items")
        
        # Log the complete payload for debugging
        payload_json = json.dumps(bill_data, indent=2, default=str)
        self.logger.info(f"\n{'='*80}\nCOMPLETE BILL PAYLOAD:\n{'='*80}\n{payload_json}\n{'='*80}")
        
        return bill_data
    
    def format_bill_data_with_lines_cached(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        vendor_ref: Dict[str, str],
        accounts_cache: Dict[str, Dict[str, Any]],
        items_cache: Dict[str, Dict[str, Any]],
        tax_codes_cache: Dict[str, Dict[str, Any]],
        terms_cache: Optional[Dict[str, Dict[str, Any]]] = None,
        departments_cache: Optional[Dict[str, Dict[str, Any]]] = None,
        home_currency: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Format bill with multiple line items using PRE-FETCHED caches.
        
        OPTIMIZATION: This synchronous method uses pre-fetched caches
        instead of making API calls per line item. This eliminates O(3L) API calls
        per bill where L = number of line items.
        
        Args:
            header_row: First row containing header fields
            line_items: List of all rows for this bill
            vendor_ref: Vendor reference with ID
            accounts_cache: Pre-fetched dict of account_identifier -> account_data
            items_cache: Pre-fetched dict of item_name -> item_data
            tax_codes_cache: Pre-fetched dict of tax_name -> tax_code_data
            
        Returns:
            Formatted bill data with all line items
        """
        # Extract header fields from first row
        bill_number = header_row.get("BillNo") or header_row.get("Bill No") or header_row.get("Bill Number") or header_row.get("Bill_no") or header_row.get("bill_no") or header_row.get("InvoiceNo") or ""
        bill_date = header_row.get("BillDate") or header_row.get("Bill Date") or header_row.get("InvoiceDate") or header_row.get("Date") or ""
        due_date = header_row.get("DueDate") or header_row.get("Due Date") or ""
        terms = (
            header_row.get("Terms")
            or header_row.get("Term")
            or header_row.get("terms")
            or header_row.get("Payment Terms")
            or header_row.get("PaymentTerms")
            or header_row.get("payment_terms")
            or ""
        )
        location = (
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
        memo = header_row.get("Memo") or header_row.get("Notes") or ""
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)
        
        # Convert date formats
        bill_date = self._format_date(bill_date)
        due_date = self._format_date(due_date)
        
        # Build line items from all rows
        lines = []
        total_tax = 0
        
        for row in line_items:
            # Extract line item fields
            account_name = row.get("Account") or row.get("Expense Account") or row.get("ExpenseAccount") or ""
            item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or ""
            item_description = (
                row.get("ItemDescription") or 
                row.get("Item Description") or 
                row.get("Description") or 
                row.get("LineDescription") or
                row.get("Memo") or
                ""
            )
            
            # Parse numeric fields using _clean_numeric to handle commas and currency symbols
            item_quantity = self._clean_numeric(row.get("ItemQuantity") or row.get("Item Quantity") or row.get("Quantity") or row.get("Qty"), 1)
            item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Item Rate") or row.get("Rate") or row.get("UnitPrice"), 0)
            
            # Get raw amount value for logging
            raw_amount = row.get("ItemAmount") or row.get("Item Amount") or row.get("LineAmount") or row.get("Amount") or row.get("Total") or 0
            item_amount = self._clean_numeric(raw_amount, 0)
            self.logger.info(f"Bill line item amount: raw='{raw_amount}' -> parsed={item_amount}")
                
            tax_name = (
                row.get("TaxName") or
                row.get("Tax Name") or
                row.get("tax_name") or
                row.get("tax name") or
                ""
            )
            item_tax_amount = self._clean_numeric(
                row.get("ItemTaxAmount") or
                row.get("Item Tax Amount") or
                row.get("item_tax_amount") or
                row.get("tax_amount") or
                row.get("Tax Amount") or
                row.get("tax amount"),
                0
            )
            
            # Calculate amount if not provided
            if item_amount == 0 and item_quantity > 0 and item_rate > 0:
                item_amount = item_quantity * item_rate
            elif item_amount > 0 and item_rate == 0 and item_quantity > 0:
                item_rate = item_amount / item_quantity
            
            if item_amount <= 0:
                self.logger.warning(f"Skipping bill line item with invalid amount: {item_amount}")
                continue
            
            self.logger.info(f"Bill line item: {item_description[:50] if item_description else 'No description'}, Amount: {item_amount}")
            
            # Determine if we should use Account-based or Item-based expense line
            use_account_based = bool(account_name)
            
            if use_account_based:
                # Use AccountBasedExpenseLineDetail with expense account from CACHE
                account_ref_value = None
                
                # Try cache lookup
                account_data = accounts_cache.get(account_name)
                if account_data:
                    account_ref_value = account_data["id"]
                    self.logger.info(f"Using cached account ID {account_ref_value} for '{account_name}'")
                else:
                    # Try extracting number from "#### Account Name" format
                    parts = account_name.split(maxsplit=1)
                    if parts and parts[0].isdigit():
                        account_data = accounts_cache.get(parts[0])
                        if account_data:
                            account_ref_value = account_data["id"]
                
                if not account_ref_value:
                    self.logger.warning(f"Account '{account_name}' not found in cache. Using default.")
                    account_ref_value = "1"
                
                # Build AccountBasedExpenseLineDetail
                line_detail = {
                    "AccountRef": {
                        "value": account_ref_value
                    }
                }
                
                # Add tax code from CACHE
                if tax_name:
                    tax_code_data = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        tax_name,
                        prefer_taxable=True
                    )
                    line_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"] if tax_code_data else "TAX"
                    }
                elif item_tax_amount > 0:
                    # If tax amount is provided but tax name is missing,
                    # use default taxable code so QBO can apply/display tax.
                    tax_code_data = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        "",
                        prefer_taxable=True
                    )
                    line_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"] if tax_code_data else "TAX"
                    }
                    self.logger.info("Tax amount detected without TaxName for bill line; applying default TaxCodeRef='TAX'")
                else:
                    out_of_scope_tax = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        "Out of Scope of Tax",
                        prefer_taxable=False
                    )
                    line_detail["TaxCodeRef"] = {
                        "value": out_of_scope_tax["id"] if out_of_scope_tax else "NON"
                    }
                
                line_item = {
                    "DetailType": "AccountBasedExpenseLineDetail",
                    "AccountBasedExpenseLineDetail": line_detail,
                    "Amount": item_amount
                }
            else:
                # Use ItemBasedExpenseLineDetail from CACHE
                item_ref_value = "1"
                if item_name:
                    item_data = items_cache.get(item_name)
                    if item_data:
                        item_ref_value = item_data["id"]
                        self.logger.info(f"Using cached item ID {item_ref_value} for '{item_name}'")
                
                item_detail = {
                    "ItemRef": {"value": item_ref_value}
                }
                
                if item_quantity and item_quantity > 0:
                    item_detail["Qty"] = item_quantity
                if item_rate and item_rate > 0:
                    item_detail["UnitPrice"] = item_rate
                
                # Add tax code from CACHE
                if tax_name:
                    tax_code_data = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        tax_name,
                        prefer_taxable=True
                    )
                    item_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"] if tax_code_data else "TAX"
                    }
                elif item_tax_amount > 0:
                    # If tax amount is provided but tax name is missing,
                    # use default taxable code so QBO can apply/display tax.
                    tax_code_data = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        "",
                        prefer_taxable=True
                    )
                    item_detail["TaxCodeRef"] = {
                        "value": tax_code_data["id"] if tax_code_data else "TAX"
                    }
                    self.logger.info("Tax amount detected without TaxName for bill line; applying default TaxCodeRef='TAX'")
                else:
                    out_of_scope_tax = self._resolve_tax_code_from_cache(
                        tax_codes_cache,
                        "Out of Scope of Tax",
                        prefer_taxable=False
                    )
                    item_detail["TaxCodeRef"] = {
                        "value": out_of_scope_tax["id"] if out_of_scope_tax else "NON"
                    }
                
                line_item = {
                    "DetailType": "ItemBasedExpenseLineDetail",
                    "ItemBasedExpenseLineDetail": item_detail,
                    "Amount": item_amount
                }
            
            if item_description:
                line_item["Description"] = item_description
            
            lines.append(line_item)
            total_tax += item_tax_amount
        
        if not lines:
            self.logger.error("No valid line items found for bill")
            raise ValueError("Bill must have at least one line item with a valid amount")
        
        # Build bill payload
        bill_data = {
            "VendorRef": {"value": vendor_ref["id"]},
            "Line": lines
        }
        
        if bill_number:
            bill_data["DocNumber"] = self._sanitize_doc_number(str(bill_number))
        if bill_date:
            bill_data["TxnDate"] = bill_date
        if due_date:
            bill_data["DueDate"] = due_date
        if terms:
            terms_str = str(terms).strip()
            compact_terms = self._compact_lookup_key(terms_str)
            resolved_term = (
                (terms_cache or {}).get(terms_str)
                or (terms_cache or {}).get(terms_str.casefold())
                or (terms_cache or {}).get(compact_terms)
            )

            if resolved_term:
                bill_data["SalesTermRef"] = {
                    "value": resolved_term["id"],
                    "name": resolved_term.get("name")
                }
            elif terms_str.isdigit():
                bill_data["SalesTermRef"] = {
                    "value": terms_str
                }
            else:
                self.logger.warning(
                    f"Sales term '{terms_str}' not found in pre-fetched QuickBooks terms for bill '{bill_number}'. SalesTermRef will be omitted."
                )
        if memo:
            bill_data["PrivateNote"] = memo
        if location:
            # QBO API note: \"Location\" in the QBO UI maps to DepartmentRef
            # in the API (applies to both sales and purchase transactions).
            location_str = str(location).strip()
            compact_location = self._compact_lookup_key(location_str)
            resolved_department = (
                (departments_cache or {}).get(location_str)
                or (departments_cache or {}).get(location_str.casefold())
                or (departments_cache or {}).get(compact_location)
            )

            if resolved_department:
                bill_data["DepartmentRef"] = {
                    "value": resolved_department["id"],
                    "name": resolved_department.get("name")
                }
                self.logger.info(f"Using location (DepartmentRef) ID {resolved_department['id']} for location '{location_str}'")
            elif location_str.isdigit():
                bill_data["DepartmentRef"] = {
                    "value": location_str
                }
            else:
                self.logger.warning(
                    f"Location '{location_str}' not found in pre-fetched QuickBooks locations for bill '{bill_number}'. DepartmentRef will be omitted."
                )
        
        # Check if any line has a taxable TaxCodeRef
        has_taxable_line = any(
            line.get(line["DetailType"], {}).get("TaxCodeRef", {}).get("value", "NON") not in ("NON", "")
            for line in lines
            if "DetailType" in line
        )

        # Set GlobalTaxCalculation for purchase transactions (required for non-US QB)
        # Without this, QB defaults to NotApplicable and ignores all TaxCodeRef on lines
        if has_taxable_line or total_tax > 0:
            bill_data["GlobalTaxCalculation"] = "TaxExcluded"

        if total_tax > 0:
            bill_data["TxnTaxDetail"] = {"TotalTax": total_tax}

        # Use vendor currency from the vendor_ref dict (populated by find_vendors_batch)
        # to ensure CurrencyRef matches the vendor's currency in QuickBooks
        vendor_currency = vendor_ref.get("currency")
        if vendor_currency:
            self.logger.info(f"Bill '{bill_number or 'unknown'}': Vendor {vendor_ref['id']} currency from cache is '{vendor_currency}'")

        effective_home_currency = self._normalize_currency_code(home_currency) or self._get_cached_home_currency()
        self._apply_multicurrency_to_payload(
            bill_data,
            currency,
            exchange_rate,
            effective_home_currency,
            txn_label=f"bill '{bill_number or 'unknown'}'",
            entity_currency=vendor_currency,
            txn_date=bill_date
        )
        
        self.logger.info(f"Formatted bill {bill_number} with {len(lines)} line items (using cache)")
        
        return bill_data

    async def _make_request(
        self,
        method: str,
        endpoint: str,
        data: Optional[Dict] = None,
        params: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """
        Make HTTP request to QuickBooks API.
        
        Args:
            method: HTTP method (GET, POST, etc.)
            endpoint: API endpoint
            data: Request body data
            params: Query parameters
            
        Returns:
            API response as dictionary
        """
        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json"
        }
        
        self.logger.info(f"QuickBooks API Request: {method} {url}")
        if params:
            self.logger.info(f"Query params: {params}")
        if data:
            self.logger.info(f"Request payload: {json.dumps(data, indent=2, default=str)[:500]}...")
        self.logger.info(f"Access token length: {len(self.access_token) if self.access_token else 0}")
        
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                if method == "GET":
                    response = await client.get(url, headers=headers, params=params)
                elif method == "POST":
                    response = await client.post(url, headers=headers, json=data, params=params)
                elif method == "PUT":
                    response = await client.put(url, headers=headers, json=data, params=params)
                else:
                    raise ValueError(f"Unsupported HTTP method: {method}")
                
                self.logger.info(f"Response status: {response.status_code}")
                response.raise_for_status()
                
                response_json = response.json()
                self.logger.info(f"QuickBooks API Success: Status {response.status_code}")
                
                return response_json
                
            except httpx.HTTPStatusError as e:
                error_detail = e.response.text
                
                self.logger.error(f"QuickBooks API error: {e.response.status_code}")
                self.logger.error(f"Error response: {error_detail}")
                
                # Try to parse error response
                try:
                    error_json = e.response.json()
                    fault = error_json.get("Fault", {})
                    error_msg = fault.get("Error", [{}])[0].get("Message", error_detail)
                    error_detail_text = fault.get("Error", [{}])[0].get("Detail", "")
                    
                    self.logger.error(f"QuickBooks error message: {error_msg}")
                    self.logger.error(f"QuickBooks error detail: {error_detail_text}")
                    raise Exception(f"QuickBooks API error: {error_msg} - {error_detail_text}")
                except:
                    raise Exception(f"QuickBooks API error ({e.response.status_code}): {error_detail}")
                    
            except Exception as e:
                self.logger.error(f"Request failed: {str(e)}")
                raise

    async def upload_attachment(
        self,
        file_path: str,
        entity_type: str,
        entity_id: str,
        file_name: Optional[str] = None,
        note: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Upload a file attachment to QuickBooks and link it to an entity (Invoice/Bill).
        
        Uses multipart/form-data to upload the file along with JSON metadata.
        
        Args:
            file_path: Path to the file to upload
            entity_type: Type of entity to attach to (e.g., "Invoice", "Bill")
            entity_id: ID of the entity to attach to
            file_name: Optional custom filename (uses file path name if not provided)
            note: Optional note to include with the attachment
            
        Returns:
            Dict containing attachment details including ID and status
        """
        import os
        import mimetypes
        from pathlib import Path
        
        try:
            file_path_obj = Path(file_path)
            
            if not file_path_obj.exists():
                self.logger.error(f"Attachment file not found: {file_path}")
                return {
                    "success": False,
                    "error": f"File not found: {file_path}"
                }
            
            # Determine filename and content type
            actual_filename = file_name or file_path_obj.name

            # QuickBooks requires a valid filename WITH extension.
            # If caller passes a custom name without extension, preserve the
            # source file extension from the uploaded file path.
            if "." not in Path(actual_filename).name and file_path_obj.suffix:
                actual_filename = f"{actual_filename}{file_path_obj.suffix}"

            content_type, _ = mimetypes.guess_type(file_path)
            content_type = content_type or "application/octet-stream"
            
            self.logger.info(f"Uploading attachment: {actual_filename} ({content_type}) to {entity_type} ID: {entity_id}")
            
            # Build the metadata JSON for the attachable
            metadata = {
                "FileName": actual_filename,
                "ContentType": content_type,
                "AttachableRef": [
                    {
                        "EntityRef": {
                            "type": entity_type,
                            "value": str(entity_id)
                        },
                        "IncludeOnSend": False
                    }
                ]
            }
            
            # Add note if provided
            if note:
                metadata["Note"] = note
            
            # Prepare multipart form data
            url = f"{self.base_url}/upload"
            headers = {
                "Authorization": f"Bearer {self.access_token}",
                "Accept": "application/json"
            }
            
            # Read file content
            with open(file_path, "rb") as f:
                file_content = f.read()
            
            # Create multipart form data with proper boundary handling
            files = {
                "file_metadata_0": (
                    None,
                    json.dumps(metadata),
                    "application/json"
                ),
                "file_content_0": (
                    actual_filename,
                    file_content,
                    content_type
                )
            }
            
            self.logger.info(f"Upload URL: {url}")
            self.logger.info(f"Metadata: {json.dumps(metadata, indent=2)}")
            self.logger.info(f"File size: {len(file_content)} bytes")
            
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(
                    url,
                    headers=headers,
                    files=files,
                    params={"minorversion": "75"}
                )
                
                self.logger.info(f"Upload response status: {response.status_code}")
                
                if response.status_code == 200:
                    response_data = response.json()

                    # NOTE: QBO can return HTTP 200 with an embedded Fault.
                    # Treat that as failure.
                    attachable_response = response_data.get("AttachableResponse", [])
                    if attachable_response:
                        first_item = attachable_response[0]
                        fault = first_item.get("Fault")
                        if fault:
                            error_obj = fault.get("Error", [{}])[0] if isinstance(fault.get("Error"), list) else {}
                            error_msg = error_obj.get("Message", "Attachment upload failed")
                            error_detail_text = error_obj.get("Detail", "")
                            error_code = error_obj.get("code", "")
                            self.logger.error(
                                f"Attachment upload failed (Fault in 200 response): "
                                f"{error_msg} | {error_detail_text} | code={error_code}"
                            )
                            return {
                                "success": False,
                                "error": f"QuickBooks API error: {error_msg} - {error_detail_text}",
                                "error_code": error_code,
                                "status_code": response.status_code
                            }

                    self.logger.info(f"Attachment upload successful: {json.dumps(response_data, indent=2)}")
                    
                    # Extract attachment info from response
                    if attachable_response:
                        attachable = attachable_response[0].get("Attachable", {})
                        return {
                            "success": True,
                            "attachment_id": attachable.get("Id"),
                            "file_name": attachable.get("FileName"),
                            "content_type": attachable.get("ContentType"),
                            "size": attachable.get("Size"),
                            "entity_type": entity_type,
                            "entity_id": entity_id
                        }
                    
                    return {
                        "success": True,
                        "response": response_data
                    }
                else:
                    error_detail = response.text
                    self.logger.error(f"Attachment upload failed: {response.status_code} - {error_detail}")
                    
                    try:
                        error_json = response.json()
                        fault = error_json.get("Fault", {})
                        error_msg = fault.get("Error", [{}])[0].get("Message", error_detail)
                        return {
                            "success": False,
                            "error": f"QuickBooks API error: {error_msg}",
                            "status_code": response.status_code
                        }
                    except:
                        return {
                            "success": False,
                            "error": f"Upload failed with status {response.status_code}: {error_detail}",
                            "status_code": response.status_code
                        }
                        
        except Exception as e:
            self.logger.error(f"Attachment upload exception: {str(e)}", exc_info=True)
            return {
                "success": False,
                "error": str(e)
            }
    
    def get_content_type(self, filename: str) -> str:
        """
        Get MIME content type for a file based on its extension.
        
        Args:
            filename: Name of the file
            
        Returns:
            MIME content type string
        """
        import mimetypes
        content_type, _ = mimetypes.guess_type(filename)
        return content_type or "application/octet-stream"
    
    async def format_sales_receipt_data(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        customer_ref: Dict[str, str]
    ) -> Dict[str, Any]:
        """
        Format sales receipt data for QuickBooks.
        
        This creates a Sales Receipt (immediate payment/cash sale) in QuickBooks.
        The format follows the user's specification for receive payment workflow.
        
        IMPORTANT: Sales Receipts are ALWAYS created with DepositToAccountRef set to 
        "Undeposited Funds". The actual deposit account from Excel is stored in the 
        response metadata for later use when creating Deposits.
        
        Expected fields in header_row:
        - DATE (or Date, TxnDate)
        - Description (or PrivateNote, Notes)
        - Receipt (or DocNumber, ReceiptNo)
        - Payment (or TotalAmt, Amount)
        - Account it refers to (Customer name) - already mapped via customer_ref
        - Deposit to Account Ref (or DepositToAccountRef) - stored for Deposit creation
        - Payment Method (or PaymentMethodRef)
        
        Args:
            header_row: Header data containing date, receipt number, payment amount, etc.
            line_items: List of line items (usually one for simple receipts)
            customer_ref: Customer reference with ID
            
        Returns:
            Formatted Sales Receipt data for QuickBooks API with metadata
        """
        # Extract header fields with multiple variations
        receipt_date = (
            header_row.get("DATE") or 
            header_row.get("Date") or 
            header_row.get("TxnDate") or 
            header_row.get("date") or 
            header_row.get("invoice_date") or  # Support invoice_date field
            header_row.get("InvoiceDate") or
            header_row.get("Transaction Date") or
            ""
        )
        
        # Receipt number - Receipt field contains the receipt number/DocNumber
        receipt_number = (
            header_row.get("Receipt") or 
            header_row.get("ReceiptNo") or 
            header_row.get("Receipt No") or
            header_row.get("DocNumber") or 
            header_row.get("receipt") or
            header_row.get("receipt_no") or 
            ""  # Will be auto-generated by QuickBooks if empty
        )
        
        description = (
            header_row.get("Description") or 
            header_row.get("PrivateNote") or 
            header_row.get("Notes") or 
            header_row.get("Memo") or 
            header_row.get("description") or 
            ""
        )
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)
        
        # Get payment amount - Payment field contains the amount
        # Handle empty strings, None, and numeric values (int or float)
        payment_val = header_row.get("Payment")
        if payment_val is None:
            payment_val = header_row.get("payment")
        
        total_amount = 0
        try:
            # Check if payment_val has a valid value (not None, not empty string, not zero)
            if payment_val is not None and str(payment_val).strip() != "":
                total_amount = self._parse_amount(payment_val)
                self.logger.info(f"Parsed Payment field: {payment_val} -> {total_amount}")
            # Try other amount fields as fallback
            else:
                self.logger.warning(f"Payment field is empty or None: {payment_val}, trying fallback fields")
                amount_val = (
                    header_row.get("TotalAmt") or 
                    header_row.get("Amount") or 
                    header_row.get("Total") or 
                    header_row.get("amount")
                )
                if amount_val is not None and str(amount_val).strip() != "":
                    total_amount = self._parse_amount(amount_val)
                    self.logger.info(f"Parsed fallback amount field: {amount_val} -> {total_amount}")
                else:
                    total_amount = 0
                    self.logger.warning("No valid amount found in any field")
        except (ValueError, TypeError) as e:
            self.logger.error(f"Failed to parse amount from Payment={payment_val}: {e}")
            total_amount = 0
        
        self.logger.info(f"Sales Receipt - Receipt number: '{receipt_number}', Payment value: {payment_val}, Total amount: {total_amount}")
        
        # Get payment method
        payment_method_name = (
            header_row.get("Payment Method") or 
            header_row.get("PaymentMethod") or 
            header_row.get("payment_method") or 
            ""
        )

        # Match extracted payment method against QuickBooks payment methods.
        # If not found, continue with default PayType behavior (non-blocking, like Sales Receipt flow).
        resolved_payment_method = None
        if payment_method_name:
            resolved_payment_method = await self.find_payment_method(payment_method_name)
            if resolved_payment_method:
                payment_method_name = resolved_payment_method.get("name", payment_method_name)
                self.logger.info(
                    f"Bill Payment method matched in QuickBooks: {payment_method_name} "
                    f"(ID: {resolved_payment_method.get('id')})"
                )
            else:
                self.logger.warning(
                    f"Bill Payment method '{payment_method_name}' not found in QuickBooks. "
                    f"Using default BillPayment PayType mapping (Check)."
                )
        
        # Get deposit to account from Excel - this will be used for Deposit creation later
        # Sales Receipts will ALWAYS use "Undeposited Funds"
        original_deposit_account = (
            header_row.get("Deposit to Account Ref") or 
            header_row.get("DepositToAccountRef") or 
            header_row.get("deposit_to_account") or 
            ""
        )
        
        # Format date
        receipt_date = self._format_date(receipt_date)
        if not receipt_date:
            receipt_date = datetime.now().strftime("%Y-%m-%d")
            self.logger.warning(f"Sales Receipt: No valid date found, defaulting to today ({receipt_date})")
        
        self.logger.info(f"Sales Receipt TxnDate: {receipt_date}")
        
        # Sanitize receipt number
        receipt_number = self._sanitize_doc_number(receipt_number)
        
        # Build the Sales Receipt payload
        sales_receipt_data = {
            "CustomerRef": {
                "value": customer_ref["id"]
            },
            "TxnDate": receipt_date,
        }
        
        # Add DocNumber if provided
        if receipt_number:
            sales_receipt_data["DocNumber"] = receipt_number
        
        # Add private note/description
        if description:
            sales_receipt_data["PrivateNote"] = description[:4000]  # QB limit
        
        # Find and add payment method if provided
        if payment_method_name:
            payment_method_data = await self.find_payment_method(payment_method_name)
            if payment_method_data:
                sales_receipt_data["PaymentMethodRef"] = {
                    "value": payment_method_data["id"],
                    "name": payment_method_data["name"]
                }
                self.logger.info(f"Using payment method: {payment_method_data['name']} (ID: {payment_method_data['id']})")
            else:
                self.logger.warning(f"Payment method '{payment_method_name}' not found in QuickBooks")
        
        # Find and add deposit to account - ALWAYS use "Undeposited Funds" for Sales Receipts
        # The original deposit account from Excel is stored in metadata for later Deposit creation
        self.logger.info(f"Original deposit account from Excel: '{original_deposit_account}' - will be used for Deposit creation")
        self.logger.info("Sales Receipt will be deposited to 'Undeposited Funds' (required for Deposit workflow)")
        
        undeposited_funds = await self.find_account("Undeposited Funds")
        if undeposited_funds:
            sales_receipt_data["DepositToAccountRef"] = {
                "value": undeposited_funds["id"],
                "name": undeposited_funds["name"]
            }
            self.logger.info(f"Using Undeposited Funds account (ID: {undeposited_funds['id']})")
        else:
            self.logger.warning("Undeposited Funds account not found in QuickBooks!")
        
        # Build line items
        lines = []
        
        self.logger.info(f"Building line items - line_items count: {len(line_items) if line_items else 0}, total_amount: {total_amount}")
        
        # If we have line items, use them
        if line_items:
            for row in line_items:
                # Extract line item fields
                item_name = row.get("Item(Product/Service)") or row.get("Item") or row.get("Product/Service") or "Services"
                item_description = (
                    row.get("ItemDescription") or 
                    row.get("Item Description") or 
                    row.get("Description") or 
                    ""
                )
                
                try:
                    item_quantity = float(row.get("ItemQuantity") or row.get("Quantity") or row.get("Qty") or 1)
                except (ValueError, TypeError):
                    item_quantity = 1
                
                # Parse numeric fields using _clean_numeric to handle commas and currency symbols
                item_rate = self._clean_numeric(row.get("ItemRate") or row.get("Rate") or row.get("UnitPrice"), 0)
                item_amount = self._clean_numeric(row.get("ItemAmount") or row.get("Amount"), 0)
                
                # Calculate amount if not provided
                if item_amount == 0 and item_quantity > 0 and item_rate > 0:
                    item_amount = item_quantity * item_rate
                elif item_amount > 0 and item_rate == 0 and item_quantity > 0:
                    item_rate = item_amount / item_quantity
                
                if item_amount <= 0:
                    continue
                
                # Look up item from QuickBooks
                item_ref_value = "1"  # Default service item ID
                if item_name and item_name != "Services":
                    item_data = await self.find_item(item_name)
                    if item_data:
                        item_ref_value = item_data["id"]
                
                # Build line item
                line_item = {
                    "DetailType": "SalesItemLineDetail",
                    "SalesItemLineDetail": {
                        "ItemRef": {
                            "value": item_ref_value
                        }
                    },
                    "Amount": item_amount
                }
                
                if item_quantity > 0:
                    line_item["SalesItemLineDetail"]["Qty"] = item_quantity
                if item_rate > 0:
                    line_item["SalesItemLineDetail"]["UnitPrice"] = item_rate
                if item_description:
                    line_item["Description"] = item_description[:4000]
                
                lines.append(line_item)
        else:
            # If no line items, create a single line with the total amount
            # This is common for simple cash receipts
            if total_amount <= 0:
                self.logger.error("Total amount is zero or negative for sales receipt")
                raise ValueError("Sales Receipt must have a positive amount")
            
            line_item = {
                "DetailType": "SalesItemLineDetail",
                "SalesItemLineDetail": {
                    "ItemRef": {
                        "value": "1"  # Default service item
                    },
                    "Qty": 1,
                    "UnitPrice": total_amount
                },
                "Amount": total_amount
            }
            
            if description:
                line_item["Description"] = description[:4000]
            
            lines.append(line_item)
            self.logger.info(f"Created single line item with amount: {total_amount}")
        
        # Safety check: ensure we have at least one line item
        if not lines:
            self.logger.error(f"No line items created! total_amount={total_amount}, line_items={line_items}")
            self.logger.error(f"Header row data: {header_row}")
            raise ValueError("Failed to create line items for sales receipt. Check that Payment field has a valid amount.")
        
        sales_receipt_data["Line"] = lines

        # Fetch customer currency from QB to ensure CurrencyRef matches customer's currency
        # (required in multicurrency-enabled QB companies to avoid validation errors)
        customer_currency = customer_ref.get("currency_code") or await self.get_customer_currency(customer_ref["id"])
        if customer_currency:
            self.logger.info(f"Sales Receipt '{receipt_number or 'auto-generated'}': Customer {customer_ref['id']} currency in QB is '{customer_currency}'")

        home_currency = await self.get_home_currency()
        self._apply_multicurrency_to_payload(
            sales_receipt_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"sales receipt '{receipt_number or 'auto-generated'}'",
            entity_currency=customer_currency,
            txn_date=receipt_date
        )
        
        # Store metadata for Deposit creation (not sent to QuickBooks API)
        # This will be extracted before sending to QB and used for grouping deposits
        sales_receipt_data["_metadata"] = {
            "original_deposit_account": original_deposit_account,
            "total_amount": total_amount,
            "customer_name": customer_ref.get("name", ""),
            "customer_id": customer_ref.get("id", "")
        }
        
        self.logger.info(f"Formatted Sales Receipt: {receipt_number or 'auto-generated'}, Customer: {customer_ref['name']}, Amount: {total_amount}, Lines: {len(lines)}")
        self.logger.info(f"Deposit account for later: '{original_deposit_account}'")
        
        return sales_receipt_data
    
    async def create_sales_receipt(self, sales_receipt_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a sales receipt in QuickBooks.
        
        Args:
            sales_receipt_data: Sales Receipt data in QuickBooks format
            
        Returns:
            Created sales receipt response with deposit metadata for later Deposit creation
        """
        try:
            # Extract metadata before sending to QuickBooks (not part of QB API)
            metadata = sales_receipt_data.pop("_metadata", {})
            original_deposit_account = metadata.get("original_deposit_account", "")
            
            self.logger.info(f"Creating sales receipt with DocNumber: {sales_receipt_data.get('DocNumber', 'auto-generated')}")
            response = await self._make_request(
                method="POST",
                endpoint="/salesreceipt",
                data=sales_receipt_data,
                params={"minorversion": "75"}
            )
            
            sales_receipt = response.get("SalesReceipt", {})
            self.logger.info(f"Created sales receipt: {sales_receipt.get('DocNumber')} (ID: {sales_receipt.get('Id')})")
            
            # Get customer info from the QuickBooks response (more reliable than metadata)
            customer_ref = sales_receipt.get("CustomerRef", {})
            customer_id = customer_ref.get("value", "") or metadata.get("customer_id", "")
            customer_name = customer_ref.get("name", "") or metadata.get("customer_name", "")
            
            self.logger.info(f"Sales receipt customer: ID={customer_id}, Name={customer_name}")
            
            return {
                "success": True,
                "qb_id": sales_receipt.get("Id"),
                "doc_number": sales_receipt.get("DocNumber"),
                "total_amount": sales_receipt.get("TotalAmt"),
                "balance": sales_receipt.get("Balance", 0),  # Sales receipts are fully paid
                "txn_date": sales_receipt.get("TxnDate"),
                # Include deposit info for later Deposit creation
                "deposit_to_account": original_deposit_account,
                "customer_name": customer_name,
                "customer_id": customer_id
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create sales receipt: {str(e)}")
            raise
    
    async def find_payment_method(self, payment_method_name: str) -> Optional[Dict[str, str]]:
        """
        Find a payment method in QuickBooks by name.
        
        Args:
            payment_method_name: Name of the payment method
            
        Returns:
            Dictionary with id and name if found, None otherwise
        """
        try:
            payment_method_name = str(payment_method_name or "").strip()
            if not payment_method_name:
                return None

            self.logger.info(f"Searching for payment method match: {payment_method_name}")

            # Fetch available payment methods from QuickBooks and match locally.
            # This avoids misses due to case, punctuation, or spacing differences.
            query = "SELECT * FROM PaymentMethod"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )

            all_methods = response.get("QueryResponse", {}).get("PaymentMethod", [])
            if not all_methods:
                self.logger.warning("No payment methods found in QuickBooks")
                return None

            # Prefer active methods first, but keep fallback to inactive if needed.
            active_methods = [m for m in all_methods if m.get("Active", True)]
            candidate_methods = active_methods if active_methods else all_methods

            input_casefold = payment_method_name.casefold()
            input_compact = self._compact_lookup_key(payment_method_name)

            # 1) Exact (case-insensitive)
            for method in candidate_methods:
                method_name = str(method.get("Name", "") or "").strip()
                if method_name and method_name.casefold() == input_casefold:
                    self.logger.info(f"Matched payment method (exact): {method_name} (ID: {method.get('Id')})")
                    return {"id": method.get("Id"), "name": method_name}

            # 2) Normalized exact (remove spaces/punctuation)
            for method in candidate_methods:
                method_name = str(method.get("Name", "") or "").strip()
                if not method_name:
                    continue
                if self._compact_lookup_key(method_name) == input_compact:
                    self.logger.info(f"Matched payment method (normalized): {method_name} (ID: {method.get('Id')})")
                    return {"id": method.get("Id"), "name": method_name}

            # 3) Fuzzy contains (normalized)
            if input_compact:
                fuzzy_candidates = []
                for method in candidate_methods:
                    method_name = str(method.get("Name", "") or "").strip()
                    if not method_name:
                        continue
                    method_compact = self._compact_lookup_key(method_name)
                    if not method_compact:
                        continue
                    if input_compact in method_compact or method_compact in input_compact:
                        fuzzy_candidates.append(method)

                if fuzzy_candidates:
                    best_match = min(
                        fuzzy_candidates,
                        key=lambda item: abs(
                            len(self._compact_lookup_key(str(item.get("Name", "")))) - len(input_compact)
                        )
                    )
                    best_name = str(best_match.get("Name", "") or "").strip()
                    self.logger.info(f"Matched payment method (fuzzy): {best_name} (ID: {best_match.get('Id')})")
                    return {"id": best_match.get("Id"), "name": best_name}

            available_names = [str(pm.get("Name", "") or "").strip() for pm in all_methods if pm.get("Name")]
            self.logger.warning(
                f"Payment method '{payment_method_name}' not found in QuickBooks. "
                f"Available methods: {available_names}"
            )
            return None
            
        except Exception as e:
            self.logger.error(f"Error searching for payment method {payment_method_name}: {str(e)}")
            return None
    
    async def find_account(self, account_name: str) -> Optional[Dict[str, str]]:
        """
        Find an account in QuickBooks by name.
        
        Args:
            account_name: Name of the account
            
        Returns:
            Dictionary with id and name if found, None otherwise
        """
        try:
            self.logger.info(f"Searching for account: {account_name}")
            
            # Try exact match first
            query = f"SELECT * FROM Account WHERE Name = '{account_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            results = response.get("QueryResponse", {}).get("Account", [])
            
            if results:
                account = results[0]
                self.logger.info(f"Found account (exact match): {account['Name']} (ID: {account['Id']})")
                return {
                    "id": account["Id"],
                    "name": account["Name"]
                }
            
            self.logger.info(f"Exact account name not found: {account_name}, trying partial match...")
            
            # If exact match fails, try extracting account number and searching with LIKE
            # Format: "1001 Cash and cash equivalents:ENBD BANK" -> extract "1001"
            account_number = account_name.split()[0] if account_name else ""
            
            if account_number and account_number.isdigit():
                self.logger.info(f"Trying to find account by number: {account_number}")
                query = f"SELECT * FROM Account WHERE Name LIKE '{account_number}%'"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                
                results = response.get("QueryResponse", {}).get("Account", [])
                
                if results:
                    account = results[0]
                    self.logger.info(f"Found account (partial match by number): {account['Name']} (ID: {account['Id']})")
                    return {
                        "id": account["Id"],
                        "name": account["Name"]
                    }
            
            self.logger.warning(f"Account not found with any method: {account_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error searching for account {account_name}: {str(e)}")
            return None

    async def verify_bank_account(self, account_name: str) -> Optional[Dict[str, str]]:
        """
        Verify that an account exists and is a Bank account type.
        
        Args:
            account_name: Name of the account to verify
            
        Returns:
            Dictionary with id, name, and type if found and is a bank account, None otherwise
        """
        try:
            self.logger.info(f"Verifying bank account: {account_name}")
            
            # Try exact match first
            query = f"SELECT * FROM Account WHERE Name = '{account_name}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            results = response.get("QueryResponse", {}).get("Account", [])
            
            if results:
                account = results[0]
                
                # Log ALL fields from the account to debug
                import json
                self.logger.info(f"Full account data from QuickBooks: {json.dumps(account, indent=2)}")
                
                account_type = account.get("AccountType", "")
                account_id = account.get("Id", "")
                account_name_from_qb = account.get("Name", "")
                
                self.logger.info(f"Found account: {account_name_from_qb} (ID: {account_id}, Type: {account_type})")
                
                # Check if it's a bank account
                if account_type == "Bank":
                    self.logger.info(f"[OK] Account is a valid Bank account")
                    return {
                        "id": account_id,
                        "name": account_name_from_qb,
                        "type": account_type
                    }
                else:
                    self.logger.warning(f"[FAIL] Account '{account_name_from_qb}' is type '{account_type}', not a Bank account")
                    return None
            
            self.logger.warning(f"Account not found: {account_name}, trying by account number...")
            
            # Try extracting account number
            account_number = account_name.split()[0] if account_name else ""
            
            if account_number and account_number.isdigit():
                query = f"SELECT * FROM Account WHERE Name LIKE '{account_number}%'"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                
                results = response.get("QueryResponse", {}).get("Account", [])
                
                if results:
                    account = results[0]
                    account_type = account.get("AccountType", "")
                    account_id = account.get("Id", "")
                    account_name_from_qb = account.get("Name", "")
                    
                    self.logger.info(f"Found account by number: {account_name_from_qb} (ID: {account_id}, Type: {account_type})")
                    
                    if account_type == "Bank":
                        self.logger.info(f"[OK] Account is a valid Bank account")
                        return {
                            "id": account_id,
                            "name": account_name_from_qb,
                            "type": account_type
                        }
                    else:
                        self.logger.warning(f"[FAIL] Account '{account_name_from_qb}' is type '{account_type}', not a Bank account")
                        return None
            
            self.logger.error(f"Bank account not found: {account_name}")
            return None
            
        except Exception as e:
            self.logger.error(f"Error verifying bank account {account_name}: {str(e)}")
            return None

    async def format_deposit_data(
        self,
        deposit_account_name: str,
        sales_receipts: List[Dict[str, Any]],
        deposit_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Format Deposit data for QuickBooks API.
        
        A Deposit in QuickBooks moves funds from Undeposited Funds to a bank account.
        Each Sales Receipt that was created with "Undeposited Funds" can be included
        as a line item in the Deposit.
        
        Args:
            deposit_account_name: Name of the bank account to deposit to (from Excel)
            sales_receipts: List of sales receipt responses to include in this deposit
            deposit_date: Optional deposit date (defaults to today)
            
        Returns:
            Formatted Deposit data for QuickBooks API
        """
        from datetime import datetime
        
        # Verify the deposit account exists and is a Bank account
        self.logger.info(f"Verifying deposit account: {deposit_account_name}")
        
        # First, log ALL bank accounts with full details to find one that works
        try:
            self.logger.info("Fetching ALL bank accounts from QuickBooks with full details...")
            query = "SELECT * FROM Account WHERE AccountType = 'Bank'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            bank_accounts = response.get("QueryResponse", {}).get("Account", [])
            if bank_accounts:
                self.logger.info(f"=== ALL BANK ACCOUNTS ({len(bank_accounts)}) ===")
                for acc in bank_accounts:
                    self.logger.info(f"  Name: {acc.get('Name')}")
                    self.logger.info(f"    ID: {acc.get('Id')}")
                    self.logger.info(f"    AcctNum: {acc.get('AcctNum', 'N/A')}")
                    self.logger.info(f"    AccountSubType: {acc.get('AccountSubType')}")
                    self.logger.info(f"    Active: {acc.get('Active')}")
                    self.logger.info(f"    ---")
            else:
                self.logger.warning("No bank accounts found in QuickBooks!")
            if bank_accounts:
                self.logger.info(f"Available Bank accounts in QuickBooks ({len(bank_accounts)} total):")
                for acc in bank_accounts:
                    self.logger.info(f"  - ID: {acc['Id']} | Name: {acc['Name']} | SubType: {acc.get('AccountSubType', 'N/A')}")
                    
                # Check if the requested account has a long ID (custom account)
                # QuickBooks sandbox may have issues with custom account IDs for deposits
                # Find a fallback standard account with short ID
                standard_bank_accounts = [acc for acc in bank_accounts if len(str(acc.get('Id', ''))) <= 4]
                if standard_bank_accounts:
                    self.logger.info(f"Standard bank accounts available as fallback: {[acc['Name'] for acc in standard_bank_accounts]}")
            else:
                self.logger.warning("No bank accounts found in QuickBooks!")
        except Exception as e:
            self.logger.debug(f"Could not fetch bank accounts list: {e}")
        
        deposit_account = await self.verify_bank_account(deposit_account_name)
        
        if not deposit_account:
            self.logger.error(f"Cannot create deposit - Bank account '{deposit_account_name}' not found or is not a Bank type account")
            
            # Log available bank accounts for debugging
            try:
                self.logger.info("Fetching available bank accounts for reference...")
                query = "SELECT * FROM Account WHERE AccountType = 'Bank'"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                bank_accounts = response.get("QueryResponse", {}).get("Account", [])
                if bank_accounts:
                    self.logger.info(f"Available Bank accounts in QuickBooks ({len(bank_accounts)} total):")
                    for acc in bank_accounts:
                        self.logger.info(f"  - ID: {acc['Id']} | Name: {acc['Name']}")
                else:
                    self.logger.error("No bank accounts found in QuickBooks!")
            except Exception as e:
                self.logger.debug(f"Could not fetch bank accounts list: {e}")
            
            raise ValueError(
                f"Cannot create deposit: Bank account '{deposit_account_name}' not found or is not a Bank type account. "
                f"Please ensure the 'Deposit to Account Ref' column in your Excel file contains a valid Bank account name from QuickBooks."
            )
        
        self.logger.info(f"Deposit account verified: {deposit_account['name']} (ID: {deposit_account['id']}, Type: {deposit_account.get('type', 'Unknown')})")
        
        # Double-check by querying the specific account to ensure it exists and is a Bank
        try:
            self.logger.info(f"Final verification - Querying account by ID: {deposit_account['id']}")
            verify_query = f"SELECT * FROM Account WHERE Id = '{deposit_account['id']}'"
            verify_response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": verify_query, "minorversion": "75"}
            )
            verify_results = verify_response.get("QueryResponse", {}).get("Account", [])
            if verify_results:
                verify_account = verify_results[0]
                self.logger.info(f"Final verification result: Name={verify_account.get('Name')}, Type={verify_account.get('AccountType')}, ID={verify_account.get('Id')}")
                if verify_account.get('AccountType') != 'Bank':
                    raise ValueError(f"Account {deposit_account['id']} is type '{verify_account.get('AccountType')}', not 'Bank'")
            else:
                raise ValueError(f"Account {deposit_account['id']} not found in QuickBooks during final verification")
        except Exception as verify_error:
            self.logger.error(f"Final account verification failed: {verify_error}")
            raise
        
        self.logger.info(f"Creating deposit to account: {deposit_account['name']} (ID: {deposit_account['id']})")
        
        # Find Undeposited Funds account (source account for the deposit lines)
        undeposited_funds = await self.find_account("Undeposited Funds")
        if not undeposited_funds:
            self.logger.error("Undeposited Funds account not found in QuickBooks")
            raise ValueError("Undeposited Funds account not found in QuickBooks")
        
        self.logger.info(f"Using Undeposited Funds as source: (ID: {undeposited_funds['id']})")
        
        # Build line items from sales receipts
        lines = []
        total_amount = 0
        
        for sr in sales_receipts:
            sr_id = sr.get("qb_id")
            sr_amount = float(sr.get("total_amount", 0))
            sr_doc_number = sr.get("doc_number", "")
            customer_name = sr.get("customer_name", "")
            customer_id = sr.get("customer_id", "")
            # Support both Payment and SalesReceipt transaction types
            txn_type = sr.get("txn_type", "SalesReceipt")  # Default to SalesReceipt for backward compatibility
            
            if not sr_id or sr_amount <= 0:
                self.logger.warning(f"Skipping invalid {txn_type}: ID={sr_id}, Amount={sr_amount}")
                continue
            
            # Build deposit line item for linked transaction (Payment or SalesReceipt)
            # Per QuickBooks API docs: For linked transactions, use only Amount and LinkedTxn
            # Do NOT include DetailType, DepositLineDetail, or Description
            line_item = {
                "Amount": sr_amount,
                "LinkedTxn": [
                    {
                        "TxnId": str(sr_id),
                        "TxnType": txn_type,  # Now supports both "Payment" and "SalesReceipt"
                        "TxnLineId": "0"
                    }
                ]
            }
            
            lines.append(line_item)
            total_amount += sr_amount
            self.logger.info(f"Added {txn_type} {sr_doc_number} (ID: {sr_id}, Amount: {sr_amount}) to deposit")
        
        if not lines:
            raise ValueError("No valid sales receipts to include in deposit")
        
        # Format deposit date
        if deposit_date:
            formatted_date = self._format_date(deposit_date)
        else:
            formatted_date = datetime.now().strftime("%Y-%m-%d")
        
        # Build deposit payload - per QB docs, include both value and name
        deposit_data = {
            "DepositToAccountRef": {
                "value": str(deposit_account["id"]),
                "name": deposit_account["name"]
            },
            "TxnDate": formatted_date,
            "Line": lines
        }
        
        self.logger.info(f"Formatted Deposit: Account={deposit_account['name']}, AccountID={deposit_account['id']}, SalesReceipts={len(lines)}, TotalAmount={total_amount}")
        self.logger.info(f"Deposit payload DepositToAccountRef: value={deposit_account['id']}, name={deposit_account['name']}")
        
        return deposit_data
    
    async def create_deposit(self, deposit_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a Deposit in QuickBooks.
        
        A Deposit moves funds from Undeposited Funds to a specified bank account.
        
        Args:
            deposit_data: Deposit data in QuickBooks format
            
        Returns:
            Created deposit response
        """
        try:
            deposit_account = deposit_data.get("DepositToAccountRef", {}).get("name", "Unknown")
            line_count = len(deposit_data.get("Line", []))
            
            self.logger.info(f"Creating deposit to account: {deposit_account} with {line_count} line items")
            
            # Log the exact deposit payload for debugging
            import json
            self.logger.info(f"Deposit API Payload: {json.dumps(deposit_data, indent=2)}")
            
            response = await self._make_request(
                method="POST",
                endpoint="/deposit",
                data=deposit_data,
                params={"minorversion": "75"}
            )
            
            deposit = response.get("Deposit", {})
            self.logger.info(f"Created deposit (ID: {deposit.get('Id')}, Total: {deposit.get('TotalAmt')})")
            
            return {
                "success": True,
                "qb_id": deposit.get("Id"),
                "total_amount": deposit.get("TotalAmt"),
                "txn_date": deposit.get("TxnDate"),
                "deposit_account": deposit_account,
                "line_count": line_count
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create deposit: {str(e)}")
            raise

    # =========================================================================
    # BILL PAYMENT METHODS
    # =========================================================================
    
    async def get_vendor_open_bills(self, vendor_id: str) -> List[Dict[str, Any]]:
        """
        Fetch all open (unpaid) bills for a specific vendor, ordered by date (oldest first).
        
        This is used for the Bill Payment matching feature:
        When a bill payment comes in, we check if there are any open bills that can be
        paid by this payment amount.
        
        Args:
            vendor_id: The QuickBooks vendor ID to fetch open bills for
            
        Returns:
            List of open bills sorted by transaction date (oldest first)
            Each bill contains: Id, DocNumber, TotalAmt, Balance, TxnDate, VendorRef
        """
        try:
            self.logger.info(f"")
            self.logger.info(f"{'='*70}")
            self.logger.info(f"BILL PAYMENT MATCH: Fetching open bills for Vendor ID: {vendor_id}")
            self.logger.info(f"{'='*70}")
            
            # Query for bills with Balance > 0 (unpaid), ordered by date
            query = f"SELECT Id, DocNumber, TotalAmt, Balance, TxnDate, VendorRef FROM Bill WHERE VendorRef = '{vendor_id}' AND Balance > '0' ORDERBY TxnDate ASC"
            
            self.logger.info(f"Query: {query}")
            
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            bills = response.get("QueryResponse", {}).get("Bill", [])
            
            self.logger.info(f"Found {len(bills)} open bill(s) for vendor {vendor_id}")
            
            # Log details of each open bill for debugging
            for idx, bill in enumerate(bills):
                self.logger.info(
                    f"  Open Bill #{idx + 1}: "
                    f"DocNumber={bill.get('DocNumber')}, "
                    f"Total={bill.get('TotalAmt')}, "
                    f"Balance={bill.get('Balance')}, "
                    f"Date={bill.get('TxnDate')}"
                )
            
            return bills
            
        except Exception as e:
            self.logger.error(f"Failed to fetch open bills for vendor {vendor_id}: {str(e)}")
            return []
    
    def _resolve_bill_payment_type(self, payment_method_name: str) -> str:
        """
        Determine the QuickBooks PayType based on the payment method name.
        
        QuickBooks Bill Payment supports exactly two PayType values:
          - "Check"      -> for bank account payments (check, cash, bank transfer, wire, etc.)
          - "CreditCard"  -> for credit card payments
        
        Args:
            payment_method_name: Payment method string from the extracted data
            
        Returns:
            "CreditCard" if input matches credit card patterns, otherwise "Check"
        """
        if not payment_method_name:
            return "Check"
        
        # Normalize for comparison
        normalized = payment_method_name.strip().lower()
        # Remove spaces, hyphens, underscores for compact matching
        compact = re.sub(r'[\s\-_]+', '', normalized)
        
        # Credit card patterns
        credit_card_patterns = [
            "creditcard", "credit_card", "credit card",
            "cc", "visa", "mastercard", "master card",
            "amex", "americanexpress", "american express",
            "discover", "diners", "dinersclub",
        ]
        
        for pattern in credit_card_patterns:
            pattern_compact = re.sub(r'[\s\-_]+', '', pattern)
            if pattern_compact in compact or compact in pattern_compact:
                self.logger.info(f"Payment method '{payment_method_name}' matched credit card pattern '{pattern}'")
                return "CreditCard"
        
        # Everything else maps to "Check" (covers: check, cheque, cash, bank, 
        # wire, transfer, eft, ach, direct debit, etc.)
        self.logger.info(f"Payment method '{payment_method_name}' mapped to PayType 'Check'")
        return "Check"
    
    async def _find_credit_card_account(self, account_name: str = "") -> Optional[Dict[str, str]]:
        """
        Find a Credit Card type account in QuickBooks.
        
        Tries the provided account name first, then falls back to querying
        for any Credit Card type account.
        
        Args:
            account_name: Optional account name hint from the extracted data
            
        Returns:
            Dictionary with id, name, type if found, None otherwise
        """
        try:
            # Try by name if provided
            if account_name:
                self.logger.info(f"Looking for credit card account by name: '{account_name}'")
                query = f"SELECT * FROM Account WHERE Name = '{account_name}'"
                response = await self._make_request(
                    method="GET",
                    endpoint="/query",
                    params={"query": query, "minorversion": "75"}
                )
                results = response.get("QueryResponse", {}).get("Account", [])
                if results:
                    acct = results[0]
                    if acct.get("AccountType") == "Credit Card":
                        self.logger.info(f"Found credit card account: {acct['Name']} (ID: {acct['Id']})")
                        return {"id": acct["Id"], "name": acct["Name"], "type": "Credit Card"}
                    else:
                        self.logger.warning(
                            f"Account '{acct['Name']}' is type '{acct.get('AccountType')}', not Credit Card"
                        )
            
            # Fallback: query for ANY Credit Card type account
            self.logger.info("Searching for any Credit Card type account in QuickBooks...")
            query = "SELECT Id, Name, AccountType FROM Account WHERE AccountType = 'Credit Card' MAXRESULTS 5"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            accounts = response.get("QueryResponse", {}).get("Account", [])
            
            if accounts:
                # If account_name partially matches any of them, prefer that one
                if account_name:
                    name_lower = account_name.strip().lower()
                    for acct in accounts:
                        if name_lower in acct.get("Name", "").lower() or acct.get("Name", "").lower() in name_lower:
                            self.logger.info(f"Found partial-match credit card account: {acct['Name']} (ID: {acct['Id']})")
                            return {"id": acct["Id"], "name": acct["Name"], "type": "Credit Card"}
                
                # Use the first one
                acct = accounts[0]
                self.logger.info(f"Using first available credit card account: {acct['Name']} (ID: {acct['Id']})")
                return {"id": acct["Id"], "name": acct["Name"], "type": "Credit Card"}
            
            self.logger.error("No Credit Card type account found in QuickBooks")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding credit card account: {e}")
            return None

    async def format_bill_payment_data(
        self, 
        header_row: Dict[str, Any], 
        line_items: List[Dict[str, Any]], 
        vendor_ref: Dict[str, str],
        linked_bills: List[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Format bill payment data for QuickBooks.
        
        This creates a Bill Payment in QuickBooks to pay one or more vendor bills.
        
        Expected fields in header_row:
        - DATE (or Date, TxnDate)
        - Description (or PrivateNote, Notes, Memo)
        - Payment (amount)
        - Account (Vendor Name) - already mapped via vendor_ref
        - Deposit to Account Ref (or DepositToAccountRef) - bank account to pay from
        - Payment Method (or PaymentMethodRef)
        
        Args:
            header_row: Header data containing date, payment amount, etc.
            line_items: List of line items (usually one for simple payments)
            vendor_ref: Vendor reference with ID
            linked_bills: List of bills to link to this payment (matched bills)
            
        Returns:
            Formatted Bill Payment data for QuickBooks API with metadata
        """
        self.logger.info(f"")
        self.logger.info(f"{'='*70}")
        self.logger.info(f"BILL PAYMENT: Formatting payment for Vendor: {vendor_ref.get('name')}")
        self.logger.info(f"{'='*70}")
        
        # Extract header fields with multiple variations
        payment_date = (
            header_row.get("DATE") or 
            header_row.get("Date") or 
            header_row.get("TxnDate") or 
            header_row.get("date") or 
            header_row.get("Payment Date") or
            header_row.get("payment_date") or
            ""
        )
        
        description = (
            header_row.get("Description") or 
            header_row.get("PrivateNote") or 
            header_row.get("Notes") or 
            header_row.get("Memo") or 
            header_row.get("description") or 
            ""
        )
        currency, exchange_rate = self._extract_currency_exchange_values(header_row)
        
        # Get payment amount
        payment_val = header_row.get("Payment")
        if payment_val is None:
            payment_val = header_row.get("payment")
        
        total_amount = 0
        try:
            if payment_val is not None and str(payment_val).strip() != "":
                total_amount = self._parse_amount(payment_val)
                self.logger.info(f"Parsed Payment field: {payment_val} -> {total_amount}")
            else:
                self.logger.warning(f"Payment field is empty or None: {payment_val}, trying fallback fields")
                amount_val = (
                    header_row.get("TotalAmt") or 
                    header_row.get("Amount") or 
                    header_row.get("Total") or 
                    header_row.get("amount")
                )
                if amount_val is not None and str(amount_val).strip() != "":
                    total_amount = self._parse_amount(amount_val)
                    self.logger.info(f"Parsed fallback amount field: {amount_val} -> {total_amount}")
                else:
                    total_amount = 0
                    self.logger.warning("No valid amount found in any field")
        except (ValueError, TypeError) as e:
            self.logger.error(f"Failed to parse amount from Payment={payment_val}: {e}")
            total_amount = 0
        
        self.logger.info(f"Bill Payment - Payment value: {payment_val}, Total amount: {total_amount}")
        
        # Get payment method
        payment_method_name = (
            header_row.get("Payment Method") or 
            header_row.get("PaymentMethod") or 
            header_row.get("payment_method") or 
            ""
        )
        
        # Get bank account to pay from (Deposit to Account Ref)
        bank_account_name = (
            header_row.get("Deposit to Account Ref") or 
            header_row.get("DepositToAccountRef") or 
            header_row.get("deposit_to_account") or
            header_row.get("Bank Account") or
            header_row.get("bank_account") or
            header_row.get("Account") or
            header_row.get("account") or
            ""
        )

        # Resolve account name from either Bank account list or Chart of Accounts.
        # This keeps the canonical QB account name in payload/metadata when available.
        pre_resolved_bank_account = None
        if bank_account_name:
            pre_resolved_bank_account = await self.verify_bank_account(bank_account_name)
            if pre_resolved_bank_account:
                bank_account_name = pre_resolved_bank_account.get("name", bank_account_name)
                self.logger.info(
                    f"Bill Payment account resolved as Bank account: '{bank_account_name}'"
                )
            else:
                chart_account = await self.find_account(bank_account_name)
                if chart_account:
                    bank_account_name = chart_account.get("name", bank_account_name)
                    self.logger.info(
                        f"Bill Payment account resolved from Chart of Accounts: '{bank_account_name}'"
                    )

        # Optional reference and cheque numbers
        reference_number = (
            header_row.get("Reference Number") or
            header_row.get("Reference number") or
            header_row.get("reference number") or
            header_row.get("Reference No") or
            header_row.get("ReferenceNo") or
            header_row.get("Ref Number") or
            header_row.get("Ref No") or
            header_row.get("RefNo") or
            header_row.get("reference_number") or
            header_row.get("reference_no") or
            header_row.get("ref_number") or
            header_row.get("ref_no") or
            ""
        )

        cheque_number = (
            header_row.get("Cheque Number") or
            header_row.get("Cheque No") or
            header_row.get("ChequeNo") or
            header_row.get("cheque_number") or
            header_row.get("cheque_no") or
            header_row.get("Check Number") or
            header_row.get("Check No") or
            header_row.get("CheckNo") or
            header_row.get("check_number") or
            header_row.get("check_no") or
            ""
        )
        
        self.logger.info(f"Bank Account for payment: '{bank_account_name}'")
        self.logger.info(f"Payment Method: '{payment_method_name}'")
        
        # Format date
        payment_date = self._format_date(payment_date)
        if not payment_date:
            payment_date = datetime.now().strftime("%Y-%m-%d")
            self.logger.warning(f"Bill Payment: No valid date found, defaulting to today ({payment_date})")
        
        self.logger.info(f"Bill Payment TxnDate: {payment_date}")
        
        # Resolve payment method against QuickBooks company methods and include PaymentMethodRef
        resolved_payment_method = None
        if payment_method_name:
            resolved_payment_method = await self.find_payment_method(payment_method_name)
            if not resolved_payment_method:
                self.logger.warning(
                    f"Payment method '{payment_method_name}' not found in QuickBooks. "
                    f"PaymentMethodRef will be omitted for Bill Payment."
                )

        # Determine PayType based on payment method name
        # QuickBooks Bill Payment supports two PayTypes:
        #   - "Check"      -> requires CheckPayment.BankAccountRef (bank / cash / check)
        #   - "CreditCard"  -> requires CreditCardPayment.CCAccountRef
        pay_type = self._resolve_bill_payment_type(
            (resolved_payment_method or {}).get("name") or payment_method_name
        )
        self.logger.info(f"Resolved PayType: '{pay_type}' (from Payment Method: '{payment_method_name}')")
        
        # Build the Bill Payment payload
        bill_payment_data = {
            "VendorRef": {
                "value": vendor_ref["id"],
                "name": vendor_ref.get("name", "")
            },
            "TxnDate": payment_date,
            "TotalAmt": total_amount,
            "PayType": pay_type,
        }

        # NOTE: PaymentMethodRef is NOT a supported field on the QuickBooks
        # Bill Payment entity (unlike Payment / Sales Receipt).  We use the
        # resolved payment method only for PayType determination above.
        if resolved_payment_method:
            self.logger.info(
                f"Resolved Bill Payment method '{payment_method_name}' -> "
                f"'{resolved_payment_method['name']}' (ID: {resolved_payment_method['id']}) "
                f"[used for PayType only; PaymentMethodRef not sent for Bill Payment]"
            )

        # Optional reference number at transaction level
        if reference_number:
            bill_payment_data["DocNumber"] = self._sanitize_doc_number(str(reference_number))
        
        # Add private note/memo if provided
        if description:
            bill_payment_data["PrivateNote"] = description[:4000]  # QB limit

        # Use vendor currency from the vendor_ref dict (populated by find_vendors_batch)
        # to ensure CurrencyRef matches the vendor's currency in QuickBooks.
        vendor_currency = vendor_ref.get("currency") or await self.get_vendor_currency(vendor_ref["id"])
        if vendor_currency:
            self.logger.info(
                f"Bill payment '{reference_number or 'unknown'}': Vendor {vendor_ref['id']} "
                f"currency in QB is '{vendor_currency}'"
            )

        home_currency = await self.get_home_currency()
        self._apply_multicurrency_to_payload(
            bill_payment_data,
            currency,
            exchange_rate,
            home_currency,
            txn_label=f"bill payment '{reference_number or vendor_ref.get('name', 'unknown')}'",
            entity_currency=vendor_currency,
            txn_date=payment_date
        )
        
        # Build the payment sub-object based on PayType
        if pay_type == "CreditCard":
            # CreditCard PayType -> requires CreditCardPayment.CCAccountRef
            cc_account = await self._find_credit_card_account(bank_account_name)
            if cc_account:
                bill_payment_data["CreditCardPayment"] = {
                    "CCAccountRef": {
                        "value": cc_account["id"],
                        "name": cc_account["name"]
                    }
                }
                self.logger.info(f"Using credit card account: {cc_account['name']} (ID: {cc_account['id']})")
            else:
                self.logger.error("CRITICAL: No credit card account found - CreditCardPayment will be missing from payload")
        else:
            # Check PayType -> requires CheckPayment.BankAccountRef (covers Check, Cash, Bank, etc.)
            bank_account = pre_resolved_bank_account
            if bank_account_name:
                if not bank_account:
                    bank_account = await self.verify_bank_account(bank_account_name)
                if bank_account:
                    self.logger.info(f"Using bank account: {bank_account['name']} (ID: {bank_account['id']})")
                else:
                    self.logger.warning(f"Bank account '{bank_account_name}' not found in QuickBooks, trying defaults")
            else:
                self.logger.warning("No bank account specified for bill payment, trying defaults")
            
            # Fallback: try default bank account names if not found
            if not bank_account:
                for default_name in ["Checking", "Bank", "Cash"]:
                    bank_account = await self.verify_bank_account(default_name)
                    if bank_account:
                        self.logger.info(f"Using default bank account: {bank_account['name']} (ID: {bank_account['id']})")
                        break
            
            # Last resort: query for ANY Bank-type account
            if not bank_account:
                try:
                    query = "SELECT Id, Name FROM Account WHERE AccountType = 'Bank' MAXRESULTS 1"
                    response = await self._make_request(
                        method="GET",
                        endpoint="/query",
                        params={"query": query, "minorversion": "75"}
                    )
                    accounts = response.get("QueryResponse", {}).get("Account", [])
                    if accounts:
                        bank_account = {
                            "id": accounts[0]["Id"],
                            "name": accounts[0]["Name"],
                            "type": "Bank"
                        }
                        self.logger.info(f"Using first available bank account: {bank_account['name']} (ID: {bank_account['id']})")
                except Exception as e:
                    self.logger.error(f"Failed to query for any bank account: {e}")
            
            if bank_account:
                bill_payment_data["CheckPayment"] = {
                    "BankAccountRef": {
                        "value": bank_account["id"],
                        "name": bank_account["name"]
                    }
                }

                if cheque_number:
                    bill_payment_data["CheckPayment"]["CheckNum"] = str(cheque_number).strip()
            else:
                self.logger.error("CRITICAL: No bank account found - CheckPayment will be missing from payload")
        
        # Build line items - link to bills being paid
        lines = []
        
        if linked_bills and len(linked_bills) > 0:
            remaining_payment = total_amount
            
            for bill in linked_bills:
                if remaining_payment <= 0:
                    break
                    
                bill_id = bill.get("Id")
                bill_balance = float(bill.get("Balance", 0))
                
                # Calculate amount to apply to this bill
                amount_to_apply = min(remaining_payment, bill_balance)
                
                if amount_to_apply > 0:
                    line = {
                        "Amount": amount_to_apply,
                        "LinkedTxn": [
                            {
                                "TxnId": bill_id,
                                "TxnType": "Bill"
                            }
                        ]
                    }
                    lines.append(line)
                    remaining_payment -= amount_to_apply
                    
                    self.logger.info(
                        f"Linking Bill ID {bill_id}: "
                        f"Bill Balance={bill_balance}, "
                        f"Amount Applied={amount_to_apply}, "
                        f"Remaining Payment={remaining_payment}"
                    )
            
            if remaining_payment > 0:
                self.logger.info(f"Excess payment amount (credit to vendor): {remaining_payment}")
        else:
            self.logger.warning("No linked bills provided for Bill Payment. Payment may not apply to any bills.")
        
        bill_payment_data["Line"] = lines
        
        # Store metadata for tracking (not sent to QuickBooks API)
        bill_payment_data["_metadata"] = {
            "original_bank_account": bank_account_name,
            "total_amount": total_amount,
            "vendor_name": vendor_ref.get("name", ""),
            "vendor_id": vendor_ref.get("id", ""),
            "bills_paid": [b.get("DocNumber", b.get("Id")) for b in (linked_bills or [])],
            "payment_method": payment_method_name,
            "resolved_payment_method": (resolved_payment_method or {}).get("name", ""),
            "resolved_payment_method_id": (resolved_payment_method or {}).get("id", ""),
            "reference_number": str(reference_number).strip() if reference_number else "",
            "cheque_number": str(cheque_number).strip() if cheque_number else ""
        }
        
        self.logger.info(f"Formatted Bill Payment: Vendor={vendor_ref.get('name')}, Amount={total_amount}, Bills Linked={len(lines)}")
        
        return bill_payment_data
    
    async def create_bill_payment(self, bill_payment_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a Bill Payment in QuickBooks.
        
        A Bill Payment pays one or more vendor bills from a bank account.
        When the payment is applied to a bill, the bill's balance is reduced
        and will show as "Paid" when fully paid.
        
        Args:
            bill_payment_data: Bill Payment data in QuickBooks format
            
        Returns:
            Created bill payment response with metadata
        """
        try:
            # Extract metadata before sending to QuickBooks (not part of QB API)
            metadata = bill_payment_data.pop("_metadata", {})
            
            self.logger.info(f"")
            self.logger.info(f"{'='*70}")
            self.logger.info(f"BILL PAYMENT: Creating payment in QuickBooks")
            self.logger.info(f"{'='*70}")
            self.logger.info(f"Vendor: {metadata.get('vendor_name')}")
            self.logger.info(f"Amount: {bill_payment_data.get('TotalAmt')}")
            self.logger.info(f"Bills to be paid: {metadata.get('bills_paid')}")
            
            response = await self._make_request(
                method="POST",
                endpoint="/billpayment",
                data=bill_payment_data,
                params={"minorversion": "75"}
            )
            
            bill_payment = response.get("BillPayment", {})
            
            self.logger.info(f"")
            self.logger.info(f"{'='*70}")
            self.logger.info(f"BILL PAYMENT SUCCESS!")
            self.logger.info(f"{'='*70}")
            self.logger.info(f"Bill Payment ID: {bill_payment.get('Id')}")
            self.logger.info(f"Total Amount: {bill_payment.get('TotalAmt')}")
            self.logger.info(f"Payment Type: {bill_payment.get('PayType')}")
            
            # Log the bills that were paid
            for line in bill_payment.get("Line", []):
                for linked_txn in line.get("LinkedTxn", []):
                    self.logger.info(
                        f"  -> Paid Bill ID: {linked_txn.get('TxnId')}, "
                        f"Amount: {line.get('Amount')}"
                    )
            
            self.logger.info(f"{'='*70}")
            
            # Get vendor info from the response
            vendor_ref = bill_payment.get("VendorRef", {})
            vendor_id = vendor_ref.get("value", "") or metadata.get("vendor_id", "")
            vendor_name = vendor_ref.get("name", "") or metadata.get("vendor_name", "")
            
            return {
                "success": True,
                "qb_id": bill_payment.get("Id"),
                "total_amount": bill_payment.get("TotalAmt"),
                "txn_date": bill_payment.get("TxnDate"),
                "pay_type": bill_payment.get("PayType"),
                "vendor_name": vendor_name,
                "vendor_id": vendor_id,
                "bills_paid": metadata.get("bills_paid", []),
                "bank_account": metadata.get("original_bank_account", ""),
                "is_bill_payment": True  # Flag to identify this as a bill payment
            }
            
        except Exception as e:
            self.logger.error(f"Failed to create bill payment: {str(e)}")
            raise

    # =============================================================================
    # BATCH API OPERATIONS
    # =============================================================================
    
    async def batch_create(
        self,
        entity_type: str,
        payloads: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """
        Create multiple entities using QuickBooks Batch API.
        
        QuickBooks Batch API Limits:
        - Maximum 30 operations per batch request
        - Maximum ~1MB payload size per batch
        - All operations in a batch must be for the same entity type
        
        This method automatically splits large lists into multiple batch requests.
        
        Args:
            entity_type: Type of entity to create (Invoice, Bill, SalesReceipt, etc.)
            payloads: List of entity payloads to create
            
        Returns:
            Dict containing batch results with success/failure details per item
        """
        results = {
            "total": len(payloads),
            "successful": 0,
            "failed": 0,
            "items": [],
            "errors": []
        }
        
        if not payloads:
            return results
        
        # Split payloads into batches respecting QB limits
        batches = self._split_into_batches(payloads)
        
        self.logger.info(f"Batch Create: {len(payloads)} {entity_type}(s) split into {len(batches)} batch(es)")
        
        for batch_idx, batch_payloads in enumerate(batches):
            try:
                self.logger.info(f"Processing batch {batch_idx + 1}/{len(batches)} with {len(batch_payloads)} items")
                
                # Build batch request
                # Calculate starting index for this batch to maintain global indices
                batch_start_index = sum(len(batches[i]) for i in range(batch_idx))
                
                batch_items = []
                for idx, payload in enumerate(batch_payloads):
                    # Use global index (0-indexed) to match metadata storage
                    global_idx = batch_start_index + idx
                    batch_items.append({
                        "bId": str(global_idx),
                        "operation": "create",
                        entity_type: payload
                    })
                
                batch_request = {
                    "BatchItemRequest": batch_items
                }
                
                # Make batch API request
                response = await self._make_request(
                    method="POST",
                    endpoint="/batch",
                    data=batch_request,
                    params={"minorversion": "75"}
                )
                
                # Process batch response
                batch_response = response.get("BatchItemResponse", [])
                
                for item_response in batch_response:
                    bid = item_response.get("bId", "")
                    
                    if "Fault" in item_response:
                        # This item failed
                        fault = item_response.get("Fault", {})
                        error_msg = fault.get("Error", [{}])[0].get("Message", "Unknown error")
                        error_detail = fault.get("Error", [{}])[0].get("Detail", "")
                        
                        results["failed"] += 1
                        results["errors"].append({
                            "batch_id": bid,
                            "batch_index": batch_idx,
                            "error": f"{error_msg}: {error_detail}"
                        })
                        results["items"].append({
                            "success": False,
                            "batch_id": bid,
                            "error": f"{error_msg}: {error_detail}"
                        })
                    else:
                        # This item succeeded
                        entity_data = item_response.get(entity_type, {})
                        results["successful"] += 1
                        # Payment entities use PaymentRefNum instead of DocNumber
                        doc_number = entity_data.get("DocNumber")
                        if entity_type == "Payment" and not doc_number:
                            doc_number = entity_data.get("PaymentRefNum")
                        results["items"].append({
                            "success": True,
                            "batch_id": bid,
                            "qb_id": entity_data.get("Id"),
                            "doc_number": doc_number,
                            "total_amount": entity_data.get("TotalAmt")
                        })
                        
            except Exception as e:
                self.logger.error(f"Batch {batch_idx + 1} failed: {str(e)}")
                # Mark all items in this batch as failed
                # Calculate starting index for this batch to maintain global indices
                batch_start_index = sum(len(batches[i]) for i in range(batch_idx))
                for idx in range(len(batch_payloads)):
                    global_idx = batch_start_index + idx
                    results["failed"] += 1
                    results["errors"].append({
                        "batch_id": str(global_idx),
                        "batch_index": batch_idx,
                        "error": str(e)
                    })
                    results["items"].append({
                        "success": False,
                        "batch_id": str(global_idx),
                        "error": str(e)
                    })
        
        self.logger.info(f"Batch Create completed: {results['successful']} succeeded, {results['failed']} failed")
        return results
    
    def _split_into_batches(self, payloads: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """
        Split payloads into batches respecting QuickBooks limits.
        
        Limits:
        - Max 30 operations per batch
        - Max ~1MB payload size per batch
        
        Args:
            payloads: List of payloads to split
            
        Returns:
            List of batches (each batch is a list of payloads)
        """
        batches = []
        current_batch = []
        current_size = 0
        
        for payload in payloads:
            payload_size = len(json.dumps(payload))
            
            # Check if adding this payload would exceed limits
            would_exceed_count = len(current_batch) >= QB_BATCH_MAX_OPERATIONS
            would_exceed_size = (current_size + payload_size) > QB_BATCH_MAX_PAYLOAD_SIZE
            
            if would_exceed_count or would_exceed_size:
                if current_batch:
                    batches.append(current_batch)
                current_batch = []
                current_size = 0
            
            current_batch.append(payload)
            current_size += payload_size
        
        # Don't forget the last batch
        if current_batch:
            batches.append(current_batch)
        
        return batches
    
    # =============================================================================
    # PARALLEL ATTACHMENT UPLOADS (Thread Pool)
    # =============================================================================
    
    async def upload_attachments_parallel(
        self,
        attachments: List[Dict[str, Any]],
        created_entities: Dict[str, str],
        max_workers: int = ATTACHMENT_UPLOAD_WORKERS
    ) -> Dict[str, Any]:
        """
        Upload multiple attachments in parallel using a thread pool.
        
        Since QuickBooks doesn't support batch API for attachments, this method
        uses a thread pool to upload multiple attachments concurrently.
        
        IMPORTANT: This method checks if the entity (invoice/bill) exists before
        uploading its attachment. Attachments are only uploaded for successfully
        created entities.
        
        Args:
            attachments: List of attachment info dicts with keys:
                - file_path: Path to the file
                - entity_type: Type of entity (Invoice, Bill, etc.)
                - doc_number: Document number to match with created entity
                - file_name: Original filename
            created_entities: Dict mapping doc_number to QB entity ID
            max_workers: Number of parallel upload threads (default 5)
            
        Returns:
            Dict with upload results
        """
        results = {
            "total": len(attachments),
            "uploaded": 0,
            "failed": 0,
            "skipped": 0,
            "details": []
        }
        
        if not attachments:
            return results
        
        # Filter attachments to only those with created entities
        valid_attachments = []
        for attachment in attachments:
            doc_number = attachment.get("doc_number")
            if doc_number in created_entities:
                attachment["entity_id"] = created_entities[doc_number]
                valid_attachments.append(attachment)
            else:
                results["skipped"] += 1
                results["details"].append({
                    "file_name": attachment.get("file_name"),
                    "doc_number": doc_number,
                    "status": "skipped",
                    "reason": "Entity not created - cannot upload attachment"
                })
                self.logger.warning(
                    f"Skipping attachment '{attachment.get('file_name')}' - "
                    f"Entity '{doc_number}' was not created"
                )
        
        if not valid_attachments:
            self.logger.info("No valid attachments to upload (all entities failed or no attachments)")
            return results
        
        self.logger.info(f"Starting parallel attachment upload: {len(valid_attachments)} files with {max_workers} workers")
        
        # Create semaphore to limit concurrent uploads
        semaphore = asyncio.Semaphore(max_workers)
        
        async def upload_with_semaphore(attachment_info: Dict[str, Any]) -> Dict[str, Any]:
            async with semaphore:
                return await self._upload_single_attachment(attachment_info)
        
        # Create tasks for all attachments
        tasks = [upload_with_semaphore(att) for att in valid_attachments]
        
        # Execute all uploads concurrently
        upload_results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # Process results
        for attachment, result in zip(valid_attachments, upload_results):
            if isinstance(result, Exception):
                results["failed"] += 1
                results["details"].append({
                    "file_name": attachment.get("file_name"),
                    "doc_number": attachment.get("doc_number"),
                    "entity_id": attachment.get("entity_id"),
                    "status": "failed",
                    "error": str(result)
                })
            elif result.get("success"):
                results["uploaded"] += 1
                results["details"].append({
                    "file_name": attachment.get("file_name"),
                    "doc_number": attachment.get("doc_number"),
                    "entity_id": attachment.get("entity_id"),
                    "attachment_id": result.get("attachment_id"),
                    "status": "uploaded"
                })
            else:
                results["failed"] += 1
                results["details"].append({
                    "file_name": attachment.get("file_name"),
                    "doc_number": attachment.get("doc_number"),
                    "entity_id": attachment.get("entity_id"),
                    "status": "failed",
                    "error": result.get("error", "Unknown error")
                })
        
        self.logger.info(
            f"Parallel attachment upload completed: "
            f"{results['uploaded']} uploaded, {results['failed']} failed, {results['skipped']} skipped"
        )
        
        return results
    
    async def _upload_single_attachment(self, attachment_info: Dict[str, Any]) -> Dict[str, Any]:
        """
        Upload a single attachment to QuickBooks.
        
        This is called by the parallel upload method for each attachment.
        
        Args:
            attachment_info: Dict containing:
                - file_path: Path to the file
                - entity_type: Type of entity
                - entity_id: QB entity ID
                - file_name: Original filename
                
        Returns:
            Upload result dict
        """
        file_path = attachment_info.get("file_path")
        entity_type = attachment_info.get("entity_type")
        entity_id = attachment_info.get("entity_id")
        file_name = attachment_info.get("file_name")
        
        self.logger.info(f"Uploading attachment: {file_name} -> {entity_type} ID: {entity_id}")
        
        return await self.upload_attachment(
            file_path=file_path,
            entity_type=entity_type,
            entity_id=entity_id,
            file_name=file_name
        )
    
    async def verify_entity_exists(self, entity_type: str, entity_id: str) -> bool:
        """
        Verify that an entity exists in QuickBooks before uploading attachment.
        
        Args:
            entity_type: Type of entity (Invoice, Bill, etc.)
            entity_id: QuickBooks entity ID
            
        Returns:
            True if entity exists, False otherwise
        """
        try:
            # Query for the entity
            query = f"SELECT Id FROM {entity_type} WHERE Id = '{entity_id}'"
            response = await self._make_request(
                method="GET",
                endpoint="/query",
                params={"query": query, "minorversion": "75"}
            )
            
            query_response = response.get("QueryResponse", {})
            entities = query_response.get(entity_type, [])
            
            return len(entities) > 0
            
        except Exception as e:
            self.logger.warning(f"Error verifying entity {entity_type} {entity_id}: {str(e)}")
            return False

