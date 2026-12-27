'use strict';
const test = require('node:test');
const assert = require('node:assert');
const T = require('../src/jarvis/control/vscode_extension/text');

const said = (text, words) => T.places(text, words).map(([a, b]) => text.slice(a, b));

test('words are found as written, else the way code writes them', () => {
  assert.deepEqual(said('The training\n loss. training_loss', 'training loss'), ['training\n loss']);
  assert.deepEqual(said('training_loss = trainingLoss - TRAINING-LOSS', 'training loss'), ['training_loss', 'trainingLoss', 'TRAINING-LOSS']);
  assert.deepEqual(said('glossary loss glossy', 'loss'), ['loss']);
  assert.deepEqual(said('glossary', 'loss'), ['loss']);
  assert.deepEqual(said('a.b(c)*', 'a.b(c)*'), ['a.b(c)*']);
  assert.deepEqual(said('anything', '  '), []);
});

test('new words take the style of the name they replace', () => {
  assert.equal(T.like('training accuracy', 'training_loss'), 'training_accuracy');
  assert.equal(T.like('training accuracy', 'trainingLoss'), 'trainingAccuracy');
  assert.equal(T.like('Training accuracy', 'TrainingLoss'), 'TrainingAccuracy');
  assert.equal(T.like('batch size', 'MAX_LEN'), 'BATCH_SIZE');
  assert.equal(T.like('batch size', 'loss'), 'batch size');
  assert.equal(T.like('batchSize', 'max_len'), 'batchSize');
  assert.equal(T.identifier('batch size', 'loss'), 'batch_size');
  assert.equal(T.identifier('batch size', 'Loss'), 'BatchSize');
  assert.equal(T.identifier('batch size', 'loss', 'typescript'), 'batchSize');
});

test('styles', () => {
  const s = 'trainingLoss per epoch';
  assert.equal(T.STYLES.snake(s), 'training_loss_per_epoch');
  assert.equal(T.STYLES.camel(s), 'trainingLossPerEpoch');
  assert.equal(T.STYLES.pascal(s), 'TrainingLossPerEpoch');
  assert.equal(T.STYLES.constant(s), 'TRAINING_LOSS_PER_EPOCH');
  assert.equal(T.STYLES.title("it's a test"), "It's A Test");
});

test('sentences and paragraphs around the cursor', () => {
  const t = 'One is 3.5 now. Two here!\nMore of two.\n\nLast one';
  const cut = (p) => p && t.slice(...p);
  assert.equal(cut(T.span(t, 3, 'this', 'sentence')), 'One is 3.5 now.');
  assert.equal(cut(T.span(t, 3, 'next', 'sentence')), 'Two here!');
  assert.equal(T.span(t, 3, 'previous', 'sentence'), null);
  assert.equal(cut(T.span(t, 20, 'this', 'paragraph')), 'One is 3.5 now. Two here!\nMore of two.');
  assert.equal(cut(T.span(t, 20, 'next', 'paragraph')), 'Last one');
});

test('a spoken file name', () => {
  const all = ['src/control.py', 'tests/test_control.py', 'src/control_live.py', 'README.md', 'src/a/index.js', 'src/b/index.js'];
  assert.equal(T.files(all, 'control dot py')[0], 'src/control.py');
  assert.equal(T.files(all, 'control')[0], 'src/control.py');
  assert.equal(T.files(all, 'test control')[0], 'tests/test_control.py');
  assert.equal(T.files(all, 'Read me')[0], 'README.md');
  assert.equal(T.files(all, 'control live')[0], 'src/control_live.py');
  assert.equal(T.files(all, 'b index')[0], 'src/b/index.js');
  assert.equal(T.files(all, 'index').length, 2);
  assert.deepEqual(T.files(all, 'zebra'), []);
});

test('an edit never touches a piece of a word', () => {
  assert.deepEqual(T.places('the category of cat', 'cat', true), [[16, 19]]);
  assert.deepEqual(T.places('glossary', 'loss', true), []);
  assert.equal(T.places('glossary', 'loss').length, 1);
  assert.deepEqual(T.places('caf\u00e9s', 'caf\u00e9', true), []);
});
