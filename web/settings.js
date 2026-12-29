// The settings screen: what leaves this Mac, provider and model of each role, the voice name, the programs on
// this Mac that run local models, language, access and limits.
// Everything it shows comes from the brain's settings message (the values in force, the fields locked by
// start flags, the catalogue of providers and models, what runs now, what leaves this Mac); the page keeps no
// list of its own.
// Apply sends settings.apply. The brain checks the values, asks for a confirmation when the change widens
// access, and restarts with them; the page then reconnects by itself and gets the next settings message.

// The model and voice selects use this value for their "Other…" entry: no model id or voice name is empty.
const OTHER = '';
// The talk model answers only while the voice runs on this Mac.
const talkUsed = (values) => values.roles.voice.provider === 'local';
// Roles that only run with an access or limit switched on, or with the voice on this Mac (section "Keys needed for this setup").
const ROLE_NEEDS = Object.freeze({ control: (values) => values.access.control, summary: (values) => values.limits.memory, talk: talkUsed });
// Roles whose row and roles-line entry are shown only with these values; every other role is always shown.
const ROLE_SHOWN = Object.freeze({ talk: talkUsed });
const roleShown = (values, role) => ROLE_SHOWN[role]?.(values) ?? true;
// The provider of models served on this Mac: it needs no key.
const LOCAL = 'local';
const OFFLINE_LABEL = 'Offline: the brain connects to nothing outside this Mac';
const EGRESS_TITLE = 'What leaves your Mac';
const EGRESS_OFFLINE = ' (offline mode: the brain refuses other connections)';
const MISSING_TEXT = ' (missing: access off until the folder is back)';
const KEYS_TITLE = 'Keys needed for this setup';
const APPLY_BLOCKED_TEXT = Object.freeze({ sending: 'Applying…', restarting: 'Restarting Jarvis…' });
const LIVE_NOTE = 'Applying restarts Jarvis. The current conversation ends.';
// The control modes in order of reach, as access.control_mode lists them: the radio's label, and what the roles
// line adds after the control model (drive, the full reach, adds nothing). Off, control falls back to the first.
export const CONTROL_MODES = Object.freeze([
  { value: 'dry-run', label: 'Dry run: only show what it would do', roleNote: ' (dry run)' },
  { value: 'background', label: "Background: work in one app with Jarvis's own cursor", roleNote: ' (background)' },
  { value: 'drive', label: 'Drive: really click and type', roleNote: '' },
]);
export const LOST_DURING_RESTART_TEXT = 'Lost the connection while Jarvis restarted. Reload the page.';

/** The CONTROL_MODES entry of an access.control_mode value. */
function controlMode(value) {
  const mode = CONTROL_MODES.find((entry) => entry.value === value);
  if (mode === undefined) throw new Error(`unknown control mode ${value}`);
  return mode;
}

/** The element id of a field path: 'access.write_roots[2]' -> 'set-access-write_roots-2'. */
export function fieldId(path) {
  return `set-${path.replace(/\[(\d+)\]/g, '-$1').replaceAll('.', '-')}`;
}

/** The id of the error text under a field. */
function errorId(path) {
  return `err-${fieldId(path).slice('set-'.length)}`;
}

const choiceOf = (catalog, role, provider) => catalog.choices.find((c) => c.role === role && c.provider === provider);
const modelOf = (catalog, role, provider, id) => catalog.models.find((m) => m.role === role && m.provider === provider && m.id === id);
const modelsFor = (catalog, role, provider) => catalog.models.filter((m) => m.role === role && m.provider === provider);
// The readiness of a speech engine of the voice on this Mac, {engine, ready, reason}; undefined for any other model.
const engineOf = (catalog, role, provider, id) => (role === 'voice' && provider === LOCAL ? catalog.local.speech.find((s) => s.engine === id) : undefined);

/** The id of the model a provider change selects for (role, provider): the catalogue entry with default true. */
function defaultModel(catalog, role, provider) {
  const model = catalog.models.find((m) => m.role === role && m.provider === provider && m.default);
  if (model === undefined) throw new Error(`the catalogue has no default model for ${role} on ${provider}`);
  return model.id;
}

/**
 * Readiness per provider of the (role, provider) pairs, in catalogue provider order: the first choice of that
 * provider whose package is missing and the first whose key was not found (undefined when none).
 */
function readiness(catalog, pairs) {
  const out = [];
  for (const provider of catalog.providers) {
    const choices = pairs
      .filter(([, id]) => id === provider.id)
      .map(([role, id]) => choiceOf(catalog, role, id))
      .filter((choice) => choice !== undefined);
    if (choices.length === 0) continue;
    out.push({
      provider,
      noPackage: choices.find((choice) => !choice.package_installed),
      noKey: choices.find((choice) => !choice.credential_found),
    });
  }
  return out;
}

/** The (role, provider) pairs of the roles that run with these values. */
function usedPairs(values) {
  return Object.entries(values.roles)
    .filter(([role]) => ROLE_NEEDS[role]?.(values) ?? true)
    .map(([role, { provider }]) => [role, provider]);
}

/** The (role, provider) pairs of the running roles that are ready or unavailable. */
function runningPairs(settings) {
  return settings.running.filter((run) => run.state !== 'off' && run.provider !== undefined).map((run) => [run.role, run.provider]);
}

/** What one role runs, for the roles line. */
function runningText(settings, run) {
  if (run.state !== 'ready') return run.state;
  const { catalog } = settings;
  // A voice started with the fake backend has the provider "fake", which no catalogue entry names.
  const short = catalog.providers.find((p) => p.id === run.provider)?.short ?? run.provider;
  const model = run.model === undefined ? '' : ` ${modelOf(catalog, run.role, run.provider, run.model)?.label ?? run.model}`;
  const mode = run.role === 'control' ? controlMode(settings.values.access.control_mode).roleNote : '';
  return `${short}${model}${mode}`;
}

