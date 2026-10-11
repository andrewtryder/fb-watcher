/* ==========================================================================
   Groups and Keywords Management
   ========================================================================== */

/**
 * Loads all watched Facebook groups and renders their cards.
 */
async function loadGroups() {
    try {
        const res = await fetch('/api/groups');
        if (res.status === 401) { window.location.href = '/login'; return; }
        const groups = await res.json();
        const list = document.getElementById('groups_list');
        if (!list) return;
        list.innerHTML = '';

        if (groups.length === 0) {
            list.innerHTML = `<div class="py-12 text-center text-on-surface-variant flex flex-col items-center gap-2">
                <span class="material-symbols-outlined text-4xl opacity-40">groups</span>
                <p>No watched groups yet. Add one above.</p></div>`;
            return;
        }

        groups.forEach(g => {
            const card = document.createElement('div');
            card.className = 'bg-surface-container border border-outline rounded-xl p-6 mb-4';
            card.dataset.groupId = g.id;

            const matchBadge = g.hits_count > 0
                ? `<span class="px-2 py-0.5 bg-primary/12 text-primary border border-primary/20 rounded text-code font-code text-[11px] shrink-0">${g.hits_count} ${g.hits_count === 1 ? 'match' : 'matches'}</span>`
                : `<span class="px-2 py-0.5 bg-surface-variant text-on-surface-variant border border-outline rounded text-code font-code text-[11px] shrink-0">0 matches</span>`;

            card.innerHTML = `
                <div class="flex items-start justify-between mb-2">
                    <div class="min-w-0 pr-3 flex-1">
                        <div class="flex items-center gap-3 mb-1" id="group-title-container-${g.id}">
                            <h4 class="text-headline-sm font-bold text-on-surface truncate">${escapeHtml(g.name)}</h4>
                            <button onclick="startEditGroupTitle(${g.id})" class="text-on-surface-variant hover:text-primary transition-colors p-1 rounded hover:bg-surface-variant cursor-pointer shrink-0" title="Edit group name" aria-label="Edit group name">
                                <span class="material-symbols-outlined text-[16px]">edit</span>
                            </button>
                            ${matchBadge}
                        </div>
                        <div class="flex items-center gap-2 mb-1 hidden" id="group-title-edit-${g.id}">
                            <input id="group-title-input-${g.id}" type="text" value="${escapeHtml(g.name)}" class="bg-surface-container-low border border-outline text-on-surface text-body-md rounded py-1 px-2 focus:outline-none focus:border-primary text-sm font-bold w-full max-w-xs"/>
                            <button onclick="saveGroupTitle(${g.id})" class="text-primary hover:text-primary-container transition-colors p-1 rounded hover:bg-surface-variant cursor-pointer" title="Save" aria-label="Save group name">
                                <span class="material-symbols-outlined text-[18px]">check</span>
                            </button>
                            <button onclick="cancelEditGroupTitle(${g.id})" class="text-on-surface-variant hover:text-error transition-colors p-1 rounded hover:bg-surface-variant cursor-pointer" title="Cancel" aria-label="Cancel editing group name">
                                <span class="material-symbols-outlined text-[18px]">close</span>
                            </button>
                        </div>
                        <p class="text-xs text-on-surface-variant/60 font-mono truncate max-w-xs">${escapeHtml(g.url)}</p>
                    </div>
                    <button onclick="deleteGroup(${g.id})" class="text-on-surface-variant hover:text-error transition-colors p-1 rounded hover:bg-surface-variant cursor-pointer shrink-0" title="Delete group" aria-label="Delete group">
                        <span class="material-symbols-outlined text-[20px]">delete</span>
                    </button>
                </div>`;

            list.appendChild(card);
        });
    } catch (err) {
        console.error('Error loading groups:', err);
    }
}

function startEditGroupTitle(id) {
    const container = document.getElementById(`group-title-container-${id}`);
    const edit = document.getElementById(`group-title-edit-${id}`);
    const input = document.getElementById(`group-title-input-${id}`);
    if (container) container.classList.add('hidden');
    if (edit) edit.classList.remove('hidden');
    if (input) input.focus();
}

function cancelEditGroupTitle(id) {
    const container = document.getElementById(`group-title-container-${id}`);
    const edit = document.getElementById(`group-title-edit-${id}`);
    if (container) container.classList.remove('hidden');
    if (edit) edit.classList.add('hidden');
}

