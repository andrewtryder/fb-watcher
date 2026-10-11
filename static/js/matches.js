/* ==========================================================================
   Matches, Posts Browsing, Search, Filters, Bulk Actions & Detail Drawer
   ========================================================================== */

let allMatches = [];
let matchesTotal = 0;
let matchesLimit = 25;
let matchesOffset = 0;
let matchesSearch = '';
let matchesSearchTimer = null;
let activeKeywordFilter = null;
let activeDetailId = null;
let lastFocusedBeforeDetail = null;
const selectedMatchIds = new Set();
let imagePreviewListenersBound = false;

function isMobileViewport() {
    return window.matchMedia('(max-width: 767px)').matches;
}

function sortByFoundDesc(posts) {
    return [...posts].sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
}

function parseImageUrls(raw) {
    if (!raw) return [];
    if (Array.isArray(raw)) return raw;
    try {
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed : [];
    } catch {
        return [];
    }
}

function getFilteredMatches() {
    return sortByFoundDesc(allMatches);
}

function updateMatchBadges(count) {
    const countBadge = document.getElementById('match_count_badge');
    const sideBadge = document.getElementById('side_match_badge');
    const mobBadge = document.getElementById('mob_match_badge');
    if (count > 0) {
        const label = count >= 200 ? '200+' : String(count);
        [countBadge, sideBadge, mobBadge].forEach(b => {
            if (b) {
                b.textContent = label;
                b.classList.remove('hidden');
            }
        });
    } else {
        [countBadge, sideBadge, mobBadge].forEach(b => {
            if (b) b.classList.add('hidden');
        });
    }
}

function updateBulkBar() {
    const bar = document.getElementById('matches_bulk_bar');
    const countEl = document.getElementById('matches_bulk_count');
    if (!bar || !countEl) return;
    if (selectedMatchIds.size > 0) {
        bar.classList.remove('hidden');
        countEl.textContent = `${selectedMatchIds.size} selected`;
    } else {
        bar.classList.add('hidden');
    }
}

function syncSelectAllCheckbox() {
    const selectAll = document.getElementById('matches_select_all');
    if (!selectAll) return;
    const visible = getFilteredMatches();
    if (visible.length === 0) {
        selectAll.checked = false;
        selectAll.indeterminate = false;
        return;
    }
    const selectedVisible = visible.filter(p => selectedMatchIds.has(p.id)).length;
    selectAll.checked = selectedVisible === visible.length;
    selectAll.indeterminate = selectedVisible > 0 && selectedVisible < visible.length;
}

function renderPhotoThumbs(post, options = {}) {
    const maxThumbs = options.maxThumbs ?? (isMobileViewport() ? 3 : 5);
    const urls = post.media_image_urls || parseImageUrls(post.image_urls);
    const thumbs = [];
    const seen = new Set();
    const thumbClass = 'match-thumb w-9 h-9 rounded object-cover border border-outline/60 cursor-pointer hover:border-primary/50 transition-colors';

    for (const url of urls) {
        if (thumbs.length >= maxThumbs || !url || seen.has(url)) continue;
        seen.add(url);
        const safeUrl = escapeHtml(url);
        thumbs.push(`
            <img src="${safeUrl}"
                 alt="Post photo"
                 class="${thumbClass}"
                 data-preview-src="${safeUrl}"
                 onclick="window.open('${safeUrl}','_blank')"
                 onerror="this.style.display='none'"/>`);
    }

    if (thumbs.length === 0) {
        return '<span class="text-xs text-on-surface-variant/50">—</span>';
    }
    return `<div class="flex flex-wrap gap-1 max-w-[120px] md:max-w-none">${thumbs.join('')}</div>`;
}

function positionImagePreview(thumb) {
    const tooltip = document.getElementById('image_preview_tooltip');
    if (!tooltip) return;

    const rect = thumb.getBoundingClientRect();
    const tw = tooltip.offsetWidth || 320;
    const th = tooltip.offsetHeight || 320;
    let left = rect.left + rect.width / 2 - tw / 2;
    let top = rect.top - th - 8;
    left = Math.max(8, Math.min(left, window.innerWidth - tw - 8));
    if (top < 8) top = rect.bottom + 8;
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
}