/** The active models and anything that needs fixing, in catalogue order. */
export function roleDetails(settings) {
  const parts = [];
  for (const role of settings.catalog.roles) {
    if (!roleShown(settings.values, role.id)) continue;
    const run = settings.running.find((entry) => entry.role === role.id);
    if (run !== undefined) parts.push([role.short, runningText(settings, run)]);
  }
  // One problem per provider, the worst one (a missing package before a key not found), as in the keys block.
  const issues = readiness(settings.catalog, runningPairs(settings));
  const problems = [
    ...issues.filter((issue) => issue.noPackage === undefined && issue.noKey !== undefined).map((issue) => `key not found: ${issue.provider.label}`),
    ...issues.filter((issue) => issue.noPackage !== undefined).map((issue) => `package missing: ${issue.provider.label}`),
  ];
  if (settings.running.some((run) => run.role === 'voice' && run.state === 'unavailable')) problems.push('Voice unavailable');
  const missing = settings.missing.length;
  if (missing > 0) problems.push(`${missing} ${missing === 1 ? 'folder' : 'folders'} missing`);
  return { parts, problems: [...new Set(problems)] };
}

export function rolesLine(settings) {
  const { parts, problems } = roleDetails(settings);
  return [parts.map((pair) => pair.join(': ')).join(' | '), ...problems].join(' · ');
}

/** Why the role in force cannot run, or what it runs without, from settings.running; null when nothing is said. */
export function runningNote(settings, role) {
  const run = settings.running.find((entry) => entry.role === role.id);
  if (run === undefined || run.reason === undefined || run.state === 'off') return null;
  return run.state === 'unavailable' ? `${role.label}: unavailable: ${run.reason}` : `Note: ${run.reason}`;
}

/** The one chip of a role row, {text, level}: unavailable, then not tested, then tested. */
export function chipFor(settings, draft, role) {
  const { provider, model } = draft.roles[role];
  const choice = choiceOf(settings.catalog, role, provider);
  if (choice !== undefined && !choice.available) {
    return { text: choice.reason === undefined ? 'not available' : `not available: ${choice.reason}`, level: 'warn' };
  }
  const entry = modelOf(settings.catalog, role, provider, model);
  if (entry === undefined || !entry.tested) return { text: 'not tested yet', level: 'muted' };
  return { text: entry.tested_note === undefined ? 'tested' : `tested: ${entry.tested_note}`, level: 'ok' };
}

/**
 * The keys block: one line per provider the draft uses, {provider, label, text, level}, with the worst state
 * over the draft's choices of that provider (a missing package before a key not found).
 */
export function providerStatus(settings, draft) {
  return readiness(settings.catalog, usedPairs(draft)).map(({ provider, noPackage, noKey }) => {
    const line = { provider: provider.id, label: provider.label };
    if (provider.id === LOCAL) return { ...line, text: `${provider.label}: no key needed`, level: 'ok' };
    if (noPackage !== undefined) return { ...line, text: `${provider.label}: package missing (pip install ${noPackage.package})`, level: 'warn' };
    if (noKey !== undefined) {
      const text = `${provider.label}: key not found (set ${noKey.credential_hint} where Jarvis is started: in the terminal, `
        + 'or in the Keys section of the desktop app; then restart Jarvis)';
      return { ...line, text, level: 'warn' };
    }
    return { ...line, text: `${provider.label}: ready`, level: 'ok' };
  });
}

/**
 * The text of a model option: its label, its hint, whether it is untested or unpriced, and for a speech
 * engine on this Mac whether it is ready (engine is its catalog.local.speech entry).
 */
export function modelOptionText(model, engine = undefined) {
  return [
    model.label,
    model.hint === undefined ? '' : ` (${model.hint})`,
    model.tested ? '' : ' (not tested yet)',
    model.priced ? '' : ' (not priced)',
    engine === undefined || engine.ready ? '' : ' (not ready)',
  ].join('');
}

/** The heading of the "What leaves your Mac" box, from the settings message's egress. */
export function egressHeading(egress) {
  if (!egress.nothing_leaves) return EGRESS_TITLE;
  return `${EGRESS_TITLE}: nothing${egress.offline ? EGRESS_OFFLINE : ''}`;
}

/** The lines that say what the model server on this Mac is, from catalog.local.server. */
export function serverStatusLines(server) {
  const host = new URL(server.url).host;
  const count = `${server.models.length} ${server.models.length === 1 ? 'model' : 'models'}`;
  let line;
  if (!server.reachable) line = server.reason ?? `No local server answers at ${host}.`;
  else if (server.kind === 'ollama') line = `Ollama${server.version === null ? '' : ` ${server.version}`} at ${host}: ${count}`;
  else if (server.kind === 'lmstudio') line = `LM Studio at ${host}: ${count}`;
  else line = `A server at ${host} (Jarvis cannot tell what it runs): ${count}`;
  if (server.refused.length === 0) return [line];
  return [line, `Refused (they run outside this Mac): ${server.refused.join(', ')}`];
}

/**
 * A preset applied to values: {values, kept}. A role whose locked field the preset would change is kept
 * whole, since a locked provider with the preset's model of another provider is not a valid choice; kept
 * counts the locked fields the preset would have changed. A role the preset leaves out stays as it is.
 * The preset also sets offline mode, unless a start flag locks it, or turning it on would not fit: offline mode
 * needs every role on this Mac, and a flag kept one elsewhere (offlineHeldBy names that flag), and it needs
 * commands without the internet, and a flag turned that on (networkHeldBy names that flag). When the preset
 * turns offline mode on, it turns the commands' internet off.
 */
