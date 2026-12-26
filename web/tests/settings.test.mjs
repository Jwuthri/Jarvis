import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { mock, test } from 'node:test';
import { isDeepStrictEqual } from 'node:util';

import {
  CONTROL_MODES, LOST_DURING_RESTART_TEXT, SettingsPanel, applyPreset, chipFor, confirmText, egressHeading, fieldId, matchingPreset,
  networkHeldBy, offlineHeldBy,
  modelOptionText, normalizeDraft, onProviderChange, problemKey, providerStatus, rolesLine, runningNote, serverStatusLines,
} from '../settings.js';

const PROTOCOL = JSON.parse(readFileSync(new URL('../../protocol/jarvis.v1.json', import.meta.url)));
const DEFS = PROTOCOL.$defs;

// ---- a protocol validator with the keywords the brain's validator supports ----

const KEYWORDS = new Set([
  '$ref', 'title', 'description', 'type', 'properties', 'required', 'enum', 'const', 'items', 'oneOf',
  'minimum', 'maximum', 'minLength', 'maxLength', 'examples',
]);

function hasType(value, type) {
  switch (type) {
    case 'object': return value !== null && typeof value === 'object' && !Array.isArray(value);
    case 'array': return Array.isArray(value);
    case 'string': return typeof value === 'string';
    case 'integer': return Number.isInteger(value);
    case 'number': return typeof value === 'number' && Number.isFinite(value);
    case 'boolean': return typeof value === 'boolean';
    case 'null': return value === null;
    default: throw new Error(`unknown schema type ${type}`);
  }
}

/** Check value against a protocol schema; throws an Error naming the path of the first problem. */
function validate(schema, value, path = '$') {
  const fail = (reason) => {
    throw new Error(`${path}: ${reason}`);
  };
  for (const key of Object.keys(schema)) if (!KEYWORDS.has(key)) fail(`unsupported schema keyword ${key}`);
  if (schema.$ref !== undefined) validate(DEFS[schema.$ref.slice('#/$defs/'.length)], value, path);
  if (schema.oneOf !== undefined) {
    const matches = schema.oneOf.filter((branch) => {
      try {
        validate(branch, value, path);
        return true;
      } catch {
        return false;
      }
    }).length;
    if (matches !== 1) fail(`matches ${matches} branches of oneOf`);
  }
  if ('const' in schema && !isDeepStrictEqual(value, schema.const)) fail(`must be ${JSON.stringify(schema.const)}`);
  if (schema.enum !== undefined && !schema.enum.some((option) => isDeepStrictEqual(option, value))) fail(`${JSON.stringify(value)} is not in the enum`);
  if (schema.type !== undefined && ![schema.type].flat().some((type) => hasType(value, type))) fail(`expected ${schema.type}`);
  if (typeof value === 'string') {
    const length = [...value].length;
    if (schema.minLength !== undefined && length < schema.minLength) fail(`shorter than ${schema.minLength}`);
    if (schema.maxLength !== undefined && length > schema.maxLength) fail(`longer than ${schema.maxLength}`);
  }
  if (typeof value === 'number') {
    if (schema.minimum !== undefined && value < schema.minimum) fail(`below ${schema.minimum}`);
    if (schema.maximum !== undefined && value > schema.maximum) fail(`above ${schema.maximum}`);
  }
  if (Array.isArray(value) && schema.items !== undefined) value.forEach((item, i) => validate(schema.items, item, `${path}[${i}]`));
  if (hasType(value, 'object')) {
    for (const field of schema.required ?? []) if (!(field in value)) fail(`lacks ${field}`);
    for (const [field, item] of Object.entries(value)) if (schema.properties?.[field] !== undefined) validate(schema.properties[field], item, `${path}.${field}`);
  }
}

/** Check a whole message against the protocol, as the brain does on receipt. */
function checkMessage(direction, message) {
  const root = DEFS[direction === 'client' ? 'clientMessage' : 'brainMessage'];
  const branch = root.oneOf.find((ref) => DEFS[ref.$ref.slice('#/$defs/'.length)].properties.type.const === message.type);
  assert.ok(branch !== undefined, `"${message.type}" is not a ${direction} message`);
  validate(branch, message);
  return message;
}

// ---- a settings message as the brain sends it ----

const PROVIDERS = [
  { id: 'anthropic', label: 'Anthropic (Claude)', short: 'Claude' },
  { id: 'openai', label: 'OpenAI', short: 'OpenAI' },
  { id: 'gemini', label: 'Google (Gemini)', short: 'Google' },
  { id: 'xai', label: 'xAI (Grok)', short: 'xAI' },
  { id: 'openrouter', label: 'OpenRouter', short: 'OpenRouter' },
  { id: 'local', label: 'On this Mac (Ollama, LM Studio)', short: 'This Mac' },
];
const ROLES = [
  { id: 'voice', label: 'Voice', short: 'Voice' },
  { id: 'vision', label: 'Zoom (look closely)', short: 'Zoom' },
  { id: 'worker', label: 'Jobs (read and write files)', short: 'Jobs' },
  { id: 'control', label: 'Control (mouse and keyboard)', short: 'Control' },
  { id: 'summary', label: 'Memory summaries', short: 'Memory' },
  { id: 'talk', label: 'Talk (answers when the voice is on this Mac)', short: 'Talk' },
  { id: 'decision', label: 'Decision model (quick checks while Jarvis acts in apps)', short: 'Decisions' },
];
const PACKAGES = { anthropic: 'anthropic==2.3.0', openai: 'openai==3.42.1', gemini: 'google-genai==3.9.0', xai: 'openai==3.42.1', openrouter: 'openai==3.42.1' };
const CREDENTIALS = {
  anthropic: 'ANTHROPIC_API_KEY', openai: 'OPENAI_API_KEY', gemini: 'GEMINI_API_KEY or GOOGLE_API_KEY', xai: 'XAI_API_KEY', openrouter: 'OPENROUTER_API_KEY',
  local: 'no key needed',
};
const XAI_CONTROL_REASON = 'xAI has no computer-use tool, and its documentation does not say a screenshot can be returned to a tool call, so control jobs cannot use xAI in this version.';
const TALK_REASON = 'In this version the talk model runs on this Mac or on OpenAI only.';
const UNAVAILABLE = new Map([
  ['control/xai', XAI_CONTROL_REASON], ['talk/anthropic', TALK_REASON], ['talk/gemini', TALK_REASON], ['talk/xai', TALK_REASON], ['talk/openrouter', TALK_REASON],
]);
const CHOICE_NOTES = {
  'control/local': 'Not tested. Small local models often miss clicks: start with Dry run, and use a vision model with tool calling, such as qwen3-vl:8b.',
  'talk/local': 'Not tested. A small model mishears and starts jobs you did not ask for more often: keep job approval on Ask every time.',
  'worker/local': 'Not tested. Small models follow text inside files more easily; the sandbox, the folders and the Allow click still apply.',
};
const ENGINES = ['whisper-server', 'mlx-whisper', 'parakeet-mlx', 'apple-speech'];
const CURATED = {
  voice: { openai: ['gpt-realtime-2.1', 'gpt-realtime-2.1-mini'], gemini: ['gemini-live-1', 'gemini-4-live', 'gemini-3.8-live'], xai: ['grok-voice-3.0'], local: ENGINES },
  vision: {
    anthropic: ['claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'], openai: ['gpt-6.1-terra', 'gpt-6-luna', 'gpt-6.2-sol'],
    gemini: ['gemini-4-hydrogen', 'gemini-helium', 'gemini-4-neon'], xai: ['grok-4.7'],
    openrouter: ['anthropic/claude-haiku-5.5', 'openai/gpt-6.1-terra', 'google/gemini-4-hydrogen'], local: ['qwen3-vl:4b-instruct', 'qwen3-vl:8b'],
  },
  worker: {
    anthropic: ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-fable-5-2', 'claude-haiku-5-5'], openai: ['gpt-6.2-sol', 'gpt-6.3-astra', 'gpt-6.1-terra'],
    gemini: ['gemini-4-neon', 'gemini-4-carbon', 'gemini-4-hydrogen'], xai: ['grok-4.7'],
    openrouter: ['anthropic/claude-sonnet-5.5', 'anthropic/claude-opus-5.5', 'openai/gpt-6.2-sol', 'google/gemini-4-neon'],
    local: ['qwen3:8b', 'qwen3:30b-a3b-instruct-2507', 'qwen3:4b-instruct-2507'],
  },
  control: {
    anthropic: ['claude-sonnet-5-5', 'claude-opus-5-5'], openai: ['gpt-6.1-terra', 'gpt-6.2-sol'], gemini: ['gemini-4-hydrogen', 'gemini-4-neon'],
    xai: [], openrouter: ['anthropic/claude-sonnet-5.5', 'openai/gpt-6.1-terra', 'google/gemini-4-hydrogen'], local: ['qwen3-vl:8b', 'qwen3-vl:4b-instruct'],
  },
  summary: {
    anthropic: ['claude-haiku-5-5', 'claude-sonnet-5-5'], openai: ['gpt-6-luna', 'gpt-6.1-terra'], gemini: ['gemini-helium', 'gemini-4-hydrogen'],
    xai: ['grok-4.7'], openrouter: ['anthropic/claude-haiku-5.5', 'openai/gpt-6-luna', 'google/gemini-helium'], local: ['qwen3:4b-instruct-2507', 'qwen3:8b'],
  },
  decision: { openai: ['gpt-6-luna'], gemini: ['gemini-decision-2'], openrouter: ['typesafe/jev-1.14'], local: ['selfjev-4b-vision'] },
  talk: { anthropic: [], openai: ['gpt-6-luna', 'gpt-6.1-terra'], gemini: [], xai: [], openrouter: [], local: ['qwen3:4b-instruct-2507'] },
};
const LABELS = { 'claude-haiku-5-5': 'Haiku 5.5', 'claude-sonnet-5-5': 'Sonnet 5.5', 'claude-opus-5-5': 'Opus 5.5', 'claude-fable-5-2': 'Fable 5.2' };
const HINTS = {
  'gpt-6.3-astra': 'flagship', 'gpt-6.2-sol': 'agents at scale', 'gpt-6.1-terra': 'visual reasoning, computer use', 'gpt-6-luna': 'most efficient',
  'gemini-4-carbon': 'strongest reasoning', 'gemini-4-neon': 'frontier, fast', 'gemini-4-hydrogen': 'everyday agentic work', 'gemini-helium': 'high volume',
};
const TESTED = new Map([['voice/openai/gpt-realtime-2.1', null], ['vision/anthropic/claude-haiku-5-5', null], ['worker/anthropic/claude-sonnet-5-5', 'read jobs only']]);
const UNPRICED = new Set(['gemini-4-live']);
const VOICES = {
  openai: ['marin', 'cedar', 'alloy', 'ash', 'ballad', 'coral', 'echo', 'sage', 'shimmer', 'verse'], gemini: ['Zephyr', 'Kore'], xai: ['eve', 'ara', 'rex'],
  local: ['default', 'Samantha', 'Daniel'],
};
const role = (provider, model) => ({ provider, model });
const PRESETS = [
  {
    id: 'recommended', label: 'Recommended',
    note: 'Claude has no live voice in Jarvis, so the voice is OpenAI; Claude does the rest. This mix needs two keys. Tested on real models: voice, zoom and read jobs. Pick All OpenAI for one key (not tested yet).',
    roles: {
      decision: role('openai', 'gpt-6-luna'),
      voice: { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'marin' }, vision: role('anthropic', 'claude-haiku-5-5'),
      worker: role('anthropic', 'claude-sonnet-5-5'), control: role('anthropic', 'claude-sonnet-5-5'), summary: role('anthropic', 'claude-haiku-5-5'),
    },
    limits: { offline: false },
  },
  {
    id: 'all_openai', label: 'All OpenAI', note: 'Everything on OpenAI: one key. Not tested yet.',
    roles: {
      decision: role('openai', 'gpt-6-luna'),
      voice: { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'marin' }, vision: role('openai', 'gpt-6.1-terra'),
      worker: role('openai', 'gpt-6.2-sol'), control: role('openai', 'gpt-6.1-terra'), summary: role('openai', 'gpt-6-luna'),
    },
    limits: { offline: false },
  },
  {
    id: 'all_google', label: 'All Google', note: 'Everything on Google Gemini: one key. Not tested yet.',
    roles: {
      decision: role('gemini', 'gemini-decision-2'),
      voice: { provider: 'gemini', model: 'gemini-live-1', voice: 'Zephyr' }, vision: role('gemini', 'gemini-4-hydrogen'),
      worker: role('gemini', 'gemini-4-neon'), control: role('gemini', 'gemini-4-hydrogen'), summary: role('gemini', 'gemini-helium'),
    },
    limits: { offline: false },
  },
  {
    id: 'all_xai', label: 'All xAI',
    note: 'Everything but control on xAI. Not tested yet. Control stays as it is: xAI cannot run control jobs in this version.',
    roles: {
      voice: { provider: 'xai', model: 'grok-voice-3.0', voice: 'eve' }, vision: role('xai', 'grok-4.7'), worker: role('xai', 'grok-4.7'), summary: role('xai', 'grok-4.7'),
    },
    limits: { offline: false },
  },
  {
    id: 'openrouter', label: 'OpenRouter',
    note: 'The voice stays on OpenAI (OpenRouter has no live voice in Jarvis); one OpenRouter key for everything but the voice. OpenRouter passes your data on to the company that runs each model. Not tested yet.',
    roles: {
      decision: role('openrouter', 'typesafe/jev-1.14'),
      voice: { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'marin' }, vision: role('openrouter', 'anthropic/claude-haiku-5.5'),
      worker: role('openrouter', 'anthropic/claude-sonnet-5.5'), control: role('openrouter', 'anthropic/claude-sonnet-5.5'),
      summary: role('openrouter', 'anthropic/claude-haiku-5.5'),
    },
    limits: { offline: false },
  },
  {
    id: 'on_this_mac', label: 'On this Mac (offline)',
    note: "Every model runs on this Mac through Ollama or LM Studio, speech through a whisper server or the Mac app's Apple speech, and Jarvis "
      + 'refuses other connections. The models take about 11 GB of disk; 16 GB of memory or more is likely needed (not measured). Not tested yet.',
    roles: {
      decision: role('local', 'selfjev-4b-vision'),
      voice: { provider: 'local', model: 'whisper-server', voice: 'default' }, talk: role('local', 'qwen3:4b-instruct-2507'),
      vision: role('local', 'qwen3-vl:4b-instruct'), worker: role('local', 'qwen3:8b'), control: role('local', 'qwen3-vl:4b-instruct'),
      summary: role('local', 'qwen3:4b-instruct-2507'),
    },
    limits: { offline: true },
  },
];
const CONTROL_APPS = [{ id: 'com.apple.Terminal', name: 'Terminal' }, { id: 'com.apple.systempreferences', name: 'System Settings' }];
const LOCAL_VALUES = {
  server_url: 'http://127.0.0.1:11434/v1', stt_url: 'http://127.0.0.1:8178/v1/audio/transcriptions', stt_model: '', speech_helper: '', speech_rate: 0,
};
const RECOMMENDED = {
  roles: { ...structuredClone(PRESETS[0].roles), talk: role('local', 'qwen3:4b-instruct-2507') },
  language: 'en-US',
  access: { read_roots: ['/Users/you'], write_roots: [], worker_network: false, control: false, control_mode: 'dry-run', control_allow_apps: [] },
  limits: { cap_hour_usd: 3, cap_day_usd: 10, standby_after_s: 90, wake_on_voice: true, memory: true, offline: false },
  local: LOCAL_VALUES,
};
const LOCAL_VOICE = { provider: 'local', model: 'whisper-server', voice: 'default' };
const SERVER = {
  url: 'http://127.0.0.1:11434/v1', reachable: true, kind: 'ollama', version: '0.13.5', models: ['qwen3:4b-instruct-2507', 'qwen3-vl:4b-instruct'],
  refused: [], reason: null,
};
const SPEECH = [
  { engine: 'whisper-server', ready: true },
  { engine: 'mlx-whisper', ready: false, reason: 'the mlx-whisper package is not installed: pip install mlx-whisper==0.4.3' },
  { engine: 'parakeet-mlx', ready: false, reason: 'the parakeet-mlx package is not installed: pip install parakeet-mlx==0.8.2' },
  { engine: 'apple-speech', ready: false, reason: 'no Apple speech helper is set: start Jarvis from the Mac app, or give --speech-helper PATH' },
];
const CLOUD_EGRESS = {
  offline: false, nothing_leaves: false, lines: [
    'What you say, what Jarvis remembers about you, the answers of zoom and jobs, and the window or camera images you share go to OpenAI.',
    'Images you ask Jarvis to look at closely go to Anthropic.', 'Files Jarvis reads in jobs go to Anthropic.', 'Conversation summaries go to Anthropic.',
  ],
};
const OFFLINE_EGRESS = {
  offline: true, nothing_leaves: true, lines: [
    'Jarvis connects only to programs on this Mac: 127.0.0.1:11434 (Ollama), 127.0.0.1:8178 (speech to text).',
    'Jarvis cannot see whether those programs send anything on.',
    'Jarvis cannot tell whether the program at 127.0.0.1:8178 runs its model on this Mac.',
    "Jarvis refuses the Ollama cloud models it can see, but does not check Ollama's own cloud setting: set OLLAMA_NO_CLOUD=1.",
  ],
};

