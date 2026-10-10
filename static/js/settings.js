/* ==========================================================================
   Settings Management & Database Maintenance
   ========================================================================== */

/**
 * Loads configuration settings and populates the settings form.
 */
async function loadSettings() {
    try {
        const res = await fetch('/api/settings');
        if (res.status === 401) { window.location.href = '/login'; return; }
        const settings = await res.json();

        const setVal = (id, val) => {
            const el = document.getElementById(id);
            if (el) el.value = val ?? '';
        };

        setVal('smtp_server', settings.smtp_server);
        setVal('smtp_port', settings.smtp_port);
        setVal('smtp_user', settings.smtp_user);
        setVal('alert_recipient', settings.alert_recipient);
        setVal('min_interval_seconds', settings.min_interval_seconds);
        setVal('max_interval_seconds', settings.max_interval_seconds);
        setVal('max_new_posts_per_cycle', settings.max_new_posts_per_cycle);
        setVal('scan_target_candidates', settings.scan_target_candidates || settings.max_new_posts_per_cycle);
        setVal('max_matches_per_cycle', settings.max_matches_per_cycle || settings.max_new_posts_per_cycle);
        setVal('unmatched_recheck_hours', settings.unmatched_recheck_hours);
        setVal('vision_max_images_per_post', settings.vision_max_images_per_post);
        setVal('vision_on_text_miss', settings.vision_on_text_miss ? 'true' : 'false');
        setVal('google_vision_enabled', settings.google_vision_enabled ? 'true' : 'false');
        setVal('azure_vision_enabled', settings.azure_vision_enabled ? 'true' : 'false');
        setVal('azure_vision_endpoint', settings.azure_vision_endpoint);
        setVal('azure_vision_api_version', settings.azure_vision_api_version || '2023-10-01');
        setVal('azure_vision_monthly_limit', settings.azure_vision_monthly_limit);
        setVal('google_vision_monthly_limit', settings.google_vision_monthly_limit);

        setVal('notification_provider', settings.notification_provider || 'none');
        setVal('pushover_user_key', settings.pushover_user_key);
        setVal('pushover_app_key', settings.pushover_app_key);

        toggleNotificationFields();

        const statusEl = document.getElementById('settings_status');
        if (statusEl) statusEl.textContent = '';
    } catch (err) {
        console.error('Error loading settings:', err);
    }
}

/**
 * Shows/hides notification provider credential fields based on selected provider.
 */
function toggleNotificationFields() {
    const providerSelect = document.getElementById('notification_provider');
    if (!providerSelect) return;
    const val = providerSelect.value;

    const pushoverPanel = document.getElementById('pushover_settings_panel');
    const emailPanel = document.getElementById('email_settings_panel');
    const testPanel = document.getElementById('test_notification_panel');

    if (pushoverPanel) pushoverPanel.classList.add('hidden');
    if (emailPanel) emailPanel.classList.add('hidden');
    if (testPanel) testPanel.classList.add('hidden');

    const smtpServer = document.getElementById('smtp_server');
    const smtpPort = document.getElementById('smtp_port');
    const smtpUser = document.getElementById('smtp_user');
    const alertRecipient = document.getElementById('alert_recipient');
    const pushoverUser = document.getElementById('pushover_user_key');
    const pushoverApp = document.getElementById('pushover_app_key');

    if (smtpServer) smtpServer.required = false;
    if (smtpPort) smtpPort.required = false;
    if (smtpUser) smtpUser.required = false;
    if (alertRecipient) alertRecipient.required = false;
    if (pushoverUser) pushoverUser.required = false;
    if (pushoverApp) pushoverApp.required = false;

    if (val === 'pushover') {
        if (pushoverPanel) pushoverPanel.classList.remove('hidden');
        if (testPanel) testPanel.classList.remove('hidden');
        if (pushoverUser) pushoverUser.required = true;
        if (pushoverApp) pushoverApp.required = true;
    } else if (val === 'email') {
        if (emailPanel) emailPanel.classList.remove('hidden');
        if (testPanel) testPanel.classList.remove('hidden');
        if (smtpServer) smtpServer.required = true;
        if (smtpPort) smtpPort.required = true;
        if (smtpUser) smtpUser.required = true;
        if (alertRecipient) alertRecipient.required = true;
    }
}

/**
 * Sends a test notification to verify provider configuration.
 * @param {Event} [e]
 */
