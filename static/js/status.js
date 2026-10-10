/* ==========================================================================
   Status Polling, System Metrics, Logs Terminal & Debug Bundles
   ========================================================================== */

/**
 * Loads system status, execution statistics, resource metrics, and terminal logs.
 */
async function loadStatus() {
    try {
        const res = await fetch('/api/status');
        if (res.status === 401) {
            window.location.href = '/login';
            return;
        }
        const data = await res.json();

        const lastRunText = document.getElementById('last_run_text');
        if (lastRunText) {
            if (data.last_run) {
                lastRunText.textContent = 'Last Run: ' + getRelativeTime(data.last_run);
            } else {
                lastRunText.textContent = 'Last Run: Never';
            }
        }

        if (data.parse_stats) {
            const parsedTotal = document.getElementById('parsed_total');
            const parsed24h = document.getElementById('parsed_24h');
            const parsed12h = document.getElementById('parsed_12h');
            const parsed1h = document.getElementById('parsed_1h');
            if (parsedTotal) parsedTotal.textContent = data.parse_stats.total ?? 0;
            if (parsed24h) parsed24h.textContent = data.parse_stats.last_24h ?? 0;
            if (parsed12h) parsed12h.textContent = data.parse_stats.last_12h ?? 0;
            if (parsed1h) parsed1h.textContent = data.parse_stats.last_1h ?? 0;
        }

        if (data.image_stats) {
            const imagesTotal = document.getElementById('images_total');
            const images24h = document.getElementById('images_24h');
            const images12h = document.getElementById('images_12h');
            const images1h = document.getElementById('images_1h');
            if (imagesTotal) imagesTotal.textContent = data.image_stats.total ?? 0;
            if (images24h) images24h.textContent = data.image_stats.last_24h ?? 0;
            if (images12h) images12h.textContent = data.image_stats.last_12h ?? 0;
            if (images1h) images1h.textContent = data.image_stats.last_1h ?? 0;
        }

        if (data.vision_usage) {
            const azure = data.vision_usage.azure || {};
            const google = data.vision_usage.google || {};
            const azureLimit = azure.limit ?? 5000;
            const googleLimit = google.limit ?? 1000;
            const azureEl = document.getElementById('azure_vision_usage');
            const googleEl = document.getElementById('google_vision_usage');
            if (azureEl) {
                azureEl.textContent = `${azure.count ?? 0} / ${azureLimit}`;
            }
            if (googleEl) {
                googleEl.textContent = `${google.count ?? 0} / ${googleLimit}`;
            }
        }

        // Terminal / RAM metrics
        const ramText = document.getElementById('ram_usage_text');
        const cpuText = document.getElementById('cpu_load_text');
        if (data.system_metrics && data.system_metrics.ram_percent !== undefined) {
            const mbUsed = Math.round(data.system_metrics.ram_usage_bytes / (1024 * 1024));
            const mbTotal = Math.round(data.system_metrics.ram_total_bytes / (1024 * 1024));
            if (ramText) ramText.textContent = `${mbUsed}MB / ${mbTotal}MB (${data.system_metrics.ram_percent}%)`;
            if (cpuText && data.system_metrics.cpu_load_1m !== undefined) {
                cpuText.textContent = data.system_metrics.cpu_load_1m.toFixed(2);
            }
        } else {
            if (ramText) ramText.textContent = '--';
            if (cpuText) cpuText.textContent = '--';
        }

        const terminal = document.getElementById('terminal');
        if (terminal) {
            const wasAtBottom = terminal.scrollHeight - terminal.clientHeight <= terminal.scrollTop + 20;
            terminal.innerHTML = '';
            if (data.log_buffer && data.log_buffer.length > 0) {
                data.log_buffer.forEach(line => {
                    let timestamp = '', msgContent = line;
                    const match = line.match(/^\[(.*?)\] (.*)$/);
                    if (match) {
                        timestamp = formatLogTimestamp(match[1]);
                        msgContent = match[2];
                    }
                    let levelClass = 'text-tertiary font-bold', textClass = 'text-tertiary', level = 'INFO';
                    if (line.includes('WARNING') || line.includes('session_issue') || line.includes('Captcha')) {
                        level = 'WARN';
                        levelClass = 'text-error font-bold';
                        textClass = 'text-error';
                    } else if (line.includes('ALERT') || line.includes('Error') || line.includes('Failed')) {
                        level = 'ALERT';
                        levelClass = 'text-error font-bold';
                        textClass = 'text-error';
                    } else if (line.includes('inserted') || line.includes('dispatched') || line.includes('matched') || line.includes('started')) {
                        level = 'OK';
                        levelClass = 'text-primary font-bold';
                        textClass = 'text-on-surface';
                    }
                    const div = document.createElement('div');
                    div.className = 'text-code font-code';
                    div.innerHTML = `<span class="text-on-surface-variant">[${escapeHtml(timestamp)}]</span> <span class="${levelClass}">[${level}]</span> <span class="${textClass}">${escapeHtml(msgContent)}</span>`;
                    terminal.appendChild(div);
                });
                if (wasAtBottom) scrollTerminalToBottom();
            } else {
                terminal.innerHTML = '<div class="py-8 text-center text-on-surface-variant">No logs captured yet.</div>';
            }
        }

        // Status badge
        let isStale = true;
        if (data.last_run) {
            const diffMins = (new Date() - new Date(data.last_run)) / 60000;
            isStale = diffMins > 20;
        }
        const hasSessionIssue = (data.session_status && data.session_status !== 'OK') ||
            (data.log_buffer && data.log_buffer.some(l => l.includes('session_issue') || l.includes('Logged out')));

        const banner = document.getElementById('session_warning_banner');
        const bannerMsg = document.getElementById('session_warning_message');
        if (banner && bannerMsg) {
            if (hasSessionIssue) {
                banner.classList.remove('hidden');
                bannerMsg.innerText = data.session_status && data.session_status !== 'OK'
                    ? `Facebook Scraper Warning: ${data.session_status}. Please run the login script.`
                    : 'Facebook session expired. Please re-run the login script.';
            } else {
                banner.classList.add('hidden');
            }
        }

        const mainStatus = document.getElementById('main_status');
        if (mainStatus) {
            if (hasSessionIssue || isStale) {
                const label = hasSessionIssue ? 'Session Issue' : 'Offline';
                mainStatus.className = 'hidden md:flex items-center gap-2 px-3 py-1.5 border border-red-500/30 rounded bg-red-500/10';
                mainStatus.innerHTML = `<span class="w-2 h-2 rounded-full bg-red-500 block ${hasSessionIssue ? 'animate-pulse' : ''}"></span><span class="text-code font-code text-red-500 uppercase tracking-wider text-[10px]">${label}</span>`;
            } else {
                mainStatus.className = 'hidden md:flex items-center gap-2 px-3 py-1.5 border border-emerald-500/30 rounded bg-emerald-500/10';
                mainStatus.innerHTML = '<span class="w-2 h-2 rounded-full bg-emerald-500 block animate-pulse"></span><span class="text-code font-code text-emerald-500 uppercase tracking-wider text-[10px]">Active</span>';
            }
        }

        loadLoginBundles();
    } catch (err) {
        console.error('Error loading status:', err);
    }
}

