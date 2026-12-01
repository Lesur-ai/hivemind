import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const root = new URL('../../', import.meta.url);
const context = { TextEncoder };
vm.createContext(context);
vm.runInContext(fs.readFileSync(new URL('src/live_mem/static/vendor/js-yaml.min.js', root), 'utf8'), context);
vm.runInContext(fs.readFileSync(process.argv[2] || new URL('src/live_mem/static/js/admin/ontology.js', root), 'utf8') + ';globalThis.parser = AdminOntology;', context);
const parse = context.parser.parse;
for (const file of fs.readdirSync(new URL('services/graph-memory/ONTOLOGIES/', root))) {
    const result = parse(fs.readFileSync(new URL(`services/graph-memory/ONTOLOGIES/${file}`, root), 'utf8'));
    assert.equal(result.error, undefined, `bundled ${file}`);
    assert.ok(result.data.entity_types.length > 0);
    assert.ok(result.data.relation_types.length > 0);
    assert.ok(result.data.extraction_rules);
}
const flow = parse('name: general\nversion: "01.0"\nentity_types: [{name: "<script>", priority: high, examples: ["true", "#literal"]}]\nextraction_rules: {threshold: 001, enabled: false}');
assert.equal(flow.data.entity_types[0].name, '<script>');
assert.equal(flow.data.extraction_rules.threshold, '001', 'scalar fidelity');
assert.equal(flow.data.extraction_rules.enabled, 'false');
assert.equal(flow.data.version, '01.0');
assert.equal(parse('name: only').data.entity_types, undefined, 'absent fields stay absent');
for (const [label, content] of [
    ['size', 'name: ' + 'x'.repeat(512 * 1024)],
    ['utf8 bytes', 'name: ' + 'é'.repeat(256 * 1024)],
    ['nodes', 'unknown: [' + Array(5100).fill('x').join(',') + ']'],
    ['depth', 'unknown: ' + '['.repeat(40) + 'x' + ']'.repeat(40)],
    ['anchor', 'name: &a example'],
    ['alias', 'unknown: &a [*a]'],
    ['tag', 'name: !!str tagged'],
    ['duplicate', 'name: first\nname: second'],
    ['merge', 'name: test\nunknown: {"<<": foo}'],
    ['invalid', 'entity_types: ['],
    ['types', 'entity_types: [scalar]'],
    ['nested description', 'entity_types: [{name: x, description: {unexpected: data}}]'],
    ['examples', 'entity_types: [{examples: [nested: map]}]'],
    ['rules', 'extraction_rules: {nested: {object: value}}'],
    ['identity', 'name: [not, scalar]'],
    ['documents', 'name: first\n---\nname: second'],
    ['root', '[not, mapping]'],
]) assert.ok(parse(content).error, `reject ${label}`);
assert.equal({}.polluted, undefined);
console.log('admin ontology parser: ok');