export function applyPreset(values, preset, locked) {
  const lockedPaths = new Set(locked.map((lock) => lock.field));
  const next = structuredClone(values);
  let kept = 0;
  for (const [role, target] of Object.entries(preset.roles)) {
    const current = next.roles[role];
    const changed = Object.keys(target).filter((field) => target[field] !== current[field]);
    const lockedChanges = changed.filter((field) => lockedPaths.has(`roles.${role}.${field}`)).length;
    if (lockedChanges > 0) kept += lockedChanges;
    else next.roles[role] = { ...current, ...target };
  }
  if (preset.limits.offline !== next.limits.offline) {
    const fits = !preset.limits.offline || (
      Object.values(next.roles).every((fields) => fields.provider === 'local') && networkHeldBy(next, locked) === null
    );
    if (lockedPaths.has('limits.offline') || !fits) kept += 1;
    else {
      next.limits.offline = preset.limits.offline;
      // The brain refuses the internet for commands in offline mode.
      if (next.limits.offline) next.access.worker_network = false;
    }
  }
  return { values: next, kept };
}

/** The start flag that turned on the internet for commands of values, so offline mode cannot go on; null when none did. */
export function networkHeldBy(values, locked) {
  const lock = locked.find(({ field }) => field === 'access.worker_network');
  return lock !== undefined && values.access.worker_network ? lock.flag : null;
}

/** The start flag that keeps a role of values off this Mac, so offline mode cannot go on; null when none does. */
export function offlineHeldBy(values, locked) {
  const lock = locked.find(({ field }) => {
    const [top, role] = field.split('.');
    return top === 'roles' && values.roles[role] !== undefined && values.roles[role].provider !== 'local';
  });
  return lock === undefined ? null : lock.flag;
}

/**
 * The id of the first preset whose roles all equal the values (a role it leaves out is ignored) and whose
 * offline mode is the values' one, or null.
 */
export function matchingPreset(values, presets) {
  const match = presets.find((preset) => preset.limits.offline === values.limits.offline && Object.entries(preset.roles).every(
    ([role, target]) => Object.entries(target).every(([field, value]) => values.roles[role][field] === value),
  ));
  return match === undefined ? null : match.id;
}

/** Values with the dependent access fields made consistent: no mode or apps without control, no network without a write folder. */
export function normalizeDraft(values) {
  const next = structuredClone(values);
  const { access } = next;
  if (!access.control) {
    access.control_mode = CONTROL_MODES[0].value;
    access.control_allow_apps = [];
  }
  if (access.write_roots.length === 0) access.worker_network = false;
  return next;
}

/** Values with a role moved to provider: its model, and for the voice its voice name, become the provider's defaults. */
export function onProviderChange(values, catalog, role, provider) {
  const next = structuredClone(values);
  next.roles[role] = { ...next.roles[role], provider, model: defaultModel(catalog, role, provider) };
  if (role === 'voice') {
    const voice = catalog.voices.find((v) => v.provider === provider && v.default);
    if (voice === undefined) throw new Error(`the catalogue has no default voice for ${provider}`);
    next.roles.voice.voice = voice.id;
  }
  return next;
}

/** The question shown before a change the brain wants confirmed. */
export function confirmText(lines) {
  return `Apply these settings?\n\n${lines.map((line) => `- ${line}`).join('\n')}`;
}

/** '' when nothing needs fixing; else a key that names each problem, so the panel opens once per new problem. */
export function problemKey(settings) {
  const parts = [];
  for (const { provider, noPackage, noKey } of readiness(settings.catalog, runningPairs(settings))) {
    if (noPackage !== undefined) parts.push(`package:${provider.id}`);
    if (noKey !== undefined) parts.push(`key:${provider.id}`);
  }
  for (const run of settings.running) if (run.state === 'unavailable') parts.push(`unavailable:${run.role}`);
  for (const path of settings.missing) parts.push(`missing:${path}`);
  return parts.join(' ');
}

/** Whether two JSON values are equal. */
function sameValue(a, b) {
  if (a === b) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null || Array.isArray(a) !== Array.isArray(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every((key) => key in b && sameValue(a[key], b[key]));
}

const readPath = (values, path) => path.split('.').reduce((node, key) => node[key], values);

function writePath(values, path, value) {
  const keys = path.split('.');
  const last = keys.pop();
  keys.reduce((node, key) => node[key], values)[last] = value;
}

/** A saved value as the lock note shows it. */
function savedText(saved) {
  if (Array.isArray(saved)) return saved.length === 0 ? 'none' : saved.join(', ');
  if (typeof saved === 'boolean') return saved ? 'on' : 'off';
  return String(saved);
}

/** The notes under a field fixed by a start flag. */
function lockNotes(lock) {
  const notes = [element('p', { className: 'lock-note', textContent: `Set at start by ${lock.flag}. Restart Jarvis without ${lock.flag} to change this here.` })];
  if ('saved' in lock) {
    notes.push(element('p', { className: 'lock-note', textContent: `Saved value, used when Jarvis starts without ${lock.flag}: ${savedText(lock.saved)}` }));
  }
  return notes;
}

function element(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children);
  return node;
}

function textButton(text, className = '') {
  return element('button', { type: 'button', className, textContent: text });
}

function selectElement(options, selected) {
  const select = element('select');
  for (const { value, text, disabled = false } of options) {
    select.append(element('option', { value, textContent: text, disabled, selected: value === selected }));
  }
  select.value = selected;
  return select;
}

function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

/**
 * The settings section of the page, drawn from the brain's settings message. The draft is the values being
 * edited; Apply sends it whole. Every text goes in with textContent, since paths and model ids are typed.
 */
