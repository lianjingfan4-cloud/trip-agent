/* Build me/travel/ from the Trip Agent web/ source in trip-agent/.
   Usage: node me/_tools/build-travel.mjs [https://public-api-origin]
   Falls back to env TRIP_PUBLIC_API or ../../_trip-deploy/api-base.txt. */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..', '..');
const src = process.env.TRIP_WEB_DIR || path.join(root, 'trip-agent', '01-AI旅行助手', '06.源代码', 'trip-agent', 'web');
const out = path.join(root, 'me', 'travel');
const apiFile = path.join(root, '_trip-deploy', 'api-base.txt');

let api = process.argv[2] || process.env.TRIP_PUBLIC_API || '';
if (!api && fs.existsSync(apiFile)) api = fs.readFileSync(apiFile, 'utf8').trim();
api = api.replace(/\/+$/, '');

if (!fs.existsSync(path.join(src, 'index.html'))) throw new Error('Trip Agent web source not found: ' + src);
fs.rmSync(out, { recursive: true, force: true });
fs.mkdirSync(out, { recursive: true });
fs.cpSync(src, out, { recursive: true });

// Site-specific API origin.
fs.writeFileSync(path.join(out, 'config.js'), 'window.TRIP_API_BASE = ' + JSON.stringify(api) + ';\n', 'utf8');
fs.copyFileSync(path.join(here, 'travel-site-embed.css'), path.join(out, 'site-embed.css'));

const pill = '<a class="trip-site-pill" href="../index.html" aria-label="回到范连璟的主页"><span class="tsp-arrow" aria-hidden="true">←</span><span class="tsp-name">范连璟</span><span class="tsp-dot" aria-hidden="true"></span><span class="tsp-mod">环游</span></a>';
const stamp = 'v' + Date.now().toString(36);
for (const [file, title] of [['index.html', '环游 · Trip Agent 智旅汇 · 范连璟'], ['demo.html', '环游 · 一句话旅行 · 范连璟']]) {
  const p = path.join(out, file);
  if (!fs.existsSync(p)) continue;
  let html = fs.readFileSync(p, 'utf8');
  html = html.replace(/<title>[\s\S]*?<\/title>/, '<title>' + title + '</title>');
  html = html.replace('</head>', '  <link rel="stylesheet" href="site-embed.css">\n</head>');
  html = html.replace('<body>', '<body>\n  ' + pill);
  html = html.replace('src="config.js"', 'src="config.js?' + stamp + '"');
  // Make sure the local preview fallback link never escapes the deployed folder.
  html = html.replace(/href="\/(?!\/)/g, 'href="');
  fs.writeFileSync(p, html, 'utf8');
}
// demo.js overwrites document.title at boot; keep the site-facing name in this copy only.
const demoJs = path.join(out, 'demo.js');
if (fs.existsSync(demoJs)) {
  let js = fs.readFileSync(demoJs, 'utf8');
  js = js.replace("document.title = 'Trip Agent · 一句话旅行 Demo';", "document.title = '环游 · 一句话旅行 · 范连璟';");
  fs.writeFileSync(demoJs, js, 'utf8');
}

// Guard: no root-absolute asset or API paths may remain (the page lives at /flj520/travel/).
const bad = [];
for (const f of fs.readdirSync(out)) {
  if (!/\.(html|css|js)$/.test(f) || f === 'config.js') continue;
  const s = fs.readFileSync(path.join(out, f), 'utf8');
  if (/(?:href|src)="\/(?!\/)|fetch\('\/api/.test(s)) bad.push(f);
}
if (bad.length) throw new Error('root-absolute references remain in: ' + bad.join(', '));
console.log('travel built: ' + out + ' (' + fs.readdirSync(out).length + ' entries, API=' + (api || 'same-origin') + ')');