function catalog({ missingPackages = [], missingKeys = [], server = SERVER } = {}) {
  const choices = [];
  const models = [];
  for (const { id: roleId } of ROLES) {
    for (const [provider, ids] of Object.entries(CURATED[roleId])) {
      const reason = UNAVAILABLE.get(`${roleId}/${provider}`);
      const fixedModels = roleId === 'voice' && ['gemini', 'local'].includes(provider);
      const choice = {
        role: roleId, provider, available: reason === undefined, other_model: !fixedModels && reason === undefined,
        package_installed: !missingPackages.includes(provider), credential_found: provider === 'local' || !missingKeys.includes(provider),
        credential_hint: CREDENTIALS[provider],
      };
      if (reason !== undefined) choice.reason = reason;
      const note = CHOICE_NOTES[`${roleId}/${provider}`];
      if (note !== undefined) choice.note = note;
      if ((roleId === 'voice' && provider === 'xai') || provider === 'local') choice.package_installed = true;
      else choice.package = PACKAGES[provider];
      choices.push(choice);
      ids.forEach((id, index) => {
        const model = {
          role: roleId, provider, id, label: LABELS[id] ?? id, default: index === 0, tested: TESTED.has(`${roleId}/${provider}/${id}`),
          priced: provider === 'openrouter' || !UNPRICED.has(id),
        };
        if (HINTS[id] !== undefined) model.hint = HINTS[id];
        else if (provider === 'local' && roleId !== 'voice') model.hint = server.models.includes(id) ? 'on your server' : 'suggested, not tested';
        const note = TESTED.get(`${roleId}/${provider}/${id}`);
        if (note) model.tested_note = note;
        models.push(model);
      });
    }
  }
  const voices = Object.entries(VOICES).flatMap(([provider, ids]) => ids.map((id, index) => ({ provider, id, default: index === 0 })));
  return {
    roles: ROLES, providers: PROVIDERS, choices, models, voices, presets: PRESETS, control_apps: CONTROL_APPS, local: { server, speech: SPEECH },
  };
}

/** What runs for each role with these values, every role ready. */
function runningFor(values) {
  return ROLES.map(({ id }) => {
    if (id === 'control' && !values.access.control) return { role: id, state: 'off', reason: 'control jobs are not allowed' };
    if (id === 'summary' && !values.limits.memory) return { role: id, state: 'off', reason: 'memory is off' };
    if (id === 'talk' && values.roles.voice.provider !== 'local') return { role: id, state: 'off', reason: 'used only when the voice is On this Mac' };
    return { role: id, state: 'ready', provider: values.roles[id].provider, model: values.roles[id].model };
  });
}

function makeSettings({ values = RECOMMENDED, revision = 2, locked = [], missing = [], running, lastApply, egress = CLOUD_EGRESS, ...readiness } = {}) {
  const message = {
    type: 'settings', revision, file: '~/.jarvis/settings.json', values: structuredClone(values), locked, catalog: catalog(readiness),
    running: running ?? runningFor(values), missing, egress,
  };
  if (lastApply !== undefined) message.last_apply = lastApply;
  return checkMessage('brain', message);
}

const withRoles = (roles, values = RECOMMENDED) => ({ ...structuredClone(values), roles: { ...structuredClone(values.roles), ...roles } });
const withAccess = (access, values = RECOMMENDED) => ({ ...structuredClone(values), access: { ...values.access, ...access } });

// ---- a fake DOM ----