export class SettingsPanel {
  /**
   * ui holds the panel's elements (see main.js). send(message) says whether it went out; isLive says whether a
   * live session was requested; onRestarting runs when the brain accepted the values and restarts; notify
   * shows a line where the user sees it with the panel closed.
   */
  constructor(ui, { isConnected, isLive, send, onRestarting, notify }) {
    this.ui = ui;
    this.isConnected = isConnected;
    this.isLive = isLive;
    this.send = send;
    this.onRestarting = onRestarting;
    this.notify = notify;
    // The last settings message, or null before the first one.
    this.current = null;
    this.draft = null;
    this.open = false;
    // idle; sending: a settings.apply waits for its answer; restarting: the brain restarts with the new values.
    this.phase = 'idle';
    this.sent = null;
    // field path -> message, from an invalid answer.
    this.errors = new Map();
    this.problems = '';
    this.status = '';
    this.presetNote = null;
    // Model and voice paths whose select shows its "Other…" entry while the typed id is still empty.
    this.other = new Set();
    // The text typed in each folder input and not added yet, by list path.
    this.newRoots = new Map();
    this.autoOpened = new Set();
    // Filled by draw(): [control, disabledWhen] pairs, field path -> {element, inMore}, id -> control.
    this.controls = [];
    this.fields = new Map();
    this.byId = new Map();
    this.presetButtons = new Map();
    this.bodies = new Map();
    this.focusNext = null;
  }

  get busy() {
    return this.phase !== 'idle';
  }

  /** Whether the draft differs from the values of settings (default: the values in force). */
  isDirty(settings = this.current) {
    return settings !== null && this.draft !== null && !sameValue(normalizeDraft(this.draft), settings.values);
  }

  /** Why Apply cannot be pressed now, or null. */
  get blockedReason() {
    if (this.phase !== 'idle') return APPLY_BLOCKED_TEXT[this.phase];
    if (!this.isConnected() || this.current === null) return 'Not connected.';
    if (!this.isDirty()) return 'No changes.';
    if (Object.entries(this.draft.roles).some(([role, fields]) => roleShown(this.draft, role) && fields.model === OTHER)) return 'Type a model id.';
    if (this.draft.roles.voice.voice === OTHER) return 'Type a voice name.';
    return null;
  }

  // ---- brain messages and the connection ----

  /** A settings message: after every welcome, and with last_apply after an Apply restart. */
  onSettings(message) {
    const previous = this.current;
    this.current = message;
    let applied = false;
    if (this.phase === 'restarting') {
      this.phase = 'idle';
      this.resetDraft();
      const outcome = message.last_apply;
      this.status = outcome?.message ?? '';
      // The panel closes on success, so the outcome is also shown where the user sees it.
      applied = outcome?.ok === true;
      if (applied) {
        this.notify(outcome.message);
        this.open = false;
      }
    } else if (this.phase === 'idle' && (previous === null || previous.revision !== message.revision || !this.isDirty(previous))) {
      this.resetDraft();
    }
    const accessLocked = message.locked.some((lock) => lock.field.startsWith('access.'));
    if (message.missing.length > 0 || accessLocked) this.ui.settingsMore.open = true;
    this.draw();
    if (applied) this.ui.settingsButton.focus();
    const key = problemKey(message);
    // The test voice needs no account. Keep optional provider warnings in Session details.
    const practice = message.running.some((run) => run.role === 'voice' && run.provider === 'fake' && run.state === 'ready');
    if ((!practice || message.missing.length) && key !== '' && !this.autoOpened.has(key)) {
      this.autoOpened.add(key);
      this.open = true;
      this.render();
      this.ui.settingsTitle.focus();
    }
  }

  /** settings.result: the answer to the settings.apply that waits. */
  onResult(message) {
    if (this.phase !== 'sending') {
      console.info(`settings.result "${message.status}" ignored: no settings.apply is waiting`);
      return;
    }
    switch (message.status) {
      case 'invalid':
        this.phase = 'idle';
        this.sent = null;
        this.status = '';
        this.showErrors(message.errors ?? []);
        return;
      case 'busy':
      case 'stale':
        this.phase = 'idle';
        this.status = '';
        this.problems = message.reason ?? '';
        break;
      case 'unchanged':
        this.phase = 'idle';
        this.status = 'Nothing changed.';
        break;
      case 'confirm':
        this.onConfirm(message);
        return;
      case 'restarting':
        this.phase = 'restarting';
        this.status = 'Restarting Jarvis with the new settings…';
        this.onRestarting();
        break;
      default:
        console.info(`settings.result "${message.status}" is not handled by this client`);
        this.phase = 'idle';
        this.status = '';
    }
    this.sent = null;
    this.render();
  }

  /** The brain refused the settings.apply with an error message (a control job runs, or the message was not valid). */
  onRefused(text) {
    if (this.phase !== 'sending') return;
    this.phase = 'idle';
    this.sent = null;
    this.status = '';
    this.problems = text;
    this.render();
  }

  /** A new welcome: an answer to a settings.apply sent on the old socket can no longer arrive. */
  onWelcome() {
    if (this.phase !== 'sending') return;
    this.phase = 'idle';
    this.sent = null;
    this.render();
  }

  onSocketLost() {
    this.onWelcome();
  }

  /** The connection is gone for good. */
  onLinkFailed() {
    if (this.phase !== 'restarting') return;
    this.phase = 'idle';
    this.status = LOST_DURING_RESTART_TEXT;
    this.render();
  }

  // ---- user actions ----

  toggle() {
    this.open = !this.open;
    this.render();
    (this.open ? this.ui.settingsTitle : this.ui.settingsButton).focus();
  }

  cancel() {
    if (this.busy) return;
    if (this.current !== null) this.resetDraft();
    this.open = false;
    this.draw();
    this.ui.settingsButton.focus();
  }

  apply() {
    if (this.blockedReason !== null) return;
    const message = { type: 'settings.apply', base_revision: this.current.revision, values: normalizeDraft(this.draft), confirmed: false };
    if (!this.send(message)) return;
    this.sent = message;
    this.phase = 'sending';
    this.errors.clear();
    this.problems = '';
    this.status = 'Applying…';
    this.draw();
  }

