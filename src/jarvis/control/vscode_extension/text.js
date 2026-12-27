// Finding and changing words in a text. Pure: no VS Code, so `node --test` checks it.
'use strict';

const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Every place these words appear, as [start, end]. As written first; if there are none, the way code writes them:
 *  "training loss" also means training_loss, trainingLoss and training-loss. whole: never a piece of a word. */
const LETTER = /[\p{L}\p{N}_]/u;
function places(text, words, whole = false) {
  const parts = words.trim().split(/\s+/).filter(Boolean).map(esc);
  if (!parts.length) return [];
  for (const between of ['\\s+', '[\\s_.-]*']) {
    const found = [...text.matchAll(new RegExp(parts.join(between), 'gi'))].map((m) => [m.index, m.index + m[0].length]);
    // a whole word beats a piece of one ("loss" is not "glossary"), unless there is no whole one
    const complete = found.filter(([a, b]) => !LETTER.test(text[a - 1] || ' ') && !LETTER.test(text[b] || ' '));
    if (complete.length) return complete;
    if (found.length && !whole) return found;
  }
  return [];
}

const split = (s) => s.replace(/([a-z0-9])([A-Z])/g, '$1 $2').split(/[^\p{L}\p{N}]+/u).filter(Boolean);
const cap = (w) => w[0].toUpperCase() + w.slice(1).toLowerCase();
const STYLES = {
  upper: (s) => s.toUpperCase(),
  lower: (s) => s.toLowerCase(),
  title: (s) => s.replace(/\p{L}[\p{L}\p{N}']*/gu, cap),
  capital: (s) => s.replace(/\p{L}/u, (c) => c.toUpperCase()),
  snake: (s) => split(s).map((w) => w.toLowerCase()).join('_'),
  constant: (s) => split(s).map((w) => w.toUpperCase()).join('_'),
  kebab: (s) => split(s).map((w) => w.toLowerCase()).join('-'),
  camel: (s) => split(s).map((w, i) => (i ? cap(w) : w.toLowerCase())).join(''),
  pascal: (s) => split(s).map(cap).join(''),
};

/** New words written the way the old name was: "training accuracy" in place of training_loss is training_accuracy. */
function like(words, old) {
  if (!/\s/.test(words.trim()) && /[_A-Z.-]/.test(words.slice(1))) return words.trim();       // you spelled it out
  const style = /^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$/.test(old) ? 'constant' : /^\w+(_\w+)+$/.test(old) ? 'snake'
    : /^[a-z][a-z0-9]*([A-Z][a-z0-9]*)+$/.test(old) ? 'camel' : /^([A-Z][a-z0-9]+){2,}$/.test(old) ? 'pascal'
      : /^[a-z0-9]+(-[a-z0-9]+)+$/.test(old) ? 'kebab' : '';
  return style ? STYLES[style](words) : words;
}

const CAMEL = /^(javascript|typescript)(react)?$|^(java|csharp|go|kotlin|swift|dart|scala|vue|svelte)$/;
/** A name for code: like the old one, and never with a space in it. */
function identifier(words, old, language = '') {
  const s = like(words, old);
  if (!/\s/.test(s)) return s;
  return STYLES[/^[A-Z]/.test(old) ? 'pascal' : /[a-z][A-Z]/.test(old) || CAMEL.test(language) ? 'camel' : 'snake'](s);
}

/** [start, end] of this/previous/next sentence or paragraph around offset at. */
function span(text, at, how, what) {
  const rx = what === 'paragraph' ? /[^\r\n]+(?:\r?\n[^\r\n]+)*/g
    : /[^\s.!?][^.!?\n]*(?:[.!?]+(?=[\w%])[^.!?\n]*)*[.!?]*["')\u201d]*/g;
  const all = [...text.matchAll(rx)].filter((m) => m[0].trim()).map((m) => [m.index, m.index + m[0].length]);
  if (how === 'previous') return all.filter((s) => s[1] <= at).pop() || null;
  if (how === 'next') return all.find((s) => s[0] > at) || null;
  return all.find((s) => s[0] <= at && at <= s[1]) || null;
}

const plain = (s) => s.toLowerCase().replace(/\bdot\b/g, '').replace(/[^a-z0-9]/g, '');

/** The files you may mean by a spoken name, best first: "control dot py", "test control", "vs code live". */
function files(paths, name) {
  const want = plain(name);
  if (!want) return [];
  const base = (p) => p.split(/[\\/]/).pop();
  const stem = (p) => base(p).replace(/\.[^.]+$/, '');
  for (const test of [(p) => plain(base(p)) === want, (p) => plain(stem(p)) === want,
    (p) => plain(p).endsWith(want) || plain(p.replace(/\.[^./\\]+$/, '')).endsWith(want), (p) => plain(base(p)).startsWith(want), (p) => plain(base(p)).includes(want)]) {
    const hits = paths.filter(test);
    if (hits.length) return hits.sort((a, b) => a.length - b.length);
  }
  return [];
}

module.exports = { places, STYLES, like, identifier, span, files, plain };
