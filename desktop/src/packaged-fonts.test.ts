import assert from 'node:assert/strict';
import { cp, mkdtemp, readFile, readdir, rm, stat } from 'node:fs/promises';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { createPackage, extractFile, listPackage } from '@electron/asar';
import { getFileMatchers } from 'app-builder-lib/out/fileMatcher';

const frontend = createRequire(path.resolve(__dirname, '../../frontend/package.json'));
const { JSDOM } = frontend('jsdom');
const cssTree = frontend('css-tree');

for (const platform of ['win', 'mac', 'linux'] as const) {
test(`${platform} shell archive keeps only startup fonts and preserves workbench font assets`, async () => {
  const root = path.resolve(__dirname, '..');
  const metadata = JSON.parse(await readFile(path.join(root, 'package.json'), 'utf8'));
  const temporary = await mkdtemp(path.join(os.tmpdir(), 'pulsara-shell-fonts-'));
  try {
    const staging = path.join(temporary, 'app');
    const matchers = getFileMatchers(metadata.build, 'files', staging, {
      defaultSrc: root, globalOutDir: path.join(root, 'release'),
      customBuildOptions: metadata.build[platform], macroExpander: value => value,
    });
    assert.ok(matchers);
    assert.equal(matchers.length, 1);
    const filter = matchers[0].createFilter();
    await cp(root, staging, { recursive: true, filter: async source => filter(source, await stat(source)) });
    const archive = path.join(temporary, 'app.asar');
    await createPackage(staging, archive);
    const files = listPackage(archive, { isPack: false }).map(value => value.replaceAll('\\', '/').replace(/^\//, ''));
    const html = extractFile(archive, path.join('assets', 'startup.html')).toString();
    const document: Document = new JSDOM(html, {url:'file:///assets/startup.html'}).window.document;
    const asset = (value: string) => {
      const url = new URL(value);
      assert.equal(url.protocol, 'file:');
      assert.equal(url.host, '');
      const relative = decodeURIComponent(url.pathname.slice(1));
      assert.ok(files.includes(relative), `Missing startup resource: ${relative}`);
      return relative;
    };
    const styles = Array.from(document.querySelectorAll<HTMLLinkElement>('link[rel~=stylesheet]'), link => asset(link.href));
    const scripts = Array.from(document.scripts).filter(script => script.src).map(script => asset(script.src));
    assert.ok(styles.includes('assets/startup-fonts.css'));
    assert.ok(styles.includes('assets/startup-ui/toast.css'));
    assert.ok(scripts.includes('assets/startup-ui/toast.js'));
    assert.ok(!files.includes('assets/fonts.css'));
    const css = extractFile(archive, path.join('assets', 'startup-fonts.css')).toString();
    const startupFonts: string[] = [];
    cssTree.walk(cssTree.parse(css), {
      visit:'Url',
      enter(this: {atrule?: {name:string}; declaration?: {property:string}}, node: {value:string}) {
        if (this.atrule?.name === 'font-face' && this.declaration?.property === 'src') {
          startupFonts.push(asset(new URL(node.value, 'file:///assets/startup-fonts.css').href));
        }
      },
    });
    assert.deepEqual(files.filter(value => value.endsWith('.woff2')).sort(),
      startupFonts.sort());
    for (const name of startupFonts) {
      assert.deepEqual(extractFile(archive, path.normalize(name)), await readFile(path.join(root, name)));
    }
    // A newly introduced workbench font must not silently grow the native shell.
    assert.equal(filter(path.join(root, 'assets/fonts/misans-future.woff2'),
      await stat(path.join(root, 'assets/fonts/inter-roman.woff2'))), false);
    const renderer = path.resolve(root, '../src/pulsara_agent/desktop_app/static/assets');
    const rendered = await readdir(renderer);
    for (const name of (await readdir(path.join(root, 'assets/fonts'))).filter(value => value.startsWith('misans-') && value.endsWith('.woff2'))) {
      assert.ok(!files.includes('assets/fonts/' + name));
      const published = rendered.find(value => value.startsWith(name.slice(0, -6) + '-') && value.endsWith('.woff2'));
      assert.ok(published, `Missing workbench face: ${name}`);
      assert.deepEqual(await readFile(path.join(renderer, published)),
        await readFile(path.join(root, 'assets/fonts', name)));
    }
    assert.ok(files.includes('assets/fonts/licenses/MiSans-license.pdf'));
  } finally {
    await rm(temporary, { recursive: true, force: true });
  }
});
}
