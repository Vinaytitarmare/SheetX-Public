import { Activity, FileSpreadsheet, MessageSquare, Plus, Sparkles, Table, Upload } from 'lucide-react';
import { useRef, useState } from 'react';
import { sheetApi } from '../lib/api';

const WelcomeView = ({ onCreateSheet, onSheetsChanged, onSelectSheet, sheets = [], isCreating }) => {
  const [uploading, setUploading] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const fileInputRef = useRef(null);

  const handleUploadClick = () => {
    fileInputRef.current?.click();
  };

  const handleFileUpload = async (file) => {
    if (!file) return;
    setUploading(true);
    try {
      const isPdf = file.name.toLowerCase().endsWith('.pdf');
      const isImage = /\.(jpe?g|png|webp)$/i.test(file.name);

      let newSheet;
      if (isPdf || isImage) {
        // Default to ultra-accuracy converter for pdf/image on welcome screen
        newSheet = await sheetApi.convertPdf(file);
      } else {
        newSheet = await sheetApi.uploadSheet(file, 1);
      }
      
      if (onSheetsChanged) await onSheetsChanged();
      const newId = newSheet?.sheet_id || newSheet?.id;
      if (newId && onSelectSheet) {
        onSelectSheet(newId);
      }
    } catch (error) {
      console.error('Welcome upload error:', error);
      alert('Upload failed: ' + error.message);
    } finally {
      setUploading(false);
    }
  };

  const onFileChange = (e) => {
    const file = e.target.files[0];
    handleFileUpload(file);
  };

  const handleDrag = (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.type === "dragenter" || e.type === "dragover") {
      setDragActive(true);
    } else if (e.type === "dragleave") {
      setDragActive(false);
    }
  };

  const handleDrop = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFileUpload(e.dataTransfer.files[0]);
    }
  };

  const recentSheets = sheets.slice(0, 3);

  return (
    <div className="welcome-container">
      <div className="welcome-content">
        {/* Header Block */}
        <div className="welcome-header">
          <div className="welcome-logo-badge">
            <img src="/logo.png" alt="SheetX Logo" className="welcome-logo" />
          </div>
          <h1 className="welcome-title">Welcome to <span className="text-gradient">SheetX</span></h1>
          <p className="welcome-subtitle">
            The next-generation AI spreadsheet copilot. Clean anomalies, chat with your datasets, and convert documents with ultra-accuracy.
          </p>
        </div>

        {/* Quick Action Grid */}
        <div className="welcome-actions-grid">
          {/* Action Card: Blank Sheet */}
          <div className="welcome-action-card hover-lift">
            <div className="action-card-icon-wrapper green-bg">
              <Plus size={20} />
            </div>
            <h3>New Blank Sheet</h3>
            <p>Create a fresh, empty workspace with a standard spreadsheet layout.</p>
            <button 
              className="btn btn-primary welcome-action-btn"
              onClick={onCreateSheet}
              disabled={isCreating || uploading}
            >
              {isCreating ? 'Creating...' : 'Create Blank'}
            </button>
          </div>

          {/* Action Card: Upload/Drag File */}
          <div 
            className={`welcome-action-card drag-drop-zone hover-lift ${dragActive ? 'drag-active' : ''} ${uploading ? 'uploading' : ''}`}
            onDragEnter={handleDrag}
            onDragOver={handleDrag}
            onDragLeave={handleDrag}
            onDrop={handleDrop}
          >
            <div className="action-card-icon-wrapper accent-bg">
              <Upload size={20} />
            </div>
            <h3>Upload Dataset</h3>
            <p>Drag and drop or select Excel (.xlsx, .xls), PDF, or image tables.</p>
            <button 
              className="btn btn-secondary welcome-action-btn"
              onClick={handleUploadClick}
              disabled={isCreating || uploading}
            >
              {uploading ? 'Processing...' : 'Choose File'}
            </button>
            <input 
              ref={fileInputRef}
              type="file"
              style={{ display: 'none' }}
              accept=".xlsx,.xls,.pdf,image/*"
              onChange={onFileChange}
            />
          </div>
        </div>

        {/* Recent Sheets List (if any exist) */}
        {recentSheets.length > 0 && (
          <div className="welcome-recents">
            <h4>Jump Back In</h4>
            <div className="recent-sheets-list">
              {recentSheets.map((s) => (
                <button
                  key={s.id}
                  className="recent-sheet-item"
                  onClick={() => onSelectSheet(s.id)}
                >
                  <Table size={14} className="recent-icon" />
                  <span className="recent-name">{s.file_name}</span>
                  <span className="recent-rows">{s.total_rows ?? s.rows_count ?? 0} rows</span>
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Feature Highlights section */}
        <div className="welcome-features">
          <h4>Powerful Features at a Glance</h4>
          <div className="welcome-features-grid">
            <div className="feature-item">
              <Sparkles size={16} className="feature-icon green" />
              <div>
                <h5>Ultra-Accurate PDF/Image Conversion</h5>
                <p>Convert documents, reports, and gazette tables into fully editable grid rows.</p>
              </div>
            </div>
            <div className="feature-item">
              <MessageSquare size={16} className="feature-icon green" />
              <div>
                <h5>Natural Language AI Chat</h5>
                <p>Edit cells, apply custom formulas, and ask analytical questions using simple prompts.</p>
              </div>
            </div>
            <div className="feature-item">
              <Activity size={16} className="feature-icon green" />
              <div>
                <h5>Automated Anomaly Detection</h5>
                <p>Spot missing cells, formatting mistakes, and out-of-bound outliers instantly.</p>
              </div>
            </div>
            <div className="feature-item">
              <Sparkles size={16} className="feature-icon green" />
              <div>
                <h5>Forensic Auditing & Data Cleansing</h5>
                <p>Standardize dates, clean messy currency fields, and trim whitespaces instantly using /cleanse.</p>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default WelcomeView;