  /** confirm: the user reads the brain's lines; yes sends the same values again, with the answer's confirm_id. */
  onConfirm({ lines = [], confirm_id: confirmId }) {
    if (window.confirm(confirmText(lines))) {
      const message = { ...this.sent, confirmed: true, confirm_id: confirmId };
      if (this.send(message)) {
        this.sent = message;
        return;
      }
    }
    this.phase = 'idle';
    this.sent = null;
    this.status = 'Not applied.';
    this.render();
  }

  choosePreset(preset) {
    const { locked } = this.current;
    const { values, kept } = applyPreset(this.draft, preset, locked);
    const networkOff = this.draft.access.worker_network && !values.access.worker_network;
    this.draft = values;
    this.other.clear();
    let keptText = kept === 0 ? '' : ` ${kept} ${kept === 1 ? 'setting' : 'settings'} kept: set at start by a flag.`;
    if (preset.limits.offline && !values.limits.offline) {
      const roleFlag = offlineHeldBy(values, locked);
      const networkFlag = networkHeldBy(values, locked);
      if (roleFlag !== null) keptText += ` Offline mode stays off: it needs every role on this Mac, and ${roleFlag} sets one at start.`;
      else if (networkFlag !== null) {
        keptText += ` Offline mode stays off: commands may not use the internet in offline mode, and ${networkFlag} lets them at start.`;
      }
    }
    if (networkOff) keptText += ' Commands may no longer use the internet: offline mode allows none.';
    this.presetNote = `${preset.note}${keptText}`;
    this.draw();
  }

  /** After an edit: a structural one redraws the fields, a typed character only updates the state. */
  edited({ redraw = true } = {}) {
    this.presetNote = null;
    if (!redraw) {
      this.render();
      return;
    }
    this.draft = normalizeDraft(this.draft);
    this.draw();
  }

  resetDraft() {
    this.draft = structuredClone(this.current.values);
    this.errors.clear();
    this.other.clear();
    this.newRoots.clear();
    this.problems = '';
    this.presetNote = null;
  }

  /**
   * invalid: mark each field the brain named, with every message the brain sent for it; fields the page does
   * not show are listed as text.
   */
  showErrors(errors) {
    this.errors.clear();
    const unlisted = [];
    for (const { field, message } of errors) {
      if (this.fields.has(field)) this.errors.set(field, this.errors.has(field) ? `${this.errors.get(field)}; ${message}` : message);
      else unlisted.push(field === '' ? message : `${field}: ${message}`);
    }
    const count = errors.length;
    this.problems = [`${count} ${count === 1 ? 'problem' : 'problems'}: fix the fields marked below.`, ...unlisted].join(' ');
    this.draw();
    const marked = [...this.fields].filter(([path]) => this.errors.has(path));
    if (marked.some(([, field]) => field.inMore)) this.ui.settingsMore.open = true;
    marked[0]?.[1].element.focus();
  }

  // ---- drawing ----

  /** Rebuild the presets, the keys block and every field from the draft, then render. */
  draw() {
    if (this.current === null) {
      this.render();
      return;
    }
    const activeId = globalThis.document?.activeElement?.id;
    this.controls = [];
    this.fields.clear();
    this.byId.clear();
    this.drawPresets();
    this.drawKeys();
    this.body(this.ui.settingsRoles).replaceChildren(...this.roleRows(), this.localSection());
    this.body(this.ui.settingsAccess).replaceChildren(...this.accessFields());
    this.body(this.ui.settingsLimits).replaceChildren(...this.limitFields());
    this.render();
    // A redraw replaces the controls; the one that had the focus gets it back.
    const target = this.focusNext ?? activeId;
    this.focusNext = null;
    if (target !== undefined && target !== null) this.byId.get(target)?.focus();
  }

  /** The element inside a fieldset that holds its drawn fields, after the static legend. */
  body(fieldset) {
    let body = this.bodies.get(fieldset);
    if (body === undefined) {
      body = element('div', { className: 'settings-fields' });
      fieldset.append(body);
      this.bodies.set(fieldset, body);
    }
    return body;
  }

  /** What leaves this Mac with the values in force, in the brain's words. */
  egressBox() {
    const { egress } = this.current;
    const box = element(
      'section', { className: 'settings-egress', id: 'settings-egress' },
      element('h3', { className: 'settings-egress-title', id: 'settings-egress-title', textContent: egressHeading(egress) }),
      ...egress.lines.map((line) => element('p', { className: 'egress-line', textContent: line })),
    );
    box.setAttribute('aria-labelledby', 'settings-egress-title');
    return box;
  }

  drawPresets() {
    this.presetButtons.clear();
    const buttons = this.current.catalog.presets.map((preset) => {
      const button = textButton(preset.label, preset.id === 'recommended' ? 'settings-preset recommended' : 'settings-preset');
      button.title = preset.note;
      button.addEventListener('click', () => this.choosePreset(preset));
      this.presetButtons.set(preset.id, button);
      this.controls.push([button, () => false]);
      return button;
    });
    this.ui.settingsPresets.replaceChildren(...buttons);
  }

  drawKeys() {
    const lines = providerStatus(this.current, this.draft).map(({ provider, text, level }) => {
      const line = element('p', { className: 'key-line', textContent: text });
      line.dataset.provider = provider;
      line.dataset.level = level;
      return line;
    });
    // What leaves this Mac comes first: it is what the user agrees to with these settings.
    this.ui.settingsKeys.replaceChildren(this.egressBox(), element('h3', { className: 'settings-keys-title', textContent: KEYS_TITLE }), ...lines);
  }

  lockOf(path) {
    return this.current.locked.find((lock) => lock.field === path);
  }

