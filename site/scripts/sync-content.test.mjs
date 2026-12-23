import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { convert, PAGES, parse, sync } from './sync-content.mjs';

const GITHUB = 'https://github.com/adayanecoutinho/training-tracker/';
let root;
const write = (file, text) => {
  fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
  fs.writeFileSync(path.join(root, file), text);
};
const body = (text, source = 'docs/overview.md') => convert(source, text, root).body;

before(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'sync-content-'));
  for (const page of Object.keys(PAGES)) write(page, `# ${page}\n\nText.\n`);
  write('docs/runbook.md', '# Runbook\n');
  write('docs/adr/README.md', '# ADRs\n');
  write('docs/assets/wide.svg', '<svg/>');
  write('docs/assets/tall.svg', '<svg/>');
  write('docs/assets/unused.svg', '<svg/>');
  write('docs/assets/clip.mp4', 'video');
});
after(() => fs.rmSync(root, { recursive: true, force: true }));

test('a link to a published page stays on the site, with its anchor', () => {
  assert.equal(body('[a](../ARCHITECTURE.md#flows)'), '[a](/training-tracker/architecture/#flows)');
  assert.equal(body('[a](docs/overview.md)', 'ARCHITECTURE.md'), '[a](/training-tracker/)');
});

test('a link to any other file or folder goes to GitHub', () => {
  assert.equal(body('[a](runbook.md#x)'), `[a](${GITHUB}blob/main/docs/runbook.md#x)`);
  assert.equal(body('[a](adr/)'), `[a](${GITHUB}tree/main/docs/adr/)`);
  assert.equal(body('[a](https://example.invalid) [b](#here)'), '[a](https://example.invalid) [b](#here)');
});

test('picture, img and Markdown images point at the copied assets', () => {
  assert.equal(
    body('<picture>\n<source media="(max-width: 40rem)" srcset="assets/tall.svg 1x, assets/wide.svg 2x">\n<img src="assets/wide.svg" alt="a">\n</picture>'),
    '<picture>\n<source media="(max-width: 40rem)" srcset="/training-tracker/assets/tall.svg 1x, /training-tracker/assets/wide.svg 2x">\n<img src="/training-tracker/assets/wide.svg" alt="a">\n</picture>',
  );
  assert.equal(body('![a](assets/wide.svg)'), '![a](/training-tracker/assets/wide.svg)');
  assert.equal(body('[![a](assets/wide.svg)](demo.md)'), '[![a](/training-tracker/assets/wide.svg)](/training-tracker/demo/)');
});

test('a light and dark pair follows the theme switch of the site', () => {
  assert.equal(
    body('<picture>\n<source media="(prefers-color-scheme: dark)" srcset="assets/tall.svg">\n<img src="assets/wide.svg" width="9" alt="a">\n</picture>'),
    '<img class="dark:sl-hidden" src="/training-tracker/assets/wide.svg" width="9" alt="a">\n<img class="light:sl-hidden" src="/training-tracker/assets/tall.svg" width="9" alt="a">',
  );
});

test('front matter is optional and gives the description', () => {
  assert.deepEqual(parse('a.md', '---\ndescription: "One: two."\n---\n\n# Title\n\nText.\n'),
    { title: 'Title', description: 'One: two.', text: '\nText.\n' });
  assert.deepEqual(parse('a.md', '# Title\nText.\n'), { title: 'Title', description: undefined, text: 'Text.\n' });
  assert.throws(() => parse('a.md', '---\ndescription: x\n---\nText.\n'), /must start with an H1/);
});

test('a video, its poster and a plain link to it point at the copied assets', () => {
  const { body: page, assets } = convert(
    'docs/demo.md',
    '<video controls poster="assets/wide.svg" src="assets/clip.mp4">\n</video>\n\n[Open](assets/clip.mp4)',
    root,
  );
  assert.equal(
    page,
    '<video controls poster="/training-tracker/assets/wide.svg" src="/training-tracker/assets/clip.mp4">\n</video>\n\n[Open](/training-tracker/assets/clip.mp4)',
  );
  assert.deepEqual([...assets].sort(), ['docs/assets/clip.mp4', 'docs/assets/wide.svg']);
});

test('code is untouched and HTML comments are dropped', () => {
  const code = '```md\n[a](missing.md) <!-- kept -->\n```';
  assert.equal(body(`${code}\n\`[a](missing.md)\`\n<!-- note\n[a](missing.md) -->End`), `${code}\n\`[a](missing.md)\`\nEnd`);
});

test('a missing file, or media outside docs/assets, stops the build', () => {
  assert.throws(() => body('[a](missing.md)'), /broken link/);
  assert.throws(() => body('<img src="assets/missing.svg">'), /broken link/);
  assert.throws(() => body('![a](runbook.md)'), /media must be/);
});

test('sync writes only the listed pages and only the assets they use', () => {
  write('docs/overview.md', '# Training "Tracker"\n\n<img src="assets/wide.svg" alt="a">\n');
  const site = path.join(root, 'site');
  sync(root, site);
  assert.deepEqual(
    fs.readdirSync(path.join(site, 'src/content/docs')).sort(),
    Object.values(PAGES).map((slug) => `${slug}.md`).sort(),
  );
  assert.deepEqual(fs.readdirSync(path.join(site, 'public/assets')), ['wide.svg']);
  assert.match(fs.readFileSync(path.join(site, 'src/content/docs/index.md'), 'utf8'), /^---\ntitle: "Training \\"Tracker\\""\n/);
});
