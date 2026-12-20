// Voice playback worklet. The main thread forwards the brain's audio messages; the ResponsePlayer from
// dsp.js resamples them from welcome.audio.out_rate to the context rate, prebuffers 80 ms per response,
// and keeps the per-response accounting. There is no timer-based scheduling, so background-tab
// throttling cannot cause glitches.
//
// Main thread -> worklet:
//   {type: "config", outRate}                  (before the first response; again only when the rate changes)
//   {type: "reset"}                            (new brain session: drop all audio and response history)
//   {type: "begin", response}
//   {type: "chunk", response, pcm: ArrayBuffer} (PCM16 LE at outRate)
//   {type: "end", response, totalSamples}
//   {type: "flush", response, reply: boolean, latencyMs}  (handled before the next render quantum;
//                                               latencyMs = output delay not yet heard, see ResponsePlayer.flush)
// Worklet -> main thread:
//   {type: "done", response, playedMs, underruns}  after playback passed the response's last sample
//   {type: "flushed", response, playedMs, underruns, reply}
//   {type: "mismatch", response, received, totalSamples}  audio.end disagrees with the audio received
//   {type: "stats", underruns, bufferedMs, playing}  about every 250 ms; playing is
//                                               ResponsePlayer.position(): {response, playedMs, underruns} or null
//   {type: "error", message}
import { ResponsePlayer, pcm16leToFloat32 } from './dsp.js';

const PREBUFFER_MS = 80;
const STATS_INTERVAL_S = 0.25;

class PlayerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.player = null;
    this.quantaSinceStats = 0;
    this.emit = (event) => this.port.postMessage(event);
    this.port.onmessage = (event) => this.onMessage(event.data);
  }

  onMessage(msg) {
    try {
      this.handle(msg);
    } catch (err) {
      this.port.postMessage({ type: 'error', message: `player worklet: ${err.message}` });
    }
  }

  handle(msg) {
    if (msg.type === 'config') {
      if (this.player !== null && this.player.inRate === msg.outRate) return;
      this.player = new ResponsePlayer({ inRate: msg.outRate, outRate: sampleRate, prebufferMs: PREBUFFER_MS });
      return;
    }
    const player = this.player;
    if (player === null) throw new Error(`${msg.type} before config`);
    switch (msg.type) {
      case 'reset':
        this.player = new ResponsePlayer({ inRate: player.inRate, outRate: sampleRate, prebufferMs: PREBUFFER_MS });
        break;
      case 'begin':
        player.begin(msg.response);
        break;
      case 'chunk':
        player.write(msg.response, pcm16leToFloat32(msg.pcm));
        break;
      case 'end': {
        const { received } = player.end(msg.response);
        if (received !== msg.totalSamples) {
          this.port.postMessage({ type: 'mismatch', response: msg.response, received, totalSamples: msg.totalSamples });
        }
        break;
      }
      case 'flush':
        this.port.postMessage({ type: 'flushed', ...player.flush(msg.response, msg.latencyMs), reply: msg.reply });
        break;
      default:
        throw new Error(`unknown message type ${msg.type}`);
    }
  }

  process(inputs, outputs) {
    const out = outputs[0][0];
    const player = this.player;
    if (player === null) return true;
    player.render(out, this.emit);
    this.quantaSinceStats += 1;
    if (this.quantaSinceStats * out.length >= STATS_INTERVAL_S * sampleRate) {
      this.quantaSinceStats = 0;
      this.port.postMessage({ type: 'stats', underruns: player.underruns, bufferedMs: player.bufferedMs, playing: player.position() });
    }
    return true;
  }
}

registerProcessor('jarvis-player', PlayerProcessor);
