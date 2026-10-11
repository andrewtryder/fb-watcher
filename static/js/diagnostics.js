/* ==========================================================================
   Activity Charts, Diagnostics & Post Processing Decision Logs
   ========================================================================== */

const activityCharts = {};
let currentDiagnosticsTab = 'terminal';
let decisionsPage = 0;
const decisionsPerPage = 20;
let decisionsSearchDebounceTimer = null;
let loadedDecisions = [];

/**
 * Formats time series activity bucket labels.
 * @param {string} isoString
 * @returns {string}
 */
function formatActivityBucketLabel(isoString) {
    const d = new Date(isoString);
    if (Number.isNaN(d.getTime())) return isoString;
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric' });
}

/**
 * Fetches time series data and renders Chart.js charts for each watched group.
 */
async function loadActivityStats() {
    const container = document.getElementById('stats_charts_container');
    if (!container) return;

    container.innerHTML = '<div class="py-12 text-center text-on-surface-variant">Loading activity charts...</div>';

    try {
        const res = await fetch('/api/stats/timeseries?days=7');
        if (res.status === 401) { window.location.href = '/login'; return; }
        if (!res.ok) throw new Error('Failed to load activity stats');

        const data = await res.json();
        const groups = data.groups || [];

        if (!groups.length) {
            container.innerHTML = `
                <div class="py-16 text-center text-on-surface-variant flex flex-col items-center gap-3">
                    <span class="material-symbols-outlined text-5xl opacity-40">show_chart</span>
                    <p class="text-body-lg">No watched groups yet.</p>
                    <p class="text-sm opacity-60">Add a group in the Groups tab to start tracking activity.</p>
                </div>`;
            return;
        }

        container.innerHTML = '';
        groups.forEach(group => {
            const totalNew = (group.new_counts || []).reduce((a, b) => a + b, 0);
            const totalHits = (group.hit_counts || []).reduce((a, b) => a + b, 0);
            const slug = btoa(unescape(encodeURIComponent(group.group_url || group.group_name))).replace(/[^a-zA-Z0-9]/g, '');
            const canvasId = `activity_chart_${slug}`;

            const card = document.createElement('div');
            card.className = 'rounded-xl border border-outline bg-surface-container p-5 space-y-4';
            card.innerHTML = `
                <div class="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <h4 class="text-headline-sm font-headline-sm font-semibold text-on-surface">${escapeHtml(group.group_name)}</h4>
                        <p class="text-body-sm text-on-surface-variant mt-1 break-all">${escapeHtml(group.group_url)}</p>
                    </div>
                    <div class="flex gap-4 text-label-md font-label-md">
                        <span class="text-on-surface-variant">New: <strong class="text-on-surface">${totalNew}</strong></span>
                        <span class="text-on-surface-variant">Hits: <strong class="text-primary">${totalHits}</strong></span>
                    </div>
                </div>
                <div class="relative h-64 md:h-72">
                    <canvas id="${canvasId}"></canvas>
                </div>`;
            container.appendChild(card);

            const labels = (group.buckets || []).map(formatActivityBucketLabel);
            const canvas = document.getElementById(canvasId);
            if (!canvas || typeof Chart === 'undefined') return;

            const chartKey = group.group_url || group.group_name;
            if (activityCharts[chartKey]) {
                activityCharts[chartKey].destroy();
            }

            activityCharts[chartKey] = new Chart(canvas, {
                type: 'line',
                data: {
                    labels,
                    datasets: [
                        {
                            label: 'New posts',
                            data: group.new_counts || [],
                            borderColor: '#94a3b8',
                            backgroundColor: 'rgba(148, 163, 184, 0.15)',
                            tension: 0.25,
                            fill: true,
                            pointRadius: 0,
                            pointHoverRadius: 3,
                        },
                        {
                            label: 'Hits',
                            data: group.hit_counts || [],
                            borderColor: '#d2bbff',
                            backgroundColor: 'rgba(210, 187, 255, 0.12)',
                            tension: 0.25,
                            fill: true,
                            pointRadius: 0,
                            pointHoverRadius: 3,
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    interaction: { mode: 'index', intersect: false },
                    plugins: {
                        legend: {
                            labels: { color: '#ccc3d8', boxWidth: 12 },
                        },
                    },
                    scales: {
                        x: {
                            ticks: {
                                color: '#ccc3d8',
                                maxTicksLimit: 8,
                                maxRotation: 0,
                            },
                            grid: { color: 'rgba(39, 39, 42, 0.5)' },
                        },
                        y: {
                            beginAtZero: true,
                            ticks: {
                                color: '#ccc3d8',
                                precision: 0,
                            },
                            grid: { color: 'rgba(39, 39, 42, 0.5)' },
                        },
                    },
                },
            });
        });
    } catch (e) {
        console.error('Error loading activity stats:', e);
        container.innerHTML = '<div class="py-12 text-center text-error">Failed to load activity charts.</div>';
    }
}

/**
 * Switches between Terminal and Decision Logs sub-tabs.
 * @param {string} tabId
 */
function switchDiagnosticsTab(tabId) {
    currentDiagnosticsTab = tabId;
    const subTerminal = document.getElementById('subtab_terminal');
    const subDecisions = document.getElementById('subtab_decisions');
    const panelTerminal = document.getElementById('diagnostics_terminal_panel');
    const panelDecisions = document.getElementById('diagnostics_decisions_panel');

    if (tabId === 'terminal') {
        if (subTerminal) subTerminal.className = 'px-4 py-2 border-b-2 border-primary text-primary font-bold cursor-pointer bg-transparent text-label-md transition-all';
        if (subDecisions) subDecisions.className = 'px-4 py-2 border-b-2 border-transparent text-on-surface-variant hover:text-on-surface cursor-pointer bg-transparent text-label-md transition-all';
        if (panelTerminal) panelTerminal.classList.remove('hidden');
        if (panelDecisions) panelDecisions.classList.add('hidden');
    } else {
        if (subTerminal) subTerminal.className = 'px-4 py-2 border-b-2 border-transparent text-on-surface-variant hover:text-on-surface cursor-pointer bg-transparent text-label-md transition-all';
        if (subDecisions) subDecisions.className = 'px-4 py-2 border-b-2 border-primary text-primary font-bold cursor-pointer bg-transparent text-label-md transition-all';
        if (panelTerminal) panelTerminal.classList.add('hidden');
        if (panelDecisions) panelDecisions.classList.remove('hidden');
        loadDecisionLogs(true);
    }
}

/**
 * Fetches post candidate evaluation decision logs and renders the table.
 * @param {boolean} [resetPage=false]
 */
async function loadDecisionLogs(resetPage = false) {
    if (resetPage) {
        decisionsPage = 0;
    }
    const filterMatchedEl = document.getElementById('decisions_filter_matched');
    const searchEl = document.getElementById('decisions_search');
    const filterMatched = filterMatchedEl ? filterMatchedEl.value : '';
    const searchVal = searchEl ? searchEl.value.trim() : '';

    let url = `/api/post-processing-logs?limit=${decisionsPerPage}&offset=${decisionsPage * decisionsPerPage}`;
    if (filterMatched !== '') {
        url += `&matched=${filterMatched}`;
    }
    if (searchVal !== '') {
        url += `&search=${encodeURIComponent(searchVal)}`;
    }

    try {
        const res = await fetch(url);
        if (res.status === 401) { window.location.href = '/login'; return; }
        const data = await res.json();
        loadedDecisions = data;

        const tbody = document.getElementById('decisions_table_body');
        if (!tbody) return;
        tbody.innerHTML = '';

        const paginationInfo = document.getElementById('decisions_pagination_info');
        const prevBtn = document.getElementById('btn_prev_decisions');
        const nextBtn = document.getElementById('btn_next_decisions');

        if (data.length === 0) {
            tbody.innerHTML = `<tr><td colspan="7" class="py-8 text-center text-on-surface-variant font-sans">No evaluations matched your query.</td></tr>`;
            if (paginationInfo) paginationInfo.textContent = 'Showing 0 evaluations';
            if (prevBtn) prevBtn.disabled = true;
            if (nextBtn) nextBtn.disabled = true;
            return;
        }

        data.forEach(item => {
            const tr = document.createElement('tr');
            tr.className = 'border-b border-outline/30 hover:bg-surface-container-high transition-colors duration-150';

            const timeStr = formatDate(item.scraped_at);

            // Group Name resolution
            let groupName = item.group_url || '';
            if (groupName.includes('groups/')) {
                const match = groupName.match(/groups\/([^/?]+)/);
                if (match) groupName = match[1];
            }
            if (groupName.length > 20) groupName = groupName.slice(0, 18) + '...';

            // Outcome / Matched
            let outcomeLabel = '';
            if (item.matched) {
                outcomeLabel = `<span class="px-2 py-0.5 rounded text-[11px] font-bold bg-primary/20 text-primary border border-primary/30">HIT</span>`;
            } else if (item.skip_reason) {
                if (item.skip_reason.includes('Duplicate') || item.skip_reason.includes('already known')) {
                    outcomeLabel = `<span class="px-2 py-0.5 rounded text-[11px] font-bold bg-on-surface-variant/10 text-on-surface-variant border border-outline/30">DUP</span>`;
                } else if (item.skip_reason.includes('Keyword blocked')) {
                    outcomeLabel = `<span class="px-2 py-0.5 rounded text-[11px] font-bold bg-error/10 text-error border border-error/30">BLOCKED</span>`;
                } else {
                    outcomeLabel = `<span class="px-2 py-0.5 rounded text-[11px] font-bold bg-error/10 text-error border border-error/30">MISS</span>`;
                }
            } else {
                outcomeLabel = `<span class="px-2 py-0.5 rounded text-[11px] font-bold bg-error/10 text-error border border-error/30">MISS</span>`;
            }

            // Reason/Keyword
            const reasonText = item.matched
                ? `Matched: "${item.matched_keyword}"`
                : (item.skip_reason || 'No match');

            // Vision
            let visionLabel = '--';
            if (item.vision_run) {
                const visMatch = item.vision_results && !item.vision_results.includes('No match');
                visionLabel = visMatch
                    ? `<span class="text-primary font-semibold font-sans">HIT</span>`
                    : `<span class="text-on-surface-variant font-sans">MISS</span>`;
            }

            const authorName = item.author ? escapeHtml(item.author) : 'Unknown';

            tr.innerHTML = `
                <td class="py-3 px-4 text-on-surface font-sans">${escapeHtml(timeStr)}</td>
                <td class="py-3 px-4 text-on-surface-variant"><span class="cursor-pointer underline font-sans" onclick="window.open('${escapeHtml(item.group_url)}', '_blank')">${escapeHtml(groupName)}</span></td>
                <td class="py-3 px-4 text-on-surface font-sans font-semibold">${authorName}</td>
                <td class="py-3 px-4">${outcomeLabel}</td>
                <td class="py-3 px-4 text-on-surface font-sans max-w-[200px] truncate" title="${escapeHtml(reasonText)}">${escapeHtml(reasonText)}</td>
                <td class="py-3 px-4">${visionLabel}</td>
                <td class="py-3 px-4 text-right">
                    <button onclick="showDecisionLogDetails(${item.id})" class="px-3 py-1 bg-surface-container-high hover:bg-surface-variant border border-outline/35 text-on-surface text-label-md rounded transition-colors cursor-pointer bg-transparent">
                        Details
                    </button>
                </td>
            `;
            tbody.appendChild(tr);
        });

        const startNum = decisionsPage * decisionsPerPage + 1;
        const endNum = startNum + data.length - 1;
        if (paginationInfo) paginationInfo.textContent = `Showing ${startNum}-${endNum} evaluations`;

        if (prevBtn) prevBtn.disabled = (decisionsPage === 0);
        if (nextBtn) nextBtn.disabled = (data.length < decisionsPerPage);

    } catch (err) {
        console.error('Error loading decision logs:', err);
    }
}

function debounceDecisionLogsSearch() {
    clearTimeout(decisionsSearchDebounceTimer);
    decisionsSearchDebounceTimer = setTimeout(() => {
        loadDecisionLogs(true);
    }, 300);
}

function changeDecisionsPage(delta) {
    decisionsPage += delta;
    if (decisionsPage < 0) decisionsPage = 0;
    loadDecisionLogs(false);
}

function showDecisionLogDetails(id) {
    const item = loadedDecisions.find(d => d.id === id);
    if (!item) return;

    const modal = document.getElementById('decision_log_modal');
    const title = document.getElementById('modal_decision_title');
    const meta = document.getElementById('modal_decision_meta');
    const outcome = document.getElementById('modal_decision_outcome');
    const keyword = document.getElementById('modal_decision_keyword');
    const keywordCard = document.getElementById('modal_decision_keyword_card');
    const runId = document.getElementById('modal_decision_run_id');
    const body = document.getElementById('modal_decision_body');
    const steps = document.getElementById('modal_decision_steps');
    const visionSection = document.getElementById('modal_decision_vision_section');
    const visionResults = document.getElementById('modal_decision_vision_results');

    if (!modal) return;

    if (title) title.textContent = `Evaluation Details for Post Candidate`;
    const timeStr = formatDate(item.scraped_at);
    if (meta) meta.textContent = `Scraped: ${timeStr} | Author: ${item.author || 'Unknown'} | Group: ${item.group_url}`;

    if (outcome) {
        if (item.matched) {
            outcome.innerHTML = `<span class="text-primary font-bold">HIT</span>`;
            if (keyword) keyword.textContent = item.matched_keyword || '--';
            if (keywordCard) keywordCard.classList.remove('hidden');
        } else {
            let label = 'MISS';
            let color = 'text-error';
            if (item.skip_reason && (item.skip_reason.includes('Duplicate') || item.skip_reason.includes('already known'))) {
                label = 'DUP / SKIP';
                color = 'text-on-surface-variant';
            } else if (item.skip_reason && item.skip_reason.includes('Keyword blocked')) {
                label = 'BLOCKED';
                color = 'text-error';
            }
            outcome.innerHTML = `<span class="${color} font-bold">${label}</span>`;
            if (keywordCard) keywordCard.classList.add('hidden');
        }
    }

    if (runId) runId.textContent = item.run_id;
    if (body) body.textContent = item.body || '[Empty body text]';

    if (steps) {
        steps.innerHTML = '';
        if (item.process_log) {
            const lines = item.process_log.split('\n');
            lines.forEach(line => {
                const div = document.createElement('div');
                div.className = 'py-0.5 border-b border-outline/10 text-body-sm font-mono';

                let textColor = 'text-on-surface-variant';
                if (line.startsWith('SKIP') || line.startsWith('Duplicate') || line.includes('blocked') || line.includes('SKIP:')) {
                    textColor = 'text-error';
                } else if (line.startsWith('Matched') || line.includes('Decision: HIT') || line.includes('success') || line.includes('succeeded') || line.includes('matched:')) {
                    textColor = 'text-primary';
                } else if (line.startsWith('Running') || line.includes('Vision check') || line.includes('Running vision')) {
                    textColor = 'text-tertiary font-semibold';
                }

                div.innerHTML = `<span class="${textColor}">${escapeHtml(line)}</span>`;
                steps.appendChild(div);
            });
        } else {
            steps.innerHTML = '<div class="text-on-surface-variant">No process log steps recorded.</div>';
        }
    }

    if (visionSection && visionResults) {
        if (item.vision_run) {
            visionSection.classList.remove('hidden');
            visionResults.textContent = item.vision_results || 'No vision results detail.';
        } else {
            visionSection.classList.add('hidden');
        }
    }

    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
}

function closeDecisionLogModal() {
    const modal = document.getElementById('decision_log_modal');
    if (modal) {
        modal.classList.add('hidden');
        modal.setAttribute('aria-hidden', 'true');
    }
}

// Close decision modal on Escape key
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
        const modal = document.getElementById('decision_log_modal');
        if (modal && !modal.classList.contains('hidden')) {
            closeDecisionLogModal();
        }
    }
});