class FakeNode {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.id = '';
    this.className = '';
    this.dataset = {};
    this.childNodes = [];
    this.parent = null;
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.checked = false;
    this.open = false;
    this.attributes = new Map();
    this.listeners = new Map();
  }

  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof FakeNode) node.parent = this;
      this.childNodes.push(node);
    }
  }

  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }

  get children() {
    return this.childNodes.filter((node) => node instanceof FakeNode);
  }

  get textContent() {
    return this.childNodes.map((node) => (typeof node === 'string' ? node : node.textContent)).join('');
  }

  set textContent(value) {
    this.childNodes = value === '' ? [] : [String(value)];
  }

  set innerHTML(value) {
    throw new Error('the page must set text with textContent, never innerHTML');
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  addEventListener(type, listener) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  dispatch(type, event = {}) {
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  focus() {
    globalThis.document.activeElement = this;
  }

  click() {
    if (!this.disabled) this.dispatch('click', { isTrusted: true, detail: 1 });
  }

  /** Every node of this tree, depth first. */
  *walk() {
    yield this;
    for (const child of this.children) yield* child.walk();
  }
}
globalThis.document = { activeElement: null, createElement: (tag) => new FakeNode(tag) };

const UI_TAGS = {
  settingsButton: 'button', settingsPanel: 'section', settingsTitle: 'h2', settingsFile: 'span', settingsPresets: 'div', settingsPresetNote: 'p',
  settingsKeys: 'div', settingsRoles: 'fieldset', settingsMore: 'details', settingsAccess: 'fieldset', settingsLimits: 'fieldset',
  settingsProblems: 'p', settingsApplyNote: 'p', settingsCancel: 'button', settingsApply: 'button', settingsStatus: 'p',
};

function makePanel({ connected = true, live = false } = {}) {
  const ui = Object.fromEntries(Object.entries(UI_TAGS).map(([key, tag]) => [key, new FakeNode(tag)]));
  const state = { connected, live, sent: [], restarting: 0, notes: [] };
  const panel = new SettingsPanel(ui, {
    isConnected: () => state.connected,
    isLive: () => state.live,
    send: (message) => {
      if (!state.connected) return false;
      state.sent.push(structuredClone(message));
      return true;
    },
    onRestarting: () => {
      state.restarting += 1;
    },
    notify: (text) => state.notes.push(text),
  });
  globalThis.document.activeElement = null;
  return { panel, ui, state };
}

/** A panel that got a settings message, opened. */
function openPanel(settings = makeSettings(), options = {}) {
  const view = makePanel(options);
  view.panel.onSettings(settings);
  if (!view.panel.open) view.panel.toggle();
  return view;
}

function nodes(ui) {
  return Object.values(ui).flatMap((node) => [...node.walk()]);
}

function byId(ui, id) {
  return nodes(ui).find((node) => node.id === id) ?? null;
}

function texts(ui, className) {
  return nodes(ui).filter((node) => node.className.split(' ').includes(className)).map((node) => node.textContent);
}

function change(node, value) {
  if (node.type === 'checkbox' || node.type === 'radio') node.checked = value;
  else node.value = value;
  node.dispatch('change');
}

function type(node, value) {
  node.value = value;
  node.dispatch('input');
}

function withWindowConfirm(answer, fn) {
  const asked = [];
  globalThis.window = { confirm: (question) => { asked.push(question); return answer; } };
  try {
    fn();
  } finally {
    delete globalThis.window;
  }
  return asked;
}

const KEY_NOT_FOUND = (label, hint) => `${label}: key not found (set ${hint} where Jarvis is started: in the terminal, or in the Keys section of the desktop app; then restart Jarvis)`;

// ---- pure helpers ----

test('the test catalogue and the protocol examples are valid settings messages', () => {
  makeSettings({ missingKeys: ['openai'], missingPackages: ['gemini'] });
  for (const example of DEFS.settings.examples) checkMessage('brain', example);
  assert.throws(() => checkMessage('client', { type: 'settings.apply', base_revision: 1, values: RECOMMENDED, confirmed: 'yes' }), /confirmed/);
});

test('fieldId turns a field path into an element id, list entries included', () => {
  assert.equal(fieldId('access.write_roots[2]'), 'set-access-write_roots-2');
  assert.equal(fieldId('access.control_allow_apps[10]'), 'set-access-control_allow_apps-10');
  assert.equal(fieldId('roles.vision.model'), 'set-roles-vision-model');
  assert.equal(fieldId('access.control_mode'), 'set-access-control_mode');
  assert.equal(fieldId('language'), 'set-language');
});

test('the roles line names what each role runs, in catalogue order', () => {
  assert.equal(
    rolesLine(makeSettings()),
    'Voice: OpenAI gpt-realtime-2.1 | Zoom: Claude Haiku 5.5 | Jobs: Claude Sonnet 5.5 | Control: off | Memory: Claude Haiku 5.5 | Decisions: OpenAI gpt-6-luna',
  );
  const fake = makeSettings();
  fake.running[0] = { role: 'voice', state: 'ready', provider: 'fake', model: 'parrot' };
  assert.match(rolesLine(fake), /^Voice: fake parrot \| Zoom:/);
  assert.match(rolesLine(makeSettings({ values: withAccess({ control: true }) })), /\| Control: Claude Sonnet 5\.5 \(dry run\) \|/);
  assert.match(rolesLine(makeSettings({ values: withAccess({ control: true, control_mode: 'drive' }) })), /\| Control: Claude Sonnet 5\.5 \| Memory/);
  assert.match(rolesLine(makeSettings({ values: withAccess({ control: true, control_mode: 'background' }) })), /\| Control: Claude Sonnet 5\.5 \(background\) \|/);
  const openrouter = makeSettings({ values: withRoles({ worker: role('openrouter', 'anthropic/claude-sonnet-5.5') }) });
  assert.match(rolesLine(openrouter), /\| Jobs: OpenRouter anthropic\/claude-sonnet-5\.5 \|/);
});

test('the roles line appends each problem once: keys, packages, an unavailable voice, missing folders', () => {
  const values = withRoles({ summary: role('gemini', 'gemini-helium'), voice: { provider: 'xai', model: 'grok-voice-3.0', voice: 'eve' } });
  const running = runningFor(values);
  running[0] = { role: 'voice', state: 'unavailable', provider: 'xai', model: 'grok-voice-3.0', reason: 'XAI_API_KEY is not set' };
  running[4] = { role: 'summary', state: 'unavailable', provider: 'gemini', model: 'gemini-helium', reason: 'the google-genai package is not installed' };
  const settings = makeSettings({
    values: withAccess({ write_roots: ['/Users/you/a', '/Users/you/b'] }, values), running, missingPackages: ['gemini'], missingKeys: ['xai', 'anthropic'],
    missing: ['access.write_roots[0]', 'access.write_roots[1]'],
  });
  assert.equal(
    rolesLine(settings),
    'Voice: unavailable | Zoom: Claude Haiku 5.5 | Jobs: Claude Sonnet 5.5 | Control: off | Memory: unavailable | Decisions: OpenAI gpt-6-luna'
      + ' · key not found: Anthropic (Claude) · key not found: xAI (Grok) · package missing: Google (Gemini) · Voice unavailable · 2 folders missing',
  );
  const one = makeSettings({ values: withAccess({ write_roots: ['/Users/you/a'] }), missing: ['access.write_roots[0]'] });
  assert.match(rolesLine(one), / · 1 folder missing$/);
  // A provider with neither its package nor its key is named once, for the package.
  const both = makeSettings({ missingPackages: ['anthropic'], missingKeys: ['anthropic'] });
  assert.match(rolesLine(both), / · package missing: Anthropic \(Claude\)$/);
});

test('a running role with a reason gets a note under its row: why it is unavailable, or what it runs without', () => {
  const running = runningFor(withRoles({}));
  running[1] = { role: 'vision', state: 'unavailable', provider: 'anthropic', model: 'claude-haiku-5-5', reason: 'the anthropic package is not installed' };
  running[2] = { role: 'worker', state: 'ready', provider: 'anthropic', model: 'claude-sonnet-5-5', reason: 'write access is off: the sandbox self-test failed' };
  const settings = makeSettings({ running });
  const roles = Object.fromEntries(settings.catalog.roles.map((entry) => [entry.id, entry]));
  assert.equal(runningNote(settings, roles.vision), 'Zoom (look closely): unavailable: the anthropic package is not installed');
  assert.equal(runningNote(settings, roles.worker), 'Note: write access is off: the sandbox self-test failed');
  assert.equal(runningNote(settings, roles.voice), null);
  assert.equal(runningNote(settings, roles.control), null);  // off: control jobs are not allowed
  const { ui } = openPanel(settings);
  assert.deepEqual(texts(ui, 'running-note'), [
    'Zoom (look closely): unavailable: the anthropic package is not installed', 'Note: write access is off: the sandbox self-test failed',
  ]);
});

test('a role row has one chip: unavailable first, then not tested, then tested', () => {
  const settings = makeSettings();
  const draft = (roles) => withRoles(roles);
  assert.deepEqual(chipFor(settings, draft({ control: role('xai', 'grok-4.7') }), 'control'), { text: `not available: ${XAI_CONTROL_REASON}`, level: 'warn' });
  assert.deepEqual(chipFor(settings, draft({ vision: role('openai', 'gpt-6.1-terra') }), 'vision'), { text: 'not tested yet', level: 'muted' });
  assert.deepEqual(chipFor(settings, draft({ vision: role('anthropic', 'claude-next-1') }), 'vision'), { text: 'not tested yet', level: 'muted' });
  assert.deepEqual(chipFor(settings, RECOMMENDED, 'vision'), { text: 'tested', level: 'ok' });
  assert.deepEqual(chipFor(settings, RECOMMENDED, 'worker'), { text: 'tested: read jobs only', level: 'ok' });
  assert.deepEqual(chipFor(settings, RECOMMENDED, 'control'), { text: 'not tested yet', level: 'muted' });

  const { ui } = openPanel(makeSettings({ missingKeys: ['anthropic'], missingPackages: ['openai'] }));
  const rows = nodes(ui).filter((node) => node.className === 'settings-role');
  assert.equal(rows.length, 6);
  for (const row of rows) assert.equal([...row.walk()].filter((node) => node.className === 'chip').length, 1);
  assert.deepEqual(texts(ui, 'chip'), ['tested', 'tested', 'tested: read jobs only', 'not tested yet', 'not tested yet', 'not tested yet']);
});

test('the keys block has one line per provider the draft uses, with the worst state of its choices', () => {
  const allOpenai = applyPreset(RECOMMENDED, PRESETS[1], []).values;
  assert.deepEqual(providerStatus(makeSettings({ missingKeys: ['openai'] }), allOpenai), [
    { provider: 'openai', label: 'OpenAI', text: KEY_NOT_FOUND('OpenAI', 'OPENAI_API_KEY'), level: 'warn' },
  ]);
  const openrouter = applyPreset(RECOMMENDED, PRESETS[4], []).values;
  assert.deepEqual(providerStatus(makeSettings({ missingKeys: ['openrouter'] }), openrouter), [
    { provider: 'openai', label: 'OpenAI', text: 'OpenAI: ready', level: 'ok' },
    { provider: 'openrouter', label: 'OpenRouter', text: KEY_NOT_FOUND('OpenRouter', 'OPENROUTER_API_KEY'), level: 'warn' },
  ]);

  // Control counts only when it is on, the summary only with memory on; a missing package comes before a missing key.
  const mixed = withRoles({ worker: role('gemini', 'gemini-4-neon'), control: role('openrouter', 'openai/gpt-6.1-terra'), summary: role('xai', 'grok-4.7') });
  const settings = makeSettings({ missingPackages: ['gemini'], missingKeys: ['gemini'] });
  const status = (values) => providerStatus(settings, values).map(({ provider, text }) => [provider, text]);
  assert.deepEqual(status(mixed), [
    ['anthropic', 'Anthropic (Claude): ready'],
    ['openai', 'OpenAI: ready'],
    ['gemini', 'Google (Gemini): package missing (pip install google-genai==3.9.0)'],
    ['xai', 'xAI (Grok): ready'],
  ]);
  const controlOnMemoryOff = { ...withAccess({ control: true }, mixed), limits: { ...mixed.limits, memory: false } };
  assert.deepEqual(status(controlOnMemoryOff).map(([provider]) => provider), ['anthropic', 'openai', 'gemini', 'openrouter']);

  // The xAI voice needs no package, the xAI chat roles do: the line reports the chat roles' missing package.
  const xai = applyPreset(RECOMMENDED, PRESETS[3], []).values;
  assert.deepEqual(providerStatus(makeSettings({ missingPackages: ['xai'] }), xai).map(({ text }) => text), [
    'OpenAI: ready', 'xAI (Grok): package missing (pip install openai==3.42.1)',
  ]);
  const voiceOnly = withRoles({ voice: xai.roles.voice });
  assert.deepEqual(providerStatus(makeSettings({ missingPackages: ['xai'] }), voiceOnly).map(({ text }) => text), [
    'Anthropic (Claude): ready', 'OpenAI: ready', 'xAI (Grok): ready',
  ]);
});

test('a model option says its hint, and whether it is untested or unpriced', () => {
  assert.equal(modelOptionText({ label: 'gpt-6.2-sol', hint: 'agents at scale', tested: false, priced: true }), 'gpt-6.2-sol (agents at scale) (not tested yet)');
  assert.equal(modelOptionText({ label: 'Haiku 5.5', tested: true, priced: true }), 'Haiku 5.5');
  assert.equal(modelOptionText({ label: 'gemini-4-live', tested: false, priced: false }), 'gemini-4-live (not tested yet) (not priced)');
});

test('a preset fills the roles it names, skips locked fields and never touches access or the other limits', () => {
  const source = withAccess({ control: true, write_roots: ['/Users/you/site'] });
  const before = structuredClone(source);
  const xai = applyPreset(source, PRESETS[3], []);
  assert.equal(xai.kept, 0);
  assert.deepEqual(xai.values.roles.voice, { provider: 'xai', model: 'grok-voice-3.0', voice: 'eve' });
  assert.deepEqual(xai.values.roles.control, role('anthropic', 'claude-sonnet-5-5')); // All xAI leaves control as it is
  assert.deepEqual(xai.values.access, source.access);
  assert.deepEqual(xai.values.limits, source.limits);
  assert.deepEqual(source, before);

  const openrouter = applyPreset(applyPreset(RECOMMENDED, PRESETS[2], []).values, PRESETS[4], []).values;
  assert.deepEqual(openrouter.roles.voice, { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'marin' });
  assert.deepEqual(openrouter.roles.worker, role('openrouter', 'anthropic/claude-sonnet-5.5'));

  const locked = [{ field: 'roles.vision.model', flag: '--look-model' }, { field: 'roles.voice.provider', flag: '--backend' }];
  const google = applyPreset(RECOMMENDED, PRESETS[2], locked);
  assert.equal(google.kept, 2);
  assert.deepEqual(google.values.roles.voice, RECOMMENDED.roles.voice);
  assert.deepEqual(google.values.roles.vision, RECOMMENDED.roles.vision);
  assert.deepEqual(google.values.roles.worker, role('gemini', 'gemini-4-neon'));
  // A locked field the preset does not change keeps nothing back.
  assert.deepEqual(applyPreset(withRoles({ worker: role('openai', 'gpt-6.2-sol') }), PRESETS[0], locked), { values: RECOMMENDED, kept: 0 });
});

test('matchingPreset names the preset the roles equal, ignoring a role the preset leaves out', () => {
  assert.equal(matchingPreset(RECOMMENDED, PRESETS), 'recommended');
  const xai = applyPreset(withRoles({ control: role('openai', 'gpt-6.1-terra') }), PRESETS[3], []).values;
  assert.equal(matchingPreset(xai, PRESETS), 'all_xai');
  assert.equal(matchingPreset(withRoles({ voice: { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'cedar' } }), PRESETS), null);
});

test('normalizeDraft drops a mode and apps without control, and the network without a write folder', () => {
  const draft = withAccess({ control: false, control_mode: 'drive', control_allow_apps: ['com.apple.Terminal'], worker_network: true });
  const before = structuredClone(draft);
  assert.deepEqual(normalizeDraft(draft).access, { ...draft.access, control_mode: 'dry-run', control_allow_apps: [], worker_network: false });
  assert.deepEqual(draft, before);
  const kept = withAccess({ control: true, control_mode: 'drive', control_allow_apps: ['com.apple.Terminal'], write_roots: ['/Users/you/site'], worker_network: true });
  assert.deepEqual(normalizeDraft(kept), kept);
});

test('normalizeDraft puts background back to dry run when control is off', () => {
  const draft = withAccess({ control: false, control_mode: 'background' });
  assert.equal(normalizeDraft(draft).access.control_mode, 'dry-run');
  const kept = withAccess({ control: true, control_mode: 'background' });
  assert.deepEqual(normalizeDraft(kept), kept);
});

test('a provider change selects the model marked default for that role and provider, and the default voice', () => {
  const shuffled = catalog();
  for (const model of shuffled.models) if (model.role === 'worker' && model.provider === 'openai') model.default = model.id === 'gpt-6.3-astra';
  assert.deepEqual(onProviderChange(RECOMMENDED, shuffled, 'worker', 'openai').roles.worker, role('openai', 'gpt-6.3-astra'));
  assert.deepEqual(onProviderChange(RECOMMENDED, catalog(), 'voice', 'gemini').roles.voice, { provider: 'gemini', model: 'gemini-live-1', voice: 'Zephyr' });
  assert.deepEqual(onProviderChange(RECOMMENDED, catalog(), 'summary', 'openrouter').roles.summary, role('openrouter', 'anthropic/claude-haiku-5.5'));
  assert.throws(() => onProviderChange(RECOMMENDED, catalog(), 'control', 'xai'), /no default model for control on xai/);
});

test('the confirmation question lists the brain\'s lines', () => {
  assert.equal(confirmText(['Jarvis can read files in /Users/you/x.', 'The current conversation ends.']),
    'Apply these settings?\n\n- Jarvis can read files in /Users/you/x.\n- The current conversation ends.');
});

test('problemKey is empty when nothing needs fixing and names each problem otherwise', () => {
  assert.equal(problemKey(makeSettings()), '');
  // A provider no running role uses is no problem.
  assert.equal(problemKey(makeSettings({ missingKeys: ['gemini'] })), '');
  assert.equal(problemKey(makeSettings({ missingKeys: ['openai'] })), 'key:openai');
  const running = runningFor(RECOMMENDED);
  running[2] = { role: 'worker', state: 'unavailable', reason: 'none of the read folders exists: /Users/gone' };
  const settings = makeSettings({ running, missing: ['access.read_roots[0]'], missingPackages: ['anthropic'] });
  assert.equal(problemKey(settings), 'package:anthropic unavailable:worker missing:access.read_roots[0]');
});

// ---- the panel ----

test('the panel renders the protocol\'s settings example: file line, lock with its saved value, keys', () => {
  const example = DEFS.settings.examples[0];
  const { ui } = openPanel(example);
  assert.equal(ui.settingsPanel.hidden, false);
  assert.equal(ui.settingsButton.textContent, 'Hide settings');
  assert.equal(ui.settingsButton.getAttribute('aria-expanded'), 'true');
  assert.equal(ui.settingsFile.textContent, 'Saved in ~/.jarvis/settings.json · revision 2');
  assert.equal(byId(ui, 'set-roles-vision-model').disabled, true);
  assert.equal(byId(ui, 'set-roles-vision-provider').disabled, false);
  assert.deepEqual(texts(ui, 'lock-note'), [
    'Set at start by --look-model. Restart Jarvis without --look-model to change this here.',
    'Saved value, used when Jarvis starts without --look-model: claude-haiku-5-5',
  ]);
  assert.deepEqual(texts(ui, 'key-line'), ['Anthropic (Claude): ready']);
  assert.equal(texts(ui, 'settings-keys-title')[0], 'Keys needed for this setup');
  assert.equal(ui.settingsMore.open, false);
});

test('a revision of 0 says the defaults are not saved yet', () => {
  const { ui } = openPanel(makeSettings({ revision: 0 }));
  assert.equal(ui.settingsFile.textContent, 'Not saved yet: defaults');
});

test('each role row has a labelled provider select, the model select with option texts, and the voice names', () => {
  const { ui } = openPanel();
  const provider = byId(ui, 'set-roles-control-provider');
  assert.deepEqual(provider.children.map((o) => [o.value, o.textContent, o.disabled]), [
    ['anthropic', 'Anthropic (Claude)', false], ['openai', 'OpenAI', false], ['gemini', 'Google (Gemini)', false],
    ['xai', 'xAI (Grok) (not available)', true], ['openrouter', 'OpenRouter', false], ['local', 'On this Mac (Ollama, LM Studio)', false],
  ]);
  const labels = nodes(ui).filter((node) => node.tagName === 'LABEL');
  for (const control of nodes(ui).filter((node) => ['SELECT', 'INPUT'].includes(node.tagName))) {
    assert.ok(labels.some((label) => label.htmlFor === control.id), `${control.id} has no label`);
  }
  assert.equal(labels.find((label) => label.htmlFor === 'set-roles-vision-provider').textContent, 'Zoom (look closely)');
  // How often control jobs ask is a start option, so the checkbox does not promise a card per job.
  assert.equal(labels.find((label) => label.htmlFor === 'set-access-control').textContent, 'Allow control jobs');
  // Each model label names its role, so a screen reader says which model a field is.
  assert.equal(labels.find((label) => label.htmlFor === 'set-roles-vision-model').textContent, 'Zoom model');
  const model = byId(ui, 'set-roles-worker-model');
  assert.deepEqual(model.children.map((o) => o.textContent), [
    'Sonnet 5.5', 'Opus 5.5 (not tested yet)', 'Fable 5.2 (not tested yet)', 'Haiku 5.5 (not tested yet)', 'Other model…',
  ]);
  assert.equal(model.value, 'claude-sonnet-5-5');
  assert.equal(byId(ui, 'set-roles-worker-model-other'), null);
  const voice = byId(ui, 'set-roles-voice-voice');
  assert.equal(voice.value, 'marin');
  assert.equal(voice.children.at(-1).textContent, 'Other voice…');
  // The Gemini voice takes only listed models: no other model.
  change(byId(ui, 'set-roles-voice-provider'), 'gemini');
  assert.deepEqual(byId(ui, 'set-roles-voice-model').children.map((o) => o.value), ['gemini-live-1', 'gemini-4-live', 'gemini-3.8-live']);
  assert.equal(byId(ui, 'set-roles-voice-voice').value, 'Zephyr');
});

test('a provider change picks the default model, and the other-model note names the default id of that provider', () => {
  const { panel, ui } = openPanel();
  change(byId(ui, 'set-roles-worker-provider'), 'openrouter');
  assert.deepEqual(panel.draft.roles.worker, role('openrouter', 'anthropic/claude-sonnet-5.5'));
  change(byId(ui, 'set-roles-worker-model'), '');
  const input = byId(ui, 'set-roles-worker-model-other');
  assert.equal(input.placeholder, 'model id');
  assert.equal(input.maxLength, 128);
  const note = byId(ui, 'set-roles-worker-model-other-note');
  assert.equal(note.textContent, 'A model id, for example anthropic/claude-sonnet-5.5. Keys never go here. '
    + 'A model outside this list may have no price; its calls are then not counted in the spending caps.');
  assert.equal(input.getAttribute('aria-describedby'), note.id);
  assert.equal(nodes(ui).find((node) => node.tagName === 'LABEL' && node.htmlFor === input.id).textContent, 'Jobs model id');
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [true, 'Type a model id.']);
  type(input, 'mistral/large-3');
  assert.equal(panel.draft.roles.worker.model, 'mistral/large-3');
  assert.equal(ui.settingsApply.disabled, false);
  assert.deepEqual(texts(ui, 'chip')[2], 'not tested yet');

  change(byId(ui, 'set-roles-worker-provider'), 'openai');
  assert.equal(byId(ui, 'set-roles-worker-model-other'), null);
  change(byId(ui, 'set-roles-worker-model'), '');
  assert.match(byId(ui, 'set-roles-worker-model-other-note').textContent, /^A model id, for example gpt-6\.2-sol\. /);
  change(byId(ui, 'set-roles-worker-model'), 'gpt-6.3-astra');
  assert.equal(panel.draft.roles.worker.model, 'gpt-6.3-astra');
  assert.equal(byId(ui, 'set-roles-worker-model-other'), null);
});

