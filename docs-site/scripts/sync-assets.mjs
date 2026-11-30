// Synchronizes shared diagram PNGs and interactive HTML walkthroughs from ../docs/ into public/
// before Astro dev/build so docs/ remains the single source of truth without duplicating binaries in Git.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const docsDir = path.resolve(rootDir, '..', 'docs');
const publicAssetsDir = path.join(rootDir, 'public', 'assets');
const publicInteractiveDir = path.join(rootDir, 'public', 'interactive');

function copyMatching(srcDir, dstDir, filterFn) {
  fs.rmSync(dstDir, { recursive: true, force: true });
  fs.mkdirSync(dstDir, { recursive: true });
  if (!fs.existsSync(srcDir)) return 0;
  let count = 0;
  for (const entry of fs.readdirSync(srcDir, { withFileTypes: true })) {
    if (entry.isFile() && filterFn(entry.name)) {
      fs.copyFileSync(path.join(srcDir, entry.name), path.join(dstDir, entry.name));
      count += 1;
    }
  }
  return count;
}

const pngCount = copyMatching(path.join(docsDir, 'assets'), publicAssetsDir, (n) => n.endsWith('.png'));
const htmlCount = copyMatching(
  docsDir,
  publicInteractiveDir,
  (n) => n === 'gcp-factory-architectures.html' || n === 'hillclimbing-dashboard.html',
);

console.log(`[sync-assets] Synced ${pngCount} PNG assets and ${htmlCount} interactive HTML pages.`);