  /** Register a control for a field: its id, its error, its lock notes and when it is disabled. Returns the notes. */
  track(path, control, { inMore, disabledWhen = () => false }) {
    if (!control.id) control.id = fieldId(path);
    this.fields.set(path, { element: control, inMore });
    this.byId.set(control.id, control);
    const lock = this.lockOf(path);
    this.controls.push([control, () => lock !== undefined || disabledWhen()]);
    return [...(lock === undefined ? [] : lockNotes(lock)), ...this.errorFor(path, control)];
  }

  /** The error text of a field, when the brain named it, linked to the control. */
  errorFor(path, control) {
    const message = this.errors.get(path);
    if (message === undefined) return [];
    const id = errorId(path);
    const described = control.getAttribute('aria-describedby');
    control.setAttribute('aria-invalid', 'true');
    control.setAttribute('aria-describedby', described === null ? id : `${described} ${id}`);
    return [element('p', { className: 'field-error', id, textContent: message })];
  }

  /** Register a control that is not itself a field (a list's buttons, a select beside a typed id): its id and disabled state. */
  trackControl(control, disabledWhen) {
    this.byId.set(control.id, control);
    this.controls.push([control, disabledWhen]);
  }

  /** A field: label, control, then extra nodes, notes and the error. */
  field(path, label, control, { inMore, disabledWhen, extra = [], labelAfter = false, className = 'settings-field' }) {
    const notes = this.track(path, control, { inMore, disabledWhen });
    const labelNode = element('label', { htmlFor: control.id, textContent: label });
    const head = labelAfter ? [control, labelNode] : [labelNode, control];
    return element('div', { className }, ...head, ...extra, ...notes);
  }

  roleRows() {
    const { catalog } = this.current;
    return catalog.roles.filter((role) => role.id in this.draft.roles && roleShown(this.draft, role.id)).map((role) => {
      const row = element('div', { className: 'settings-role' });
      row.dataset.role = role.id;
      row.append(this.providerField(role), this.modelField(role));
      if (role.id === 'voice') row.append(this.voiceField());
      const chip = chipFor(this.current, this.draft, role.id);
      const chipNode = element('span', { className: 'chip', textContent: chip.text });
      chipNode.dataset.level = chip.level;
      row.append(chipNode);
      const note = runningNote(this.current, role);
      if (note !== null) row.append(element('p', { className: 'settings-note running-note', textContent: note }));
      return row;
    });
  }

  providerField(role) {
    const { catalog } = this.current;
    const path = `roles.${role.id}.provider`;
    const options = catalog.providers.flatMap((provider) => {
      const choice = choiceOf(catalog, role.id, provider.id);
      if (choice === undefined) return [];
      return [{ value: provider.id, text: choice.available ? provider.label : `${provider.label} (not available)`, disabled: !choice.available }];
    });
    const select = selectElement(options, this.draft.roles[role.id].provider);
    select.addEventListener('change', () => {
      this.draft = onProviderChange(this.draft, catalog, role.id, select.value);
      this.other.delete(`roles.${role.id}.model`);
      this.other.delete(`roles.${role.id}.voice`);
      this.edited();
    });
    // What to know about this provider in this role, such as how well small local models do it.
    const note = choiceOf(catalog, role.id, this.draft.roles[role.id].provider)?.note;
    const extra = note === undefined ? [] : [element('p', { className: 'settings-note choice-note', textContent: note })];
    return this.field(path, role.label, select, { inMore: false, extra });
  }

  modelField(role) {
    const { catalog } = this.current;
    const path = `roles.${role.id}.model`;
    const { provider, model } = this.draft.roles[role.id];
    const curated = modelsFor(catalog, role.id, provider);
    const choice = choiceOf(catalog, role.id, provider);
    const other = this.other.has(path) || !curated.some((entry) => entry.id === model);
    const options = curated.map((entry) => ({ value: entry.id, text: modelOptionText(entry, engineOf(catalog, role.id, provider, entry.id)) }));
    if (choice?.other_model) options.push({ value: OTHER, text: 'Other model…' });
    const select = selectElement(options, other ? OTHER : model);
    select.id = fieldId(path);
    select.addEventListener('change', () => {
      if (select.value === OTHER) this.other.add(path);
      else this.other.delete(path);
      this.draft.roles[role.id].model = select.value;
      this.edited();
    });
    if (!other) {
      // A speech engine on this Mac that cannot run yet says why under the select.
      const engine = engineOf(catalog, role.id, provider, model);
      const extra = engine === undefined || engine.ready ? [] : [element('p', { className: 'settings-note engine-note', textContent: `Not ready: ${engine.reason}` })];
      return this.field(path, `${role.short} model`, select, { inMore: false, extra });
    }
    // "Other model…": the typed id is the field; the select only leads back to the list.
    this.trackControl(select, () => this.lockOf(path) !== undefined);
    const input = element('input', {
      type: 'text', id: `${fieldId(path)}-other`, maxLength: 128, placeholder: 'model id', autocomplete: 'off', spellcheck: false, value: model,
    });
    input.addEventListener('input', () => {
      this.draft.roles[role.id].model = input.value;
      this.edited({ redraw: false });
    });
    const note = element('p', {
      className: 'settings-note',
      id: `${input.id}-note`,
      textContent: `A model id, for example ${defaultModel(catalog, role.id, provider)}. Keys never go here. `
        + 'A model outside this list may have no price; its calls are then not counted in the spending caps.',
    });
    input.setAttribute('aria-describedby', note.id);
    const notes = this.track(path, input, { inMore: false });
    return element(
      'div', { className: 'settings-field' },
      element('label', { htmlFor: select.id, textContent: `${role.short} model` }), select,
      element('label', { htmlFor: input.id, textContent: `${role.short} model id` }), input, note, ...notes,
    );
  }

