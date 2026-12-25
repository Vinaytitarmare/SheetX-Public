import { 
  Bot, PanelLeftClose, Plus, Send, User, X, Edit2, PlusCircle, Trash2, 
  AlertTriangle, Type, Eraser, Sparkles, BarChart2, LineChart, TrendingUp, 
  PieChart, Download, Copy, Check 
} from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import DOMPurify from 'dompurify';
import { sheetApi } from '../lib/api';
import html2canvas from 'html2canvas';

const parseMarkdownToHtml = (text) => {
  if (!text) return '';

  // Escape HTML characters
  let html = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');

  // Code blocks: ```code```
  html = html.replace(/```([\s\S]*?)```/g, '<pre><code>$1</code></pre>');

  // Inline code: `code`
  html = html.replace(/`([^`\n]+?)`/g, '<code>$1</code>');

  // Bold: **text**
  html = html.replace(/\*\*([\s\S]+?)\*\*/g, '<strong>$1</strong>');

  // Italic: *text*
  html = html.replace(/\*([^\*\n]+?)\*/g, '<em>$1</em>');

  // Horizontal rules: ---
  html = html.replace(/^---$/gm, '<hr />');

  // Headings: ### Text, #### Text
  html = html.replace(/^(#{1,6})\s+(.+)$/gm, (match, hashes, title) => {
    const level = hashes.length;
    return `<h${level}>${title}</h${level}>`;
  });

  // Process lines to handle lists, code blocks, and paragraphs
  const lines = html.split('\n');
  let formattedLines = [];
  let listStack = [];
  let inPre = false;

  const closeLists = () => {
    while (listStack.length > 0) {
      formattedLines.push(`</${listStack.pop()}>`);
    }
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    if (trimmed.startsWith('<pre')) {
      closeLists();
      formattedLines.push(line);
      if (!trimmed.includes('</pre>')) {
        inPre = true;
      }
      continue;
    }

    if (inPre) {
      formattedLines.push(line);
      if (trimmed.includes('</pre>')) {
        inPre = false;
      }
      continue;
    }

    if (trimmed.startsWith('<h') || trimmed.startsWith('</pre') || trimmed.startsWith('<hr')) {
      closeLists();
      formattedLines.push(line);
      continue;
    }

    const ulMatch = line.match(/^(\s*)([\*\-])\s+(.+)$/);
    if (ulMatch) {
      if (listStack[listStack.length - 1] !== 'ul') {
        closeLists();
        formattedLines.push('<ul>');
        listStack.push('ul');
      }
      formattedLines.push(`<li>${ulMatch[3]}</li>`);
      continue;
    }

    const olMatch = line.match(/^(\s*)(\d+)\.\s+(.+)$/);
    if (olMatch) {
      if (listStack[listStack.length - 1] !== 'ol') {
        closeLists();
        formattedLines.push('<ol>');
        listStack.push('ol');
      }
      formattedLines.push(`<li>${olMatch[3]}</li>`);
      continue;
    }

    if (trimmed === '') {
      closeLists();
      formattedLines.push('<div class="spacer"></div>');
    } else {
      closeLists();
      formattedLines.push(`<p>${line}</p>`);
    }
  }

  closeLists();
  return DOMPurify.sanitize(formattedLines.join('\n'));
};


const SLASH_COMMANDS = [
  {
    name: '/edit',
    description: 'Modify or update cell values',
    example: '/edit Change John\'s age to 41',
    icon: Edit2
  },
  {
    name: '/add',
    description: 'Insert new rows or columns',
    example: '/add a new row with name Alice, age 25',
    icon: PlusCircle
  },
  {
    name: '/delete',
    description: 'Remove rows or columns',
    example: '/delete rows where status is inactive',
    icon: Trash2
  },
  {
    name: '/anomaly_detect',
    description: 'Scan sheet for errors/inconsistencies',
    example: '/anomaly_detect Find any mistakes in columns',
    icon: AlertTriangle
  },
  {
    name: '/rename',
    description: 'Rename a column or the sheet name',
    example: '/rename col_2 to Email',
    icon: Type
  },
  {
    name: '/clear',
    description: 'Empty all values in a column',
    example: '/clear col_3',
    icon: Eraser
  },
  {
    name: '/cleanse',
    description: 'Clean and format data in a column (text case, date format, currency, spaces)',
    example: '/cleanse whitespace for col_1',
    icon: Sparkles
  },
  {
    name: '/visualize',
    description: 'Generate interactive charts from columns',
    example: '/visualize bar chart for col_0 and col_1',
    icon: BarChart2
  },
  {
    name: '/formula',
    description: 'Apply standard or financial formulas (PMT, NPV, IRR) to a column',
    example: '/formula =PMT(col_1/12, col_2, -col_3) on col_4',
    icon: Sparkles
  }
];

const ChatInterface = ({
  messages,
  onSendMessage,
  isProcessing,
  processingStatus,
  activeSheet,
  selectedContext,
  onClearSelection,
  onCollapse,
  onSheetModified,
}) => {
  const activeSheetName = activeSheet?.file_name;
  const hasSelection = Array.isArray(selectedContext) && selectedContext.length > 0;
  const selectedRowCount = hasSelection ? selectedContext.length : 0;
  const [input, setInput] = useState('');
  const [attachedImage, setAttachedImage] = useState(null);
  const [modalImage, setModalImage] = useState(null);
  const scrollRef = useRef(null);
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);
  const [activeSuggestionIndex, setActiveSuggestionIndex] = useState(0);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  useEffect(() => {
    setActiveSuggestionIndex(0);
  }, [input]);

  const handleImageUpload = (e) => {
    const file = e.target.files[0];
    if (file) {
      const reader = new FileReader();
      reader.onloadend = () => {
        setAttachedImage(reader.result);
      };
      reader.readAsDataURL(file);
    }
  };

  const removeImage = () => {
    setAttachedImage(null);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleSubmit = (e) => {
    if (e) e.preventDefault();
    if ((input.trim() || attachedImage) && !isProcessing) {
      onSendMessage(input.trim(), attachedImage);
      setInput('');
      removeImage();
    }
  };

  const isSlash = input.startsWith('/');
  const hasSpace = input.includes(' ');
  const showSuggestions = isSlash && !hasSpace;

  const filterText = input.slice(1).toLowerCase();
  const filteredCommands = SLASH_COMMANDS.filter(cmd =>
    cmd.name.slice(1).toLowerCase().startsWith(filterText)
  );

  const selectCommand = (cmd) => {
    setInput(cmd.name + ' ');
    setActiveSuggestionIndex(0);
    setTimeout(() => {
      if (textareaRef.current) {
        textareaRef.current.focus();
      }
    }, 50);
  };

  const handleKeyDown = (e) => {
    if (showSuggestions && filteredCommands.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActiveSuggestionIndex((prevIndex) => (prevIndex + 1) % filteredCommands.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActiveSuggestionIndex((prevIndex) => (prevIndex - 1 + filteredCommands.length) % filteredCommands.length);
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        selectCommand(filteredCommands[activeSuggestionIndex]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setInput(input + ' ');
        return;
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  return (
    <div className="chat-panel">
      {/* Header */}
      <div className="chat-header">
        <div className="chat-header-left">
          <Bot size={20} />
          <h2>Chat</h2>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          {activeSheetName && (
            <div className="chat-active-sheet">
              <span className="label">Active:</span>
              <span className="name">{activeSheetName}</span>
            </div>
          )}
          {onCollapse && (
            <button className="header-collapse-btn" onClick={onCollapse} title="Collapse chat">
              <PanelLeftClose size={16} />
            </button>
          )}
        </div>
      </div>

      {/* Messages */}
      <div className="chat-messages" ref={scrollRef}>
        {messages.length === 0 ? (
          <div className="chat-empty">
            <Bot size={48} />
            <h3>Welcome to SheetX AI</h3>
            <p style={{ marginBottom: '16px' }}>
              Edit your sheets using natural language commands. Select a sheet and tell me what to change.
            </p>
            
            <div className="chat-quick-commands">
              <div className="quick-commands-title">Quick Commands</div>
              <div className="quick-commands-grid">
                {SLASH_COMMANDS.map((cmd) => {
                  const Icon = cmd.icon;
                  return (
                    <button
                      key={cmd.name}
                      type="button"
                      className="quick-command-btn"
                      onClick={() => selectCommand(cmd)}
                    >
                      <div className="quick-command-header">
                        <span className="quick-command-icon"><Icon size={14} /></span>
                        <span className="quick-command-name">{cmd.name}</span>
                      </div>
                      <span className="quick-command-desc">{cmd.description}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="chat-empty-tips" style={{ marginTop: '24px' }}>
              <div className="tips-title">Try these prompts:</div>
              <p>• "Show me a summary of this sheet"</p>
              <p>• "Change John's age to 41"</p>
              <p>• "Add a new row with name Alice, age 25"</p>
              <p>• "Delete all rows where status is inactive"</p>
            </div>
          </div>
        ) : (
          <div className="chat-messages-inner">
            {messages.map((message) => (
              <ChatMessageItem 
                key={message.id} 
                message={message} 
                onImageClick={setModalImage} 
                activeSheet={activeSheet}
                onSheetModified={onSheetModified}
              />
            ))}
            {isProcessing && <LoadingMessage status={processingStatus} />}
          </div>
        )}
      </div>

      {/* Input */}
      <div className="chat-input-area">
        {hasSelection && (
          <div className="chat-selection-bar" role="status">
            <span className="chat-selection-text">
              {selectedRowCount} {selectedRowCount === 1 ? 'row' : 'rows'} selected
            </span>
            {onClearSelection && (
              <button
                type="button"
                className="chat-selection-clear"
                onClick={onClearSelection}
                title="Clear selection"
                aria-label="Clear selection"
              >
                <X size={13} />
              </button>
            )}
          </div>
        )}
        {attachedImage && (
          <div className="chat-image-preview">
            <img src={attachedImage} alt="Attached preview" onClick={() => setModalImage(attachedImage)} />
            <button type="button" onClick={removeImage} className="remove-image-btn" title="Remove image">
              <X size={12} />
            </button>
          </div>
        )}
        <form className="chat-input-form" onSubmit={handleSubmit}>
          {showSuggestions && filteredCommands.length > 0 && (
            <div className="slash-suggestions">
              <div className="slash-suggestions-header">
                <span>Commands</span>
                <span>Use ↑↓ keys, Enter/Tab to select</span>
              </div>
              {filteredCommands.map((cmd, idx) => {
                const Icon = cmd.icon;
                return (
                  <button
                    key={cmd.name}
                    type="button"
                    className={`slash-suggestion-item ${idx === activeSuggestionIndex ? 'active' : ''}`}
                    onClick={() => selectCommand(cmd)}
                    onMouseEnter={() => setActiveSuggestionIndex(idx)}
                  >
                    <div className="slash-suggestion-left">
                      <Icon size={14} className="quick-command-icon" />
                      <span className="slash-suggestion-name">{cmd.name}</span>
                      <span className="slash-suggestion-description">{cmd.description}</span>
                    </div>
                    <span className="slash-suggestion-shortcut">Tab</span>
                  </button>
                );
              })}
            </div>
          )}

          <input 
            type="file" 
            accept="image/*" 
            ref={fileInputRef} 
            onChange={handleImageUpload} 
            style={{ display: 'none' }} 
          />
          <button 
            type="button" 
            className="chat-attach-btn" 
            onClick={() => fileInputRef.current?.click()}
            title="Attach image"
            disabled={isProcessing}
          >
            <Plus size={20} />
          </button>
          
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={
              hasSelection
                ? `Ask about the ${selectedRowCount} selected ${selectedRowCount === 1 ? 'row' : 'rows'} (default scope)...`
                : activeSheetName
                  ? `Edit "${activeSheetName.length > 15 ? activeSheetName.slice(0, 12) + '...' : activeSheetName}" — type a command (starts with /)...`
                  : 'Select a sheet first, then type a command...'
            }
            disabled={isProcessing}
          />
          <button
            type="submit"
            className="chat-send-btn"
            disabled={(!input.trim() && !attachedImage) || isProcessing}
          >
            <Send size={16} />
          </button>
        </form>
      </div>

      {/* Image Modal overlay */}
      {modalImage && (
        <div className="image-modal-overlay" onClick={() => setModalImage(null)}>
          <button className="image-modal-close" onClick={() => setModalImage(null)}>
            <X size={24} />
          </button>
          <img 
            src={modalImage} 
            alt="Enlarged preview" 
            className="image-modal-content" 
            onClick={(e) => e.stopPropagation()} 
          />
        </div>
      )}
    </div>
  );
};

/* Individual message bubble */
function ChatMessageItem({ message, onImageClick, activeSheet, onSheetModified }) {
  const isUser = message.role === 'user';

  // Extract any formulas in backticks or codeblocks
  const formulas = [];
  if (!isUser && message.content) {
    // Matches: ` =PMT(...) `
    const matches = [...message.content.matchAll(/`(=[^`]+)`/g)];
    matches.forEach(match => {
      const f = match[1].trim();
      if (!formulas.includes(f)) {
        formulas.push(f);
      }
    });

    // Matches multiline code blocks that start with =
    const codeBlockMatches = [...message.content.matchAll(/```(?:[a-zA-Z0-9_\-]+)?\n(=[^\n]+)\n[\s\S]*?```/g)];
    codeBlockMatches.forEach(match => {
      const f = match[1].trim();
      if (!formulas.includes(f)) {
        formulas.push(f);
      }
    });
  }

  return (
    <div className="chat-message animate-slide-up">
      <div className={`chat-message-avatar ${message.role}`}>
        {isUser ? <User size={16} /> : <Bot size={16} />}
      </div>
      <div className="chat-message-body">
        <div className="chat-message-meta">
          <span className="role">{isUser ? 'You' : 'Assistant'}</span>
          <span className="time">
            {message.timestamp
              ? new Date(message.timestamp).toLocaleTimeString([], {
                  hour: '2-digit',
                  minute: '2-digit',
                })
              : ''}
          </span>
        </div>
        <div className={`chat-message-content ${message.role}`}>
          {message.image_data && (
            <div style={{ marginBottom: '8px' }}>
              <img 
                src={message.image_data} 
                alt="User upload" 
                style={{ maxWidth: '100%', borderRadius: '4px', maxHeight: '150px', objectFit: 'contain', cursor: 'pointer' }} 
                onClick={() => onImageClick && onImageClick(message.image_data)}
              />
            </div>
          )}
          <div dangerouslySetInnerHTML={{ __html: parseMarkdownToHtml(message.content) }} />
          
          {/* Interactive Chart Component */}
          {message.chart && (
            <InteractiveChart chart={message.chart} />
          )}

          {/* Formula Copilot Cards */}
          {formulas.map((formula, idx) => (
            <FormulaCopilotBox 
              key={idx} 
              formula={formula} 
              activeSheet={activeSheet} 
              onSheetModified={onSheetModified} 
            />
          ))}
        </div>
      </div>
    </div>
  );
}

