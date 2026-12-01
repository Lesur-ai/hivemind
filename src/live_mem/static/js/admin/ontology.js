/* Bounded, read-only projection of returned ontology YAML. No schema inference. */
const AdminOntology = (() => {
    'use strict';
    const MAX_BYTES = 512 * 1024, MAX_NODES = 5000, MAX_DEPTH = 32;
    const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
    const scalar = value => typeof value === 'string';
    function parse(content) {
        try {
            if (typeof content !== 'string' || content.length > MAX_BYTES
                || new TextEncoder().encode(content).length > MAX_BYTES) throw new Error('size');
            if (typeof jsyaml === 'undefined') throw new Error('parser');
            let depth = 0, nodes = 0;
            const data = jsyaml.load(content, { schema: jsyaml.FAILSAFE_SCHEMA,
                listener(event, state) {
                    if (event === 'open') {
                        if (++depth > MAX_DEPTH || ++nodes > MAX_NODES) throw new Error('complexity');
                    } else {
                        depth--;
                        // FAILSAFE keeps scalars literal and does not resolve merge keys.
                        // Anchors and explicit tags are unnecessary for catalogue previews.
                        if (state.anchor !== null || (state.tag !== null && !['?', '!'].includes(state.tag))) throw new Error('reference/tag');
                    }
                },
            });
            if (!record(data)) throw new Error('mapping');
            const seen = new Set(); let count = 0;
            function inspect(value, level = 0) {
                if (++count > MAX_NODES || level > MAX_DEPTH) throw new Error('complexity');
                if (value && typeof value === 'object') {
                    if (seen.has(value)) throw new Error('alias'); seen.add(value);
                    for (const [key, child] of Object.entries(value)) {
                        if (key === '<<') throw new Error('merge');
                        inspect(child, level + 1);
                    }
                }
            }
            inspect(data);
            for (const key of ['name', 'version', 'description', 'context']) {
                if (Object.hasOwn(data, key) && !scalar(data[key])) throw new Error('identity');
            }
            for (const key of ['entity_types', 'relation_types']) {
                if (!Object.hasOwn(data, key)) continue;
                if (!Array.isArray(data[key])) throw new Error('types');
                for (const item of data[key]) {
                    if (!record(item)) throw new Error('type');
                    for (const field of ['name', 'priority', 'description']) {
                        if (Object.hasOwn(item, field) && !scalar(item[field])) throw new Error('field');
                    }
                    if (Object.hasOwn(item, 'examples') && (!Array.isArray(item.examples) || !item.examples.every(scalar))) throw new Error('examples');
                }
            }
            if (Object.hasOwn(data, 'extraction_rules') && (!record(data.extraction_rules)
                || !Object.values(data.extraction_rules).every(value => scalar(value) || (Array.isArray(value) && value.every(scalar))))) throw new Error('rules');
            return { data };
        } catch {
            return { error: 'Structured preview unavailable. Open the complete YAML to read the returned definition.' };
        }
    }
    return Object.freeze({ parse });
})();
