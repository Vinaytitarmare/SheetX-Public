import {
  FileSpreadsheet,
  PanelLeftClose,
  PanelRightClose,
  MessageSquare
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import './App.css';
import AuthModal from './components/AuthModal';
import ChatInterface from './components/ChatInterface';
import SheetSidebar from './components/SheetSidebar';
import SplashScreen from './components/SplashScreen';
import SpreadsheetView from './components/SpreadsheetView';
import WelcomeView from './components/WelcomeView';
import { authApi, sheetApi } from './lib/api';

const MIN_PANEL_WIDTH = 180;
const SIDEBAR_DEFAULT = 260;

function App() {
  const [sheets, setSheets] = useState([]);
  const [activeSheetId, setActiveSheetId] = useState(null);
  const [sheetsLoading, setSheetsLoading] = useState(true);
  const [messagesBySheet, setMessagesBySheet] = useState({});
  const [isProcessing, setIsProcessing] = useState(false);
  const [processingStatus, setProcessingStatus] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const [selectedContext, setSelectedContext] = useState(null);
  const [isCreating, setIsCreating] = useState(false);
  const [anomalies, setAnomalies] = useState({}); // { "row_index:col_key": { severity, message } }
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [user, setUser] = useState(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [showSplash, setShowSplash] = useState(true);

  // Panel widths & collapse
  const [sidebarWidth, setSidebarWidth] = useState(SIDEBAR_DEFAULT);
  const [chatWidthPercent, setChatWidthPercent] = useState(35);
  const [collapsed, setCollapsed] = useState({ sidebar: false, chat: true });

  const appRef = useRef(null);
  const dragging = useRef(null);

  // Fetch sheets
  const fetchSheets = useCallback(async () => {
    setSheetsLoading(true);
    try {
      const data = await sheetApi.getSheets();
      setSheets(data || []);
    } catch (err) {
      console.error('Error fetching sheets:', err);
    } finally {
      setSheetsLoading(false);
    }
  }, []);

  // Restore session silently via HttpOnly refresh cookie, then fetch sheets
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const restoredUser = await authApi.refresh();
      if (!cancelled) {
        setUser(restoredUser);
        await fetchSheets();
      }
    })();
    return () => { cancelled = true; };
  }, [fetchSheets]);

  const resetWorkspaceState = useCallback(() => {
    setActiveSheetId(null);
    setMessagesBySheet({});
    setSelectedContext(null);
    setAnomalies({});
    setRefreshKey((k) => k + 1);
  }, []);

  const handleAuthenticated = useCallback(async (authenticatedUser) => {
    setUser(authenticatedUser);
    resetWorkspaceState();
    await fetchSheets();
  }, [fetchSheets, resetWorkspaceState]);

  const handleLogout = useCallback(async () => {
    await authApi.logout();
    setUser(null);
    resetWorkspaceState();
    await fetchSheets();
  }, [fetchSheets, resetWorkspaceState]);

  // Reset analysis when sheet changes
  useEffect(() => {
    setAnomalies({});
    setSelectedContext(null);
  }, [activeSheetId]);

  const messages = activeSheetId ? (messagesBySheet[activeSheetId] || []) : [];

  const appendMessage = (sheetId, msg) => {
    setMessagesBySheet((prev) => ({
      ...prev,
      [sheetId]: [...(prev[sheetId] || []), msg],
    }));
  };

  const handleCreateSheet = async () => {
    setIsCreating(true);
    try {
      const newSheet = await sheetApi.createNewSheet();
      await fetchSheets();
      const newId = newSheet?.sheet_id || newSheet?.id;
      if (newId) setActiveSheetId(newId);
    } catch (err) {
      console.error('Failed to create blank sheet:', err);
      alert('Failed to create blank sheet: ' + err.message);
    } finally {
      setIsCreating(false);
    }
  };

  const handleSelectSheet = (sheetId) => {
    setActiveSheetId(sheetId);
  };

  const handleSendMessage = async (text, imageData = null) => {
    const trimmed = (text || '').trim();
    if ((!trimmed && !imageData) || !activeSheetId) return;

    const targetSheetId = activeSheetId;
    const priorHistory = (messagesBySheet[targetSheetId] || [])
      .slice(-10)
      .filter((m) => (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string' && m.content.trim())
      .map((m) => ({ role: m.role, content: m.content }));

    const userMsg = {
      id: Date.now().toString(),
      role: 'user',
      content: trimmed || '(Attached image)',
      image_data: imageData || undefined,
      timestamp: Date.now(),
    };
    appendMessage(targetSheetId, userMsg);
    setIsProcessing(true);
    setProcessingStatus('');

    const assistantMsgId = (Date.now() + 1).toString();
    let streamedText = '';
    let assistantInserted = false;

    const upsertAssistantMessage = (patch) => {
      setMessagesBySheet((prev) => {
        const list = prev[targetSheetId] || [];
        if (!assistantInserted) {
          assistantInserted = true;
          return {
            ...prev,
            [targetSheetId]: [
              ...list,
              { id: assistantMsgId, role: 'assistant', content: '', timestamp: Date.now(), ...patch },
            ],
          };
        }
        return {
          ...prev,
          [targetSheetId]: list.map((m) => (m.id === assistantMsgId ? { ...m, ...patch } : m)),
        };
      });
    };

    try {
      const response = await sheetApi.streamChatMessage(
        targetSheetId,
        trimmed,
        priorHistory,
        selectedContext,
        imageData,
        (evt) => {
          if (evt.type === 'token' && evt.text) {
            streamedText += evt.text;
            upsertAssistantMessage({ content: streamedText });
          } else if (evt.type === 'status' && evt.text) {
            setProcessingStatus(evt.text);
          }
        }
      );

      let chartData = null;
      let anomalyDict = {};
      let anomalyScanRan = false;

      if (response.details && Array.isArray(response.details)) {
        const toolWithChart = response.details.find((d) => d && d.chart);
        if (toolWithChart) {
          chartData = toolWithChart.chart;
        }
        response.details.forEach((detail) => {
          if (detail && Array.isArray(detail.anomalies)) {
            anomalyScanRan = true;
            detail.anomalies.forEach((anomaly) => {
              const key = `${anomaly.row_index}:${anomaly.column_key}`;
              anomalyDict[key] = {
                severity: anomaly.severity ? anomaly.severity.toLowerCase() : 'warning',
                message: anomaly.message
              };
            });
          }
        });
      }

      const hasAnomalies = Object.keys(anomalyDict).length > 0;
      const finalContent = response.reply || streamedText || '';

      upsertAssistantMessage({
        content: finalContent,
        anomalies: hasAnomalies ? anomalyDict : undefined,
        chart: chartData,
        details: response.details,
      });

      if (anomalyScanRan) {
        setAnomalies(anomalyDict);
      }

      const shouldRefresh = response.data_modified === true || (response.action_performed && response.data_modified !== false);
      if (shouldRefresh) {
        await fetchSheets();
        setRefreshKey((k) => k + 1);
      }

    } catch (err) {
      console.error('Failed to query sheet:', err);
      upsertAssistantMessage({
        content: `Sorry, I encountered an error: ${err.message || 'Please try again.'}`,
      });
    } finally {
      setIsProcessing(false);
      setProcessingStatus('');
    }
  };

  // Drag handlers
  const startDrag = (panel) => (e) => {
    dragging.current = panel;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
  };

  useEffect(() => {
    const handleMouseMove = (e) => {
      if (!dragging.current || !appRef.current) return;
      const appRect = appRef.current.getBoundingClientRect();

      if (dragging.current === 'sidebar') {
        const newWidth = Math.max(MIN_PANEL_WIDTH, Math.min(e.clientX - appRect.left, 500));
        setSidebarWidth(newWidth);
        if (collapsed.sidebar) setCollapsed((p) => ({ ...p, sidebar: false }));
      }

      if (dragging.current === 'chat') {
        const sideW = collapsed.sidebar ? 44 : sidebarWidth + 6;
        const mainLeft = appRect.left + sideW;
        const mainWidth = appRect.width - sideW;
        const chatPx = mainWidth - (e.clientX - mainLeft);
        const pct = Math.max(15, Math.min(85, (chatPx / mainWidth) * 100));
        setChatWidthPercent(pct);
        if (collapsed.chat) setCollapsed((p) => ({ ...p, chat: false }));
      }
    };

    const handleMouseUp = () => {
      if (dragging.current) {
        dragging.current = null;
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
      }
    };

    document.addEventListener('mousemove', handleMouseMove);
    document.addEventListener('mouseup', handleMouseUp);
    return () => {
      document.removeEventListener('mousemove', handleMouseMove);
      document.removeEventListener('mouseup', handleMouseUp);
    };
  }, [sidebarWidth, collapsed]);

  const toggle = (panel) => setCollapsed((prev) => ({ ...prev, [panel]: !prev[panel] }));

  const activeSheet = sheets.find((s) => s.id === activeSheetId) || null;

  return (
    <div className="app-layout" ref={appRef}>

      {/* ===== SIDEBAR ===== */}
      {collapsed.sidebar ? (
        <div className="collapsed-strip" onClick={() => toggle('sidebar')} title="Expand sidebar">
          <FileSpreadsheet size={18} />
          <span className="collapsed-strip-label">Sheets</span>
        </div>
      ) : (
        <>
          <div className="panel-sidebar" style={{ width: sidebarWidth, minWidth: sidebarWidth }}>
            <SheetSidebar
              sheets={sheets}
              activeSheetId={activeSheetId}
              onSelectSheet={handleSelectSheet}
              onSheetsChanged={fetchSheets}
              onCreateSheet={handleCreateSheet}
              isLoading={sheetsLoading}
              isCreating={isCreating}
              onCollapse={() => toggle('sidebar')}
              user={user}
              onOpenAuth={() => setAuthModalOpen(true)}
              onLogout={handleLogout}
            />
          </div>
          <div className="panel-divider" onMouseDown={startDrag('sidebar')}>
            <button className="collapse-toggle" onClick={() => toggle('sidebar')} title="Collapse sidebar">
              <PanelLeftClose size={14} />
            </button>
          </div>
        </>
      )}

      {/* ===== MAIN CONTENT ===== */}
      <div className="main-content">
        {!activeSheet ? (
          <div className="panel-spreadsheet" style={{ width: '100%' }}>
            <WelcomeView
              onCreateSheet={handleCreateSheet}
              onSheetsChanged={fetchSheets}
              onSelectSheet={handleSelectSheet}
              sheets={sheets}
              isCreating={isCreating}
            />
          </div>
        ) : (
          <>
            {/* --- SPREADSHEET PANEL --- */}
            <div
              className="panel-spreadsheet"
              style={{ width: collapsed.chat ? 'calc(100% - 44px)' : `${100 - chatWidthPercent}%` }}
            >
              <SpreadsheetView
                sheet={activeSheet}
                onCollapse={null}
                chatCollapsed={collapsed.chat}
                onToggleChat={() => toggle('chat')}
                refreshKey={refreshKey}
                onSelectionChange={setSelectedContext}
                anomalies={anomalies}
                onAnomaliesDetected={setAnomalies}
                isAnalyzing={isAnalyzing}
                onSheetModified={() => {
                  fetchSheets();
                  setRefreshKey((k) => k + 1);
                }}
              />
            </div>

            {collapsed.chat && (
              <div className="collapsed-strip collapsed-strip-right" onClick={() => toggle('chat')} title="Expand Chat">
                <MessageSquare size={18} />
                <span className="collapsed-strip-label">Chat</span>
              </div>
            )}

            {/* --- MIDDLE DIVIDER --- */}
            {!collapsed.chat && (
              <div className="panel-divider" onMouseDown={startDrag('chat')}>
                <div className="divider-handles">
                  <button className="collapse-toggle" onClick={() => toggle('chat')} title="Collapse chat">
                    <PanelRightClose size={14} />
                  </button>
                </div>
              </div>
            )}

            {/* --- CHAT PANEL --- */}
            {!collapsed.chat && (
              <div
                className="panel-chat"
                style={{ width: `${chatWidthPercent}%` }}
              >
                <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
                  <ChatInterface
                    messages={messages}
                    onSendMessage={handleSendMessage}
                    isProcessing={isProcessing}
                    processingStatus={processingStatus}
                    activeSheet={activeSheet}
                    selectedContext={selectedContext}
                    onClearSelection={() => setSelectedContext(null)}
                    onCollapse={() => toggle('chat')}
                    onSheetModified={() => {
                      fetchSheets();
                      setRefreshKey((k) => k + 1);
                    }}
                  />
                </div>
              </div>
            )}
          </>
        )}
      </div>

      <AuthModal
        isOpen={authModalOpen}
        onClose={() => setAuthModalOpen(false)}
        onAuthenticated={handleAuthenticated}
      />

      {showSplash && (
        <SplashScreen durationMs={3000} onFinish={() => setShowSplash(false)} />
      )}
    </div>
  );
}

export default App;
