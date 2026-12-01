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
  assert.match(out, /\[sync-assets\] Synced \d+ PNG assets and 2 interactive HTML pages/);
  assert.ok(fs.existsSync(path.join(docsSiteDir, 'public', 'interactive', 'gcp-factory-architectures.html')));
  assert.ok(fs.existsSync(path.join(docsSiteDir, 'public', 'interactive', 'hillclimbing-dashboard.html')));
});
