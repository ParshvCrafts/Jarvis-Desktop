// Jarvis Voice: a small set of things the assistant may do in the VS Code window in front. It listens on a named pipe
// that only this Windows user can write to. One JSON line in, one out. There is no way to run a command, a task or a
// terminal through it, and it never sends anything anywhere.
'use strict';
const net = require('net');
const vscode = require('vscode');
const T = require('./text');

const no = (text) => ({ state: 'no', text });
const done = (text, more) => ({ state: 'done', text, ...more });
let stops = 0; // counts your Stops
let seen = 0; // counts F19 presses. VS Code passes them on with where the cursor is (package.json), but not from a terminal
let where = '';
let last = null; // our last edit: what the file was, and what we made of it

function editor() {
  const e = vscode.window.activeTextEditor;
  if (!e) throw no('No file is open in the editor.');
  return e;
}
const name = (e) => e.document.uri.path.split('/').pop();
const range = (d, [a, b]) => new vscode.Range(d.positionAt(a), d.positionAt(b));
const count = (n, what) => `${n} ${what}${n === 1 ? '' : 's'}`;
const until = async (test, ms = 800) => {
  for (const end = Date.now() + ms; ; await new Promise((r) => setTimeout(r, 15))) {
    if (test()) return true;
    if (Date.now() > end) return false;
  }
};