  voiceField() {
    const { catalog } = this.current;
    const path = 'roles.voice.voice';
    const { provider, voice } = this.draft.roles.voice;
    const voices = catalog.voices.filter((entry) => entry.provider === provider);
    const other = this.other.has(path) || !voices.some((entry) => entry.id === voice);
    const select = selectElement([...voices.map((entry) => ({ value: entry.id, text: entry.id })), { value: OTHER, text: 'Other voice…' }], other ? OTHER : voice);
    select.id = fieldId(path);
    select.addEventListener('change', () => {
      if (select.value === OTHER) this.other.add(path);
      else this.other.delete(path);
      this.draft.roles.voice.voice = select.value;
      this.edited();
    });
    if (!other) return this.field(path, 'Voice name', select, { inMore: false });
    this.trackControl(select, () => this.lockOf(path) !== undefined);
    const input = element('input', { type: 'text', id: `${fieldId(path)}-other`, maxLength: 64, autocomplete: 'off', spellcheck: false, value: voice });
    input.addEventListener('input', () => {
      this.draft.roles.voice.voice = input.value;
      this.edited({ redraw: false });
    });
    const notes = this.track(path, input, { inMore: false });
    return element(
      'div', { className: 'settings-field' },
      element('label', { htmlFor: select.id, textContent: 'Voice name' }), select,
      element('label', { htmlFor: input.id, textContent: 'Other voice name' }), input, ...notes,
    );
  }

  accessFields() {
    const noWriteRoot = () => this.draft.access.write_roots.length === 0;
    const controlOff = () => !this.draft.access.control;
    const fields = [
      this.rootList('access.read_roots', 'Folders Jarvis may read', 'Add a folder Jarvis may read'),
      this.rootList('access.write_roots', 'Folders Jarvis may change', 'Add a folder Jarvis may change'),
      this.checkbox('access.worker_network', 'Commands may use the internet', {
        disabledWhen: noWriteRoot,
        extra: noWriteRoot() ? [element('p', { className: 'settings-note', textContent: 'Needs a folder Jarvis may change.' })] : [],
      }),
      this.checkbox('access.control', 'Allow control jobs'),
      this.modeRadios(controlOff),
    ];
    if (this.draft.access.control) fields.push(this.appList());
    return fields;
  }

