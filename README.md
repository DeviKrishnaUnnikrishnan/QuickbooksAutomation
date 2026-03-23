# QBAutomation - QuickBooks Automation System

[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://python.org)
[![Flask](https://img.shields.io/badge/Flask-3.0+-green.svg)](https://flask.palletsprojects.com/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.109+-teal.svg)](https://fastapi.tiangolo.com/)

> Automate data entry into QuickBooks Online from various financial documents including invoices, bills, credit notes, supplier credits, and expense reports.

## 🎯 Overview

QBAutomation is a web-based application that automates the extraction of financial data from spreadsheet files and seamlessly integrates with QuickBooks Online API for automated data entry. This solution reduces manual effort, minimizes errors, and enhances overall efficiency in managing accounting tasks.

## ✨ Features

- **📁 Document Upload**: Support for single and batch file uploads (PDF, JPG, JPEG, PNG, XLSX, XLS, CSV)
- **📊 Data Extraction**: Automated data extraction from spreadsheets using pandas
- **🔐 OAuth 2.0 Authentication**: Secure QuickBooks Online integration
- **📤 QuickBooks Integration**: Create invoices, bills, credit notes, and sales receipts automatically
- **💰 Sales Receipt Support**: Process immediate payments with sales receipts deposited to Undeposited Funds
- **🔔 Notifications**: Real-time success/failure notifications
- **📝 Logging**: Comprehensive API and error logging
- **🎨 Modern UI**: Responsive web interface with drag-and-drop upload

## 📋 Supported Transaction Types

- **Sales (Invoices)**: Create customer invoices with line items
- **Purchase (Bills)**: Create vendor bills with line items
- **Journal Entries**: Create journal entries for accounting adjustments
- **Sales Receipts**: Create sales receipts for immediate cash/payment transactions (deposited to Undeposited Funds)

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     FRONTEND (HTML/CSS/JS)                  │
│     Upload Module | Credentials | Status | Dashboard        │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                 BACKEND (Flask + FastAPI)                   │
│   FileHandler | DataExtractor | QuickBooksService | Auth    │
└─────────────────────────────────────────────────────────────┘
                              │
              ┌───────────────┼───────────────┐
              ▼               ▼               ▼
         [SQLite DB]    [Temp Storage]   [QuickBooks API]
```

## 🚀 Quick Start

### Prerequisites

- Python 3.10+
- pip (Python package manager)
- QuickBooks Developer Account

### Installation

1. **Clone the repository**
   ```bash
   git clone https://github.com/yourusername/QBAutomation.git
   cd QBAutomation
   ```

2. **Create virtual environment**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment**
   ```bash
   cp .env.sample .env
   # Edit .env with your QuickBooks credentials
   ```

5. **Run the application**
   ```bash
   python app.py
   ```

6. **Open in browser**
   - Web Interface: http://localhost:5000
   - API Docs: http://localhost:5000/api/docs

## 📁 Project Structure

```
QBAutomation/
├── src/
│   ├── config.py              # Configuration management
│   ├── fastAPI/               # FastAPI application
│   │   ├── routers/           # API endpoints
│   │   │   ├── documents.py   # Document upload/extraction
│   │   │   └── quickbooks.py  # QuickBooks integration
│   │   └── dependencies.py    # Dependency injection
│   ├── controller/            # Business logic services
│   │   ├── logger_service.py  # Logging service
│   │   ├── extraction_service.py  # Data extraction
│   │   ├── submission_service.py  # QB submission
│   │   └── auth_service.py    # OAuth authentication
│   ├── model/                 # Database models
│   │   └── base.py            # SQLAlchemy models
│   └── database/              # SQLite database
├── static/                    # Static assets
│   ├── css/styles.css         # Main stylesheet
│   ├── js/app.js              # Main JavaScript
│   └── assets/                # Images, favicons
├── templates/
│   └── index.html             # Main HTML template
├── tests/                     # Test suite
├── app.py                     # Application entry point
├── requirements.txt           # Python dependencies
└── .env                       # Environment configuration
```

## � How to Use

### 1. Connect to QuickBooks
- Click "Connect to QuickBooks" button
- Authorize the application with your QuickBooks account
- Wait for connection confirmation

### 2. Select Transaction Type
Choose from four transaction types:
- **Sales**: Create customer invoices
- **Purchase**: Create vendor bills
- **Journal**: Create journal entries
- **Sales Receipt**: Create sales receipts for immediate payments

### 3. Upload Documents
- Drag and drop files or click to browse
- Supported formats: PDF, JPG, PNG, XLSX, CSV
- Multiple files can be uploaded at once

### 4. Review & Submit
- Review extracted data in the preview panel
- Edit data if needed
- Click "Submit to QuickBooks" to create the transactions

### 📄 Sales Receipt CSV Format

For processing immediate payment transactions (deposited to Undeposited Funds):

```csv
DATE,Description,Receipt,Payment,Account,Deposit to Account Ref,Payment Method
2025-11-01,Receipt against HLB bill,SR001,1350.00,ABC Company,Undeposited Funds,Bank Transfer
2025-11-02,Payment for services,SR002,2500.00,XYZ Corp,Undeposited Funds,Cash
2025-11-03,Product sale payment,SR003,750.50,John Doe,Undeposited Funds,Credit Card
```

**Field Mapping:**
| CSV Column | QuickBooks Field | Required | Description |
|-----------|------------------|----------|-------------|
| DATE | TxnDate | Yes | Transaction date (YYYY-MM-DD or D/M/YYYY) |
| Description | PrivateNote | No | Receipt description/memo |
| Receipt | DocNumber | Yes | Receipt number/identifier |
| Payment | TotalAmt | Yes | Payment amount received |
| Account | CustomerRef | Yes | Customer name (must exist in QB) |
| Deposit to Account Ref | DepositToAccountRef | No | Deposit account (default: Undeposited Funds) |
| Payment Method | PaymentMethodRef | No | Payment method (e.g., Cash, Credit Card) |

**Sample file**: See [temp/sample_sales_receipts.csv](temp/sample_sales_receipts.csv)

## �🔧 Configuration

Configure the application via `.env` file:

```env
# Application
APP_NAME=QBAutomation
APP_ENV=development
DEBUG=True
SECRET_KEY=your-secret-key

# QuickBooks API
QB_CLIENT_ID=your-client-id
QB_CLIENT_SECRET=your-client-secret
QB_REDIRECT_URI=http://localhost:5000/callback
QB_ENVIRONMENT=sandbox

# File Upload
MAX_FILE_SIZE_MB=10
MAX_BATCH_SIZE=50
```

## 📡 API Endpoints

### Documents

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/v1/documents/health` | Health check |
| GET | `/api/v1/documents/mappings` | List column mappings |
| POST | `/api/v1/documents/upload` | Upload documents |

### QuickBooks

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/v1/quickbooks/authorize` | Get OAuth URL |
| GET | `/api/v1/quickbooks/callback` | OAuth callback |
| GET | `/api/v1/quickbooks/token` | Check token status |
| POST | `/api/v1/quickbooks/submit` | Submit to QuickBooks |

## 🧪 Testing

Run the test suite:

```bash
# Run all tests
pytest

# Run with coverage
pytest --cov=src --cov-report=html

# Run specific test file
pytest tests/test_extraction.py -v
```

## 📊 Database Schema

The application uses SQLite with the following main tables:

- `users` - Application users
- `user_qb_credentials` - QuickBooks API credentials (encrypted)
- `auth_tokens` - OAuth tokens (encrypted)
- `api_logs` - API request/response logs
- `error_logs` - Error tracking
- `notifications` - User notifications
- `qb_sync_history` - QuickBooks sync history
- `configurations` - System configurations
- `column_mappings` - Data extraction mappings

## 🔐 Security

- OAuth 2.0 for QuickBooks authentication
- Fernet symmetric encryption for sensitive data
- CSRF protection for OAuth flow
- Input sanitization and validation
- Secure session management

## 📋 Requirements Met

| Requirement | Status |
|-------------|--------|
| FR-001 to FR-033 | ✅ Functional Requirements |
| NFR-001 to NFR-023 | ✅ Non-Functional Requirements |
| HLR-001 to HLR-014 | ✅ High-Level Requirements |
| LLR-001 to LLR-054 | ✅ Low-Level Requirements |

## 📝 License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## 🤝 Contributing

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## 📧 Support

For support, email support@qbautomation.local or open an issue on GitHub.

---

**Built with ❤️ for QuickBooks Automation**