async function select(e, r, text) {
  const at = await vscode.window.showTextDocument(e.document, { viewColumn: e.viewColumn, selection: r });
  at.revealRange(r, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
  return at.selection.isEqual(new vscode.Selection(r.start, r.end)) ? done(text)
    : { state: 'unconfirmed', text: 'The editor did not take the selection.' };
}

/** One undoable edit, checked against the text it should give. */
async function change(e, parts, text) {
  const d = e.document;
  const before = d.getText();
  let want = before;
  for (const [[a, b], s] of [...parts].sort((x, y) => y[0][0] - x[0][0])) want = want.slice(0, a) + s + want.slice(b);
  if (want === before) return no('That changes nothing.');
  const ok = await e.edit((b) => parts.forEach(([p, s]) => b.replace(range(d, p), s)));
  if (!ok) return no(`${name(e)} can't be changed.`);
  // VS Code writes its own line ends into what is inserted
  if (d.getText().replace(/\r/g, '') !== want.replace(/\r/g, '')) return { state: 'unconfirmed', text: 'The file changed, but not as I expected. Check it.' };
  last = { uri: d.uri.toString(), version: d.version, before };
  const [[a], s] = parts[0];
  if (parts.length === 1) e.selection = new vscode.Selection(d.positionAt(a), d.positionAt(a + s.length));
  e.revealRange(e.selection, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
  return done(text);
}

function pick(e, words, n, whole) {
  const found = T.places(e.document.getText(), words, whole);
  if (!found.length && whole && T.places(e.document.getText(), words).length) throw no(`\u201c${words}\u201d is only inside other words in ${name(e)}, so I left it alone.`);
  if (!found.length) throw no(`I can't find \u201c${words}\u201d in ${name(e)}.`);
  if (n && n > found.length) throw no(`\u201c${words}\u201d is in ${name(e)} only ${count(found.length, 'time')}.`);
  return found;
}

function one(e, words, n) {
  const found = pick(e, words, n, true);
  if (n) return found[n - 1];
  if (found.length === 1) return found[0];
  const { document: d, selection: sel } = e;
  const inside = found.filter((p) => sel.contains(range(d, p)));
  if (inside.length === 1) return inside[0]; // the one you selected or found just now
  const line = found.filter((p) => d.positionAt(p[0]).line === sel.active.line);
  if (line.length === 1) return line[0];
  const lines = [...new Set(found.map((p) => d.positionAt(p[0]).line + 1))];
  throw no(`\u201c${words}\u201d is there ${found.length} times, on line${lines.length > 1 ? 's' : ''} ${lines.slice(0, 6).join(', ')}`
    + `${lines.length > 6 ? ', \u2026' : ''}. Say \u201cthe second ${words}\u201d or \u201cevery ${words}\u201d.`);
}

const FUNCTIONS = new Set([vscode.SymbolKind.Function, vscode.SymbolKind.Method, vscode.SymbolKind.Constructor]);
async function symbols(e) {
  const out = [];
  const walk = (list) => (list || []).forEach((s) => {
    out.push({ name: s.name, kind: s.kind, range: s.range || s.location.range, at: s.selectionRange || s.location.range });
    walk(s.children);
  });
  walk(await vscode.commands.executeCommand('vscode.executeDocumentSymbolProvider', e.document.uri));
  return out;
}

const VIEWS = {
  terminal: ['workbench.action.terminal.focus', 'Terminal'], explorer: ['workbench.view.explorer', 'Explorer'],
  search: ['workbench.view.search', 'Search'], problems: ['workbench.actions.view.problems', 'Problems'],
  git: ['workbench.view.scm', 'Source control'], sidebar: ['workbench.action.toggleSidebarVisibility', 'Side bar'],
  panel: ['workbench.action.togglePanel', 'Panel'], editor: ['workbench.action.focusActiveEditorGroup', 'Editor'],
  split: ['workbench.action.splitEditor', 'Split the editor'], back: ['workbench.action.navigateBack', 'Back'],
  forward: ['workbench.action.navigateForward', 'Forward'],
};

const DO = {
  async line({ n, to }) {
    const e = editor();
    const { document: d } = e;
    if (n > d.lineCount || (to && to > d.lineCount)) return no(`${name(e)} has only ${d.lineCount} lines.`);
    if (to) return select(e, new vscode.Range(Math.min(n, to) - 1, 0, Math.max(n, to) - 1, d.lineAt(Math.max(n, to) - 1).text.length), `Selected lines ${n} to ${to}`);
    const at = new vscode.Position(n - 1, d.lineAt(n - 1).firstNonWhitespaceCharacterIndex);
    return select(e, new vscode.Range(at, at), `Line ${n}`);
  },

  async find({ words, n, side, step }) {
    const e = editor();
    const { document: d } = e;
    const found = pick(e, words, n);
    let i = (n || 1) - 1;
    if (!n) { // you did not say which: the next one from the cursor, round the end
      const [from, to] = [d.offsetAt(e.selection.start), d.offsetAt(e.selection.end)];
      i = step < 0 ? found.map((p) => p[1]).filter((x) => x <= from).length - 1 : found.findIndex((p) => p[0] >= to);
      if (i < 0) i = step < 0 ? found.length - 1 : 0;
    }
    if (side) {
      const r = side === 'after' ? [found[i][1], d.getText().length] : [0, found[i][0]];
      return r[0] === r[1] ? no(`There is nothing ${side} it.`) : select(e, range(d, r), `Selected everything ${side} \u201c${words}\u201d`);
    }
    const r = range(d, found[i]);
    return select(e, r, `${d.getText(r)}: ${i + 1} of ${found.length}, line ${r.start.line + 1}`);
  },

  async unit({ how, what }) {
    let e = editor();
    const { document: d } = e;
    const at = d.offsetAt(how === 'next' ? e.selection.end : e.selection.start);
    if (what === 'all') return select(e, range(d, [0, d.getText().length]), 'Selected all');
    const step = { this: 0, previous: -1, next: 1 }[how];
    let r = null;
    if (what === 'line') {
      const l = e.selection.active.line + step;
      if (l >= 0 && l < d.lineCount) r = new vscode.Range(l, 0, l, d.lineAt(l).text.length);
    } else if (what === 'word') {
      const words = [...d.getText().matchAll(/[\p{L}\p{N}_]+/gu)].map((m) => [m.index, m.index + m[0].length]);
      const p = step < 0 ? words.filter((w) => w[1] <= at).pop() : words.find((w) => (step ? w[0] >= at && w[0] > 0 : w[0] <= at && at <= w[1]));
      r = p ? range(d, p) : null;
    } else if (what === 'function') {
      const all = (await symbols(e)).filter((s) => FUNCTIONS.has(s.kind)).sort((a, b) => a.range.start.compareTo(b.range.start));
      const pos = e.selection.active;
      const s = step > 0 ? all.find((x) => x.range.start.isAfter(pos)) : step < 0
        ? all.filter((x) => x.range.start.isBefore(e.selection.start)).pop() : all.filter((x) => x.range.contains(pos)).pop();
      r = s ? s.range : null;
      if (s) return select(e, r, `Selected ${s.name}`);
    } else {
      const p = T.span(d.getText(), at, how, what);
      r = p ? range(d, p) : null;
    }
    e = editor();
    return r ? select(e, r, `Selected ${how} ${what}`) : no(`I can't see a ${how === 'this' ? '' : `${how} `}${what} here.`);
  },

  /** words, or the selection -> other words. every: all of them. */
  async replace({ words, n, every, by }) {
    const e = editor();
    const { document: d } = e;
    if (!words) {
      if (e.selection.isEmpty) return no('Nothing is selected.');
      const p = [d.offsetAt(e.selection.start), d.offsetAt(e.selection.end)];
      return change(e, [[p, by && T.like(by, d.getText(e.selection))]], by ? `Replaced the selection with \u201c${by}\u201d` : 'Deleted the selection');
    }
    const text = d.getText();
    const found = every ? pick(e, words, 0, true) : [one(e, words, n)];
    const parts = found.map((p) => [p, by && T.like(by, text.slice(...p))]);
    const what = every ? `${count(found.length, 'place')}: \u201c${words}\u201d` : `\u201c${text.slice(...found[0])}\u201d`;
    return change(e, parts, by ? `Replaced ${what} with \u201c${parts[0][1]}\u201d` : `Deleted ${what}`);
  },

  async style({ how }) {
    let e = editor();
    if (e.selection.isEmpty) {
      const r = e.document.getWordRangeAtPosition(e.selection.active);
      if (!r) return no('Put the cursor on a word, or select some text.');
      e.selection = new vscode.Selection(r.start, r.end);
      e = editor();
    }
    const d = e.document;
    const p = [d.offsetAt(e.selection.start), d.offsetAt(e.selection.end)];
    const s = T.STYLES[how](d.getText(e.selection));
    return change(e, [[p, s]], s.length < 60 ? s : 'Changed the selection');
  },

  async undo() {
    const e = editor();
    const { document: d } = e;
    if (!last || last.uri !== d.uri.toString()) return no(`I haven't changed anything in ${name(e)}.`);
    if (last.version !== d.version) return no('The file changed after my edit, so I left it alone. Ctrl+Z steps back one by one.');
    const { before } = last;
    last = null;
    await vscode.window.showTextDocument(d, { viewColumn: e.viewColumn });
    await vscode.commands.executeCommand('undo');
    return await until(() => d.getText() === before) ? done('Undone') : { state: 'unconfirmed', text: 'I pressed undo, but the file is not what it was before. Check it.' };
  },

  async problem({ step }) {
    const e = editor();
    const all = vscode.languages.getDiagnostics(e.document.uri).filter((x) => x.severity <= vscode.DiagnosticSeverity.Warning)
      .sort((a, b) => a.range.start.compareTo(b.range.start));
    if (!all.length) return done(`No errors or warnings in ${name(e)}`);
    const at = e.selection.active;
    let i = step < 0 ? all.filter((x) => x.range.start.isBefore(e.selection.start)).length - 1
      : step > 0 ? all.findIndex((x) => x.range.start.isAfter(at)) : all.findIndex((x) => x.range.start.line === at.line);
    if (i < 0) i = step < 0 ? all.length - 1 : 0;
    const p = all[i];
    const kind = p.severity === vscode.DiagnosticSeverity.Error ? 'Error' : 'Warning';
    const out = await select(e, p.range, `${kind} ${i + 1} of ${all.length}, line ${p.range.start.line + 1}: ${p.message.split('\n')[0].slice(0, 200)}`);
    return out;
  },

  async open({ words, path }, live = () => true) {
    const uris = path ? [] : await vscode.workspace.findFiles('**/*', '**/{node_modules,.git,__pycache__,.venv,venv,dist,build}/**', 20000);
    const short = new Map(uris.map((u) => [vscode.workspace.asRelativePath(u), u]));
    const hits = path ? [path] : T.files([...short.keys()], words);
    if (!hits.length) return no(`No file here is called \u201c${words}\u201d.`);
    if (hits.length > 1 && T.plain(hits[0].split('/').pop()) === T.plain(hits[1].split('/').pop())) {
      return { state: 'choose', text: 'Which one?', items: hits.slice(0, 9) };
    }
    const found = path ? await vscode.workspace.findFiles(new vscode.RelativePattern(vscode.workspace.workspaceFolders[0], path), null, 1) : [short.get(hits[0])];
    if (!found.length) return no('That file is gone.');
    if (!live()) return no('Stopped');
    await vscode.window.showTextDocument(found[0], { preview: false });
    return editor().document.uri.toString() === found[0].toString() ? done(hits[0]) : { state: 'unconfirmed', text: 'The file did not open.' };
  },

  async symbol({ words }) {
    const e = editor();
    const want = T.plain(words);
    const all = await symbols(e);
    const hit = all.find((s) => T.plain(s.name) === want) || all.find((s) => T.plain(s.name).startsWith(want)) || all.find((s) => T.plain(s.name).includes(want));
    if (!hit) return no(`I can't find \u201c${words}\u201d among the functions and classes in ${name(e)}.`);
    return select(e, new vscode.Range(hit.at.start, hit.at.start), `${hit.name}, line ${hit.at.start.line + 1}`);
  },

  /** sure: what you were shown when you said yes. It must still be the same name in the same text. */
  async rename({ to, sure }, live = () => true) {
    const e = editor();
    const { document: d } = e;
    const at = d.getWordRangeAtPosition(e.selection.active);
    if (!at) return no('Put the cursor on the name first.');
    const old = d.getText(at);
    const as = T.identifier(to, old, d.languageId);
    const shown = { uri: d.uri.toString(), version: d.version, at: d.offsetAt(at.start), old };
    if (sure && Object.keys(shown).some((k) => shown[k] !== sure[k])) return no('The cursor or the file changed since I asked, so I renamed nothing.');
    if (as === old) return no('That is its name already.');
    let edit;
    try {
      edit = await vscode.commands.executeCommand('vscode.executeDocumentRenameProvider', d.uri, at.start, as);
    } catch (x) {
      return no(`VS Code can't rename that: ${String(x.message || x).slice(0, 120)}`);
    }
    const parts = edit ? edit.entries() : [];
    const places = parts.reduce((n, [, l]) => n + l.length, 0);
    if (!places) return no(`VS Code can't rename \u201c${old}\u201d here.`);
    if (parts.length > 1 && !sure) return { state: 'ask', text: `Rename ${old} to ${as} in ${count(places, 'place')} across ${parts.length} files?`, at: shown };
    if (!live()) return no('Stopped');
    if (d.version !== shown.version) return no('The file changed in the meantime, so I renamed nothing.');
    const before = d.getText();
    if (!await vscode.workspace.applyEdit(edit)) return no('VS Code refused the rename.');
    const ok = d.getText() !== before && d.getText().includes(as);
    if (ok && parts.length === 1) last = { uri: d.uri.toString(), version: d.version, before };
    return ok ? done(`Renamed ${old} to ${as} in ${count(places, 'place')}`) : { state: 'unconfirmed', text: 'The rename was sent, but I could not see it here.' };
  },

  async comment() {
    const e = editor();
    const { document: d } = e;
    const [before, version] = [d.getText(), d.version];
    await vscode.window.showTextDocument(d, { viewColumn: e.viewColumn, selection: e.selection });
    await vscode.commands.executeCommand('editor.action.commentLine');
    if (!await until(() => d.version !== version)) return no(`${name(e)} has no line comments.`);
    last = { uri: d.uri.toString(), version: d.version, before };
    return done('Switched the comment');
  },

  async save() {
    const { document: d } = editor();
    if (d.isUntitled) return no('This file has no name yet. Save it yourself the first time.');
    await d.save();
    return d.isDirty ? { state: 'unconfirmed', text: 'It is still not saved.' } : done(`Saved ${name(editor())}`);
  },

  async view({ which }) {
    await vscode.commands.executeCommand(VIEWS[which][0]);
    return done(VIEWS[which][1]);
  },
};

async function answer(line) {
  try {
    const { do: verb, expires = Infinity, ...args } = JSON.parse(line);
    if (verb === 'stop') return done(`${stops += 1}`);
    if (Date.now() > expires) return no('Too late'); // this window was busy; you have moved on
    if (!vscode.window.state.focused) return { state: 'elsewhere' };
    if (verb === 'here') return { state: 'here', seen };
    if (verb === 'typing') return await until(() => seen > args.after, 300) ? done(where) : no('In a terminal, or VS Code did not say.');
    if (!Object.hasOwn(DO, verb)) return no('This version of the VS Code extension does not know that.');
    const from = stops;
    return await DO[verb](args, () => stops === from && Date.now() <= expires);
  } catch (x) {
    return x && x.state ? x : no(`VS Code could not do that: ${String((x && x.message) || x).slice(0, 150)}`);
  }
}

function activate(context) {
  const server = net.createServer((socket) => {
    let got = '';
    socket.setEncoding('utf8');
    socket.on('error', () => {});
    socket.on('data', async (piece) => {
      got += piece;
      if (got.length > 20000) return socket.destroy();
      const end = got.indexOf('\n');
      if (end < 0) return undefined;
      const line = got.slice(0, end);
      got = '';
      const out = await answer(line);
      return socket.destroyed ? undefined : socket.end(`${JSON.stringify(out)}\n`);
    });
  });
  server.on('error', (x) => console.error('Jarvis Voice: no pipe', x));
  server.listen(`\\\\.\\pipe\\jarvis-vscode-${process.pid}`);
  context.subscriptions.push(vscode.commands.registerCommand('jarvisVoice.typing', (at) => { seen += 1; where = at; }), { dispose: () => server.close() });
}

module.exports = { activate, deactivate() {}, DO, answer };
