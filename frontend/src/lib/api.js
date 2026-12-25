function getDefaultApiBaseUrl() {
    if (import.meta.env.VITE_API_BASE_URL) {
        return import.meta.env.VITE_API_BASE_URL.replace(/\/+$/, '');
    }
    if (typeof window !== 'undefined' && window.location?.hostname === 'localhost') {
        return 'http://localhost:8000/api';
    }
    return 'http://127.0.0.1:8000/api';
}

const API_BASE_URL = getDefaultApiBaseUrl();

// Access token lives in memory ONLY (never localStorage) to protect against XSS token theft.
// Refresh token lives in an HttpOnly cookie managed exclusively by the backend.
let accessToken = null;
let refreshPromise = null;

export function setAccessToken(token) {
    accessToken = token || null;
}

export function getAccessToken() {
    return accessToken;
}

async function tryRefreshToken() {
    if (!refreshPromise) {
        refreshPromise = fetch(`${API_BASE_URL}/auth/refresh`, {
            method: 'POST',
            credentials: 'include',
        })
            .then(async (res) => {
                if (!res.ok) {
                    setAccessToken(null);
                    return null;
                }
                const data = await res.json().catch(() => ({}));
                setAccessToken(data?.access_token || null);
                return data?.user || null;
            })
            .catch(() => {
                setAccessToken(null);
                return null;
            })
            .finally(() => {
                refreshPromise = null;
            });
    }
    return refreshPromise;
}

async function authFetch(url, options = {}, _retried = false) {
    const headers = new Headers(options.headers || {});
    if (accessToken) {
        headers.set('Authorization', `Bearer ${accessToken}`);
    }

    const response = await fetch(url, {
        ...options,
        headers,
        credentials: 'include',
    });

    // If an in-memory access token expired, try refreshing once via the HttpOnly cookie
    if (response.status === 401 && !_retried && accessToken) {
        const refreshedUser = await tryRefreshToken();
        if (refreshedUser) {
            return authFetch(url, options, true);
        }
    }

    return response;
}

