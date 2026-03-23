/**
 * QBAutomation - Main JavaScript Application
 * ==========================================
 * Version: 1.0
 * Created: January 14, 2026
 * 
 * Implements: FR-001 to FR-033
 */

// =============================================================================
// CONFIGURATION
// =============================================================================

const API_BASE = '/api';
const MAX_FILE_SIZE = 10 * 1024 * 1024; // 10MB
const MAX_BATCH_SIZE = 50;
const ALLOWED_EXTENSIONS = ['pdf', 'jpg', 'jpeg', 'png', 'xlsx', 'xls', 'csv'];

// =============================================================================
// STATE MANAGEMENT
// =============================================================================

const AppState = {
    files: [],
    extractedData: [],
    isConnected: false,
    userId: null,
    username: null,
    currentTab: 0,
    companyInfo: null,
    // State for entity creation modal
    missingEntities: [],
    createdEntities: [],
    currentEntityIndex: 0,
    pendingSubmission: null,
    // Modal mode: 'error-recovery' or 'standalone'
    modalMode: 'error-recovery',
    // Notification state
    notificationCount: 0,
    notifications: [],
};

// =============================================================================
// UTILITY FUNCTIONS
// =============================================================================

/**
 * Format file size for display
 */
function formatFileSize(bytes) {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}

/**
 * Get file extension
 */
function getFileExtension(filename) {
    return filename.split('.').pop().toLowerCase();
}

/**
 * Get file icon based on extension
 */
function getFileIcon(extension) {
    const icons = {
        'pdf': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M14 2H6c-1.1 0-2 .9-2 2v16c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V8l-6-6zM6 20V4h7v5h5v11H6z"/></svg>',
        'jpg': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"/></svg>',
        'jpeg': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"/></svg>',
        'png': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"/></svg>',
        'xlsx': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M19 3H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM9 17H7v-7h2v7zm4 0h-2V7h2v10zm4 0h-2v-4h2v4z"/></svg>',
        'xls': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M19 3H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zM9 17H7v-7h2v7zm4 0h-2V7h2v10zm4 0h-2v-4h2v4z"/></svg>',
        'csv': '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1" ry="1"/></svg>',
    };
    return icons[extension] || '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><path d="M10 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2h-8l-2-2z"/></svg>';
}

/**
 * Show loading overlay
 */
function showLoading(message = 'Processing...') {
    const overlay = document.getElementById('loading-overlay');
    const text = document.getElementById('loading-text');
    text.textContent = message;
    overlay.classList.remove('hidden');
}

/**
 * Hide loading overlay
 */
function hideLoading() {
    document.getElementById('loading-overlay').classList.add('hidden');
}

/**
 * Show notification
 */
function showNotification(message, type = 'info') {
    const container = document.getElementById('notifications-container');
    const icons = {
        success: '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>',
        error: '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>',
        warning: '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg>',
        info: '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/></svg>',
    };
    
    const notification = document.createElement('div');
    notification.className = `notification ${type}`;
    notification.innerHTML = `
        <span class="notification-icon">${icons[type]}</span>
        <span class="notification-message">${message}</span>
        <button class="notification-close" onclick="this.parentElement.remove()">×</button>
    `;
    
    container.appendChild(notification);
    
    // Auto-remove after 5 seconds
    setTimeout(() => {
        notification.remove();
    }, 5000);
    
    // Add to notifications list
    addToNotificationHistory(message, type);
}

/**
 * Add notification to history
 */
function addToNotificationHistory(message, type) {
    // Add to state
    const timestamp = new Date().toLocaleTimeString();
    AppState.notifications.unshift({ message, type, timestamp });
    AppState.notificationCount++;
    
    // Keep only last 50 notifications
    if (AppState.notifications.length > 50) {
        AppState.notifications.pop();
    }
    
    // Update badge
    updateNotificationBadge();
    
    // Update dropdown list
    renderNotificationDropdown();
    
    // Also update legacy notifications-list if exists (for backwards compatibility)
    const list = document.getElementById('notifications-list');
    if (list) {
        const item = document.createElement('div');
        item.className = `notification ${type}`;
        item.innerHTML = `
            <span class="notification-icon">${type === 'success' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>' : type === 'error' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>' : '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/></svg>'}</span>
            <span class="notification-message">${message}</span>
            <span style="font-size: 0.75rem; color: #6c757d;">${timestamp}</span>
        `;
        list.insertBefore(item, list.firstChild);
    }
}

/**
 * Update notification badge count
 */
function updateNotificationBadge() {
    const badge = document.getElementById('notification-badge');
    if (badge) {
        if (AppState.notificationCount > 0) {
            badge.textContent = AppState.notificationCount > 99 ? '99+' : AppState.notificationCount;
            badge.classList.remove('hidden');
        } else {
            badge.classList.add('hidden');
        }
    }
}

/**
 * Toggle notification dropdown
 */
function toggleNotificationDropdown() {
    const dropdown = document.getElementById('notification-dropdown');
    if (dropdown) {
        dropdown.classList.toggle('hidden');
        
        // Reset notification count when opened
        if (!dropdown.classList.contains('hidden')) {
            AppState.notificationCount = 0;
            updateNotificationBadge();
        }
    }
}

/**
 * Render notification dropdown list
 */
function renderNotificationDropdown() {
    const list = document.getElementById('notification-dropdown-list');
    if (!list) return;
    
    if (AppState.notifications.length === 0) {
        list.innerHTML = '<p class="empty-state">No notifications yet</p>';
        return;
    }
    
    list.innerHTML = AppState.notifications.map(n => `
        <div class="notification ${n.type}">
            <span class="notification-icon">${n.type === 'success' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>' : n.type === 'error' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>' : n.type === 'warning' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg>' : '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/></svg>'}</span>
            <span class="notification-message">${n.message}</span>
            <span style="font-size: 0.7rem; color: #6c757d; margin-left: auto;">${n.timestamp}</span>
        </div>
    `).join('');
}

/**
 * Clear notification history
 */
function clearNotificationHistory() {
    AppState.notifications = [];
    AppState.notificationCount = 0;
    updateNotificationBadge();
    renderNotificationDropdown();
    
    // Also clear legacy list
    const legacyList = document.getElementById('notifications-list');
    if (legacyList) {
        legacyList.innerHTML = '';
    }
}

/**
 * Close notification dropdown when clicking outside
 */
function initNotificationDropdownClose() {
    document.addEventListener('click', (e) => {
        const dropdown = document.getElementById('notification-dropdown');
        const bell = document.getElementById('notification-bell');
        
        if (dropdown && bell && !dropdown.contains(e.target) && !bell.contains(e.target)) {
            dropdown.classList.add('hidden');
        }
    });
}

/**
 * Make API request
 */
async function apiRequest(endpoint, options = {}) {
    const url = `${API_BASE}${endpoint}`;
    
    const defaultOptions = {
        headers: {
            'Content-Type': 'application/json',
        },
    };
    
    const mergedOptions = { ...defaultOptions, ...options };
    
    // Don't set Content-Type for FormData
    if (options.body instanceof FormData) {
        delete mergedOptions.headers['Content-Type'];
    }
    
    try {
        const response = await fetch(url, mergedOptions);
        const data = await response.json();
        
        if (!response.ok) {
            throw new Error(data.detail || data.message || 'Request failed');
        }
        
        return data;
    } catch (error) {
        console.error('API Error:', error);
        throw error;
    }
}

// =============================================================================
// CONNECTION MANAGEMENT
// =============================================================================

/**
 * Check QuickBooks connection status
 */
async function checkConnectionStatus() {
    const statusElement = document.getElementById('connection-status');
    const statusText = statusElement.querySelector('.status-text');
    const connectBtn = document.getElementById('connect-btn');
    const disconnectBtn = document.getElementById('disconnect-btn');
    
    try {
        const data = await apiRequest('/quickbooks/token');
        
        // Parse expires_at as UTC (server stores in UTC)
        // Append 'Z' if not present to ensure UTC interpretation
        let expiresAtStr = data.expires_at;
        if (expiresAtStr && !expiresAtStr.endsWith('Z') && !expiresAtStr.includes('+')) {
            expiresAtStr += 'Z';
        }
        const expiresAt = new Date(expiresAtStr);
        const now = new Date();
        
        console.log('Token status:', { has_token: data.has_token, expires_at: expiresAtStr, parsed: expiresAt, now: now, valid: expiresAt > now });
        
        if (data.has_token && expiresAt > now) {
            AppState.isConnected = true;
            statusElement.classList.remove('disconnected');
            statusElement.classList.add('connected');
            
            // Format expiration date
            const hoursUntilExpiry = Math.floor((expiresAt - now) / (1000 * 60 * 60));
            
            statusText.textContent = `Connected to QuickBooks`;
            statusText.title = `Token expires at ${expiresAt.toLocaleString()}`;
            
            connectBtn.classList.add('hidden');
            disconnectBtn.classList.remove('hidden');
            
            // Enable QB Management buttons when connected
            const qbManagementSection = document.getElementById('qb-management-section');
            if (qbManagementSection) {
                qbManagementSection.classList.remove('hidden');
                const buttons = qbManagementSection.querySelectorAll('.btn');
                buttons.forEach(btn => btn.disabled = false);
            }
            
            // Show success notification on first load only if not from callback
            const urlParams = new URLSearchParams(window.location.search);
            if (!urlParams.get('auth') && !sessionStorage.getItem('connection_shown')) {
                showNotification('QuickBooks connection is active', 'success');
                sessionStorage.setItem('connection_shown', 'true');
            }
        } else {
            setDisconnectedStatus();
        }
    } catch (error) {
        setDisconnectedStatus();
    }
    
    // Update submit button state if preview is visible
    updateSubmitButtonState();
}

function setDisconnectedStatus() {
    const statusElement = document.getElementById('connection-status');
    const statusText = statusElement.querySelector('.status-text');
    const connectBtn = document.getElementById('connect-btn');
    const disconnectBtn = document.getElementById('disconnect-btn');
    
    AppState.isConnected = false;
    statusElement.classList.remove('connected');
    statusElement.classList.add('disconnected');
    statusText.textContent = 'Not Connected';
    
    connectBtn.classList.remove('hidden');
    disconnectBtn.classList.add('hidden');
    
    // Disable QB Management buttons when disconnected (but keep section visible)
    const qbManagementSection = document.getElementById('qb-management-section');
    if (qbManagementSection) {
        const buttons = qbManagementSection.querySelectorAll('.btn');
        buttons.forEach(btn => {
            btn.disabled = true;
            btn.title = 'Connect to QuickBooks first';
        });
    }
}

/**
 * Load and display QuickBooks company information
 */
async function loadCompanyInfo() {
    const companySection = document.getElementById('company-selection');
    const companyInfo = document.getElementById('company-info');
    
    try {
        // Show section with loading state
        companySection.classList.remove('hidden');
        companyInfo.innerHTML = '<p class="loading-text">Loading company information...</p>';
        
        // Fetch company info from API
        const data = await apiRequest('/quickbooks/company');
        
        if (data.success && data.company) {
            const company = data.company;
            AppState.companyInfo = company;
            
            // Display company information
            companyInfo.innerHTML = `
                <div class="info-row">
                    <span class="info-label">Company Name:</span>
                    <span class="info-value"><strong>${company.company_name || 'N/A'}</strong></span>
                </div>
                ${company.legal_name ? `
                <div class="info-row">
                    <span class="info-label">Legal Name:</span>
                    <span class="info-value">${company.legal_name}</span>
                </div>
                ` : ''}
                ${company.email ? `
                <div class="info-row">
                    <span class="info-label">Email:</span>
                    <span class="info-value">${company.email}</span>
                </div>
                ` : ''}
                ${company.country ? `
                <div class="info-row">
                    <span class="info-label">Country:</span>
                    <span class="info-value">${company.country}</span>
                </div>
                ` : ''}
            `;
        } else {
            throw new Error('Failed to load company information');
        }
    } catch (error) {
        console.error('Error loading company info:', error);
        companyInfo.innerHTML = `
            <p class="loading-text" style="color: var(--danger-color);">
                ⚠️ Unable to load company information. Please reconnect to QuickBooks.
            </p>
        `;
    }
}

/**
 * Connect to QuickBooks
 */
async function connectToQuickBooks() {
    showLoading('Connecting to QuickBooks...');
    
    try {
        const data = await apiRequest('/quickbooks/authorize');
        
        // Redirect to QuickBooks authorization page
        window.location.href = data.authorization_url;
    } catch (error) {
        hideLoading();
        showNotification('Failed to initiate connection: ' + error.message, 'error');
    }
}

/**
 * Disconnect from QuickBooks
 */
async function disconnectQuickBooks() {
    if (!confirm('Are you sure you want to disconnect from QuickBooks? This will reset the application and clear all data.')) {
        return;
    }
    
    showLoading('Disconnecting from QuickBooks...');
    
    try {
        const result = await apiRequest('/quickbooks/disconnect', {
            method: 'POST',
        });
        
        // Reset application state
        resetApplication();
        
        showNotification('Successfully disconnected from QuickBooks', 'success');
    } catch (error) {
        showNotification('Failed to disconnect: ' + error.message, 'error');
    } finally {
        hideLoading();
    }
}

/**
 * Reset the entire application to initial state
 */
function resetApplication() {
    // Clear AppState
    AppState.files = [];
    AppState.extractedData = [];
    AppState.isConnected = false;
    AppState.currentTab = 0;
    AppState.companyInfo = null;
    AppState.missingEntities = [];
    AppState.createdEntities = [];
    AppState.currentEntityIndex = 0;
    AppState.pendingSubmission = null;
    AppState.modalMode = 'error-recovery';
    
    // Clear file input
    const fileInput = document.getElementById('file-input');
    if (fileInput) {
        fileInput.value = '';
    }
    
    // Clear file list display
    renderFileList();
    updateUploadButtons();
    
    // Clear preview section content but keep it visible
    const previewSection = document.getElementById('preview-section');
    if (previewSection) {
        previewSection.classList.remove('hidden');
    }
    
    const extractionTabs = document.getElementById('extraction-tabs');
    if (extractionTabs) {
        extractionTabs.innerHTML = '';
    }
    
    const extractionContent = document.getElementById('extraction-content');
    if (extractionContent) {
        extractionContent.innerHTML = `
            <div class="empty-preview-state">
                <div class="preview-icon">📄</div>
                <h3>No Data Extracted Yet</h3>
                <p>Upload spreadsheet files from the left panel to extract and preview invoice or bill data here. You can then edit and submit to QuickBooks.</p>
            </div>
        `;
    }
    
    // Hide and clear results section
    const resultsSection = document.getElementById('results-section');
    if (resultsSection) {
        resultsSection.classList.add('hidden', 'collapsed');
    }
    
    const resultsContent = document.getElementById('results-content');
    if (resultsContent) {
        resultsContent.innerHTML = '';
    }
    
    // Hide company selection
    const companySelection = document.getElementById('company-selection');
    if (companySelection) {
        companySelection.classList.add('hidden');
    }
    
    // Reset transaction type dropdown to default
    const transactionType = document.getElementById('transaction-type');
    if (transactionType) {
        transactionType.value = 'sales';
    }
    
    // Update connection status UI
    setDisconnectedStatus();
    updateSubmitButtonState();
    
    // Hide edit/save buttons if visible
    const editDataBtn = document.getElementById('edit-data-btn');
    const saveDataBtn = document.getElementById('save-data-btn');
    const submitBtn = document.getElementById('submit-btn');
    
    if (editDataBtn) {
        editDataBtn.classList.remove('hidden');
    }
    if (saveDataBtn) {
        saveDataBtn.classList.add('hidden');
    }
    if (submitBtn) {
        submitBtn.classList.remove('hidden');
    }
}

// =============================================================================
// FILE UPLOAD MANAGEMENT
// =============================================================================

/**
 * Initialize upload area
 */
function initUploadArea() {
    const uploadArea = document.getElementById('upload-area');
    const fileInput = document.getElementById('file-input');
    
    // Click to browse
    uploadArea.addEventListener('click', () => fileInput.click());
    
    // Drag and drop
    uploadArea.addEventListener('dragover', (e) => {
        e.preventDefault();
        uploadArea.classList.add('dragover');
    });
    
    uploadArea.addEventListener('dragleave', () => {
        uploadArea.classList.remove('dragover');
    });
    
    uploadArea.addEventListener('drop', (e) => {
        e.preventDefault();
        uploadArea.classList.remove('dragover');
        handleFiles(e.dataTransfer.files);
    });
    
    // File input change
    fileInput.addEventListener('change', (e) => {
        handleFiles(e.target.files);
    });
}

/**
 * Handle selected files
 */
function handleFiles(files) {
    const fileList = Array.from(files);
    
    for (const file of fileList) {
        // Check extension
        const ext = getFileExtension(file.name);
        if (!ALLOWED_EXTENSIONS.includes(ext)) {
            showNotification(`File type not allowed: ${file.name}`, 'warning');
            continue;
        }
        
        // Check size
        if (file.size > MAX_FILE_SIZE) {
            showNotification(`File too large: ${file.name} (max ${formatFileSize(MAX_FILE_SIZE)})`, 'warning');
            continue;
        }
        
        // Check batch size
        if (AppState.files.length >= MAX_BATCH_SIZE) {
            showNotification(`Maximum ${MAX_BATCH_SIZE} files allowed`, 'warning');
            break;
        }
        
        // Check for duplicates
        if (AppState.files.some(f => f.name === file.name && f.size === file.size)) {
            continue;
        }
        
        AppState.files.push(file);
    }
    
    renderFileList();
    updateUploadButtons();
}

