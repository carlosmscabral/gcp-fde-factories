// Unit tests for docs-site/scripts/sync-guide.mjs and sync-assets.mjs using Node built-in test runner.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const scriptsDir = path.dirname(fileURLToPath(import.meta.url));
const docsSiteDir = path.resolve(scriptsDir, '..');

test('sync-guide.mjs generates all expected Starlight pages with valid frontmatter and zero broken alerts', () => {
  const out = execFileSync(process.execPath, [path.join(scriptsDir, 'sync-guide.mjs')], {
    cwd: docsSiteDir,
    encoding: 'utf8',
  });
  assert.match(out, /\[sync-guide\] Generated \d+ guide pages \+ \d+ operational reference pages/);

  const samplePage = path.join(docsSiteDir, 'src', 'content', 'docs', 'fundamentos', 'o-que-e-scion.md');
  assert.ok(fs.existsSync(samplePage), 'Expected generated fundamentos/o-que-e-scion.md');
  const content = fs.readFileSync(samplePage, 'utf8');
  assert.match(content, /^---\ntitle: "/);
  assert.match(content, /editUrl: "https:\/\/github\.com\/.*\/docs\/AGENT_AUTHORING_AND_OPERATIONS\.md"/);
  assert.doesNotMatch(content, /^>\s*\[!(TIP|NOTE|IMPORTANT|WARNING|CAUTION)\]/m);

  const invPage = path.join(docsSiteDir, 'src', 'content', 'docs', 'guias', 'invariantes.md');
  assert.ok(fs.existsSync(invPage), 'Expected generated guias/invariantes.md');
  assert.match(fs.readFileSync(invPage, 'utf8'), /editUrl: "https:\/\/github\.com\/.*\/docs\/INVARIANTS\.md"/);
});

test('sync-assets.mjs copies diagram PNGs and interactive HTML files into public/', () => {
  const out = execFileSync(process.execPath, [path.join(scriptsDir, 'sync-assets.mjs')], {
    cwd: docsSiteDir,
    encoding: 'utf8',
  });
  assert.match(out, /\[sync-assets\] Synced \d+ PNG assets and 1 interactive HTML pages/);
  assert.ok(fs.existsSync(path.join(docsSiteDir, 'public', 'interactive', 'gcp-factory-architectures.html')));
});

test('generated Starlight pages keep explicit PT-BR vs [EN] language parity and valid Mermaid v11 labels', () => {
  const astroCfg = fs.readFileSync(path.join(docsSiteDir, 'astro.config.mjs'), 'utf8');
  assert.match(astroCfg, /label:\s*'Guias Operacionais \(PT-BR\)'/);
  assert.match(astroCfg, /label:\s*'Governance, Specs & Reference \(EN\)'/);

  // Every English reference page must advertise [EN] in its frontmatter title so PT-BR headings never wrap EN prose.
  const enSlugs = [
    'guias/platform-hub-setup.md',
    'guias/enterprise-prerequisites.md',
    'guias/invariantes.md',
    'guias/hillclimbing-charter.md',
    'guias/qualification-status.md',
    'guias/upgrade-and-maintenance.md',
    'guias/adrs.md',
  ];
  const contentDir = path.join(docsSiteDir, 'src', 'content', 'docs');
  for (const rel of enSlugs) {
    const body = fs.readFileSync(path.join(contentDir, rel), 'utf8');
    assert.match(body, /^---\ntitle: ".*\[EN\]"/, `Expected [EN] marker in frontmatter title of ${rel}`);
  }

  // Guard every generated Mermaid fence against Mermaid v11 ordered-list parse errors ("0. ") and raw placeholder HTML tags.
  const walkMd = (dir) => {
    const out = [];
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) out.push(...walkMd(full));
      else if (entry.name.endsWith('.md') || entry.name.endsWith('.mdx')) out.push(full);
    }
    return out;
  };
  for (const file of walkMd(contentDir)) {
    const text = fs.readFileSync(file, 'utf8');
    for (const m of text.matchAll(/```mermaid\n([\s\S]*?)```/g)) {
      const block = m[1];
      assert.doesNotMatch(
        block,
        /\["\d+\.\s+/,
        `Mermaid node label starting with "<N>. " triggers Mermaid v11 "Unsupported markdown: list" in ${file}`,
      );
      assert.doesNotMatch(
        block,
        /<pfx>/,
        `Raw <pfx> tag gets stripped as HTML inside Mermaid label in ${file}`,
      );
    }
  }
});