test('"Access and limits" is closed by default and opens for missing folders and access locks', () => {
  assert.equal(openPanel().ui.settingsMore.open, false);
  const missing = makeSettings({ values: withAccess({ read_roots: ['/Users/you', '/Users/you/gone'] }), missing: ['access.read_roots[1]'] });
  const { ui } = openPanel(missing);
  assert.equal(ui.settingsMore.open, true);
  assert.equal(byId(ui, 'set-access-read_roots-1').textContent, '/Users/you/gone (missing: access off until the folder is back)');
  assert.equal(byId(ui, 'set-access-read_roots-0').textContent, '/Users/you');
  const locked = makeSettings({ locked: [{ field: 'access.control', flag: '--allow-control', saved: false }] });
  assert.equal(openPanel(locked).ui.settingsMore.open, true);
});

test('the app checkboxes are drawn only while the draft has control on; control off clears mode and apps', () => {
  const { panel, ui } = openPanel();
  assert.equal(byId(ui, 'set-access-control_allow_apps-0'), null);
  assert.equal(byId(ui, 'set-access-control_mode-drive').disabled, true);
  change(byId(ui, 'set-access-control'), true);
  assert.equal(byId(ui, 'set-access-control_mode-drive').disabled, false);
  const terminal = byId(ui, 'set-access-control_allow_apps-0');
  assert.ok(terminal !== null);
  assert.ok(nodes(ui).some((node) => node.tagName === 'LEGEND' && node.textContent === 'Apps control jobs may use (normally blocked)'));
  change(terminal, true);
  change(byId(ui, 'set-access-control_mode-drive'), true);
  assert.deepEqual([panel.draft.access.control_mode, panel.draft.access.control_allow_apps], ['drive', ['com.apple.Terminal']]);
  change(byId(ui, 'set-access-control'), false);
  assert.equal(byId(ui, 'set-access-control_allow_apps-0'), null);
  assert.deepEqual([panel.draft.access.control_mode, panel.draft.access.control_allow_apps], ['dry-run', []]);
});

