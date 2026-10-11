/* ==========================================================================
   Dashboard Navigation & Tab State
   ========================================================================== */

const TAB_TITLES = {
    matches: 'Matches',
    groups: 'Groups & Keywords',
    stats: 'Activity',
    logs: 'Diagnostics',
    settings: 'Email Settings'
};

const ALL_TABS = ['matches', 'groups', 'stats', 'logs', 'settings'];

let activeTab = 'matches';

/**
 * Switches the active dashboard tab and updates UI styles, titles, and data.
 * @param {string} tabId
 */
function switchTab(tabId) {
    activeTab = tabId;
    document.querySelectorAll('.view-panel').forEach(p => p.classList.add('hidden'));

    const targetPanel = document.getElementById(`${tabId}_panel`);
    if (targetPanel) {
        targetPanel.classList.remove('hidden');
    }

    const wrapper = document.getElementById('main_content_wrapper');
    if (wrapper) {
        if (tabId === 'logs' || tabId === 'stats') {
            wrapper.classList.remove('max-w-3xl');
            wrapper.classList.add('max-w-6xl');
        } else {
            wrapper.classList.remove('max-w-6xl');
            wrapper.classList.add('max-w-3xl');
        }
    }

    const pageTitle = document.getElementById('page_title');
    if (pageTitle) {
        pageTitle.textContent = TAB_TITLES[tabId] || 'Panel';
    }

    ALL_TABS.forEach(t => {
        const sideEl = document.getElementById(`side_tab_${t}`);
        const mobEl = document.getElementById(`tab_${t}`);
        const active = (t === tabId);

        if (sideEl) {
            sideEl.className = active
                ? "flex items-center gap-3 px-4 py-3 border-l-2 border-primary text-primary bg-surface-container-high transition-colors duration-200 ease-in-out rounded-r w-full text-left cursor-pointer"
                : "flex items-center gap-3 px-4 py-3 text-on-surface-variant hover:bg-surface-variant hover:text-on-surface transition-colors duration-200 ease-in-out rounded w-full text-left cursor-pointer";
            const icon = sideEl.querySelector('.material-symbols-outlined');
            if (icon) icon.style.fontVariationSettings = active ? "'FILL' 1" : "'FILL' 0";
            sideEl.setAttribute('aria-selected', active ? 'true' : 'false');
        }

        if (mobEl) {
            mobEl.className = `flex flex-col items-center gap-1 p-2 ${active ? 'text-primary' : 'text-on-surface-variant'} active:opacity-80 transition-opacity bg-transparent border-none cursor-pointer${t === 'matches' ? ' relative' : ''}`;
            const icon = mobEl.querySelector('.material-symbols-outlined');
            if (icon) icon.style.fontVariationSettings = active ? "'FILL' 1" : "'FILL' 0";
            mobEl.setAttribute('aria-selected', active ? 'true' : 'false');
        }
    });

    if (tabId === 'matches') {
        if (typeof loadMatches === 'function') loadMatches();
    } else if (tabId === 'groups') {
        if (typeof loadGroups === 'function') loadGroups();
        if (typeof loadGlobalKeywords === 'function') loadGlobalKeywords();
    } else if (tabId === 'stats') {
        if (typeof loadActivityStats === 'function') loadActivityStats();
    } else if (tabId === 'logs') {
        if (typeof loadStatus === 'function') loadStatus();
        if (typeof loadLoginBundles === 'function') loadLoginBundles();
        if (typeof scrollTerminalToBottom === 'function') scrollTerminalToBottom();
        if (typeof currentDiagnosticsTab !== 'undefined' && currentDiagnosticsTab === 'decisions') {
            if (typeof loadDecisionLogs === 'function') loadDecisionLogs();
        }
    } else if (tabId === 'settings') {
        if (typeof loadSettings === 'function') loadSettings();
    }
}
