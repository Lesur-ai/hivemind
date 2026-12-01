// Reuse the existing #603 bounded LCS and escaped diff renderer.
const RULES_DIFF_CELL_LIMIT = 4000000, RULES_DIFF_CONTEXT = 3;
const safe = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const stateEmpty = () => '<p>No changes. The draft matches the current rules.</p>';
function diffRuleLines(before, after) {
    const a = String(before ?? '').split('\n');
    const b = String(after ?? '').split('\n');
    let start = 0;
    while (start < a.length && start < b.length && a[start] === b[start]) start++;
    let endA = a.length, endB = b.length;
    while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
    const n = endA - start, m = endB - start;
    const ops = [];
    for (let i = 0; i < start; i++) ops.push(['same', a[i], b[i]]);
    const simplified = n > 0 && m > 0 && n * m > RULES_DIFF_CELL_LIMIT;
    if (simplified) {
        for (let i = start; i < endA; i++) ops.push(['del', a[i], null]);
        for (let j = start; j < endB; j++) ops.push(['add', null, b[j]]);
    } else {
        // LCS lengths of the suffixes; at most 50,001 lines, so Uint16 fits.
        const width = m + 1;
        const lcs = new Uint16Array((n + 1) * width);
        for (let i = n - 1; i >= 0; i--) {
            for (let j = m - 1; j >= 0; j--) {
                lcs[i * width + j] = a[start + i] === b[start + j]
                    ? lcs[(i + 1) * width + j + 1] + 1
                    : Math.max(lcs[(i + 1) * width + j], lcs[i * width + j + 1]);
            }
        }
        let i = 0, j = 0;
        while (i < n || j < m) {
            if (i < n && j < m && a[start + i] === b[start + j]) { ops.push(['same', a[start + i], b[start + j]]); i++; j++; }
            else if (i < n && (j === m || lcs[(i + 1) * width + j] >= lcs[i * width + j + 1])) { ops.push(['del', a[start + i], null]); i++; }
            else { ops.push(['add', null, b[start + j]]); j++; }
        }
    }
    for (let i = endA, j = endB; i < a.length; i++, j++) ops.push(['same', a[i], b[j]]);
    // Pair the removed and added lines of each changed run.
    const rows = [];
    let added = 0, removed = 0, oldLine = 0, newLine = 0;
    for (let k = 0; k < ops.length;) {
        if (ops[k][0] === 'same') {
            oldLine++; newLine++;
            rows.push({ type: 'same', left: ops[k][1], right: ops[k][2], oldLine, newLine });
            k++;
            continue;
        }
        const dels = [], adds = [];
        for (; k < ops.length && ops[k][0] !== 'same'; k++) {
            if (ops[k][0] === 'del') dels.push(ops[k][1]); else adds.push(ops[k][2]);
        }
        removed += dels.length; added += adds.length;
        for (let r = 0; r < Math.max(dels.length, adds.length); r++) {
            const row = { type: 'change', left: r < dels.length ? dels[r] : null, right: r < adds.length ? adds[r] : null, oldLine: null, newLine: null };
            if (row.left !== null) row.oldLine = ++oldLine;
            if (row.right !== null) row.newLine = ++newLine;
            rows.push(row);
        }
    }
    return { rows, added, removed, simplified };
}

function renderRulesDiffCell(side, text, line) {
    if (text === null) return `<div class="sd-diff-cell sd-diff-cell--${side} sd-diff-cell--empty" aria-hidden="true"></div>`;
    const kind = side === 'old' ? 'Removed' : 'Added';
    return `<div class="sd-diff-cell sd-diff-cell--${side}"><span class="sd-diff-line">${safe(line)}</span><span class="sd-diff-mark" aria-hidden="true">${side === 'old' ? '−' : '+'}</span><span class="sd-diff-text"><span class="sr-only">${kind}: </span>${safe(text)}</span></div>`;
}

function renderRulesDiff(diff) {
    if (!diff.added && !diff.removed) return stateEmpty({ title: 'No changes', hint: 'The draft matches the current rules.', compact: true });
    const rows = diff.rows;
    const near = rows.map(() => false);
    rows.forEach((row, index) => {
        if (row.type !== 'change') return;
        for (let k = Math.max(0, index - RULES_DIFF_CONTEXT); k <= Math.min(rows.length - 1, index + RULES_DIFF_CONTEXT); k++) near[k] = true;
    });
    const html = [];
    for (let index = 0; index < rows.length;) {
        const row = rows[index];
        if (!near[index]) {
            let skipped = 0;
            while (index + skipped < rows.length && !near[index + skipped]) skipped++;
            // Collapsing fewer than three lines saves no space.
            if (skipped < 3) { for (let k = index; k < index + skipped; k++) near[k] = true; continue; }
            index += skipped;
            html.push(`<div class="sd-diff-row sd-diff-row--skip"><span>${safe(skipped)} unchanged ${skipped === 1 ? 'line' : 'lines'}</span></div>`);
            continue;
        }
        if (row.type === 'same') {
            html.push(`<div class="sd-diff-row"><div class="sd-diff-cell sd-diff-cell--same"><span class="sd-diff-line">${safe(row.oldLine)}</span><span class="sd-diff-text">${safe(row.left)}</span></div><div class="sd-diff-cell sd-diff-cell--same sd-diff-cell--echo"><span class="sd-diff-line">${safe(row.newLine)}</span><span class="sd-diff-text">${safe(row.right)}</span></div></div>`);
        } else {
            html.push(`<div class="sd-diff-row sd-diff-row--change">${renderRulesDiffCell('old', row.left, row.oldLine)}${renderRulesDiffCell('new', row.right, row.newLine)}</div>`);
        }
        index++;
    }
    const note = diff.simplified ? '<p class="body-small text-faint">These changes are too large to align line by line; the changed region is shown as removed, then added.</p>' : '';
    return `${note}<div class="sd-rules-diff" role="group" aria-label="Changes between the current and new rules"><div class="sd-diff-row sd-diff-row--head" aria-hidden="true"><span class="micro-label">Current</span><span class="micro-label">New</span></div>${html.join('')}</div>`;
}

export { diffRuleLines, renderRulesDiff };