test('the control mode radios are dry run, background and drive, in order of reach and as the schema lists them', () => {
  assert.deepEqual(CONTROL_MODES.map((mode) => mode.value), DEFS.settingsValues.properties.access.properties.control_mode.enum);
  const { panel, ui, state } = openPanel();
  const radios = nodes(ui).filter((node) => node.tagName === 'INPUT' && node.type === 'radio');
  assert.deepEqual(radios.map((radio) => radio.id), ['set-access-control_mode-dry-run', 'set-access-control_mode-background', 'set-access-control_mode-drive']);
  const labels = radios.map((radio) => nodes(ui).find((node) => node.tagName === 'LABEL' && node.htmlFor === radio.id).textContent);
  assert.deepEqual(labels, ['Dry run: only show what it would do', "Background: work in one app with Jarvis's own cursor", 'Drive: really click and type']);
  assert.equal(byId(ui, 'set-access-control_mode-background').disabled, true);
  change(byId(ui, 'set-access-control'), true);
  change(byId(ui, 'set-access-control_mode-background'), true);
  assert.equal(panel.draft.access.control_mode, 'background');
  assert.equal(byId(ui, 'set-access-control_mode-background').checked, true);
  panel.apply();
  const [message] = state.sent;
  checkMessage('client', message);
  assert.deepEqual([message.values.access.control, message.values.access.control_mode], [true, 'background']);
});

test('a lock on background shows its saved value and keeps all three radios disabled', () => {
  const locked = [{ field: 'access.control_mode', flag: '--allow-control', saved: 'background' }];
  const { ui } = openPanel(makeSettings({ values: withAccess({ control: true, control_mode: 'drive' }), locked }));
  for (const mode of CONTROL_MODES) assert.equal(byId(ui, `set-access-control_mode-${mode.value}`).disabled, true, `${mode.value} is not disabled`);
  assert.ok(texts(ui, 'lock-note').includes('Saved value, used when Jarvis starts without --allow-control: background'));
});

test('the internet checkbox needs a write folder; folders are added with Enter or Add and removed', () => {
  const { panel, ui } = openPanel();
  const network = () => byId(ui, 'set-access-worker_network');
  assert.equal(network().disabled, true);
  assert.deepEqual(texts(ui, 'settings-note').filter((t) => t.startsWith('Needs')), ['Needs a folder Jarvis may change.']);
  const input = byId(ui, 'set-access-write_roots-new');
  type(input, '  /Users/you/site  ');
  let prevented = false;
  input.dispatch('keydown', { key: 'Enter', preventDefault: () => { prevented = true; } });
  assert.ok(prevented);
  assert.deepEqual(panel.draft.access.write_roots, ['/Users/you/site']);
  assert.equal(byId(ui, 'set-access-write_roots-new').value, '');
  assert.equal(network().disabled, false);
  change(network(), true);
  type(byId(ui, 'set-access-write_roots-new'), '/Users/you/<b>notes</b>');
  byId(ui, 'set-access-write_roots-add').click();
  const row = byId(ui, 'set-access-write_roots-1');
  assert.equal(row.textContent, '/Users/you/<b>notes</b>');
  assert.equal(row.children.length, 0);
  byId(ui, 'set-access-write_roots-0-remove').click();
  byId(ui, 'set-access-write_roots-0-remove').click();
  assert.deepEqual(panel.draft.access.write_roots, []);
  assert.equal(panel.draft.access.worker_network, false);
  assert.equal(globalThis.document.activeElement, byId(ui, 'set-access-write_roots-new'));
  // Typed text that was not added survives a redraw.
  type(byId(ui, 'set-access-read_roots-new'), '/Users/you/half');
  change(byId(ui, 'set-limits-memory'), false);
  assert.equal(byId(ui, 'set-access-read_roots-new').value, '/Users/you/half');
});

test('a locked field is disabled and shows the flag that set it and the saved value; the other access group stays free', () => {
  // Started with --allow-control --control-mode background: the three control fields are locked, the folders are not.
  const locked = [
    { field: 'access.control', flag: '--allow-control', saved: false },
    { field: 'access.control_mode', flag: '--control-mode', saved: 'dry-run' },
    { field: 'access.control_allow_apps', flag: '--allow-control', saved: [] },
  ];
  const { panel, ui } = openPanel(makeSettings({ values: withAccess({ control: true, control_mode: 'background' }), locked }));
  for (const id of ['set-access-control', 'set-access-control_mode-dry-run', 'set-access-control_mode-drive', 'set-access-control_allow_apps-0']) {
    assert.equal(byId(ui, id).disabled, true, `${id} is not disabled`);
  }
  for (const id of ['set-access-read_roots-new', 'set-access-read_roots-add', 'set-access-write_roots-new']) {
    assert.equal(byId(ui, id).disabled, false, `${id} is disabled`);
  }
  assert.deepEqual(texts(ui, 'lock-note'), [
    'Set at start by --allow-control. Restart Jarvis without --allow-control to change this here.',
    'Saved value, used when Jarvis starts without --allow-control: off',
    'Set at start by --control-mode. Restart Jarvis without --control-mode to change this here.',
    'Saved value, used when Jarvis starts without --control-mode: dry-run',
    'Set at start by --allow-control. Restart Jarvis without --allow-control to change this here.',
    'Saved value, used when Jarvis starts without --allow-control: none',
  ]);
  type(byId(ui, 'set-access-write_roots-new'), '/Users/you/site');
  byId(ui, 'set-access-write_roots-add').click();
  assert.deepEqual(panel.draft.access.write_roots, ['/Users/you/site']);
  // Started with --read-root: the folders are locked and name it, control jobs stay free.
  const folders = ['read_roots', 'write_roots', 'worker_network'].map((name) => ({ field: `access.${name}`, flag: '--read-root' }));
  const { ui: byFolders } = openPanel(makeSettings({ locked: folders }));
  for (const id of ['set-access-read_roots-new', 'set-access-write_roots-new', 'set-access-worker_network']) {
    assert.equal(byId(byFolders, id).disabled, true, `${id} is not disabled`);
  }
  assert.equal(byId(byFolders, 'set-access-control').disabled, false);
  assert.deepEqual(new Set(texts(byFolders, 'lock-note')), new Set(['Set at start by --read-root. Restart Jarvis without --read-root to change this here.']));
  // A lock without a saved value (no settings file) shows only the flag.
  const { ui: plain } = openPanel(makeSettings({ locked: [{ field: 'limits.memory', flag: '--no-memory' }] }));
  assert.deepEqual(texts(plain, 'lock-note'), ['Set at start by --no-memory. Restart Jarvis without --no-memory to change this here.']);
});

test('Apply sends the whole draft as a valid settings.apply once, and fields wait for the answer', () => {
  const { panel, ui, state } = openPanel(makeSettings(), { live: true });
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [true, 'No changes.']);
  change(byId(ui, 'set-roles-voice-voice'), 'cedar');
  type(byId(ui, 'set-limits-cap_hour_usd'), '5.5');
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [false, 'Applying restarts Jarvis. The current conversation ends.']);
  panel.apply();
  panel.apply();
  assert.equal(state.sent.length, 1);
  const [message] = state.sent;
  checkMessage('client', message);
  assert.equal(message.base_revision, 2);
  assert.equal(message.confirmed, false);
  assert.ok(!('confirm_id' in message));
  assert.equal(message.values.roles.voice.voice, 'cedar');
  assert.equal(message.values.limits.cap_hour_usd, 5.5);
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent, ui.settingsStatus.textContent], [true, 'Applying…', 'Applying…']);
  assert.equal(byId(ui, 'set-roles-voice-voice').disabled, true);
  assert.equal(ui.settingsCancel.disabled, true);
  panel.cancel();
  assert.equal(panel.open, true);
});