/**
 * Render file list
 */
function renderFileList() {
    const container = document.getElementById('file-list');
    
    if (AppState.files.length === 0) {
        container.innerHTML = '';
        return;
    }
    
    container.innerHTML = AppState.files.map((file, index) => `
        <div class="file-item">
            <div class="file-info">
                <span class="file-icon">${getFileIcon(getFileExtension(file.name))}</span>
                <span class="file-name" title="${file.name}">${file.name}</span>
                <span class="file-size">${formatFileSize(file.size)}</span>
            </div>
            <button class="file-remove" onclick="removeFile(${index})" title="Remove">×</button>
        </div>
    `).join('');
}

/**
 * Remove file from list
 */
function removeFile(index) {
    AppState.files.splice(index, 1);
    renderFileList();
    updateUploadButtons();
}

/**
 * Clear all files
 */
function clearFiles() {
    AppState.files = [];
    document.getElementById('file-input').value = '';
    renderFileList();
    updateUploadButtons();
    
    // Hide preview section
    document.getElementById('preview-section').classList.add('hidden');
    AppState.extractedData = [];
}

/**
 * Update upload button states
 */
function updateUploadButtons() {
    const uploadBtn = document.getElementById('upload-btn');
    const clearBtn = document.getElementById('clear-btn');
    
    const hasFiles = AppState.files.length > 0;
    
    uploadBtn.disabled = !hasFiles;
    clearBtn.disabled = !hasFiles;
}

/**
 * Upload files
 */
async function uploadFiles() {
    if (AppState.files.length === 0) {
        showNotification('Please select files to upload', 'warning');
        return;
    }
    
    // Get selected transaction type
    const transactionType = document.getElementById('transaction-type').value;
    let documentType;
    if (transactionType === 'sales') {
        documentType = 'invoice';
    } else if (transactionType === 'purchase') {
        documentType = 'bill';
    } else if (transactionType === 'journal') {
        documentType = 'journal';
    } else if (transactionType === 'sales_receipt') {
        documentType = 'sales_receipt';
    } else if (transactionType === 'bill_payment') {
        documentType = 'bill_payment';
    } else {
        documentType = 'invoice';
    }
    
    showLoading(`Uploading and extracting data for ${transactionType}...`);
    
    try {
        const formData = new FormData();
        
        for (const file of AppState.files) {
            formData.append('files', file);
        }
        formData.append('document_type', documentType);
        formData.append('transaction_type', transactionType);
        
        const result = await apiRequest('/documents/upload', {
            method: 'POST',
            body: formData,
        });
        
        AppState.extractedData = result.documents || [];
        
        if (AppState.extractedData.length > 0) {
            renderPreview();
            document.getElementById('preview-section').classList.remove('hidden');
            
            // Count spreadsheets and attachments
            const spreadsheets = AppState.extractedData.filter(d => d.document_type === 'spreadsheet');
            const attachments = AppState.extractedData.filter(d => d.document_type !== 'spreadsheet');
            
            let message = `Successfully processed ${spreadsheets.length} spreadsheet(s)`;
            if (attachments.length > 0) {
                message += ` and saved ${attachments.length} attachment(s)`;
            }
            showNotification(message, 'success');
        } else {
            showNotification('No data could be extracted from the files', 'warning');
        }
        
    } catch (error) {
        showNotification('Upload failed: ' + error.message, 'error');
    } finally {
        hideLoading();
    }
}

// =============================================================================
// PREVIEW MANAGEMENT
// =============================================================================

/**
 * Render extraction preview
 */
async function renderPreview() {
    const tabsContainer = document.getElementById('extraction-tabs');
    const contentContainer = document.getElementById('extraction-content');
    const previewSection = document.getElementById('preview-section');
    
    // Remove empty state styling
    if (previewSection) {
        previewSection.classList.remove('no-data');
    }
    
    // Show action buttons
    const editBtn = document.getElementById('edit-data-btn');
    const submitBtn = document.getElementById('submit-btn');
    if (editBtn) editBtn.classList.remove('hidden');
    if (submitBtn) submitBtn.classList.remove('hidden');
    
    // Render tabs
    tabsContainer.innerHTML = AppState.extractedData.map((doc, index) => `
        <button class="tab ${index === 0 ? 'active' : ''}" 
                onclick="switchTab(${index})"
                data-index="${index}">
            ${doc.document_name || `Document ${index + 1}`}
        </button>
    `).join('');
    
    // Render first tab content
    renderTabContent(0);
    
    // Reset edit/save buttons to initial state
    document.getElementById('edit-data-btn').classList.remove('hidden');
    document.getElementById('save-data-btn').classList.add('hidden');
    
    // Load company info if connected
    if (AppState.isConnected) {
        await loadCompanyInfo();
    }
    
    // Update submit button state based on connection
    updateSubmitButtonState();
}

/**
 * Update submit button state based on connection status
 */
function updateSubmitButtonState() {
    const submitBtn = document.getElementById('submit-btn');
    if (!submitBtn) {
        // Button doesn't exist yet (preview not shown)
        return;
    }
    
    if (!AppState.isConnected) {
        submitBtn.disabled = true;
        submitBtn.title = 'Please connect to QuickBooks first';
        submitBtn.innerHTML = '🔒 Connect to QuickBooks to Submit';
    } else {
        submitBtn.disabled = false;
        submitBtn.title = 'Submit extracted data to QuickBooks';
        submitBtn.innerHTML = '📤 Submit to QuickBooks';
    }
}

/**
 * Switch tab
 */
function switchTab(index) {
    AppState.currentTab = index;
    
    // Update tab states
    const tabs = document.querySelectorAll('.tab');
    tabs.forEach((tab, i) => {
        tab.classList.toggle('active', i === index);
    });
    
    // Reset edit/save buttons when switching tabs
    document.getElementById('edit-data-btn').classList.remove('hidden');
    document.getElementById('save-data-btn').classList.add('hidden');
    
    renderTabContent(index);
}

/**
 * Render tab content
 */
function renderTabContent(index) {
    const contentContainer = document.getElementById('extraction-content');
    const doc = AppState.extractedData[index];
    
    if (!doc || !doc.data || doc.data.length === 0) {
        contentContainer.innerHTML = '<p class="empty-state">No data available</p>';
        return;
    }
    
    const columns = doc.columns || Object.keys(doc.data[0] || {});
    const rows = doc.data;
    
    contentContainer.innerHTML = `
        <table class="data-table" id="data-table-${index}">
            <thead>
                <tr>
                    ${columns.map(col => `<th>${col}</th>`).join('')}
                </tr>
            </thead>
            <tbody>
                ${rows.map((row, rowIndex) => `
                    <tr data-row="${rowIndex}">
                        ${columns.map(col => `
                            <td data-col="${col}">${row[col] || ''}</td>
                        `).join('')}
                    </tr>
                `).join('')}
            </tbody>
        </table>
    `;
}

/**
 * Toggle fullscreen mode for the preview panel
 */
function toggleFullscreen() {
    const previewPanel = document.getElementById('preview-section');
    const expandIcon = document.getElementById('fullscreen-icon-expand');
    const collapseIcon = document.getElementById('fullscreen-icon-collapse');
    const fullscreenText = document.getElementById('fullscreen-text');
    
    if (!previewPanel) return;
    
    const isFullscreen = previewPanel.classList.contains('fullscreen-mode');
    
    if (isFullscreen) {
        // Exit fullscreen
        previewPanel.classList.remove('fullscreen-mode');
        if (expandIcon) expandIcon.classList.remove('hidden');
        if (collapseIcon) collapseIcon.classList.add('hidden');
        if (fullscreenText) fullscreenText.textContent = 'Fullscreen';
        document.body.style.overflow = '';
    } else {
        // Enter fullscreen
        previewPanel.classList.add('fullscreen-mode');
        if (expandIcon) expandIcon.classList.add('hidden');
        if (collapseIcon) collapseIcon.classList.remove('hidden');
        if (fullscreenText) fullscreenText.textContent = 'Exit';
        document.body.style.overflow = 'hidden';
    }
}

/**
 * Handle Escape key to exit fullscreen
 */
document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') {
        const previewPanel = document.getElementById('preview-section');
        if (previewPanel && previewPanel.classList.contains('fullscreen-mode')) {
            toggleFullscreen();
        }
    }
});

/**
 * Enable editing mode
 */
function enableEditing() {
    const table = document.getElementById(`data-table-${AppState.currentTab}`);
    if (!table) return;
    
    const cells = table.querySelectorAll('tbody td');
    
    cells.forEach(cell => {
        const value = cell.textContent;
        const col = cell.dataset.col;
        cell.innerHTML = `<input type="text" value="${value}" data-col="${col}" />`;
    });
    
    // Toggle buttons
    document.getElementById('edit-data-btn').classList.add('hidden');
    document.getElementById('save-data-btn').classList.remove('hidden');
    
    showNotification('Edit mode enabled. Make your changes and click Save.', 'info');
}

/**
 * Save edited data
 */
function saveEditedData() {
    const table = document.getElementById(`data-table-${AppState.currentTab}`);
    if (!table) return;
    
    const doc = AppState.extractedData[AppState.currentTab];
    const rows = table.querySelectorAll('tbody tr');
    const newData = [];
    
    rows.forEach(row => {
        const inputs = row.querySelectorAll('input');
        const rowData = {};
        inputs.forEach(input => {
            rowData[input.dataset.col] = input.value;
        });
        newData.push(rowData);
    });
    
    // Update the state with edited data
    AppState.extractedData[AppState.currentTab].data = newData;
    AppState.extractedData[AppState.currentTab].preview = newData.slice(0, 10);
    
    // Re-render the table in view mode
    renderTabContent(AppState.currentTab);
    
    // Toggle buttons
    document.getElementById('edit-data-btn').classList.remove('hidden');
    document.getElementById('save-data-btn').classList.add('hidden');
    
    showNotification('Changes saved successfully!', 'success');
}

// =============================================================================
// QUICKBOOKS SUBMISSION
// =============================================================================

/**
 * Submit to QuickBooks
 */
