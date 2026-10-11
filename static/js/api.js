/* ==========================================================================
   API Client & UI Utilities
   ========================================================================== */

/**
 * Reads a document cookie by name.
 * @param {string} name
 * @returns {string|null}
 */
function getCookie(name) {
    const match = document.cookie.match('(^|;)\\s*' + name + '\\s*=\\s*([^;]+)');
    return match ? decodeURIComponent(match.pop()) : null;
}

/**
 * Fetch wrapper that attaches X-CSRF-Token header to non-GET/HEAD requests.
 * @param {string} url
 * @param {RequestInit} [options={}]
 * @returns {Promise<Response>}
 */
function apiFetch(url, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'HEAD') {
        options = {
            ...options,
            headers: {
                ...(options.headers || {}),
                'X-CSRF-Token': getCookie('csrf_token') || ''
            }
        };
    }
    return fetch(url, options);
}

/**
 * Safely escapes HTML special characters to prevent XSS.
 * @param {string} str
 * @returns {string}
 */
function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

/**
 * Formats ISO date string into localized date & time.
 * @param {string} iso
 * @returns {string}
 */
function formatDate(iso) {
    if (!iso) return '';
    try {
        return new Date(iso).toLocaleDateString(undefined, {
            month: 'short',
            day: 'numeric',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit'
        });
    } catch {
        return iso;
    }
}

/**
 * Formats a timestamp into relative human-readable time (e.g. "5m ago").
 * @param {string} iso
 * @returns {string}
 */
function getRelativeTime(iso) {
    if (!iso) return 'Never';
    try {
        const diff = Date.now() - new Date(iso).getTime();
        const s = Math.floor(diff / 1000);
        const m = Math.floor(s / 60);
        const h = Math.floor(m / 60);
        const d = Math.floor(h / 24);
        if (s < 60) return s <= 5 ? 'Just now' : `${s}s ago`;
        if (m < 60) return `${m}m ago`;
        if (h < 24) return `${h}h ago`;
        return `${d}d ago`;
    } catch {
        return iso;
    }
}

/**
 * Formats backend log timestamps (ISO or legacy "YYYY-MM-DD HH:MM") to local time.
 * @param {string} raw
 * @returns {string}
 */
function formatLogTimestamp(raw) {
    if (!raw) return '';
    let d = new Date(raw);
    if (Number.isNaN(d.getTime()) && /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(raw)) {
        d = new Date(raw.replace(' ', 'T') + 'Z');
    }
    if (Number.isNaN(d.getTime())) return raw;
    return d.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        second: '2-digit'
    });
}

/**
 * Toggles a button loading state with spinner and disabled attribute.
 * @param {HTMLButtonElement} btn
 * @param {boolean} loading
 * @param {string} [originalContent]
 * @param {string} [loadingHtml]
 */
function setButtonLoading(btn, loading, originalContent, loadingHtml) {
    if (!btn) return;
    const spinner = loadingHtml || '<span class="material-symbols-outlined text-[18px] animate-spin">sync</span>';
    if (loading) {
        btn.disabled = true;
        btn.dataset.originalContent = originalContent ?? btn.innerHTML;
        btn.innerHTML = spinner;
        btn.classList.add('opacity-70', 'cursor-not-allowed');
        return;
    }
    btn.disabled = false;
    btn.innerHTML = btn.dataset.originalContent || originalContent || btn.innerHTML;
    delete btn.dataset.originalContent;
    btn.classList.remove('opacity-70', 'cursor-not-allowed');
}