test('a number field takes each finite number typed and shows the draft again when left', () => {
  const { panel, ui } = openPanel();
  const cap = () => byId(ui, 'set-limits-cap_day_usd');
  type(cap(), '12');
  assert.equal(panel.draft.limits.cap_day_usd, 12);
  type(cap(), '');
  assert.equal(panel.draft.limits.cap_day_usd, 12);
  change(cap(), '');
  assert.equal(cap().value, '12');
  assert.equal(cap().max, '10000');
});

test('an invalid answer marks each named field, opens "Access and limits" for one inside, and focuses the first', () => {
  const { panel, ui, state } = openPanel(makeSettings({ values: withAccess({ write_roots: ['/Users/you/site'] }) }));
  change(byId(ui, 'set-roles-worker-provider'), 'openai');
  panel.apply();
  assert.equal(ui.settingsMore.open, false);
  panel.onResult(checkMessage('brain', {
    type: 'settings.result', status: 'invalid', errors: [
      { field: 'access.write_roots[0]', message: '/Users/you/site does not exist' },
      { field: 'roles.worker.model', message: 'claude-sonnet-5-5 is an Anthropic model; choose an OpenAI model' },
      { field: 'roles.voice', message: 'unknown field' },
    ],
  }));
  const model = byId(ui, 'set-roles-worker-model');
  assert.equal(model.getAttribute('aria-invalid'), 'true');
  assert.equal(model.getAttribute('aria-describedby'), 'err-roles-worker-model');
  assert.equal(byId(ui, 'err-roles-worker-model').textContent, 'claude-sonnet-5-5 is an Anthropic model; choose an OpenAI model');
  const root = byId(ui, 'set-access-write_roots-0');
  assert.equal(root.getAttribute('aria-invalid'), 'true');
  assert.equal(byId(ui, 'err-access-write_roots-0').textContent, '/Users/you/site does not exist');
  assert.equal(ui.settingsMore.open, true);
  assert.equal(globalThis.document.activeElement, model);
  assert.equal(ui.settingsProblems.hidden, false);
  assert.equal(ui.settingsProblems.textContent, '3 problems: fix the fields marked below. roles.voice: unknown field');
  assert.equal(model.disabled, false);
  // The fields are editable again and the next Apply clears the marks.
  panel.apply();
  assert.equal(state.sent.length, 2);
  assert.equal(byId(ui, 'set-roles-worker-model').getAttribute('aria-invalid'), null);
  assert.equal(ui.settingsProblems.hidden, true);
});

test('two errors on one field are both shown on it', () => {
  const { panel, ui } = openPanel();
  change(byId(ui, 'set-roles-worker-provider'), 'openai');
  panel.apply();
  panel.onResult(checkMessage('brain', {
    type: 'settings.result', status: 'invalid', errors: [
      { field: 'access.write_roots', message: 'needs a folder Jarvis may change' },
      { field: 'access.write_roots', message: 'commands need a folder Jarvis may change' },
    ],
  }));
  assert.equal(ui.settingsProblems.textContent, '2 problems: fix the fields marked below.');
  assert.equal(
    byId(ui, 'err-access-write_roots').textContent, 'needs a folder Jarvis may change; commands need a folder Jarvis may change',
  );
});

test('a confirm answer asks with the brain\'s lines; yes resends the same values with the confirm_id, no sends nothing', () => {
  const lines = ['Jarvis can change files and run commands in /Users/you/site after you click Allow.', 'The current conversation ends. Click Start to talk again.'];
  const confirm = checkMessage('brain', { type: 'settings.result', status: 'confirm', confirm_id: 'c-3f9a1b7e20d4', lines });
  const { panel, ui, state } = openPanel();
  type(byId(ui, 'set-access-write_roots-new'), '/Users/you/site');
  byId(ui, 'set-access-write_roots-add').click();
  panel.apply();
  const asked = withWindowConfirm(true, () => panel.onResult(confirm));
  assert.deepEqual(asked, [`Apply these settings?\n\n- ${lines[0]}\n- ${lines[1]}`]);
  assert.equal(state.sent.length, 2);
  checkMessage('client', state.sent[1]);
  assert.deepEqual(state.sent[1], { ...state.sent[0], confirmed: true, confirm_id: 'c-3f9a1b7e20d4' });
  assert.equal(panel.phase, 'sending');

  const declined = openPanel();
  type(byId(declined.ui, 'set-language'), 'fr-FR');
  declined.panel.apply();
  withWindowConfirm(false, () => declined.panel.onResult(confirm));
  assert.equal(declined.state.sent.length, 1);
  assert.equal(declined.ui.settingsStatus.textContent, 'Not applied.');
  assert.equal(declined.ui.settingsApply.disabled, false);
});

test('restarting ends the live request; the next settings shows last_apply, closes on success and keeps the panel on failure', () => {
  const { panel, ui, state } = openPanel();
  change(byId(ui, 'set-roles-voice-voice'), 'cedar');
  panel.apply();
  panel.onResult(checkMessage('brain', { type: 'settings.result', status: 'restarting', revision: 3 }));
  assert.equal(state.restarting, 1);
  assert.equal(ui.settingsStatus.textContent, 'Restarting Jarvis with the new settings…');
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [true, 'Restarting Jarvis…']);
  panel.onWelcome(); // the welcome of the new session comes before its settings message
  assert.equal(panel.phase, 'restarting');
  const message = 'Applied. Jarvis restarted with the new settings.';
  const applied = withRoles({ voice: { provider: 'openai', model: 'gpt-realtime-2.1', voice: 'cedar' } });
  panel.onSettings(makeSettings({ values: applied, revision: 3, lastApply: { ok: true, revision: 3, message } }));
  assert.equal(ui.settingsStatus.textContent, message);
  assert.deepEqual(state.notes, [message]);
  assert.equal(ui.settingsPanel.hidden, true);
  assert.equal(globalThis.document.activeElement, ui.settingsButton);
  assert.equal(panel.draft.roles.voice.voice, 'cedar');
  assert.equal(ui.settingsFile.textContent, 'Saved in ~/.jarvis/settings.json · revision 3');

  const failing = openPanel();
  change(byId(failing.ui, 'set-roles-summary-provider'), 'gemini');
  failing.panel.apply();
  failing.panel.onResult({ type: 'settings.result', status: 'restarting', revision: 3 });
  const reason = 'The new settings could not start (the google-genai package is not installed: pip install google-genai==3.9.0). Jarvis is back on the previous settings; nothing was saved.';
  failing.panel.onSettings(makeSettings({ lastApply: { ok: false, revision: 2, message: reason } }));
  assert.equal(failing.ui.settingsPanel.hidden, false);
  assert.equal(failing.ui.settingsStatus.textContent, reason);
  assert.deepEqual(failing.state.notes, []);
  assert.deepEqual(failing.panel.draft, RECOMMENDED);
});

test('busy, stale, unchanged and a control_running refusal each end the wait with their text', () => {
  const answers = [
    [{ status: 'busy', reason: 'A job is running or waiting for your Allow. Stop it or let it finish, then apply.' }, 'problems'],
    [{ status: 'stale', reason: 'The settings changed since this page loaded them. Your edits are kept: check them and apply again.' }, 'problems'],
    [{ status: 'unchanged' }, 'status'],
  ];
  for (const [answer, where] of answers) {
    const { panel, ui } = openPanel();
    type(byId(ui, 'set-language'), 'de-DE');
    panel.apply();
    panel.onResult(checkMessage('brain', { type: 'settings.result', ...answer }));
    const text = where === 'problems' ? ui.settingsProblems.textContent : ui.settingsStatus.textContent;
    assert.equal(text, answer.reason ?? 'Nothing changed.');
    assert.equal(panel.draft.language, 'de-DE'); // edits are kept
    assert.equal(ui.settingsApply.disabled, false);
  }
  const { panel, ui } = openPanel();
  type(byId(ui, 'set-language'), 'de-DE');
  panel.apply();
  panel.onRefused('settings.apply ignored: a control job is using the mouse and keyboard; stop it first');
  assert.equal(ui.settingsProblems.textContent, 'settings.apply ignored: a control job is using the mouse and keyboard; stop it first');
  assert.equal(panel.phase, 'idle');
  const info = mock.method(console, 'info', () => {});
  panel.onResult({ type: 'settings.result', status: 'restarting', revision: 3 }); // no apply waits
  info.mock.restore();
  assert.equal(panel.phase, 'idle');
});

test('a lost socket ends a wait for an answer; a connection lost for good during a restart says to reload', () => {
  const { panel, ui, state } = openPanel();
  type(byId(ui, 'set-language'), 'de-DE');
  panel.apply();
  panel.onSocketLost();
  assert.equal(panel.phase, 'idle');
  state.connected = false;
  panel.render();
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [true, 'Not connected.']);
  state.connected = true;
  panel.apply();
  panel.onResult({ type: 'settings.result', status: 'restarting', revision: 3 });
  panel.onSocketLost();
  assert.equal(panel.phase, 'restarting');
  panel.onLinkFailed();
  assert.equal(ui.settingsStatus.textContent, LOST_DURING_RESTART_TEXT);
  assert.equal(LOST_DURING_RESTART_TEXT, 'Lost the connection while Jarvis restarted. Reload the page.');
});

test('a settings message keeps a dirty draft of the same revision and replaces it on a new revision', () => {
  const { panel, ui } = openPanel();
  type(byId(ui, 'set-language'), 'de-DE');
  panel.onSettings(makeSettings());
  assert.equal(panel.draft.language, 'de-DE');
  panel.onSettings(makeSettings({ revision: 3 }));
  assert.equal(panel.draft.language, 'en-US');
});

test('the fake voice opens on the conversation with optional key warnings visible', () => {
  const { panel, ui } = makePanel();
  const settings = makeSettings({ missingKeys: ['anthropic'] });
  settings.running[0] = { role: 'voice', state: 'ready', provider: 'fake', model: 'parrot' };
  panel.onSettings(settings);
  assert.equal(ui.settingsPanel.hidden, true);
  assert.match(rolesLine(settings), /key not found: Anthropic/);
});

test('the panel opens by itself once per problem, with the focus on its heading', () => {
  const { panel, ui } = makePanel();
  panel.onSettings(makeSettings());
  assert.equal(ui.settingsPanel.hidden, true);
  panel.onSettings(makeSettings({ missingKeys: ['openai'] }));
  assert.equal(ui.settingsPanel.hidden, false);
  assert.equal(globalThis.document.activeElement, ui.settingsTitle);
  panel.toggle();
  assert.equal(ui.settingsPanel.hidden, true);
  assert.equal(globalThis.document.activeElement, ui.settingsButton);
  panel.onSettings(makeSettings({ missingKeys: ['openai'] }));
  assert.equal(ui.settingsPanel.hidden, true);
  panel.onSettings(makeSettings({ missingKeys: ['openai', 'anthropic'] }));
  assert.equal(ui.settingsPanel.hidden, false);
});

