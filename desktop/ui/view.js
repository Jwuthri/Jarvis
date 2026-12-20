// Draws the core's view. It only reads the view object and the page's elements: no state of its own
// beyond what is needed not to rebuild lists that did not change. Every text from the brain goes in
// with textContent, because goals, notes, transcripts and memory facts can hold file or screen text.

export function elements(doc = document) {
  const $ = (id) => doc.getElementById(id);
  return {
    badge: $('badge'), micLight: $('mic-light'), start: $('start'), mic: $('mic'), echo: $('echo'), interrupt: $('interrupt'),
    share: $('share'), sharingChip: $('sharing-chip'),
    camera: $('camera'), cameraChip: $('camera-chip'), cost: $('cost'), wake: $('wake'), resume: $('resume'), halt: $('halt'),
    controlBanner: $('control-banner'), notice: $('notice'), noticeText: $('notice-text'), noticeClose: $('notice-close'),
    linkActions: $('link-actions'), linkText: $('link-text'), reconnect: $('reconnect'), restart: $('restart'),
    cards: $('cards'), transcriptPanel: $('transcript-panel'), transcript: $('transcript'), toolStatus: $('tool-status'),
    textForm: $('text-form'), textInput: $('text-input'), textSend: $('text-send'),
    job: $('job'), jobState: $('job-state'), jobGoal: $('job-goal'), jobAccess: $('job-access'), jobApp: $('job-app'), jobMeta: $('job-meta'),
    jobNotes: $('job-notes'), jobResult: $('job-result'), jobUndone: $('job-undone'), jobStop: $('job-stop'), jobUndo: $('job-undo'), jobDismiss: $('job-dismiss'),
    control: $('control'), controlBusy: $('control-busy'), controlError: $('control-error'),
    approvalsPanel: $('approvals-panel'), approvals: $('approvals'),
    memoryToggle: $('memory-toggle'), memory: $('memory'), memoryStatus: $('memory-status'), memoryList: $('memory-list'),
    keysToggle: $('keys-toggle'), keys: $('keys'), keysList: $('keys-list'), keysError: $('keys-error'), keysRestart: $('keys-restart'),
    cameraPanel: $('camera-panel'), cameraPreview: $('camera-preview'), stats: $('stats'),
    ask: $('ask'), askText: $('ask-text'), askYes: $('ask-yes'), askNo: $('ask-no'),
  };
}

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

function show(element, visible) {
  element.hidden = !visible;
}

function button(element, { label, enabled }) {
  setText(element, label);
  element.disabled = !enabled;
}

/** The view's lists are compared as JSON so an unchanged list keeps its elements (and its focus). */
function changed(cache, key, value) {
  const json = JSON.stringify(value);
  if (cache[key] === json) return false;
  cache[key] = json;
  return true;
}

const LINE_WHO = { user: 'you', model: 'jarvis', typed: 'you (typed)', system: 'note' };

function lineElement(doc, line) {
  const item = doc.createElement('li');
  item.className = `line ${line.role}`;
  const who = doc.createElement('span');
  who.className = 'who';
  who.textContent = LINE_WHO[line.role];
  const body = doc.createElement('span');
  body.className = 'text';
  const speaking = line.role === 'model' && !line.final && !line.cut;
  const empty = line.role === 'user' && line.final && line.text.trim() === '';
  const mark = (className, text) => {
    const span = doc.createElement('span');
    span.className = className;
    span.textContent = text;
    return span;
  };
  if (line.cut) body.append(...(line.text === '' ? [] : [line.text, ' ']), mark('cut-mark', '(interrupted)'));
  else if (speaking) body.append(...(line.text === '' ? [] : [line.text, ' ']), mark('speaking-mark', '(speaking)'));
  else if (empty) body.append(mark('empty-mark', '(no words heard)'));
  else body.textContent = line.text;
  item.classList.toggle('partial', !line.final);
  item.classList.toggle('speaking', speaking);
  item.append(who, body);
  return item;
}

/**
 * Draw one view. `ui` comes from elements(); `cache` is an object kept between calls; `handlers` gives
 * the callbacks for elements made here (cards, memory items, keys).
 */