export const authApi = {
    async signup(email, password) {
        const response = await fetch(`${API_BASE_URL}/auth/signup`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ email, password }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.detail || 'Sign up failed');
        }
        if (data.access_token) {
            setAccessToken(data.access_token);
        }
        return data;
    },

    async login(email, password) {
        const response = await fetch(`${API_BASE_URL}/auth/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ email, password }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.detail || 'Invalid email or password');
        }
        setAccessToken(data.access_token || null);
        return data;
    },

    async refresh() {
        return tryRefreshToken();
    },

    async logout() {
        const headers = new Headers();
        if (accessToken) {
            headers.set('Authorization', `Bearer ${accessToken}`);
        }
        try {
            await fetch(`${API_BASE_URL}/auth/logout`, {
                method: 'POST',
                headers,
                credentials: 'include',
            });
        } finally {
            setAccessToken(null);
        }
    },
};

export const sheetApi = {
    // Fetch public demo sheets (+ user's private sheets when signed in)
    async getSheets() {
        const response = await authFetch(`${API_BASE_URL}/sheets`);
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to fetch sheets');
        }
        return response.json();
    },

    // Fetch rows for a specific sheet
    async getSheetRows(sheetId) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/rows`);
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to fetch sheet rows');
        }
        return response.json();
    },

    // Delete a sheet (allowed only for owner of a private sheet)
    async deleteSheet(sheetId) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}`, {
            method: 'DELETE',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to delete sheet');
        }
        return response.json();
    },

    // Upload a new Excel file
    async uploadSheet(file, headerRows = 1) {
        const formData = new FormData();
        formData.append('file', file);
        formData.append('header_rows', headerRows);
        const response = await authFetch(`${API_BASE_URL}/sheets/upload`, {
            method: 'POST',
            body: formData,
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to upload sheet');
        }
        return response.json();
    },

    // Upload and convert a PDF file (High-Accuracy Docling)
    async convertPdf(file) {
        const formData = new FormData();
        formData.append('file', file);
        const response = await authFetch(`${API_BASE_URL}/sheets/convert-pdf`, {
            method: 'POST',
            body: formData,
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to convert PDF');
        }
        return response.json();
    },

    // Upload an Image or PDF Gazette (Gemini-based)
    async uploadGazette(file) {
        const formData = new FormData();
        formData.append('file', file);
        const response = await authFetch(`${API_BASE_URL}/sheets/upload-gazette`, {
            method: 'POST',
            body: formData,
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to extract gazette data');
        }
        return response.json();
    },

    async sendChatMessage(sheetId, message, history = [], selectedContext = null, imageData = null) {
        const payload = { sheet_id: sheetId, message, history };
        if (selectedContext) payload.selected_context = selectedContext;
        if (imageData) payload.image_data = imageData;

        const response = await authFetch(`${API_BASE_URL}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Chat request failed');
        }
        return response.json();
    },

    async streamChatMessage(sheetId, message, history = [], selectedContext = null, imageData = null, onEvent = null) {
        const payload = { sheet_id: sheetId, message, history };
        if (selectedContext) payload.selected_context = selectedContext;
        if (imageData) payload.image_data = imageData;

        const response = await authFetch(`${API_BASE_URL}/chat/stream`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });

        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Chat request failed');
        }

        if (!response.body) {
            return this.sendChatMessage(sheetId, message, history, selectedContext, imageData);
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let finalPayload = null;

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });

            const parts = buffer.split('\n\n');
            buffer = parts.pop() || '';

            for (const part of parts) {
                const lines = part.split('\n');
                for (const line of lines) {
                    if (!line.startsWith('data: ')) continue;
                    const raw = line.slice(6).trim();
                    if (!raw) continue;
                    let evt;
                    try {
                        evt = JSON.parse(raw);
                    } catch {
                        continue;
                    }
                    if (evt.type === 'error') {
                        throw new Error(evt.detail || 'Chat stream failed');
                    }
                    if (onEvent) onEvent(evt);
                    if (evt.type === 'done') {
                        finalPayload = evt;
                    }
                }
            }
        }

        return finalPayload || { reply: '', action_performed: false, data_modified: false, details: [] };
    },

    async querySheet(sheetId, message, selectedContext = null) {
        return this.sendChatMessage(sheetId, message, [], selectedContext);
    },

    async applyFormula(sheetId, columnKey, formula) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/apply-formula`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ column_key: columnKey, formula }),
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to apply formula');
        }
        return response.json();
    },

    // Create a new blank sheet
    async createNewSheet() {
        const response = await authFetch(`${API_BASE_URL}/sheets/new`, {
            method: 'POST',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to create new sheet');
        }
        return response.json();
    },

    // Update a cell value
    async updateCell(sheetId, rowIndex, columnKey, newValue) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/rows/${rowIndex}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ [columnKey]: newValue }),
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to update cell');
        }
        return response.json();
    },

    // Delete a row
    async deleteRow(sheetId, rowIndex) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/rows/${rowIndex}`, {
            method: 'DELETE',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to delete row');
        }
        return response.json();
    },

    // Add a single row at the end
    async addRow(sheetId) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/rows`, {
            method: 'POST',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to add row');
        }
        return response.json();
    },

    // Add a single column at the end
    async addColumn(sheetId) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/columns`, {
            method: 'POST',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to add column');
        }
        return response.json();
    },

    // Rename a sheet's file name
    async renameSheet(sheetId, newName) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/name`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ new_name: newName }),
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to rename sheet');
        }
        return response.json();
    },

    // Rename a column header
    async renameColumn(sheetId, columnKey, newName) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/columns/${columnKey}/rename`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ new_name: newName }),
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to rename column');
        }
        return response.json();
    },

    // Delete a column
    async deleteColumn(sheetId, columnKey) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/columns/${columnKey}`, {
            method: 'DELETE',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to delete column');
        }
        return response.json();
    },

    // Clear a column
    async clearColumn(sheetId, columnKey) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/columns/${columnKey}/clear`, {
            method: 'POST',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to clear column');
        }
        return response.json();
    },

    // AI Anomaly Detection
    async scanSheetForAnomalies(sheetId) {
        const response = await authFetch(`${API_BASE_URL}/sheets/${sheetId}/analyze`, {
            method: 'POST',
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || 'Failed to analyze sheet');
        }
        return response.json();
    },
};