test('a preset click fills the draft and says what it kept; an edit away from every preset shows Custom', () => {
  const { panel, ui } = openPanel(makeSettings({ locked: [{ field: 'roles.vision.model', flag: '--look-model', saved: 'claude-haiku-5-5' }] }));
  const presetButton = (label) => ui.settingsPresets.children.find((button) => button.textContent === label);
  assert.deepEqual(ui.settingsPresets.children.map((b) => b.type), ['button', 'button', 'button', 'button', 'button', 'button']);
  assert.equal(presetButton('Recommended').getAttribute('aria-pressed'), 'true');
  assert.equal(ui.settingsPresetNote.textContent, PRESETS[0].note);
  presetButton('All OpenAI').click();
  assert.equal(panel.draft.roles.worker.provider, 'openai');
  assert.deepEqual(panel.draft.roles.vision, RECOMMENDED.roles.vision);
  assert.equal(ui.settingsPresetNote.textContent, `${PRESETS[1].note} 1 setting kept: set at start by a flag.`);
  assert.equal(presetButton('All OpenAI').getAttribute('aria-pressed'), 'false'); // the locked zoom model differs
  change(byId(ui, 'set-roles-summary-model'), 'gpt-6.1-terra');
  assert.equal(ui.settingsPresetNote.textContent, 'Custom');
  presetButton('Recommended').click();
  assert.equal(ui.settingsPresetNote.textContent, PRESETS[0].note);
  assert.equal(ui.settingsApply.disabled, true);
});

test('Cancel puts the values in force back, clears the marks and closes with the focus on Settings', () => {
  const { panel, ui } = openPanel();
  change(byId(ui, 'set-roles-vision-provider'), 'openai');
  panel.apply();
  panel.onResult({ type: 'settings.result', status: 'invalid', errors: [{ field: 'roles.vision.model', message: 'not allowed' }] });
  panel.cancel();
  assert.deepEqual(panel.draft, RECOMMENDED);
  assert.equal(ui.settingsProblems.hidden, true);
  assert.equal(byId(ui, 'err-roles-vision-model'), null);
  assert.equal(ui.settingsPanel.hidden, true);
  assert.equal(globalThis.document.activeElement, ui.settingsButton);
});

test('the voice name can be typed for a voice outside the list', () => {
  const { panel, ui, state } = openPanel();
  change(byId(ui, 'set-roles-voice-voice'), '');
  const input = byId(ui, 'set-roles-voice-voice-other');
  assert.equal(input.maxLength, 64);
  assert.deepEqual([ui.settingsApply.disabled, ui.settingsApplyNote.textContent], [true, 'Type a voice name.']);
  type(input, 'juniper');
  panel.apply();
  assert.equal(checkMessage('client', state.sent[0]).values.roles.voice.voice, 'juniper');
});

test('a redraw gives the focus back to the control that had it', () => {
  const { ui } = openPanel();
  const select = byId(ui, 'set-roles-summary-provider');
  select.focus();
  change(select, 'xai');
  const redrawn = byId(ui, 'set-roles-summary-provider');
  assert.notEqual(redrawn, select);
  assert.equal(globalThis.document.activeElement, redrawn);
});

test('the panel sets text only with textContent', () => {
  const source = readFileSync(new URL('../settings.js', import.meta.url), 'utf8');
  assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(source));
});

// ---- models, speech and offline mode on this Mac ----

const ON_THIS_MAC = PRESETS.find((preset) => preset.id === 'on_this_mac');
const ALL_LOCAL = { ...applyPreset(RECOMMENDED, ON_THIS_MAC, []).values };

test('the talk row, its roles-line entry and its keys line appear only with the voice on this Mac', () => {
  // Keep decisions local so only the talk model needs OpenAI after switching voices.
  const { panel, ui } = openPanel(makeSettings({ values: withRoles({ decision: ON_THIS_MAC.roles.decision }), missingKeys: ['openai'] }));
  assert.equal(byId(ui, 'set-roles-talk-provider'), null);
  assert.equal(nodes(ui).filter((node) => node.className === 'settings-role').length, 6);
  change(byId(ui, 'set-roles-voice-provider'), 'local');
  assert.deepEqual(panel.draft.roles.voice, LOCAL_VOICE);
  assert.equal(nodes(ui).filter((node) => node.className === 'settings-role').length, 7);
  const talk = byId(ui, 'set-roles-talk-provider');
  assert.deepEqual(talk.children.map((o) => [o.value, o.disabled]), [
    ['anthropic', true], ['openai', false], ['gemini', true], ['xai', true], ['openrouter', true], ['local', false],
  ]);
  assert.equal(nodes(ui).find((node) => node.tagName === 'LABEL' && node.htmlFor === talk.id).textContent, 'Talk (answers when the voice is on this Mac)');
  assert.deepEqual(texts(ui, 'key-line'), ['Anthropic (Claude): ready', 'On this Mac (Ollama, LM Studio): no key needed']);
  change(talk, 'openai');
  assert.deepEqual(panel.draft.roles.talk, role('openai', 'gpt-6-luna'));
  assert.deepEqual(texts(ui, 'key-line'), ['Anthropic (Claude): ready', KEY_NOT_FOUND('OpenAI', 'OPENAI_API_KEY'), 'On this Mac (Ollama, LM Studio): no key needed']);
  // Back on a realtime voice, the talk model runs nowhere: no row, and its key is not needed.
  change(byId(ui, 'set-roles-voice-provider'), 'gemini');
  assert.equal(byId(ui, 'set-roles-talk-provider'), null);
  assert.deepEqual(texts(ui, 'key-line'), ['Anthropic (Claude): ready', 'Google (Gemini): ready', 'On this Mac (Ollama, LM Studio): no key needed']);

  const values = withRoles({ voice: LOCAL_VOICE, talk: role('openai', 'gpt-6-luna') });
  assert.equal(
    rolesLine(makeSettings({ values })),
    'Voice: This Mac whisper-server | Zoom: Claude Haiku 5.5 | Jobs: Claude Sonnet 5.5 | Control: off | Memory: Claude Haiku 5.5 | Talk: OpenAI gpt-6-luna | Decisions: OpenAI gpt-6-luna',
  );
  assert.doesNotMatch(rolesLine(makeSettings()), /Talk/);
});

test('a talk model id left empty blocks Apply only while the talk row is shown', () => {
  const { ui } = openPanel(makeSettings({ values: withRoles({ voice: LOCAL_VOICE }) }));
  change(byId(ui, 'set-roles-talk-model'), '');
  assert.equal(ui.settingsApplyNote.textContent, 'Type a model id.');
  change(byId(ui, 'set-roles-voice-provider'), 'openai');
  assert.notEqual(ui.settingsApplyNote.textContent, 'Type a model id.');
});

test('the voice on this Mac lists the four speech engines with their readiness, and the voices of this Mac', () => {
  const { panel, ui } = openPanel(makeSettings({ values: withRoles({ voice: LOCAL_VOICE }) }));
  const model = byId(ui, 'set-roles-voice-model');
  assert.deepEqual(model.children.map((o) => [o.value, o.textContent]), [
    ['whisper-server', 'whisper-server (not tested yet)'],
    ['mlx-whisper', 'mlx-whisper (not tested yet) (not ready)'],
    ['parakeet-mlx', 'parakeet-mlx (not tested yet) (not ready)'],
    ['apple-speech', 'apple-speech (not tested yet) (not ready)'],
  ]);
  assert.deepEqual(texts(ui, 'engine-note'), []);
  change(model, 'apple-speech');
  assert.equal(panel.draft.roles.voice.model, 'apple-speech');
  assert.deepEqual(texts(ui, 'engine-note'), ['Not ready: no Apple speech helper is set: start Jarvis from the Mac app, or give --speech-helper PATH']);
  const voice = byId(ui, 'set-roles-voice-voice');
  assert.deepEqual(voice.children.map((o) => o.textContent), ['default', 'Samantha', 'Daniel', 'Other voice…']);
  assert.equal(voice.value, 'default');
  change(voice, '');
  type(byId(ui, 'set-roles-voice-voice-other'), 'Moira');
  assert.equal(panel.draft.roles.voice.voice, 'Moira');
  // The readiness note is for engines on this Mac only.
  assert.equal(modelOptionText({ label: 'gpt-realtime-2.1', tested: true, priced: true }), 'gpt-realtime-2.1');
});

test('a local model select lists the models of its role, the ones on the server marked', () => {
  const { ui } = openPanel(makeSettings({ values: withRoles({ vision: role('local', 'qwen3-vl:4b-instruct') }) }));
  assert.deepEqual(byId(ui, 'set-roles-vision-model').children.map((o) => o.textContent), [
    'qwen3-vl:4b-instruct (on your server) (not tested yet)', 'qwen3-vl:8b (suggested, not tested) (not tested yet)', 'Other model…',
  ]);
});

test('a choice note shows under the provider select of its role', () => {
  const { ui } = openPanel(makeSettings({ values: withRoles({ voice: LOCAL_VOICE }) }));
  assert.deepEqual(texts(ui, 'choice-note'), [CHOICE_NOTES['talk/local']]);
  change(byId(ui, 'set-roles-worker-provider'), 'local');
  change(byId(ui, 'set-roles-control-provider'), 'local');
  assert.deepEqual(texts(ui, 'choice-note'), [CHOICE_NOTES['worker/local'], CHOICE_NOTES['control/local'], CHOICE_NOTES['talk/local']]);
  change(byId(ui, 'set-roles-talk-provider'), 'openai');
  assert.deepEqual(texts(ui, 'choice-note'), [CHOICE_NOTES['worker/local'], CHOICE_NOTES['control/local']]);
});

test('the server status says what answers on this Mac, or why nothing does, and which models it refused', () => {
  const server = (fields) => ({ ...SERVER, ...fields });
  assert.deepEqual(serverStatusLines(SERVER), ['Ollama 0.13.5 at 127.0.0.1:11434: 2 models']);
  assert.deepEqual(serverStatusLines(server({ version: null, models: ['qwen3:8b'] })), ['Ollama at 127.0.0.1:11434: 1 model']);
  assert.deepEqual(
    serverStatusLines(server({ url: 'http://127.0.0.1:1234/v1', kind: 'lmstudio', version: null })), ['LM Studio at 127.0.0.1:1234: 2 models'],
  );
  assert.deepEqual(
    serverStatusLines(server({ url: 'http://[::1]:8080/v1', kind: 'other', version: null, models: [] })),
    ['A server at [::1]:8080 (Jarvis cannot tell what it runs): 0 models'],
  );
  const reason = 'no local server answers at 127.0.0.1:11434: start Ollama or LM Studio if a role is On this Mac';
  assert.deepEqual(serverStatusLines(server({ reachable: false, kind: null, version: null, models: [], reason })), [reason]);
  assert.deepEqual(serverStatusLines(server({ refused: ['gpt-oss:120b-cloud', 'qwen3:cloud-alias'] })), [
    'Ollama 0.13.5 at 127.0.0.1:11434: 2 models', 'Refused (they run outside this Mac): gpt-oss:120b-cloud, qwen3:cloud-alias',
  ]);
  const { ui } = openPanel(makeSettings({ server: server({ refused: ['gpt-oss:120b-cloud'] }) }));
  assert.deepEqual(texts(ui, 'local-status'), ['Ollama 0.13.5 at 127.0.0.1:11434: 2 models', 'Refused (they run outside this Mac): gpt-oss:120b-cloud']);
  assert.ok(nodes(ui).some((node) => node.tagName === 'LEGEND' && node.textContent === 'On this Mac'));
});

