import { FileTextIcon } from '@lesur-ai/hivemind-ui';

export const bankFileSize = value => {
  if (!Number.isSafeInteger(value) || value < 0) return '—';
  if (value < 1024) return `${value} B`;
  if (value < 1048576) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1048576).toFixed(1)} MB`;
};

export const BANK_PURPOSE = Object.freeze({
  'activeContext.md': 'Current focus and next steps',
  'progress.md': 'What is done and what is left',
  'projectbrief.md': 'Goals, scope and stakeholders',
  'productContext.md': 'Why the project exists and how it is used',
  'systemPatterns.md': 'Architecture and decisions',
  'techContext.md': 'Stack, setup and constraints',
});

export const BANK_LAYERS = Object.freeze([
  Object.freeze({ id: 'focus', title: 'Current focus', hint: 'Current direction', files: ['activeContext.md'] }),
  Object.freeze({ id: 'progress', title: 'Progress', hint: 'Recent work', files: ['progress.md'] }),
  Object.freeze({ id: 'foundation', title: 'Foundation', hint: 'Stable project context', files: ['projectbrief.md', 'productContext.md', 'systemPatterns.md', 'techContext.md'] }),
]);

const STANDARD = new Set(Object.keys(BANK_PURPOSE));
const PARENTS = Object.freeze({
  'productContext.md': 'projectbrief.md',
  'systemPatterns.md': 'projectbrief.md',
  'techContext.md': 'projectbrief.md',
  'activeContext.md': 'techContext.md',
  'progress.md': 'activeContext.md',
});

export const BANK_BUILT_ON = Object.freeze({
  'productContext.md': ['projectbrief.md'],
  'systemPatterns.md': ['projectbrief.md'],
  'techContext.md': ['projectbrief.md'],
  'activeContext.md': ['projectbrief.md', 'productContext.md', 'systemPatterns.md', 'techContext.md'],
  'progress.md': ['activeContext.md'],
});

export const bankPurpose = filename => Object.hasOwn(BANK_PURPOSE, filename) ? BANK_PURPOSE[filename] : null;
export const bankBuiltOn = filename => Object.hasOwn(BANK_BUILT_ON, filename) ? BANK_BUILT_ON[filename] : [];

export function bankFiles(value) {
  if (!Array.isArray(value)) return [];
  const seen = new Set();
  const files = [];
  for (const item of value) {
    if (!item || typeof item.filename !== 'string' || !item.filename.trim() || seen.has(item.filename)) continue;
    seen.add(item.filename);
    files.push(item);
  }
  return files;
}

/** Build a forest from files that actually exist; missing parents never orphan children. */
export function buildBankTree(value) {
  const files = bankFiles(value);
  const names = new Set(files.map(file => file.filename));
  const nodes = new Map(files.map(file => [file.filename, { id: file.filename, label: file.filename, icon: FileTextIcon, children: [] }]));
  const roots = [];
  for (const file of files) {
    const name = file.filename;
    const parentName = STANDARD.has(name) ? PARENTS[name] : null;
    const parent = parentName && names.has(parentName) ? nodes.get(parentName) : null;
    if (parent) parent.children.push(nodes.get(name));
    else roots.push(nodes.get(name));
  }
  const clean = node => {
    const { children, ...leaf } = node;
    return children.length ? { ...leaf, children: children.map(clean) } : leaf;
  };
  return roots.map(clean);
}

export function bankFileGroups(value) {
  const files = bankFiles(value);
  const byName = new Map(files.map(file => [file.filename, file]));
  const known = new Set(BANK_LAYERS.flatMap(layer => layer.files));
  const groups = BANK_LAYERS.map(layer => ({ ...layer, rows: layer.files.map(name => byName.get(name)).filter(Boolean) }))
    .filter(layer => layer.rows.length);
  const additional = files.filter(file => !known.has(file.filename));
  if (additional.length) groups.push({ id: 'additional', title: 'Other files', hint: 'Added by the consolidation rules', rows: additional });
  return groups;
}
