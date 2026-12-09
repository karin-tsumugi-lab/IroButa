/**
 * Headless DOM test for Irobuta_Scenario_Inspector_v5.html (for environments with Node.js).
 * Run: node test_inspector_v5.cjs
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeElement(tag = 'div', id = '') {
  const attrs = {};
  const listeners = {};
  const classListSet = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    id,
    value: '',
    textContent: '',
    innerHTML: '',
    disabled: false,
    checked: false,
    files: [],
    dataset: {},
    style: {},
    children: [],
    selectionStart: 0,
    selectionEnd: 0,
    readOnly: false,
    src: '',
    className: '',
    classList: {
      add: c => classListSet.add(c),
      remove: c => classListSet.delete(c),
      contains: c => classListSet.has(c)
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    addEventListener(n, fn) { (listeners[n] = listeners[n] || []).push(fn); },
    dispatch(name, event = {}) {
      for (const fn of listeners[name] || []) fn({target: el, ...event});
    },
    append(...nodes) { this.children.push(...nodes); },
    remove() {},
    closest(selector) {
      if (selector === '[data-insert-inline]' && el.dataset.insertInline) return el;
      if (selector === '[data-wrap-scope]' && el.dataset.wrapScope) return el;
      return null;
    },
    matches() { return false; },
    querySelector() { return null; },
    getBoundingClientRect() { return {height: 64}; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    pause() {},
    play() { return Promise.resolve(); }
  };
  return el;
}

const html = fs.readFileSync(require('node:path').join(__dirname, 'Irobuta_Scenario_Inspector_v5.html'), 'utf8');
const match = html.match(/<script>([\s\S]*?)<\/script>/);
assert(match, 'Script block should exist');

const ids = [
  'appHeader','editorDock','folderBtn','jsonBtn','saveBtn','saveAsBtn','zipBtn',
  'settingsBtn','sampleBtn','mergeBtn','autoBtn','undoBtn','redoBtn','shortLimit',
  'longLimit','search','filter','forceMergeToggle','speakers','speakerDetail',
  'issues','issueCount','rows','totals','pagination','selection','prev','next',
  'status','filename','jsonPicker','settingsPicker','wavPicker','settingsDialog',
  'settingsSave','settingsCancel','settingsImport','settingsExport','sharedChoose',
  'sharedPlay','sharedRemove','audioDialog','audio','audioTitle','audioClose',
  'v5TagToolbar','inlineTagSelect','customInlineInput','insertInlineBtn',
  'g_title','g_reading','g_voiceMode','g_continuationMode','g_baseVoiceCaption',
  'g_style','g_seed','g_steps','g_pause','g_durationScale','g_format',
  'g_cfgGuidanceMode','g_low','g_high','g_shared_wav'
];
const elements = Object.fromEntries(ids.map(id => [id, makeElement('div', id)]));
elements.shortLimit.value = '6';
elements.longLimit.value = '120';

const context = {
  console, Math, Number, String, Array, Object, Set, Map, JSON, Error, RegExp, Intl,
  Blob: class Blob { constructor(p, o) { this.parts = p; this.type = o?.type; } },
  TextEncoder, DataView, Uint8Array, Promise, setTimeout,
  confirm: () => true,
  alert: msg => { context.__lastAlert = msg; },
  document: {
    documentElement: {style: {setProperty() {}}},
    body: makeElement('body'),
    getElementById: id => elements[id] || (elements[id] = makeElement('div', id)),
    createElement: tag => makeElement(tag),
    querySelector: sel => sel === '.controls' ? makeElement('div') : null
  },
  window: {addEventListener() {}}
};
vm.runInNewContext(match[1], context);

// 1. Legacy schema_version: 1 must be rejected
assert.throws(() => context.loadDoc({schema_version: 1, speakers: {}, segments: []}), /非対応/);

// 2. Load v5 demo scenario
elements.sampleBtn.dispatch('click');
assert.equal(context.state.doc.schema, 'IrobutaSchemaV5.0');
assert.equal(context.state.issues.filter(x => x.level === 'error').length, 0);

// 3. Inline tag insertion & scoped <whisper> wrapping with cursor tracking
const fakeTextarea = makeElement('textarea');
fakeTextarea.dataset = {field: 'tts_text', idx: '0'};
fakeTextarea.value = '柔らかな朝日が部屋に差し込んだ。';
fakeTextarea.selectionStart = 4;
fakeTextarea.selectionEnd = 10; // '朝日が部屋に'
elements.rows.dispatch('select', {target: fakeTextarea});
elements.v5TagToolbar.dispatch('click', {target: makeElement('button')}); // noop
context.wrapSelectionWithScope('whisper');
assert.equal(context.state.doc.segments[0].tts_text, '柔らかな<whisper>朝日が部屋に</whisper>差し込んだ。');
assert.equal(context.spokenCharCount(context.state.doc.segments[0].tts_text), 16);

console.log('test_inspector_v5.cjs passed');