test('the On this Mac section edits the five local fields, each locked by its start flag', () => {
  const { panel, ui, state } = openPanel();
  const ids = ['server_url', 'stt_url', 'stt_model', 'speech_helper', 'speech_rate'].map((key) => `set-local-${key}`);
  assert.deepEqual(ids.map((id) => byId(ui, id).value), [LOCAL_VALUES.server_url, LOCAL_VALUES.stt_url, '', '', '0']);
  type(byId(ui, 'set-local-server_url'), 'http://127.0.0.1:1234/v1');
  type(byId(ui, 'set-local-speech_helper'), '/Applications/Jarvis.app/Contents/Helpers/jarvis-speech');
  const rate = byId(ui, 'set-local-speech_rate');
  assert.deepEqual([rate.min, rate.max, rate.step], ['0', '360', '1']);
  type(rate, '180');
  panel.apply();
  const { local } = checkMessage('client', state.sent[0]).values;
  assert.deepEqual(local, {
    ...LOCAL_VALUES, server_url: 'http://127.0.0.1:1234/v1', speech_helper: '/Applications/Jarvis.app/Contents/Helpers/jarvis-speech', speech_rate: 180,
  });

  const locked = [
    { field: 'local.stt_url', flag: '--stt-url', saved: 'http://127.0.0.1:9000/v1/audio/transcriptions' },
    { field: 'local.speech_rate', flag: '--speech-rate', saved: 0 },
  ];
  const { ui: fixed } = openPanel(makeSettings({ locked }));
  assert.deepEqual(ids.map((id) => byId(fixed, id).disabled), [false, true, false, false, true]);
  assert.deepEqual(texts(fixed, 'lock-note'), [
    'Set at start by --stt-url. Restart Jarvis without --stt-url to change this here.',
    'Saved value, used when Jarvis starts without --stt-url: http://127.0.0.1:9000/v1/audio/transcriptions',
    'Set at start by --speech-rate. Restart Jarvis without --speech-rate to change this here.',
    'Saved value, used when Jarvis starts without --speech-rate: 0',
  ]);
});

test('an invalid local field is marked in the On this Mac section, which stays in view', () => {
  const { panel, ui } = openPanel();
  type(byId(ui, 'set-local-server_url'), 'http://10.0.0.5:11434/v1');
  panel.apply();
  panel.onResult(checkMessage('brain', {
    type: 'settings.result', status: 'invalid', errors: [{ field: 'local.server_url', message: 'must be a loopback address of this Mac' }],
  }));
  const input = byId(ui, 'set-local-server_url');
  assert.equal(input.getAttribute('aria-invalid'), 'true');
  assert.equal(byId(ui, 'err-local-server_url').textContent, 'must be a loopback address of this Mac');
  assert.equal(ui.settingsMore.open, false);
  assert.equal(globalThis.document.activeElement, input);
});

test('the offline checkbox sets limits.offline and honours --offline', () => {
  const { panel, ui, state } = openPanel(makeSettings({ values: ALL_LOCAL }));
  const box = byId(ui, 'set-limits-offline');
  assert.equal(box.checked, true);
  assert.equal(nodes(ui).find((node) => node.tagName === 'LABEL' && node.htmlFor === box.id).textContent, 'Offline: the brain connects to nothing outside this Mac');
  change(box, false);
  assert.equal(panel.draft.limits.offline, false);
  panel.apply();
  assert.equal(checkMessage('client', state.sent[0]).values.limits.offline, false);
  const { ui: fixed } = openPanel(makeSettings({ values: ALL_LOCAL, locked: [{ field: 'limits.offline', flag: '--offline', saved: false }] }));
  assert.equal(byId(fixed, 'set-limits-offline').disabled, true);
  assert.ok(texts(fixed, 'lock-note').includes('Saved value, used when Jarvis starts without --offline: off'));
});

test('the box "What leaves your Mac" comes first and shows the brain\'s heading case and lines', () => {
  assert.equal(egressHeading(CLOUD_EGRESS), 'What leaves your Mac');
  assert.equal(egressHeading(OFFLINE_EGRESS), 'What leaves your Mac: nothing (offline mode: the brain refuses other connections)');
  assert.equal(egressHeading({ ...OFFLINE_EGRESS, offline: false }), 'What leaves your Mac: nothing');

  const { ui } = openPanel();
  assert.equal(ui.settingsKeys.children[0].id, 'settings-egress');
  assert.deepEqual(texts(ui, 'settings-egress-title'), ['What leaves your Mac']);
  assert.deepEqual(texts(ui, 'egress-line'), CLOUD_EGRESS.lines);
  const { ui: offline } = openPanel(makeSettings({ values: ALL_LOCAL, egress: OFFLINE_EGRESS }));
  assert.deepEqual(texts(offline, 'settings-egress-title'), ['What leaves your Mac: nothing (offline mode: the brain refuses other connections)']);
  assert.deepEqual(texts(offline, 'egress-line'), OFFLINE_EGRESS.lines);
  const nothing = { ...OFFLINE_EGRESS, offline: false, lines: ['Jarvis connects to nothing outside this Mac.'] };
  const { ui: plain } = openPanel(makeSettings({ values: { ...ALL_LOCAL, limits: { ...ALL_LOCAL.limits, offline: false } }, egress: nothing }));
  assert.deepEqual(texts(plain, 'settings-egress-title'), ['What leaves your Mac: nothing']);
  assert.deepEqual(texts(plain, 'egress-line'), nothing.lines);
});

test('the page never says that offline mode enforces anything', () => {
  const source = readFileSync(new URL('../settings.js', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /enforc/i);
  const { ui } = openPanel(makeSettings({ values: ALL_LOCAL, egress: OFFLINE_EGRESS }));
  for (const node of nodes(ui)) assert.doesNotMatch(node.textContent, /enforc/i);
});

test('the On this Mac preset sets offline mode and the talk model, unless a flag locks offline mode', () => {
  const { values, kept } = applyPreset(RECOMMENDED, ON_THIS_MAC, []);
  assert.equal(kept, 0);
  assert.equal(values.limits.offline, true);
  assert.deepEqual(values.roles.talk, role('local', 'qwen3:4b-instruct-2507'));
  assert.deepEqual(values.roles.voice, LOCAL_VOICE);
  assert.equal(matchingPreset(values, PRESETS), 'on_this_mac');
  assert.equal(matchingPreset({ ...values, limits: { ...values.limits, offline: false } }, PRESETS), null);
  // Back to a cloud preset: offline mode goes off with it.
  assert.equal(applyPreset(values, PRESETS[0], []).values.limits.offline, false);
  const lockedOffline = applyPreset(RECOMMENDED, ON_THIS_MAC, [{ field: 'limits.offline', flag: '--offline', saved: false }]);
  assert.deepEqual([lockedOffline.kept, lockedOffline.values.limits.offline], [1, false]);

  const { panel, ui } = openPanel();
  ui.settingsPresets.children.find((button) => button.textContent === 'On this Mac (offline)').click();
  assert.equal(panel.draft.limits.offline, true);
  assert.equal(byId(ui, 'set-limits-offline').checked, true);
  assert.ok(byId(ui, 'set-roles-talk-provider') !== null);
  assert.equal(ui.settingsPresetNote.textContent, ON_THIS_MAC.note);
});

test('the On this Mac preset leaves offline mode off when a flag keeps a role elsewhere', () => {
  const locked = [{ field: 'roles.voice.provider', flag: '--backend', saved: false }];
  const { values, kept } = applyPreset(RECOMMENDED, ON_THIS_MAC, locked);
  assert.equal(values.roles.voice.provider, RECOMMENDED.roles.voice.provider);
  assert.equal(values.limits.offline, false);
  assert.equal(kept, 2);
  assert.equal(offlineHeldBy(values, locked), '--backend');
  assert.equal(offlineHeldBy(applyPreset(RECOMMENDED, ON_THIS_MAC, []).values, []), null);

  const { panel, ui } = openPanel(makeSettings({ locked }));
  ui.settingsPresets.children.find((button) => button.textContent === 'On this Mac (offline)').click();
  assert.equal(panel.draft.limits.offline, false);
  assert.equal(
    ui.settingsPresetNote.textContent,
    `${ON_THIS_MAC.note} 2 settings kept: set at start by a flag. Offline mode stays off: it needs every role on this Mac, and --backend sets one at start.`,
  );
});

test('the On this Mac preset turns the internet for commands off with offline mode, and says so', () => {
  const network = withAccess({ write_roots: ['/Users/you/site'], worker_network: true });
  const { values, kept } = applyPreset(network, ON_THIS_MAC, []);
  assert.deepEqual([kept, values.limits.offline, values.access.worker_network], [0, true, false]);
  assert.deepEqual(values.access.write_roots, ['/Users/you/site']);
  // A cloud preset never turns it back on.
  assert.equal(applyPreset(values, PRESETS[0], []).values.access.worker_network, false);

  const { panel, ui } = openPanel(makeSettings({ values: network }));
  ui.settingsPresets.children.find((button) => button.textContent === 'On this Mac (offline)').click();
  assert.deepEqual([panel.draft.limits.offline, panel.draft.access.worker_network], [true, false]);
  assert.equal(byId(ui, 'set-access-worker_network').checked, false);
  assert.equal(
    ui.settingsPresetNote.textContent,
    `${ON_THIS_MAC.note} Commands may no longer use the internet: offline mode allows none.`,
  );
});

test('the On this Mac preset leaves offline mode off when a flag lets commands use the internet', () => {
  const network = withAccess({ write_roots: ['/Users/you/site'], worker_network: true });
  const locked = ['read_roots', 'write_roots', 'worker_network'].map((name) => ({ field: `access.${name}`, flag: '--worker-network', saved: false }));
  const { values, kept } = applyPreset(network, ON_THIS_MAC, locked);
  assert.deepEqual([kept, values.limits.offline, values.access.worker_network], [1, false, true]);
  assert.equal(networkHeldBy(values, locked), '--worker-network');
  assert.equal(networkHeldBy(withAccess({ worker_network: false }), locked), null);

  const { panel, ui } = openPanel(makeSettings({ values: network, locked }));
  ui.settingsPresets.children.find((button) => button.textContent === 'On this Mac (offline)').click();
  assert.deepEqual([panel.draft.limits.offline, panel.draft.access.worker_network], [false, true]);
  assert.equal(
    ui.settingsPresetNote.textContent,
    `${ON_THIS_MAC.note} 1 setting kept: set at start by a flag. `
      + 'Offline mode stays off: commands may not use the internet in offline mode, and --worker-network lets them at start.',
  );
});

test('the keys block says a role on this Mac needs no key', () => {
  assert.deepEqual(providerStatus(makeSettings({ missingKeys: ['openai', 'anthropic'] }), ALL_LOCAL), [
    { provider: 'local', label: 'On this Mac (Ollama, LM Studio)', text: 'On this Mac (Ollama, LM Studio): no key needed', level: 'ok' },
  ]);
  assert.equal(problemKey(makeSettings({ values: ALL_LOCAL, missingKeys: ['openai', 'anthropic'] })), '');
});
