// Page entry point: finds the page's elements, reads the access token from the URL and starts the App.
import { App } from './app.js';

const ui = {
  browserBanner: document.getElementById('browser-banner'),
  notice: document.getElementById('notice'),
  badge: document.getElementById('state-badge'),
  micLight: document.getElementById('mic-light'),
  startButton: document.getElementById('start-button'),
  shareButton: document.getElementById('share-button'),
  sharingChip: document.getElementById('sharing-chip'),
  cameraButton: document.getElementById('camera-button'),
  cameraChip: document.getElementById('camera-chip'),
  cameraPreview: document.getElementById('camera-preview'),
  costMeter: document.getElementById('cost-meter'),
  controlBanner: document.getElementById('control-banner'),
  haltButton: document.getElementById('halt-button'),
  interruptButton: document.getElementById('interrupt-button'),
  resumeButton: document.getElementById('resume-button'),
  wakeButton: document.getElementById('wake-button'),
  memoryButton: document.getElementById('memory-button'),
  memoryPanel: document.getElementById('memory-panel'),
  memoryStatus: document.getElementById('memory-status'),
  memoryList: document.getElementById('memory-list'),
  settingsButton: document.getElementById('settings-button'),
  rolesLine: document.getElementById('roles-line'),
  settingsPanel: document.getElementById('settings-panel'),
  settingsTitle: document.getElementById('settings-title'),
  settingsFile: document.getElementById('settings-file'),
  settingsPresets: document.getElementById('settings-presets'),
  settingsPresetNote: document.getElementById('settings-preset-note'),
  settingsKeys: document.getElementById('settings-keys'),
  settingsRoles: document.getElementById('settings-roles'),
  settingsMore: document.getElementById('settings-more'),
  settingsAccess: document.getElementById('settings-access'),
  settingsLimits: document.getElementById('settings-limits'),
  settingsProblems: document.getElementById('settings-problems'),
  settingsApplyNote: document.getElementById('settings-apply-note'),
  settingsCancel: document.getElementById('settings-cancel'),
  settingsApply: document.getElementById('settings-apply'),
  settingsStatus: document.getElementById('settings-status'),
  transcriptPanel: document.querySelector('.transcript-panel'),
  transcript: document.getElementById('transcript'),
  toolStatus: document.getElementById('tool-status'),
  confirmList: document.getElementById('confirm-list'),
  taskPanel: document.getElementById('task-panel'),
  taskState: document.getElementById('task-state'),
  taskGoal: document.getElementById('task-goal'),
  taskAccess: document.getElementById('task-access'),
  taskMeta: document.getElementById('task-meta'),
  taskStop: document.getElementById('task-stop'),
  taskUndo: document.getElementById('task-undo'),
  taskCursor: document.getElementById('task-cursor'),
  taskNotes: document.getElementById('task-notes'),
  taskResult: document.getElementById('task-result'),
  taskUndone: document.getElementById('task-undone'),
  approvals: document.getElementById('approvals'),
  approvalList: document.getElementById('approval-list'),
  approvalRevoke: document.getElementById('approval-revoke'),
  textForm: document.getElementById('text-form'),
  textInput: document.getElementById('text-input'),
  textSend: document.getElementById('text-send'),
  stats: document.getElementById('stats'),
};

function isChromeDesktop() {
  const data = navigator.userAgentData;
  return data !== undefined && !data.mobile && data.brands.some((entry) => entry.brand === 'Google Chrome');
}

function main() {
  if (!isChromeDesktop()) ui.browserBanner.hidden = false;
  const token = new URLSearchParams(location.hash.slice(1)).get('t');
  if (token === null || token === '') {
    ui.notice.textContent = 'No access token in the URL. Open the exact URL the brain printed at start (it ends with #t=...).';
    ui.notice.hidden = false;
    ui.badge.textContent = 'offline';
    ui.badge.dataset.state = 'offline';
    return;
  }
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  new App({ ui, url: `${scheme}://${location.host}/v1/session`, token }).run();
}

main();
