/** Statistical Dashboard model (#698, contract §3, §7, §10): the pure data
 * semantics shared by the Dashboard view, its charts and its panels. No DOM,
 * no I/O, no storage. Every formatter renders a missing value as an em dash,
 * never as zero (§3.12), and no figure is computed here that the server did not
 * return: this module only selects, labels and formats. */
(function () {
    'use strict';

    const DASH = '—';
    const MINUS = '−';
    const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

    const WINDOWS = Object.freeze(['24h', '7d', '30d']);
    const WINDOW_LABELS = Object.freeze({ '24h': '24 hours', '7d': '7 days', '30d': '30 days' });
    const FAMILIES = Object.freeze(['short', 'consolidation', 'compaction', 'long_document', 'long_archive']);
    const OP_FAMILIES = Object.freeze(FAMILIES.slice(1));
    const FAMILY_LABELS = Object.freeze({
        short: 'SHORT notes', consolidation: 'Consolidations', compaction: 'Compactions',
        long_document: 'LONG documents', long_archive: 'LONG archives',
    });
    const FAMILY_SINGULAR = Object.freeze({
        short: 'SHORT note', consolidation: 'Consolidation', compaction: 'Compaction',
        long_document: 'LONG document', long_archive: 'LONG archive',
    });
    const TIMING_ABSENCE = Object.freeze({ empty: 'No matching runs recorded.', unreported: 'No timings reported.', unavailable: 'Timing data unavailable.' });
    const TERMINAL = Object.freeze(['succeeded', 'partial', 'failed', 'cancelled', 'no_action', 'skipped', 'unknown']);
    const ACTIVE = Object.freeze(['queued', 'running', 'blocked']);
    const OUTCOME_LABELS = Object.freeze({
        succeeded: 'Succeeded', partial: 'Partial', failed: 'Failed', cancelled: 'Cancelled',
        no_action: 'No action', skipped: 'Skipped', unknown: 'Unknown',
        queued: 'Queued', running: 'Running', blocked: 'Blocked', all_terminal: 'All terminal results', executed: 'Executed results',
    });
    const OUTCOME_SEVERITY = Object.freeze({
        succeeded: 'ok', partial: 'warn', failed: 'error', cancelled: 'neutral', no_action: 'neutral',
        skipped: 'neutral', unknown: 'warn', queued: 'active', running: 'active', blocked: 'warn',
    });
    const ORIGINS = Object.freeze(['manual', 'automatic', 'gc']);
    const ORIGIN_LABELS = Object.freeze({ manual: 'Manual', automatic: 'Automatic', gc: 'Garbage collection' });
    const RANK_BY = Object.freeze(['operations', 'notes_received', 'notes_processed']);
    const RANK_LABELS = Object.freeze({
        operations: 'Operations', notes_received: 'Notes received', notes_processed: 'Notes processed',
    });
    const DURATION_EDGES_S = Object.freeze([0, 30, 60, 120, 300, 600, 900, 1800, 3600]);
    const PAGE_SIZES = Object.freeze([25, 50, 100]);
    const MAX_SPACE_IDS = 100;
    const MAX_RANGE_MS = 31 * 24 * 3600 * 1000;

    const isObj = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    const isNum = value => typeof value === 'number' && Number.isFinite(value);
    const isCount = value => Number.isSafeInteger(value) && value >= 0;
    const text = value => (typeof value === 'string' ? value : value == null ? '' : String(value));
    const own = (object, key) => isObj(object) && Object.prototype.hasOwnProperty.call(object, key);

    // ═══════════════ Filters and tool arguments ═══════════════

    function defaultFilters() {
        return { window: '7d', space: '', family: '', outcome: '', rankBy: 'operations' };
    }

    // Table-only overrides (a bucket, cell, bar or Inspect button narrows the table, not the page).
    function defaultTable() {
        return { origin: '', family: '', space: '', range: null, minDuration: null, maxDuration: null, limit: 50 };
    }

    function normalizeFilters(raw) {
        const value = isObj(raw) ? raw : {};
        const outcomes = new Set([...TERMINAL, 'active', 'all_terminal', 'executed']);
        return {
            window: WINDOWS.includes(value.window) ? value.window : '7d',
            space: typeof value.space === 'string' && SPACE_ID_RE.test(value.space) ? value.space : '',
            family: FAMILIES.includes(value.family) ? value.family : '',
            outcome: outcomes.has(value.outcome) ? value.outcome : '',
            rankBy: RANK_BY.includes(value.rankBy) ? value.rankBy : 'operations',
        };
    }

    function normalizeTable(raw) {
        const value = isObj(raw) ? raw : {};
        const range = isObj(value.range) && Number.isFinite(Date.parse(value.range.from))
            && Number.isFinite(Date.parse(value.range.to))
            && Date.parse(value.range.from) < Date.parse(value.range.to)
            && Date.parse(value.range.to) - Date.parse(value.range.from) <= MAX_RANGE_MS
            ? { from: value.range.from, to: value.range.to, label: text(value.range.label).slice(0, 120) } : null;
        const min = isNum(value.minDuration) && value.minDuration >= 0 ? value.minDuration : null;
        const max = isNum(value.maxDuration) && value.maxDuration >= 0 ? value.maxDuration : null;
        const ordered = min !== null && max !== null && min > max;
        return {
            origin: ORIGINS.includes(value.origin) ? value.origin : '',
            family: OP_FAMILIES.includes(value.family) ? value.family : '',
            space: typeof value.space === 'string' && SPACE_ID_RE.test(value.space) ? value.space : '',
            range,
            minDuration: ordered ? null : min,
            maxDuration: ordered ? null : max,
            limit: PAGE_SIZES.includes(value.limit) ? value.limit : 50,
        };
    }

    function outcomesArg(outcome) {
        if (outcome === 'active') return [...ACTIVE].sort().join(',');
        if (outcome === 'all_terminal') return TERMINAL.join(',');
        if (outcome === 'executed') return 'succeeded,partial,failed';
        return TERMINAL.includes(outcome) ? outcome : '';
    }

    function summaryArgs(filters) {
        const f = normalizeFilters(filters);
        return {
            window: f.window, space_ids: f.space, families: f.family, outcomes: outcomesArg(f.outcome),
            rank_by: f.rankBy, compare: true,
        };
    }

    // SHORT admissions are not operations (§4.1): a SHORT-only filter has no table,
    // unless the table narrows itself to an operation family.
    function operationsApplicable(filters, table) {
        return normalizeTable(table).family !== '' || normalizeFilters(filters).family !== 'short';
    }

    function operationsArgs(filters, table, cursor) {
        const f = normalizeFilters(filters);
        const t = normalizeTable(table);
        const args = { limit: t.limit };
        if (t.range) { args.from_time = t.range.from; args.to_time = t.range.to; } else args.window = f.window;
        const space = t.space || f.space;
        if (space) args.space_ids = space;
        const family = t.family || f.family;
        if (family) args.families = family;
        const outcomes = outcomesArg(f.outcome);
        if (outcomes) args.outcomes = outcomes;
        if (t.origin) args.origin = t.origin;
        if (t.minDuration !== null) args.min_duration_s = t.minDuration;
        if (t.maxDuration !== null) args.max_duration_s = t.maxDuration;
        if (typeof cursor === 'string' && cursor) args.cursor = cursor;
        return args;
    }

    // Active work strip (#651, #779): consolidations and manual compactions that are queued or running.
    function activeWorkFamilies(filters) {
        const f = normalizeFilters(filters);
        const wanted = ['consolidation', 'compaction'];
        return f.family ? wanted.filter(family => family === f.family) : wanted;
    }

    function activeWorkArgs(filters) {
        const f = normalizeFilters(filters);
        const args = { window: '24h', families: activeWorkFamilies(f).join(','), outcomes: [...ACTIVE].sort().join(','), limit: 100 };
        if (f.space) args.space_ids = f.space;
        return args;
    }

    function isDefaultFilters(filters) {
        const f = normalizeFilters(filters);
        const d = defaultFilters();
        return Object.keys(d).every(key => f[key] === d[key]);
    }

    // ═══════════════ Operations route query (#1458) ═══════════════
    // The Operations destination keeps its scope in the URL fragment so that back/forward and
    // Analytics hand-offs restore it. Parsing is a whitelist over the same validators the
    // controller already uses: nothing here widens what a filter can ask the server for.

    const QUERY_MAX = 1024;
    const OPERATIONS_PATH = '/operator/operations';
    const QUERY_KEYS = Object.freeze(['space', 'window', 'family', 'outcome', 'origin', 'limit', 'from', 'to', 'min', 'max']);
    const ISO_UTC_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z$/;
    const DURATION_RE = /^\d{1,7}(?:\.\d{1,3})?$/;

    function parseOperationsQuery(search) {
        const out = { filters: defaultFilters(), table: defaultTable(), rejected: [] };
        const raw = typeof search === 'string' ? search.replace(/^\?/, '') : '';
        if (!raw) return out;
        if (raw.length > QUERY_MAX) { out.rejected.push('query'); return out; }
        const pairs = [];
        const rejected = new Set();
        for (const part of raw.split('&')) {
            if (!part) continue;
            const at = part.indexOf('=');
            try {
                pairs.push([decodeURIComponent(at < 0 ? part : part.slice(0, at)), at < 0 ? '' : decodeURIComponent(part.slice(at + 1))]);
            } catch (_) { rejected.add('other'); }
        }
        const value = key => {
            const all = pairs.filter(pair => pair[0] === key).map(pair => pair[1]);
            if (!all.length) return null;
            if (all.length > 1) { rejected.add(key); return null; }
            return all[0];
        };
        const accept = (key, ok) => { const v = value(key); if (v === null) return null; if (ok(v)) return v; rejected.add(key); return null; };
        const filters = {}, table = {};
        filters.space = accept('space', v => SPACE_ID_RE.test(v)) ?? '';
        filters.window = accept('window', v => WINDOWS.includes(v)) ?? '7d';
        filters.family = accept('family', v => FAMILIES.includes(v)) ?? '';
        filters.outcome = accept('outcome', v => TERMINAL.includes(v) || v === 'active' || v === 'all_terminal' || v === 'executed') ?? '';
        table.origin = accept('origin', v => ORIGINS.includes(v)) ?? '';
        const limit = accept('limit', v => /^\d{1,3}$/.test(v) && PAGE_SIZES.includes(Number(v)));
        table.limit = limit === null ? 50 : Number(limit);
        const from = accept('from', v => ISO_UTC_RE.test(v) && Number.isFinite(Date.parse(v)));
        const to = accept('to', v => ISO_UTC_RE.test(v) && Number.isFinite(Date.parse(v)));
        if ((from === null) !== (to === null)) { rejected.add(from === null ? 'from' : 'to'); }
        else if (from !== null) {
            const range = normalizeTable({ range: { from, to, label: `${fmtInstant(from)} → ${fmtInstant(to)}` } }).range;
            if (range) table.range = range; else { rejected.add('from'); rejected.add('to'); }
        }
        const min = accept('min', v => DURATION_RE.test(v)), max = accept('max', v => DURATION_RE.test(v));
        table.minDuration = min === null ? null : Number(min);
        table.maxDuration = max === null ? null : Number(max);
        const normalized = normalizeTable(table);
        if ((table.minDuration !== null || table.maxDuration !== null) && normalized.minDuration === null && normalized.maxDuration === null) { rejected.add('min'); rejected.add('max'); }
        if (pairs.some(pair => !QUERY_KEYS.includes(pair[0]))) rejected.add('other');
        out.filters = normalizeFilters(filters);
        out.table = normalized;
        out.rejected = [...rejected].sort();
        return out;
    }

    // Deterministic and minimal: defaults are omitted, so the default scope is the bare path.
    function operationsQuery(filters, table) {
        const f = normalizeFilters(filters), t = normalizeTable(table);
        const d = defaultFilters(), dt = defaultTable();
        const params = [];
        const add = (key, v) => params.push(`${key}=${encodeURIComponent(v)}`);
        // Rounded down: an exclusive upper edge such as 300 - 1e-9 must not become 300, or the operations
        // of exactly 300 s would belong to two adjacent bins.
        const duration = v => String(Math.floor(Math.min(v, 9999999) * 1000) / 1000);
        const space = t.space || f.space, family = t.family || f.family;
        if (space) add('space', space);
        if (f.window !== d.window) add('window', f.window);
        if (family) add('family', family);
        if (f.outcome) add('outcome', f.outcome);
        if (t.origin) add('origin', t.origin);
        if (t.limit !== dt.limit) add('limit', String(t.limit));
        if (t.range) { add('from', t.range.from); add('to', t.range.to); }
        if (t.minDuration !== null) add('min', duration(t.minDuration));
        if (t.maxDuration !== null) add('max', duration(t.maxDuration));
        return params.length ? '?' + params.join('&') : '';
    }

    const operationsPath = (filters, table) => OPERATIONS_PATH + operationsQuery(filters, table);

    function analyticsPath(filters) {
        const f = normalizeFilters(filters), query = operationsQuery(f, defaultTable());
        const rank = f.rankBy === 'operations' ? '' : `${query ? '&' : '?'}rank=${encodeURIComponent(f.rankBy)}`;
        return '/analytics' + query + rank;
    }

    function parseAnalyticsQuery(search) {
        const input = typeof search === 'string' ? search : '';
        const raw = input.startsWith('?') ? input.slice(1) : input;
        if (raw.length > QUERY_MAX) return parseOperationsQuery(raw);
        const parts = [], ranks = [];
        let unsupported = false;
        for (const part of raw.split('&')) {
            const pos = part.indexOf('=');
            let key;
            try { key = decodeURIComponent(pos < 0 ? part : part.slice(0, pos)); } catch (_) { parts.push(part); continue; }
            if (key !== 'rank') {
                if (['origin', 'limit', 'from', 'to', 'min', 'max'].includes(key)) unsupported = true;
                else parts.push(part);
                continue;
            }
            try { ranks.push(decodeURIComponent(pos < 0 ? '' : part.slice(pos + 1))); } catch (_) { ranks.push(null); }
        }
        const parsed = parseOperationsQuery(parts.join('&'));
        if (unsupported) parsed.rejected = [...new Set([...parsed.rejected, 'other'])].sort();
        if (ranks.length === 1 && RANK_BY.includes(ranks[0])) parsed.filters.rankBy = ranks[0];
        else if (ranks.length) parsed.rejected = [...new Set([...parsed.rejected, 'rank'])].sort();
        return parsed;
    }

    function analyticsSummaryArgs(filters) {
        const args = summaryArgs(filters);
        if (!args.outcomes) args.outcomes = 'succeeded,partial,failed';
        return args;
    }

    // #2118: operations belong to their space. A drill-down opens that space's Activity tab, on the
    // matching Activity family; without a single known space there is no destination (null) and the
    // caller offers no drill-down. Same family vocabulary as the retired `#/operator/operations` route.
    const ACTIVITY_FAMILIES = Object.freeze({
        consolidation: 'family=consolidation', compaction: 'family=compaction',
        long_document: 'source=documents&family=indexing', long_archive: 'family=capture',
    });
    function activityHandoff(filters, patch) {
        const f = normalizeFilters(filters), p = patch && typeof patch === 'object' ? patch : {};
        // normalizeFilters already drops an invalid page space; the patch is checked here.
        const space = SPACE_ID_RE.test(p.space || '') ? p.space : f.space;
        if (!space) return null;
        const family = Object.hasOwn(ACTIVITY_FAMILIES, p.family || '') ? p.family : f.family;
        const query = Object.hasOwn(ACTIVITY_FAMILIES, family || '') ? ACTIVITY_FAMILIES[family] : '';
        return '/spaces/' + encodeURIComponent(space) + '/activity' + (query ? '?' + query : '');
    }

    // ═══════════════ Response classification ═══════════════

    const UNAVAILABLE_REASONS = Object.freeze({
        index_warming: 'The analytics history is still warming up after a restart. Try again in a moment.',
        not_started: 'Analytics collection has not started on this instance.',
        inventory_unavailable: 'The list of spaces could not be read. Try again in a moment.',
    });

    function unavailableText(reason) {
        return own(UNAVAILABLE_REASONS, reason) ? UNAVAILABLE_REASONS[reason] : 'Activity analytics are unavailable.';
    }

    function classifyEnvelope(response) {
        if (!isObj(response)) return { kind: 'invalid', message: 'The server answer is not readable.' };
        switch (response.status) {
            case 'ok': case 'partial': return null;
            case 'disabled': return { kind: 'disabled', message: 'Activity analytics are disabled on this instance.' };
            case 'unavailable': return {
                kind: 'unavailable', reason: text(response.reason).slice(0, 64),
                message: unavailableText(response.reason),
            };
            case 'error': return {
                kind: 'error', code: text(response.code).slice(0, 64), message: text(response.message).slice(0, 400),
            };
            case 'truncated': case 'rate_limited': case 'read_only': return {
                kind: 'error', code: response.status, message: text(response.message).slice(0, 400),
            };
            default: return { kind: 'invalid', message: 'The server answer is not readable.' };
        }
    }

    function bucketsValid(window) {
        return isObj(window) && Array.isArray(window.buckets) && window.buckets.length >= 1 && window.buckets.length <= 31
            && window.buckets.every(value => Number.isFinite(Date.parse(value)))
            && Number.isFinite(Date.parse(window.from)) && Number.isFinite(Date.parse(window.to))
            && (window.bucket === 'hour' || window.bucket === 'day');
    }

    // A section the server could not build is `null` and named in `errors[]`: that is the only way it may be null,
    // and the panel then says so while the other sections stay.
    function sectionPresent(response, name) {
        if (isObj(response[name])) return true;
        return response[name] === null && Array.isArray(response.errors)
            && response.errors.some(item => isObj(item) && item.section === name);
    }

    function classifySummary(response) {
        const envelope = classifyEnvelope(response);
        if (envelope) return envelope;
        if (!bucketsValid(response.window) || !isObj(response.coverage) || !isObj(response.scope)
            || !sectionPresent(response, 'kpis') || !sectionPresent(response, 'series')) {
            return { kind: 'invalid', message: 'The activity summary has an unexpected shape.' };
        }
        return { kind: response.status, data: response };
    }

    function classifyPage(response) {
        const envelope = classifyEnvelope(response);
        if (envelope) return { ...envelope, cursorRefused: envelope.code === 'cursor_invalid' };
        if (!Array.isArray(response.rows) || !isObj(response.scope) || !isObj(response.coverage)) {
            return { kind: 'invalid', message: 'The operations page has an unexpected shape.' };
        }
        const next = typeof response.next_cursor === 'string' && response.next_cursor ? response.next_cursor : null;
        return { kind: response.status, data: response, rows: response.rows.filter(isObj).map(operationRow), next };
    }

    // ═══════════════ Formatters (a missing value is an em dash, never zero) ═══════════════

    function fmtCount(value) {
        return isNum(value) ? Math.round(value).toLocaleString('en-US') : DASH;
    }

    function fmtDecimal(value, digits = 1) {
        if (!isNum(value)) return DASH;
        return value.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: digits });
    }

    function fmtBytes(value) {
        if (!isNum(value)) return DASH;
        const sign = value < 0 ? MINUS : '';
        const n = Math.abs(value);
        if (n < 1024) return `${sign}${Math.round(n)} B`;
        if (n < 1048576) return `${sign}${(n / 1024).toFixed(1)} KB`;
        if (n < 1073741824) return `${sign}${(n / 1048576).toFixed(1)} MB`;
        return `${sign}${(n / 1073741824).toFixed(1)} GB`;
    }

    function fmtDuration(seconds) {
        if (!isNum(seconds) || seconds < 0) return DASH;
        if (seconds < 10) return `${fmtDecimal(Math.round(seconds * 10) / 10, 1)} s`;
        if (seconds < 60) return `${Math.round(seconds)} s`;
        const whole = Math.round(seconds);
        if (whole < 3600) return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, '0')} s`;
        return `${Math.floor(whole / 3600)} h ${String(Math.floor((whole % 3600) / 60)).padStart(2, '0')} min`;
    }

    // Axis-sized duration: 30s, 2m, 1h.
    function fmtDurationShort(seconds) {
        if (!isNum(seconds) || seconds < 0) return DASH;
        if (seconds < 60) return `${Math.round(seconds)}s`;
        if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
        return `${Math.round(seconds / 3600)}h`;
    }

    function fmtPercent(ratio, digits = 1) {
        if (!isNum(ratio)) return DASH;
        const value = Math.round(ratio * 100 * 10 ** digits) / 10 ** digits;
        return `${value < 0 ? MINUS : ''}${Math.abs(value).toLocaleString('en-US', { maximumFractionDigits: digits })}%`;
    }

    // A covered share is never rounded up to complete or down to none.
    function fmtCoverage(ratio) {
        if (!isNum(ratio) || ratio < 0 || ratio > 1) return DASH;
        if (ratio === 1) return '100%';
        if (ratio > 0 && ratio < 0.01) return 'under 1%';
        return `${Math.min(99, Math.round(ratio * 100))}%`;
    }

    function fmtSigned(value, formatter = fmtCount) {
        if (!isNum(value)) return DASH;
        if (value === 0) return formatter(0);
        return `${value > 0 ? '+' : MINUS}${formatter(Math.abs(value))}`;
    }

    // "n of m reported": a sum over fewer reporters than operations is labelled, never presented as complete.
    function fmtMeasure(measure, formatter = fmtCount) {
        if (!isObj(measure) || !isNum(measure.sum)) return DASH;
        return formatter(measure.sum);
    }

    function measureCoverage(measure) {
        if (!isObj(measure) || !isCount(measure.reported)) return '';
        const of = isCount(measure.of) ? measure.of : null;
        if (of === null || measure.reported === of) return '';
        return `${fmtCount(measure.reported)} of ${fmtCount(of)} reported`;
    }

    function fmtRatioParts(numerator, denominator) {
        return isCount(numerator) && isCount(denominator) ? `${fmtCount(numerator)} of ${fmtCount(denominator)}` : '';
    }

    const CODE_LABELS = Object.freeze({
        consolidation_failed: 'Consolidation failed', consolidation_cancelled: 'Consolidation cancelled',
        consolidation_crashed: 'Consolidation crashed', process_restarted: 'Server restarted during the operation',
        submission_refused: 'Submission refused', graph_history_lost: 'Graph job history lost',
        policy_disabled: 'Disabled by policy', route: 'Space not eligible',
        projection_unavailable: 'Projection unavailable', invalid_record: 'Invalid record',
        identity_changed: 'Memory identity changed', route_refused: 'Route refused',
        archive_unverified: 'Archive not verified', document_unverified: 'Document not verified',
        invalid_output: 'Invalid model output',
    });

    function codeLabel(code) {
        if (typeof code !== 'string' || !code) return '';
        if (own(CODE_LABELS, code)) return CODE_LABELS[code];
        const words = code.replace(/_/g, ' ').trim();
        return words ? words.charAt(0).toUpperCase() + words.slice(1) : '';
    }

    function zoneOffset(date, timeZone) {
        try {
            const part = new Intl.DateTimeFormat('en-US', { timeZone, timeZoneName: 'longOffset' })
                .formatToParts(date).find(item => item.type === 'timeZoneName');
            const value = part ? part.value.replace('GMT', 'UTC') : 'UTC';
            return value === 'UTC' ? 'UTC+00:00' : value;
        } catch (_) { return ''; }
    }

    // `YYYY-MM-DD HH:mm` in an explicit zone (browser zone by default) with its offset.
    function fmtInstant(value, { timeZone } = {}) {
        if (typeof value !== 'string' || !value) return DASH;
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return DASH;
        const zone = timeZone || undefined;
        try {
            const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
                timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
                hourCycle: 'h23',
            }).formatToParts(date).map(part => [part.type, part.value]));
            const offset = zoneOffset(date, zone);
            return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}${offset ? ' ' + offset : ''}`;
        } catch (_) { return DASH; }
    }

    // Short bucket label: hourly buckets in the browser zone, daily buckets are UTC days.
    function bucketLabel(value, bucket, { timeZone, long = false } = {}) {
        if (typeof value !== 'string' || !value) return DASH;
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return DASH;
        if (bucket === 'day') {
            const options = long
                ? { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }
                : { timeZone: 'UTC', day: 'numeric', month: 'short' };
            return new Intl.DateTimeFormat('en-GB', options).format(date) + (long ? ' (UTC day)' : '');
        }
        const options = long
            ? { timeZone: timeZone || undefined, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
            : { timeZone: timeZone || undefined, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
        return new Intl.DateTimeFormat('en-GB', options).format(date);
    }

    // ═══════════════ Windows, buckets, drill-down ranges ═══════════════

    function stepMs(summary) {
        return summary.window.bucket === 'hour' ? 3600 * 1000 : 24 * 3600 * 1000;
    }

    // A bucket's range clipped by nothing: the server clips the open end to its own as_of.
    function bucketRange(summary, index, options) {
        const buckets = summary.window.buckets;
        if (!Number.isInteger(index) || index < 0 || index >= buckets.length) return null;
        const from = Date.parse(buckets[index]);
        const to = from + stepMs(summary);
        return {
            from: new Date(from).toISOString(), to: new Date(to).toISOString(),
            label: bucketLabel(buckets[index], summary.window.bucket, { ...options, long: true }),
        };
    }

    function durationBinRange(edges, index) {
        const list = Array.isArray(edges) ? edges : DURATION_EDGES_S.concat([null]);
        if (!Number.isInteger(index) || index < 0 || index >= DURATION_EDGES_S.length) return null;
        const min = list[index];
        const next = list[index + 1];
        // The server bound is inclusive on both sides; the next edge belongs to the next bin.
        const max = isNum(next) ? next - 1e-9 : null;
        return { min: isNum(min) ? min : 0, max, label: durationBinLabel(list, index) };
    }

    function durationBinLabel(edges, index) {
        const list = Array.isArray(edges) ? edges : DURATION_EDGES_S.concat([null]);
        const min = list[index];
        const next = list[index + 1];
        if (!isNum(next)) return `${fmtDuration(min)} or more`;
        return index === 0 ? `Under ${fmtDuration(next)}` : `${fmtDuration(min)} to ${fmtDuration(next)}`;
    }

    // ═══════════════ KPI tiles ═══════════════

    const KPI_ORDER = Object.freeze([
        ['notes_received', 'Notes received'],
        ['consolidations_executed', 'Consolidations executed'],
        ['notes_per_consolidation', 'Notes per consolidation'],
        ['compactions_executed', 'Compactions executed'],
        ['long_ingestions', 'LONG ingestions'],
        ['success_rate', 'Success rate'],
    ]);

    const PREVIOUS_REASONS = Object.freeze({
        compare_disabled: 'Comparison is off.',
        collection_too_recent: 'No comparison: collection started too recently.',
        insufficient_coverage: 'No comparison: coverage is too low in one of the two periods.',
    });
    const TILE_REASONS = Object.freeze({
        filtered_out: 'Filtered out',
        not_collected: 'Not collected',
    });

    function seriesFor(summary, key) {
        const series = summary.series;
        const pick = family => (own(series, family) && Array.isArray(series[family]) && series[family].every(isCount) ? series[family] : null);
        if (key === 'notes_received') return pick('short');
        if (key === 'consolidations_executed') return pick('consolidation');
        if (key === 'compactions_executed') return pick('compaction');
        if (key === 'long_ingestions') {
            const documents = own(series, 'long_document') ? pick('long_document') : undefined;
            const archives = own(series, 'long_archive') ? pick('long_archive') : undefined;
            // A missing family is not zero: an uncollected one withdraws the whole series.
            const present = [documents, archives].filter(value => value !== undefined);
            if (!present.length || present.some(value => value === null)) return null;
            return present[0].map((value, i) => value + (present[1] ? present[1][i] : 0));
        }
        return null;
    }

    // `kind`: 'count' (integer), 'decimal' (one decimal) or 'ratio' (share, compared in points).
    function previousView(tile, kind) {
        if (!own(tile, 'previous')) return null;
        if (!isNum(tile.previous) || !isNum(tile.value)) {
            return { note: PREVIOUS_REASONS[tile.previous_reason] || 'No comparison available.', display: null };
        }
        const delta = tile.value - tile.previous;
        const direction = delta > 0 ? 'up' : delta < 0 ? 'down' : 'flat';
        if (kind === 'ratio') {
            const points = Math.round(delta * 1000) / 10;
            return {
                direction, display: fmtPercent(tile.previous),
                delta: `${fmtSigned(points, value => fmtDecimal(value, 1))} pts`, note: '',
            };
        }
        const format = kind === 'decimal' ? value => fmtDecimal(value, 1) : fmtCount;
        const percent = tile.previous > 0 ? ` (${fmtSigned(Math.round((delta / tile.previous) * 1000) / 10, value => fmtDecimal(value, 1))}%)` : '';
        return { direction, display: format(tile.previous), delta: `${fmtSigned(Math.round(delta * 10) / 10, format)}${percent}`, note: '' };
    }

    function kpiTiles(summary) {
        const kpis = isObj(summary.kpis) ? summary.kpis : {};
        return KPI_ORDER.map(([key, label]) => {
            const tile = isObj(kpis[key]) ? kpis[key] : null;
            const base = { key, label, series: seriesFor(summary, key), value: null, display: DASH, detail: '', reason: '', previous: null };
            if (!tile) return { ...base, reason: 'Not reported' };
            if (own(tile, 'reason') && !isNum(tile.value)) {
                return { ...base, reason: TILE_REASONS[tile.reason] || 'Not available', series: null };
            }
            const out = { ...base, value: isNum(tile.value) ? tile.value : null };
            if (key === 'success_rate') {
                out.display = fmtPercent(tile.value);
                out.detail = fmtRatioParts(tile.numerator, tile.denominator)
                    ? `${fmtRatioParts(tile.numerator, tile.denominator)} executed` : '';
                if (isCount(tile.failures)) out.detail += `${out.detail ? ' · ' : ''}${fmtCount(tile.failures)} failed`;
                if (!isNum(tile.value)) out.reason = 'No executed operation in this period';
                out.previous = previousView(tile, 'ratio');
            } else if (key === 'notes_per_consolidation') {
                out.display = fmtDecimal(tile.value, 1);
                out.detail = isCount(tile.numerator) && isCount(tile.denominator)
                    ? `${fmtCount(tile.numerator)} notes over ${fmtCount(tile.denominator)} consolidation${tile.denominator === 1 ? '' : 's'}` : '';
                if (!isNum(tile.value)) out.reason = 'No consolidation processed notes';
                out.previous = previousView(tile, 'decimal');
            } else {
                out.display = fmtCount(tile.value);
                if (key === 'notes_received' && isCount(tile.processed)) out.detail = `${fmtCount(tile.processed)} processed`;
                if (key === 'consolidations_executed' && isCount(tile.active)) out.detail = `${fmtCount(tile.active)} active`;
                if (key === 'compactions_executed' && isCount(tile.succeeded)) out.detail = `${fmtCount(tile.succeeded)} succeeded`;
                if (key === 'long_ingestions' && isCount(tile.active)) {
                    out.detail = `${fmtCount(tile.active)} active${isCount(tile.queued) ? ` · ${fmtCount(tile.queued)} queued` : ''}`;
                }
                out.previous = previousView(tile, 'count');
            }
            return out;
        });
    }

    // The historical LONG tile counts every terminal state, including skipped
    // and cancelled. Its previous value and per-bucket series therefore cannot
    // be used for the executed-only Analytics tile.
    function analyticsKpis(summary) {
        const tiles = kpiTiles(summary);
        const existing = key => tiles.find(tile => tile.key === key);
        const previous = { note: 'Previous-period values are unavailable.' };
        const consolidation = summary.families?.consolidation;
        const measure = consolidation?.notes_processed;
        const processed = {
            key: 'notes_processed', label: 'Notes processed', value: isCount(measure?.sum) ? measure.sum : null,
            display: fmtCount(measure?.sum), detail: measureCoverage(measure), series: null, previous,
            reason: isCount(measure?.sum) ? '' : Array.isArray(summary.filters?.families) && !summary.filters.families.includes('consolidation') ? 'Filtered out' : consolidation?.collected === false ? 'Not collected' : 'Not reported',
        };
        const selectedFamilies = ['long_document', 'long_archive'].filter(key => !Array.isArray(summary.filters?.families) || summary.filters.families.includes(key));
        const families = selectedFamilies.map(key => summary.families?.[key]);
        const known = families.length > 0 && families.every(family => family?.collected === true && isCount(family.executed));
        const combined = known ? families.reduce((sum, family) => sum + family.executed, 0) : null;
        const value = isCount(combined) ? combined : null;
        const long = { key: 'long_executed', label: 'LONG executions', value, display: fmtCount(value),
            detail: selectedFamilies.length === 1 ? FAMILY_LABELS[selectedFamilies[0]] : '', reason: value === null ? known ? 'Count cannot be represented exactly' : selectedFamilies.length ? 'Not collected' : 'Filtered out' : '', series: null, previous };
        // A terminal series includes non-executed states; do not draw it as an
        // executed sparkline even when the corresponding KPI is available.
        const exactTile = key => {
            const tile = existing(key);
            return tile.value === null || isCount(tile.value) ? tile : { ...tile, value: null, display: DASH, detail: '', previous: null, reason: 'Count cannot be represented exactly' };
        };
        const executedTile = key => ({ ...exactTile(key), series: null });
        const success = { ...existing('success_rate') };
        const included = summary.kpis?.success_rate?.families;
        const successData = summary.kpis?.success_rate;
        if (success.value !== null && (!isCount(successData?.numerator) || !isCount(successData?.denominator))) {
            success.value = null; success.display = DASH; success.detail = ''; success.previous = null;
            success.reason = 'Success denominator cannot be represented exactly';
        }
        if (Array.isArray(included) && included.every(family => OP_FAMILIES.includes(family))) {
            success.detail = `${success.detail}${success.detail ? ' · ' : ''}Families: ${included.map(family => FAMILY_LABELS[family]).join(', ')}`;
        }
        return [exactTile('notes_received'), processed, executedTile('consolidations_executed'),
            executedTile('compactions_executed'), long, success];
    }

    // The summary supplies bounded measures from the same authorized snapshot
    // as the family totals. Reject malformed or non-reconciling sections.
    function analyticsActivity(summary) {
        const unavailable = { available: false, days: [] };
        const section = summary.consolidation_activity, family = summary.families?.consolidation;
        const buckets = summary.window?.buckets;
        if (!section || section.collected !== true || family?.collected !== true
            || !Array.isArray(buckets) || !Array.isArray(section.buckets) || section.buckets.length !== buckets.length) return unavailable;
        const days = new Map();
        let operations = 0, processed = 0, processedReported = 0, prompt = 0, completion = 0, tokenReported = 0;
        for (let i = 0; i < buckets.length; i++) {
            const entry = section.buckets[i], when = Date.parse(buckets[i]);
            if (!isObj(entry) || !Number.isFinite(when) || !isCount(entry.operations) || !isCount(entry.notes_reported)
                || !isCount(entry.tokens_reported) || entry.notes_reported > entry.operations || entry.tokens_reported > entry.operations
                || (entry.notes_reported ? !isCount(entry.notes_processed) : entry.notes_processed !== null)
                || (entry.tokens_reported ? !isCount(entry.prompt_tokens) || !isCount(entry.completion_tokens)
                    : entry.prompt_tokens !== null || entry.completion_tokens !== null)) return unavailable;
            const day = new Date(when).toISOString().slice(0, 10);
            const item = days.get(day) || { day, operations: 0, processed: 0, processedReported: 0, prompt: 0, completion: 0, tokenReported: 0 };
            operations += entry.operations; processedReported += entry.notes_reported; tokenReported += entry.tokens_reported;
            processed += entry.notes_processed || 0; prompt += entry.prompt_tokens || 0; completion += entry.completion_tokens || 0;
            item.operations += entry.operations; item.processedReported += entry.notes_reported; item.tokenReported += entry.tokens_reported;
            item.processed += entry.notes_processed || 0; item.prompt += entry.prompt_tokens || 0; item.completion += entry.completion_tokens || 0;
            if (![operations, processed, processedReported, prompt, completion, tokenReported,
                item.operations, item.processed, item.processedReported, item.prompt, item.completion, item.tokenReported].every(Number.isSafeInteger)) return unavailable;
            days.set(day, item);
        }
        const outcomes = family.outcomes, notes = family.notes_processed, tokens = family.tokens;
        if (!TERMINAL.every(state => isCount(outcomes?.[state])) || operations !== TERMINAL.reduce((sum, state) => sum + outcomes[state], 0)
            || !isObj(notes) || notes.reported !== processedReported || (processedReported ? notes.sum !== processed : notes.sum !== null)
            || !isObj(tokens) || tokens.reported !== tokenReported
            || (tokenReported ? tokens.prompt !== prompt || tokens.completion !== completion : tokens.prompt !== null || tokens.completion !== null)) return unavailable;
        const partial = summary.coverage?.complete !== true || summary.coverage?.families?.consolidation?.complete !== true
            || summary.coverage?.pending_records !== 0 || summary.coverage?.dropped_records !== 0;
        return { available: true, asOf: summary.as_of, partial, days: [...days.values()].map(item => ({
            ...item, processed: item.processedReported ? item.processed : null,
            prompt: item.tokenReported ? item.prompt : null, completion: item.tokenReported ? item.completion : null,
        })) };
    }

    // A compact, shared presentation model for React and the legacy fallback.
    // Values without a source remain null; neither a missing sample nor a
    // terminal-only breakdown is promoted to an executed-period measurement.
    function analyticsCharts(summary) {
        const families = isObj(summary.families) ? summary.families : {};
        const states = ['succeeded', 'partial', 'failed', 'cancelled', 'no_action', 'skipped', 'unknown'];
        const selected = OP_FAMILIES.filter(key => own(families, key));
        const completeTerminal = selected.length > 0 && selected.every(key => {
            const f = families[key];
            return f?.collected === true && ['cancelled', 'no_action', 'skipped', 'unknown'].every(state => isCount(f.outcomes?.[state]) && f.outcomes[state] === 0);
        });
        const selectedOutcomes = summary.filters?.outcomes;
        const terminalIsExecuted = Array.isArray(selectedOutcomes)
            ? selectedOutcomes.length > 0 && selectedOutcomes.every(state => ['succeeded', 'partial', 'failed'].includes(state))
            : !selectedOutcomes && completeTerminal;
        const chartOutcome = selectedOutcomes?.length === 1 ? selectedOutcomes[0] : terminalIsExecuted ? 'executed'
            : Array.isArray(selectedOutcomes) && selectedOutcomes.every(state => TERMINAL.includes(state)) ? 'all_terminal'
                : Array.isArray(selectedOutcomes) && selectedOutcomes.every(state => ACTIVE.includes(state)) ? 'active' : '';
        const val = (label, value, extra = {}) => ({ label, value: extra.decimal ? isNum(value) && value >= 0 ? value : null : isCount(value) ? value : null, ...extra });
        const row = (label, values, extra = {}) => ({ label, values, ...extra });
        const chart = (id, title, unit, rows, unavailable = '', note = '') => ({ id, title, unit, rows, unavailable, note });
        const buckets = summary.window?.buckets || [];
        const timeline = [];
        if (terminalIsExecuted) {
            const groups = new Map();
            buckets.forEach((date, i) => {
                const timestamp = Date.parse(date);
                if (!Number.isFinite(timestamp)) return;
                const day = new Date(timestamp).toISOString().slice(0, 10);
                if (!groups.has(day)) groups.set(day, []);
                groups.get(day).push(i);
            });
            for (const [day, indices] of groups) {
                const start = Math.max(Date.parse(summary.window.from), Date.parse(`${day}T00:00:00Z`));
                const end = Math.min(Date.parse(summary.window.to), Date.parse(`${day}T00:00:00Z`) + 86400000);
                if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
                const values = selected.map(family => {
                    const series = summary.series?.[family];
                    const valid = Array.isArray(series) && series.length === buckets.length && series.every(isCount);
                    return val(FAMILY_LABELS[family], valid ? indices.reduce((sum, i) => sum + series[i], 0) : null, { family });
                });
                timeline.push(row(day + ' UTC', values, { from: new Date(start).toISOString(), to: new Date(end).toISOString(), outcome: chartOutcome }));
            }
        }
        const sumStates = (object, names) => names.every(name => isCount(object?.[name])) ? names.reduce((sum, name) => sum + object[name], 0) : null;
        const results = selected.map(family => row(FAMILY_LABELS[family], [
            ...states.slice(0, 3).map(state => val(OUTCOME_LABELS[state], families[family]?.outcomes?.[state], { family, outcome: state })),
            val('Other terminal', sumStates(families[family]?.outcomes, states.slice(3)), { family }),
        ], { family, outcome: 'all_terminal' }));
        const timingFamilies = OP_FAMILIES.filter(family => Array.isArray(summary.filters?.families)
            ? summary.filters.families.includes(family) : own(families, family) || own(summary.distributions, family))
            .map(family => ({ family, ...distributionView(summary, family) }));
        const duration = timingFamilies.flatMap(({ family, execution, wait }) => {
            const values = [['Execution p95', execution], ['Queue p95', wait]].flatMap(([label, measure], index) =>
                measure && !measure.absence ? [val(label, measure.p95, { family, decimal: true, color: index })] : []);
            return values.length ? [row(FAMILY_LABELS[family], values, { family, outcome: chartOutcome })] : [];
        });
        const timingStates = timingFamilies.flatMap(({ collected, execution, wait }) => collected ? [execution.absence, wait.absence] : ['unavailable']);
        const timingMessage = !timingStates.length ? 'No operation families selected.'
            : duration.length ? timingStates.some(Boolean) ? 'Showing reported timings.' : ''
                : timingStates.includes('unavailable') ? TIMING_ABSENCE.unavailable
                    : timingStates.includes('unreported') ? TIMING_ABSENCE.unreported : TIMING_ABSENCE.empty;
        const ranking = terminalIsExecuted && summary.ranking?.rank_by === 'operations' ? (summary.ranking.rows || []).map(item => row(item.space_id, [val('Executed', item.value)], { space: item.space_id, outcome: chartOutcome })) : [];
        const short = families.short, consolidation = families.consolidation;
        const history = analyticsActivity(summary);
        const processedMeasure = consolidation?.notes_processed;
        const processedPartial = isCount(processedMeasure?.sum) && measureCoverage(processedMeasure);
        let notes = [row('Period total', [val('Received', short?.collected ? short.notes_received : null), val('Processed', processedMeasure?.sum)])];
        let tokenRows = [];
        if (history?.available) {
            const dayMap = new Map(history.days.map(item => [item.day, item]));
            const grouped = new Map();
            buckets.forEach((date, i) => {
                const when = Date.parse(date);
                if (!Number.isFinite(when)) return;
                const day = new Date(when).toISOString().slice(0, 10);
                if (!grouped.has(day)) grouped.set(day, []);
                grouped.get(day).push(i);
            });
            const shortSeries = summary.series?.short;
            const receivedAvailable = Array.isArray(shortSeries) && shortSeries.length === buckets.length && shortSeries.every(isCount);
            notes = []; tokenRows = [];
            for (const [day, indices] of grouped) {
                const d = dayMap.get(day), total = d?.operations || 0;
                const received = receivedAvailable ? indices.reduce((sum, i) => sum + shortSeries[i], 0) : null;
                // An empty observed day proves zero only when the period's
                // history coverage is complete; a gap can hide operations.
                const emptyDay = history.partial ? null : 0;
                const processed = d?.operations ? d.processed : emptyDay;
                const prompt = d?.operations ? d.prompt : emptyDay, completion = d?.operations ? d.completion : emptyDay;
                const reporting = (n, of) => of ? ` (${n} of ${of} reporting)` : '';
                const dayStart = Date.parse(`${day}T00:00:00Z`);
                const from = new Date(Math.max(Date.parse(summary.window.from), dayStart)).toISOString();
                const to = new Date(Math.min(Date.parse(summary.window.to), dayStart + 86400000)).toISOString();
                notes.push(row(`${day} UTC`, [val('Received', received, { noDrill: true }), val(`Processed${reporting(d?.processedReported || 0, total)}`, processed, { family: 'consolidation', outcome: 'all_terminal' })], { from, to }));
                tokenRows.push(row(`${day} UTC`, [val('Prompt', prompt), val('Completion', completion)], {
                    coverage: reporting(d?.tokenReported || 0, total),
                    coverageShort: total ? `${d?.tokenReported || 0}/${total}` : '',
                    family: 'consolidation', outcome: 'all_terminal', from, to,
                }));
            }
        }
        const sizes = (summary.backlog?.sizes || []).map(item => row(item.space_id, [val('SHORT', item.short_bytes), val('MID', item.mid_bytes)], { space: item.space_id }));
        const gauge = summary.backlog?.short_pending;
        const scopedSpace = summary.scope?.spaces_count === 1 && Array.isArray(summary.filters?.space_ids)
            && summary.filters.space_ids.length === 1 && SPACE_ID_RE.test(summary.filters.space_ids[0]) ? summary.filters.space_ids[0] : '';
        const gaugeTotal = isCount(gauge?.reporting) && isCount(gauge?.missing) && isCount(gauge.reporting + gauge.missing) ? gauge.reporting + gauge.missing : null;
        const pending = isCount(gauge?.value) && isCount(gauge.reporting) && gauge.reporting > 0
            ? [row(scopedSpace || 'Scoped total', [val(`${fmtCount(gauge.reporting)}${gaugeTotal === null ? '' : ` of ${fmtCount(gaugeTotal)}`} ${(gaugeTotal ?? gauge.reporting) === 1 ? 'space' : 'spaces'} reporting`, gauge.value, { noDrill: true })])] : [];
        const gain = summary.compaction?.gain;
        const compaction = gain?.n > 0 && isCount(gain.bytes_before) && isCount(gain.bytes_after)
            ? [row('Matching successful operations', [val('Before', gain.bytes_before), val('After', gain.bytes_after)])] : [];
        const long = [['documents', 'LONG documents', 'long_document'], ['archives', 'MID archives', 'long_archive']].map(([key, label, family]) => row(label, [val('Documents', summary.long?.[key]?.documents?.sum, { family, outcome: 'all_terminal' })], { family }));
        const charts = [
            chart('operations', 'Executed operations per day', 'operations', timeline, terminalIsExecuted ? '' : 'Executed counts by bucket are unavailable: the source series includes terminal non-executions.', 'UTC days; the first and last day may be partial.'),
            chart('results', 'Results by family', 'operations', results, '', 'Terminal operations; active states are in details.'),
            { ...chart('durations', 'Execution and queue wait', 'seconds', duration, timingMessage), timingFamilies,
                method: 'p95 is the 95th percentile of reported timings. Sample counts exclude runs without a valid timing.' },
            chart('ranking', 'Busiest spaces', 'operations', ranking, !terminalIsExecuted ? 'Executed ranking unavailable: the source ranking includes terminal non-executions.' : summary.ranking?.rank_by !== 'operations' ? 'Select the operations ranking in details to show executed operations.' : ranking.length ? '' : 'No spaces have executed operations in this period.'),
            chart('notes', 'Notes received and processed', 'notes', notes, '', history?.available ? `UTC days; processed notes may have arrived before this period. Only reporting operations contribute. Summary as of ${fmtInstant(history.asOf)}${history.partial ? ' · incomplete collection coverage' : ''}.` : `Period totals. Daily processed counts are unavailable.${processedPartial ? ' The processed count covers reporting operations only.' : ''}`),
            chart('tokens', 'Inference tokens per day', 'tokens', tokenRows, history?.available ? '' : 'Daily token series are unavailable when the summary measures are unavailable or cannot be reconciled. Period usage and reporting coverage are in details.', history?.available ? `Measured tokens from reporting operations, by UTC day. Labels show reporting/total operations. Summary as of ${fmtInstant(history.asOf)}${history.partial ? ' · incomplete collection coverage' : ''}.` : ''),
            { ...chart('pending', scopedSpace ? 'Pending notes' : 'Pending notes in scope', 'notes', pending, pending.length ? '' : 'Pending notes snapshot is unavailable.'),
                method: 'Snapshot gauge from the latest available samples. Individual sample times are unavailable.' },
            chart('sizes', 'SHORT and MID size by space', 'bytes', sizes, sizes.length ? '' : 'No per-space size samples are available.', 'Snapshot sample times are unavailable; these are not period totals.'),
            chart('compaction', 'Compaction before and after', 'bytes', compaction, compaction.length ? '' : 'No matching successful operations reported both sizes.'),
            chart('long', 'LONG document and archive ingestion', 'documents', long),
        ];
        const dependencies = { operations: ['series'], results: ['families'], durations: ['distributions'], ranking: ['ranking'],
            notes: ['families', 'series', 'consolidation_activity'], tokens: ['families', 'consolidation_activity'], pending: ['backlog'], sizes: ['backlog'], compaction: ['compaction'], long: ['long'] };
        const errors = Array.isArray(summary.errors) ? summary.errors : [];
        return charts.map(item => ({ ...item, error: errors.find(error => dependencies[item.id].includes(error?.section))?.code || '' }));
    }

    // ═══════════════ Coverage ═══════════════

    const GAP_CAUSES = Object.freeze({
        process_down: 'Server was down', buffer_dropped: 'Records dropped under load',
        collection_not_started: 'Collection had not started', retention_expired: 'Older than retention',
        source_unreachable: 'A source was unreachable', collection_gap: 'Collection gap',
    });

    function coverageView(summary, options) {
        const c = summary.coverage;
        const complete = c.complete === true;
        const started = typeof c.collection_started_at === 'string' ? c.collection_started_at : null;
        const gapCount = isCount(c.gap_count) ? c.gap_count : (Array.isArray(c.gaps) ? c.gaps.length : 0);
        const unverified = isCount(c.history_unverified_count) ? c.history_unverified_count
            : (Array.isArray(c.history_unverified) ? c.history_unverified.length : 0);
        const dropped = isCount(c.dropped_records) ? c.dropped_records : 0;
        const pending = isCount(c.pending_records) ? c.pending_records : 0;
        const notes = [];
        if (!complete) {
            notes.push(started ? `Collected since ${fmtInstant(started, options)}` : 'Collection has not started');
            if (isNum(c.ratio)) notes.push(`${fmtCoverage(c.ratio)} of the period covered`);
        }
        if (gapCount) notes.push(`${fmtCount(gapCount)} collection gap${gapCount === 1 ? '' : 's'}`);
        if (unverified) notes.push(`${fmtCount(unverified)} space${unverified === 1 ? '' : 's'} without verified history`);
        if (dropped) notes.push(`${fmtCount(dropped)} record${dropped === 1 ? '' : 's'} dropped`);
        if (pending) notes.push(`${fmtCount(pending)} record${pending === 1 ? '' : 's'} pending history export`);
        const gaps = (Array.isArray(c.gaps) ? c.gaps : []).filter(isObj).slice(0, 100).map(gap => ({
            from: text(gap.from), to: text(gap.to), cause: text(gap.cause),
            label: own(GAP_CAUSES, gap.cause) ? GAP_CAUSES[gap.cause] : 'Collection gap',
            space: typeof gap.space_id === 'string' && SPACE_ID_RE.test(gap.space_id) ? gap.space_id : '',
        }));
        const families = {};
        for (const family of FAMILIES) {
            const entry = isObj(c.families) ? c.families[family] : null;
            families[family] = isObj(entry)
                ? { collected: entry.collected === true, complete: entry.complete === true, ratio: isNum(entry.ratio) ? entry.ratio : null }
                : { collected: false, complete: false, ratio: null };
        }
        return { complete, started, notes, gaps, gapCount, unverified, dropped, pending, families };
    }

    // ═══════════════ Timeline ═══════════════

    // Only series the server returned; `null` (uncollected) stays null, never a row of zeros.
    function timelineSeries(summary, hidden) {
        const off = new Set(hidden || []);
        return FAMILIES.filter(family => own(summary.series, family)).map(family => {
            const raw = summary.series[family];
            const values = Array.isArray(raw) && raw.length === summary.window.buckets.length && raw.every(isCount) ? raw : null;
            return { family, label: FAMILY_LABELS[family], values, visible: !off.has(family) };
        });
    }

    // ═══════════════ Operation rows ═══════════════

    const MEASURE_LABELS = Object.freeze({
        notes_total: 'Notes selected', notes_processed: 'Notes processed', notes_discarded_count: 'Notes discarded',
        batches_completed: 'Batches completed', batches_total: 'Batches planned',
        llm_prompt_tokens: 'Prompt tokens', llm_completion_tokens: 'Completion tokens',
        files_examined: 'Files examined', files_over_limit: 'Files over limit', files_compacted: 'Files compacted',
        compacted_bytes_before: 'Compacted bytes before', compacted_bytes_after: 'Compacted bytes after',
        bank_bytes_before: 'Bank bytes before', bank_bytes_after: 'Bank bytes after',
        documents_submitted: 'Documents submitted', bytes_submitted: 'Bytes submitted',
        documents: 'Documents', bytes: 'Bytes', failed_passes: 'Failed passes',
        created_entities: 'Entities created', created_relations: 'Relations created',
    });
    const BYTE_MEASURES = new Set(['compacted_bytes_before', 'compacted_bytes_after', 'bank_bytes_before', 'bank_bytes_after', 'bytes_submitted', 'bytes']);

    function measureList(measures) {
        if (!isObj(measures)) return [];
        return Object.keys(measures).sort().filter(key => isNum(measures[key]) && own(MEASURE_LABELS, key)).map(key => ({
            key, label: MEASURE_LABELS[key],
            value: BYTE_MEASURES.has(key) ? fmtBytes(measures[key]) : fmtCount(measures[key]),
        }));
    }

    function volumeText(family, measures) {
        const m = isObj(measures) ? measures : {};
        const num = key => (isNum(m[key]) ? m[key] : null);
        if (family === 'consolidation') {
            const processed = num('notes_processed');
            const total = num('notes_total');
            if (processed !== null && total !== null) return `${fmtCount(processed)} of ${fmtCount(total)} notes`;
            if (processed !== null) return `${fmtCount(processed)} notes`;
            return total !== null ? `${fmtCount(total)} notes selected` : DASH;
        }
        if (family === 'compaction') {
            const before = num('compacted_bytes_before');
            const after = num('compacted_bytes_after');
            if (before !== null && after !== null) return `${fmtBytes(before)} → ${fmtBytes(after)}`;
            const files = num('files_compacted');
            return files !== null ? `${fmtCount(files)} file${files === 1 ? '' : 's'}` : DASH;
        }
        const documents = num(family === 'long_document' ? 'documents_submitted' : 'documents');
        const bytes = num(family === 'long_document' ? 'bytes_submitted' : 'bytes');
        const parts = [];
        if (documents !== null) parts.push(`${fmtCount(documents)} document${documents === 1 ? '' : 's'}`);
        if (bytes !== null) parts.push(fmtBytes(bytes));
        return parts.length ? parts.join(' · ') : DASH;
    }

    function operationRow(row) {
        const family = FAMILIES.includes(row.family) && row.family !== 'short' ? row.family : '';
        const state = TERMINAL.includes(row.state) || ACTIVE.includes(row.state) ? row.state : '';
        const space = typeof row.space_id === 'string' && SPACE_ID_RE.test(row.space_id) ? row.space_id : '';
        const when = state && ACTIVE.includes(state) ? (row.started_at || row.queued_at) : (row.finished_at || row.started_at || row.queued_at);
        return {
            key: `${space}/${family}/${text(row.op_id)}`,
            family, familyLabel: family ? FAMILY_SINGULAR[family] : 'Unknown family',
            op: text(row.op_id), parent: text(row.parent_op_id), space,
            origin: ORIGINS.includes(row.origin) ? row.origin : '', channel: text(row.channel).slice(0, 32),
            requestedBy: text(row.requested_by).slice(0, 128),
            state, stateLabel: state ? OUTCOME_LABELS[state] : 'Unknown state', severity: state ? OUTCOME_SEVERITY[state] : 'neutral',
            active: ACTIVE.includes(state),
            error: text(row.error).slice(0, 64), reason: text(row.reason).slice(0, 64),
            queuedAt: text(row.queued_at), startedAt: text(row.started_at), finishedAt: text(row.finished_at),
            when: text(when), duration: isNum(row.duration_s) ? row.duration_s : null, wait: isNum(row.wait_s) ? row.wait_s : null,
            attempts: isCount(row.attempts) ? row.attempts : null,
            volume: volumeText(family, row.measures), measures: measureList(row.measures),
        };
    }

    // ═══════════════ Ranking, heatmap, distributions ═══════════════

    function rankingRows(summary) {
        const ranking = summary.ranking;
        if (!isObj(ranking) || !Array.isArray(ranking.rows)) return null;
        const rows = ranking.rows.filter(row => isObj(row) && typeof row.space_id === 'string' && SPACE_ID_RE.test(row.space_id) && isCount(row.value))
            .map(row => ({ space: row.space_id, value: row.value, lastActivity: text(row.last_activity_at) }));
        const others = isObj(ranking.others) && isCount(ranking.others.spaces) && isCount(ranking.others.value)
            ? { spaces: ranking.others.spaces, value: ranking.others.value } : null;
        return { rankBy: RANK_BY.includes(ranking.rank_by) ? ranking.rank_by : 'operations', rows, others };
    }

    function heatmapView(summary) {
        const map = summary.heatmap;
        const width = summary.window.buckets.length;
        if (!isObj(map) || !Array.isArray(map.spaces) || !Array.isArray(map.cells)) return null;
        const rows = [];
        map.spaces.forEach((space, i) => {
            const cells = map.cells[i];
            if (typeof space === 'string' && SPACE_ID_RE.test(space) && Array.isArray(cells) && cells.length === width && cells.every(isCount)) {
                rows.push({ space, cells });
            }
        });
        const max = rows.reduce((top, row) => Math.max(top, ...row.cells), 0);
        return { rows, max, omitted: isCount(map.omitted) ? map.omitted : 0 };
    }

    // Five intensity classes; zero is its own class, so a pale cell never reads as "no data".
    function heatLevel(count, max) {
        if (!isCount(count) || !isCount(max) || max <= 0 || count <= 0) return 0;
        return Math.min(4, Math.ceil((count / max) * 4));
    }

    function distributionView(summary, family) {
        const all = summary.distributions;
        if (!isObj(all) || !own(all, family)) return { present: false };
        const d = all[family];
        if (d === null) return { present: true, collected: false };
        if (!isObj(d)) return { present: false };
        const quantile = key => {
            const q = isObj(d[key]) ? d[key] : {};
            const absence = isCount(q.n) && q.n > 0 && isNum(q.p95) && q.p95 >= 0 ? ''
                : q.n === 0 && isCount(q.excluded) ? q.excluded === 0 ? 'empty' : 'unreported' : 'unavailable';
            return { p50: isNum(q.p50) ? q.p50 : null, p95: isNum(q.p95) ? q.p95 : null, max: isNum(q.max) ? q.max : null,
                n: isCount(q.n) ? q.n : 0, excluded: isCount(q.excluded) ? q.excluded : 0, absence };
        };
        const h = isObj(d.histogram) ? d.histogram : null;
        const counts = h && Array.isArray(h.counts) && h.counts.length === DURATION_EDGES_S.length && h.counts.every(isCount) ? h.counts : null;
        const edges = h && Array.isArray(h.edges_s) && h.edges_s.length === DURATION_EDGES_S.length + 1 ? h.edges_s : DURATION_EDGES_S.concat([null]);
        return { present: true, collected: true, execution: quantile('execution_s'), wait: quantile('wait_s'), counts, edges };
    }

    // ═══════════════ Backlog ═══════════════

    const BACKLOG_ITEMS = Object.freeze([
        ['short_pending', 'Pending notes', fmtCount], ['short_bytes', 'Pending bytes', fmtBytes],
        ['oldest_pending_at', 'Oldest pending note', fmtInstant],
        ['mid_files', 'MID files', fmtCount], ['mid_bytes', 'MID size', fmtBytes],
        ['archive_pending', 'Archives awaiting projection', fmtCount],
        ['archive_oldest_at', 'Oldest pending archive', fmtInstant],
        ['archive_blocked', 'Archives blocked', fmtCount], ['archive_retrying', 'Archives retrying', fmtCount],
    ]);

    function backlogItems(summary, options) {
        const backlog = summary.backlog;
        if (!isObj(backlog) || backlog.collected === false) return null;
        return BACKLOG_ITEMS.map(([key, label, formatter]) => {
            const entry = isObj(backlog[key]) ? backlog[key] : {};
            const reporting = isCount(entry.reporting) ? entry.reporting : 0;
            const missing = isCount(entry.missing) ? entry.missing : 0;
            const known = entry.value !== null && entry.value !== undefined;
            return {
                key, label, display: known ? formatter(entry.value, options) : DASH,
                note: missing ? `${fmtCount(reporting)} of ${fmtCount(reporting + missing)} spaces reporting` : '',
            };
        });
    }

    const api = Object.freeze({
        DASH, MINUS, SPACE_ID_RE, WINDOWS, WINDOW_LABELS, FAMILIES, OP_FAMILIES, FAMILY_LABELS, FAMILY_SINGULAR, TERMINAL, ACTIVE,
        OUTCOME_LABELS, OUTCOME_SEVERITY, ORIGINS, ORIGIN_LABELS, RANK_BY, RANK_LABELS, DURATION_EDGES_S, PAGE_SIZES, MAX_SPACE_IDS,
        GAP_CAUSES, MEASURE_LABELS, TIMING_ABSENCE,
        defaultFilters, defaultTable, normalizeFilters, normalizeTable, summaryArgs, analyticsSummaryArgs, operationsArgs, operationsApplicable,
        activeWorkFamilies, activeWorkArgs, isDefaultFilters,
        OPERATIONS_PATH, parseOperationsQuery, operationsQuery, operationsPath, activityHandoff, ACTIVITY_FAMILIES, analyticsPath, parseAnalyticsQuery,
        classifySummary, classifyPage, unavailableText,
        fmtCount, fmtDecimal, fmtBytes, fmtDuration, fmtDurationShort, fmtPercent, fmtCoverage, fmtSigned, fmtMeasure, measureCoverage, fmtRatioParts, fmtInstant,
        bucketLabel, codeLabel,
        bucketRange, durationBinRange, durationBinLabel,
        kpiTiles, analyticsKpis, analyticsActivity, analyticsCharts, coverageView, timelineSeries, operationRow, rankingRows, heatmapView, heatLevel, distributionView, backlogItems,
    });
    globalThis.PortalDashboardModel = api;
})();