async function saveGroupTitle(id) {
    const input = document.getElementById(`group-title-input-${id}`);
    if (!input) return;
    const newName = input.value.trim();
    if (!newName) {
        alert('Group name cannot be empty');
        return;
    }
    try {
        const formData = new FormData();
        formData.append('name', newName);
        const res = await apiFetch(`/api/groups/${id}`, {
            method: 'POST',
            body: formData
        });
        if (res.status === 401) { window.location.href = '/login'; return; }
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            loadGroups();
            if (typeof loadFeed === 'function') loadFeed();
        } else {
            alert('Failed to save group title: ' + (data.detail || 'unknown error'));
        }
    } catch (err) {
        console.error('Error saving group title:', err);
        alert('Network error saving group title');
    }
}

async function addGroup(e) {
    if (e) e.preventDefault();
    const nameInput = document.getElementById('group_name_input');
    const urlInput = document.getElementById('group_url_input');
    const btn = document.getElementById('add_group_btn');
    if (!nameInput || !urlInput || !btn) return;

    const name = nameInput.value.trim(), url = urlInput.value.trim();
    if (!name || !url) return;

    const originalBtnContent = btn.innerHTML;
    setButtonLoading(btn, true, originalBtnContent, '<span class="material-symbols-outlined text-[18px] animate-spin">sync</span> Adding...');
    const formData = new FormData();
    formData.append('name', name);
    formData.append('url', url);

    try {
        const res = await apiFetch('/api/groups', { method: 'POST', body: formData });
        if (res.ok) {
            nameInput.value = '';
            urlInput.value = '';
            await loadGroups();
        } else {
            const d = await res.json().catch(() => ({}));
            alert(d.detail || 'Error adding group');
        }
    } catch (err) {
        console.error(err);
        alert('Network error adding group');
    } finally {
        setButtonLoading(btn, false, originalBtnContent);
    }
}

async function deleteGroup(id) {
    if (!confirm('Delete this group?')) return;
    try {
        const res = await apiFetch(`/api/groups/${id}`, { method: 'DELETE' });
        if (res.ok) loadGroups();
    } catch (err) {
        console.error(err);
    }
}

async function loadGlobalKeywords() {
    try {
        const res = await fetch('/api/keywords');
        if (res.status === 401) { window.location.href = '/login'; return; }
        const keywords = await res.json();
        const list = document.getElementById('global_keywords_list');
        if (!list) return;
        list.innerHTML = '';

        if (keywords.length === 0) {
            list.innerHTML = '<span class="text-xs text-on-surface-variant/50 italic">No global keywords configured.</span>';
            return;
        }

        keywords.forEach(kw => {
            const chip = document.createElement('span');
            chip.className = 'kw-chip';
            chip.id = `kw-chip-${kw.id}`;

            const badge = kw.hits_count > 0
                ? `<span class="ml-1.5 px-1.5 py-0.5 bg-primary/20 text-[9px] font-bold rounded-full text-primary">${kw.hits_count}</span>`
                : '';

            chip.innerHTML = `
                <span class="material-symbols-outlined text-[13px]">label</span>
                ${escapeHtml(kw.word)}
                ${badge}
                <button onclick="deleteKeyword(${kw.id})" title="Remove keyword" aria-label="Remove ${escapeHtml(kw.word)}">
                    <span class="material-symbols-outlined text-[14px]">close</span>
                </button>`;
            list.appendChild(chip);
        });
    } catch (err) {
        console.error('Error loading global keywords:', err);
    }
}

async function addGlobalKeyword(e) {
    if (e) e.preventDefault();
    const input = document.getElementById('global_keyword_input');
    const btn = document.getElementById('add_keyword_btn');
    if (!input || !btn) return;

    const word = (input.value || '').trim();
    if (!word) return;

    const originalBtnContent = btn.innerHTML;
    setButtonLoading(btn, true, originalBtnContent);
    const formData = new FormData();
    formData.append('word', word);
    try {
        const res = await apiFetch('/api/keywords', { method: 'POST', body: formData });
        if (res.ok) {
            input.value = '';
            await loadGlobalKeywords();
        } else {
            const d = await res.json().catch(() => ({}));
            alert(d.detail || 'Error adding keyword');
        }
    } catch (err) {
        console.error(err);
        alert('Network error adding keyword');
    } finally {
        setButtonLoading(btn, false, originalBtnContent);
    }
}

async function deleteKeyword(id) {
    try {
        const chip = document.getElementById(`kw-chip-${id}`);
        if (chip) { chip.style.opacity = '0.4'; chip.style.pointerEvents = 'none'; }
        const res = await apiFetch(`/api/keywords/${id}`, { method: 'DELETE' });
        if (res.ok) {
            loadGlobalKeywords();
        } else {
            if (chip) { chip.style.opacity = ''; chip.style.pointerEvents = ''; }
        }
    } catch (err) {
        console.error(err);
    }
}
