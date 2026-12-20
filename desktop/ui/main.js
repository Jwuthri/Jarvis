// Wiring: the core's view comes in as the "view" event; the user's actions go out through the
// commands the window may call (act, ready, save_key, remove_key, microphones, set_microphone,
// drive_mode, set_drive_mode).
// No state logic lives here.
import { elements, render } from './view.js';

const tauri = window.__TAURI__;
const ui = elements();
const cache = {};
let view = null;

const ESC_WINDOW_MS = 1000;
let lastEscAt = -Infinity;

function act(action) {
  return tauri.core.invoke('act', { action }).catch((err) => console.error('action refused:', err));
}

/** Ask the user in the page's own dialog; resolves true on OK. */
function ask(text) {
  return new Promise((resolve) => {
    ui.askText.textContent = text;
    const done = (answer) => {
      ui.askYes.onclick = null;
      ui.askNo.onclick = null;
      ui.ask.onclose = null;
      if (ui.ask.open) ui.ask.close();
      resolve(answer);
    };
    ui.askYes.onclick = () => done(true);
    ui.askNo.onclick = () => done(false);
    ui.ask.onclose = () => done(false);
    ui.ask.showModal();
    // The safe answer has the focus, so Enter cannot agree by accident.
    ui.askNo.focus();
  });
}

const handlers = {
  onCard(confirmId, yes, event) {
    // Only the person at the window answers: a click made by a script is not trusted.
    if (!event.isTrusted) return;
    // A button pressed with Enter or Space fires a click with detail 0.
    act({ action: 'confirm_reply', confirm_id: confirmId, yes, via: event.detail === 0 ? 'key' : 'click' });
  },
  async onMemoryDelete(item) {
    if (await ask(`Delete this memory? Jarvis will no longer be told: "${item.text}"`)) {
      act({ action: 'memory_delete', memory_id: item.memory_id });
    }
  },
  async onKeySave(provider, input) {
    const key = input.value;
    // The field is emptied at once: the key leaves the page and is never read back.
    input.value = '';
    if (key.trim() === '') return;
    showKeyError(null);
    try {
      await tauri.core.invoke('save_key', { provider, key });
    } catch (err) {
      showKeyError(String(err));
    }
  },
  async onKeyRemove(provider, label) {
    if (!(await ask(`Remove the ${label} key from this computer's key store?`))) return;
    showKeyError(null);
    try {
      await tauri.core.invoke('remove_key', { provider });
    } catch (err) {
      showKeyError(String(err));
    }
  },
};

function showKeyError(text) {
  ui.keysError.hidden = text === null;
  ui.keysError.textContent = text ?? '';
}

function takesSpace(target) {
  return ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(target?.tagName) || target?.isContentEditable === true;
}

function onKey(event) {
  if (event.key === ' ') {
    // Space wakes Jarvis from standby, unless a field or a button has the focus.
    if (event.repeat || view?.badge.state !== 'standby' || takesSpace(event.target)) return;
    event.preventDefault();
    act({ action: 'wake', reason: 'space' });
    return;
  }
  if (event.key !== 'Escape' || event.repeat || ui.ask.open) return;
  const now = performance.now();
  if (now - lastEscAt <= ESC_WINDOW_MS) {
    lastEscAt = -Infinity;
    act({ action: 'halt', reason: 'escape twice' });
  } else {
    lastEscAt = now;
  }
}

/** Fill the Microphone menu: System default, then the inputs macOS has now, the saved one selected. */
async function refreshMics() {
  let list;
  try {
    list = await tauri.core.invoke('microphones');
  } catch (err) {
    console.error('microphones could not be listed:', err);
    return;
  }
  const options = [new Option('System default', '')];
  for (const device of list.devices) {
    options.push(new Option(device.is_default ? `${device.name} (default)` : device.name, device.uid));
  }
  if (list.chosen && !list.devices.some((device) => device.uid === list.chosen)) {
    options.push(new Option('Picked microphone (not connected)', list.chosen));
  }
  ui.mic.replaceChildren(...options);
  ui.mic.value = list.chosen ?? '';
}