function showImagePreview(thumb) {
    if (!window.matchMedia('(min-width: 768px)').matches) return;
    const tooltip = document.getElementById('image_preview_tooltip');
    const previewImg = document.getElementById('image_preview_img');
    if (!tooltip || !previewImg) return;

    const src = thumb.dataset.previewSrc || thumb.src;
    if (!src) return;

    previewImg.onload = () => positionImagePreview(thumb);
    previewImg.src = src;
    tooltip.classList.remove('opacity-0');
    tooltip.classList.add('opacity-100');
    positionImagePreview(thumb);
}

function hideImagePreview() {
    const tooltip = document.getElementById('image_preview_tooltip');
    if (!tooltip) return;
    tooltip.classList.add('opacity-0');
    tooltip.classList.remove('opacity-100');
}

function setupImagePreviewListeners() {
    if (imagePreviewListenersBound) return;
    const tbody = document.getElementById('matches_table_body');
    if (!tbody) return;
    imagePreviewListenersBound = true;

    tbody.addEventListener('mouseover', (e) => {
        const thumb = e.target.closest('.match-thumb');
        if (thumb) showImagePreview(thumb);
    });

    tbody.addEventListener('mouseout', (e) => {
        const thumb = e.target.closest('.match-thumb');
        if (!thumb) return;
        const related = e.relatedTarget;
        if (related && related.closest && related.closest('.match-thumb')) return;
        hideImagePreview();
    });
}

function renderKeywordFilters(posts) {
    const bar = document.getElementById('keyword_filter_bar');
    const chips = document.getElementById('keyword_filter_chips');
    if (!bar || !chips) return;

    const counts = {};
    posts.forEach(p => {
        if (p.matched_keyword) {
            counts[p.matched_keyword] = (counts[p.matched_keyword] || 0) + 1;
        }
    });
    const keywords = Object.keys(counts).sort((a, b) => a.localeCompare(b));

    if (keywords.length === 0) {
        bar.classList.add('hidden');
        chips.innerHTML = '';
        return;
    }

    bar.classList.remove('hidden');
    const chipClass = (active) => active
        ? 'px-3 py-1.5 rounded-full bg-primary/15 text-primary border border-primary/30 text-xs font-bold cursor-pointer transition-colors'
        : 'px-3 py-1.5 rounded-full bg-surface-variant text-on-surface-variant border border-outline text-xs font-medium cursor-pointer hover:border-primary/30 hover:text-on-surface transition-colors';

    chips.innerHTML = '';
    const allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = chipClass(!activeKeywordFilter);
    allBtn.textContent = `All (${posts.length})`;
    allBtn.onclick = () => setKeywordFilter(null);
    chips.appendChild(allBtn);

    keywords.forEach(kw => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = chipClass(activeKeywordFilter === kw);
        btn.textContent = `${kw} (${counts[kw]})`;
        btn.onclick = () => setKeywordFilter(kw);
        chips.appendChild(btn);
    });
}

function setKeywordFilter(keyword) {
    activeKeywordFilter = keyword;
    matchesOffset = 0;
    loadMatches();
}

function highlightKeywordSafe(text, keyword) {
    const raw = text || '';
    const safe = escapeHtml(raw);
    if (!keyword) return safe;
    const escapedKw = keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    if (!escapedKw) return safe;
    return safe.replace(new RegExp(`(${escapedKw})`, 'ig'), '<mark class="match-highlight">$1</mark>');
}

function postTextPreview(post) {
    const body = post.body || '';
    if (!body.trim()) return '<span class="text-on-surface-variant/60 italic">(No text captured)</span>';
    return highlightKeywordSafe(body, post.matched_keyword);
}

function linkStatusLabel(post) {
    if (post.url && post.link_valid !== 0) return 'Valid exact post link';
    if (post.group_fallback_url || post.group_url) return 'Exact post link unavailable; group fallback available';
    return 'No navigation target available';
}

