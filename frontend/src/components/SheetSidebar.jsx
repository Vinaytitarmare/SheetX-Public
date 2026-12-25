import { Database, FileSpreadsheet, FileText, Globe, Lock, LogIn, LogOut, Plus, ScrollText, Trash2, Upload } from 'lucide-react';
import { useRef, useState } from 'react';
import { sheetApi } from '../lib/api';

// Document type options for the pre-selection
const DOC_TYPES = [
  { id: 'excel', label: 'Excel Sheet', icon: FileSpreadsheet, description: 'Standard spreadsheet data' },
  { id: 'gazette', label: 'Gazette', icon: ScrollText, description: 'Official gazette documents' },
  { id: 'other', label: 'Other', icon: FileText, description: 'Custom document type' },
];

const SheetSidebar = ({
  sheets,
  activeSheetId,
  onSelectSheet,
  onSheetsChanged,
  onCreateSheet,
  isLoading,
  isCreating,
  user,
  onOpenAuth,
  onLogout,
}) => {
  const [uploading, setUploading] = useState(false);
  const [uploadMessage, setUploadMessage] = useState(null);
  const [headerRows, setHeaderRows] = useState(1);
  const [selectedDocType, setSelectedDocType] = useState('excel');
  const fileInputRef = useRef(null);

  const handleUploadClick = () => {
    fileInputRef.current?.click();
  };

  const handleDeleteSheet = async (e, sheetId, fileName) => {
    e.stopPropagation();
    if (!confirm(`Delete "${fileName}" and all its data?`)) return;

    try {
      await sheetApi.deleteSheet(sheetId);
      onSheetsChanged();
    } catch (err) {
      console.error('Delete error:', err);
      alert(err.message || 'Could not delete sheet.');
    }
  };

  const handleFileUpload = async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    setUploading(true);
    const isPdf = file.name.toLowerCase().endsWith('.pdf');
    const isImage = /\.(jpe?g|png|webp)$/i.test(file.name);

    setUploadMessage({
      type: 'uploading',
      text: (isPdf || isImage)
        ? (selectedDocType === 'gazette' ? 'Extracting Gazette data...' : 'Converting with Ultra-Accuracy...')
        : `Uploading and parsing ${selectedDocType}...`
    });

    try {
      let res;
      if (isPdf || isImage) {
        if (selectedDocType === 'gazette') {
          res = await sheetApi.uploadGazette(file);
        } else {
          res = await sheetApi.convertPdf(file);
        }
      } else {
        res = await sheetApi.uploadSheet(file, headerRows);
      }

      setUploadMessage({ type: 'success', text: `Uploaded "${file.name}" as ${selectedDocType}!` });
      await onSheetsChanged();
      const newId = res?.sheet_id || res?.id;
      if (newId && onSelectSheet) {
        onSelectSheet(newId);
      }
      setTimeout(() => setUploadMessage(null), 3000);
    } catch (error) {
      console.error('Upload error:', error);
      setUploadMessage({ type: 'error', text: `Error: ${error.message}` });
      setTimeout(() => setUploadMessage(null), 5000);
    } finally {
      setUploading(false);
      e.target.value = null;
    }
  };

  return (
    <div className="sidebar">
      <div className="sidebar-header">
        <img src="/logo.png" alt="SheetX Logo" className="sidebar-logo" />
        <h1>SheetX</h1>
      </div>

      <div className="sidebar-section-label">Start a new sheet</div>
      
      <div className="sidebar-create-section">
        <div className="create-cards-grid">
          {/* Blank Sheet Card */}
          <button
            className="create-card"
            onClick={onCreateSheet}
            disabled={uploading || isCreating}
            title="Create a new blank sheet"
          >
            <div className="create-card-icon-wrapper">
              {isCreating ? (
                <div className="typing-indicator" style={{ transform: 'scale(0.8)' }}>
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                </div>
              ) : (
                <Plus size={22} />
              )}
            </div>
            <span className="create-card-label">Blank Sheet</span>
          </button>

          {/* Upload Card */}
          <button
            className="create-card"
            onClick={handleUploadClick}
            disabled={uploading}
            title="Upload spreadsheet, pdf, or image"
          >
            <div className="create-card-icon-wrapper">
              {uploading ? (
                <div className="typing-indicator" style={{ transform: 'scale(0.8)' }}>
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                  <div className="typing-dot" style={{ background: 'var(--color-accent)' }} />
                </div>
              ) : (
                <Upload size={20} />
              )}
            </div>
            <span className="create-card-label">{uploading ? 'Uploading...' : 'Upload File'}</span>
          </button>
        </div>

        {/* Upload configuration section */}
        <div className="upload-config-box">
          <div className="config-field-vertical">
            <span className="config-label">Doc Type:</span>
            <div className="doc-type-segment-control">
              {DOC_TYPES.map((type) => {
                const Icon = type.icon;
                return (
                  <button
                    key={type.id}
                    type="button"
                    className={`doc-type-segment-option ${selectedDocType === type.id ? 'selected' : ''}`}
                    onClick={() => setSelectedDocType(type.id)}
                    title={type.description}
                    disabled={uploading}
                  >
                    <Icon size={12} />
                    <span>{type.label.split(' ')[0]}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="config-field header-rows-field">
            <span className="config-label">Header Rows (1-2):</span>
            <input
              type="text"
              value={headerRows}
              onChange={(e) => {
                const val = e.target.value;
                if (val === '' || /^[12]$/.test(val)) {
                  setHeaderRows(val);
                }
              }}
              onBlur={() => {
                if (headerRows === '' || parseInt(headerRows) < 1) {
                  setHeaderRows(1);
                } else if (parseInt(headerRows) > 2) {
                  setHeaderRows(2);
                }
              }}
              disabled={uploading}
              className="header-rows-input"
              placeholder="1"
            />
          </div>
        </div>
      </div>

      <input
        ref={fileInputRef}
        type="file"
        accept=".xlsx,.xls,.pdf,image/*"
        onChange={handleFileUpload}
        disabled={uploading}
        style={{ display: 'none' }}
      />

      <div className="sidebar-section-label">Your Sheets</div>

      <div className="sidebar-list">
        {isLoading ? (
          <>
            {[1, 2, 3].map(i => (
              <div key={i} className="skeleton-row">
                <div className="skeleton skeleton-cell" style={{ width: '100%', height: 36 }}></div>
              </div>
            ))}
          </>
        ) : sheets.length === 0 ? (
          <div className="sidebar-list-empty">
            <Database size={32} />
            <p>No sheets yet</p>
            <p style={{ fontSize: 'var(--text-xs)', marginTop: 'var(--space-1)' }}>
              Upload an Excel file to get started
            </p>
          </div>
        ) : (() => {
          const privateSheets = sheets.filter((s) => !s.is_public);
          const publicSheets = sheets.filter((s) => s.is_public);

          const renderSheetItem = (sheet) => {
            const isPublic = Boolean(sheet.is_public);
            const canDelete = Boolean(user && sheet.owner_id && sheet.owner_id === user.id && !isPublic);
            return (
              <div
                key={sheet.id}
                className={`sheet-item ${activeSheetId === sheet.id ? 'active' : ''}`}
                onClick={() => onSelectSheet(sheet.id)}
                role="button"
                tabIndex={0}
              >
                <FileSpreadsheet size={16} />
                <span className="sheet-item-name">{sheet.file_name}</span>
                <span className="sheet-item-badge">{sheet.total_rows || 0}</span>
                {canDelete ? (
                  <button
                    type="button"
                    className="btn-icon sheet-item-delete"
                    onClick={(e) => handleDeleteSheet(e, sheet.id, sheet.file_name)}
                    title="Delete sheet"
                  >
                    <Trash2 size={14} />
                  </button>
                ) : (
                  <span className="sheet-item-lock" title="Public demo sheet — editable, cannot be deleted">
                    <Lock size={12} />
                  </span>
                )}
              </div>
            );
          };

          return (
            <>
              {user && privateSheets.length > 0 && (
                <div className="sidebar-group">
                  <div className="sidebar-group-label">
                    <Lock size={11} /> Private
                  </div>
                  {privateSheets.map(renderSheetItem)}
                </div>
              )}
              {publicSheets.length > 0 && (
                <div className="sidebar-group">
                  <div className="sidebar-group-label">
                    <Globe size={11} /> Public Demo
                  </div>
                  {publicSheets.map(renderSheetItem)}
                </div>
              )}
            </>
          );
        })()}
      </div>

      <div className="sidebar-auth-footer">
        {user ? (
          <div className="sidebar-auth-user">
            <div className="sidebar-auth-info">
              <span className="sidebar-auth-dot" />
              <span className="sidebar-auth-email" title={user.email}>{user.email}</span>
            </div>
            <button
              type="button"
              className="btn-icon sidebar-auth-logout"
              onClick={onLogout}
              title="Sign out"
            >
              <LogOut size={14} />
            </button>
          </div>
        ) : (
          <button type="button" className="sidebar-auth-signin-btn" onClick={onOpenAuth}>
            <LogIn size={14} />
            <span>Sign In / Sign Up</span>
          </button>
        )}
      </div>

      {uploadMessage && (
        <div className="sidebar-status-overlay">
          <div className={`upload-status ${uploadMessage.type}`}>
            {uploadMessage.text}
          </div>
        </div>
      )}
    </div>
  );
};

export default SheetSidebar;
