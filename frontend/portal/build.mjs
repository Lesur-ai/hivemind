import { build } from 'vite';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, readdir, rm, mkdir, copyFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const repository = path.resolve(root, '../..');
const destination = path.join(repository, 'src/live_mem/static/portal');
const vendor = path.join(repository, 'third_party/hivemind-ui');
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const json = value => JSON.stringify(value, null, 2) + '\n';

async function compileEntry(input, script, style, outDir) {
  let moduleRoots;
  const shell = script === 'shell.js';
  const scripts = shell ? ['shell.js', 'shell-react.js', 'shell-ui.js', 'shell-runtime.js', 'shell-space.js'] : [script];
  await build({
    configFile: false, root, base: '/static/portal/', logLevel: 'warn',
    plugins: [{ name: 'portal-delivery-contract', generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter(item => item.type === 'chunk');
      if (chunks.length !== scripts.length || chunks.some(chunk => !scripts.includes(chunk.fileName)
          || chunk.dynamicImports.length || chunk.imports.some(name => !scripts.includes(name)))) {
        throw new Error('Portal must contain only the fixed static module graph, without dynamic chunks: ' + JSON.stringify(chunks.map(({fileName, imports, dynamicImports}) => ({fileName, imports, dynamicImports}))));
      }
      if (chunks.some(chunk => Buffer.byteLength(chunk.code) > 524288)) {
        throw new Error('Portal script exceeds the default response limit');
      }
      moduleRoots = {};
      for (const name of ['react', 'react-dom', '@base-ui/react']) {
        const roots = new Set(chunks.flatMap(chunk => Object.keys(chunk.modules)).flatMap(id => {
          const normalized = id.replaceAll('\\', '/');
          const marker = `/node_modules/${name}/`;
          const index = normalized.lastIndexOf(marker);
          return index < 0 ? [] : [normalized.slice(0, index + marker.length)];
        }));
        if (roots.size !== 1) throw new Error(`Expected one bundled ${name}, found ${roots.size}`);
        moduleRoots[name] = 1;
      }
    } }],
    build: {
      outDir, emptyOutDir: true, sourcemap: false, assetsInlineLimit: 0,
      cssCodeSplit: false, modulePreload: false, target: 'es2022',
      rolldownOptions: {
        onwarn(warning, warn) {
          // Client-only bundle: the RSC marker has no server boundary here.
          if (warning.code === 'MODULE_LEVEL_DIRECTIVE' && warning.message.includes('use client')) return;
          warn(warning);
        },
        input,
        output: {
          codeSplitting: shell ? { groups: [
            // #3386: every chunk keeps at least 32768 bytes under the limit.
            // A group also captures what its modules import, so a module shared by
            // the shell and space-base/ follows the Space partition unless a
            // higher-priority group claims it. Hence: self-contained libraries that
            // import nothing but each other and React (the Space graph's d3 layout
            // engines, #1512, and the leaves of Base UI and the shell) sit with
            // React; leaf shell utilities shared with space-base/ sit with the DS.
            // Chunk imports stay acyclic: react <- ui <- space <- shell.
            { name: 'shell-space', test: /\/src\/shell\/space-base\//, priority: 5 },
            { name: 'shell-react', test: /\/node_modules\/(?:react|react-dom|scheduler|d3-[a-z0-9-]+|qr|@floating-ui\/[a-z0-9-]+|use-sync-external-store)\//, priority: 20 },
            { name: 'shell-ui', test: /\/node_modules\/|\/src\/shell\/(?:browserAccess|stepUp|requestId|legacy|sessionDrafts)\.js$/, priority: 10 },
          ] } : false,
          entryFileNames: script, chunkFileNames: shell ? chunk => chunk.name === 'rolldown-runtime' ? 'shell-runtime.js' : '[name].js' : 'FORBIDDEN-[name].js',
          assetFileNames(asset) {
            const name = asset.names?.[0] || asset.name || '';
            if (name.endsWith('.css')) return style;
            if (['InstrumentSans.woff2', 'InstrumentSans-Italic.woff2'].includes(name)) return name;
            throw new Error(`Unexpected portal asset: ${name}`);
          },
        },
      },
    },
  });
  return moduleRoots;
}

export async function compilePortal() {
  const provenance = JSON.parse(await readFile(path.join(vendor, 'provenance.json'), 'utf8'));
  const archive = await readFile(path.join(vendor, 'hivemind-ui.tgz'));
  if (sha256(archive) !== provenance.sha256 ||
      `sha512-${createHash('sha512').update(archive).digest('base64')}` !== provenance.integrity) {
    throw new Error('DS archive integrity mismatch');
  }
  const lock = JSON.parse(await readFile(path.join(root, 'package-lock.json'), 'utf8'));
  const dsLock = lock.packages['node_modules/@lesur-ai/hivemind-ui'];
  if (dsLock?.integrity !== provenance.integrity || dsLock?.version !== provenance.version) {
    throw new Error('DS lockfile does not match the authorized archive');
  }
  const copies = execFileSync('npm', ['ls', 'react', 'react-dom', '@base-ui/react', '--parseable', '--all'],
    { cwd: root, encoding: 'utf8' }).trim().split('\n');
  for (const name of ['react', 'react-dom', '@base-ui/react']) {
    const matches = copies.filter(value => value.replaceAll('\\', '/').endsWith(`/node_modules/${name}`));
    if (matches.length !== 1) throw new Error(`Expected one installed ${name}, found ${matches.length}`);
  }
  const temporary = await mkdtemp(path.join(tmpdir(), 'hivemind-portal-'));
  try {
    // The isolated probe is self-contained. The shell's fixed STATIC module
    // graph shares one React/React DOM/Base UI copy and keeps every response
    // below the runtime cap. Neither entry permits dynamic imports.
    let moduleRoots;
    const fonts = {};
    for (const [input, script, style] of [
      [path.join(root, 'probe.html'), 'portal.js', 'portal.css'],
      [path.join(root, 'src/shell/main.jsx'), 'shell.js', 'shell.css'],
    ]) {
      const output = await mkdtemp(path.join(tmpdir(), 'hivemind-portal-entry-'));
      try {
        moduleRoots = await compileEntry(input, script, style, output);
        for (const name of await readdir(output)) {
          const bytes = await readFile(path.join(output, name));
          if (name.endsWith('.woff2')) {
            if (fonts[name] && !fonts[name].equals(bytes)) throw new Error(`Diverging font asset: ${name}`);
            fonts[name] = bytes;
          }
          await writeFile(path.join(temporary, name), bytes);
        }
      } finally {
        await rm(output, { recursive: true, force: true });
      }
    }
    let notices = 'Hivemind Portal compiled dependencies\n\n';
    notices += await readFile(path.join(vendor, 'DS-DISTRIBUTION-GRANT.txt'), 'utf8');
    notices += '\n\n' + await readFile(path.join(root, 'node_modules/@lesur-ai/hivemind-ui/THIRD_PARTY_NOTICES.txt'), 'utf8');
    const dependencies = {};
    for (const [relative, entry] of Object.entries(lock.packages).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)) {
      if (!relative || entry.dev || relative === 'node_modules/@lesur-ai/hivemind-ui') continue;
      const directory = path.join(root, relative);
      const manifest = JSON.parse(await readFile(path.join(directory, 'package.json'), 'utf8'));
      const licenseFiles = (await readdir(directory)).filter(name => /^(?:licen[cs]e|copying)(?:\.|$)/i.test(name)).sort();
      if (!licenseFiles.length) throw new Error(`Missing runtime license text for ${manifest.name}`);
      dependencies[manifest.name] = { version: manifest.version, integrity: entry.integrity, license: manifest.license };
      notices += `\n\n=== ${manifest.name} ${manifest.version} (${manifest.license}) ===\n`;
      for (const filename of licenseFiles) notices += await readFile(path.join(directory, filename), 'utf8');
    }
    await writeFile(path.join(temporary, 'THIRD_PARTY_NOTICES.txt'), notices);
    const names = (await readdir(temporary)).sort();
    const expected = ['InstrumentSans-Italic.woff2', 'InstrumentSans.woff2', 'THIRD_PARTY_NOTICES.txt', 'portal.css', 'portal.js', 'probe.html', 'shell.css', 'shell.js', 'shell-react.js', 'shell-ui.js', 'shell-runtime.js', 'shell-space.js'].sort();
    if (json(names) !== json(expected)) throw new Error(`Unexpected output inventory: ${names.join(', ')}`);
    const files = {};
    for (const name of names) files[name] = sha256(await readFile(path.join(temporary, name)));
    const html = await readFile(path.join(temporary, 'probe.html'), 'utf8');
    for (const [script, style] of [['portal.js', 'portal.css'], ['shell.js', 'shell.css'], ['shell-react.js', 'shell.css'], ['shell-ui.js', 'shell.css'], ['shell-runtime.js', 'shell.css'], ['shell-space.js', 'shell.css']]) {
      const css = await readFile(path.join(temporary, style), 'utf8');
      const js = await readFile(path.join(temporary, script), 'utf8');
      if (/data:font|https?:\/\//.test(css) || /sourceMappingURL|\beval\s*\(|new Function\s*\(/.test(js)) {
        throw new Error('Forbidden runtime font/script delivery');
      }
    }
    if (/<script\b[^>]*>\s*[^<\s]/i.test(html)) throw new Error('Forbidden runtime font/script delivery');
    // #2031: one undefined variable drops a whole `font` declaration, so a heading that names a
    // DS heading role the pinned DS does not define silently renders as body text.
    for (const style of ['portal.css', 'shell.css']) {
      const css = await readFile(path.join(temporary, style), 'utf8');
      const defined = new Set(Array.from(css.matchAll(/(--hm-[\w-]+)\s*:/g), match => match[1]));
      const missing = [...new Set(Array.from(css.matchAll(/var\(\s*(--hm-font-heading-[\w-]+)/g), match => match[1]))]
        .filter(name => !defined.has(name)).sort();
      if (missing.length) throw new Error(`Undefined DS heading typography in ${style}: ${missing.join(', ')}`);
    }
    await writeFile(path.join(temporary, 'manifest.json'), json({ schema: 1, ds: provenance, copies: moduleRoots, dependencies, files }));
    return temporary;
  } catch (error) {
    await rm(temporary, { recursive: true, force: true });
    throw error;
  }
}

const temporary = await compilePortal();
try {
  const names = (await readdir(temporary)).sort();
  if (process.argv.includes('--check')) {
    if (json((await readdir(destination)).sort()) !== json(names)) throw new Error('Portal output inventory drift');
    for (const name of names) {
      if (!(await readFile(path.join(destination, name))).equals(await readFile(path.join(temporary, name)))) {
        throw new Error(`Portal output drift: ${name}; rebuild and review qualified output`);
      }
    }
    console.log('Portal drift guard: exact output match; single React/React DOM/Base UI; archive integrity verified');
  } else {
    await mkdir(destination, { recursive: true });
    const obsolete = (await readdir(destination)).filter(name => !names.includes(name));
    if (obsolete.length) throw new Error(`Review obsolete output before removal: ${obsolete.join(', ')}`);
    for (const name of names) await copyFile(path.join(temporary, name), path.join(destination, name));
    console.log(`Portal built: ${names.join(', ')}`);
  }
} finally {
  await rm(temporary, { recursive: true, force: true });
}