function renderLinkButton(post) {
    const title = escapeHtml(linkStatusLabel(post));
    if (post.url && post.link_valid !== 0) {
        return `<a href="${escapeHtml(post.url)}" target="_blank" rel="noopener"
                  class="inline-flex items-center justify-center w-8 h-8 rounded text-primary hover:bg-primary/10 transition-colors"
                  title="${title}" aria-label="${title}" onclick="event.stopPropagation()">
                  <span class="material-symbols-outlined text-[18px]">open_in_new</span>
               </a>`;
    }
    const fallback = post.group_fallback_url || post.group_url;
    if (fallback) {
        return `<a href="${escapeHtml(fallback)}" target="_blank" rel="noopener"
                  class="inline-flex items-center justify-center w-8 h-8 rounded text-tertiary hover:bg-tertiary/10 transition-colors"
                  title="${title}" aria-label="${title}" onclick="event.stopPropagation()">
                  <span class="material-symbols-outlined text-[18px]">travel_explore</span>
               </a>`;
    }
    return `<span class="inline-flex items-center justify-center w-8 h-8 rounded text-on-surface-variant/45" title="${title}" aria-label="${title}"><span class="material-symbols-outlined text-[18px]">link_off</span></span>`;
}

function renderMatchesTable() {
    const tbody = document.getElementById('matches_table_body');
    const tableWrap = document.getElementById('matches_table_wrap');
    const emptyState = document.getElementById('matches_empty');
    if (!tbody || !tableWrap || !emptyState) return;

    const posts = getFilteredMatches();
    tbody.innerHTML = '';

    if (allMatches.length === 0) {
        tableWrap.classList.add('hidden');
        emptyState.classList.remove('hidden');
        updateBulkBar();
        syncSelectAllCheckbox();
        return;
    }

    tableWrap.classList.remove('hidden');
    emptyState.classList.add('hidden');

    if (posts.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="9" class="px-4 py-10 text-center text-on-surface-variant text-sm">
                    No matches for this keyword filter.
                </td>
            </tr>`;
        updateBulkBar();
        syncSelectAllCheckbox();
        return;
    }

    posts.forEach(p => {
        const row = document.createElement('tr');
        row.className = 'border-b border-outline/50 hover:bg-surface-container-high/60 transition-colors cursor-pointer';
        row.dataset.postId = p.id;
        row.tabIndex = 0;
        row.setAttribute('aria-label', `View match from ${p.author || 'Anonymous'}`);
        row.addEventListener('click', (event) => {
            if (event.target.closest('a,button,input,img')) return;
            openMatchDetail(p.id);
        });
        row.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                openMatchDetail(p.id);
            }
        });

        const isSelected = selectedMatchIds.has(p.id);
        const kwPill = p.matched_keyword
            ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-primary/12 text-primary border border-primary/20 text-xs font-bold">${escapeHtml(p.matched_keyword)}</span>`
            : '<span class="text-on-surface-variant/50 text-xs">—</span>';

        const linkBtn = renderLinkButton(p);
        const viewBtn = `
            <button type="button" onclick="event.stopPropagation(); openMatchDetail(${p.id})"
                    class="inline-flex items-center justify-center w-8 h-8 rounded text-on-surface-variant hover:text-primary hover:bg-primary/10 transition-colors cursor-pointer"
                    title="View match details" aria-label="View match details">
                <span class="material-symbols-outlined text-[18px]">visibility</span>
            </button>`;

        const deleteBtn = `
            <button type="button" onclick="event.stopPropagation(); deletePost(${p.id})"
                    class="inline-flex items-center justify-center w-8 h-8 rounded text-on-surface-variant hover:text-error hover:bg-error/10 transition-colors cursor-pointer"
                    title="Delete match" aria-label="Delete match">
                <span class="material-symbols-outlined text-[18px]">delete</span>
            </button>`;

        const foundText = escapeHtml(getRelativeTime(p.created_at));

        row.innerHTML = `
            <td class="px-2 md:px-3 py-3 align-middle">
                <input type="checkbox" class="match-row-checkbox rounded border-outline bg-surface-container-low text-primary focus:ring-primary cursor-pointer"
                       data-post-id="${p.id}" ${isSelected ? 'checked' : ''} onchange="toggleRowSelect(${p.id}, this.checked)"/>
            </td>
            <td class="px-2 md:px-3 py-3 align-middle min-w-0">
                <div class="text-sm text-on-surface font-medium truncate" title="${escapeHtml(p.author || 'Anonymous')}">${escapeHtml(p.author || 'Anonymous')}</div>
                <div class="md:hidden flex flex-col gap-1 mt-1">
                    ${kwPill}
                    <div class="post-text-preview text-xs text-on-surface-variant">${postTextPreview(p)}</div>
                    <span class="text-xs text-on-surface-variant">${foundText}</span>
                </div>
            </td>
            <td class="px-2 md:px-3 py-3 align-middle min-w-[220px] max-w-[380px]">
                <div class="post-text-preview text-sm text-on-surface-variant">${postTextPreview(p)}</div>
            </td>
            <td class="hidden md:table-cell px-3 py-3 align-middle">${kwPill}</td>
            <td class="hidden md:table-cell px-3 py-3 align-middle text-xs text-on-surface-variant whitespace-nowrap">${foundText}</td>
            <td class="px-2 md:px-3 py-3 align-middle">${renderPhotoThumbs(p)}</td>
            <td class="md:hidden px-2 py-3 align-middle text-center">
                <div class="flex items-center justify-center gap-0.5">${viewBtn}${linkBtn}${deleteBtn}</div>
            </td>
            <td class="hidden md:table-cell px-3 py-3 align-middle text-center">${linkBtn}</td>
            <td class="hidden md:table-cell px-3 py-3 align-middle text-center">${deleteBtn}</td>`;
        tbody.appendChild(row);
    });

    updateBulkBar();
    syncSelectAllCheckbox();
    setupImagePreviewListeners();
}