export function render(ui, view, cache, handlers, doc = document) {
  setText(ui.badge, view.badge.text);
  ui.badge.dataset.state = view.badge.state;
  ui.micLight.classList.toggle('on', view.mic_on);
  button(ui.start, view.start);
  button(ui.share, view.share.button);
  show(ui.sharingChip, view.share.on);
  setText(ui.sharingChip, view.share.label ?? '');
  button(ui.camera, view.camera.button);
  show(ui.cameraChip, view.camera.on);
  setText(ui.cameraChip, view.camera.label ?? '');
  show(ui.cameraPanel, view.camera.on);
  show(ui.interrupt, view.interrupt_visible);
  show(ui.wake, view.wake_visible);
  show(ui.resume, view.resume_visible);
  show(ui.cost, view.cost !== null);
  if (view.cost !== null) {
    setText(ui.cost, view.cost.text);
    ui.cost.dataset.level = view.cost.level;
  }
  show(ui.controlBanner, view.control_banner !== null);
  setText(ui.controlBanner, view.control_banner ?? '');
  show(ui.notice, view.notice !== null);
  setText(ui.noticeText, view.notice ?? '');

  const link = view.link;
  const linkMessage = link.state === 'failed' || link.state === 'brain_down' ? link.message : null;
  show(ui.linkActions, linkMessage !== null);
  setText(ui.linkText, linkMessage ?? '');
  show(ui.reconnect, link.state === 'failed');

  ui.textInput.disabled = !view.can_type;
  ui.textSend.disabled = !view.can_type;
  show(ui.toolStatus, view.tool_status !== null);
  setText(ui.toolStatus, view.tool_status?.text ?? '');
  ui.toolStatus.dataset.kind = view.tool_status?.kind ?? '';
  setText(ui.stats, view.stats);

  if (changed(cache, 'transcript', view.transcript)) {
    const panel = ui.transcriptPanel;
    const atBottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40;
    ui.transcript.replaceChildren(...view.transcript.map((line) => lineElement(doc, line)));
    if (atBottom) panel.scrollTop = panel.scrollHeight;
  }

  // Changing the control choice restarts the brain, which would end a control job.
  ui.control.disabled = view.control_busy;
  ui.echo.disabled = view.control_busy;
  show(ui.controlBusy, view.control_busy);

  renderCards(ui, view.cards, cache, handlers, doc);
  renderJob(ui, view.job, cache, doc);
  renderApprovals(ui, view.approvals, cache, handlers, doc);
  renderMemory(ui, view.memory, cache, handlers, doc);
  renderKeys(ui, view.keys, cache, handlers, doc);
}

function renderCards(ui, cards, cache, handlers, doc) {
  show(ui.cards, cards.length > 0);
  // Cards are rebuilt only when one comes or goes; the countdown and the buttons are updated in place.
  if (changed(cache, 'cardIds', cards.map((c) => [c.id, c.control, c.title, c.question, c.allow_label, c.allow_session_label]))) {
    ui.cards.replaceChildren(...cards.map((card) => {
      const element = doc.createElement('div');
      element.className = card.control ? 'confirm-card control' : 'confirm-card';
      element.dataset.confirmId = card.id;
      if (card.title !== null) {
        const title = doc.createElement('p');
        title.className = 'confirm-title';
        title.textContent = card.title;
        element.append(title);
      }
      const question = doc.createElement('p');
      question.className = 'confirm-question';
      question.textContent = card.question;
      const status = doc.createElement('span');
      status.className = 'confirm-status';
      status.setAttribute('aria-live', 'off');
      const deny = doc.createElement('button');
      deny.type = 'button';
      deny.className = 'confirm-deny';
      deny.textContent = 'Deny';
      const allow = doc.createElement('button');
      allow.type = 'button';
      allow.className = 'confirm-allow';
      allow.textContent = card.allow_label;
      deny.addEventListener('click', (event) => handlers.onCard(card.id, false, event, null));
      allow.addEventListener('click', (event) => handlers.onCard(card.id, true, event, null));
      const foot = doc.createElement('div');
      foot.className = 'confirm-foot';
      foot.append(status, deny, allow);
      if (card.allow_session_label !== null) {
        const session = doc.createElement('button');
        session.type = 'button';
        session.className = 'confirm-allow-session';
        session.textContent = card.allow_session_label;
        session.addEventListener('click', (event) => handlers.onCard(card.id, true, event, 'session'));
        foot.append(session);
      }
      element.append(question, foot);
      return element;
    }));
  }
  cards.forEach((card, index) => {
    const element = ui.cards.children[index];
    setText(element.querySelector('.confirm-status'), card.status);
    element.querySelector('.confirm-allow').disabled = !card.allow_enabled;
    const session = element.querySelector('.confirm-allow-session');
    if (session !== null) session.disabled = !card.allow_enabled;
    element.querySelector('.confirm-deny').disabled = !card.deny_enabled;
  });
}