async function submitToQuickBooks() {
    if (!AppState.isConnected) {
        showNotification('Please connect to QuickBooks first', 'warning');
        return;
    }
    
    if (AppState.extractedData.length === 0) {
        showNotification('No data to submit', 'warning');
        return;
    }
    
    // Get the transaction type (sales, purchase, journal, sales_receipt, or bill_payment)
    const transactionType = document.getElementById('transaction-type')?.value || 'sales';
    let entityType;
    if (transactionType === 'sales') {
        entityType = 'Invoice';
    } else if (transactionType === 'purchase') {
        entityType = 'Bill';
    } else if (transactionType === 'journal') {
        entityType = 'JournalEntry';
    } else if (transactionType === 'sales_receipt') {
        entityType = 'SalesReceipt';
    } else if (transactionType === 'bill_payment') {
        entityType = 'BillPayment';
    } else {
        entityType = 'Invoice';
    }
    
    showLoading(`Submitting ${entityType}s to QuickBooks...`);
    
    try {
        // Use the data from AppState (which includes any saved edits)
        const documents = AppState.extractedData.map((doc) => {
            return {
                document_name: doc.document_name,
                document_type: doc.document_type || 'spreadsheet',
                data: doc.data,
            };
        });
        
        const result = await apiRequest('/quickbooks/submit', {
            method: 'POST',
            body: JSON.stringify({
                documents: documents,
                entity_type: entityType,
            }),
        });
        
        console.log('Submission result:', JSON.stringify(result, null, 2));
        
        // Always render results first and show the panel expanded
        renderResults(result, entityType);
        const resultsSection = document.getElementById('results-section');
        resultsSection.classList.remove('hidden');
        resultsSection.classList.remove('collapsed');
        // Scroll results into view so they are visible
        setTimeout(() => resultsSection.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
        
        // Check for verification failed items (missing customers/vendors)
        const verificationFailed = result.details.filter(d => d.status === 'verification_failed');
        
        console.log('Verification failed items:', verificationFailed);
        
        if (verificationFailed.length > 0) {
            // Extract unique missing entity names
            const missingEntities = extractMissingEntities(verificationFailed, entityType);
            
            console.log('Missing entities extracted:', missingEntities);
            
            if (missingEntities.length > 0) {
                hideLoading();
                // Store pending submission info, including any pending payments
                // from this submission so they can be shown after entity creation
                const previouslySaved = (AppState.pendingSubmission && AppState.pendingSubmission.savedPendingPayments) || [];
                const currentPending = result.pending_payments || [];
                const allRecoveryPending = [...previouslySaved, ...currentPending];
                const previouslySavedBillPayments = (AppState.pendingSubmission && AppState.pendingSubmission.savedPendingBillPayments) || [];
                const currentPendingBillPayments = Array.isArray(result.pending_bill_payments) ? result.pending_bill_payments : [];
                const responsePendingBillPayments = Array.isArray(result.pendingBillPayments) ? result.pendingBillPayments : [];
                const fallbackPendingBillPayments = Array.isArray(result.details)
                    ? result.details
                        .filter(detail => detail && detail.status === 'success' && detail.is_pending_match && detail.pending_bill_payment)
                        .map(detail => detail.pending_bill_payment)
                    : [];

                const allRecoveryBillPayments = Array.from(
                    new Map(
                        [
                            ...previouslySavedBillPayments,
                            ...currentPendingBillPayments,
                            ...responsePendingBillPayments,
                            ...fallbackPendingBillPayments,
                        ]
                            .filter(Boolean)
                            .map(bp => [
                                `${bp.doc_number || ''}::${bp.vendor_id || ''}::${bp.total_amount || ''}`,
                                bp,
                            ])
                    ).values()
                );
                AppState.pendingSubmission = {
                    documents: documents,
                    entityType: entityType,
                    result: result,
                    savedPendingPayments: allRecoveryPending,
                    savedPendingBillPayments: allRecoveryBillPayments
                };
                
                console.log('[PAYMENT MAPPING] Saving pending payments before entity modal:', AppState.pendingSubmission.savedPendingPayments.length);
                console.log('[BILL PAYMENT MAPPING] Saving pending bill payments before entity modal:', AppState.pendingSubmission.savedPendingBillPayments.length);

                // Keep pending payments visible via widget even while create-entity
                // modal is open, so users can open mapping later.
                if (entityType === 'SalesReceipt' && allRecoveryPending.length > 0) {
                    queuePendingPaymentsForWidget(allRecoveryPending);
                }
                if (entityType === 'BillPayment' && allRecoveryBillPayments.length > 0) {
                    queuePendingBillPaymentsForWidget(allRecoveryBillPayments);
                }
                
                // Show the create entity modal after showing results
                showCreateEntityModal(missingEntities, entityType);
                return;
            }
        }
        
        // Show appropriate notification
        if (result.failed_items === 0) {
            showNotification(`Successfully submitted ${result.successful_items} ${entityType}(s) to QuickBooks!`, 'success');
        } else {
            let message = `Submitted with ${result.failed_items} error(s): ${result.successful_items} succeeded`;
            showNotification(message, 'warning');
        }
        
        // =============================================================
        // PAYMENT-TO-INVOICE MAPPING: Show popup if pending payments
        // =============================================================
        // Merge any previously saved pending payments (from before create-entity modal)
        // with current result's pending payments
        const savedPendingPayments = (AppState.pendingSubmission && AppState.pendingSubmission.savedPendingPayments) || [];
        const currentPendingPayments = (result.pending_payments || []);
        const savedPendingBillPayments = (AppState.pendingSubmission && AppState.pendingSubmission.savedPendingBillPayments) || [];
        const currentPendingBillPayments = (result.pending_bill_payments || []);

        // Also pick up any payments already sitting in the widget state (not yet applied)
        // that came from an earlier batch / earlier submission cycle.
        const alreadyWidgetPending = (PaymentMappingState.pendingPayments || []).filter(
            p => p && !PaymentMappingState.appliedPayments.has(p.index)
        );

        const allPendingPayments = [...savedPendingPayments, ...currentPendingPayments];

        // hasRecoveryPending is true whenever there are pre-existing payments that must
        // not be wiped – either from AppState or already in the widget.
        const hasRecoveryPending = savedPendingPayments.length > 0 || alreadyWidgetPending.length > 0;
        
        if (entityType === 'SalesReceipt' && allPendingPayments.length > 0) {
            console.log('[PAYMENT MAPPING] Pending payments found:', allPendingPayments.length,
                '(saved:', savedPendingPayments.length,
                '+ current:', currentPendingPayments.length,
                '+ existing widget:', alreadyWidgetPending.length, ')');

            // Recovery / multi-batch flow: use widget-merge so we never overwrite
            // payments that exist from previous submissions.
            if (hasRecoveryPending) {
                queuePendingPaymentsForWidget(allPendingPayments);
                showNotification(
                    `${getPendingPaymentCount()} payment(s) awaiting invoice mapping. Open "Pending Payment Matches" widget to continue.`,
                    'info'
                );
                if (AppState.pendingSubmission) {
                    AppState.pendingSubmission = null;
                }
                hideLoading();
                return;
            }

            // First-ever batch for this session with no pre-existing payments:
            // open the full mapping modal directly.
            if (AppState.pendingSubmission) {
                AppState.pendingSubmission = null;
            }
            hideLoading();
            showPaymentInvoiceModal(allPendingPayments);
            return;
        }
        
        // =============================================================
        // BILL PAYMENT-TO-BILL MAPPING: Show popup if pending bill payments
        // =============================================================
        let fallbackPendingBillPayments = [];
        if (Array.isArray(result.details)) {
            fallbackPendingBillPayments = result.details
                .filter(detail => detail && detail.status === 'success' && detail.is_pending_match && detail.pending_bill_payment)
                .map(detail => detail.pending_bill_payment);
        }

        const responsePendingBillPayments =
            (Array.isArray(result.pending_bill_payments) ? result.pending_bill_payments : [])
            .concat(Array.isArray(result.pendingBillPayments) ? result.pendingBillPayments : []);

        const allPendingBillPayments = [
            ...savedPendingBillPayments,
            ...currentPendingBillPayments,
            ...responsePendingBillPayments,
            ...fallbackPendingBillPayments,
        ].filter(Boolean);

        const uniquePendingBillPayments = Array.from(
            new Map(
                allPendingBillPayments.map(bp => [
                    `${bp.doc_number || ''}::${bp.vendor_id || ''}::${bp.total_amount || ''}`,
                    bp,
                ])
            ).values()
        );

        const alreadyWidgetPendingBillPayments = (BillPaymentMappingState.pendingBillPayments || []).filter(
            bp => bp && !BillPaymentMappingState.appliedBillPayments.has(bp.index)
        );
        const hasRecoveryPendingBillPayments =
            savedPendingBillPayments.length > 0 || alreadyWidgetPendingBillPayments.length > 0;

        if (entityType === 'BillPayment' && uniquePendingBillPayments.length > 0) {
            console.log('[BILL PAYMENT MAPPING] Pending bill payments found:', uniquePendingBillPayments.length,
                '(saved:', savedPendingBillPayments.length,
                '+ current:', currentPendingBillPayments.length,
                '+ fallback:', fallbackPendingBillPayments.length,
                '+ existing widget:', alreadyWidgetPendingBillPayments.length, ')');

            if (hasRecoveryPendingBillPayments) {
                queuePendingBillPaymentsForWidget(uniquePendingBillPayments);
                showNotification(
                    `${getPendingBillPaymentCount()} bill payment(s) awaiting bill mapping. Open "Pending Bill Payment Matches" widget to continue.`,
                    'info'
                );
                if (AppState.pendingSubmission) {
                    AppState.pendingSubmission = null;
                }
                hideLoading();
                return;
            }

            if (AppState.pendingSubmission) {
                AppState.pendingSubmission = null;
            }
            hideLoading();
            showBillPaymentBillModal(uniquePendingBillPayments);
            return;
        }

        if (AppState.pendingSubmission) {
            AppState.pendingSubmission = null;
        }
        
    } catch (error) {
        showNotification('Submission failed: ' + error.message, 'error');
    } finally {
        hideLoading();
    }
}

/**
 * Extract missing entity names from verification failed details
 */
function extractMissingEntities(verificationFailed, entityType) {
    // BillPayment uses Vendors just like Bill
    const entityLabel = (entityType === 'Invoice' || entityType === 'SalesReceipt') ? 'Customer' : 'Vendor';
    const missingNames = new Set();
    
    verificationFailed.forEach(item => {
        const message = item.message || '';
        
        // Parse message like "Customer 'John Doe' not found in QuickBooks" or "Vendor 'XYZ' not found"
        const notFoundRegex = new RegExp(`${entityLabel} '([^']+)' not found`, 'i');
        const notFoundMatch = message.match(notFoundRegex);
        if (notFoundMatch && notFoundMatch[1]) {
            missingNames.add(notFoundMatch[1]);
            return;
        }
        
        // Parse message like "Vendor name is required for Bill 'DOC123'" - vendor name missing
        const requiredRegex = new RegExp(`${entityLabel} name is required.*?'([^']+)'`, 'i');
        const requiredMatch = message.match(requiredRegex);
        if (requiredMatch && requiredMatch[1]) {
            // Use document name as placeholder since we don't have vendor name
            missingNames.add(`New ${entityLabel} for ${requiredMatch[1]}`);
            return;
        }
        
        // Fallback: if message mentions "required" for this entity type, add generic entry
        if (message.toLowerCase().includes(`${entityLabel.toLowerCase()} name is required`)) {
            missingNames.add(`New ${entityLabel}`);
        }
    });
    
    return Array.from(missingNames);
}

/**
 * Open modal to create a customer (standalone mode)
 */
function openCreateCustomerModal() {
    if (!AppState.isConnected) {
        showNotification('Please connect to QuickBooks first', 'warning');
        return;
    }
    
    AppState.modalMode = 'standalone';
    AppState.missingEntities = [];
    AppState.createdEntities = [];
    AppState.currentEntityIndex = 0;
    AppState.pendingSubmission = null;
    
    const isCustomer = true;
    const entityLabel = 'Customer';
    
    // Update modal title
    document.getElementById('modal-title').textContent = `➕ Create New ${entityLabel}`;
    document.getElementById('entity-type').value = 'customer';
    
    // Show/hide customer-only and vendor-only fields
    const customerOnlyFields = document.getElementById('customer-only-fields');
    const customerTaxFields = document.getElementById('customer-tax-fields');
    const vendorOnlyFields = document.getElementById('vendor-only-fields');
    const notesSection = document.getElementById('notes-section');
    if (customerOnlyFields) {
        customerOnlyFields.style.display = 'grid';
    }
    if (customerTaxFields) {
        customerTaxFields.style.display = 'block';
    }
    if (vendorOnlyFields) {
        vendorOnlyFields.style.display = 'none';
    }
    if (notesSection) {
        notesSection.style.display = 'block';
    }
    
    // Hide missing entities list for standalone mode
    const missingContainer = document.getElementById('missing-entities-container');
    if (missingContainer) {
        missingContainer.style.display = 'none';
    }
    
    // Hide entity selector for standalone mode
    const selectorEl = document.getElementById('entity-selector');
    if (selectorEl) {
        selectorEl.style.display = 'none';
    }
    
    // Clear the form
    clearEntityForm();
    
    // Update button visibility for standalone mode
    updateModalButtons();
    
    // Show modal
    document.getElementById('create-entity-modal').classList.remove('hidden');
}

/**
 * Open modal to create a vendor (standalone mode)
 */
function openCreateVendorModal() {
    if (!AppState.isConnected) {
        showNotification('Please connect to QuickBooks first', 'warning');
        return;
    }
    
    AppState.modalMode = 'standalone';
    AppState.missingEntities = [];
    AppState.createdEntities = [];
    AppState.currentEntityIndex = 0;
    AppState.pendingSubmission = null;
    
    const isCustomer = false;
    const entityLabel = 'Vendor';
    
    // Update modal title
    document.getElementById('modal-title').textContent = `➕ Create New ${entityLabel}`;
    document.getElementById('entity-type').value = 'vendor';
    
    // Show/hide customer-only and vendor-only fields
    const customerOnlyFields = document.getElementById('customer-only-fields');
    const customerTaxFields = document.getElementById('customer-tax-fields');
    const vendorOnlyFields = document.getElementById('vendor-only-fields');
    const notesSection = document.getElementById('notes-section');
    if (customerOnlyFields) {
        customerOnlyFields.style.display = 'none';
    }
    if (customerTaxFields) {
        customerTaxFields.style.display = 'none';
    }
    if (vendorOnlyFields) {
        vendorOnlyFields.style.display = 'block';
    }
    if (notesSection) {
        notesSection.style.display = 'none';
    }
    
    // Hide missing entities list for standalone mode
    const missingContainer = document.getElementById('missing-entities-container');
    if (missingContainer) {
        missingContainer.style.display = 'none';
    }
    
    // Hide entity selector for standalone mode
    const selectorEl = document.getElementById('entity-selector');
    if (selectorEl) {
        selectorEl.style.display = 'none';
    }
    
    // Clear the form
    clearEntityForm();
    
    // Update button visibility for standalone mode
    updateModalButtons();
    
    // Show modal
    document.getElementById('create-entity-modal').classList.remove('hidden');
}

/**
 * Show the create entity modal
 */
function showCreateEntityModal(missingEntities, entityType) {
    AppState.modalMode = 'error-recovery';
    AppState.missingEntities = missingEntities.map(name => ({
        name: name,
        created: false,
        qbId: null
    }));
    AppState.createdEntities = [];
    AppState.currentEntityIndex = 0;
    
    const isCustomer = entityType === 'Invoice' || entityType === 'SalesReceipt';
    const entityLabel = isCustomer ? 'Customer' : 'Vendor';
    
    // Update modal title
    document.getElementById('modal-title').textContent = `➕ Create New ${entityLabel}`;
    document.getElementById('entity-type').value = isCustomer ? 'customer' : 'vendor';
    
    // Show/hide customer-only and vendor-only fields
    const customerOnlyFields = document.getElementById('customer-only-fields');
    const customerTaxFields = document.getElementById('customer-tax-fields');
    const vendorOnlyFields = document.getElementById('vendor-only-fields');
    const notesSection = document.getElementById('notes-section');
    if (customerOnlyFields) {
        customerOnlyFields.style.display = isCustomer ? 'grid' : 'none';
    }
    if (customerTaxFields) {
        customerTaxFields.style.display = isCustomer ? 'block' : 'none';
    }
    if (vendorOnlyFields) {
        vendorOnlyFields.style.display = isCustomer ? 'none' : 'block';
    }
    if (notesSection) {
        notesSection.style.display = isCustomer ? 'block' : 'none';
    }
    
    // Show missing entities list for error-recovery mode
    const missingContainer = document.getElementById('missing-entities-container');
    if (missingContainer) {
        missingContainer.style.display = 'block';
    }
    
    // Show entity selector for error-recovery mode
    const selectorEl = document.getElementById('entity-selector');
    if (selectorEl) {
        selectorEl.style.display = 'flex';
    }
    
    // Populate missing entities list
    const listEl = document.getElementById('missing-entities-list');
    listEl.innerHTML = missingEntities.map(name => `<li>${name}</li>`).join('');
    
    // Populate entity selector buttons
    renderEntitySelector();
    
    // Pre-fill the first entity
    if (missingEntities.length > 0) {
        selectEntityToCreate(0);
    }
    
    // Update button visibility
    updateModalButtons();
    
    // Show modal
    document.getElementById('create-entity-modal').classList.remove('hidden');
}

/**
 * Render entity selector buttons
 */
function renderEntitySelector() {
    const selectorEl = document.getElementById('entity-selector');
    selectorEl.innerHTML = AppState.missingEntities.map((entity, index) => {
        let className = 'entity-selector-btn';
        if (index === AppState.currentEntityIndex) className += ' active';
        if (entity.created) className += ' created';
        return `<button type="button" class="${className}" onclick="selectEntityToCreate(${index})">${entity.name}</button>`;
    }).join('');
}

/**
 * Select an entity to create
 */
function selectEntityToCreate(index) {
    AppState.currentEntityIndex = index;
    const entity = AppState.missingEntities[index];
    
    // Clear the form
    clearEntityForm();
    
    // Pre-fill the display name
    document.getElementById('entity-display-name').value = entity.name;
    document.getElementById('entity-original-name').value = entity.name;
    
    // Update selector buttons
    renderEntitySelector();
    
    // Update buttons
    updateModalButtons();
}

/**
 * Clear the entity form
 */
function clearEntityForm() {
    document.getElementById('entity-display-name').value = '';
    document.getElementById('entity-first-name').value = '';
    document.getElementById('entity-last-name').value = '';
    document.getElementById('entity-company-name').value = '';
    document.getElementById('entity-email').value = '';
    document.getElementById('entity-phone').value = '';
    document.getElementById('entity-mobile').value = '';
    document.getElementById('entity-website').value = '';
    document.getElementById('entity-address-line1').value = '';
    document.getElementById('entity-address-line2').value = '';
    document.getElementById('entity-city').value = '';
    document.getElementById('entity-state').value = '';
    document.getElementById('entity-postal-code').value = '';
    document.getElementById('entity-country').value = '';
    document.getElementById('entity-notes').value = '';
    document.getElementById('entity-trn').value = '';
    document.getElementById('entity-currency').value = 'USD';
}

/**
 * Update modal buttons based on state
 */
function updateModalButtons() {
    const saveAndResubmitBtn = document.getElementById('save-and-resubmit-btn');
    const saveEntityBtn = document.getElementById('save-entity-btn');
    
    if (AppState.modalMode === 'standalone') {
        // In standalone mode, only show Save button
        saveEntityBtn.textContent = '';
        saveEntityBtn.innerHTML = '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg> Save';
        saveEntityBtn.classList.remove('hidden');
        saveAndResubmitBtn.classList.add('hidden');
    } else {
        // In error-recovery mode
        const allCreated = AppState.missingEntities.every(e => e.created);
        
        if (allCreated) {
            saveAndResubmitBtn.textContent = '';
            saveAndResubmitBtn.innerHTML = '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg> Resubmit to QuickBooks';
            saveAndResubmitBtn.classList.remove('hidden');
            saveEntityBtn.classList.add('hidden');
        } else {
            saveAndResubmitBtn.textContent = '';
            saveAndResubmitBtn.innerHTML = '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg> Save & Resubmit';
            saveAndResubmitBtn.classList.remove('hidden');
            saveEntityBtn.classList.remove('hidden');
        }
    }
}

/**
 * Close the create entity modal
 */
function closeCreateEntityModal() {
    document.getElementById('create-entity-modal').classList.add('hidden');
    clearEntityForm();
    AppState.missingEntities = [];
    AppState.createdEntities = [];
    AppState.currentEntityIndex = 0;
}

/**
 * Save the current entity
 */
async function saveEntity() {
    const displayName = document.getElementById('entity-display-name').value.trim();
    if (!displayName) {
        showNotification('Display Name is required', 'warning');
        return;
    }
    
    const entityType = document.getElementById('entity-type').value;
    const isCustomer = entityType === 'customer';
    
    showLoading(`Creating ${isCustomer ? 'customer' : 'vendor'}...`);
    
    try {
        const payload = buildEntityPayload(isCustomer);
        
        const endpoint = isCustomer ? '/quickbooks/customer' : '/quickbooks/vendor';
        const result = await apiRequest(endpoint, {
            method: 'POST',
            body: JSON.stringify(payload),
        });
        
        if (result.success) {
            const createdEntity = isCustomer ? result.customer : result.vendor;
            
            showNotification(`${isCustomer ? 'Customer' : 'Vendor'} "${displayName}" created successfully!`, 'success');
            
            // Handle based on modal mode
            if (AppState.modalMode === 'standalone') {
                // In standalone mode, just close the modal
                hideLoading();
                closeCreateEntityModal();
                return;
            }
            
            // In error-recovery mode, track and continue
            AppState.missingEntities[AppState.currentEntityIndex].created = true;
            AppState.missingEntities[AppState.currentEntityIndex].qbId = createdEntity.id;
            AppState.createdEntities.push({
                name: displayName,
                originalName: document.getElementById('entity-original-name').value,
                id: createdEntity.id
            });
            
            // Update the selector buttons
            renderEntitySelector();
            
            // Move to next uncreated entity if exists
            const nextUncreated = AppState.missingEntities.findIndex((e, i) => i > AppState.currentEntityIndex && !e.created);
            if (nextUncreated >= 0) {
                selectEntityToCreate(nextUncreated);
            } else {
                // Check if all are created
                const firstUncreated = AppState.missingEntities.findIndex(e => !e.created);
                if (firstUncreated >= 0) {
                    selectEntityToCreate(firstUncreated);
                }
            }
            
            // Update buttons
            updateModalButtons();
        } else {
            throw new Error(result.message || 'Failed to create entity');
        }
    } catch (error) {
        showNotification(`Failed to create ${isCustomer ? 'customer' : 'vendor'}: ${error.message}`, 'error');
    } finally {
        hideLoading();
    }
}

/**
 * Save current entity and resubmit all documents
 */
async function saveEntityAndResubmit() {
    const currentEntity = AppState.missingEntities[AppState.currentEntityIndex];
    
    // If current entity is not created, save it first
    if (!currentEntity.created) {
        const displayName = document.getElementById('entity-display-name').value.trim();
        if (!displayName) {
            showNotification('Display Name is required', 'warning');
            return;
        }
        
        const entityType = document.getElementById('entity-type').value;
        const isCustomer = entityType === 'customer';
        
        showLoading(`Creating ${isCustomer ? 'customer' : 'vendor'}...`);
        
        try {
            const payload = buildEntityPayload(isCustomer);
            
            const endpoint = isCustomer ? '/quickbooks/customer' : '/quickbooks/vendor';
            const result = await apiRequest(endpoint, {
                method: 'POST',
                body: JSON.stringify(payload),
            });
            
            if (result.success) {
                const createdEntity = isCustomer ? result.customer : result.vendor;
                
                // Mark entity as created
                AppState.missingEntities[AppState.currentEntityIndex].created = true;
                AppState.missingEntities[AppState.currentEntityIndex].qbId = createdEntity.id;
                AppState.createdEntities.push({
                    name: displayName,
                    originalName: document.getElementById('entity-original-name').value,
                    id: createdEntity.id
                });
                
                showNotification(`${isCustomer ? 'Customer' : 'Vendor'} "${displayName}" created successfully!`, 'success');
                renderEntitySelector();
            } else {
                throw new Error(result.message || 'Failed to create entity');
            }
        } catch (error) {
            hideLoading();
            showNotification(`Failed to create ${isCustomer ? 'customer' : 'vendor'}: ${error.message}`, 'error');
            return;
        }
    }
    
    // Check if all missing entities have been created
    const uncreatedEntities = AppState.missingEntities.filter(e => !e.created);
    if (uncreatedEntities.length > 0) {
        hideLoading();
        showNotification(`Please create all missing entities before resubmitting. Remaining: ${uncreatedEntities.map(e => e.name).join(', ')}`, 'warning');
        // Move to first uncreated entity
        const firstUncreatedIndex = AppState.missingEntities.findIndex(e => !e.created);
        if (firstUncreatedIndex >= 0) {
            selectEntityToCreate(firstUncreatedIndex);
        }
        return;
    }
    
    // Close modal and resubmit
    closeCreateEntityModal();
    
    // Resubmit to QuickBooks
    await submitToQuickBooks();
}

/**
 * Build the entity payload from form data
 */
function buildEntityPayload(isCustomer) {
    const payload = {
        DisplayName: document.getElementById('entity-display-name').value.trim(),
    };
    
    // Basic info
    const firstName = document.getElementById('entity-first-name').value.trim();
    const lastName = document.getElementById('entity-last-name').value.trim();
    const companyName = document.getElementById('entity-company-name').value.trim();
    
    if (firstName) payload.GivenName = firstName;
    if (lastName) payload.FamilyName = lastName;
    if (companyName) payload.CompanyName = companyName;
    
    // Contact info
    const email = document.getElementById('entity-email').value.trim();
    const phone = document.getElementById('entity-phone').value.trim();
    
    if (email) payload.PrimaryEmailAddr = email;
    if (phone) payload.PrimaryPhone = phone;
    
    // Customer-only fields
    if (isCustomer) {
        const mobile = document.getElementById('entity-mobile').value.trim();
        const website = document.getElementById('entity-website').value.trim();
        const notes = document.getElementById('entity-notes').value.trim();
        const trn = document.getElementById('entity-trn').value.trim();
        
        if (mobile) payload.Mobile = mobile;
        if (website) payload.WebAddr = website;
        if (notes) payload.Notes = notes;
        if (trn) payload.ResaleNum = trn;
    } else {
        // Vendor-only fields
        const currency = document.getElementById('entity-currency').value.trim();
        // Only set CurrencyRef when the selected currency differs from the
        // company's home currency (determined dynamically from AppState).
        const homeCurrency = (AppState.companyInfo && AppState.companyInfo.home_currency)
            ? AppState.companyInfo.home_currency.toUpperCase()
            : '';
        if (currency && (!homeCurrency || currency.toUpperCase() !== homeCurrency)) {
            payload.CurrencyRef = currency;
        }
    }
    
    // Address fields
    const addrLine1 = document.getElementById('entity-address-line1').value.trim();
    const addrLine2 = document.getElementById('entity-address-line2').value.trim();
    const city = document.getElementById('entity-city').value.trim();
    const state = document.getElementById('entity-state').value.trim();
    const postalCode = document.getElementById('entity-postal-code').value.trim();
    const country = document.getElementById('entity-country').value.trim();
    
    if (addrLine1) payload.BillAddr_Line1 = addrLine1;
    if (addrLine2) payload.BillAddr_Line2 = addrLine2;
    if (city) payload.BillAddr_City = city;
    if (state) payload.BillAddr_CountrySubDivisionCode = state;
    if (postalCode) payload.BillAddr_PostalCode = postalCode;
    if (country) payload.BillAddr_Country = country;
    
    return payload;
}

// =============================================================================
// PAYMENT-TO-INVOICE MAPPING POPUP (Receive Payment Workflow)
// =============================================================================

/**
 * State for the payment-to-invoice mapping modal.
 * 
 * QuickBooks Workflow:
 * 1. Payments are created as "unapplied" (no invoice links) → Undeposited Funds
 * 2. User maps each payment to open invoices via this popup
 * 3. Payments are updated via QB API to link to selected invoices
 * 4. Invoice balances decrease accordingly
 */
/**
 * Get the default currency prefix for display when a specific currency code
 * is not available on a payment or invoice.  Falls back to the QB company's
 * home currency (e.g. "AED ") instead of the hardcoded "$" which is
 * incorrect for non-USD companies.
 */
function getDefaultCurrencyPrefix() {
    const hc = AppState.companyInfo && AppState.companyInfo.home_currency;
    return hc ? hc + ' ' : '';
}

const PaymentMappingState = {
    pendingPayments: [],       // Payments awaiting invoice mapping
    selectedPaymentIndex: -1,  // Currently selected payment index
    openInvoices: [],          // Open invoices for the selected payment's customer
    matchedPayments: new Set(),// Set of payment indices that have been matched
    appliedPayments: new Set(),// Set of payment indices already applied in QuickBooks
    suspenseCheckedPayments: new Set(), // Set of payment indices checked for suspense
    paymentToInvoices: {},     // Map of paymentIndex -> [checked invoice objects]
    closedInvoiceIds: new Set(), // Invoice IDs that are fully closed
};

function queuePendingPaymentsForWidget(pendingPayments) {
    if (!Array.isArray(pendingPayments) || pendingPayments.length === 0) {
        updatePendingPaymentWidget();
        return;
    }

    if (!Array.isArray(PaymentMappingState.pendingPayments)) {
        PaymentMappingState.pendingPayments = [];
    }

    for (const payment of pendingPayments) {
        const normalizedPayment = {
            payment_qb_id: payment.payment_qb_id,
            sync_token: payment.sync_token || '0',
            doc_number: payment.doc_number || 'N/A',
            reference_number: payment.reference_number || payment.doc_number || '',
            total_amount: parseFloat(payment.total_amount) || 0,
            txn_date: payment.txn_date || '',
            deposit_to_account: payment.deposit_to_account || '',
            customer_name: payment.customer_name || '',
            customer_id: payment.customer_id || '',
            unapplied_amount: parseFloat(payment.unapplied_amount) || 0,
            description: payment.description || '',
            // Customer currency + rate (used for QB update when matching invoices)
            currency: payment.currency || '',
            exchange_rate: payment.exchange_rate != null ? parseFloat(payment.exchange_rate) : null,
            // Bank currency + rate from the spreadsheet (for display / reference)
            bank_currency: payment.bank_currency || '',
            bank_exchange_rate: payment.bank_exchange_rate != null ? parseFloat(payment.bank_exchange_rate) : null,
            // Original bank-statement amount (before conversion to customer currency)
            bank_amount: payment.bank_amount != null ? parseFloat(payment.bank_amount) : null,
        };

        const existingIndex = PaymentMappingState.pendingPayments.findIndex(
            p => String(p.payment_qb_id) === String(normalizedPayment.payment_qb_id)
        );

        if (existingIndex >= 0) {
            PaymentMappingState.pendingPayments[existingIndex] = {
                ...PaymentMappingState.pendingPayments[existingIndex],
                ...normalizedPayment,
                index: existingIndex,
            };
        } else {
            const newIndex = PaymentMappingState.pendingPayments.length;
            PaymentMappingState.pendingPayments.push({
                index: newIndex,
                ...normalizedPayment,
            });
        }
    }

    // Normalize indices after merge
    PaymentMappingState.pendingPayments = PaymentMappingState.pendingPayments.map((p, idx) => ({
        ...p,
        index: idx,
    }));

    updatePendingPaymentWidget();
}

/**
 * Show the Payment-to-Invoice Mapping modal
 */
function showPaymentInvoiceModal(pendingPayments) {
    console.log('[PAYMENT MAPPING] Opening modal with', pendingPayments.length, 'pending payments');
    
    // Reset state
    PaymentMappingState.pendingPayments = pendingPayments.map((p, i) => ({
        index: i,
        payment_qb_id: p.payment_qb_id,
        sync_token: p.sync_token || '0',
        doc_number: p.doc_number || 'N/A',
        reference_number: p.reference_number || p.doc_number || '',
        total_amount: parseFloat(p.total_amount) || 0,
        txn_date: p.txn_date || '',
        deposit_to_account: p.deposit_to_account || '',
        customer_name: p.customer_name || '',
        customer_id: p.customer_id || '',
        unapplied_amount: parseFloat(p.unapplied_amount) || 0,
        description: p.description || '',
        currency: p.currency || '',
        exchange_rate: p.exchange_rate != null ? parseFloat(p.exchange_rate) : null,
        bank_currency: p.bank_currency || '',
        bank_exchange_rate: p.bank_exchange_rate != null ? parseFloat(p.bank_exchange_rate) : null,
        bank_amount: p.bank_amount != null ? parseFloat(p.bank_amount) : null,
    }));
    PaymentMappingState.selectedPaymentIndex = -1;
    PaymentMappingState.openInvoices = [];
    PaymentMappingState.matchedPayments = new Set();
    PaymentMappingState.appliedPayments = new Set();
    PaymentMappingState.suspenseCheckedPayments = new Set();
    PaymentMappingState.paymentToInvoices = {};
    PaymentMappingState.closedInvoiceIds = new Set();
    
    // Render payments list
    renderPaymentList();
    
    // Clear invoice list
    const invoiceList = document.getElementById('invoice-list');
    invoiceList.innerHTML = '<p class="empty-state-text">Select a payment on the left to view open invoices.</p>';
    
    // Update counts
    document.getElementById('receipt-count-badge').textContent = pendingPayments.length;
    document.getElementById('invoice-count-badge').textContent = '0';
    
    // Hide invoice selection info
    document.getElementById('invoice-selection-info').classList.add('hidden');
    
    // Disable apply button initially
    document.getElementById('create-deposit-btn').disabled = true;
    
    // Initialize suspense button state
    updateSuspenseButtonState();
    
    // Show modal
    document.getElementById('receipt-invoice-modal').classList.remove('hidden');
    updatePendingPaymentWidget();
    
    showNotification(
        `${pendingPayments.length} payment(s) created. Map them to invoices to apply the payment and reduce invoice balances.`,
        'info'
    );
}

/**
 * Close the Payment-to-Invoice Mapping modal
 */
function closeReceiptInvoiceModal() {
    document.getElementById('receipt-invoice-modal').classList.add('hidden');
    updatePendingPaymentWidget();
    console.log('[PAYMENT MAPPING] Modal closed');
}

function getPendingPaymentCount() {
    return Math.max(0, (PaymentMappingState.pendingPayments?.length || 0) - (PaymentMappingState.appliedPayments?.size || 0));
}

function updatePendingPaymentWidget() {
    const widget = document.getElementById('pending-payment-widget');
    const countNode = document.getElementById('pending-payment-widget-count');
    const modal = document.getElementById('receipt-invoice-modal');
    if (!widget || !countNode || !modal) return;

    const pendingCount = getPendingPaymentCount();
    const modalOpen = !modal.classList.contains('hidden');

    if (pendingCount > 0 && !modalOpen) {
        countNode.textContent = pendingCount;
        widget.classList.remove('hidden');
    } else {
        widget.classList.add('hidden');
    }
}

function openPendingPaymentMapping() {
    const modal = document.getElementById('receipt-invoice-modal');
    if (!modal) return;

    const pendingCount = getPendingPaymentCount();
    if (pendingCount <= 0) {
        updatePendingPaymentWidget();
        return;
    }

    modal.classList.remove('hidden');
    renderPaymentList();
    if (PaymentMappingState.selectedPaymentIndex >= 0) {
        renderInvoiceList(PaymentMappingState.selectedPaymentIndex);
    }
    updatePendingPaymentWidget();
}

/**
 * Render the list of payments in the left panel
 */
function renderPaymentList() {
    const paymentList = document.getElementById('receipt-list');
    const payments = PaymentMappingState.pendingPayments;
    
    if (payments.length === 0) {
        paymentList.innerHTML = '<p class="empty-state-text">All payments have been applied to invoices!</p>';
        return;
    }
    
    paymentList.innerHTML = payments.map((p, idx) => {
        const isApplied = PaymentMappingState.appliedPayments.has(idx);
        const isMatched = PaymentMappingState.matchedPayments.has(idx);
        const isSuspenseChecked = PaymentMappingState.suspenseCheckedPayments.has(idx);
        const isSelected = idx === PaymentMappingState.selectedPaymentIndex;
        let classes = 'receipt-card';
        if (isApplied) classes += ' applied';
        else if (isSuspenseChecked) classes += ' suspense-checked';
        else if (isMatched) classes += ' matched';
        else if (isSelected) classes += ' selected';
        const clickHandler = isApplied ? '' : `onclick="selectPayment(${idx})"`;
        
        // Checkbox for suspense selection (hidden for applied/matched payments)
        const showCheckbox = !isApplied && !isMatched;
        const checkboxHtml = showCheckbox
            ? `<input type="checkbox" class="suspense-checkbox" 
                      data-payment-index="${idx}"
                      ${isSuspenseChecked ? 'checked' : ''}
                      onclick="event.stopPropagation(); onSuspenseCheckChange(this, ${idx})"
                      title="Select for suspense" />`
            : '';
        
        // Currency display: show bank currency when it differs from customer currency
        const custCurr = p.currency || '';
        const bankCurr = p.bank_currency || '';
        const currDisplay = custCurr ? custCurr + ' ' : getDefaultCurrencyPrefix();
        // Show original bank amount when currencies were converted
        const bankAmtLabel = (bankCurr && bankCurr !== custCurr && p.bank_amount != null)
            ? `<span style="font-size:0.7rem;color:#8e44ad;"> (Bank: ${bankCurr} ${p.bank_amount.toFixed(2)})</span>`
            : '';

        return `
            <div class="${classes}" 
                 data-receipt-index="${idx}"
                 ${clickHandler}>
                <div class="receipt-card-header">
                    ${checkboxHtml}
                    <span class="receipt-doc-number">Payment #${p.doc_number}</span>
                    <span class="receipt-amount">${currDisplay}${p.total_amount.toFixed(2)}${bankAmtLabel}</span>
                </div>
                <div class="receipt-card-details">
                    <span class="receipt-customer">${p.customer_name || 'Unknown'}</span>
                    <span class="receipt-date">${p.txn_date || '—'}</span>
                </div>
                <div class="receipt-card-details">
                    <span style="font-size:0.75rem;color:#999;">QB ID: ${p.payment_qb_id}</span>
                    <span style="font-size:0.75rem;color:#999;">Unapplied: ${currDisplay}${p.unapplied_amount.toFixed(2)}${p.exchange_rate ? ' | Rate: ' + p.exchange_rate : ''}</span>
                </div>
            </div>
        `;
    }).join('');
    
    // Update payment count (exclude already-applied)
    const remainingCount = payments.length - PaymentMappingState.appliedPayments.size;
    document.getElementById('receipt-count-badge').textContent = remainingCount;
    updatePendingPaymentWidget();
}

/**
 * Select a payment to view its customer's open invoices
 */
async function selectPayment(index) {
    const payment = PaymentMappingState.pendingPayments[index];
    if (PaymentMappingState.appliedPayments.has(index)) {
        console.log('[PAYMENT MAPPING] Payment already applied in QuickBooks, ignoring click');
        return;
    }
    if (!payment) {
        console.log('[PAYMENT MAPPING] Invalid payment selection, ignoring click');
        return;
    }
    
    console.log(`[PAYMENT MAPPING] Selected payment #${payment.doc_number} (index ${index})`);
    
    PaymentMappingState.selectedPaymentIndex = index;
    
    // Update visual selection
    renderPaymentList();
    
    // Update invoice selection info bar
    const customerEl = document.getElementById('selected-receipt-customer');
    const amountEl = document.getElementById('selected-receipt-amount');
    if (customerEl) customerEl.textContent = payment.customer_name || 'Unknown';
    const infoPrefix = payment.currency ? payment.currency + ' ' : getDefaultCurrencyPrefix();
    const bankNote = (payment.bank_currency && payment.bank_currency !== payment.currency && payment.bank_amount != null)
        ? ` | Bank: ${payment.bank_currency} ${payment.bank_amount.toFixed(2)}`
        : '';
    if (amountEl) amountEl.textContent = `${infoPrefix}${payment.total_amount.toFixed(2)}${payment.exchange_rate ? ' (Rate: ' + payment.exchange_rate + ')' : ''}${bankNote}`;
    document.getElementById('invoice-selection-info').classList.remove('hidden');
    const summaryEl = document.getElementById('payment-allocation-summary');
    if (summaryEl) {
        summaryEl.textContent = '';
        summaryEl.classList.add('hidden');
    }
    
    // Fetch open invoices for this customer
    if (!payment.customer_id) {
        const invoiceList = document.getElementById('invoice-list');
        invoiceList.innerHTML = '<p class="empty-state-text">No customer ID available for this payment.</p>';
        document.getElementById('invoice-count-badge').textContent = '0';
        return;
    }
    
    const invoiceList = document.getElementById('invoice-list');
    invoiceList.innerHTML = '<p class="empty-state-text">Loading open invoices...</p>';
    
    try {
        const response = await apiRequest(`/quickbooks/customer/${payment.customer_id}/open-invoices`, {
            method: 'GET',
        });
        
        console.log(`[PAYMENT MAPPING] Fetched ${response.count} open invoices for customer ${payment.customer_id}`);
        
        // Filter out already-closed invoices
        PaymentMappingState.openInvoices = (response.open_invoices || []).filter(
            inv => !PaymentMappingState.closedInvoiceIds.has(inv.id)
        );
        
        renderInvoiceList(index);
        
    } catch (error) {
        console.error('[PAYMENT MAPPING] Failed to fetch open invoices:', error);
        invoiceList.innerHTML = `<p class="empty-state-text" style="color:#c0392b;">Failed to load invoices: ${error.message}</p>`;
        document.getElementById('invoice-count-badge').textContent = '0';
    }
}

/**
 * Render the list of open invoices in the right panel
 */
function renderInvoiceList(paymentIndex) {
    const invoiceList = document.getElementById('invoice-list');
    const invoices = PaymentMappingState.openInvoices;
    const summaryEl = document.getElementById('payment-allocation-summary');
    
    if (invoices.length === 0) {
        invoiceList.innerHTML = '<p class="empty-state-text">No open invoices found for this customer.</p>';
        document.getElementById('invoice-count-badge').textContent = '0';
        if (summaryEl) {
            summaryEl.textContent = '';
            summaryEl.classList.add('hidden');
        }
        return;
    }
    
    // Get previously checked invoices for this payment
    const previouslyChecked = PaymentMappingState.paymentToInvoices[paymentIndex] || [];
    const checkedInvoiceIds = new Set(previouslyChecked.map(inv => inv.id));
    
    // Calculate how much of the payment is available to apply
    const payment = PaymentMappingState.pendingPayments[paymentIndex];
    const paymentTotal = payment ? payment.total_amount : 0;
    
    // Calculate running allocation for checked invoices (in order)
    const checkedInvoices = previouslyChecked;
    let allocated = 0;
    const allocationMap = {}; // invoiceId -> allocated amount
    for (const inv of checkedInvoices) {
        const allocate = Math.min(inv.balance, paymentTotal - allocated);
        allocationMap[inv.id] = Math.max(0, parseFloat(allocate.toFixed(2)));
        allocated += allocationMap[inv.id];
    }
    
    invoiceList.innerHTML = invoices.map(inv => {
        const isChecked = checkedInvoiceIds.has(inv.id);
        const isClosed = PaymentMappingState.closedInvoiceIds.has(inv.id);
        let rowClass = 'invoice-row';
        if (isChecked) rowClass += ' checked';
        if (isClosed) rowClass += ' closed-invoice';
        
        // Show applied amount vs balance for checked invoices
        const appliedAmt = allocationMap[inv.id];
        const isPartial = isChecked && appliedAmt !== undefined && appliedAmt < inv.balance;
        const invCurrency = inv.currency || '';
        const currPrefix = invCurrency ? invCurrency + ' ' : getDefaultCurrencyPrefix();
        const appliedLabel = isChecked && appliedAmt !== undefined
            ? (isPartial
                ? `<span class="invoice-applied partial">Applying: ${currPrefix}${appliedAmt.toFixed(2)} of ${currPrefix}${inv.balance.toFixed(2)}</span>`
                : `<span class="invoice-applied full">Applying: ${currPrefix}${appliedAmt.toFixed(2)}</span>`)
            : '';
        
        return `
            <div class="${rowClass}" data-invoice-id="${inv.id}">
                <input type="checkbox" class="invoice-checkbox"
                       data-invoice-id="${inv.id}"
                       ${isChecked ? 'checked' : ''}
                       ${isClosed ? 'disabled' : ''}
                       onchange="onInvoiceCheckChange(this, ${paymentIndex})" />
                <div class="invoice-details">
                    <div>
                        <span class="invoice-doc-number">Invoice #${inv.doc_number}</span>
                        <span class="invoice-meta"> | ${inv.txn_date || '—'}</span>
                        ${inv.due_date ? `<span class="invoice-meta"> | Due: ${inv.due_date}</span>` : ''}
                        ${invCurrency ? `<span class="invoice-meta"> | ${invCurrency}</span>` : ''}
                    </div>
                    <div class="invoice-amounts">
                        <span class="invoice-balance">Balance: ${currPrefix}${inv.balance.toFixed(2)}</span>
                        ${appliedLabel}
                    </div>
                </div>
            </div>
        `;
    }).join('');
    
    // Show allocation summary below the info bar
    const infoBar = document.getElementById('invoice-selection-info');
    let summaryElNode = summaryEl;
    if (!summaryElNode && infoBar) {
        summaryElNode = document.createElement('div');
        summaryElNode.id = 'payment-allocation-summary';
        summaryElNode.className = 'hidden';
        infoBar.appendChild(summaryElNode);
    }

    if (checkedInvoices.length > 0 && summaryElNode) {
        const paymentCurr = payment ? (payment.currency || '') : '';
        const cp = paymentCurr ? paymentCurr + ' ' : getDefaultCurrencyPrefix();
        const totalSelected = checkedInvoices.reduce((s, inv) => s + inv.balance, 0);
        const totalApplied = Object.values(allocationMap).reduce((s, a) => s + a, 0);
        const remaining = paymentTotal - totalApplied;
        let summaryHtml = `<span>Selected: ${cp}${totalSelected.toFixed(2)}</span>`;
        summaryHtml += ` | <span>Applying: ${cp}${totalApplied.toFixed(2)}</span>`;
        if (remaining > 0.005) {
            summaryHtml += ` | <span style="color:#2980b9">Unapplied credit: ${cp}${remaining.toFixed(2)}</span>`;
        }
        if (totalSelected > paymentTotal + 0.005) {
            summaryHtml += ` | <span style="color:#e67e22">Invoice total exceeds payment — partial payment will be applied</span>`;
        }
        if (paymentCurr && payment.exchange_rate) {
            summaryHtml += ` | <span style="color:#8e44ad">Rate: ${payment.exchange_rate}</span>`;
            if (payment.bank_currency && payment.bank_currency !== paymentCurr && payment.bank_amount != null) {
                summaryHtml += ` <span style="color:#8e44ad">(Bank: ${payment.bank_currency} ${payment.bank_amount.toFixed(2)})</span>`;
            }
        }
        summaryElNode.innerHTML = `<br/>${summaryHtml}`;
        summaryElNode.classList.remove('hidden');
    } else if (summaryElNode) {
        summaryElNode.textContent = '';
        summaryElNode.classList.add('hidden');
    }
    
    document.getElementById('invoice-count-badge').textContent = invoices.length;
}

/**
 * Handle invoice checkbox change
 */
function onInvoiceCheckChange(checkbox, paymentIndex) {
    const invoiceId = checkbox.dataset.invoiceId;
    const invoice = PaymentMappingState.openInvoices.find(inv => inv.id === invoiceId);
    
    if (!invoice) return;
    
    if (!PaymentMappingState.paymentToInvoices[paymentIndex]) {
        PaymentMappingState.paymentToInvoices[paymentIndex] = [];
    }
    
    if (checkbox.checked) {
        // Add invoice to mapping
        const alreadyAdded = PaymentMappingState.paymentToInvoices[paymentIndex].find(inv => inv.id === invoiceId);
        if (!alreadyAdded) {
            PaymentMappingState.paymentToInvoices[paymentIndex].push({...invoice});
            console.log(`[PAYMENT MAPPING] Mapped invoice #${invoice.doc_number} to payment index ${paymentIndex}`);
        }
        checkbox.closest('.invoice-row').classList.add('checked');
    } else {
        // Remove invoice from mapping
        PaymentMappingState.paymentToInvoices[paymentIndex] = 
            PaymentMappingState.paymentToInvoices[paymentIndex].filter(inv => inv.id !== invoiceId);
        console.log(`[PAYMENT MAPPING] Unmapped invoice #${invoice.doc_number} from payment index ${paymentIndex}`);
        checkbox.closest('.invoice-row').classList.remove('checked');
    }
    
    // Mark payment as matched if it has at least one invoice mapped
    if (PaymentMappingState.paymentToInvoices[paymentIndex].length > 0) {
        PaymentMappingState.matchedPayments.add(paymentIndex);
    } else {
        PaymentMappingState.matchedPayments.delete(paymentIndex);
    }
    
    // Re-render invoice list to update allocation display
    renderInvoiceList(paymentIndex);
    
    // Update payment list to show matched state
    renderPaymentList();
    
    // Update apply button state
    updateApplyButtonState();
}

/**
 * Update the Apply to Invoices button enabled/disabled state
 */
function updateApplyButtonState() {
    const btn = document.getElementById('create-deposit-btn');
    const hasMatches = PaymentMappingState.matchedPayments.size > 0;
    btn.disabled = !hasMatches;
    
    if (hasMatches) {
        btn.textContent = '';
        btn.innerHTML = `
            <svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <polyline points="20 6 9 17 4 12"/>
            </svg>
            Apply to Invoices (${PaymentMappingState.matchedPayments.size} payment(s))
        `;
    }
}

/**
 * Handle suspense checkbox change on a payment card
 */
function onSuspenseCheckChange(checkbox, paymentIndex) {
    const idx = paymentIndex;
    if (checkbox.checked) {
        PaymentMappingState.suspenseCheckedPayments.add(idx);
        // If this payment was matched to invoices, unmap it
        if (PaymentMappingState.matchedPayments.has(idx)) {
            PaymentMappingState.matchedPayments.delete(idx);
            delete PaymentMappingState.paymentToInvoices[idx];
        }
        console.log(`[SUSPENSE] Payment index ${idx} checked for suspense`);
    } else {
        PaymentMappingState.suspenseCheckedPayments.delete(idx);
        console.log(`[SUSPENSE] Payment index ${idx} unchecked from suspense`);
    }
    renderPaymentList();
    updateApplyButtonState();
    updateSuspenseButtonState();
}

/**
 * Update the Send to Suspense button enabled/disabled state
 */
function updateSuspenseButtonState() {
    const btn = document.getElementById('send-to-suspense-btn');
    if (!btn) return;
    const count = PaymentMappingState.suspenseCheckedPayments.size;
    btn.disabled = count === 0;
    btn.innerHTML = `
        <svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 9v2m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
        </svg>
        Send to Suspense${count > 0 ? ` (${count})` : ''}
    `;
}

/**
 * Send selected payments to the Suspense Account
 */
async function sendPaymentsToSuspense() {
    const checkedIndices = Array.from(PaymentMappingState.suspenseCheckedPayments);

    if (checkedIndices.length === 0) {
        showNotification('Please select at least one payment to send to suspense.', 'warning');
        return;
    }

    // Build payload
    const payments = checkedIndices.map(idx => {
        const p = PaymentMappingState.pendingPayments[idx];
        return {
            payment_qb_id: p.payment_qb_id,
            sync_token: p.sync_token,
            doc_number: p.doc_number,
            reference_number: p.reference_number || p.doc_number || '',
            total_amount: p.total_amount,
            txn_date: p.txn_date,
            deposit_to_account: p.deposit_to_account || '',
            customer_name: p.customer_name,
            customer_id: p.customer_id,
            currency: p.currency || '',
            exchange_rate: p.exchange_rate,
        };
    });

    console.log('[SUSPENSE] Sending to suspense:', JSON.stringify(payments, null, 2));
    showLoading('Sending payments to Suspense Account...');

    try {
        const response = await apiRequest('/quickbooks/send-payments-to-suspense', {
            method: 'POST',
            body: JSON.stringify({ payments }),
        });

        console.log('[SUSPENSE] Response:', JSON.stringify(response, null, 2));

        const results = response.results || {};
        renderSuspenseResults(results);

        // Determine which payments succeeded
        const successfulPaymentIds = new Set(
            (results.details || []).filter(d => d.status === 'success').map(d => String(d.payment_qb_id))
        );

        // Mark successful suspense payments as applied
        for (const idx of checkedIndices) {
            const p = PaymentMappingState.pendingPayments[idx];
            if (p && successfulPaymentIds.has(String(p.payment_qb_id))) {
                PaymentMappingState.appliedPayments.add(idx);
                PaymentMappingState.suspenseCheckedPayments.delete(idx);
            }
        }

        if (results.successful > 0) {
            showNotification(
                `${results.successful} payment(s) processed successfully.`,
                'success'
            );
        }
        if (results.failed > 0) {
            // Check if any are customer-found errors (user should map to invoices)
            const customerErrors = (results.errors || []).filter(e => e.error_type === 'customer_found');
            const otherErrors = (results.errors || []).filter(e => e.error_type !== 'customer_found');
            if (customerErrors.length > 0) {
                showNotification(
                    `${customerErrors.length} payment(s) have valid customers — please map them to invoices instead.`,
                    'warning'
                );
            }
            if (otherErrors.length > 0) {
                showNotification(
                    `${otherErrors.length} payment(s) failed — account name not found in QuickBooks.`,
                    'error'
                );
            }
        }

        renderPaymentList();
        updateApplyButtonState();
        updateSuspenseButtonState();
        updatePendingPaymentWidget();

        // Auto-close if all payments are handled
        if (PaymentMappingState.appliedPayments.size === PaymentMappingState.pendingPayments.length) {
            showNotification('All payments have been processed!', 'success');
            setTimeout(() => closeReceiptInvoiceModal(), 2000);
        }

    } catch (error) {
        console.error('[SUSPENSE] Failed:', error);
        showNotification(`Failed to send payments to suspense: ${error.message}`, 'error');
    } finally {
        hideLoading();
        updatePendingPaymentWidget();
    }
}

/**
 * Render suspense results in the submission results panel
 */
function renderSuspenseResults(results) {
    const resultsSection = document.getElementById('results-section');
    const container = document.getElementById('results-content');
    if (!resultsSection || !container) return;

    const details = results.details || [];
    const errors = results.errors || [];
    const total = results.total || (details.length + errors.length);
    const successful = results.successful || details.length;
    const failed = results.failed || errors.length;

    const successRows = details.filter(d => d.status === 'success').map(d => {
        const isCoa = d.is_coa_match === true;
        const accountLabel = isCoa
            ? `CoA Account: ${d.target_account || 'N/A'} (${d.target_account_type || ''})`
            : `Suspense: ${d.target_account || d.suspense_account || 'N/A'}`;
        const tagClass = isCoa ? 'coa-tag' : 'suspense-tag';
        const tagText = isCoa ? 'CoA Match' : 'Suspense';
        return `
            <div class="notification success">
                <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg></span>
                <span class="notification-message">
                    <strong>Payment #${d.doc_number || d.payment_qb_id}</strong>: 
                    <span class="${tagClass}">${tagText}</span>
                    Deposited to ${accountLabel} — Deposit ID: ${d.deposit_qb_id || 'N/A'}, ${d.customer_name || 'Unknown'}, $${(d.total_amount || 0).toFixed(2)}
                </span>
            </div>
        `;
    });

    const errorRows = errors.map(err => {
        const isCustomerErr = err.error_type === 'customer_found';
        const isNotFoundErr = err.error_type === 'not_found';
        const errTagClass = isCustomerErr ? 'customer-error-tag' : (isNotFoundErr ? 'not-found-tag' : '');
        const errTagText = isCustomerErr ? 'Valid Customer' : (isNotFoundErr ? 'Not Found' : 'Error');
        return `
            <div class="notification ${isCustomerErr ? 'warning' : 'error'}">
                <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg></span>
                <span class="notification-message">
                    <strong>Payment #${err.doc_number || err.payment_qb_id || 'N/A'}</strong>:
                    ${errTagClass ? `<span class="${errTagClass}">${errTagText}</span>` : ''}
                    ${err.error || 'Unknown error'}
                </span>
            </div>
        `;
    });

    const blockMarkup = `
        <div class="results-summary">
            <div class="result-stat">
                <div class="value">${total}</div>
                <div class="label">Total</div>
            </div>
            <div class="result-stat success">
                <div class="value">${successful}</div>
                <div class="label">Processed</div>
            </div>
            <div class="result-stat failed">
                <div class="value">${failed}</div>
                <div class="label">Failed</div>
            </div>
        </div>
        <div class="results-details">
            <h4>Account Validation Results</h4>
            ${successRows.join('')}
            ${errorRows.join('')}
        </div>
    `;

    let suspenseBlock = document.getElementById('suspense-results-block');
    if (!suspenseBlock) {
        suspenseBlock = document.createElement('div');
        suspenseBlock.id = 'suspense-results-block';
        suspenseBlock.className = 'suspense-results-block';
        container.appendChild(suspenseBlock);
    }
    suspenseBlock.innerHTML = blockMarkup;

    resultsSection.classList.remove('hidden');
    resultsSection.classList.remove('collapsed');
    setTimeout(() => resultsSection.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
}

/**
 * Apply matched payments to invoices - update Payments in QuickBooks
 */
async function applyPaymentsToInvoices() {
    const matchedIndices = Array.from(PaymentMappingState.matchedPayments);
    
    if (matchedIndices.length === 0) {
        showNotification('Please match at least one payment to invoices first.', 'warning');
        return;
    }
    
    console.log(`[PAYMENT MAPPING] Applying ${matchedIndices.length} payment(s) to invoices`);
    
    // Build apply-payments request payload with amount capping
    const payments = matchedIndices.map(idx => {
        const payment = PaymentMappingState.pendingPayments[idx];
        const matchedInvoices = PaymentMappingState.paymentToInvoices[idx] || [];
        
        // Cap each invoice amount to the remaining payment amount
        let remainingPayment = payment.total_amount;
        const cappedInvoices = matchedInvoices.map(inv => {
            const applyAmount = Math.min(inv.balance, remainingPayment);
            remainingPayment = Math.max(0, remainingPayment - applyAmount);
            return {
                invoice_id: inv.id,
                doc_number: inv.doc_number,
                amount: parseFloat(applyAmount.toFixed(2)),
                balance: inv.balance,
            };
        }).filter(inv => inv.amount > 0); // Skip invoices with zero allocation
        
        console.log(`[PAYMENT MAPPING] Payment $${payment.total_amount}: applying to ${cappedInvoices.length} invoice(s), unapplied: $${remainingPayment.toFixed(2)}`);
        
        return {
            payment_qb_id: payment.payment_qb_id,
            sync_token: payment.sync_token,
            payment_amount: payment.total_amount,
            deposit_to_account: payment.deposit_to_account || '',
            customer_id: payment.customer_id,
            customer_name: payment.customer_name,
            description: payment.description || '',
            currency: payment.currency || '',
            exchange_rate: payment.exchange_rate,
            reference_number: payment.reference_number || payment.doc_number || '',
            matched_invoices: cappedInvoices
        };
    });
    
    console.log('[PAYMENT MAPPING] Apply payload:', JSON.stringify(payments, null, 2));
    
    showLoading('Applying payments to invoices in QuickBooks...');
    
    try {
        const response = await apiRequest('/quickbooks/apply-payments-to-invoices', {
            method: 'POST',
            body: JSON.stringify({ payments: payments }),
        });
        
        console.log('[PAYMENT MAPPING] Apply response:', JSON.stringify(response, null, 2));
        
        if (response.success || (response.results && response.results.successful > 0)) {
            const results = response.results || {};
            renderPaymentMatchResults(results);
            const successfulPaymentIds = new Set(
                (results.payment_details || []).map(p => String(p.payment_qb_id))
            );
            if (successfulPaymentIds.size === 0) {
                matchedIndices.forEach(idx => {
                    const payment = PaymentMappingState.pendingPayments[idx];
                    if (payment && payment.payment_qb_id) {
                        successfulPaymentIds.add(String(payment.payment_qb_id));
                    }
                });
            }
            
            // Mark affected invoices as closed or partially paid
            for (const idx of matchedIndices) {
                const payment = PaymentMappingState.pendingPayments[idx];
                if (!payment || !successfulPaymentIds.has(String(payment.payment_qb_id))) {
                    continue;
                }
                const matchedInvoices = PaymentMappingState.paymentToInvoices[idx] || [];
                
                // Recalculate capped amounts to determine which invoices are fully paid
                let remaining = payment.total_amount;
                for (const inv of matchedInvoices) {
                    const applied = Math.min(inv.balance, remaining);
                    remaining = Math.max(0, remaining - applied);
                    if (applied >= inv.balance - 0.005) {
                        // Full balance covered — mark as closed
                        PaymentMappingState.closedInvoiceIds.add(inv.id);
                        console.log(`[PAYMENT MAPPING] Invoice #${inv.doc_number} fully paid — marked as closed`);
                    } else {
                        // Partial payment — invoice stays open with reduced balance
                        console.log(`[PAYMENT MAPPING] Invoice #${inv.doc_number} partially paid ($${applied.toFixed(2)} of $${inv.balance.toFixed(2)})`);
                    }
                }
            }

            // Mark successful payments as applied (disabled) and remove from pending matches
            for (const idx of matchedIndices) {
                const payment = PaymentMappingState.pendingPayments[idx];
                if (payment && successfulPaymentIds.has(String(payment.payment_qb_id))) {
                    PaymentMappingState.appliedPayments.add(idx);
                    PaymentMappingState.matchedPayments.delete(idx);
                }
            }
            
            showNotification(
                `Successfully applied ${results.successful || matchedIndices.length} payment(s) to invoices! Invoice balances updated.`,
                'success'
            );
            
            // Re-render payment list (matched ones are disabled)
            renderPaymentList();
            
            // If selected payment was applied, clear the invoice panel
            if (PaymentMappingState.appliedPayments.has(PaymentMappingState.selectedPaymentIndex)) {
                PaymentMappingState.selectedPaymentIndex = -1;
                document.getElementById('invoice-list').innerHTML = 
                    '<p class="empty-state-text">Select a payment on the left to view open invoices.</p>';
                document.getElementById('invoice-selection-info').classList.add('hidden');
            } else if (PaymentMappingState.selectedPaymentIndex >= 0) {
                // Re-render invoice list to remove closed invoices
                PaymentMappingState.openInvoices = PaymentMappingState.openInvoices.filter(
                    inv => !PaymentMappingState.closedInvoiceIds.has(inv.id)
                );
                renderInvoiceList(PaymentMappingState.selectedPaymentIndex);
            }
            
            // Reset apply button
            updateApplyButtonState();
            updatePendingPaymentWidget();
            
            // If all payments are matched, show completion message
            if (PaymentMappingState.appliedPayments.size === PaymentMappingState.pendingPayments.length) {
                showNotification('All payments have been applied to invoices!', 'success');
                setTimeout(() => {
                    closeReceiptInvoiceModal();
                }, 2000);
            }
            
        } else {
            const errors = (response.results && response.results.errors) || [];
            if (response.results) {
                renderPaymentMatchResults(response.results);
            }
            const errorMsg = errors.map(e => e.error || 'Unknown error').join('; ');
            showNotification(`Failed to apply payments: ${errorMsg || 'Unknown error'}`, 'error');
            
            // Unmark failed payments so user can retry
            for (const idx of matchedIndices) {
                PaymentMappingState.matchedPayments.delete(idx);
            }
            renderPaymentList();
            updateApplyButtonState();
            updatePendingPaymentWidget();
        }
        
    } catch (error) {
        console.error('[PAYMENT MAPPING] Apply payments failed:', error);
        showNotification(`Failed to apply payments: ${error.message}`, 'error');
    } finally {
        hideLoading();
        updatePendingPaymentWidget();
    }
}

/**
 * Render payment matching results in the existing submission results panel
 */
function renderPaymentMatchResults(results) {
    const resultsSection = document.getElementById('results-section');
    const container = document.getElementById('results-content');
    if (!resultsSection || !container) return;

    const paymentDetails = results.payment_details || [];
    const errors = results.errors || [];
    const total = results.total || (paymentDetails.length + errors.length);
    const successful = results.successful || paymentDetails.length;
    const failed = results.failed || errors.length;

    const successRows = paymentDetails.map(detail => {
        const invoiceNumbers = (detail.matched_invoice_numbers && detail.matched_invoice_numbers.length > 0)
            ? detail.matched_invoice_numbers.join(', ')
            : (detail.matched_invoices || []).map(inv => inv.doc_number).filter(Boolean).join(', ');
        const matchedText = invoiceNumbers ? `Matched Invoice(s): ${invoiceNumbers}` : 'Matched Invoice(s): N/A';
        const memoText = detail.memo_message ? ` | Memo: ${detail.memo_message}` : '';

        return `
            <div class="notification success">
                <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg></span>
                <span class="notification-message">
                    <strong>Payment ${detail.payment_qb_id}</strong>: Applied ${(detail.total_applied || 0).toFixed(2)}; ${matchedText}${memoText}
                </span>
            </div>
        `;
    });

    const errorRows = errors.map(err => `
        <div class="notification error">
            <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg></span>
            <span class="notification-message">
                <strong>Payment ${err.payment_qb_id || 'N/A'}</strong>: ${err.error || 'Unknown error'}
            </span>
        </div>
    `);

    const blockMarkup = `
        <div class="results-summary">
            <div class="result-stat">
                <div class="value">${total}</div>
                <div class="label">Total Payments</div>
            </div>
            <div class="result-stat success">
                <div class="value">${successful}</div>
                <div class="label">Matched</div>
            </div>
            <div class="result-stat failed">
                <div class="value">${failed}</div>
                <div class="label">Failed</div>
            </div>
        </div>
        <div class="results-details">
            <h4>Payment Match Details</h4>
            ${successRows.join('')}
            ${errorRows.join('')}
        </div>
    `;

    let paymentMatchBlock = document.getElementById('payment-match-results-block');
    if (!paymentMatchBlock) {
        paymentMatchBlock = document.createElement('div');
        paymentMatchBlock.id = 'payment-match-results-block';
        paymentMatchBlock.className = 'payment-match-results-block';
        container.appendChild(paymentMatchBlock);
    }
    paymentMatchBlock.innerHTML = blockMarkup;

    resultsSection.classList.remove('hidden');
    resultsSection.classList.remove('collapsed');
    setTimeout(() => resultsSection.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
}

function renderResults(result, entityType = 'Invoice') {
    const container = document.getElementById('results-content');
    
    container.innerHTML = `
        <div class="results-summary">
            <div class="result-stat">
                <div class="value">${result.total_items}</div>
                <div class="label">Total ${entityType}s</div>
            </div>
            <div class="result-stat success">
                <div class="value">${result.successful_items}</div>
                <div class="label">Successful</div>
            </div>
            <div class="result-stat failed">
                <div class="value">${result.failed_items}</div>
                <div class="label">Failed</div>
            </div>
        </div>
        <div class="results-details">
            <h4>Details</h4>
            ${result.details.map(detail => `
                <div class="notification ${detail.status === 'success' ? 'success' : 'error'}">
                    <span class="notification-icon">${detail.status === 'success' ? '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>' : '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>'}</span>
                    <span class="notification-message">
                        <strong>${detail.document_name}</strong>: ${detail.message}
                        ${detail.quickbooks_id ? `(QB ID: ${detail.quickbooks_id})` : ''}
                    </span>
                </div>
            `).join('')}
        </div>
    `;
}

/**
 * Toggle results panel visibility
 */
function toggleResultsPanel() {
    const resultsSection = document.getElementById('results-section');
    if (resultsSection) {
        resultsSection.classList.toggle('collapsed');
    }
}

// =============================================================================
// INITIALIZATION
// =============================================================================

/**
 * Check user session and load user info
 */
async function checkUserSession() {
    try {
        const response = await fetch(`${API_BASE}/users/session`);
        const data = await response.json();
        
        if (data.valid && data.user) {
            AppState.userId = data.user.id;
            AppState.username = data.user.username;
            
            // Update header with user info
            const userInfoElement = document.getElementById('user-info');
            const userNameElement = document.getElementById('user-name');
            
            if (userInfoElement && userNameElement) {
                userNameElement.textContent = data.user.username;
                userInfoElement.classList.remove('hidden');
            }
            
            return true;
        } else {
            // Redirect to login if session is invalid
            window.location.href = '/login';
            return false;
        }
    } catch (error) {
        console.error('Session check error:', error);
        window.location.href = '/login';
        return false;
    }
}

/**
 * Logout user
 */
async function logoutUser() {
    showLoading('Logging out...');
    
    try {
        await apiRequest('/users/logout', {
            method: 'POST',
        });
        
        showNotification('Logged out successfully', 'success');
        
        // Clear state
        AppState.userId = null;
        AppState.username = null;
        
        // Redirect to login page
        setTimeout(() => {
            window.location.href = '/login';
        }, 500);
        
    } catch (error) {
        showNotification('Logout failed: ' + error.message, 'error');
    } finally {
        hideLoading();
    }
}

/**
 * Check for authorization callback parameters
 */
async function checkAuthorizationCallback() {
    const urlParams = new URLSearchParams(window.location.search);
    const authStatus = urlParams.get('auth');
    
    if (authStatus === 'success') {
        const realmId = urlParams.get('realm_id');
        const expiresAt = urlParams.get('expires_at');
        
        showNotification(`Successfully connected to QuickBooks (Realm: ${realmId})`, 'success');
        
        // Clean up URL parameters first to prevent re-processing on refresh
        window.history.replaceState({}, document.title, window.location.pathname);
        
        // Update connection status with retry mechanism
        // Sometimes the token may take a moment to be available after OAuth callback
        let retries = 3;
        let connected = false;
        
        while (retries > 0 && !connected) {
            await checkConnectionStatus();
            if (AppState.isConnected) {
                connected = true;
                // Load company info now that we're connected
                await loadCompanyInfo();
            } else {
                retries--;
                if (retries > 0) {
                    // Wait a bit before retrying
                    await new Promise(resolve => setTimeout(resolve, 500));
                }
            }
        }
        
        if (!connected) {
            showNotification('Connection was successful but status may take a moment to update. Please refresh if needed.', 'warning');
        }
        
    } else if (authStatus === 'error') {
        const errorMessage = urlParams.get('message') || 'Authorization failed';
        showNotification(`QuickBooks authorization failed: ${errorMessage}`, 'error');
        
        // Clean up URL parameters
        window.history.replaceState({}, document.title, window.location.pathname);
    }
}

document.addEventListener('DOMContentLoaded', async () => {
    // Check user session first
    const isAuthenticated = await checkUserSession();
    
    if (!isAuthenticated) {
        return; // Redirect to login is handled by checkUserSession
    }
    
    // Initialize components
    initUploadArea();
    initNotificationDropdownClose();
    initEmptyPreviewState();
    
    // Check for authorization callback first (this is async now)
    await checkAuthorizationCallback();
    
    // Check connection status
    checkConnectionStatus();
});

/**
 * Initialize empty preview state
 */
function initEmptyPreviewState() {
    const previewSection = document.getElementById('preview-section');
    const extractionContent = document.getElementById('extraction-content');
    
    if (previewSection && extractionContent && AppState.extractedData.length === 0) {
        // Add empty state styling
        previewSection.classList.add('no-data');
        extractionContent.innerHTML = `
            <div class="empty-preview-state">
                <div class="preview-icon"><svg class="icon" width="64" height="64" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1" ry="1"/></svg></div>
                <h3>No Data Extracted Yet</h3>
                <p>Upload spreadsheet files from the left panel to extract and preview invoice or bill data here. You can then edit and submit to QuickBooks.</p>
            </div>
        `;
        
        // Hide edit and submit buttons when no data, but keep fullscreen button visible
        const editBtn = document.getElementById('edit-data-btn');
        const submitBtn = document.getElementById('submit-btn');
        const saveBtn = document.getElementById('save-data-btn');
        if (editBtn) editBtn.classList.add('hidden');
        if (submitBtn) submitBtn.classList.add('hidden');
        if (saveBtn) saveBtn.classList.add('hidden');
    }
}

// =============================================================================
// BILL PAYMENT → BILL MAPPING (Bill Mapping Popup)
// =============================================================================

/**
 * State for the bill-payment-to-bill mapping modal.
 *
 * Workflow:
 * 1. Bill payment data is extracted and vendor is resolved
 * 2. Bill payments are queued for bill mapping
 * 3. User maps each bill payment to vendor's open bills via this popup
 * 4. Bill payments are created in QuickBooks with linked bills
 */
const BillPaymentMappingState = {
    pendingBillPayments: [],      // Bill payments awaiting bill mapping
    selectedBPIndex: -1,          // Currently selected bill payment index
    openBills: [],                // Open bills for the selected bill payment's vendor
    matchedBillPayments: new Set(), // Set of BP indices that have been matched to bills
    appliedBillPayments: new Set(), // Set of BP indices already created in QuickBooks
    suspenseCheckedBillPayments: new Set(), // Set of BP indices checked for suspense
    bpToBills: {},                // Map of bpIndex -> [checked bill objects]
    closedBillIds: new Set(),     // Bill IDs that are fully closed
};

function queuePendingBillPaymentsForWidget(pendingBillPayments) {
    if (!Array.isArray(pendingBillPayments) || pendingBillPayments.length === 0) {
        updatePendingBillPaymentWidget();
        return;
    }

    if (!Array.isArray(BillPaymentMappingState.pendingBillPayments)) {
        BillPaymentMappingState.pendingBillPayments = [];
    }

    for (const bp of pendingBillPayments) {
        const normalizedBP = {
            doc_number: bp.doc_number || 'N/A',
            reference_number: bp.reference_number || bp.doc_number || '',
            vendor_name: bp.vendor_name || '',
            vendor_id: bp.vendor_id || '',
            total_amount: parseFloat(bp.total_amount) || 0,
            txn_date: bp.txn_date || '',
            bank_account: bp.bank_account || '',
            payment_method: bp.payment_method || '',
            cheque_no: bp.cheque_no || '',
            description: bp.description || '',
            header: bp.header || {},
            line_items: bp.line_items || [],
            // Multicurrency fields
            currency: bp.currency || '',
            exchange_rate: bp.exchange_rate != null ? bp.exchange_rate : null,
            bank_currency: bp.bank_currency || '',
            bank_exchange_rate: bp.bank_exchange_rate != null ? bp.bank_exchange_rate : null,
            bank_amount: bp.bank_amount != null ? parseFloat(bp.bank_amount) : null,
        };

        const existingIndex = BillPaymentMappingState.pendingBillPayments.findIndex(
            item =>
                String(item.doc_number || '') === String(normalizedBP.doc_number || '') &&
                String(item.vendor_id || '') === String(normalizedBP.vendor_id || '') &&
                String(item.total_amount || 0) === String(normalizedBP.total_amount || 0)
        );

        if (existingIndex >= 0) {
            BillPaymentMappingState.pendingBillPayments[existingIndex] = {
                ...BillPaymentMappingState.pendingBillPayments[existingIndex],
                ...normalizedBP,
                index: existingIndex,
            };
        } else {
            const newIndex = BillPaymentMappingState.pendingBillPayments.length;
            BillPaymentMappingState.pendingBillPayments.push({
                index: newIndex,
                ...normalizedBP,
            });
        }
    }

    // Normalize indices after merge
    BillPaymentMappingState.pendingBillPayments = BillPaymentMappingState.pendingBillPayments.map((item, idx) => ({
        ...item,
        index: idx,
    }));

    updatePendingBillPaymentWidget();
}

/**
 * Show the Bill Payment-to-Bill Mapping modal
 */
function showBillPaymentBillModal(pendingBillPayments) {
    console.log('[BP MAPPING] Opening modal with', pendingBillPayments.length, 'pending bill payments');

    const modalEl = document.getElementById('bp-bill-modal');
    if (!modalEl) {
        console.error('[BP MAPPING] Modal element #bp-bill-modal not found in DOM');
        showNotification('Bill mapping popup is unavailable on this page. Please refresh and try again.', 'error');
        return;
    }

    // Reset state
    BillPaymentMappingState.pendingBillPayments = pendingBillPayments.map((bp, i) => ({
        index: i,
        doc_number: bp.doc_number || 'N/A',
        vendor_name: bp.vendor_name || '',
        vendor_id: bp.vendor_id || '',
        total_amount: parseFloat(bp.total_amount) || 0,
        txn_date: bp.txn_date || '',
        bank_account: bp.bank_account || '',
        payment_method: bp.payment_method || '',
        cheque_no: bp.cheque_no || '',
        description: bp.description || '',
        header: bp.header || {},
        line_items: bp.line_items || [],
        // Multicurrency fields
        currency: bp.currency || '',
        exchange_rate: bp.exchange_rate != null ? bp.exchange_rate : null,
        bank_currency: bp.bank_currency || '',
        bank_exchange_rate: bp.bank_exchange_rate != null ? bp.bank_exchange_rate : null,
        bank_amount: bp.bank_amount != null ? parseFloat(bp.bank_amount) : null,
    }));
    BillPaymentMappingState.selectedBPIndex = -1;
    BillPaymentMappingState.openBills = [];
    BillPaymentMappingState.matchedBillPayments = new Set();
    BillPaymentMappingState.appliedBillPayments = new Set();
    BillPaymentMappingState.suspenseCheckedBillPayments = new Set();
    BillPaymentMappingState.bpToBills = {};
    BillPaymentMappingState.closedBillIds = new Set();

    // Render bill payments list
    renderBillPaymentList();

    // Clear bill list
    const billList = document.getElementById('bp-bill-list');
    if (billList) billList.innerHTML = '<p class="empty-state-text">Select a bill payment on the left to view open bills.</p>';

    // Update counts
    const bpCountBadge = document.getElementById('bp-count-badge');
    if (bpCountBadge) bpCountBadge.textContent = pendingBillPayments.length;
    const billCountBadge = document.getElementById('bp-bill-count-badge');
    if (billCountBadge) billCountBadge.textContent = '0';

    // Hide bill selection info
    const infoEl = document.getElementById('bp-bill-selection-info');
    if (infoEl) infoEl.classList.add('hidden');

    // Disable apply button initially
    const applyBtn = document.getElementById('bp-apply-btn');
    if (applyBtn) applyBtn.disabled = true;
    updateBPSuspenseButtonState();

    // Show modal
    modalEl.classList.remove('hidden');
    updatePendingBillPaymentWidget();

    showNotification(
        `${pendingBillPayments.length} bill payment(s) ready. Map them to vendor bills, then click "Send to QuickBooks".`,
        'info'
    );
}

/**
 * Close the Bill Payment-to-Bill Mapping modal
 */
function closeBillPaymentBillModal() {
    document.getElementById('bp-bill-modal').classList.add('hidden');
    updatePendingBillPaymentWidget();
    console.log('[BP MAPPING] Modal closed');
}

function getPendingBillPaymentCount() {
    return Math.max(
        0,
        (BillPaymentMappingState.pendingBillPayments?.length || 0) -
        (BillPaymentMappingState.appliedBillPayments?.size || 0)
    );
}

function updatePendingBillPaymentWidget() {
    const widget = document.getElementById('pending-bill-payment-widget');
    const countNode = document.getElementById('pending-bill-payment-widget-count');
    const modal = document.getElementById('bp-bill-modal');
    if (!widget || !countNode || !modal) return;

    const pendingCount = getPendingBillPaymentCount();
    const modalOpen = !modal.classList.contains('hidden');

    if (pendingCount > 0 && !modalOpen) {
        countNode.textContent = pendingCount;
        widget.classList.remove('hidden');
    } else {
        widget.classList.add('hidden');
    }
}

function openPendingBillPaymentMapping() {
    const modal = document.getElementById('bp-bill-modal');
    if (!modal) return;

    const pendingCount = getPendingBillPaymentCount();
    if (pendingCount <= 0) {
        updatePendingBillPaymentWidget();
        return;
    }

    modal.classList.remove('hidden');
    renderBillPaymentList();
    if (BillPaymentMappingState.selectedBPIndex >= 0) {
        renderBillList(BillPaymentMappingState.selectedBPIndex);
    }
    updatePendingBillPaymentWidget();
}

/**
 * Render the list of bill payments in the left panel
 */
function renderBillPaymentList() {
    const bpList = document.getElementById('bp-list');
    const bps = BillPaymentMappingState.pendingBillPayments;

    if (bps.length === 0) {
        bpList.innerHTML = '<p class="empty-state-text">All bill payments have been submitted!</p>';
        return;
    }

    bpList.innerHTML = bps.map((bp, idx) => {
        const isApplied = BillPaymentMappingState.appliedBillPayments.has(idx);
        const isMatched = BillPaymentMappingState.matchedBillPayments.has(idx);
        const isSuspenseChecked = BillPaymentMappingState.suspenseCheckedBillPayments.has(idx);
        const isSelected = idx === BillPaymentMappingState.selectedBPIndex;
        let classes = 'receipt-card';
        if (isApplied) classes += ' applied';
        else if (isSuspenseChecked) classes += ' suspense-checked';
        else if (isMatched) classes += ' matched';
        else if (isSelected) classes += ' selected';
        const clickHandler = isApplied ? '' : `onclick="selectBillPayment(${idx})"`;

        const showCheckbox = !isApplied && !isMatched;
        const checkboxHtml = showCheckbox
            ? `<input type="checkbox" class="suspense-checkbox"
                      data-bp-index="${idx}"
                      ${isSuspenseChecked ? 'checked' : ''}
                      onclick="event.stopPropagation(); onBPSuspenseCheckChange(this, ${idx})"
                      title="Select for suspense" />`
            : '';

        // Currency display: show vendor currency when available
        const vendorCurr = bp.currency || '';
        const bankCurr = bp.bank_currency || '';
        const currDisplay = vendorCurr ? vendorCurr + ' ' : getDefaultCurrencyPrefix();
        // Show original bank amount when currencies were converted
        const bankAmtLabel = (bankCurr && bankCurr !== vendorCurr && bp.bank_amount != null)
            ? `<span style="font-size:0.7rem;color:#8e44ad;"> (Bank: ${bankCurr} ${bp.bank_amount.toFixed(2)})</span>`
            : '';

        return `
            <div class="${classes}" data-bp-index="${idx}" ${clickHandler}>
                <div class="receipt-card-header">
                    ${checkboxHtml}
                    <span class="receipt-doc-number">Payment #${bp.doc_number}</span>
                    <span class="receipt-amount">${currDisplay}${bp.total_amount.toFixed(2)}${bankAmtLabel}</span>
                </div>
                <div class="receipt-card-details">
                    <span class="receipt-customer">${bp.vendor_name || 'Unknown Vendor'}</span>
                    <span class="receipt-date">${bp.txn_date || '—'}</span>
                </div>
                <div class="receipt-card-details">
                    <span style="font-size:0.75rem;color:#999;">Bank: ${bp.bank_account || 'N/A'}</span>
                    <span style="font-size:0.75rem;color:#999;">${bp.cheque_no ? 'Chq: ' + bp.cheque_no : ''}${bp.exchange_rate ? ' | Rate: ' + bp.exchange_rate : ''}</span>
                </div>
            </div>
        `;
    }).join('');

    // Update count badge (exclude applied)
    const remainingCount = bps.length - BillPaymentMappingState.appliedBillPayments.size;
    const badge = document.getElementById('bp-count-badge');
    if (badge) badge.textContent = remainingCount;
    updatePendingBillPaymentWidget();
}

/**
 * Select a bill payment to view its vendor's open bills
 */
async function selectBillPayment(index) {
    const bp = BillPaymentMappingState.pendingBillPayments[index];
    if (BillPaymentMappingState.appliedBillPayments.has(index)) {
        console.log('[BP MAPPING] Bill payment already applied, ignoring click');
        return;
    }
    if (!bp) {
        console.log('[BP MAPPING] Invalid selection, ignoring click');
        return;
    }

    console.log(`[BP MAPPING] Selected bill payment #${bp.doc_number} (index ${index})`);

    BillPaymentMappingState.selectedBPIndex = index;
    renderBillPaymentList();

    // Update bill selection info bar
    const vendorEl = document.getElementById('bp-selected-vendor');
    const amountEl = document.getElementById('bp-selected-amount');
    if (vendorEl) vendorEl.textContent = bp.vendor_name || 'Unknown';
    const infoPrefix = bp.currency ? bp.currency + ' ' : getDefaultCurrencyPrefix();
    const bankNote = (bp.bank_currency && bp.bank_currency !== bp.currency && bp.bank_amount != null)
        ? ` | Bank: ${bp.bank_currency} ${bp.bank_amount.toFixed(2)}`
        : '';
    if (amountEl) amountEl.textContent = `${infoPrefix}${bp.total_amount.toFixed(2)}${bp.exchange_rate ? ' (Rate: ' + bp.exchange_rate + ')' : ''}${bankNote}`;
    const infoEl = document.getElementById('bp-bill-selection-info');
    if (infoEl) infoEl.classList.remove('hidden');
    const summaryEl = document.getElementById('bp-allocation-summary');
    if (summaryEl) {
        summaryEl.textContent = '';
        summaryEl.classList.add('hidden');
    }

    // Fetch open bills for this vendor
    if (!bp.vendor_id) {
        const billList = document.getElementById('bp-bill-list');
        billList.innerHTML = '<p class="empty-state-text">No vendor ID available for this bill payment.</p>';
        const badge = document.getElementById('bp-bill-count-badge');
        if (badge) badge.textContent = '0';
        return;
    }

    const billList = document.getElementById('bp-bill-list');
    billList.innerHTML = '<p class="empty-state-text">Loading open bills...</p>';

    try {
        const response = await apiRequest(`/quickbooks/vendor/${bp.vendor_id}/open-bills`, {
            method: 'GET',
        });

        console.log(`[BP MAPPING] Fetched ${response.count} open bills for vendor ${bp.vendor_id}`);

        // Filter out already-closed bills
        BillPaymentMappingState.openBills = (response.open_bills || []).filter(
            bill => !BillPaymentMappingState.closedBillIds.has(bill.id)
        );

        renderBillList(index);

    } catch (error) {
        console.error('[BP MAPPING] Failed to fetch open bills:', error);
        billList.innerHTML = `<p class="empty-state-text" style="color:#c0392b;">Failed to load bills: ${error.message}</p>`;
        const badge = document.getElementById('bp-bill-count-badge');
        if (badge) badge.textContent = '0';
    }
}

/**
 * Render the list of open bills in the right panel
 */
function renderBillList(bpIndex) {
    const billList = document.getElementById('bp-bill-list');
    const bills = BillPaymentMappingState.openBills;
    const summaryEl = document.getElementById('bp-allocation-summary');

    if (bills.length === 0) {
        billList.innerHTML = '<p class="empty-state-text">No open bills found for this vendor.</p>';
        const badge = document.getElementById('bp-bill-count-badge');
        if (badge) badge.textContent = '0';
        if (summaryEl) {
            summaryEl.textContent = '';
            summaryEl.classList.add('hidden');
        }
        return;
    }

    // Get previously checked bills for this bill payment
    const previouslyChecked = BillPaymentMappingState.bpToBills[bpIndex] || [];
    const checkedBillIds = new Set(previouslyChecked.map(b => b.id));

    // Calculate allocation
    const bp = BillPaymentMappingState.pendingBillPayments[bpIndex];
    const paymentTotal = bp ? bp.total_amount : 0;
    const currSymbol = bp && bp.currency ? bp.currency + ' ' : getDefaultCurrencyPrefix();

    const checkedBills = previouslyChecked;
    let allocated = 0;
    const allocationMap = {};
    for (const bill of checkedBills) {
        const allocate = Math.min(bill.balance, paymentTotal - allocated);
        allocationMap[bill.id] = Math.max(0, parseFloat(allocate.toFixed(2)));
        allocated += allocationMap[bill.id];
    }

    billList.innerHTML = bills.map(bill => {
        const isChecked = checkedBillIds.has(bill.id);
        const isClosed = BillPaymentMappingState.closedBillIds.has(bill.id);
        let rowClass = 'invoice-row';
        if (isChecked) rowClass += ' checked';
        if (isClosed) rowClass += ' closed-invoice';

        const appliedAmt = allocationMap[bill.id];
        const isPartial = isChecked && appliedAmt !== undefined && appliedAmt < bill.balance;
        const appliedLabel = isChecked && appliedAmt !== undefined
            ? (isPartial
                ? `<span class="invoice-applied partial">Applying: ${currSymbol}${appliedAmt.toFixed(2)} of ${currSymbol}${bill.balance.toFixed(2)}</span>`
                : `<span class="invoice-applied full">Applying: ${currSymbol}${appliedAmt.toFixed(2)}</span>`)
            : '';

        return `
            <div class="${rowClass}" data-bill-id="${bill.id}">
                <input type="checkbox" class="invoice-checkbox"
                       data-bill-id="${bill.id}"
                       ${isChecked ? 'checked' : ''}
                       ${isClosed ? 'disabled' : ''}
                       onchange="onBillCheckChange(this, ${bpIndex})" />
                <div class="invoice-details">
                    <div>
                        <span class="invoice-doc-number">Bill #${bill.doc_number}</span>
                        <span class="invoice-meta"> | ${bill.txn_date || '—'}</span>
                        ${bill.due_date ? `<span class="invoice-meta"> | Due: ${bill.due_date}</span>` : ''}
                    </div>
                    <div class="invoice-amounts">
                        <span class="invoice-balance">Balance: ${currSymbol}${bill.balance.toFixed(2)}</span>
                        ${appliedLabel}
                    </div>
                </div>
            </div>
        `;
    }).join('');

    // Show allocation summary
    const infoBar = document.getElementById('bp-bill-selection-info');
    let summaryElNode = summaryEl;
    if (!summaryElNode && infoBar) {
        summaryElNode = document.createElement('div');
        summaryElNode.id = 'bp-allocation-summary';
        summaryElNode.className = 'hidden';
        infoBar.appendChild(summaryElNode);
    }

    if (checkedBills.length > 0 && summaryElNode) {
        const totalSelected = checkedBills.reduce((s, b) => s + b.balance, 0);
        const totalApplied = Object.values(allocationMap).reduce((s, a) => s + a, 0);
        const remaining = paymentTotal - totalApplied;
        let summaryHtml = `<span>Selected: ${currSymbol}${totalSelected.toFixed(2)}</span>`;
        summaryHtml += ` | <span>Applying: ${currSymbol}${totalApplied.toFixed(2)}</span>`;
        if (remaining > 0.005) {
            summaryHtml += ` | <span style="color:#2980b9">Unapplied: ${currSymbol}${remaining.toFixed(2)}</span>`;
        }
        if (totalSelected > paymentTotal + 0.005) {
            summaryHtml += ` | <span style="color:#e67e22">Bill total exceeds payment — partial payment will be applied</span>`;
        }
        summaryElNode.innerHTML = `<br/>${summaryHtml}`;
        summaryElNode.classList.remove('hidden');
    } else if (summaryElNode) {
        summaryElNode.textContent = '';
        summaryElNode.classList.add('hidden');
    }

    const badge = document.getElementById('bp-bill-count-badge');
    if (badge) badge.textContent = bills.length;
}

/**
 * Handle bill checkbox change
 */
function onBillCheckChange(checkbox, bpIndex) {
    const billId = checkbox.dataset.billId;
    const bill = BillPaymentMappingState.openBills.find(b => b.id === billId);

    if (!bill) return;

    if (!BillPaymentMappingState.bpToBills[bpIndex]) {
        BillPaymentMappingState.bpToBills[bpIndex] = [];
    }

    if (checkbox.checked) {
        const alreadyAdded = BillPaymentMappingState.bpToBills[bpIndex].find(b => b.id === billId);
        if (!alreadyAdded) {
            BillPaymentMappingState.bpToBills[bpIndex].push({...bill});
            console.log(`[BP MAPPING] Mapped bill #${bill.doc_number} to BP index ${bpIndex}`);
        }
        BillPaymentMappingState.suspenseCheckedBillPayments.delete(bpIndex);
        checkbox.closest('.invoice-row').classList.add('checked');
    } else {
        BillPaymentMappingState.bpToBills[bpIndex] =
            BillPaymentMappingState.bpToBills[bpIndex].filter(b => b.id !== billId);
        console.log(`[BP MAPPING] Unmapped bill #${bill.doc_number} from BP index ${bpIndex}`);
        checkbox.closest('.invoice-row').classList.remove('checked');
    }

    // Mark BP as matched if it has at least one bill mapped
    if (BillPaymentMappingState.bpToBills[bpIndex].length > 0) {
        BillPaymentMappingState.matchedBillPayments.add(bpIndex);
    } else {
        BillPaymentMappingState.matchedBillPayments.delete(bpIndex);
    }

    renderBillList(bpIndex);
    renderBillPaymentList();
    updateBPApplyButtonState();
    updateBPSuspenseButtonState();
}

/**
 * Update the Send to QuickBooks button enabled/disabled state
 */
function updateBPApplyButtonState() {
    const btn = document.getElementById('bp-apply-btn');
    if (!btn) return;
    const hasMatches = BillPaymentMappingState.matchedBillPayments.size > 0;
    btn.disabled = !hasMatches;

    if (hasMatches) {
        btn.innerHTML = `
            <svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <polyline points="20 6 9 17 4 12"/>
            </svg>
            Send to QuickBooks (${BillPaymentMappingState.matchedBillPayments.size} payment(s))
        `;
    }
}

function onBPSuspenseCheckChange(checkbox, bpIndex) {
    if (checkbox.checked) {
        BillPaymentMappingState.suspenseCheckedBillPayments.add(bpIndex);
        if (BillPaymentMappingState.matchedBillPayments.has(bpIndex)) {
            BillPaymentMappingState.matchedBillPayments.delete(bpIndex);
            delete BillPaymentMappingState.bpToBills[bpIndex];
        }
        console.log(`[BP SUSPENSE] Bill payment index ${bpIndex} checked for suspense`);
    } else {
        BillPaymentMappingState.suspenseCheckedBillPayments.delete(bpIndex);
        console.log(`[BP SUSPENSE] Bill payment index ${bpIndex} unchecked from suspense`);
    }

    renderBillPaymentList();
    if (BillPaymentMappingState.selectedBPIndex >= 0) {
        renderBillList(BillPaymentMappingState.selectedBPIndex);
    }
    updateBPApplyButtonState();
    updateBPSuspenseButtonState();
}

function updateBPSuspenseButtonState() {
    const btn = document.getElementById('bp-send-to-suspense-btn');
    if (!btn) return;
    const count = BillPaymentMappingState.suspenseCheckedBillPayments.size;
    btn.disabled = count === 0;
    btn.innerHTML = `
        <svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 9v2m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
        </svg>
        Send to Suspense${count > 0 ? ` (${count})` : ''}
    `;
}

async function sendBillPaymentsToSuspense() {
    const checkedIndices = Array.from(BillPaymentMappingState.suspenseCheckedBillPayments);

    if (checkedIndices.length === 0) {
        showNotification('Please select at least one bill payment to send to suspense.', 'warning');
        return;
    }

    const billPayments = checkedIndices.map(idx => {
        const bp = BillPaymentMappingState.pendingBillPayments[idx];
        return {
            doc_number: bp.doc_number,
            vendor_name: bp.vendor_name,
            vendor_id: bp.vendor_id,
            total_amount: bp.total_amount,
            txn_date: bp.txn_date,
            bank_account: bp.bank_account,
            payment_method: bp.payment_method,
            cheque_no: bp.cheque_no,
            description: bp.description,
            header: bp.header,
            line_items: bp.line_items,
            // Multicurrency fields
            currency: bp.currency || '',
            exchange_rate: bp.exchange_rate != null ? bp.exchange_rate : null,
            bank_currency: bp.bank_currency || '',
            bank_exchange_rate: bp.bank_exchange_rate != null ? bp.bank_exchange_rate : null,
            bank_amount: bp.bank_amount != null ? bp.bank_amount : null,
        };
    });

    console.log('[BP SUSPENSE] Sending to suspense:', JSON.stringify(billPayments, null, 2));
    showLoading('Sending bill payments to Suspense Account...');

    try {
        const response = await apiRequest('/quickbooks/send-bill-payments-to-suspense', {
            method: 'POST',
            body: JSON.stringify({ bill_payments: billPayments }),
        });

        console.log('[BP SUSPENSE] Response:', JSON.stringify(response, null, 2));

        const results = response.results || {};
        renderBillPaymentSuspenseResults(results);

        const successfulDocs = new Set(
            (results.details || []).filter(d => d.status === 'success').map(d => String(d.doc_number || ''))
        );

        for (const idx of checkedIndices) {
            const bp = BillPaymentMappingState.pendingBillPayments[idx];
            if (bp && successfulDocs.has(String(bp.doc_number || ''))) {
                BillPaymentMappingState.appliedBillPayments.add(idx);
                BillPaymentMappingState.suspenseCheckedBillPayments.delete(idx);
                BillPaymentMappingState.matchedBillPayments.delete(idx);
                delete BillPaymentMappingState.bpToBills[idx];
            }
        }

        if (results.successful > 0) {
            showNotification(`${results.successful} bill payment(s) sent to suspense successfully.`, 'success');
        }
        if (results.failed > 0) {
            showNotification(`${results.failed} bill payment(s) failed to send to suspense.`, 'error');
        }

        renderBillPaymentList();
        if (BillPaymentMappingState.appliedBillPayments.has(BillPaymentMappingState.selectedBPIndex)) {
            BillPaymentMappingState.selectedBPIndex = -1;
            document.getElementById('bp-bill-list').innerHTML =
                '<p class="empty-state-text">Select a bill payment on the left to view open bills.</p>';
            const info = document.getElementById('bp-bill-selection-info');
            if (info) info.classList.add('hidden');
        } else if (BillPaymentMappingState.selectedBPIndex >= 0) {
            renderBillList(BillPaymentMappingState.selectedBPIndex);
        }
        updateBPApplyButtonState();
        updateBPSuspenseButtonState();
        updatePendingBillPaymentWidget();

        if (BillPaymentMappingState.appliedBillPayments.size === BillPaymentMappingState.pendingBillPayments.length) {
            showNotification('All bill payments have been processed!', 'success');
            setTimeout(() => closeBillPaymentBillModal(), 2000);
        }
    } catch (error) {
        console.error('[BP SUSPENSE] Failed:', error);
        showNotification(`Failed to send bill payments to suspense: ${error.message}`, 'error');
    } finally {
        hideLoading();
        updatePendingBillPaymentWidget();
    }
}

/**
 * Send matched bill payments to QuickBooks
 */
async function applyBillPaymentsToBills() {
    const matchedIndices = Array.from(BillPaymentMappingState.matchedBillPayments);

    if (matchedIndices.length === 0) {
        showNotification('Please match at least one bill payment to bills first.', 'warning');
        return;
    }

    console.log(`[BP MAPPING] Applying ${matchedIndices.length} bill payment(s) to bills`);

    // Build request payload with amount capping
    const billPayments = matchedIndices.map(idx => {
        const bp = BillPaymentMappingState.pendingBillPayments[idx];
        const matchedBills = BillPaymentMappingState.bpToBills[idx] || [];

        // Cap each bill amount to the remaining payment amount
        let remainingPayment = bp.total_amount;
        const cappedBills = matchedBills.map(bill => {
            const applyAmount = Math.min(bill.balance, remainingPayment);
            remainingPayment = Math.max(0, remainingPayment - applyAmount);
            return {
                bill_id: bill.id,
                doc_number: bill.doc_number,
                amount: parseFloat(applyAmount.toFixed(2)),
                balance: bill.balance,
            };
        }).filter(bill => bill.amount > 0);

        return {
            doc_number: bp.doc_number,
            vendor_name: bp.vendor_name,
            vendor_id: bp.vendor_id,
            total_amount: bp.total_amount,
            txn_date: bp.txn_date,
            bank_account: bp.bank_account,
            payment_method: bp.payment_method,
            cheque_no: bp.cheque_no,
            description: bp.description,
            matched_bills: cappedBills,
            header: bp.header,
            line_items: bp.line_items,
            // Multicurrency fields
            currency: bp.currency || '',
            exchange_rate: bp.exchange_rate != null ? bp.exchange_rate : null,
            bank_currency: bp.bank_currency || '',
            bank_exchange_rate: bp.bank_exchange_rate != null ? bp.bank_exchange_rate : null,
            bank_amount: bp.bank_amount != null ? bp.bank_amount : null,
        };
    });

    console.log('[BP MAPPING] Apply payload:', JSON.stringify(billPayments, null, 2));

    showLoading('Creating bill payments in QuickBooks...');

    try {
        const response = await apiRequest('/quickbooks/apply-bill-payments-to-bills', {
            method: 'POST',
            body: JSON.stringify({ bill_payments: billPayments }),
        });

        console.log('[BP MAPPING] Apply response:', JSON.stringify(response, null, 2));

        if (response.success || (response.results && response.results.successful > 0)) {
            const results = response.results || {};
            renderBillPaymentMatchResults(results);

            // Determine which bill payments succeeded
            const successfulDocs = new Set(
                (results.bill_payment_details || []).map(d => d.doc_number)
            );

            // Mark affected bills as closed
            for (const idx of matchedIndices) {
                const bp = BillPaymentMappingState.pendingBillPayments[idx];
                if (!bp || !successfulDocs.has(bp.doc_number)) continue;

                const matchedBills = BillPaymentMappingState.bpToBills[idx] || [];
                let remaining = bp.total_amount;
                for (const bill of matchedBills) {
                    const applied = Math.min(bill.balance, remaining);
                    remaining = Math.max(0, remaining - applied);
                    if (applied >= bill.balance - 0.005) {
                        BillPaymentMappingState.closedBillIds.add(bill.id);
                    }
                }
            }

            // Mark successful BPs as applied
            for (const idx of matchedIndices) {
                const bp = BillPaymentMappingState.pendingBillPayments[idx];
                if (bp && successfulDocs.has(bp.doc_number)) {
                    BillPaymentMappingState.appliedBillPayments.add(idx);
                    BillPaymentMappingState.matchedBillPayments.delete(idx);
                    BillPaymentMappingState.suspenseCheckedBillPayments.delete(idx);
                }
            }

            showNotification(
                `Successfully created ${results.successful || matchedIndices.length} bill payment(s) in QuickBooks!`,
                'success'
            );

            renderBillPaymentList();

            // Clear bill panel if selected was applied
            if (BillPaymentMappingState.appliedBillPayments.has(BillPaymentMappingState.selectedBPIndex)) {
                BillPaymentMappingState.selectedBPIndex = -1;
                document.getElementById('bp-bill-list').innerHTML =
                    '<p class="empty-state-text">Select a bill payment on the left to view open bills.</p>';
                const info = document.getElementById('bp-bill-selection-info');
                if (info) info.classList.add('hidden');
            } else if (BillPaymentMappingState.selectedBPIndex >= 0) {
                BillPaymentMappingState.openBills = BillPaymentMappingState.openBills.filter(
                    b => !BillPaymentMappingState.closedBillIds.has(b.id)
                );
                renderBillList(BillPaymentMappingState.selectedBPIndex);
            }

            updateBPApplyButtonState();
            updateBPSuspenseButtonState();
            updatePendingBillPaymentWidget();

            // Auto-close if all bill payments are handled
            if (BillPaymentMappingState.appliedBillPayments.size === BillPaymentMappingState.pendingBillPayments.length) {
                showNotification('All bill payments have been created!', 'success');
                setTimeout(() => closeBillPaymentBillModal(), 2000);
            }

        } else {
            const errors = (response.results && response.results.errors) || [];
            if (response.results) {
                renderBillPaymentMatchResults(response.results);
            }
            const errorMsg = errors.map(e => e.error || 'Unknown error').join('; ');
            showNotification(`Failed to create bill payments: ${errorMsg || 'Unknown error'}`, 'error');

            for (const idx of matchedIndices) {
                BillPaymentMappingState.matchedBillPayments.delete(idx);
            }
            renderBillPaymentList();
            updateBPApplyButtonState();
            updateBPSuspenseButtonState();
            updatePendingBillPaymentWidget();
        }

    } catch (error) {
        console.error('[BP MAPPING] Apply bill payments failed:', error);
        showNotification(`Failed to create bill payments: ${error.message}`, 'error');
    } finally {
        hideLoading();
        updatePendingBillPaymentWidget();
    }
}

/**
 * Render bill payment matching results in the submission results panel
 */
function renderBillPaymentMatchResults(results) {
    const resultsSection = document.getElementById('results-section');
    const container = document.getElementById('results-content');
    if (!resultsSection || !container) return;

    const bpDetails = results.bill_payment_details || [];
    const errors = results.errors || [];
    const total = results.total || (bpDetails.length + errors.length);
    const successful = results.successful || bpDetails.length;
    const failed = results.failed || errors.length;

    const successRows = bpDetails.map(detail => {
        const billNumbers = (detail.matched_bill_numbers && detail.matched_bill_numbers.length > 0)
            ? detail.matched_bill_numbers.join(', ')
            : (detail.bills_paid || []).join(', ');
        const matchedText = billNumbers ? `Paid Bill(s): ${billNumbers}` : 'Paid Bill(s): N/A';

        return `
            <div class="notification success">
                <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg></span>
                <span class="notification-message">
                    <strong>Bill Payment ${detail.doc_number || detail.qb_id}</strong>:
                    Vendor: ${detail.vendor_name || 'N/A'}, $${(detail.total_amount || 0).toFixed(2)};
                    ${matchedText}; Bank: ${detail.bank_account || 'N/A'}
                </span>
            </div>
        `;
    });

    const errorRows = errors.map(err => `
        <div class="notification error">
            <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg></span>
            <span class="notification-message">
                <strong>Bill Payment ${err.doc_number || 'N/A'}</strong>:
                Vendor: ${err.vendor_name || 'N/A'} — ${err.error || 'Unknown error'}
            </span>
        </div>
    `);

    const blockMarkup = `
        <div class="results-summary">
            <div class="result-stat">
                <div class="value">${total}</div>
                <div class="label">Total Bill Payments</div>
            </div>
            <div class="result-stat success">
                <div class="value">${successful}</div>
                <div class="label">Created</div>
            </div>
            <div class="result-stat failed">
                <div class="value">${failed}</div>
                <div class="label">Failed</div>
            </div>
        </div>
        <div class="results-details">
            <h4>Bill Payment Details</h4>
            ${successRows.join('')}
            ${errorRows.join('')}
        </div>
    `;

    let bpBlock = document.getElementById('bp-match-results-block');
    if (!bpBlock) {
        bpBlock = document.createElement('div');
        bpBlock.id = 'bp-match-results-block';
        bpBlock.className = 'payment-match-results-block';
        container.appendChild(bpBlock);
    }
    bpBlock.innerHTML = blockMarkup;

    resultsSection.classList.remove('hidden');
    resultsSection.classList.remove('collapsed');
    setTimeout(() => resultsSection.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
}

function renderBillPaymentSuspenseResults(results) {
    const resultsSection = document.getElementById('results-section');
    const container = document.getElementById('results-content');
    if (!resultsSection || !container) return;

    const details = results.details || [];
    const errors = results.errors || [];
    const total = results.total || (details.length + errors.length);
    const successful = results.successful || details.length;
    const failed = results.failed || errors.length;

    const successRows = details.filter(d => d.status === 'success').map(d => `
        <div class="notification success">
            <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg></span>
            <span class="notification-message">
                <strong>Bill Payment ${d.doc_number || d.qb_id || 'N/A'}</strong>:
                Suspense: ${d.suspense_account || 'Suspense'}; Vendor: ${d.vendor_name || 'N/A'};
                $${(d.total_amount || 0).toFixed(2)}; Bank: ${d.bank_account || 'N/A'}
            </span>
        </div>
    `);

    const errorRows = errors.map(err => `
        <div class="notification error">
            <span class="notification-icon"><svg class="icon" width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg></span>
            <span class="notification-message">
                <strong>Bill Payment ${err.doc_number || 'N/A'}</strong>:
                Vendor: ${err.vendor_name || 'N/A'} — ${err.error || 'Unknown error'}
            </span>
        </div>
    `);

    const blockMarkup = `
        <div class="results-summary">
            <div class="result-stat">
                <div class="value">${total}</div>
                <div class="label">Total Bill Payments</div>
            </div>
            <div class="result-stat success">
                <div class="value">${successful}</div>
                <div class="label">Processed</div>
            </div>
            <div class="result-stat failed">
                <div class="value">${failed}</div>
                <div class="label">Failed</div>
            </div>
        </div>
        <div class="results-details">
            <h4>Bill Payment Suspense Results</h4>
            ${successRows.join('')}
            ${errorRows.join('')}
        </div>
    `;

    let block = document.getElementById('bp-suspense-results-block');
    if (!block) {
        block = document.createElement('div');
        block.id = 'bp-suspense-results-block';
        block.className = 'payment-match-results-block';
        container.appendChild(block);
    }
    block.innerHTML = blockMarkup;

    resultsSection.classList.remove('hidden');
    resultsSection.classList.remove('collapsed');
    setTimeout(() => resultsSection.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 100);
}