function toggleSelectAll(checked) {
    const visible = getFilteredMatches();
    if (checked) {
        visible.forEach(p => selectedMatchIds.add(p.id));
    } else {
        visible.forEach(p => selectedMatchIds.delete(p.id));
    }
    renderMatchesTable();
}

function toggleRowSelect(id, checked) {
    if (checked) selectedMatchIds.add(id);
    else selectedMatchIds.delete(id);
    updateBulkBar();
    syncSelectAllCheckbox();
}

async function deletePost(id, options = {}) {
    if (!options.confirmed && !confirm('Delete this match? This cannot be undone.')) return;
    try {
        const res = await apiFetch(`/api/posts/${id}`, { method: 'DELETE' });
        if (res.status === 401) { window.location.href = '/login'; return; }
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            alert('Failed to delete: ' + (data.detail || res.statusText));
            return;
        }
        selectedMatchIds.delete(id);
        await loadMatches();
    } catch (err) {
        console.error('Error deleting post:', err);
        alert('Network error while deleting.');
    }
}

async function deleteSelectedPosts() {
    const ids = Array.from(selectedMatchIds);
    if (ids.length === 0) return;
    if (!confirm(`Delete ${ids.length} selected match${ids.length === 1 ? '' : 'es'}? This cannot be undone.`)) return;
    try {
        const res = await apiFetch('/api/posts/bulk-delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids }),
        });
        if (res.status === 401) { window.location.href = '/login'; return; }
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            alert('Failed to delete: ' + (data.detail || res.statusText));
            return;
        }
        selectedMatchIds.clear();
        await loadMatches();
    } catch (err) {
        console.error('Error bulk deleting posts:', err);
        alert('Network error while deleting.');
    }
}

async function loadMatches() {
    try {
        const params = new URLSearchParams({
            matched_only: 'true',
            limit: String(matchesLimit),
            offset: String(matchesOffset),
        });
        if (activeKeywordFilter) params.set('matched_keyword', activeKeywordFilter);
        if (matchesSearch.trim()) params.set('search', matchesSearch.trim());
        const res = await fetch(`/api/posts?${params.toString()}`);
        if (res.status === 401) { window.location.href = '/login'; return; }
        const payload = await res.json();
        allMatches = sortByFoundDesc(payload.items || []);
        matchesTotal = payload.total || 0;
        matchesLimit = payload.limit || matchesLimit;
        matchesOffset = payload.offset || 0;
        updateMatchBadges(matchesTotal);
        renderKeywordFilters(allMatches);
        renderMatchesTable();
        renderMatchesPagination();
    } catch (err) {
        console.error('Error loading matches:', err);
    }
}