function wire() {
  // The list is read again whenever the menu is about to open (pointer over it, or keyboard focus).
  ui.mic.addEventListener('pointerenter', refreshMics);
  ui.mic.addEventListener('focus', refreshMics);
  ui.mic.addEventListener('change', () => {
    tauri.core.invoke('set_microphone', { uid: ui.mic.value || null })
      .catch((err) => console.error('microphone not saved:', err));
  });
  ui.start.addEventListener('click', () => act({ action: view?.start.label === 'End session' ? 'stop' : 'start' }));
  ui.share.addEventListener('click', () => act({ action: view?.share.on ? 'stop_sharing' : 'share_window' }));
  ui.camera.addEventListener('click', () => act({ action: view?.camera.on ? 'camera_off' : 'camera_on' }));
  ui.halt.addEventListener('click', () => act({ action: 'halt', reason: 'stop button' }));
  ui.wake.addEventListener('click', () => act({ action: 'wake', reason: 'click' }));
  ui.resume.addEventListener('click', async () => {
    // At a cost cap, Resume grants one more allowance, which spends money: the user agrees first.
    if (view?.cap_question && !(await ask(view.cap_question))) return;
    act({ action: 'resume' });
  });
  ui.noticeClose.addEventListener('click', () => act({ action: 'dismiss_notice' }));
  ui.reconnect.addEventListener('click', () => act({ action: 'reconnect' }));
  ui.restart.addEventListener('click', () => act({ action: 'restart_brain' }));
  ui.keysRestart.addEventListener('click', async () => {
    // A restart ends the voice session and any running job.
    if (await ask('Restart the brain now? A running session or job ends.')) act({ action: 'restart_brain' });
  });
  ui.jobStop.addEventListener('click', () => act({ action: 'task_stop' }));
  ui.jobDismiss.addEventListener('click', () => act({ action: 'task_dismiss' }));
  ui.drive.addEventListener('change', async () => {
    const on = ui.drive.checked;
    const question = on
      ? 'Let Jarvis use the mouse and keyboard? The brain restarts now, so a running session or job ends. Each job still asks for your Allow first.'
      : 'Stop letting Jarvis use the mouse and keyboard? The brain restarts now, so a running session or job ends.';
    if (!(await ask(question))) {
      ui.drive.checked = !on;
      return;
    }
    try {
      await tauri.core.invoke('set_drive_mode', { on });
    } catch (err) {
      ui.drive.checked = !on;
      console.error('drive mode not saved:', err);
    }
  });
  ui.jobUndo.addEventListener('click', async () => {
    const id = view?.job?.id ?? 'the job';
    const question = `Undo the changes of ${id}? Its folders go back to how they were before the job started. `
      + 'What is there now is kept next to each folder as a copy.';
    if (await ask(question)) act({ action: 'task_undo' });
  });
  ui.memoryToggle.addEventListener('click', () => act({ action: 'memory_toggle' }));
  ui.keysToggle.addEventListener('click', () => {
    ui.keys.hidden = !ui.keys.hidden;
    ui.keysToggle.textContent = ui.keys.hidden ? 'Keys' : 'Hide keys';
  });
  ui.textForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const text = ui.textInput.value.trim();
    if (text === '' || ui.textInput.disabled) return;
    act({ action: 'send_text', text });
    if (!view?.halted) ui.textInput.value = '';
  });
  window.addEventListener('keydown', onKey, true);
}

async function main() {
  wire();
  await tauri.event.listen('view', (event) => {
    view = JSON.parse(event.payload);
    render(ui, view, cache, handlers);
  });
  await tauri.event.listen('camera', (event) => {
    if (event.payload === null) ui.cameraPreview.removeAttribute('src');
    else ui.cameraPreview.src = event.payload;
  });
  await tauri.core.invoke('ready');
  await refreshMics();
  ui.drive.checked = await tauri.core.invoke('drive_mode').catch(() => false);
}

main().catch((err) => console.error('the window could not start:', err));