  /** A folder list: one row per folder with Remove, then an input and Add (Enter in the input adds too). */
  rootList(path, label, addLabel) {
    const key = path.slice('access.'.length);
    const id = fieldId(path);
    const locked = () => this.lockOf(path) !== undefined;
    const missing = this.missingRoots(path);
    const list = element('ul', { className: 'settings-roots', id });
    list.setAttribute('aria-labelledby', `${id}-label`);
    this.draft.access[key].forEach((root, index) => {
      const entryPath = `${path}[${index}]`;
      const text = element('span', { className: 'root-path', id: fieldId(entryPath), textContent: missing.has(root) ? `${root}${MISSING_TEXT}` : root });
      this.fields.set(entryPath, { element: text, inMore: true });
      const error = this.errorFor(entryPath, text);
      if (error.length > 0) text.tabIndex = -1;
      const remove = textButton('Remove', 'root-remove');
      remove.id = `${text.id}-remove`;
      remove.setAttribute('aria-describedby', text.id);
      remove.addEventListener('click', () => {
        this.draft.access[key].splice(index, 1);
        this.focusNext = `${id}-new`;
        this.edited();
      });
      this.trackControl(remove, locked);
      list.append(element('li', {}, text, remove, ...error));
    });
    const input = element('input', { type: 'text', id: `${id}-new`, maxLength: 4096, autocomplete: 'off', spellcheck: false, value: this.newRoots.get(path) ?? '' });
    const add = textButton('Add', 'root-add');
    add.id = `${id}-add`;
    const addRoot = () => {
      const root = input.value.trim();
      if (root === '') return;
      this.draft.access[key].push(root);
      this.newRoots.delete(path);
      this.edited();
    };
    input.addEventListener('input', () => this.newRoots.set(path, input.value));
    input.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      addRoot();
    });
    add.addEventListener('click', addRoot);
    this.trackControl(add, locked);
    // The list's own errors and lock go with the input that adds to it.
    const notes = this.track(path, input, { inMore: true });
    return element(
      'div', { className: 'settings-field settings-list' },
      element('p', { className: 'settings-list-label', id: `${id}-label`, textContent: label }),
      list,
      element('div', { className: 'settings-add' }, element('label', { htmlFor: input.id, textContent: addLabel }), input, add),
      ...notes,
    );
  }

  /** The folder values of the in-force settings that the brain listed as missing, for one list path. */
  missingRoots(path) {
    const roots = readPath(this.current.values, path);
    const prefix = `${path}[`;
    return new Set(this.current.missing.filter((entry) => entry.startsWith(prefix)).map((entry) => roots[Number(entry.slice(prefix.length, -1))]));
  }

  checkbox(path, label, { disabledWhen, extra = [], inMore = true } = {}) {
    const input = element('input', { type: 'checkbox', checked: readPath(this.draft, path) });
    input.addEventListener('change', () => {
      writePath(this.draft, path, input.checked);
      this.edited();
    });
    return this.field(path, label, input, { inMore, disabledWhen, extra, labelAfter: true, className: 'settings-field settings-check' });
  }

  /** One radio per control mode; the checked radio carries the field's lock notes and error. */
  modeRadios(controlOff) {
    const path = 'access.control_mode';
    const current = this.draft.access.control_mode;
    const rows = [];
    let notes = [];
    for (const { value, label } of CONTROL_MODES) {
      const radio = element('input', { type: 'radio', name: fieldId(path), id: `${fieldId(path)}-${value}`, value, checked: value === current });
      radio.addEventListener('change', () => {
        if (!radio.checked) return;
        this.draft.access.control_mode = value;
        this.edited();
      });
      if (value === current) notes = this.track(path, radio, { inMore: true, disabledWhen: controlOff });
      else this.trackControl(radio, () => this.lockOf(path) !== undefined || controlOff());
      rows.push(element('div', { className: 'settings-radio' }, radio, element('label', { htmlFor: radio.id, textContent: label })));
    }
    return element('div', { className: 'settings-field settings-radios' }, ...rows, ...notes);
  }

  /** The apps control jobs may use, from catalog.control_apps; drawn only while the draft has control on. */
  appList() {
    const path = 'access.control_allow_apps';
    const allowed = this.draft.access.control_allow_apps;
    const lock = this.lockOf(path);
    const group = element('fieldset', { className: 'settings-apps' }, element('legend', { textContent: 'Apps control jobs may use (normally blocked)' }));
    this.current.catalog.control_apps.forEach((app, index) => {
      const box = element('input', { type: 'checkbox', id: `${fieldId(path)}-${index}`, checked: allowed.includes(app.id) });
      box.addEventListener('change', () => {
        const apps = this.draft.access.control_allow_apps.filter((id) => id !== app.id);
        if (box.checked) apps.push(app.id);
        this.draft.access.control_allow_apps = apps;
        this.edited();
      });
      this.trackControl(box, () => lock !== undefined);
      // An error on an entry of the list names its place in the draft, not in the catalogue.
      const entry = allowed.indexOf(app.id);
      const error = entry === -1 ? [] : this.errorFor(`${path}[${entry}]`, box);
      if (entry !== -1) this.fields.set(`${path}[${entry}]`, { element: box, inMore: true });
      group.append(element('div', { className: 'settings-check' }, box, element('label', { htmlFor: box.id, textContent: app.name }), ...error));
    });
    if (lock !== undefined) group.append(...lockNotes(lock));
    return group;
  }

  limitFields() {
    return [
      this.textField('language', 'Language (for example en-US)', 35),
      this.numberField('limits.cap_hour_usd', 'Spending cap per hour, USD (0 = no limit)', 1000),
      this.numberField('limits.cap_day_usd', 'Spending cap per day, USD (0 = no limit)', 10000),
      this.numberField('limits.standby_after_s', 'Sleep after this many quiet seconds (0 = never)', 86400),
      this.checkbox('limits.wake_on_voice', 'Wake when I speak'),
      this.checkbox('limits.memory', 'Memory (remember facts and summaries)'),
    ];
  }

  /**
   * The section "On this Mac": what the model server on this Mac is, offline mode, and where Jarvis finds the
   * programs on this Mac that run the local roles.
   */
  localSection() {
    const status = serverStatusLines(this.current.catalog.local.server)
      .map((text) => element('p', { className: 'settings-note local-status', textContent: text }));
    return element(
      'fieldset', { className: 'settings-local' },
      element('legend', { textContent: 'On this Mac' }),
      ...status,
      this.checkbox('limits.offline', OFFLINE_LABEL, { inMore: false }),
      this.textField('local.server_url', 'Model server address (Ollama or LM Studio)', 300, { inMore: false }),
      this.textField('local.stt_url', 'Speech-to-text server address', 300, { inMore: false }),
      this.textField('local.stt_model', "Speech-to-text model: a Hugging Face id already downloaded, or a folder (empty: the engine's default)", 4096, { inMore: false }),
      this.textField('local.speech_helper', 'Apple speech helper: its full path (empty: none)', 4096, { inMore: false }),
      this.numberField('local.speech_rate', "Speech rate in words per minute (0 = the system's rate)", 360, { inMore: false, step: '1' }),
    );
  }

  textField(path, label, maxLength, { inMore = true } = {}) {
    const input = element('input', { type: 'text', maxLength, autocomplete: 'off', spellcheck: false, value: readPath(this.draft, path) });
    input.addEventListener('input', () => {
      writePath(this.draft, path, input.value);
      this.edited({ redraw: false });
    });
    return this.field(path, label, input, { inMore });
  }

  /** A number field: the draft takes each finite number typed; leaving the field shows the draft's number again. */
  numberField(path, label, max, { inMore = true, step = 'any' } = {}) {
    const input = element('input', { type: 'number', min: '0', max: String(max), step, value: String(readPath(this.draft, path)) });
    input.addEventListener('input', () => {
      const value = input.value.trim() === '' ? NaN : Number(input.value);
      if (!Number.isFinite(value)) return;
      writePath(this.draft, path, value);
      this.edited({ redraw: false });
    });
    input.addEventListener('change', () => this.edited());
    return this.field(path, label, input, { inMore });
  }

  /** Update texts and states; the fields themselves are drawn by draw(). */
  render() {
    const ui = this.ui;
    setText(ui.settingsButton, this.open ? 'Hide settings' : 'Settings');
    ui.settingsButton.setAttribute('aria-expanded', String(this.open));
    ui.settingsPanel.hidden = !this.open;
    const settings = this.current;
    setText(ui.settingsFile, settings === null ? '' : settings.revision === 0 ? 'Not saved yet: defaults' : `Saved in ${settings.file} · revision ${settings.revision}`);
    for (const [control, disabledWhen] of this.controls) control.disabled = this.busy || disabledWhen();
    if (settings !== null) {
      const matching = matchingPreset(this.draft, settings.catalog.presets);
      for (const [id, button] of this.presetButtons) button.setAttribute('aria-pressed', String(id === matching));
      const note = this.presetNote ?? (matching === null ? 'Custom' : settings.catalog.presets.find((preset) => preset.id === matching).note);
      setText(ui.settingsPresetNote, note);
    }
    ui.settingsProblems.hidden = this.problems === '';
    setText(ui.settingsProblems, this.problems);
    const blocked = this.blockedReason;
    ui.settingsApply.disabled = blocked !== null;
    ui.settingsCancel.disabled = this.busy;
    setText(ui.settingsApplyNote, blocked ?? (this.isLive() ? LIVE_NOTE : ''));
    setText(ui.settingsStatus, this.status);
  }
}