function renderJob(ui, job, cache, doc) {
  show(ui.job, job !== null);
  if (job === null) return;
  setText(ui.jobState, job.state_text);
  ui.jobState.dataset.state = job.state;
  setText(ui.jobGoal, job.goal);
  setText(ui.jobAccess, job.access_text);
  ui.jobAccess.dataset.access = job.access;
  show(ui.jobApp, job.app_text !== null);
  setText(ui.jobApp, job.app_text ?? '');
  setText(ui.jobMeta, job.meta);
  if (changed(cache, 'notes', job.notes)) {
    ui.jobNotes.replaceChildren(...job.notes.map((note) => {
      const item = doc.createElement('li');
      item.textContent = note;
      return item;
    }));
    // The newest step is the one to see: the list follows it as notes arrive.
    ui.jobNotes.scrollTop = ui.jobNotes.scrollHeight;
  }
  show(ui.jobNotes, job.notes.length > 0);
  show(ui.jobResult, job.result !== null);
  setText(ui.jobResult, job.result ?? '');
  ui.jobResult.dataset.state = job.state;
  show(ui.jobStop, job.stop !== null);
  if (job.stop !== null) button(ui.jobStop, job.stop);
  show(ui.jobUndo, job.undo !== null);
  if (job.undo !== null) button(ui.jobUndo, job.undo);
  show(ui.jobUndone, job.undone_text !== null);
  setText(ui.jobUndone, job.undone_text ?? '');
  show(ui.jobDismiss, job.dismiss);
}

function renderApprovals(ui, approvals, cache, handlers, doc) {
  show(ui.approvalsPanel, approvals.length > 0);
  if (!changed(cache, 'approvals', approvals)) return;
  ui.approvals.replaceChildren(...approvals.map((approval) => {
    const element = doc.createElement('li');
    element.className = 'approval';
    const text = doc.createElement('span');
    text.textContent = approval.text;
    const revoke = doc.createElement('button');
    revoke.type = 'button';
    revoke.textContent = approval.revoke.label;
    revoke.disabled = !approval.revoke.enabled;
    revoke.addEventListener('click', () => handlers.onRevoke(approval.access));
    element.append(text, revoke);
    return element;
  }));
}

function renderMemory(ui, memory, cache, handlers, doc) {
  setText(ui.memoryToggle, memory.open ? 'Hide memory' : 'Memory');
  show(ui.memory, memory.open);
  setText(ui.memoryStatus, memory.status);
  if (!changed(cache, 'memory', memory.items)) return;
  ui.memoryList.replaceChildren(...memory.items.map((item) => {
    const element = doc.createElement('li');
    element.className = 'memory-item';
    const text = doc.createElement('span');
    text.className = 'memory-text';
    text.textContent = item.text;
    const created = doc.createElement('span');
    created.className = 'memory-created';
    created.textContent = item.created;
    const remove = doc.createElement('button');
    remove.type = 'button';
    remove.textContent = item.deleting ? 'Deleting...' : 'Delete';
    remove.disabled = !item.can_delete;
    remove.addEventListener('click', () => handlers.onMemoryDelete(item));
    element.append(text, created, remove);
    return element;
  }));
}

const KEY_SOURCE_TEXT = { saved: 'saved', environment: 'from the environment', missing: 'missing' };

function renderKeys(ui, keys, cache, handlers, doc) {
  if (!changed(cache, 'keys', keys)) return;
  ui.keysList.replaceChildren(...keys.map((key) => {
    const element = doc.createElement('li');
    element.className = 'key-item';
    const name = doc.createElement('span');
    name.className = 'key-name';
    name.textContent = key.label;
    const state = doc.createElement('span');
    state.className = 'key-state';
    state.dataset.source = key.source;
    state.textContent = KEY_SOURCE_TEXT[key.source] ?? key.source;
    const input = doc.createElement('input');
    input.type = 'password';
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.placeholder = key.source === 'saved' ? 'replace' : key.variable;
    const save = doc.createElement('button');
    save.type = 'button';
    save.textContent = key.source === 'saved' ? 'Replace' : 'Save';
    save.addEventListener('click', () => handlers.onKeySave(key.provider, input));
    element.append(name, state, input, save);
    if (key.source === 'saved') {
      const remove = doc.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Remove';
      remove.addEventListener('click', () => handlers.onKeyRemove(key.provider, key.label));
      element.append(remove);
    }
    return element;
  }));
}