/* Typing dots indicator */
function LoadingMessage({ status }) {
  return (
    <div className="chat-message">
      <div className="chat-message-avatar assistant">
        <Bot size={16} />
      </div>
      <div className="chat-message-body">
        <div className="chat-message-meta">
          <span className="role">Assistant</span>
        </div>
        <div className="chat-message-content assistant">
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <div className="typing-indicator">
              <div className="typing-dot" />
              <div className="typing-dot" />
              <div className="typing-dot" />
            </div>
            {status && (
              <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-text-muted)' }}>
                {status}
              </span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/* SVG Chart rendering */
function InteractiveChart({ chart }) {
  const [chartType, setChartType] = useState(chart.type || 'bar');
  const chartRef = useRef(null);
  const uid = useId().replace(/:/g, '');

  const data = chart.data || [];
  if (data.length === 0) return null;

  const labels = data.map(d => String(d.x ?? ''));
  const values = data.map(d => Number(d.y) || 0);
  const maxVal = Math.max(...values, 1);
  const minVal = Math.min(...values, 0);
  const valRange = maxVal - minVal || 1;

  const downloadChart = async () => {
    if (!chartRef.current) return;
    try {
      const canvas = await html2canvas(chartRef.current, {
        backgroundColor: '#12131a',
        scale: 2
      });
      const link = document.createElement('a');
      link.download = `${chart.title || 'chart'}.png`;
      link.href = canvas.toDataURL();
      link.click();
    } catch (e) {
      console.error('Error downloading chart:', e);
    }
  };

  const width = 320;
  const height = 200;
  const paddingLeft = 40;
  const paddingBottom = 30;
  const paddingTop = 15;
  const paddingRight = 15;

  const chartWidth = width - paddingLeft - paddingRight;
  const chartHeight = height - paddingTop - paddingBottom;

  const getSvgCoordinates = (val, idx) => {
    const x = paddingLeft + (idx / Math.max(labels.length - 1, 1)) * chartWidth;
    const ratio = (val - minVal) / valRange;
    const y = height - paddingBottom - ratio * chartHeight;
    return { x, y };
  };

  let chartContent = null;

  if (chartType === 'bar') {
    const barWidth = Math.max(4, (chartWidth / labels.length) * 0.7);
    chartContent = data.map((d, idx) => {
      const ratio = (d.y - minVal) / valRange;
      const h = ratio * chartHeight;
      const x = paddingLeft + (idx / labels.length) * chartWidth + (chartWidth / labels.length - barWidth) / 2;
      const y = height - paddingBottom - h;
      
      return (
        <g key={idx}>
          <defs>
            <linearGradient id={`barGrad-${uid}-${idx}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#10b981" />
              <stop offset="100%" stopColor="#059669" />
            </linearGradient>
          </defs>
          <rect
            x={x}
            y={y}
            width={barWidth}
            height={h}
            fill={`url(#barGrad-${uid}-${idx})`}
            rx={2}
          >
            <title>{`${d.x}: ${d.y}`}</title>
          </rect>
        </g>
      );
    });
  } else if (chartType === 'line' || chartType === 'area') {
    const points = data.map((d, idx) => getSvgCoordinates(d.y, idx));
    const pathD = points.reduce((acc, p, idx) => {
      return acc + `${idx === 0 ? 'M' : 'L'} ${p.x} ${p.y} `;
    }, '');

    const areaD = pathD + `L ${points[points.length - 1].x} ${height - paddingBottom} L ${points[0].x} ${height - paddingBottom} Z`;

    chartContent = (
      <g>
        <defs>
          <linearGradient id={`areaGrad-${uid}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#10b981" stopOpacity="0.4" />
            <stop offset="100%" stopColor="#10b981" stopOpacity="0.0" />
          </linearGradient>
        </defs>
        {chartType === 'area' && (
          <path d={areaD} fill={`url(#areaGrad-${uid})`} />
        )}
        <path d={pathD} fill="none" stroke="#10b981" strokeWidth={2} />
        {points.map((p, idx) => (
          <circle
            key={idx}
            cx={p.x}
            cy={p.y}
            r={3.5}
            fill="#10b981"
            stroke="#12131a"
            strokeWidth={1}
          >
            <title>{`${data[idx].x}: ${data[idx].y}`}</title>
          </circle>
        ))}
      </g>
    );
  } else if (chartType === 'pie') {
    const totalY = values.reduce((a, b) => a + Math.abs(b), 0) || 1;
    const centerX = width / 2;
    const centerY = height / 2 - 10;
    const radius = 65;
    let accumulatedAngle = 0;

    const colors = [
      '#10b981', '#3b82f6', '#f59e0b', '#ef4444', 
      '#8b5cf6', '#ec4899', '#14b8a6', '#6366f1'
    ];

    chartContent = data.map((d, idx) => {
      const val = Math.abs(d.y);
      const percentage = val / totalY;
      const angle = percentage * 360;

      const rad1 = ((accumulatedAngle - 90) * Math.PI) / 180;
      const rad2 = ((accumulatedAngle + angle - 90) * Math.PI) / 180;

      const x1 = centerX + radius * Math.cos(rad1);
      const y1 = centerY + radius * Math.sin(rad1);
      const x2 = centerX + radius * Math.cos(rad2);
      const y2 = centerY + radius * Math.sin(rad2);

      const largeArc = angle > 180 ? 1 : 0;
      accumulatedAngle += angle;

      const color = colors[idx % colors.length];

      if (angle >= 359.99) {
        return (
          <circle
            key={idx}
            cx={centerX}
            cy={centerY}
            r={radius}
            fill={color}
            stroke="#12131a"
            strokeWidth={1.5}
          >
            <title>{`${d.x}: ${d.y} (100%)`}</title>
          </circle>
        );
      }

      const pathD = `M ${centerX} ${centerY} L ${x1} ${y1} A ${radius} ${radius} 0 ${largeArc} 1 ${x2} ${y2} Z`;

      return (
        <path
          key={idx}
          d={pathD}
          fill={color}
          stroke="#12131a"
          strokeWidth={1.5}
        >
          <title>{`${d.x}: ${d.y} (${Math.round(percentage * 100)}%)`}</title>
        </path>
      );
    });
  }

  const gridLines = [];
  const yTicks = 4;
  for (let i = 0; i <= yTicks; i++) {
    const ratio = i / yTicks;
    const y = height - paddingBottom - ratio * chartHeight;
    const valLabel = Math.round(minVal + ratio * valRange);
    gridLines.push(
      <g key={i}>
        <line x1={paddingLeft} y1={y} x2={width - paddingRight} y2={y} stroke="#212330" strokeDasharray="2,2" />
        <text x={paddingLeft - 8} y={y + 3} fill="#64748b" fontSize="8" textAnchor="end">{valLabel}</text>
      </g>
    );
  }

  return (
    <div className="interactive-chart-card" ref={chartRef}>
      <div className="chart-card-header">
        <div className="chart-card-title">{chart.title || 'Data Visualization'}</div>
        <div className="chart-actions">
          <button 
            type="button" 
            className={`chart-type-btn ${chartType === 'bar' ? 'active' : ''}`}
            onClick={() => setChartType('bar')}
            title="Bar Chart"
          >
            <BarChart2 size={12} />
          </button>
          <button 
            type="button" 
            className={`chart-type-btn ${chartType === 'line' ? 'active' : ''}`}
            onClick={() => setChartType('line')}
            title="Line Chart"
          >
            <LineChart size={12} />
          </button>
          <button 
            type="button" 
            className={`chart-type-btn ${chartType === 'area' ? 'active' : ''}`}
            onClick={() => setChartType('area')}
            title="Area Chart"
          >
            <TrendingUp size={12} />
          </button>
          <button 
            type="button" 
            className={`chart-type-btn ${chartType === 'pie' ? 'active' : ''}`}
            onClick={() => setChartType('pie')}
            title="Pie Chart"
          >
            <PieChart size={12} />
          </button>
          <button 
            type="button" 
            className="chart-download-btn"
            onClick={downloadChart}
            title="Download PNG"
          >
            <Download size={12} />
          </button>
        </div>
      </div>
      <div className="chart-body">
        <svg width="100%" height="100%" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet">
          {chartType !== 'pie' && gridLines}
          {chartType !== 'pie' && (
            <line x1={paddingLeft} y1={height - paddingBottom} x2={width - paddingRight} y2={height - paddingBottom} stroke="#475569" />
          )}
          {chartContent}
          {chartType !== 'pie' && labels.map((l, idx) => {
            const step = Math.ceil(labels.length / 5) || 1;
            if (idx % step !== 0) return null;
            const x = chartType === 'bar'
              ? paddingLeft + ((idx + 0.5) / labels.length) * chartWidth
              : paddingLeft + (idx / Math.max(labels.length - 1, 1)) * chartWidth;
            const textLabel = String(l ?? '');
            return (
              <text
                key={idx}
                x={x}
                y={height - paddingBottom + 12}
                fill="#64748b"
                fontSize="8"
                textAnchor="middle"
              >
                {textLabel.length > 8 ? textLabel.slice(0, 6) + '..' : textLabel}
              </text>
            );
          })}
        </svg>
      </div>
      <div className="chart-footer">
        <span className="axis-label">{chart.label_x}</span> vs <span className="axis-label">{chart.label_y}</span>
      </div>
    </div>
  );
}

/* Formula Copilot Box Component */
function FormulaCopilotBox({ formula, activeSheet, onSheetModified }) {
  const [copied, setCopied] = useState(false);
  const [showSelector, setShowSelector] = useState(false);
  const [selectedCol, setSelectedCol] = useState('');
  const [loading, setLoading] = useState(false);
  const [statusMsg, setStatusMsg] = useState('');

  const columns = activeSheet?.columns_schema?.filter(Boolean) || [];

  useEffect(() => {
    if (columns.length > 0 && (!selectedCol || !columns.some((c) => c.key === selectedCol))) {
      setSelectedCol(columns[0].key);
    }
  }, [columns, selectedCol]);

  const handleCopy = () => {
    navigator.clipboard.writeText(formula);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleApply = async () => {
    if (!activeSheet || !selectedCol) return;
    setLoading(true);
    setStatusMsg('');
    try {
      const res = await sheetApi.applyFormula(activeSheet.id, selectedCol, formula);
      if (res.success) {
        setStatusMsg('✅ Applied successfully!');
        if (onSheetModified) onSheetModified();
      } else {
        setStatusMsg('❌ ' + (res.message || 'Error applying formula'));
      }
    } catch (err) {
      setStatusMsg('❌ ' + err.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="formula-copilot-card">
      <div className="formula-card-header">
        <Sparkles size={12} className="formula-icon" />
        <span>Financial Formula Copilot</span>
      </div>
      <div className="formula-code-box">
        <code>{formula}</code>
        <button type="button" onClick={handleCopy} className="formula-copy-btn" title="Copy to clipboard">
          {copied ? <Check size={12} /> : <Copy size={12} />}
        </button>
      </div>
      
      {!showSelector ? (
        <div className="formula-actions">
          <button 
            type="button" 
            className="formula-apply-btn"
            onClick={() => setShowSelector(true)}
            disabled={columns.length === 0}
          >
            <PlusCircle size={12} />
            Apply to Column
          </button>
        </div>
      ) : (
        <div className="formula-col-selector">
          <label>Select column to apply this formula:</label>
          <select 
            value={selectedCol} 
            onChange={(e) => setSelectedCol(e.target.value)}
            disabled={loading}
          >
            {columns.map(col => (
              <option key={col.key} value={col.key}>
                {col.name} ({col.key})
              </option>
            ))}
          </select>
          <div className="formula-col-selector-actions">
            <button 
              type="button" 
              className="formula-col-btn-cancel" 
              onClick={() => { setShowSelector(false); setStatusMsg(''); }}
              disabled={loading}
            >
              Cancel
            </button>
            <button 
              type="button" 
              className="formula-col-btn-confirm" 
              onClick={handleApply}
              disabled={loading || !selectedCol}
            >
              {loading ? 'Applying...' : 'Confirm'}
            </button>
          </div>
        </div>
      )}

      {statusMsg && (
        <div style={{ marginTop: '8px', fontSize: '11px', color: statusMsg.startsWith('✅') ? '#10b981' : '#ef4444', fontWeight: '500' }}>
          {statusMsg}
        </div>
      )}
    </div>
  );
}

export default ChatInterface;
