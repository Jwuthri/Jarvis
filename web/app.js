// Page wiring: audio graph, connection, voice routing, screen sharing and snapshots, the camera,
// transcript, tool status, confirmation cards, the background job panel, the memory panel, the settings
// panel and the roles line, the cost meter, standby and wake, typed text, STOP. The client holds no
// policy: it captures, plays, shows and forwards. All decisions are the brain's.
import { ChatHistory } from './history.js';
import { Camera, CameraRefused } from './camera.js';
import { ScreenShare, ShareRefused, SnapshotFailed } from './capture.js';
import { Kind, U16_MAX, responseNewer } from './framing.js';
import { Sender } from './sender.js';
import { SettingsPanel, roleDetails } from './settings.js';
import { Connection } from './ws.js';

const CLIENT_VERSION = '0.1.0';
const MIC_RATES = [16000, 24000];
const ESC_WINDOW_MS = 1000;
const MIC_LIGHT_HOLD_MS = 200;
const TRANSCRIPT_MAX_LINES = 300;
const MAX_CHAT_IMAGES = 12;
const JPEG_PREFIX = 'data:image/jpeg;base64,';

// Only a rasterized copy travels with the question. Keep the whole message below the socket limit.
async function preparePicture(file) {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 32 * 1024 * 1024) return null;
  const bitmap = await createImageBitmap(file);
  try {
    const canvas = document.createElement('canvas');
    for (const [side, quality] of [[1600, 0.82], [1280, 0.72], [960, 0.6], [720, 0.5]]) {
      const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext('2d', { alpha: false });
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL('image/jpeg', quality);
      if (data.startsWith(JPEG_PREFIX) && data.length - JPEG_PREFIX.length <= 699048) return data.slice(JPEG_PREFIX.length);
    }
    return null;
  } finally {
    bitmap.close();
  }
}
// How long a tool error or refusal stays in the status line.
export const TOOL_NOTICE_MS = 4000;
const TOOL_RUNNING_TEXT = {
  look_at_screen: 'Looking at the current app…',
  take_screenshot: 'Getting the screenshot…',
  look_closely: 'Looking closely...',
  run_task: 'Starting a job...',
  task_status: 'Checking the job...',
  stop_task: 'Stopping the job...',
  remember: 'Remembering...',
};
// The task panel keeps the newest notes of a job, as the brain does.
export const TASK_NOTES_MAX = 5;
const TASK_TICK_MS = 1000;
const JOB_STATE_TEXT = Object.freeze({ waiting: 'waiting for your OK', running: 'Working', done: 'Done', failed: 'Failed', stopped: 'Stopped' });
// Job states in which the elapsed time keeps counting.
const LIVE_JOB_STATES = new Set(['waiting', 'running']);
const TASK_END_PHASES = new Set(['done', 'failed', 'stopped']);
// A job's access mode, from the access field of task and jobSummary; a brain that sends none runs read-only jobs.
// A control job sees the whole screen and uses the mouse and keyboard; it has no undo.
export const CONTROL_ACCESS = 'control';
const ACCESS_TEXT = Object.freeze({ read: 'read-only', write: 'can change files', [CONTROL_ACCESS]: 'controls this Mac' });
// A control job with dry_run true (from task or jobSummary) sees the screen and only shows what it would do.
const DRY_RUN_ACCESS_TEXT = 'dry run: shows what it would do';
// A control job with an app (from task or jobSummary) works only in that app, with its own cursor.
export const backgroundAccessText = (app) => `works in ${app} with its own cursor`;
// The banner while a control job runs; index.html holds the drive text until the first job.
export const CONTROL_BANNER_TEXT = 'Jarvis is using the mouse and keyboard. Move the mouse or say: Jarvis, stop.';
export const DRY_RUN_BANNER_TEXT =
  'Jarvis is looking at your screen. Dry run: nothing is clicked or typed. Move the mouse or say: Jarvis, stop.';
// A background job works in one app with its own cursor: the user's mouse stays free, so moving it does not stop the job.
export const backgroundBannerText = (app) => `Jarvis is working in ${app} with its own cursor. Say: Jarvis, stop, or click STOP.`;
// The confirm.request action of a control job, whose card looks stronger than a write job's.
export const CONTROL_ACTION = 'worker.control';
// The heading and Allow button of a control job's card; a dry run's must not say it controls the Mac.
const STEP_CARD_TEXT = Object.freeze({ title: 'Allow this action?', allow: 'Allow once' });
const CONTROL_CARD_TEXT = Object.freeze({ title: 'Jarvis asks to control this Mac', allow: 'Allow control' });
const DRY_RUN_CARD_TEXT = Object.freeze({ title: 'Jarvis asks to look at your screen (dry run)', allow: 'Allow dry run' });
// A card whose options hold this one offers a second allow button: later jobs of the same scope start without a card.
export const SESSION_OPTION = 'session';
const SESSION_ALLOW_TEXT = 'Allow for this session';
// How each kind of approval in force (its until field) is introduced on the approvals line.
const APPROVAL_UNTIL_TEXT = Object.freeze({ brain_stop: 'Allowed for this session', setting: 'Allowed by the approval setting' });
// The error codes with which the brain refuses memory.list or memory.delete without a memory.items answer.
const MEMORY_REFUSED_CODES = new Set(['memory_off', 'control_running']);
// The error codes with which the brain refuses a settings.apply without a settings.result: a control job
// runs, the message failed validation, or this brain has no settings service.
const SETTINGS_REFUSED_CODES = new Set(['control_running', 'bad_message', 'not_implemented']);
// The close code with which the brain ends the socket to restart with new settings; the page reconnects.
export const CLOSE_SERVICE_RESTART = 1012;
// The halt re-sent to a brain that restarted while this page was stopped.
export const HALT_AFTER_RESTART_REASON = 'STOP was pressed before the brain restarted';
export const BLIND_CAMERA_NOTICE = 'This voice model cannot see images: the camera is on, but Jarvis does not see it.';
// The error code with which the brain refuses or fails a task.undo.
export const UNDO_FAILED_CODE = 'undo_failed';
// The error code with which the brain refuses live.start when the chosen voice cannot run (the message says why).
export const VOICE_UNAVAILABLE_CODE = 'voice_unavailable';
// A confirmation card's Allow button stays disabled this long after the card appears, so a click meant for
// something else on the page cannot land on it.
export const CONFIRM_ARM_MS = 1000;
const CONFIRM_TICK_MS = 1000;
// snapshot.failed reasons (protocol/jarvis.v1.json): the brain turns each into a sentence for the voice
// model, so the details only go to the console.
export const SnapshotReason = Object.freeze({ NOT_SHARING: 'not_sharing', CAPTURE_FAILED: 'capture_failed' });
// Brain states in which mic audio is uploaded. In off, capped and halted the brain would drop it. In standby
// it forwards the audio to no model: it only listens for the user's voice to wake up. In connecting it keeps
// the audio of a voice wake for the new connection, so the words said while it opens are not lost (it drops
// the audio of any other connect).
const UPLOAD_STATES = new Set(['connecting', 'listening', 'hearing', 'thinking', 'speaking', 'standby']);
// The badge text of the states that need the user to act.
const BADGE_TEXT = Object.freeze({
  halted: 'stopped: press Resume',
  standby: 'asleep: speak, click or press Space',
  capped: 'capped: cost limit reached, press Resume',
});
// The cost meter warns at this share of a cap, as the brain tells the voice model to.
export const COST_WARN_RATIO = 0.8;

/**
 * What the cost meter shows for a usage message: {text, level}. level is "over" when a cap is reached,
 * "warn" from COST_WARN_RATIO of a cap, else "ok". A cap of 0 means no cap.
 */
export function usageView({ usd_session: session, usd_hour: hour, usd_today: today, cap_hour_usd: capHour, cap_day_usd: capDay, estimated }) {
  const usd = (value) => `$${value.toFixed(2)}`;
  const period = (name, used, cap) => (cap > 0 ? `${name} ${usd(used)} of ${usd(cap)}` : `${name} ${usd(used)} (no cap)`);
  const ratio = Math.max(capHour > 0 ? hour / capHour : 0, capDay > 0 ? today / capDay : 0);
  const parts = [`${estimated ? 'est. ' : ''}session ${usd(session)}`, period('hour', hour, capHour), period('today', today, capDay)];
  return { text: parts.join(' · '), level: ratio >= 1 ? 'over' : ratio >= COST_WARN_RATIO ? 'warn' : 'ok' };
}

const COST_METER_TITLE = 'Estimated cost at list prices, against the caps';

/**
 * The cost meter's tooltip for a usage message. When the brain splits today's dollars by the role that
 * spent them (usd_today_by_role), a second line names each role with its amount, the largest first.
 */
export function costMeterTitle({ usd_today_by_role: byRole = {} }) {
  const spent = Object.entries(byRole).sort(([, a], [, b]) => b - a);
  if (spent.length === 0) return COST_METER_TITLE;
  return `${COST_METER_TITLE}\ntoday by role: ${spent.map(([role, usd]) => `${role} $${usd.toFixed(2)}`).join(' · ')}`;
}