/**
 * Scrolls the terminal output container to the bottom.
 */
function scrollTerminalToBottom() {
    const t = document.getElementById('terminal');
    if (t) t.scrollTop = t.scrollHeight;
}

/**
 * Clears terminal content in the local view.
 */
function clearTerminal() {
    const t = document.getElementById('terminal');
    if (t) t.innerHTML = '<div class="text-on-surface-variant font-code py-2">[System] Cleared locally.</div>';
}

/**
 * Downloads current terminal output as a timestamped text file.
 */
function downloadLogs() {
    const t = document.getElementById('terminal');
    if (!t) return;
    const blob = new Blob([t.innerText], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `fb_watcher_logs_${new Date().toISOString()}.txt`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

/**
 * Fetches and renders login debug artifacts and zip bundles.
 */
async function loadLoginBundles() {
    try {
        const res = await fetch('/api/debug/login/bundles');
        if (res.status === 401) return;
        const bundles = await res.json();

        const tbody = document.getElementById('login_bundles_body');
        if (!tbody) return;

        if (!bundles || bundles.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="py-4 text-center text-on-surface-variant font-sans">No login debug bundles captured.</td>
                </tr>
            `;
            return;
        }

        tbody.innerHTML = '';
        bundles.forEach(b => {
            const tr = document.createElement('tr');
            tr.className = 'border-b border-outline/30 hover:bg-surface-variant/20';

            const created = new Date(b.created_at).toLocaleString();
            const sizeKB = b.zip_size_bytes ? (b.zip_size_bytes / 1024).toFixed(1) + ' KB' : '--';

            let statusBadge = '';
            if (b.status === 'success') {
                statusBadge = `<span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-primary/20 text-primary">success</span>`;
            } else if (b.status === 'failed') {
                statusBadge = `<span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-error/20 text-error">failed</span>`;
            } else if (b.status === 'checkpoint') {
                statusBadge = `<span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-warning/20 text-warning">checkpoint</span>`;
            } else if (b.status === 'captcha') {
                statusBadge = `<span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-warning/20 text-warning">captcha</span>`;
            } else {
                statusBadge = `<span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-on-surface-variant/20 text-on-surface-variant">${escapeHtml(b.status)}</span>`;
            }

            const classification = b.login_classification || '--';
            const failureStage = b.failure_stage || '--';
            const trigger = b.trigger || '--';

            tr.innerHTML = `
                <td class="py-3 px-3 text-on-surface-variant font-sans">${escapeHtml(created)}</td>
                <td class="py-3 px-3">${statusBadge}</td>
                <td class="py-3 px-3 text-on-surface-variant">${escapeHtml(trigger)}</td>
                <td class="py-3 px-3 text-on-surface-variant">${escapeHtml(classification)}</td>
                <td class="py-3 px-3 text-on-surface-variant">${escapeHtml(failureStage)}</td>
                <td class="py-3 px-3 text-on-surface-variant">${escapeHtml(sizeKB)}</td>
                <td class="py-3 px-3 text-right font-sans space-x-2">
                    <button onclick="window.open('/api/debug/login/bundles/${b.attempt_id}/manifest', '_blank')" class="text-primary hover:underline bg-transparent border-none cursor-pointer">Manifest</button>
                    <a href="/api/debug/login/bundles/${b.attempt_id}/download" class="text-primary hover:underline">Download</a>
                    <button onclick="deleteLoginBundle('${b.attempt_id}')" class="text-error hover:underline bg-transparent border-none cursor-pointer font-semibold">Delete</button>
                </td>
            `;
            tbody.appendChild(tr);
        });
    } catch (e) {
        console.error('Error loading login debug bundles:', e);
    }
}

/**
 * Deletes a login debug bundle by attempt ID.
 * @param {string} attemptId
 */
async function deleteLoginBundle(attemptId) {
    if (!confirm('Are you sure you want to delete this debug bundle?')) return;
    try {
        const res = await apiFetch(`/api/debug/login/bundles/${attemptId}`, { method: 'DELETE' });
        if (res.ok) {
            loadLoginBundles();
        } else {
            alert('Failed to delete bundle.');
        }
    } catch (e) {
        console.error('Error deleting bundle:', e);
    }
}