function renderMatchesPagination() {
    const wrap = document.getElementById('matches_pagination');
    const summary = document.getElementById('matches_page_summary');
    const prev = document.getElementById('matches_prev_btn');
    const next = document.getElementById('matches_next_btn');
    if (!wrap || !summary || !prev || !next) return;
    if (matchesTotal <= 0) {
        wrap.classList.add('hidden');
        return;
    }
    wrap.classList.remove('hidden');
    const start = matchesOffset + 1;
    const end = Math.min(matchesOffset + allMatches.length, matchesTotal);
    summary.textContent = `Showing ${start}-${end} of ${matchesTotal}`;
    prev.disabled = matchesOffset <= 0;
    next.disabled = matchesOffset + matchesLimit >= matchesTotal;
}

function changeMatchesPage(direction) {
    const nextOffset = matchesOffset + direction * matchesLimit;
    matchesOffset = Math.max(0, Math.min(nextOffset, Math.max(0, matchesTotal - 1)));
    loadMatches();
}

function setMatchesPageSize(value) {
    const parsed = Number(value);
    matchesLimit = [25, 50, 100].includes(parsed) ? parsed : 25;
    matchesOffset = 0;
    loadMatches();
}

function queueMatchesSearch() {
    const input = document.getElementById('matches_search');
    matchesSearch = input ? input.value : '';
    clearTimeout(matchesSearchTimer);
    matchesSearchTimer = setTimeout(() => {
        matchesOffset = 0;
        loadMatches();
    }, 250);
}

function openMatchDetail(id) {
    const post = allMatches.find(p => p.id === id);
    if (!post) return;
    activeDetailId = id;
    lastFocusedBeforeDetail = document.activeElement;
    renderMatchDetail(post);
    const overlay = document.getElementById('match_detail_overlay');
    const drawer = document.getElementById('match_detail_drawer');
    if (!overlay || !drawer) return;
    overlay.classList.remove('hidden');
    overlay.setAttribute('aria-hidden', 'false');
    drawer.focus();
}

function closeMatchDetail() {
    const overlay = document.getElementById('match_detail_overlay');
    if (!overlay) return;
    overlay.classList.add('hidden');
    overlay.setAttribute('aria-hidden', 'true');
    activeDetailId = null;
    if (lastFocusedBeforeDetail && lastFocusedBeforeDetail.focus) {
        lastFocusedBeforeDetail.focus();
    }
}

function navigateMatchDetail(direction) {
    if (!activeDetailId) return;
    const posts = getFilteredMatches();
    const index = posts.findIndex(p => p.id === activeDetailId);
    if (index < 0) return;
    const nextIndex = Math.max(0, Math.min(posts.length - 1, index + direction));
    if (nextIndex !== index) openMatchDetail(posts[nextIndex].id);
}

function detailMeta(label, value) {
    return `<div><dt class="text-[10px] uppercase tracking-wider text-on-surface-variant">${escapeHtml(label)}</dt><dd class="mt-1 text-sm text-on-surface break-words">${value || '<span class="text-on-surface-variant/60">--</span>'}</dd></div>`;
}

function renderMediaGallery(post) {
    const urls = post.media_image_urls || [];
    if (!urls.length) return '<p class="text-sm text-on-surface-variant/70">No post media captured.</p>';
    return `<div class="grid grid-cols-2 md:grid-cols-3 gap-2">${urls.map((url, i) => `
        <a href="${escapeHtml(url)}" target="_blank" rel="noopener" class="block aspect-square rounded overflow-hidden border border-outline bg-surface-container-low">
            <img src="${escapeHtml(url)}" alt="Post media ${i + 1}" class="w-full h-full object-cover" loading="lazy"/>
        </a>`).join('')}</div>`;
}

function renderScreenshotSection(post) {
    if (!post.screenshot_available) return '<p class="text-sm text-on-surface-variant/70">No captured card screenshot available.</p>';
    const screenshotUrl = post.screenshot_url || `/api/posts/${post.id}/screenshot`;
    return `<a href="${escapeHtml(screenshotUrl)}" target="_blank" rel="noopener" class="block rounded overflow-hidden border border-outline bg-surface-container-low">
        <img src="${escapeHtml(screenshotUrl)}" alt="Captured post card screenshot" class="w-full max-h-[420px] object-contain bg-black/20"/>
    </a>`;
}