/** A memoryItem's created time (UTC ISO 8601) as "YYYY-MM-DD HH:MM UTC", or as sent when it does not parse. */
export function formatCreated(created) {
  const time = new Date(created);
  if (Number.isNaN(time.getTime())) return created;
  return `${time.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}

/** The Web Audio side: one AudioContext at the device rate with the mic and player worklets. */
class AudioEngine {
  constructor(ctx, source, mic, player) {
    this.ctx = ctx;
    this.source = source;
    this.mic = mic;
    this.player = player;
  }

  /** ctx must be created synchronously inside the user gesture, before any await, for autoplay rules. */
  static async create(ctx, stream, { onMicChunk, onWorkletMessage }) {
    await ctx.audioWorklet.addModule(new URL('./mic-worklet.js', import.meta.url));
    await ctx.audioWorklet.addModule(new URL('./player-worklet.js', import.meta.url));
    const source = ctx.createMediaStreamSource(stream);
    const mic = new AudioWorkletNode(ctx, 'jarvis-mic', {
      numberOfInputs: 1,
      numberOfOutputs: 0,
      channelCount: 1,
      channelCountMode: 'explicit',
    });
    mic.port.onmessage = (event) => {
      if (event.data instanceof ArrayBuffer) onMicChunk(event.data);
      else onWorkletMessage('mic', event.data);
    };
    source.connect(mic);
    // Default output device only (no setSinkId), so Chrome's echo canceller sees this playback.
    const player = new AudioWorkletNode(ctx, 'jarvis-player', {
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [1],
    });
    player.port.onmessage = (event) => onWorkletMessage('player', event.data);
    player.connect(ctx.destination);
    if (ctx.state !== 'running') await ctx.resume();
    return new AudioEngine(ctx, source, mic, player);
  }

  get rate() {
    return this.ctx.sampleRate;
  }

  /** Milliseconds between the player worklet reading a sample and the speaker playing it. */
  get outputLatencyMs() {
    return Math.round((this.ctx.baseLatency + (this.ctx.outputLatency ?? 0)) * 1000);
  }

  get running() {
    return this.ctx.state === 'running';
  }

  configure(audio) {
    this.mic.port.postMessage({ type: 'config', rate: audio.in_rate });
    this.player.port.postMessage({ type: 'config', outRate: audio.out_rate });
  }

  toPlayer(message, transfer = []) {
    this.player.port.postMessage(message, transfer);
  }

  async close() {
    this.mic.port.onmessage = null;
    this.player.port.onmessage = null;
    this.source.disconnect();
    await this.ctx.close();
  }
}

/**
 * The background job panel under the transcript: the brain's current or last worker job, drawn from
 * "task" messages and from welcome.sync.jobs. It shows only what the brain sent; every text goes in
 * with textContent, because goals, notes and summaries can hold file text.
 */
export class TaskPanel {
  /** ui holds the panel's elements (see main.js); isConnected says whether a task.stop or task.undo could be sent. */
  constructor(ui, { isConnected }) {
    this.ui = ui;
    this.isConnected = isConnected;
    // {id, state, access, dryRun, app, goal, notes, result, costUsd, startedAt, elapsedS, stopping, undo, undoing,
    // undoneText, cursor}, or null before the first job. app names the one app of a background control job, or is
    // null. cursor is the line of the control job's last cursor begin, or null.
    this.job = null;
    this.timer = null;
    // The notes array last drawn: notes arrays are replaced, never changed, so identity tells a change.
    this.drawnNotes = null;
  }

  /** The id of the job that a Stop job click would stop, or null. */
  get runningJobId() {
    return this.job !== null && this.job.state === 'running' ? this.job.id : null;
  }

  /** Whether job jobId is the panel's job and a dry-run control job. */
  isDryRun(jobId) {
    const job = this.job;
    return job !== null && job.id === jobId && job.access === CONTROL_ACCESS && job.dryRun;
  }

  /** The id of the ended job whose changes an Undo changes click would undo, or null. */
  get undoJobId() {
    const job = this.job;
    return job !== null && TASK_END_PHASES.has(job.state) && job.undo && !job.undoing ? job.id : null;
  }

  /**
   * A task message {job_id, phase, text, cost_usd, access?, dry_run?, app?, undo?}. waiting and started open a
   * job (text is its goal; dry_run true marks a control job that only shows what it would do, app the one app of
   * a background control job); an end phase may carry undo true when the brain can restore the job's write
   * folders; undone answers a task.undo.
   */
  onTask({ job_id: jobId, phase, text, cost_usd: costUsd, access = 'read', dry_run: dryRun = false, app = null, undo = false }) {
    if (phase === 'started' || phase === 'waiting') {
      if (phase === 'waiting' && this.job !== null && this.job.id === jobId) {
        console.error(`task waiting for ${jobId}, which is already ${this.job.state}`);
        return;
      }
      this.job = {
        id: jobId, state: phase === 'waiting' ? 'waiting' : 'running', access, dryRun: dryRun === true, app, goal: text, notes: [],
        result: null, costUsd,
        startedAt: Date.now(), elapsedS: 0, stopping: false, undo: false, undoing: false, undoneText: null, cursor: null,
      };
      this.startTimer();
      this.render();
      return;
    }
    if (phase !== 'note' && phase !== 'undone' && !TASK_END_PHASES.has(phase)) {
      console.info(`ignoring task phase "${phase}" for ${jobId}: this client does not handle it`);
      return;
    }
    const job = this.job;
    if (job === null || job.id !== jobId) {
      console.error(`task ${phase} for ${jobId}, but the panel shows ${job === null ? 'no job' : job.id}`);
      return;
    }
    if (phase === 'undone') {
      this.onUndone(text);
      return;
    }
    // Notes come only while the job runs; a job ends from running, or from waiting when it was not allowed.
    if (phase === 'note' ? job.state !== 'running' : !LIVE_JOB_STATES.has(job.state)) {
      console.error(`task ${phase} for ${jobId}, which is ${job.state}`);
      return;
    }
    job.costUsd = costUsd;
    if (phase === 'note') {
      job.notes = [...job.notes, text].slice(-TASK_NOTES_MAX);
    } else {
      job.state = phase;
      job.result = text;
      job.elapsedS = (Date.now() - job.startedAt) / 1000;
      job.stopping = false;
      job.undo = undoOffered(job, undo);
      // The cursor of a job ends with the job.
      job.cursor = null;
      this.stopTimer();
    }
    this.render();
  }

  /**
   * A cursor message {job_id, phase, label, window?}: where a control job acts. The page shows one line for
   * the last action begun (label and, in background mode, the app), kept until the next one or the job's end.
   * Desktop apps draw the real cursor; this page only says what it is doing.
   */
  onCursor({ job_id: jobId, phase, label, window: target }) {
    const job = this.job;
    if (job === null || job.id !== jobId || job.state !== 'running') {
      console.info(`ignoring cursor ${phase} for ${jobId}: it is not the running job`);
      return;
    }
    if (phase !== 'begin') return;
    job.cursor = target?.app === undefined ? `Jarvis: ${label}` : `Jarvis: ${label} in ${target.app}`;
    this.render();
  }

  /** task phase undone: the brain restored the job's write folders; text says where the changed copy is kept. */
  onUndone(text) {
    const job = this.job;
    if (!TASK_END_PHASES.has(job.state) || !(job.undo || job.undoing)) {
      console.error(`task undone for ${job.id}, which offered no undo`);
      return;
    }
    job.undo = false;
    job.undoing = false;
    job.undoneText = text;
    this.render();
  }

  /**
   * welcome.sync.jobs: the brain's current or last job, or none. The brain keeps one job at a time, so
   * the newest entry is drawn. Fields the entry lacks are kept from the panel when it shows the same
   * job, so a socket drop does not blank a goal or notes the page already received.
   */
  sync(jobs) {
    if (jobs.length === 0) {
      this.clear();
      return;
    }
    const entry = jobs.at(-1);
    if (!(entry.state in JOB_STATE_TEXT)) {
      console.warn(`cannot draw synced job ${entry.job_id} in state "${entry.state}": this client does not handle it`);
      this.clear();
      return;
    }
    const known = this.job !== null && this.job.id === entry.job_id ? this.job : null;
    const resultField = { done: 'summary', failed: 'reason', stopped: 'reason' }[entry.state];
    const access = entry.access ?? 'read';
    this.job = {
      id: entry.job_id,
      state: entry.state,
      access,
      dryRun: entry.dry_run === true,
      app: entry.app ?? null,
      goal: entry.goal ?? known?.goal ?? '',
      notes: (entry.notes ?? known?.notes ?? []).slice(-TASK_NOTES_MAX),
      result: resultField === undefined ? null : entry[resultField] ?? null,
      costUsd: entry.cost_usd ?? known?.costUsd ?? null,
      startedAt: Date.now() - entry.elapsed_s * 1000,
      elapsedS: entry.elapsed_s,
      stopping: false,
      undo: undoOffered({ id: entry.job_id, access }, entry.undo),
      undoing: false,
      undoneText: known?.undoneText ?? null,
      cursor: LIVE_JOB_STATES.has(entry.state) ? known?.cursor ?? null : null,
    };
    if (LIVE_JOB_STATES.has(entry.state)) this.startTimer();
    else this.stopTimer();
    this.render();
  }

  /** Show that a task.stop went out; the panel ends the job only when the brain says it stopped. */
  markStopping() {
    if (this.runningJobId === null) return;
    this.job.stopping = true;
    this.render();
  }

  /** Show that a task.undo went out; the brain answers with task phase undone or an undo_failed error. */
  markUndoing() {
    if (this.undoJobId === null) return;
    this.job.undoing = true;
    this.render();
  }

  /** The undo failed, or its answer can no longer arrive (the socket is gone): offer it again. */
  stopUndoing() {
    if (this.job === null || !this.job.undoing) return;
    this.job.undoing = false;
    this.render();
  }

  clear() {
    this.job = null;
    this.stopTimer();
    this.render();
  }

  startTimer() {
    if (this.timer === null) this.timer = setInterval(() => this.render(), TASK_TICK_MS);
  }

  stopTimer() {
    clearInterval(this.timer);
    this.timer = null;
  }

  /** Whether a control job is running now: it may be clicking this page. */
  controlRunning() {
    const job = this.job;
    return job !== null && job.access === CONTROL_ACCESS && job.state === 'running';
  }

  render() {
    const ui = this.ui;
    const job = this.job;
    // The banner says, for as long as a control job runs, what it does and how the user takes the Mac back.
    const controlling = this.controlRunning();
    ui.controlBanner.hidden = !controlling;
    if (controlling) setText(ui.controlBanner, bannerText(job));
    ui.taskPanel.hidden = job === null;
    if (job === null) return;
    const running = job.state === 'running';
    const connected = this.isConnected();
    // The state and result are live regions; rewriting the same text every tick would announce it again.
    setText(ui.taskState, JOB_STATE_TEXT[job.state]);
    ui.taskState.dataset.state = job.state;
    setText(ui.taskGoal, job.goal);
    setText(ui.taskAccess, accessText(job));
    ui.taskAccess.dataset.access = job.access;
    const elapsedS = LIVE_JOB_STATES.has(job.state) ? (Date.now() - job.startedAt) / 1000 : job.elapsedS;
    const meta = [job.id, `${Math.max(0, Math.floor(elapsedS))} s`];
    // The brain's cost is a list-price estimate, so the panel says so.
    if (job.costUsd !== null && job.costUsd !== undefined) meta.push(`est. $${job.costUsd.toFixed(2)}`);
    ui.taskMeta.textContent = meta.join(' · ');
    if (job.notes !== this.drawnNotes) {
      this.drawnNotes = job.notes;
      ui.taskNotes.replaceChildren(
        ...job.notes.map((note) => {
          const item = document.createElement('li');
          item.textContent = note;
          return item;
        }),
      );
    }
    ui.taskNotes.hidden = job.notes.length === 0;
    ui.taskCursor.hidden = job.cursor === null;
    setText(ui.taskCursor, job.cursor ?? '');
    const result = job.result ?? '';
    ui.taskResult.hidden = result === '';
    setText(ui.taskResult, result);
    ui.taskResult.dataset.state = job.state;
    ui.taskStop.hidden = !running;
    ui.taskStop.disabled = !running || job.stopping || !connected;
    ui.taskStop.textContent = job.stopping ? 'Stopping...' : 'Stop job';
    ui.taskUndo.hidden = !(TASK_END_PHASES.has(job.state) && (job.undo || job.undoing));
    ui.taskUndo.disabled = job.undoing || !connected;
    ui.taskUndo.textContent = job.undoing ? 'Undoing...' : 'Undo changes';
    ui.taskUndone.hidden = job.undoneText === null;
    setText(ui.taskUndone, job.undoneText ?? '');
  }
}

/**
 * The confirmation cards above the transcript, drawn from confirm.request and welcome.sync.confirms and
 * removed on confirm.closed, at their deadline, on STOP and on a sync that no longer lists them. Only a
 * person's click or key press on Allow or Deny answers one; nothing the brain, the voice model or the
 * worker sends can. Questions are brain-written but may quote a goal, so they go in with textContent.
 */
export class ConfirmCards {
  /**
   * list is the cards' container; reply(confirmId, yes, via, remember) sends confirm.reply (remember is null, or
   * SESSION_OPTION for the Allow for this session button) and says whether it went out;
   * isDryRun(jobId) says whether that job is a dry-run control job (its task waiting message, or its
   * jobSummary in welcome.sync, always comes before its card).
   */
  constructor(list, { isConnected, reply, isDryRun }) {
    this.list = list;
    this.isConnected = isConnected;
    this.reply = reply;
    this.isDryRun = isDryRun;
    // confirm_id -> {id, element, status, allow, allowSession, deny, deadline, armedAt, armTimer, answer: null | 'yes' | 'no'};
    // allowSession is null on a card without the session option.
    this.cards = new Map();
    this.timer = null;
  }

  /**
   * confirm.request, or one pendingConfirm of welcome.sync: {confirm_id, action, question, expires_ms, ...}.
   * A control job's card (action CONTROL_ACTION) has a heading and a stronger look; a dry run's heading and
   * button say so. A card whose options hold SESSION_OPTION has two allow buttons: Allow once (a control
   * card keeps its own label there) and Allow for this session. No card button is ever focused by the page,
   * so a key press meant for something else cannot answer it.
   */
  open({ confirm_id: id, job_id: jobId, action, question, expires_ms: expiresMs, options = [] }) {
    this.remove(id);
    if (!(expiresMs > 0)) {
      console.info(`confirmation ${id} has no time left; it is not shown`);
      this.render();
      return;
    }
    const now = Date.now();
    const step = action === 'worker.control.step';
    const control = step || action === CONTROL_ACTION;
    const controlText = step ? STEP_CARD_TEXT : control && this.isDryRun(jobId) ? DRY_RUN_CARD_TEXT : CONTROL_CARD_TEXT;
    const element = document.createElement('div');
    element.className = control ? 'confirm-card control' : 'confirm-card';
    element.dataset.confirmId = id;
    element.dataset.action = action;
    const text = document.createElement('p');
    text.className = 'confirm-question';
    text.textContent = question;
    const status = document.createElement('span');
    status.className = 'confirm-status';
    // The list is an assertive live region for the question; the countdown changes every second and
    // would interrupt a screen reader each time, so it is not announced.
    status.setAttribute('aria-live', 'off');
    const session = !step && options.includes(SESSION_OPTION);
    const deny = cardButton('confirm-deny', 'Deny');
    const allow = cardButton('confirm-allow', control ? controlText.allow : session ? 'Allow once' : 'Allow');
    const allowSession = session ? cardButton('confirm-session', SESSION_ALLOW_TEXT) : null;
    const foot = document.createElement('div');
    foot.className = 'confirm-foot';
    foot.append(status, deny, allow);
    if (allowSession !== null) foot.append(allowSession);
    if (control) {
      const title = document.createElement('p');
      title.className = 'confirm-title';
      title.textContent = controlText.title;
      element.append(title);
    }
    element.append(text, foot);
    const card = {
      id, element, status, allow, allowSession, deny, deadline: now + expiresMs, armedAt: now + CONFIRM_ARM_MS, armTimer: null, answer: null,
    };
    card.armTimer = setTimeout(() => {
      card.armTimer = null;
      this.render();
    }, CONFIRM_ARM_MS);
    allow.addEventListener('click', (event) => this.onClick(card, true, event));
    allowSession?.addEventListener('click', (event) => this.onClick(card, true, event, SESSION_OPTION));
    deny.addEventListener('click', (event) => this.onClick(card, false, event));
    this.cards.set(id, card);
    this.list.append(element);
    if (this.timer === null) this.timer = setInterval(() => this.tick(), CONFIRM_TICK_MS);
    this.render();
  }

  /** remember is null, or SESSION_OPTION for the Allow for this session button. */
  onClick(card, yes, event, remember = null) {
    // A click made by a script is not trusted: only the person at the page answers.
    if (!event.isTrusted || card.answer !== null || this.cards.get(card.id) !== card) return;
    if (yes && Date.now() < card.armedAt) return;
    // A button pressed with Enter or Space fires a click with detail 0.
    if (!this.reply(card.id, yes, event.detail === 0 ? 'key' : 'click', remember)) return;
    card.answer = yes ? 'yes' : 'no';
    this.render();
  }

  /** confirm.closed: the brain closed the confirmation (answered, timed out, halted or ended). */
  close(id, outcome) {
    if (!this.remove(id)) console.info(`confirmation ${id} closed (${outcome}), but no card shows it`);
    this.render();
  }

  /** welcome.sync.confirms: the confirmations still open after a reconnect replace every card. */
  sync(confirms) {
    this.clear();
    for (const confirm of confirms) this.open(confirm);
  }

  clear() {
    for (const id of [...this.cards.keys()]) this.remove(id);
    this.render();
  }

  remove(id) {
    const card = this.cards.get(id);
    if (card === undefined) return false;
    clearTimeout(card.armTimer);
    card.element.remove();
    this.cards.delete(id);
    if (this.cards.size === 0) {
      clearInterval(this.timer);
      this.timer = null;
    }
    return true;
  }

  /** Once its time is up the brain has closed a confirmation as not allowed, so its card goes. */
  tick() {
    const now = Date.now();
    for (const card of [...this.cards.values()]) {
      if (now >= card.deadline) {
        console.info(`confirmation ${card.id} timed out on this page`);
        this.remove(card.id);
      }
    }
    this.render();
  }

  render() {
    const now = Date.now();
    const connected = this.isConnected();
    for (const card of this.cards.values()) {
      const leftS = Math.max(0, Math.ceil((card.deadline - now) / 1000));
      setText(card.status, card.answer === 'yes' ? 'Allowed: starting...' : card.answer === 'no' ? 'Denied' : `${leftS} s left`);
      card.deny.disabled = card.answer !== null || !connected;
      card.allow.disabled = card.answer !== null || !connected || now < card.armedAt;
      if (card.allowSession !== null) card.allowSession.disabled = card.allow.disabled;
    }
    this.list.hidden = this.cards.size === 0;
  }
}

/**
 * The approvals line near the job panel: the approvals in force, from approvals messages and
 * welcome.sync.approvals, with one Take back button that sends approval.revoke for all of them. It is
 * hidden while none holds. Approval texts are brain-written, so they go in with textContent.
 */
export class ApprovalsLine {
  /** ui holds the line's elements (see main.js); send(message) says whether a message went out. */
  constructor(ui, { isConnected, send, notify }) {
    this.ui = ui;
    this.isConnected = isConnected;
    this.send = send;
    this.notify = notify;
    this.approvals = [];
    // Whether an approval.revoke went out and the brain's approvals answer has not come yet.
    this.revoking = false;
  }

  /** approvals, or welcome.sync.approvals: the approvals in force now replace the ones shown. */
  onApprovals(approvals) {
    this.approvals = approvals;
    this.revoking = false;
    this.ui.approvalList.replaceChildren(
      ...approvals.map((approval) => {
        const item = document.createElement('li');
        item.className = 'approval-item';
        item.dataset.access = approval.access;
        item.textContent = `${APPROVAL_UNTIL_TEXT[approval.until] ?? 'Allowed'}: ${approval.text}`;
        return item;
      }),
    );
    this.render();
  }

  /** The Take back button: ask the brain to take back every approval; the line changes on its answer. */
  revoke() {
    if (this.approvals.length === 0 || this.revoking) return;
    if (!this.send({ type: 'approval.revoke' })) {
      this.notify('Not connected to the brain: nothing was taken back.');
      return;
    }
    this.revoking = true;
    this.render();
  }

  /** The socket is gone, so the answer to a pending approval.revoke cannot arrive; the next welcome lists what holds. */
  onSocketLost() {
    this.revoking = false;
    this.render();
  }

  render() {
    const ui = this.ui;
    ui.approvals.hidden = this.approvals.length === 0;
    ui.approvalRevoke.disabled = this.revoking || !this.isConnected();
    setText(ui.approvalRevoke, this.revoking ? 'Taking back...' : 'Take back');
  }
}

/**
 * The memory panel: the facts the brain keeps between sessions, from memory.items, each with a Delete
 * button. Opening the panel sends memory.list; a Delete click asks the user first, then sends
 * memory.delete, which the brain answers with memory.items. Fact texts come from the user's speech
 * through the voice model, so they go in with textContent.
 */
export class MemoryPanel {
  /** ui holds the panel's elements (see main.js); send(message) says whether a message went out. */
  constructor(ui, { isConnected, send, notify }) {
    this.ui = ui;
    this.isConnected = isConnected;
    this.send = send;
    this.notify = notify;
    this.open = false;
    // The last memory.items list, or null before the first answer.
    this.items = null;
    this.loading = false;
    // memory_id -> its Delete button, for the facts drawn now.
    this.buttons = new Map();
    // Ids of the facts whose memory.delete went out and whose memory.items answer has not come yet.
    this.deleting = new Set();
  }

  toggle() {
    if (this.open) {
      this.open = false;
      this.render();
    } else {
      this.open = true;
      this.refresh();
    }
  }

  /** Ask the brain for the list; the panel shows the last one until the answer comes. */
  refresh() {
    this.loading = this.send({ type: 'memory.list' });
    this.render();
  }

  /** memory.items: the brain's current list, also the answer to a memory.delete. */
  onItems(items) {
    this.items = items;
    this.loading = false;
    this.deleting.clear();
    this.draw();
  }

  /** memory.added: the open panel asks for the list again, so the new fact shows with its time. */
  onAdded() {
    if (this.open) this.refresh();
  }

  /** A new welcome: the brain may have restarted, and answers sent on the old socket may be lost. */
  onWelcome() {
    this.deleting.clear();
    if (this.open) this.refresh();
    else this.draw();
  }

  /**
   * The brain refused a memory request: memory is off (memory_off), or a control job was running
   * (control_running). No memory.items answers it, so the panel stops waiting and says why.
   */
  onRefused(reason) {
    if (!this.loading && this.deleting.size === 0) return;
    this.loading = false;
    this.deleting.clear();
    this.draw();
    setText(this.ui.memoryStatus, reason);
  }

  /** The socket is gone, so no answer to a pending list or delete can arrive. */
  onSocketLost() {
    this.loading = false;
    this.deleting.clear();
    this.draw();
  }

  /** The Delete button of one fact: after the user agrees, ask the brain to forget it. */
  remove(item) {
    if (this.deleting.has(item.memory_id)) return;
    if (!window.confirm(`Delete this memory? Jarvis will no longer be told: "${item.text}"`)) return;
    if (!this.send({ type: 'memory.delete', memory_id: item.memory_id })) {
      this.notify('Not connected to the brain: nothing was deleted.');
      return;
    }
    this.deleting.add(item.memory_id);
    this.render();
  }

  /** Rebuild the list from this.items, then render. */
  draw() {
    this.buttons.clear();
    this.ui.memoryList.replaceChildren(
      ...(this.items ?? []).map((item) => {
        const element = document.createElement('li');
        element.className = 'memory-item';
        element.dataset.memoryId = item.memory_id;
        const text = document.createElement('span');
        text.className = 'memory-text';
        text.textContent = item.text;
        const created = document.createElement('span');
        created.className = 'memory-created';
        created.textContent = formatCreated(item.created);
        const remove = cardButton('memory-delete', 'Delete');
        remove.addEventListener('click', () => this.remove(item));
        this.buttons.set(item.memory_id, remove);
        element.append(text, created, remove);
        return element;
      }),
    );
    this.render();
  }

  render() {
    const ui = this.ui;
    ui.memoryButton.textContent = this.open ? 'Hide memory' : 'Memory';
    ui.memoryPanel.hidden = !this.open;
    const connected = this.isConnected();
    let status;
    if (this.items === null) status = this.loading ? 'Loading...' : connected ? '' : 'Not connected to the brain.';
    else if (this.items.length === 0) status = 'Jarvis remembers nothing yet.';
    else status = `${this.items.length} ${this.items.length === 1 ? 'fact' : 'facts'}`;
    setText(ui.memoryStatus, status);
    for (const [id, button] of this.buttons) {
      const deleting = this.deleting.has(id);
      button.disabled = deleting || !connected;
      button.textContent = deleting ? 'Deleting...' : 'Delete';
    }
  }
}

/** The banner of a running control job: what it does and how the user stops it. */
function bannerText(job) {
  if (job.dryRun) return DRY_RUN_BANNER_TEXT;
  return job.app === null ? CONTROL_BANNER_TEXT : backgroundBannerText(job.app);
}

/** The task panel's line for what the job may do; a control job says whether it only looks or works in one app. */
function accessText(job) {
  if (job.access === CONTROL_ACCESS && job.dryRun) return DRY_RUN_ACCESS_TEXT;
  if (job.access === CONTROL_ACCESS && job.app !== null) return backgroundAccessText(job.app);
  return ACCESS_TEXT[job.access] ?? `access ${job.access}`;
}

/** Whether an ended job offers an undo: only when the brain says so, and never for a control job. */
function undoOffered(job, undo) {
  if (undo !== true) return false;
  if (job.access === CONTROL_ACCESS) {
    console.error(`the brain offered an undo for control job ${job.id}; a control job cannot be undone, so none is shown`);
    return false;
  }
  return true;
}

/** Whether a key event's target uses Space itself: a text field, a list, a button, a summary or editable content. */
function takesSpace(target) {
  return ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON', 'SUMMARY'].includes(target?.tagName) || target?.isContentEditable === true;
}

function cardButton(className, label) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = label;
  return button;
}

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

/** The page's controller. `ui` holds the page's elements (see main.js); url is the brain's WebSocket URL. */
export class App {
  constructor({ ui, url, token }) {
    this.ui = ui;
    this.sender = new Sender();
    this.engine = null;
    this.stream = null;
    this.starting = false;
    this.startCancelled = false;
    this.liveRequested = false;
    this.haltRequested = false;
    this.needsAudioRestart = false;
    this.link = 'connecting';
    // The close code of the socket the connection is reconnecting from, or null.
    this.closeCode = null;
    this.brain = { live: 'off', halted: false };
    // The brain's frame pacing (capture.pace or welcome.sync.pace). Until a welcome, no frames.
    this.pace = { screen_fps: 0, camera_fps: 0, heartbeat_s: 30 };
    // The shared window (a ScreenShare) while sharing, else null. Nothing is kept between shares.
    this.share = null;
    this.shareStarting = false;
    this.screenFrames = 0;
    // The camera (a Camera) while it is on, else null. It is off on every page load.
    this.camera = null;
    this.cameraStarting = false;
    this.cameraFrames = 0;
    // The last usage message of this brain session, or null: the cost meter is hidden until one comes.
    this.usage = null;
    // Response numbers are the u16 wire values. latestBegun is the newest response handed to the player;
    // voice for flushedResponse or older is dropped.
    this.latestBegun = null;
    this.flushedResponse = null;
    // Responses handed to the player that it has neither finished nor flushed, oldest first.
    this.unfinished = [];
    this.rttMs = null;
    this.underruns = 0;
    this.bufferedMs = 0;
    // The player's last reported position {response, playedMs}, for when the player itself is lost.
    this.lastPlaying = null;
    // Transcript turns restart at 0 in every brain session, so line keys include the session id.
    this.transcriptSession = '';
    this.lines = new Map();
    this.localLines = 0;
    this.picture = null;
    this.loadingPicture = null;
    this.freshChat = false;
    this.temporary = false;
    this.chatId = crypto.randomUUID();
    this.history = new ChatHistory(ui, this);
    this.previousJob = null;
    // Voice tool calls in progress: call_id -> name. They drive the status line under the transcript.
    this.runningTools = new Map();
    this.toolNoticeTimer = null;
    // Ids of snapshots being encoded. snapshot.cancel removes one, so its image is never queued.
    this.encodingSnapshots = new Set();
    this.lastEscAt = -Infinity;
    this.micLightTimer = null;
    this.tasks = new TaskPanel(ui, { isConnected: () => this.link === 'open' });
    this.confirms = new ConfirmCards(ui.confirmList, {
      isConnected: () => this.link === 'open',
      reply: (confirmId, yes, via, remember) => this.answerConfirm(confirmId, yes, via, remember),
      isDryRun: (jobId) => this.tasks.isDryRun(jobId),
    });
    this.memory = new MemoryPanel(ui, {
      isConnected: () => this.link === 'open',
      send: (message) => this.conn.sendJson(message),
      notify: (text) => this.showNotice(text),
    });
    this.settings = new SettingsPanel(ui, {
      isConnected: () => this.link === 'open',
      isLive: () => this.liveRequested,
      send: (message) => this.conn.sendJson(message),
      onRestarting: () => this.onSettingsRestarting(),
      notify: (text) => this.showSystemLine(text),
    });
    this.approvals = new ApprovalsLine(ui, {
      isConnected: () => this.link === 'open',
      send: (message) => this.conn.sendJson(message),
      notify: (text) => this.showNotice(text),
    });
    this.conn = new Connection({
      url,
      token,
      version: CLIENT_VERSION,
      micRates: MIC_RATES,
      handlers: {
        onStatus: (status, detail) => this.onLinkStatus(status, detail),
        onJson: (message) => this.onJson(message),
        onFrame: (frame) => this.onFrame(frame),
        onRtt: (ms) => {
          this.rttMs = ms;
          this.renderStats();
        },
        onSocketLost: () => this.onSocketLost(),
      },
    });
  }

  run() {
    this.ui.startButton.addEventListener('click', () => (this.liveRequested ? this.stop() : this.start()));
    this.ui.shareButton.addEventListener('click', () => (this.share !== null ? this.stopSharing() : this.startSharing()));
    this.ui.cameraButton.addEventListener('click', () => (this.camera !== null ? this.stopCamera() : this.startCamera()));
    this.ui.haltButton.addEventListener('click', () => this.halt('stop button'));
    this.ui.interruptButton.addEventListener('click', () => this.interrupt());
    this.ui.resumeButton.addEventListener('click', () => this.onResumeClick());
    this.ui.wakeButton.addEventListener('click', () => this.wake('click'));
    this.ui.copyTranscript.addEventListener('click', () => this.copyConversation());
    this.ui.memoryButton.addEventListener('click', () => this.memory.toggle());
    this.ui.settingsButton.addEventListener('click', () => this.settings.toggle());
    this.ui.settingsCancel.addEventListener('click', () => this.settings.cancel());
    this.ui.settingsApply.addEventListener('click', () => this.settings.apply());
    this.ui.taskStop.addEventListener('click', () => this.stopJob());
    this.ui.taskUndo.addEventListener('click', () => this.undoJob());
    this.ui.approvalRevoke.addEventListener('click', () => this.approvals.revoke());
    this.ui.starters.addEventListener('click', (event) => {
      if (event.target.dataset.draft) this.insertDraft(event.target.dataset.draft);
    });
    this.ui.textInput.addEventListener('input', () => this.renderComposer());
    this.ui.newChat.addEventListener('click', () => this.newChat());
    this.ui.attachPicture.addEventListener('click', () => this.ui.imageFile.click());
    this.ui.imageFile.addEventListener('change', () => {
      this.attachPicture(this.ui.imageFile.files[0]);
      this.ui.imageFile.value = '';
    });
    this.ui.removePicture.addEventListener('click', () => this.clearPicture());
    this.ui.pictureDialog.addEventListener('close', () => {
      this.ui.picturePreview.removeAttribute('src');
      this.ui.savePicture.removeAttribute('href');
    });
    this.ui.textForm.addEventListener('dragover', (event) => {
      if (event.dataTransfer.types.includes('Files')) event.preventDefault();
    });
    for (const type of ['paste', 'drop']) {
      this.ui.textForm.addEventListener(type, (event) => {
        const files = (event.clipboardData ?? event.dataTransfer).files;
        if (!files.length) return;
        event.preventDefault();
        if (files.length > 1) this.showNotice('Attach one image per message.');
        else this.attachPicture(files[0]);
      });
    }
    this.ui.textForm.addEventListener('submit', (event) => {
      event.preventDefault();
      this.sendText();
    });
    window.addEventListener('keydown', (event) => this.onKey(event), true);
    document.addEventListener('visibilitychange', () => this.onVisibility());
    window.addEventListener('pointerdown', () => this.restartAudioIfNeeded(), true);
    window.addEventListener('keydown', () => this.restartAudioIfNeeded(), true);
    this.conn.start();
    this.render();
  }

  get halted() {
    return this.haltRequested || this.brain.halted;
  }

  // ---- connection ----

  onLinkStatus(status, detail) {
    this.link = status;
    if (status !== 'open') this.startCancelled = true;
    this.closeCode = status === 'reconnecting' ? detail?.code ?? null : null;
    if (status === 'open') this.onWelcome(detail);
    else if (status === 'failed') {
      // The connection is gone for good, so nothing could receive the window or the camera: stop both.
      this.releaseShare();
      this.releaseCamera();
      this.showNotice(detail);
      this.settings.onLinkFailed();
    }
    this.render();
  }

  onWelcome(welcome) {
    this.clearNotice();
    this.brain = { live: this.brain.live, halted: welcome.sync.halted };
    // A new brain session (an Apply restart, or a brain started again) knows nothing of a STOP pressed on this
    // page, so it is told first.
    if (!welcome.resumed && this.haltRequested) this.conn.sendJson({ type: 'halt', reason: HALT_AFTER_RESTART_REASON });
    if (!welcome.resumed) {
      // A new brain session numbers its responses from 1 again.
      this.latestBegun = null;
      this.flushedResponse = null;
      this.unfinished = [];
      this.lastPlaying = null;
      this.engine?.toPlayer({ type: 'reset' });
      // A new brain session has its own session dollars; the meter waits for its first usage message.
      this.usage = null;
    }
    this.transcriptSession = welcome.session_id;
    if (this.engine !== null) this.engine.configure(welcome.audio);
    this.setPace(welcome.sync.pace);
    // A job outlives the voice session and the socket, so the panel is redrawn from the brain's state.
    this.tasks.sync(welcome.sync.jobs.filter((job) => job.job_id !== this.previousJob || LIVE_JOB_STATES.has(job.state)));
    // A page stopped with STOP shows no card: a confirmation the brain still holds then times out as not allowed.
    this.confirms.sync(this.halted ? [] : welcome.sync.confirms);
    this.approvals.onApprovals(welcome.sync.approvals ?? []);
    this.memory.onWelcome();
    this.settings.onWelcome();
    // The voice may have changed with an Apply restart; the brain sends a voice without vision no frames.
    if (welcome.caps.video === 'none' && this.camera !== null) this.showNotice(BLIND_CAMERA_NOTICE);
    // Frames queued for the old socket were dropped, so the brain may lack the current view.
    this.share?.forceFrame();
    // End session may have been clicked while the socket was down, so its live.stop never arrived.
    if (!this.liveRequested && welcome.resumed) this.conn.sendJson({ type: 'live.stop' });
    // Media states sent while the socket was down were lost, and a new brain session knows nothing of
    // this page's mic, screen and camera, so the brain is told on every welcome, before going live.
    this.sendMediaState();
    if (this.liveRequested && !welcome.resumed && !this.halted) this.sendLiveStart();
  }

  onSocketLost() {
    // The rest of a response cannot arrive on a dead socket, so stop playing it. The result is kept in
    // the player, so a resumed session's audio.flush for it gets the right played_ms.
    this.flushLocally();
    // Frame and snapshot pieces queued for the dead socket would arrive stale, or split across two
    // sockets. The brain cannot be told on a dead socket; it times the snapshot out.
    this.sender.dropFrames(Kind.SCREEN);
    this.sender.dropFrames(Kind.CAMERA);
    this.sender.dropSnapshots();
    // A tool's final phase may have been lost with the socket, which would leave the line up forever.
    this.runningTools.clear();
    this.renderToolStatus();
    this.renderMicLight(false);
    // The answer to a task.undo may have been lost with the socket; the next welcome says whether undo is still offered.
    this.tasks.stopUndoing();
    this.history.close();
    this.memory.onSocketLost();
    this.settings.onSocketLost();
    this.approvals.onSocketLost();
  }

  /**
   * The brain accepted new settings and restarts: the conversation ends there, so the page ends its live
   * session too (mic, window, camera). The user clicks Start again after the restart.
   */
  onSettingsRestarting() {
    if (this.liveRequested) this.stop();
    // Permissions for this session end with the old session; the next welcome lists what holds after the restart.
    this.approvals.onApprovals([]);
  }

  onJson(message) {
    switch (message.type) {
      case 'history.result':
        this.history.receive(message);
        return;
      case 'state':
        // A halt the brain made itself (the spoken stop phrase) pauses frames as STOP does.
        if (message.halted && !this.brain.halted) {
          this.startCancelled = true;
          this.sender.dropFrames(Kind.SCREEN);
          this.sender.dropFrames(Kind.CAMERA);
        }
        this.brain = { live: message.live, halted: message.halted };
        this.render();
        break;
      case 'transcript':
        this.onTranscript(message);
        break;
      case 'audio.begin':
        this.onAudioBegin(message.response);
        break;
      case 'audio.end':
        this.onAudioEnd(message.response, message.total_samples);
        break;
      case 'audio.flush':
        this.onAudioFlush(message.response);
        break;
      case 'capture.pace':
        this.setPace(message);
        break;
      case 'snapshot.request':
        this.onSnapshotRequest(message);
        break;
      case 'snapshot.cancel':
        this.onSnapshotCancel(message);
        break;
      case 'tool':
        this.onTool(message);
        break;
      case 'task':
        this.tasks.onTask(message);
        // The Share and Camera buttons depend on whether a control job runs.
        this.render();
        break;
      case 'confirm.request':
        if (this.halted) console.info(`confirmation ${message.confirm_id} not shown: Jarvis is stopped`);
        else this.confirms.open(message);
        break;
      case 'confirm.closed':
        this.confirms.close(message.confirm_id, message.outcome);
        break;
      case 'approvals':
        this.approvals.onApprovals(message.approvals);
        break;
      case 'cursor':
        this.tasks.onCursor(message);
        break;
      case 'job.frame':
        // The Mac app's Scope lens shows these; the page keeps its one cursor line and never holds frames.
        break;
      case 'memory.items':
        this.memory.onItems(message.items);
        break;
      case 'memory.added':
        this.showSystemLine(`remembered: ${message.text}`);
        this.memory.onAdded();
        break;
      case 'usage':
        this.usage = message;
        this.renderCost();
        break;
      case 'settings':
        this.settings.onSettings(message);
        this.render();
        break;
      case 'settings.result':
        this.settings.onResult(message);
        break;
      case 'error':
        if (message.code === UNDO_FAILED_CODE) this.tasks.stopUndoing();
        if (MEMORY_REFUSED_CODES.has(message.code)) this.memory.onRefused(message.message);
        if (SETTINGS_REFUSED_CODES.has(message.code)) this.settings.onRefused(message.message);
        this.showSystemLine(`brain error ${message.code}: ${message.message}`);
        if (message.code === VOICE_UNAVAILABLE_CODE && this.liveRequested) {
          // The live run cannot start: the mic is released, and a reconnect does not ask again.
          this.stop();
          this.showNotice(message.message);
        }
        if (message.fatal) this.showNotice(`The brain reported a fatal error (${message.code}): ${message.message}`);
        break;
      default:
        console.info(`ignoring brain message "${message.type}": this client does not handle it`);
    }
  }

  // ---- voice ----

  isFlushed(response) {
    return this.flushedResponse !== null && !responseNewer(response, this.flushedResponse);
  }

  acceptsVoice(response, what) {
    if (this.halted || this.isFlushed(response)) return false;
    if (this.engine === null) {
      console.warn(`dropping ${what} for response ${response}: audio is not started`);
      return false;
    }
    return true;
  }

  onAudioBegin(response) {
    if (!this.acceptsVoice(response, 'audio.begin')) return;
    this.engine.toPlayer({ type: 'begin', response });
    this.latestBegun = response;
    this.unfinished.push(response);
  }

  onFrame(frame) {
    if (frame.kind !== Kind.VOICE) {
      console.error(`brain sent a binary frame of kind ${frame.kind}; only kind ${Kind.VOICE} goes brain to client`);
      return;
    }
    const response = frame.stream;
    if (!this.acceptsVoice(response, 'voice audio')) return;
    if (response !== this.latestBegun) {
      console.error(`voice audio for response ${response} without audio.begin`);
      return;
    }
    const pcm = frame.payload.slice().buffer;
    this.engine.toPlayer({ type: 'chunk', response, pcm }, [pcm]);
  }

  onAudioEnd(response, totalSamples) {
    if (!this.acceptsVoice(response, 'audio.end')) return;
    this.engine.toPlayer({ type: 'end', response, totalSamples });
  }

  onAudioFlush(response) {
    this.markFlushed(response);
    if (this.engine === null) {
      this.conn.sendJson({ type: 'playback', response, played_ms: 0, state: 'flushed', underruns: 0 });
      return;
    }
    this.engine.toPlayer({ type: 'flush', response, reply: true, latencyMs: this.engine.outputLatencyMs });
  }

  markFlushed(response) {
    if (this.flushedResponse === null || responseNewer(response, this.flushedResponse)) this.flushedResponse = response;
    this.unfinished = this.unfinished.filter((r) => !this.isFlushed(r));
  }

  /** Silence the player now without telling the brain; used on halt and on a lost socket. */
  flushLocally() {
    if (this.engine === null || this.latestBegun === null) return;
    this.markFlushed(this.latestBegun);
    this.engine.toPlayer({ type: 'flush', response: this.latestBegun, reply: false, latencyMs: this.engine.outputLatencyMs });
  }

  /**
   * A playback report for the brain. It carries the output delay in whole milliseconds (at most 1 s), so the
   * brain's echo guard knows how long Jarvis still sounds; a browser that gives no delay sends none.
   */
  playbackReport(message, state) {
    const report = { type: 'playback', response: message.response, played_ms: message.playedMs, state, underruns: message.underruns };
    const latencyMs = this.engine === null ? 0 : this.engine.outputLatencyMs;
    if (Number.isFinite(latencyMs)) report.latency_ms = Math.round(Math.max(0, Math.min(1000, latencyMs)));
    return report;
  }

  onWorkletMessage(source, message) {
    switch (message.type) {
      case 'done':
        this.unfinished = this.unfinished.filter((r) => r !== message.response);
        this.conn.sendJson(this.playbackReport(message, 'done'));
        break;
      case 'flushed':
        if (message.reply) {
          this.conn.sendJson(this.playbackReport(message, 'flushed'));
        }
        break;
      case 'stats':
        this.underruns = message.underruns;
        this.bufferedMs = message.bufferedMs;
        this.lastPlaying = message.playing;
        this.renderStats();
        break;
      case 'mismatch':
        console.error(`audio.end for response ${message.response} says ${message.totalSamples} samples, but ${message.received} arrived`);
        this.showSystemLine(`audio mismatch on response ${message.response}: ${message.received} of ${message.totalSamples} samples arrived`);
        break;
      case 'error':
        console.error(message.message);
        this.showSystemLine(message.message);
        break;
      default:
        console.error(`unknown message from the ${source} worklet:`, message);
    }
  }

  onMicChunk(pcm) {
    const socket = this.conn.socket;
    if (socket === null) return;
    const upload = this.liveRequested && !this.halted && UPLOAD_STATES.has(this.brain.live);
    const { audio } = this.sender.tick(socket, upload ? pcm : null);
    if (audio) this.renderMicLight(true);
    // The mic chunks (every 20 ms) also drive the screen change gate: worklet messages keep arriving
    // when this tab is hidden, which is the usual case while the user works in the shared window,
    // whereas timers in a hidden tab are throttled. It runs after the chunk is sent, so screen work
    // never delays audio. The camera's pacer runs on the same beat.
    if (!this.liveRequested || this.halted) return;
    if (this.share !== null) this.share.poll((frameId, jpeg) => this.offerScreenFrame(frameId, jpeg));
    if (this.camera !== null) this.camera.poll((frameId, jpeg) => this.offerCameraFrame(frameId, jpeg));
  }

  // ---- screen ----

  setPace(pace) {
    this.pace = { screen_fps: pace.screen_fps, camera_fps: pace.camera_fps, heartbeat_s: pace.heartbeat_s };
    this.share?.setPace(this.pace);
    this.camera?.setPace(this.pace);
    // No frame may reach the brain after it set its source's rate to 0, not even one already queued.
    if (this.pace.screen_fps === 0) this.sender.dropFrames(Kind.SCREEN);
    if (this.pace.camera_fps === 0) this.sender.dropFrames(Kind.CAMERA);
    this.renderStats();
  }

  /** Queue an encoded frame unless sharing, the session, the pace or the socket ended while it was encoding. */
  offerScreenFrame(frameId, jpeg) {
    if (this.share === null || !this.liveRequested || this.halted || this.pace.screen_fps === 0 || this.conn.socket === null) return false;
    this.sender.enqueueFrame(Kind.SCREEN, frameId, jpeg);
    this.screenFrames += 1;
    this.renderStats();
    return true;
  }

  async startSharing() {
    if (this.share !== null || this.shareStarting || !this.liveRequested || this.tasks.controlRunning()) return;
    this.shareStarting = true;
    this.render();
    let share;
    try {
      share = await ScreenShare.open({
        onEnded: () => this.stopSharing(),
        onError: (err) => {
          console.error('screen sharing failed:', err);
          this.stopSharing();
          this.showNotice(`Window sharing stopped because a frame could not be read or encoded: ${err.message}`);
        },
      });
    } catch (err) {
      this.shareStarting = false;
      if (err instanceof ShareRefused) this.showNotice(err.message);
      else this.showNotice(`Window sharing did not start: ${err.message}`);
      this.render();
      return;
    }
    this.shareStarting = false;
    if (!this.liveRequested || this.link === 'failed') {
      // The session ended, or the connection failed for good, while the picker was open.
      share.stop();
      this.render();
      return;
    }
    this.clearNotice();
    this.share = share;
    this.screenFrames = 0;
    share.setPace(this.pace);
    this.sendMediaState();
    console.info(`sharing a ${share.surface} of ${share.width}x${share.height} px`);
    this.render();
  }

  stopSharing() {
    if (this.share === null) return;
    this.releaseShare();
    this.sendMediaState();
    this.render();
  }

  /** Stop the capture and forget its queued frames and snapshots; only the snapshots are reported. */
  releaseShare() {
    if (this.share === null) return;
    this.share.stop();
    this.share = null;
    this.sender.dropFrames(Kind.SCREEN);
    this.abandonSnapshots(SnapshotReason.NOT_SHARING, 'the user stopped sharing the window');
  }

  // ---- camera ----

  /** Queue an encoded camera frame unless the camera, the session, the pace or the socket ended meanwhile. */
  offerCameraFrame(frameId, jpeg) {
    if (this.camera === null || !this.liveRequested || this.halted || this.pace.camera_fps === 0 || this.conn.socket === null) return false;
    this.sender.enqueueFrame(Kind.CAMERA, frameId, jpeg);
    this.cameraFrames += 1;
    this.renderStats();
    return true;
  }

  async startCamera() {
    if (this.camera !== null || this.cameraStarting || !this.liveRequested || this.tasks.controlRunning()) return;
    this.cameraStarting = true;
    this.render();
    let camera;
    try {
      camera = await Camera.open({
        onEnded: () => this.stopCamera(),
        onError: (err) => {
          console.error('the camera failed:', err);
          this.stopCamera();
          this.showNotice(`The camera was turned off because a frame could not be read or encoded: ${err.message}`);
        },
      });
    } catch (err) {
      this.cameraStarting = false;
      if (err instanceof CameraRefused) this.showNotice(err.message);
      else this.showNotice(`The camera did not start: ${err.message}`);
      this.render();
      return;
    }
    this.cameraStarting = false;
    if (!this.liveRequested || this.link === 'failed') {
      // The session ended, or the connection failed for good, while the camera was opening.
      camera.stop();
      this.render();
      return;
    }
    // The brain sends no frames to a voice model without vision; the user should not think it sees.
    if (this.conn.welcome?.caps.video === 'none') {
      this.showNotice(BLIND_CAMERA_NOTICE);
    } else {
      this.clearNotice();
    }
    this.camera = camera;
    this.cameraFrames = 0;
    camera.setPace(this.pace);
    this.ui.cameraPreview.srcObject = camera.stream;
    this.sendMediaState();
    console.info(`camera on: ${camera.label}`);
    this.render();
  }

  stopCamera() {
    if (this.camera === null) return;
    this.releaseCamera();
    this.sendMediaState();
    this.render();
  }

  /** Turn the camera off, empty the preview and forget queued camera frames, even one partly sent. */
  releaseCamera() {
    if (this.camera === null) return;
    this.camera.stop();
    this.camera = null;
    this.ui.cameraPreview.srcObject = null;
    this.sender.dropFrames(Kind.CAMERA);
  }

  // ---- snapshots (look_closely) ----

  /**
   * Answer snapshot.request{id, source}: the shared window's newest frame at native resolution as kind-5
   * pieces, or snapshot.failed{id, reason} at once, so the brain never waits for its timeout when the
   * snapshot cannot come.
   */
  async onSnapshotRequest({ id, source }) {
    if (!Number.isInteger(id) || id < 0 || id > U16_MAX) {
      console.error(`brain sent snapshot.request with id ${id}, which is not a u16; it cannot be answered`);
      return;
    }
    if (source !== 'screen') return this.failSnapshot(id, SnapshotReason.CAPTURE_FAILED, `this client has no ${source} to snapshot`);
    if (this.halted) return this.failSnapshot(id, SnapshotReason.CAPTURE_FAILED, 'Jarvis is stopped');
    const share = this.share;
    if (share === null) return this.failSnapshot(id, SnapshotReason.NOT_SHARING, 'nothing is shared');
    const socket = this.conn.socket;
    this.encodingSnapshots.add(id);
    let image;
    try {
      image = await share.snapshot();
    } catch (err) {
      this.encodingSnapshots.delete(id);
      console.error(`snapshot ${id} failed:`, err.message);
      return this.failSnapshot(id, SnapshotReason.CAPTURE_FAILED, err instanceof SnapshotFailed ? err.message : 'the browser could not capture the shared window');
    }
    if (!this.encodingSnapshots.delete(id)) {
      console.info(`snapshot ${id} dropped after encoding: the brain cancelled it`);
      return;
    }
    if (this.conn.socket !== socket) {
      // The request belongs to a socket that is gone; pieces on a new one would answer nothing.
      console.warn(`snapshot ${id} dropped: the connection changed while it was encoded`);
      return;
    }
    if (this.share !== share) return this.failSnapshot(id, SnapshotReason.NOT_SHARING, 'the user stopped sharing the window');
    if (this.halted) return this.failSnapshot(id, SnapshotReason.CAPTURE_FAILED, 'Jarvis is stopped');
    this.sender.enqueueSnapshot(id, image.bytes);
    console.info(`snapshot ${id}: ${image.type} ${image.width}x${image.height} px, ${image.bytes.byteLength} bytes queued`);
  }

  /** snapshot.cancel{id}: the brain stopped waiting, so the rest of that snapshot is not sent. */
  onSnapshotCancel({ id }) {
    const encoding = this.encodingSnapshots.delete(id);
    const queued = this.sender.dropSnapshot(id);
    if (encoding || queued) console.info(`snapshot ${id} cancelled by the brain while ${encoding ? 'encoding' : 'sending'}`);
  }

  /** Tell the brain snapshot id will not come. reason is a SnapshotReason code; detail is for the console. */
  failSnapshot(id, reason, detail) {
    console.info(`snapshot ${id} failed (${reason}): ${detail}`);
    this.conn.sendJson({ type: 'snapshot.failed', id, reason });
  }

  /** Drop queued snapshots, even one partly sent, and tell the brain each one will not complete. */
  abandonSnapshots(reason, detail) {
    for (const id of this.sender.dropSnapshots()) this.failSnapshot(id, reason, detail);
  }

  // ---- tools ----

  /** A tool message {call_id, name, phase, text}: running tools show a status line; errors show briefly. */
  onTool({ call_id: callId, name, phase, text }) {
    if (phase === 'start') {
      this.runningTools.set(callId, name);
      this.renderToolStatus();
      return;
    }
    this.runningTools.delete(callId);
    if (phase === 'error' || phase === 'denied') this.renderToolStatus(text === '' ? `${name} ${phase === 'error' ? 'failed' : 'was refused'}` : text);
    else this.renderToolStatus();
  }

  /**
   * Show noticeText for TOOL_NOTICE_MS when given; otherwise the newest running tool, else the notice
   * still on screen, else nothing.
   */
  renderToolStatus(noticeText = null) {
    const status = this.ui.toolStatus;
    if (noticeText !== null) {
      clearTimeout(this.toolNoticeTimer);
      status.textContent = noticeText;
      status.dataset.kind = 'notice';
      status.hidden = false;
      this.toolNoticeTimer = setTimeout(() => {
        this.toolNoticeTimer = null;
        this.renderToolStatus();
      }, TOOL_NOTICE_MS);
      return;
    }
    const running = [...this.runningTools.values()].at(-1);
    if (running !== undefined) {
      clearTimeout(this.toolNoticeTimer);
      this.toolNoticeTimer = null;
      status.textContent = TOOL_RUNNING_TEXT[running] ?? `Running ${running}...`;
      status.dataset.kind = 'running';
      status.hidden = false;
      return;
    }
    if (this.toolNoticeTimer !== null) return;
    status.textContent = '';
    status.dataset.kind = '';
    status.hidden = true;
  }

  /** Tell the brain what is captured. If the socket is down, the next welcome sends it again. */
  sendMediaState() {
    const message = {
      type: 'media.state',
      mic: this.liveRequested ? 'on' : 'muted',
      screen: this.share !== null ? 'on' : 'off',
      camera: this.camera !== null ? 'on' : 'off',
    };
    if (this.share !== null && this.share.width !== null && this.share.height !== null) {
      message.w = this.share.width;
      message.h = this.share.height;
    }
    // The page shares single windows only (capture.js refuses a whole screen).
    if (this.share !== null) message.share = 'window';
    this.conn.sendJson(message);
  }

  // ---- user actions ----

  /** The Stop job button: ask the brain to stop the running job; the panel waits for its "stopped". */
  stopJob() {
    const jobId = this.tasks.runningJobId;
    if (jobId === null) return;
    if (!this.conn.sendJson({ type: 'task.stop', job_id: jobId })) {
      this.showNotice('Not connected to the brain: the job was not stopped.');
      return;
    }
    this.tasks.markStopping();
  }

  /** The Undo changes button: after the user agrees, ask the brain to restore the ended job's write folders. */
  undoJob() {
    const jobId = this.tasks.undoJobId;
    if (jobId === null) return;
    const question = `Undo the changes of ${jobId}? Its folders go back to how they were before the job started. `
      + 'What is there now is kept next to each folder as a copy.';
    if (!window.confirm(question)) return;
    if (!this.conn.sendJson({ type: 'task.undo', job_id: jobId })) {
      this.showNotice('Not connected to the brain: nothing was undone.');
      return;
    }
    this.tasks.markUndoing();
  }

  /**
   * Send the user's answer to a confirmation card, with remember for Allow for this session; false when it
   * could not go out.
   */
  answerConfirm(confirmId, yes, via, remember = null) {
    const message = { type: 'confirm.reply', confirm_id: confirmId, yes, via };
    if (remember !== null) message.remember = remember;
    if (!this.conn.sendJson(message)) {
      this.showNotice('Not connected to the brain: your answer was not sent.');
      return false;
    }
    return true;
  }

  async start() {
    const welcome = this.conn.welcome;
    if (this.starting || this.liveRequested || welcome === null || this.brain.live === 'capped') return;
    this.startCancelled = false;
    this.starting = true;
    this.render();
    let ctx;
    try {
      ctx = new AudioContext({ latencyHint: 'interactive' });
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      // Permission and audio worklets can both take time. A STOP in either wait wins over Start.
      if (!this.startCancelled) this.engine = await this.createEngine(ctx);
      if (this.startCancelled || this.brain.live === 'capped') {
        this.releaseMic();
        if (this.engine) await this.engine.close();
        else await ctx.close();
        this.engine = null;
        this.starting = false;
        this.render();
        return;
      }
    } catch (err) {
      this.releaseMic();
      this.engine = null;
      if (ctx && ctx.state !== 'closed') await ctx.close().catch(() => {});
      this.starting = false;
      if (!this.startCancelled) this.showNotice(`Could not start audio: ${err.message}`);
      this.render();
      return;
    }
    this.starting = false;
    this.liveRequested = true;
    this.clearNotice();
    // Start is the user's own go-ahead, so it lifts a STOP pressed before this live run. Otherwise the
    // run begins stopped and the mic, typed text and screen are ignored without an obvious reason.
    if (this.halted) this.resume();
    this.sendMediaState();
    this.sendLiveStart();
    this.render();
  }

  sendLiveStart() {
    const message = { type: 'live.start' };
    if (this.freshChat || this.temporary) message.fresh = true;
    if (this.temporary) message.temporary = true;
    else if (this.conn.welcome?.caps.history) message.chat = this.chatId;
    this.conn.sendJson(message);
  }

  async newChat({ chat = null, lines = [], temporary = false } = {}) {
    if (this.link !== 'open' || this.starting || LIVE_JOB_STATES.has(this.tasks.job?.state)) return;
    const change = temporary ? 'Start a temporary chat without history or memory?' : chat ? 'Open this saved chat?' : 'Start a new chat without loading saved memories?';
    const warning = this.temporary ? 'The current temporary chat will be lost.' : 'This ends the session and clears drafts. Saved chats and files are kept.';
    if (!window.confirm(change + ' ' + warning)) return;
    this.history.close();
    this.chatId = chat ?? crypto.randomUUID();
    this.temporary = temporary;
    // Retire permissions granted for this session, even when the voice has already ended.
    this.conn.sendJson({ type: 'halt', reason: 'new chat' });
    const stopped = this.stop();
    this.previousJob = this.tasks.job?.id ?? this.previousJob;
    this.tasks.clear();
    this.confirms.sync([]);
    this.approvals.onApprovals([]);
    if (this.memory.open) this.memory.toggle();
    this.brain = { live: 'off', halted: false };
    this.haltRequested = false;
    this.freshChat = true;
    this.lines.clear();
    this.ui.transcript.replaceChildren();
    this.localLines = 0;
    this.lastEscAt = -Infinity;
    this.usage = null;
    this.ui.copyTranscript.hidden = true;
    this.ui.textInput.value = '';
    this.clearPicture();
    this.clearNotice();
    this.conn.newSession();
    for (const line of lines) {
      this.showTranscript('archive:' + line.id, line.role, line.text, { final: true, cut: line.cut, image: line.image });
    }
    await stopped;
  }

  async createEngine(ctx) {
    const engine = await AudioEngine.create(ctx, this.stream, {
      onMicChunk: (pcm) => this.onMicChunk(pcm),
      onWorkletMessage: (source, message) => this.onWorkletMessage(source, message),
    });
    // The welcome may have changed while the worklets loaded; configure with the current one.
    const welcome = this.conn.welcome;
    if (welcome !== null) engine.configure(welcome.audio);
    return engine;
  }

  async stop() {
    this.startCancelled = true;
    if (this.liveRequested) this.freshChat = false;
    this.liveRequested = false;
    this.releaseShare();
    this.releaseCamera();
    // live.stop first: closing the live run discards the provider conversation and its images, whereas
    // screen or camera "off" during a live run would make the brain tell the model, which starts a reply.
    this.conn.sendJson({ type: 'live.stop' });
    this.sendMediaState();
    const engine = this.engine;
    this.engine = null;
    this.latestBegun = null;
    this.unfinished = [];
    this.lastPlaying = null;
    this.releaseMic();
    this.renderMicLight(false);
    this.render();
    if (engine !== null) await engine.close();
  }

  releaseMic() {
    for (const track of this.stream?.getTracks() ?? []) track.stop();
    this.stream = null;
  }

  halt(reason) {
    this.startCancelled = true;
    const sent = this.conn.sendJson({ type: 'halt', reason });
    this.haltRequested = true;
    this.flushLocally();
    // Frames pause while stopped; the window stays shared and the camera on until the user ends them.
    this.sender.dropFrames(Kind.SCREEN);
    this.sender.dropFrames(Kind.CAMERA);
    this.abandonSnapshots(SnapshotReason.CAPTURE_FAILED, 'Jarvis is stopped');
    // The brain closes every open confirmation on halt as not allowed; the page drops the cards at once.
    this.confirms.clear();
    if (!sent) this.showNotice('Not connected to the brain: STOP silenced this page but could not reach the brain.');
    this.render();
  }

  resume() {
    this.haltRequested = false;
    this.conn.sendJson({ type: 'resume' });
    this.clearNotice();
    this.render();
  }

  /**
   * The Resume button. At a cost cap the brain answers resume with one more allowance of the cap's size,
   * which spends money, so the user agrees to that first.
   */
  onResumeClick() {
    if (this.brain.live === 'capped' && !window.confirm(this.capQuestion())) return;
    this.resume();
  }

  /** The question before resuming at a cost cap, with the cap's amount when a usage message gave it. */
  capQuestion() {
    const usage = this.usage;
    if (usage !== null && usage.cap_day_usd > 0 && usage.usd_today >= usage.cap_day_usd) {
      return `Jarvis stopped at your daily cost limit of $${usage.cap_day_usd.toFixed(2)}. Resume and allow up to $${usage.cap_day_usd.toFixed(2)} more today?`;
    }
    if (usage !== null && usage.cap_hour_usd > 0 && usage.usd_hour >= usage.cap_hour_usd) {
      return `Jarvis stopped at your hourly cost limit of $${usage.cap_hour_usd.toFixed(2)}. Resume and allow up to $${usage.cap_hour_usd.toFixed(2)} more this hour?`;
    }
    return 'Jarvis stopped at a cost limit. Resume and allow it to spend one more allowance of the same size?';
  }

  /** Ask the brain to leave standby; reason is "click" or "space". */
  wake(reason) {
    if (this.brain.live !== 'standby' || this.halted) return;
    if (!this.conn.sendJson({ type: 'wake', reason })) this.showNotice('Not connected to the brain: Jarvis was not woken.');
  }

  /**
   * Ask the brain to stop the reply Jarvis is speaking (the Interrupt button or Space). The brain flushes the
   * player and goes back to listening; unlike STOP, tools and jobs go on.
   */
  interrupt() {
    if (this.brain.live !== 'speaking' || this.halted) return;
    if (!this.conn.sendJson({ type: 'interrupt' })) this.showNotice('Not connected to the brain: Jarvis was not interrupted.');
  }

  canSendText() {
    return this.link === 'open' && this.liveRequested && !this.halted && !this.tasks.controlRunning()
      && this.brain.live !== 'connecting' && UPLOAD_STATES.has(this.brain.live);
  }

  insertDraft(text) {
    if (this.ui.textInput.disabled || this.ui.textInput.value !== '') return;
    this.ui.textInput.value = text;
    this.ui.textInput.focus();
    this.renderComposer();
  }

  canAttachPicture() {
    const caps = this.conn.welcome?.caps;
    return this.link === 'open' && !this.tasks.controlRunning() && caps?.video !== 'none' && caps?.max_fps > 0;
  }

  clearPicture() {
    this.picture = null;
    this.loadingPicture = null;
    this.ui.pictureThumb.removeAttribute('src');
    this.renderComposer();
  }

  async attachPicture(file) {
    if (!file) return;
    if (!this.canAttachPicture()) {
      this.showNotice('Images require a connected voice with image support and no active app control.');
      return;
    }
    const ticket = Symbol();
    this.loadingPicture = ticket;
    this.picture = null;
    this.renderComposer();
    const image = await preparePicture(file).catch(() => null);
    if (this.loadingPicture !== ticket) return;
    this.loadingPicture = null;
    if (image === null) {
      this.showNotice('Choose a PNG, JPEG or WebP image up to 32 MB.');
      this.clearPicture();
      return;
    }
    this.picture = image;
    this.ui.pictureThumb.src = JPEG_PREFIX + image;
    this.renderComposer();
    this.ui.textInput.focus();
  }

  renderComposer() {
    const input = this.ui.textInput;
    input.disabled = this.link !== 'open';
    input.placeholder = this.halted ? 'Resume to send a message' : this.picture ? 'Ask about this image' : this.liveRequested ? 'Message Jarvis' : 'Draft a message';
    this.ui.starters.disabled = input.disabled || input.value !== '';
    this.ui.attachPicture.disabled = !this.canAttachPicture();
    this.ui.attachPicture.title = this.conn.welcome?.caps.video === 'none' ? 'This voice cannot see images' : 'Attach an image';
    this.ui.pictureDraft.hidden = !this.picture && !this.loadingPicture;
    this.ui.pictureThumb.hidden = !this.picture;
    setText(this.ui.pictureLabel, this.loadingPicture ? 'Preparing image…' : 'Image attached');
    this.ui.textSend.disabled = !this.canSendText() || !!this.loadingPicture || (this.picture ? !this.canAttachPicture() : input.value.trim() === '');
  }

  sendText() {
    const image = this.picture;
    if (this.loadingPicture || (image && !this.canAttachPicture())) return;
    const text = this.ui.textInput.value.trim() || (image ? 'What’s in this image?' : '');
    if (text === '') return;
    if (this.halted) {
      // The brain would refuse it; the text stays in the field for after Resume.
      this.showNotice('Jarvis is stopped: it does not listen, watch or read. Press Resume, then send again.');
      return;
    }
    if (!this.canSendText()) return;
    if (!this.conn.sendJson({ type: 'text', text, ...(image ? { image } : {}) })) {
      this.showNotice('Not connected to the brain: the text was not sent.');
      return;
    }
    this.localLines += 1;
    this.showTranscript(`typed:${this.localLines}`, 'typed', text, { final: true, image });
    this.ui.textInput.value = '';
    this.clearPicture();
  }

  onKey(event) {
    if (event.key === ' ') {
      // Space wakes Jarvis from standby and interrupts it while it speaks, unless it is meant for a field or a
      // button that has the focus.
      const live = this.brain.live;
      if (event.repeat || (live !== 'standby' && live !== 'speaking') || this.halted || takesSpace(event.target)) return;
      event.preventDefault();
      if (live === 'standby') this.wake('space');
      else this.interrupt();
      return;
    }
    if (event.key !== 'Escape' || event.repeat) return;
    const now = performance.now();
    if (now - this.lastEscAt <= ESC_WINDOW_MS) {
      this.lastEscAt = -Infinity;
      this.halt('escape twice');
    } else {
      this.lastEscAt = now;
    }
  }

  onVisibility() {
    if (document.visibilityState !== 'visible' || this.engine === null || this.engine.running) return;
    this.needsAudioRestart = true;
    this.showNotice('The browser paused audio while the tab was hidden. Click anywhere or press a key to restart it.');
  }

  async restartAudioIfNeeded() {
    if (!this.needsAudioRestart || this.engine === null) return;
    this.needsAudioRestart = false;
    const old = this.engine;
    this.engine = null;
    // The new player has none of the old audio, so every response it had not finished is dropped: the
    // one in progress and those queued behind it, such as a tool answer behind its spoken preamble.
    // The brain is told where playback of each stopped (the old player's last report), oldest first,
    // so it cuts each one there.
    const dropped = this.unfinished;
    if (dropped.length > 0) {
      this.markFlushed(dropped[dropped.length - 1]);
      const playing = this.lastPlaying;
      for (const response of dropped) {
        // No report for this response: the old player had not started it, or started it less than one
        // stats interval (250 ms) ago, so this may undercount by that much.
        const known = playing !== null && playing.response === response ? playing : { playedMs: 0, underruns: 0 };
        const playedMs = Math.max(0, known.playedMs - old.outputLatencyMs);
        this.conn.sendJson({ type: 'playback', response, played_ms: playedMs, state: 'flushed', underruns: known.underruns });
      }
    }
    this.lastPlaying = null;
    const ctx = new AudioContext({ latencyHint: 'interactive' });
    try {
      await old.close();
      if (this.stream === null || this.stream.getAudioTracks().every((track) => track.readyState === 'ended')) {
        this.releaseMic();
        this.stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        });
      }
      this.engine = await this.createEngine(ctx);
      this.clearNotice();
    } catch (err) {
      await ctx.close();
      this.showNotice(`Could not restart audio: ${err.message}. Click End session, then Start.`);
    }
    this.render();
  }

  // ---- rendering ----

  render() {
    const connected = this.link === 'open';
    const restarting = this.link === 'reconnecting' && this.closeCode === CLOSE_SERVICE_RESTART;
    const label = connected ? (this.halted ? 'halted' : this.brain.live) : this.link === 'failed' ? 'offline' : restarting ? 'restarting' : this.link;
    setText(this.ui.badge, BADGE_TEXT[label] ?? label);
    this.ui.badge.dataset.state = label;
    const ready = connected && !this.halted && !this.starting && !this.liveRequested && label !== 'capped';
    const title = ready ? (this.lines.size ? 'Session ended' : 'How can I help?') : this.halted ? 'Stopped' : this.starting ? 'Starting…'
      : label === 'capped' ? 'Spending limit reached' : label === 'off' ? 'Getting ready…'
      : label.charAt(0).toUpperCase() + label.slice(1);
    setText(this.ui.sessionHeading, title);
    const onDemand = this.conn.welcome?.caps.on_demand;
    const hint = this.temporary ? 'This chat skips history and saved memories.'
      : this.freshChat ? (this.lines.size ? 'Start to share recent text with your voice model.' : 'Start a session without loading saved memories.')
      : onDemand ? 'Ask about the current app without selecting a window.' : 'Start a session to talk or send a message.';
    setText(this.ui.sessionHint, ready ? hint
      : this.halted ? 'Resume when you’re ready.' : label === 'listening' ? 'Speak or type a message below.' : '');
    this.ui.startButton.dataset.live = String(this.liveRequested);
    this.ui.startButton.textContent = this.liveRequested ? 'End session' : this.starting ? 'Starting...' : 'Start session';
    this.ui.startButton.disabled = this.starting || (!this.liveRequested && (!connected || this.brain.live === 'capped'));
    this.ui.newChat.disabled = !connected || this.starting || LIVE_JOB_STATES.has(this.tasks.job?.state);
    this.ui.historyButton.hidden = !this.conn.welcome?.caps.history;
    this.ui.historyButton.disabled = this.ui.newChat.disabled;
    this.ui.historyButton.textContent = this.temporary ? 'History · Temporary' : 'History';
    if (this.ui.historyButton.disabled && this.ui.historyDialog.open) this.history.close();
    this.ui.newChat.title = LIVE_JOB_STATES.has(this.tasks.job?.state) ? 'Finish or stop the current job first' : 'Start a new conversation';
    this.ui.shareButton.textContent = this.share !== null ? 'Stop sharing' : this.shareStarting ? 'Choosing...' : onDemand ? 'Share live' : 'Share window';
    // A control job could click this page, and the user allowed it the screen, mouse and keyboard, not a
    // shared window or the camera: neither can be turned on while one runs (the brain refuses it too).
    const canStartSource = connected && this.liveRequested && !this.tasks.controlRunning();
    this.ui.shareButton.disabled = this.shareStarting || (this.share === null && !canStartSource);
    this.ui.sharingChip.hidden = this.share === null;
    this.ui.sharingChip.textContent = this.share === null ? '' : `SHARING: ${this.share.label}`;
    this.ui.cameraButton.textContent = this.camera !== null ? 'Stop camera' : this.cameraStarting ? 'Opening camera...' : 'Camera';
    this.ui.cameraButton.disabled = this.cameraStarting || (this.camera === null && !canStartSource);
    this.ui.cameraChip.hidden = this.camera === null;
    this.ui.cameraPreview.hidden = this.camera === null;
    this.ui.wakeButton.hidden = label !== 'standby';
    this.ui.interruptButton.hidden = label !== 'speaking';
    this.ui.resumeButton.hidden = !(this.halted || (connected && this.brain.live === 'capped'));
    this.renderComposer();
    this.tasks.render();
    this.confirms.render();
    this.memory.render();
    this.settings.render();
    const settings = this.settings.current;
    if (settings !== this.renderedSettings) {
      this.renderedSettings = settings;
      const { parts, problems } = settings === null ? { parts: [], problems: [] } : roleDetails(settings);
      const rows = parts.map(([label, value]) => {
        const row = document.createElement('span');
        const name = document.createElement('strong');
        name.textContent = label + ': ';
        const detail = document.createElement('span');
        detail.textContent = value;
        row.append(name, detail);
        return row;
      });
      for (const problem of problems) {
        const warning = document.createElement('span');
        warning.className = 'role-warning';
        warning.textContent = problem;
        rows.push(warning);
      }
      this.ui.rolesLine.replaceChildren(...rows);
    }
    this.approvals.render();
    this.renderCost();
    this.renderStats();
  }

  /** The cost meter in the bar: hidden until the brain's first usage message, then that message's figures and split. */
  renderCost() {
    const meter = this.ui.costMeter;
    meter.hidden = this.usage === null;
    if (this.usage === null) return;
    const { text, level } = usageView(this.usage);
    setText(meter, text);
    meter.title = costMeterTitle(this.usage);
    meter.dataset.level = level;
  }

  renderStats() {
    const welcome = this.conn.welcome;
    if (welcome === null) {
      this.ui.stats.textContent = 'not connected';
      return;
    }
    const parts = [
      `RTT ${this.rttMs === null ? '-' : Math.round(this.rttMs)} ms`,
      `underruns ${this.underruns}`,
      `buffer ${this.bufferedMs} ms`,
    ];
    const ctxRate = this.engine?.rate;
    const ctxText = ctxRate === undefined ? 'device' : `${ctxRate}`;
    parts.push(`mic ${ctxText}→${welcome.audio.in_rate} Hz`, `voice ${welcome.audio.out_rate}→${ctxText} Hz`);
    if (this.share !== null) parts.push(`screen ≤${this.pace.screen_fps} fps, ${this.screenFrames} frames`);
    if (this.camera !== null) parts.push(`camera ≤${this.pace.camera_fps} fps, ${this.cameraFrames} frames`);
    parts.push(`${welcome.provider} ${welcome.model}`);
    this.ui.stats.textContent = parts.join(' · ');
  }

  renderMicLight(on) {
    clearTimeout(this.micLightTimer);
    this.ui.micLight.classList.toggle('on', on);
    if (on) this.micLightTimer = setTimeout(() => this.ui.micLight.classList.remove('on'), MIC_LIGHT_HOLD_MS);
  }

  /**
   * A transcript message. A model line that is not final is still being spoken: the brain makes it
   * final only once its audio has played, so until then it is shown as being spoken, never as said. A
   * line marked cut holds what the user heard of an interrupted reply; the full generated text may still
   * arrive afterwards for the same turn and must not replace it.
   */
  onTranscript({ role, text, final, turn, cut = false, image = null, panel = null }) {
    const key = `${this.transcriptSession}:${role}:${turn}`;
    if (!cut && !final && this.lines.get(key)?.dataset.final === 'true') return;
    if (!cut && this.lines.get(key)?.dataset.cut === 'true') {
      console.info(`ignoring a ${final ? 'final' : 'partial'} ${role} transcript for turn ${turn}: the line was cut`);
      return;
    }
    this.showTranscript(key, role, text, { final, cut, image: role === 'model' ? image : null });
    const line = this.lines.get(key);
    if (line && final && role === 'model' && !cut && panel) {
      const visual = insightCard(panel);
      if (visual) {
        line.querySelector('.insight')?.remove();
        line.append(visual);
      }
    }
  }

  /**
   * Create or replace one transcript line. A cut line shows its text, then a dim "(interrupted)" mark; a
   * model line that is not final is dimmer and ends in a "(speaking)" mark; a finished user line
   * without words shows a dim "(no words heard)" mark.
   */
  showTranscript(key, role, text, { final, cut = false, image = null }) {
    const panel = this.ui.transcriptPanel;
    const atBottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40;
    this.ui.copyTranscript.hidden = false;
    let line = this.lines.get(key);
    if (line === undefined) {
      line = document.createElement('li');
      line.className = `line ${role}`;
      line.dataset.key = key;
      line.dataset.role = role;
      const who = document.createElement('span');
      who.className = 'who';
      who.textContent = { user: 'you', model: 'jarvis', typed: 'you (typed)', system: 'note' }[role];
      const body = document.createElement('span');
      body.className = 'text';
      line.append(who, body);
      this.lines.set(key, line);
      this.ui.transcript.append(line);
      while (this.ui.transcript.children.length > TRANSCRIPT_MAX_LINES) {
        const oldest = this.ui.transcript.firstElementChild;
        this.lines.delete(oldest.dataset.key);
        oldest.remove();
      }
    }
    const body = line.querySelector('.text');
    const speaking = role === 'model' && !final && !cut;
    // Keep the keyed element to reject late transcripts even when nothing was heard.
    line.hidden = cut && !text.trim();
    if (line.hidden) {
      body.replaceChildren();
      line.dataset.cut = 'true';
    } else if (cut || speaking) {
      const mark = document.createElement('span');
      mark.className = cut ? 'cut-mark' : 'speaking-mark';
      mark.textContent = cut ? '(interrupted)' : '(speaking)';
      body.replaceChildren(...(text === '' ? [mark] : [text, ' ', mark]));
      if (cut) line.dataset.cut = 'true';
    } else if (role === 'user' && final && text.trim() === '') {
      // The provider ended a turn in which it heard no words (a noise, a very short sound). The mark
      // says so, since the model may answer that it did not catch anything.
      const mark = document.createElement('span');
      mark.className = 'empty-mark';
      mark.textContent = '(no words heard)';
      body.replaceChildren(mark);
    } else {
      body.textContent = text;
    }
    line.querySelector('.chat-image')?.remove();
    if (final && !cut && typeof image === 'string' && image.startsWith('/9j/') && image.length <= 2796204) {
      const button = cardButton('chat-image', '');
      const img = document.createElement('img');
      img.alt = 'Open image preview';
      img.addEventListener('load', () => {
        if (atBottom && line === this.ui.transcript.lastElementChild) panel.scrollTop = panel.scrollHeight;
      });
      img.src = JPEG_PREFIX + image;
      button.append(img);
      button.addEventListener('click', () => {
        this.ui.picturePreview.src = img.src;
        this.ui.savePicture.href = img.src;
        this.ui.pictureDialog.showModal();
      });
      line.append(button);
      const pictures = [...this.lines.values()].map((entry) => entry.querySelector('.chat-image')).filter(Boolean);
      for (const stale of pictures.slice(0, -MAX_CHAT_IMAGES)) stale.remove();
    }
    line.dataset.final = String(final);
    if (role === 'user' && final && /\p{L}$/u.test(text) && /^\S+(?:\s+\S+){1,3}$/u.test(text)) {
      const visible = [...this.lines.values()].filter((other) => !other.hidden);
      const previous = visible[visible.indexOf(line) - 1];
      line.hidden = previous?.dataset.role === 'user' && previous.dataset.final === 'true'
        && previous.querySelector('.text').textContent === text;
    }
    line.classList.toggle('partial', !final);
    line.classList.toggle('speaking', speaking);
    if (atBottom) panel.scrollTop = panel.scrollHeight;
  }

  async copyConversation() {
    const conversation = [...this.lines.values()].map((line) => {
      if (line.hidden) return '';
      const who = line.querySelector('.who').textContent;
      const text = line.querySelector('.text').textContent;
      if (!text) return '';
      return who === 'note' ? text : (who === 'jarvis' ? 'Jarvis: ' : 'You: ') + text;
    }).filter(Boolean).join('\n\n');
    if (!conversation) return;
    try {
      await navigator.clipboard.writeText(conversation);
      setText(this.ui.copyTranscript, 'Copied');
      clearTimeout(this.copyTimer);
      this.copyTimer = setTimeout(() => setText(this.ui.copyTranscript, 'Copy conversation'), 1600);
    } catch {
      this.showNotice('Could not copy the conversation. Select the messages and copy them manually.');
    }
  }

  showSystemLine(text) {
    this.localLines += 1;
    this.showTranscript(`system:${this.localLines}`, 'system', text, { final: true });
  }

  showNotice(text) {
    this.ui.notice.textContent = text;
    this.ui.notice.hidden = false;
  }

  clearNotice() {
    this.ui.notice.hidden = true;
    this.ui.notice.textContent = '';
  }
}

// Only render structured plain text, never markup or event handlers from a model.
export function insightCard(panel) {
  if (!['chart', 'table'].includes(panel?.kind) || typeof panel.title !== 'string' || panel.title.length > 80 ||
      !Array.isArray(panel.rows) || !panel.rows.length || panel.rows.length > 20 ||
      !panel.rows.every(row => Array.isArray(row) && row.length === 2 &&
        row.every(cell => typeof cell === 'string' && cell.length <= 360) &&
        (panel.kind !== 'chart' || (row[1].trim() && Number.isFinite(Number(row[1])))))) return null;

  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const card = el('details');
  card.open = true;
  card.className = 'insight';
  const controls = el('div');
  const filter = el('input');
  filter.type = 'search';
  filter.value = '';
  filter.placeholder = 'Filter rows';
  filter.setAttribute('aria-label', 'Filter ' + panel.title);
  const sort = el('button');
  sort.type = 'button';
  const list = el('ol');
  const chart = panel.kind === 'chart';
  const peak = chart ? Math.max(...panel.rows.map(row => Math.abs(Number(row[1])))) : 0;
  let sorted = false;
  function render() {
    list.replaceChildren();
    sort.textContent = sorted ? 'Original order' : chart ? 'Largest first' : 'Sort A–Z';
    const rows = panel.rows.map(([label, value], i) => ({label, value, i}))
      .filter(row => (row.label + ' ' + row.value).toLowerCase().includes(filter.value.toLowerCase()));
    if (sorted) rows.sort((a, b) => chart ? Number(b.value) - Number(a.value) : a.label.localeCompare(b.label));
    for (const {label, value, i} of rows) {
      const item = el('li');
      item.value = i + 1;
      item.append(el('strong', label), el('span', value));
      if (chart) {
        const bar = el('progress');
        bar.max = peak || 1;
        bar.value = Math.abs(Number(value));
        bar.className = Number(value) < 0 ? 'negative' : 'positive';
        bar.setAttribute('aria-label', label + ' ' + value);
        item.append(bar);
      }
      list.append(item);
    }
    if (!rows.length) list.append(el('li', 'No matching rows'));
  }
  sort.addEventListener('click', () => { sorted = !sorted; render(); });
  filter.addEventListener('input', render);
  controls.append(filter, sort);
  card.append(el('summary', panel.title), controls, list);
  render();
  return card;
}
