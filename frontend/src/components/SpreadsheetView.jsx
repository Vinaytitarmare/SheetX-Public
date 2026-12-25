import { saveAs } from 'file-saver';
import jsPDF from 'jspdf';
import autoTable from 'jspdf-autotable';
import { Activity, Download, File, FileSpreadsheet, FileText, PanelRightClose, MessageSquare, Plus, RefreshCw, ShieldCheck, Sparkles, Table, ZoomIn, ZoomOut } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import * as XLSX from 'xlsx';
import { sheetApi } from '../lib/api';

const getExcelColumnLabel = (index) => {
  let label = '';
  let temp = index;
  while (temp >= 0) {
    label = String.fromCharCode((temp % 26) + 65) + label;
    temp = Math.floor(temp / 26) - 1;
  }
  return label;
};

const SpreadsheetView = ({ sheet, onCollapse, chatCollapsed, onToggleChat, refreshKey, onSelectionChange, anomalies = {}, onAnomaliesDetected, onSheetModified, isAnalyzing }) => {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [colWidths, setColWidths] = useState({});
  const [showExportMenu, setShowExportMenu] = useState(false);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleValue, setTitleValue] = useState("");
  const [editingHeader, setEditingHeader] = useState(null); // { key: 'col_0', value: 'Name' }
  const [editingCell, setEditingCell] = useState(null);
  const [selection, setSelection] = useState({ start: null, end: null, isSelecting: false });
  const [contextMenu, setContextMenu] = useState({ visible: false, x: 0, y: 0, type: '', index: null, key: '' });
  const [zoom, setZoom] = useState(100);

  // Compute padded/virtual columns and rows
  const baseColumns = sheet?.columns_schema?.filter(Boolean) || [];
  const MIN_COLS = 12;
  const displayColumns = [...baseColumns];
  if (sheet && displayColumns.length < MIN_COLS) {
    for (let i = displayColumns.length; i < MIN_COLS; i++) {
      displayColumns.push({
        key: `virtual_col_${i}`,
        name: getExcelColumnLabel(i),
        isVirtual: true
      });
    }
  }

  const MIN_ROWS = 25;
  const displayRows = [...rows];
  if (sheet && displayRows.length < MIN_ROWS) {
    for (let i = displayRows.length; i < MIN_ROWS; i++) {
      displayRows.push({
        id: `virtual_row_${i}`,
        row_index: i,
        row_data: {},
        isVirtual: true
      });
    }
  }

  const handleZoom = (amount) => {
    setZoom((prev) => Math.max(50, Math.min(150, prev + amount)));
  };
  const exportRef = useRef(null);
  const contextMenuRef = useRef(null);
  const tableRef = useRef(null);
  const prevSheetIdRef = useRef(null);

  useEffect(() => {
    if (sheet) {
      const sheetChanged = prevSheetIdRef.current !== sheet.id;
      prevSheetIdRef.current = sheet.id;
      setTitleValue(sheet.file_name || "");

      if (sheetChanged) {
        fetchRows(sheet.id);
        setColWidths({});
        setEditingCell(null);
        setEditingTitle(false);
        setEditingHeader(null);
        setContextMenu({ visible: false, x: 0, y: 0, type: '', index: null, key: '' });
        setSelection({ start: null, end: null, isSelecting: false });
        if (onSelectionChange) onSelectionChange(null);
      } else {
        fetchRowsSilent(sheet.id);
      }
    } else {
      prevSheetIdRef.current = null;
      setRows([]);
    }
  }, [sheet?.id, sheet?.file_name, refreshKey]);

  // Selection mouseup listeners
  useEffect(() => {
    const handleMouseUp = () => {
      setSelection(prev => {
        if (prev.isSelecting) {
          return { ...prev, isSelecting: false };
        }
        return prev;
      });
    };
    document.addEventListener('mouseup', handleMouseUp);
    return () => document.removeEventListener('mouseup', handleMouseUp);
  }, []);

  // Compute selection content and fire callback
  useEffect(() => {
    if (!selection.isSelecting && selection.start && selection.end && onSelectionChange) {
      const minRow = Math.min(selection.start.rowIndex, selection.end.rowIndex);
      const maxRow = Math.max(selection.start.rowIndex, selection.end.rowIndex);
      const minCol = Math.min(selection.start.colIndex, selection.end.colIndex);
      const maxCol = Math.max(selection.start.colIndex, selection.end.colIndex);

      const selectedData = [];
      const columns = sheet?.columns_schema?.filter(Boolean) || [];

      for (let r = minRow; r <= maxRow; r++) {
        if (!rows[r]) continue;
        const rowObj = rows[r];
        let rd = rowObj.row_data;
        if (typeof rd === 'string') try { rd = JSON.parse(rd); } catch (e) { /* ignore */ }

        const rowSelection = { row_index: rowObj.row_index, data: {} };
        for (let c = minCol; c <= maxCol; c++) {
          const col = columns[c];
          if (col) {
            const key = col.key || col.name;
            rowSelection.data[col.name] = rd ? rd[key] : null;
          }
        }
        selectedData.push(rowSelection);
      }

      onSelectionChange(selectedData);
    }
  }, [selection.isSelecting, selection.start, selection.end, rows, sheet]);

  // Close export menu when clicking outside
  useEffect(() => {
    const handleClickOutside = (e) => {
      if (exportRef.current && !exportRef.current.contains(e.target)) {
        setShowExportMenu(false);
      }
      if (contextMenu.visible && contextMenuRef.current && !contextMenuRef.current.contains(e.target)) {
        setContextMenu(prev => ({ ...prev, visible: false }));
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, [contextMenu.visible]);

  const fetchRows = async (sheetId) => {
    setLoading(true);
    try {
      const data = await sheetApi.getSheetRows(sheetId);
      setRows(data || []);
    } catch (error) {
      console.error('Error fetching rows:', error);
    } finally {
      setLoading(false);
    }
  };

  const fetchRowsSilent = async (sheetId) => {
    try {
      const data = await sheetApi.getSheetRows(sheetId);
      setRows(data || []);
    } catch (error) {
      console.error('Error fetching rows silently:', error);
    }
  };

  // --- Export helpers ---
  const getExportData = () => {
    const columns = sheet.columns_schema?.filter(Boolean) || [];
    const headers = columns.map(col => col.name.replace(/@@/g, ' - '));
    const data = rows.map(row => {
      let rowData = row.row_data;
      if (typeof rowData === 'string') rowData = JSON.parse(rowData);
      return columns.map(col => {
        const val = rowData?.[col.key];
        return val !== undefined && val !== null ? String(val) : '';
      });
    });
    return { headers, data, columns };
  };

  const exportExcel = () => {
    const { headers, data } = getExportData();
    const wsData = [headers, ...data];
    const ws = XLSX.utils.aoa_to_sheet(wsData);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Sheet1');
    const buf = XLSX.write(wb, { bookType: 'xlsx', type: 'array' });
    const blob = new Blob([buf], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
    saveAs(blob, `${sheet.file_name.replace(/\.[^/.]+$/, '')}_export.xlsx`);
    setShowExportMenu(false);
  };

  const exportCSV = () => {
    const { headers, data } = getExportData();
    const csvContent = [
      headers.map(h => `"${h.replace(/"/g, '""')}"`).join(','),
      ...data.map(row => row.map(cell => `"${cell.replace(/"/g, '""')}"`).join(','))
    ].join('\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    saveAs(blob, `${sheet.file_name.replace(/\.[^/.]+$/, '')}_export.csv`);
    setShowExportMenu(false);
  };

  const exportPDF = () => {
    const { headers, data } = getExportData();
    const doc = new jsPDF({ orientation: headers.length > 5 ? 'landscape' : 'portrait' });
    doc.setFontSize(14);
    doc.text(sheet.file_name, 14, 15);
    doc.setFontSize(9);
    doc.setTextColor(100);
    doc.text(`${rows.length} rows · Exported ${new Date().toLocaleDateString()}`, 14, 22);
    autoTable(doc, {
      head: [headers],
      body: data,
      startY: 28,
      styles: { fontSize: 7, cellPadding: 2 },
      headStyles: { fillColor: [99, 102, 241], textColor: 255, fontStyle: 'bold' },
      alternateRowStyles: { fillColor: [245, 245, 250] },
    });
    doc.save(`${sheet.file_name.replace(/\.[^/.]+$/, '')}_export.pdf`);
    setShowExportMenu(false);
  };

  // --- UI Handlers ---
  const handleRowHeaderClick = (rowIndex) => {
    if (editingCell) return;
    setSelection({
      start: { rowIndex, colIndex: 0 },
      end: { rowIndex, colIndex: displayColumns.length - 1 },
      isSelecting: false
    });
  };

  const handleColHeaderClick = (colIndex) => {
    if (editingCell) return;
    setSelection({
      start: { rowIndex: 0, colIndex },
      end: { rowIndex: displayRows.length - 1, colIndex },
      isSelecting: false
    });
  };

  const handleContextMenu = (e, type, index, key = '') => {
    e.preventDefault();
    if (type === 'row' && displayRows[index]?.isVirtual) return;
    if (type === 'col' && displayColumns[index]?.isVirtual) return;

    setContextMenu({
      visible: true,
      x: e.pageX,
      y: e.pageY,
      type,
      index,
      key
    });

    // Auto-select the row or column that was right-clicked
    if (type === 'row') {
      handleRowHeaderClick(index);
    } else if (type === 'col') {
      handleColHeaderClick(index);
    }
  };

  const onContextMenuAction = async (action) => {
    if (!contextMenu.visible) return;
    if (contextMenu.type === 'row' && displayRows[contextMenu.index]?.isVirtual) return;
    if (contextMenu.type === 'col' && displayColumns[contextMenu.index]?.isVirtual) return;

    // Optimistic UI: don't show full page loading skeleton
    setContextMenu(prev => ({ ...prev, visible: false }));

    try {
      if (action === 'delete_row') {
        const targetRow = rows[contextMenu.index];
        if (!targetRow) return;
        const actualRowIndex = targetRow.row_index;
        // Optimistically remove the row
        setRows(prev => prev.filter((_, i) => i !== contextMenu.index));

        await sheetApi.deleteRow(sheet.id, actualRowIndex);
        if (onSheetModified) onSheetModified();
        else fetchRowsSilent(sheet.id); // sync up real row_index behind the scenes
      } else if (action === 'delete_col') {
        // Can't easily optimistic-delete column since schema comes from sheet prop
        await sheetApi.deleteColumn(sheet.id, contextMenu.key);
        if (onSheetModified) onSheetModified();
      } else if (action === 'clear_col') {
        // Optimistically clear the column data
        setRows(prev => prev.map(row => {
          let rd = row.row_data;
          if (typeof rd === 'string') {
            try { rd = JSON.parse(rd); } catch (e) { rd = {}; }
          } else {
            rd = { ...rd };
          }
          delete rd[contextMenu.key];
          return { ...row, row_data: rd };
        }));

        await sheetApi.clearColumn(sheet.id, contextMenu.key);
        fetchRowsSilent(sheet.id);
      }
    } catch (err) {
      console.error('Context menu action failed', err);
      alert('Action failed! Error: ' + err.message);
      // Revert optimistic by fetching if there was an error
      fetchRowsSilent(sheet.id);
    }
  };

  const handleCellMouseDown = (rowIndex, colIndex) => {
    if (editingCell) return;
    setSelection({
      start: { rowIndex, colIndex },
      end: { rowIndex, colIndex },
      isSelecting: true
    });
  };

  const handleCellMouseEnter = (rowIndex, colIndex) => {
    if (selection.isSelecting) {
      setSelection(prev => ({ ...prev, end: { rowIndex, colIndex } }));
    }
  };

  const handleCellDoubleClick = (rowIndex, colIndex, colKey, initialValue) => {
    if (displayRows[rowIndex]?.isVirtual || displayColumns[colIndex]?.isVirtual) return;
    setEditingCell({ rowIndex, colKey, value: initialValue !== undefined && initialValue !== null ? String(initialValue) : '' });
    setSelection({ start: null, end: null, isSelecting: false });
    if (onSelectionChange) onSelectionChange(null);
  };

  const handleTitleSave = async () => {
    setEditingTitle(false);
    const trimmed = titleValue.trim();
    if (!trimmed || trimmed === sheet.file_name) {
      setTitleValue(sheet.file_name);
      return;
    }

    const oldName = sheet.file_name;
    try {
      await sheetApi.renameSheet(sheet.id, trimmed);
      if (onSheetModified) onSheetModified();
    } catch (err) {
      console.error("Failed to rename sheet", err);
      setTitleValue(oldName);
      alert('Failed to rename sheet: ' + err.message);
    }
  };

  const handleHeaderSave = async (colKey) => {
    if (!editingHeader) return;
    const newValue = editingHeader.value.trim();
    setEditingHeader(null);

    const colObj = sheet.columns_schema.find(c => c.key === colKey);
    if (!colObj || !newValue || newValue === colObj.name) return;

    try {
      await sheetApi.renameColumn(sheet.id, colKey, newValue);
      if (onSheetModified) onSheetModified();
    } catch (err) {
      console.error("Failed to rename column", err);
      alert('Failed to rename column: ' + err.message);
    }
  };

  const saveCellEdit = async () => {
    if (!editingCell) return;
    const { rowIndex, colKey, value } = editingCell;
    const actualRowIndex = rows[rowIndex].row_index;
    setEditingCell(null);

    // Optimistic update using functional state to prevent stale closures
    setRows(prevRows => {
      const newRows = [...prevRows];
      let rd = newRows[rowIndex].row_data;
      if (typeof rd === 'string') {
        try { rd = JSON.parse(rd); } catch (e) { rd = {}; }
      } else {
        rd = { ...rd }; // Ensure new reference
      }

      rd[colKey] = value;
      newRows[rowIndex] = { ...newRows[rowIndex], row_data: rd };
      return newRows;
    });

    // Clear anomaly for this cell since it has been modified
    if (onAnomaliesDetected) {
      const anomalyKey = `${actualRowIndex}:${colKey}`;
      onAnomaliesDetected(prev => {
        const next = { ...prev };
        delete next[anomalyKey];
        return next;
      });
    }

    try {
      await sheetApi.updateCell(sheet.id, actualRowIndex, colKey, value);
    } catch (err) {
      console.error("Failed to save cell", err);
      // Re-fetch on error to ensure sync
      fetchRows(sheet.id);
    }
  };

  const handleCellKeyDown = (e) => {
    if (e.key === 'Enter') saveCellEdit();
    if (e.key === 'Escape') setEditingCell(null);
  };

  const handleAddRow = async () => {
    try {
      await sheetApi.addRow(sheet.id);
      fetchRowsSilent(sheet.id);
      if (onSheetModified) onSheetModified();
    } catch (err) {
      console.error(err);
      alert('Error adding row');
    }
  };

  const handleAddColumn = async () => {
    try {
      await sheetApi.addColumn(sheet.id);
      if (onSheetModified) onSheetModified();
    } catch (err) {
      console.error(err);
      alert('Error adding column');
    }
  };

  const isSelected = (r, c) => {
    if (!selection.start || !selection.end) return false;
    const minRow = Math.min(selection.start.rowIndex, selection.end.rowIndex);
    const maxRow = Math.max(selection.start.rowIndex, selection.end.rowIndex);
    const minCol = Math.min(selection.start.colIndex, selection.end.colIndex);
    const maxCol = Math.max(selection.start.colIndex, selection.end.colIndex);
    return r >= minRow && r <= maxRow && c >= minCol && c <= maxCol;
  };

  const handleMouseDown = (e, colIndex) => {
    const startX = e.pageX;
    const startWidth = colWidths[colIndex] || 120;

    const onMouseMove = (moveEvent) => {
      const newWidth = Math.max(60, startWidth + (moveEvent.pageX - startX));
      setColWidths((prev) => ({ ...prev, [colIndex]: newWidth }));
    };

    const onMouseUp = () => {
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
    };

    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
  };

  // No sheet selected
  if (!sheet) {
    return (
      <div className="spreadsheet-panel">
        <div className="spreadsheet-empty">
          <Table size={56} />
          <h3>No Sheet Selected</h3>
          <p>Select a sheet from the sidebar or upload a new Excel file</p>
        </div>
      </div>
    );
  }

  const columns = sheet.columns_schema?.filter(Boolean) || [];
  const hasMultiRow = columns.some(col => col?.name?.includes('@@'));

  return (
    <div className="spreadsheet-panel">
      {/* Context Menu */}
      {contextMenu.visible && (
        <div className="context-menu" ref={contextMenuRef} style={{ left: contextMenu.x, top: contextMenu.y }}>
          {contextMenu.type === 'row' && (
            <button className="context-menu-item" onClick={() => onContextMenuAction('delete_row')}>
              Delete Row
            </button>
          )}
          {contextMenu.type === 'col' && (
            <>
              <button className="context-menu-item" onClick={() => onContextMenuAction('clear_col')}>
                Clear Column
              </button>
              <button className="context-menu-item" onClick={() => onContextMenuAction('delete_col')}>
                Delete Column {contextMenu.key}
              </button>
            </>
          )}
        </div>
      )}

      {/* Header */}
      <div className="spreadsheet-header">
        <div className="spreadsheet-header-left">
          <Table size={20} />
          {editingTitle ? (
            <input
              autoFocus
              className="title-edit-input"
              value={titleValue}
              onChange={(e) => setTitleValue(e.target.value)}
              onBlur={handleTitleSave}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleTitleSave();
                if (e.key === 'Escape') {
                  setEditingTitle(false);
                  setTitleValue(sheet.file_name);
                }
              }}
              style={{
                fontSize: '1.25rem',
                fontWeight: '600',
                fontFamily: 'inherit',
                background: 'var(--color-bg-base)',
                color: 'var(--color-text-primary)',
                border: '1px solid var(--color-border-strong)',
                borderRadius: 'var(--radius-sm)',
                padding: '2px 8px',
                outline: 'none',
              }}
            />
          ) : (
            <h2
              onDoubleClick={() => setEditingTitle(true)}
              title="Double click to rename"
              style={{ cursor: 'text' }}
            >
              {sheet.file_name}
            </h2>
          )}
          <span className="spreadsheet-badge" style={{ marginRight: '8px' }}>
            {rows.length} {rows.length === 1 ? 'row' : 'rows'}
          </span>
          <button
            onClick={() => fetchRows(sheet.id)}
            title="Refresh Sheet"
            style={{
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              color: 'var(--color-text-muted)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '4px',
              borderRadius: 'var(--radius-sm)',
              marginRight: '4px'
            }}
            onMouseEnter={(e) => { e.currentTarget.style.color = 'var(--color-text-primary)'; e.currentTarget.style.background = 'var(--color-bg-elevated)'; }}
            onMouseLeave={(e) => { e.currentTarget.style.color = 'var(--color-text-muted)'; e.currentTarget.style.background = 'transparent'; }}
          >
            <RefreshCw size={14} />
          </button>
          
          {/* Zoom Controls */}
          <div className="zoom-container" style={{ display: 'flex', alignItems: 'center', gap: '2px', paddingLeft: '8px', borderLeft: '1px solid var(--color-border)', height: '16px', marginLeft: '4px' }}>
            <button
              onClick={() => handleZoom(-10)}
              title="Zoom Out"
              className="zoom-btn"
            >
              <ZoomOut size={12} />
            </button>
            <span className="zoom-text" style={{ fontSize: '11px', minWidth: '32px', textAlign: 'center', color: 'var(--color-text-muted)', userSelect: 'none' }}>
              {zoom}%
            </span>
            <button
              onClick={() => handleZoom(10)}
              title="Zoom In"
              className="zoom-btn"
            >
              <ZoomIn size={12} />
            </button>
          </div>

          {/* Analysis now triggered via Chat */}
        </div>
        <div className="spreadsheet-header-right">
          {chatCollapsed && (
            <button
              className="btn btn-secondary chat-toggle-header-btn"
              onClick={onToggleChat}
              title="Open Chat Panel"
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
                padding: '6px 12px',
                borderColor: 'var(--color-accent)',
                color: 'var(--color-accent)',
                backgroundColor: 'var(--color-accent-subtle)',
                fontSize: 'var(--text-xs)',
                fontWeight: '600',
                borderRadius: 'var(--radius-md)',
                marginRight: '8px',
                cursor: 'pointer'
              }}
            >
              <MessageSquare size={14} />
              <span>Chat</span>
            </button>
          )}

          {/* Export dropdown */}
          <div className="export-dropdown" ref={exportRef}>
            <button
              className="btn btn-secondary export-btn"
              onClick={() => setShowExportMenu(!showExportMenu)}
              disabled={rows.length === 0}
              title="Download sheet"
            >
              <Download size={15} />
              <span>Export</span>
            </button>
            {showExportMenu && (
              <div className="export-menu">
                <button className="export-menu-item" onClick={exportExcel}>
                  <FileSpreadsheet size={16} />
                  <div>
                    <span className="export-label">Excel (.xlsx)</span>
                    <span className="export-desc">Spreadsheet format</span>
                  </div>
                </button>
                <button className="export-menu-item" onClick={exportCSV}>
                  <FileText size={16} />
                  <div>
                    <span className="export-label">CSV (.csv)</span>
                    <span className="export-desc">Comma-separated values</span>
                  </div>
                </button>
                <button className="export-menu-item" onClick={exportPDF}>
                  <File size={16} />
                  <div>
                    <span className="export-label">PDF (.pdf)</span>
                    <span className="export-desc">Document format</span>
                  </div>
                </button>
              </div>
            )}
          </div>
          {onCollapse && (
            <button className="header-collapse-btn" onClick={onCollapse} title="Collapse spreadsheet">
              <PanelRightClose size={16} />
            </button>
          )}
        </div>
      </div>

      {/* Table */}
      <div className="spreadsheet-body">
        <div className="spreadsheet-table-wrapper">
          {loading ? (
            <TableSkeleton columnCount={Math.min(displayColumns.length, 6)} />
          ) : (
            <div className={`spreadsheet-table-scroll ${isAnalyzing ? 'scanning-container' : ''}`} style={{ zoom: `${zoom}%` }}>
              {isAnalyzing && (
                <>
                  <div className="scanning-bar" />
                  <div className="scanning-pulse" />
                </>
              )}
              <table className="spreadsheet-table" ref={tableRef}>
                <thead>
                  {renderHeaders({
                    columns: displayColumns,
                    hasMultiRow,
                    colWidths,
                    handleMouseDown,
                    onHeaderClick: handleColHeaderClick,
                    onHeaderContextMenu: (e, colKey, index) => handleContextMenu(e, 'col', index, colKey),
                    onAddColumn: handleAddColumn,
                    editingHeader,
                    setEditingHeader,
                    handleHeaderSave
                  })}
                </thead>
                <tbody>
                  {displayRows.map((rowObj, rowIndex) => {
                    let rowData = {};
                    if (rowObj?.row_data) {
                      if (typeof rowObj.row_data === 'string') {
                        try { rowData = JSON.parse(rowObj.row_data); } catch (e) { }
                      } else {
                        rowData = rowObj.row_data;
                      }
                    }

                    return (
                      <tr key={rowObj.id ?? `virtual_row_${rowIndex}`}>
                        <td
                          className="row-num-cell cursor-pointer"
                          onClick={() => handleRowHeaderClick(rowIndex)}
                          onContextMenu={(e) => handleContextMenu(e, 'row', rowIndex)}
                        >
                          {rowIndex + 1}
                        </td>
                        {displayColumns.map((col, index) => {
                          const dataKey = col.key || col.name;
                          const cellValue = rowData ? rowData[dataKey] : undefined;
                          const isEditing = editingCell?.rowIndex === rowIndex && editingCell?.colKey === dataKey;
                          const cellSelected = isSelected(rowIndex, index);
                          const anomalyKey = rowObj.isVirtual ? '' : `${rowObj.row_index}:${dataKey}`;
                          const anomaly = anomalyKey ? anomalies[anomalyKey] : null;

                          return (
                            <td
                              key={index}
                              className={`${cellSelected ? 'cell-selected' : ''} ${anomaly ? `anomaly-${anomaly.severity}` : ''}`}
                              onMouseDown={() => handleCellMouseDown(rowIndex, index)}
                              onMouseEnter={() => handleCellMouseEnter(rowIndex, index)}
                              onDoubleClick={() => handleCellDoubleClick(rowIndex, index, dataKey, cellValue)}
                              title={anomaly ? anomaly.message : undefined}
                              style={{
                                width: colWidths[index] || 120,
                                minWidth: colWidths[index] || 120,
                                maxWidth: colWidths[index] || 200,
                                backgroundColor: anomaly ? ((anomaly.severity === 'critical' || anomaly.severity === 'error') ? 'rgba(239, 68, 68, 0.15)' : 'rgba(245, 158, 11, 0.15)') : undefined,
                                border: anomaly ? ((anomaly.severity === 'critical' || anomaly.severity === 'error') ? '1px solid rgba(239, 68, 68, 0.3)' : '1px solid rgba(245, 158, 11, 0.3)') : undefined
                              }}
                            >
                              {isEditing ? (
                                <input
                                  autoFocus
                                  className="cell-edit-input"
                                  value={editingCell.value}
                                  onChange={e => setEditingCell({ ...editingCell, value: e.target.value })}
                                  onBlur={saveCellEdit}
                                  onKeyDown={handleCellKeyDown}
                                />
                              ) : (
                                cellValue !== undefined && cellValue !== null ? String(cellValue) : ''
                              )}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
                  {rows.length >= 0 && (
                    <tr className="add-row-btn-row">
                      <td
                        className="row-num-cell cursor-pointer"
                        onClick={handleAddRow}
                        title="Add row at the end"
                        style={{ textAlign: 'center' }}
                      >
                        <Plus size={14} style={{ opacity: 0.6 }} />
                      </td>
                      <td colSpan={displayColumns.length} style={{ border: 'none' }}></td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

/* Render table headers — handles single-row and multi-row (@@) headers */
function renderHeaders({
  columns,
  hasMultiRow,
  colWidths,
  handleMouseDown,
  onHeaderClick,
  onHeaderContextMenu,
  onAddColumn,
  editingHeader,
  setEditingHeader,
  handleHeaderSave
}) {
  if (!hasMultiRow) {
    return (
      <tr>
        <th className="row-num-header">#</th>
        {columns.map((col, index) => {
          const isEditing = editingHeader?.key === col.key;
          return (
            <th
              key={index}
              style={{ width: colWidths[index] || 120, minWidth: colWidths[index] || 120, cursor: 'pointer' }}
              onClick={() => {
                if (!isEditing && onHeaderClick) onHeaderClick(index);
              }}
              onDoubleClick={(e) => {
                e.stopPropagation();
                setEditingHeader({ key: col.key, value: col.name });
              }}
              onContextMenu={(e) => {
                if (!isEditing && onHeaderContextMenu) onHeaderContextMenu(e, col.key, index);
              }}
              title="Double click to rename column"
            >
              <div className="th-content">
                {isEditing ? (
                  <input
                    autoFocus
                    className="cell-edit-input" // Reusing same styling as cell edits
                    value={editingHeader.value}
                    onChange={(e) => setEditingHeader({ ...editingHeader, value: e.target.value })}
                    onBlur={() => handleHeaderSave(col.key)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') handleHeaderSave(col.key);
                      if (e.key === 'Escape') setEditingHeader(null);
                    }}
                    onClick={(e) => e.stopPropagation()} // Prevent triggering column select
                    style={{ fontWeight: '500', textAlign: 'center' }}
                  />
                ) : (
                  col.name
                )}
                <div className="col-resizer" onMouseDown={(e) => { e.stopPropagation(); handleMouseDown(e, index); }} />
              </div>
            </th>
          );
        })}
        <th className="add-col-header" style={{ width: 40, minWidth: 40, cursor: 'pointer', textAlign: 'center', alignContent: 'center' }} onClick={onAddColumn} title="Add column at the end">
          <Plus size={14} style={{ opacity: 0.6, marginTop: '2px' }} />
        </th>
      </tr>
    );
  }

  // Multi-row headers
  const headerGroups = [];
  let lastGroup = null;

  columns.forEach((col, index) => {
    const parts = col.name.split('@@');
    const parent = parts[0];
    const child = parts[1];

    if (lastGroup && lastGroup.name === parent) {
      lastGroup.colSpan++;
      lastGroup.columns.push({ child, index });
    } else {
      lastGroup = { name: parent, colSpan: 1, columns: [{ child, index }] };
      headerGroups.push(lastGroup);
    }
  });

  return (
    <>
      <tr>
        <th className="row-num-header" rowSpan={2}>#</th>
        {headerGroups.map((group, i) => {
          const isMulti = group.columns.some(c => c.child);
          if (!isMulti) {
            return (
              <th key={i} colSpan={group.colSpan} rowSpan={2}>
                <div className="th-content" style={{ justifyContent: 'center' }}>
                  {group.name}
                  <div className="col-resizer" onMouseDown={(e) => handleMouseDown(e, group.columns[group.columns.length - 1].index)} />
                </div>
              </th>
            );
          }
          return (
            <th key={i} colSpan={group.colSpan} style={{ borderBottom: '1px solid var(--color-border-strong)' }}>
              {group.name}
            </th>
          );
        })}
        <th className="add-col-header" style={{ width: 40, minWidth: 40, cursor: 'pointer', textAlign: 'center', alignContent: 'center' }} onClick={onAddColumn} title="Add column at the end" rowSpan={2}>
          <Plus size={14} style={{ opacity: 0.6, marginTop: '2px' }} />
        </th>
      </tr>
      <tr>
        {headerGroups.map((group) => {
          const isMulti = group.columns.some(c => c.child);
          if (!isMulti) return null;
          return group.columns.map((col, j) => (
            <th key={`${group.name}-${j}`} style={{ width: colWidths[col.index] || 120, minWidth: colWidths[col.index] || 120 }}>
              <div className="th-content">
                {col.child || ''}
                <div className="col-resizer" onMouseDown={(e) => handleMouseDown(e, col.index)} />
              </div>
            </th>
          ));
        })}
      </tr>
    </>
  );
}

/* Loading skeleton for the table */
function TableSkeleton({ columnCount }) {
  return (
    <div style={{ padding: 'var(--space-4)' }}>
      <div className="skeleton-row">
        {Array.from({ length: columnCount }).map((_, i) => (
          <div key={i} className="skeleton skeleton-cell" style={{ width: 100, height: 20 }} />
        ))}
      </div>
      {Array.from({ length: 5 }).map((_, i) => (
        <div key={i} className="skeleton-row">
          {Array.from({ length: columnCount }).map((_, j) => (
            <div key={j} className="skeleton skeleton-cell" style={{ width: 100, height: 14 }} />
          ))}
        </div>
      ))}
    </div>
  );
}

export default SpreadsheetView;