function renderMatchDetail(post) {
    const content = document.getElementById('match_detail_content');
    const title = document.getElementById('match_detail_title');
    const subtitle = document.getElementById('match_detail_subtitle');
    if (!content || !title || !subtitle) return;

    title.textContent = post.author || 'Anonymous';
    subtitle.textContent = post.group_name || post.group_url || 'Facebook group';
    const bodyHtml = post.body && post.body.trim()
        ? highlightKeywordSafe(post.body, post.matched_keyword)
        : '<span class="text-on-surface-variant/70 italic">(No text captured)</span>';
    const linkTarget = post.url || post.group_fallback_url || post.group_url;
    const linkHtml = linkTarget
        ? `<a href="${escapeHtml(linkTarget)}" target="_blank" rel="noopener" class="text-primary underline">${escapeHtml(linkStatusLabel(post))}</a>`
        : escapeHtml(linkStatusLabel(post));

    content.innerHTML = `
        <dl class="grid grid-cols-1 md:grid-cols-2 gap-4">
            ${detailMeta('Author', escapeHtml(post.author || 'Anonymous'))}
            ${detailMeta('Facebook group', escapeHtml(post.group_name || post.group_url || '--'))}
            ${detailMeta('Matched keyword', post.matched_keyword ? `<span class="inline-flex px-2 py-0.5 rounded bg-primary/15 text-primary border border-primary/20">${escapeHtml(post.matched_keyword)}</span>` : null)}
            ${detailMeta('Facebook post time', escapeHtml(post.fb_post_time || '--'))}
            ${detailMeta('Watcher discovery time', escapeHtml(formatDate(post.created_at) || '--'))}
            ${detailMeta('Facebook post ID', escapeHtml(post.fb_post_id || '--'))}
            ${detailMeta('Post link status', linkHtml)}
            ${detailMeta('Link source', escapeHtml(post.link_source || 'unavailable'))}
        </dl>
        ${post.link_error ? `<div class="rounded border border-tertiary/25 bg-tertiary/10 p-3 text-sm text-tertiary">${escapeHtml(post.link_error)}</div>` : ''}
        <section class="space-y-2">
            <h4 class="text-sm font-semibold text-on-surface">Full post body</h4>
            <div class="max-h-[280px] overflow-y-auto rounded border border-outline bg-surface-container-low p-4 text-sm leading-6 whitespace-pre-wrap text-on-surface">${bodyHtml}</div>
        </section>
        <section class="space-y-2">
            <h4 class="text-sm font-semibold text-on-surface">Post media</h4>
            ${renderMediaGallery(post)}
        </section>
        <section class="space-y-2">
            <h4 class="text-sm font-semibold text-on-surface">Captured post card</h4>
            ${renderScreenshotSection(post)}
        </section>
        <div class="flex items-center justify-between gap-3 pt-2 border-t border-outline">
            <div class="flex items-center gap-2">
                <button type="button" onclick="navigateMatchDetail(-1)" class="inline-flex items-center gap-1 px-3 py-2 rounded border border-outline hover:bg-surface-variant text-sm">
                    <span class="material-symbols-outlined text-[18px]">chevron_left</span> Previous
                </button>
                <button type="button" onclick="navigateMatchDetail(1)" class="inline-flex items-center gap-1 px-3 py-2 rounded border border-outline hover:bg-surface-variant text-sm">
                    Next <span class="material-symbols-outlined text-[18px]">chevron_right</span>
                </button>
            </div>
            <button type="button" onclick="deletePostFromDetail(${post.id})" class="inline-flex items-center gap-1 px-3 py-2 rounded border border-error/30 bg-error/10 text-error hover:bg-error/20 text-sm">
                <span class="material-symbols-outlined text-[18px]">delete</span> Delete
            </button>
        </div>`;
}

async function deletePostFromDetail(id) {
    if (!confirm('Delete this match? This cannot be undone.')) return;
    closeMatchDetail();
    await deletePost(id, { confirmed: true });
}

// Modal trap and key listener
document.addEventListener('keydown', (event) => {
    const overlay = document.getElementById('match_detail_overlay');
    if (!overlay || overlay.classList.contains('hidden')) return;
    if (event.key === 'Escape') {
        event.preventDefault();
        closeMatchDetail();
    } else if (event.key === 'ArrowLeft') {
        event.preventDefault();
        navigateMatchDetail(-1);
    } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        navigateMatchDetail(1);
    } else if (event.key === 'Tab') {
        const focusables = overlay.querySelectorAll('a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"])');
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    }
});