async function testNotification(e) {
    if (e) e.preventDefault();
    const statusDiv = document.getElementById('test_notification_status');
    const btn = document.getElementById('test_notification_btn');
    if (!statusDiv || !btn) return;

    const originalBtnContent = btn.innerHTML;
    setButtonLoading(btn, true, originalBtnContent, '<span class="material-symbols-outlined text-[18px] animate-spin">sync</span> Testing...');
    statusDiv.textContent = 'Sending test notification...';
    statusDiv.className = 'mt-2 text-center text-body-md font-semibold min-h-[24px] text-primary';

    const getVal = id => {
        const el = document.getElementById(id);
        return el ? el.value.trim() : '';
    };

    const formData = new FormData();
    formData.append('notification_provider', getVal('notification_provider'));
    formData.append('smtp_server', getVal('smtp_server'));
    formData.append('smtp_port', getVal('smtp_port'));
    formData.append('smtp_user', getVal('smtp_user'));
    formData.append('alert_recipient', getVal('alert_recipient'));
    formData.append('pushover_user_key', getVal('pushover_user_key'));
    formData.append('pushover_app_key', getVal('pushover_app_key'));

    try {
        const res = await apiFetch('/api/test-notification', { method: 'POST', body: formData });
        if (res.status === 401) { window.location.href = '/login'; return; }
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            statusDiv.textContent = '✓ ' + data.message;
            statusDiv.className = 'mt-2 text-center text-body-md font-semibold min-h-[24px] text-primary';
        } else {
            statusDiv.textContent = 'Error: ' + (data.detail || 'unknown error');
            statusDiv.className = 'mt-2 text-center text-body-md font-semibold min-h-[24px] text-error';
        }
    } catch (err) {
        console.error(err);
        statusDiv.textContent = 'Network error occurred.';
        statusDiv.className = 'mt-2 text-center text-body-md font-semibold min-h-[24px] text-error';
    } finally {
        setButtonLoading(btn, false, originalBtnContent);
    }
}

/**
 * Saves all user settings to the backend.
 * @param {Event} e
 */
async function saveSettings(e) {
    if (e) e.preventDefault();
    const statusDiv = document.getElementById('settings_status');
    const btn = document.getElementById('save_settings_btn');
    if (!statusDiv || !btn) return;

    const originalBtnContent = btn.innerHTML;
    setButtonLoading(btn, true, originalBtnContent, '<span class="material-symbols-outlined text-[18px] animate-spin">sync</span> Saving...');
    statusDiv.textContent = 'Saving…';
    statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-primary';

    const getVal = id => {
        const el = document.getElementById(id);
        return el ? el.value.trim() : '';
    };

    const formData = new FormData();
    formData.append('smtp_server', getVal('smtp_server'));
    formData.append('smtp_port', getVal('smtp_port'));
    formData.append('smtp_user', getVal('smtp_user'));
    formData.append('alert_recipient', getVal('alert_recipient'));
    formData.append('notification_provider', getVal('notification_provider'));
    formData.append('pushover_user_key', getVal('pushover_user_key'));
    formData.append('pushover_app_key', getVal('pushover_app_key'));

    // smtp_password is env-only, not sent to POST /api/settings
    formData.append('min_interval_seconds', getVal('min_interval_seconds'));
    formData.append('max_interval_seconds', getVal('max_interval_seconds'));
    formData.append('max_new_posts_per_cycle', getVal('max_new_posts_per_cycle'));
    formData.append('scan_target_candidates', getVal('scan_target_candidates'));
    formData.append('max_matches_per_cycle', getVal('max_matches_per_cycle'));
    formData.append('unmatched_recheck_hours', getVal('unmatched_recheck_hours'));
    formData.append('vision_max_images_per_post', getVal('vision_max_images_per_post'));
    formData.append('vision_on_text_miss', getVal('vision_on_text_miss') === 'true');
    formData.append('google_vision_enabled', getVal('google_vision_enabled') === 'true');
    formData.append('azure_vision_enabled', getVal('azure_vision_enabled') === 'true');
    formData.append('azure_vision_endpoint', getVal('azure_vision_endpoint'));
    formData.append('azure_vision_api_version', getVal('azure_vision_api_version'));
    formData.append('azure_vision_monthly_limit', getVal('azure_vision_monthly_limit'));
    formData.append('google_vision_monthly_limit', getVal('google_vision_monthly_limit'));

    try {
        const res = await apiFetch('/api/settings', { method: 'POST', body: formData });
        if (res.status === 401) { window.location.href = '/login'; return; }
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            statusDiv.textContent = '✓ Settings saved!';
            statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-primary';
            setTimeout(loadSettings, 1500);
        } else {
            statusDiv.textContent = 'Failed: ' + (data.detail || 'unknown error');
            statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-error';
        }
    } catch (err) {
        statusDiv.textContent = 'Network error.';
        statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-error';
    } finally {
        setButtonLoading(btn, false, originalBtnContent);
    }
}

/**
 * Confirms and clears all keyword-matched posts from database.
 */
async function confirmClearMatchedPosts() {
    if (!confirm('Are you sure you want to clear all keyword-matched posts from the database? This action is permanent and cannot be undone.')) return;
    const statusDiv = document.getElementById('db_status');
    if (!statusDiv) return;

    statusDiv.textContent = 'Clearing...';
    statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-on-surface-variant';
    try {
        const res = await apiFetch('/api/posts', { method: 'DELETE' });
        if (res.status === 401) { window.location.href = '/login'; return; }
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            statusDiv.textContent = '✓ Matching posts cleared successfully.';
            statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-primary';
            if (typeof selectedMatchIds !== 'undefined') selectedMatchIds.clear();
            if (typeof loadMatches === 'function') loadMatches();
            setTimeout(() => { statusDiv.textContent = ''; }, 3000);
        } else {
            statusDiv.textContent = 'Failed: ' + (data.detail || 'unknown error');
            statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-error';
        }
    } catch (err) {
        statusDiv.textContent = 'Network error.';
        statusDiv.className = 'mt-4 text-center text-body-md font-semibold min-h-[24px] text-error';
    }
}
