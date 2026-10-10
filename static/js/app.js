/* ==========================================================================
   Application Initialization & Polling Intervals
   ========================================================================== */

document.addEventListener('DOMContentLoaded', () => {
    // Initial tab load
    switchTab('matches');
    setupImagePreviewListeners();
    loadStatus();

    // Auto-refresh: status every 15s, matches every 30s
    setInterval(loadStatus, 15000);
    setInterval(() => {
        const matchesPanel = document.getElementById('matches_panel');
        if (matchesPanel && !matchesPanel.classList.contains('hidden')) {
            loadMatches();
        }
    }, 30000);
});
