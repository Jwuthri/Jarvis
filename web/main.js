// Page entry point: finds the page's elements, reads the access token from the URL and starts the App.
import { App } from './app.js';

const ui = {
  historyButton: document.getElementById('history-button'),
  historyDialog: document.getElementById('history-dialog'),
  historySearch: document.getElementById('history-search'),
  historyStatus: document.getElementById('history-status'),
  historyList: document.getElementById('history-list'),
  historyMore: document.getElementById('history-more'),
  historyTemporary: document.getElementById('history-temporary'),
  browserBanner: document.getElementById('browser-banner'),
  notice: document.getElementById('notice'),
  badge: document.getElementById('state-badge'),
  sessionHeading: document.getElementById('session-heading'),
  sessionHint: document.getElementById('session-hint'),
  copyTranscript: document.getElementById('copy-transcript'),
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
  newChat: document.getElementById('new-chat'),
  attachPicture: document.getElementById('attach-picture'),
  imageFile: document.getElementById('image-file'),
  pictureDraft: document.getElementById('picture-draft'),
  pictureThumb: document.getElementById('picture-thumb'),
  pictureLabel: document.getElementById('picture-label'),
  removePicture: document.getElementById('remove-picture'),
  pictureDialog: document.getElementById('picture-dialog'),
  picturePreview: document.getElementById('picture-preview'),
  savePicture: document.getElementById('save-picture'),
  starters: document.getElementById('starters'),
  textInput: document.getElementById('text-input'),
  textSend: document.getElementById('text-send'),
  stats: document.getElementById('stats'),
};

function isChromeDesktop() {
  const data = navigator.userAgentData;
  return data !== undefined && !data.mobile && data.brands.some((entry) => entry.brand === 'Google Chrome');
}

// The same contour lines as VoiceStage, behind a still of the Mac client's Metal shader.
function drawWaves(canvas) {
  const context = canvas.getContext('2d');
  if (!context) return;
  const { width, height } = canvas;
  const ink = context.createLinearGradient(0, 0, width, 0);
  ['transparent', '#7ec9ff', '#9dbaff', '#bd9cff', 'transparent'].forEach((color, i) => ink.addColorStop(i / 4, color));
  context.strokeStyle = ink;
  context.lineWidth = 1.6;
  for (let line = 0; line <= 28; line++) {
    const t = line / 28;
    context.globalAlpha = 0.1 + 0.27 * Math.sin(Math.PI * t) ** 4;
    context.beginPath();
    for (let point = 0; point <= 180; point++) {
      const x = point / 180;
      const bend = Math.sin(13 * x + 2.3 * t) * 0.12 + Math.sin(22 * x - 1.6 * t) * 0.07;
      const y = 0.5 + (bend + (t - 0.5) * 0.22) * Math.sin(Math.PI * x);
      context.lineTo(x * width, y * height);
    }
    context.stroke();
  }
}

function main() {
  drawWaves(document.getElementById('waves'));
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
