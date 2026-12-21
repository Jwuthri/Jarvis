# Offline models: a proposal

Status: **proposal, nothing built yet** (December 2026). Pick the defaults at the end, then phase 2 builds the list in Settings.

The goal is to run Jarvis fully offline on an Apple Silicon Mac with **small, fast, open models**, and to show a **list of models per role**, as Freefall's voice screen does (`docs/inspiration/freefall/4-voice.png`): name, size, one line of trade-offs, and a Download button. The user asked for small models only, so there is no 27B or larger model here.

How to read the numbers:

- **Measured** means measured on this Mac (M5 Pro, 48 GB, Ollama 0.40.22) during this research. Everything else comes from the cited source, and most of those are third-party or vendor numbers. Phase 2 measures the chosen set on this Mac before anything is called tested.
- **Disk** is the download. **RAM** is the memory the model uses while loaded, roughly the disk size plus 10–30 % for the cache.
- **RTF** (real-time factor) is processing time divided by audio length. An RTF of 0.02 transcribes 5 s of speech in 0.1 s.

## What Jarvis has today

| Role (catalog.py) | Does | On this Mac today |
|---|---|---|
| `voice` | Hears and speaks in the local voice | Speech to text: `whisper-server`, `mlx-whisper` (whisper-turbo), `parakeet-mlx` (parakeet-tdt-0.6b-v3), `apple-speech`. Text to speech: macOS `say` only. |
| `talk` | Answers when the voice is on this Mac, and decides to start jobs | `qwen3:4b-instruct-2507` (Ollama) |
| `summary` | Memory summaries and quick decisions (gpt-6-luna in the cloud) | `qwen3:4b-instruct-2507` |
| `vision` | Zoom (look_closely) | `qwen3-vl:4b-instruct`, `qwen3-vl:8b` |
| `control` | Mouse and keyboard | `qwen3-vl:8b`, `qwen3-vl:4b-instruct` |
| `worker` | Jobs that read and write files | `qwen3:8b`, `qwen3:30b-a3b-instruct-2507` |

The chat roles talk to an OpenAI-compatible server on this Mac (`http://127.0.0.1:11434/v1`, Ollama by default; LM Studio works too). The `on_this_mac` preset sets all of them and `limits.offline`.

The gap: there is **no local neural voice** for replies (only `say`), the model ids are a year old, and Settings has no download list with sizes.

## 1. Speech to text

| Model | Disk | Speed and accuracy | Languages | Licence | How Jarvis runs it |
|---|---|---|---|---|---|
| **Parakeet TDT 0.6B v3** (NVIDIA) | ~0.65 GB (q4) to 1.4 GB (fp16) [P1] | Fastest: ~110× real time on M4 Pro (Core ML) [P2]; 2.4 % WER, ~117× real time (INT8) [A1] | 25 European languages, auto-detected [P1] | CC-BY-4.0 (NGC); NVIDIA's card also names its open model licence [P1] | **Already wired**: engine `parakeet-mlx`, extra `parakeet` |
| **Qwen3-ASR 0.6B** (Alibaba) | 0.7–1.0 GB (MLX 4–8 bit) [Q1] | RTF 0.012–0.015 on MLX, 1.3 GB peak memory [Q1]; the 1.7B scores 1.8 % WER on a LibriSpeech subset vs 2.05 % for Parakeet [A2] | 30 languages + 22 Chinese dialects [Q2] | Apache-2.0 [Q2] | New engine through `mlx-audio` (`mlx-community/Qwen3-ASR-0.6B-8bit`) [Q3] |
| **Whisper large-v3-turbo** (OpenAI) | ~1.6 GB (fp16), ~0.9 GB (q8) [W1] | 809M parameters, 4 decoder layers; slower than both above. Freefall says about 10 s a sentence on an older Mac | 99 languages | MIT | **Already wired**: engine `mlx-whisper`, extra `mlx` |
| Apple Speech (system) | 0 | Good enough, on-device | Many | System | **Already wired**: `apple-speech` (Mac app helper) |

**Recommendation: Parakeet v3** stays the default: it is already wired, is the fastest, and covers English and French. Offer Qwen3-ASR 0.6B for Chinese, Japanese or Korean, and Whisper turbo for any other language. The user's list named QwenASR + Whisper; both are here. The 1.7B Qwen3-ASR is more accurate but about 3× slower and 2–3 GB, so it is left out.

## 2. Text to speech

| Model | Disk | Latency | Languages | Licence | How Jarvis runs it |
|---|---|---|---|---|---|
| **Kokoro-82M** | ~0.33 GB | 82M parameters, by far the lightest neural voice. Streams sentence by sentence (`generate_stream`) [K1]. No first-audio figure on Apple Silicon was found; **phase 2 measures it** | EN (US, UK), ES, FR, HI, IT, JA, PT, ZH; 54 voices [K2] | Apache-2.0 weights [K2] | `mlx-audio` (in-process, or its OpenAI-compatible `/v1/audio/speech` server) [S1] |
| **Qwen3-TTS 0.6B** | ~1–1.5 GB (not verified) | 97 ms first packet in the paper [T1]; on MLX, 126–138 ms first chunk, RTF ~0.35 [T2]; others report 0.15–0.6 s [T3] | About 10 major languages (not verified); voice cloning and design | Apache-2.0 [T4] | `mlx-audio` |
| macOS `say` | 0 | Instant | Every system voice | System | **Already wired** (`tts_say.py`) |

Rejected as not light enough for streaming replies:

- **IndexTTS 2 / 2.5**: about 2–2.4 GB, RTF 0.5 on an M2 Max to 1.9 on an M5 Max (slower than real time) [I1]. Built for expressive voice cloning, not low latency.
- **Breeze TTS 2** (the user's "BreezyTTS"): 3.5B parameters, 2.1 GB (Q4) to 6.6 GB [B1]. English and Chinese only.
- **Piper**: fast on CPU, but the engine is now GPL-3.0 (`piper1-gpl`) and voices carry their own licences, some non-commercial [PI1]. Quality is below Kokoro.

**Recommendation: Kokoro-82M**, with `say` as the zero-download fallback and Qwen3-TTS 0.6B for users who want a cloned or designed voice.

## 3. Small LLM for the voice and turns (`talk`)

| Model (Ollama tag) | Disk | Speed on M-series | Tools / vision | Licence | Notes |
|---|---|---|---|---|---|
| **`qwen3.5:4b`** | 3.3–4.0 GB [L1] | ~92 tok/s M4, ~148 tok/s M5 Max (Q4_K_M) [L2] | Tools, vision, thinking; 256K context [L1] | Apache-2.0 [L3] | Newest small Qwen; one model can also serve vision and summary. A thinking model: Jarvis must send `reasoning_effort: "none"` (see below) |
| `qwen3:4b-instruct-2507` | ~2.5 GB | **Measured**: qwen3:4b, thinking off, 44–60 tok/s, 18 ms prompt warm, 2.8 s cold load | Tools, no vision | Apache-2.0 | Current default. Never thinks, so it is the safe fallback |
| `gemma4:e4b` | 6.1 GB (QAT) to 9.5 GB [G1] | ~57 tok/s M4 Pro, ~101 tok/s M4 Max [G1] | Tools, vision, thinking | Apache-2.0 [L3] | Larger for the same class; 140+ languages |
| `gemma4:e2b` | 4.3–7.5 GB [G1] | ~95–160 tok/s [G1] | Tools, vision | Apache-2.0 | Fast but weaker; bigger download than its name suggests |

Qwen3.8 (in the user's list) has **no small model**: the smallest is 27B, 18 GB [L4]. It is left out as asked.

**Recommendation: `qwen3.5:4b`**, if `reasoning_effort: "none"` really turns thinking off through Ollama's `/v1` (reports say yes for qwen3.5, but one client path ignores it [L5]; phase 2 tests it first). If it does not, keep `qwen3:4b-instruct-2507`.

## 4. Decision / router model (`summary`, quick decisions)

In the cloud this is gpt-6-luna. Locally the job is short: classify, pick a tool, write a short summary.

| Model (Ollama tag) | Disk | Routing evidence | Licence | Notes |
|---|---|---|---|---|
| **Share the talk model** (`qwen3.5:4b`) | 0 extra | Same model as talk | Apache-2.0 | No second model in memory, no load delay |
| `qwen3.5:2b` | ~2.7 GB [L1] | Tools; ~236 tok/s in one cheat sheet, hardware unclear [V2] | Apache-2.0 | A dedicated, faster model for summaries |
| `lfm2.5:1.2b` (Liquid) | ~1 GB | 0.88 on a local tool-calling bench, best on "judgment" (when not to call a tool) [R1] | LFM Open License (free under a revenue cap) | Smallest good router |
| `functiongemma` (270M) | ~0.3 GB | 0.64, ~435 ms; never calls a tool it should not, but picks the wrong tool on keyword traps [R1] | Gemma terms | Too weak alone; only for clear-cut routing |

**Recommendation: share `qwen3.5:4b`** with talk. Summaries are rare and short, and one loaded model is faster than two competing for memory. Offer `qwen3.5:2b` and `lfm2.5:1.2b` in the list.

## 5. Vision (`vision`, optional) and control

| Model (Ollama tag) | Disk | Notes |
|---|---|---|
| **`qwen3.5:4b`** | shared | Native image input with tool calls [L1]; the same model as talk |
| `qwen3-vl:4b-instruct` | ~3.3 GB [V1] | Current default; proven vision family; no thinking |
| `qwen3-vl:2b` | ~1.9 GB [V1] | The MLX 4-bit 2B loops on some images [V3]; Ollama build untested |
| `moondream` | ~1.7 GB [V1] | Captions only, no tool calls: zoom only, never control |

**Recommendation:** `qwen3.5:4b` for vision and control, falling back to `qwen3-vl:4b-instruct`. Small models miss clicks, so control keeps its "start with Dry run" note.

The **worker** role (file jobs) is outside this brief. A 4B model is weak at multi-step file work; the proposal moves it to `qwen3.5:4b` to stay small, with `qwen3.5:9b` (~6.6 GB) as the opt-in upgrade.

## Recommended default set ("All on this Mac")

| Role | Model | Disk | RAM loaded |
|---|---|---|---|
| Speech to text | Parakeet TDT 0.6B v3 (`parakeet-mlx`) | ~1.2 GB (fp16; 0.65 GB at q4) | ~1.5 GB |
| Text to speech | Kokoro-82M (`mlx-audio`) | ~0.33 GB | ~0.5 GB |
| Talk, summary, vision, control, worker | `qwen3.5:4b` (Ollama) | ~3.4 GB | ~4–5 GB at an 8K context |
| **Total** | | **~5 GB** | **~6–7 GB** |

Today's `on_this_mac` preset needs about 11 GB of disk and four models. This set fits an 8 GB Mac only barely, and a 16 GB Mac comfortably.

**Expected voice round trip** (end of speech to first sound), all estimates until measured:

| Step | Time | Basis |
|---|---|---|
| End-of-speech detection | 300–500 ms | Jarvis's VAD silence window |
| Speech to text, ~3 s utterance | 30–100 ms | Parakeet RTF 0.01–0.03 [A1][P2] |
| LLM prompt + first sentence (~15 tokens) | 300–600 ms | 18 ms warm prompt and 44–60 tok/s measured; Jarvis's longer system prompt adds more |
| Text to speech, first audio | 100–300 ms | Kokoro streams per sentence; to measure |
| **Total** | **~0.8–1.5 s** | Cold start adds ~3 s once (model load, measured) |

Alternative sets for the picker:

- **Smallest** (~3 GB disk): Parakeet q4, `say`, `qwen3.5:2b` for everything.
- **Most languages**: Whisper turbo or Qwen3-ASR 0.6B, Qwen3-TTS 0.6B, `gemma4:e4b`.
- **Safest today** (no new code): Parakeet, `say`, `qwen3:4b-instruct-2507` + `qwen3-vl:4b-instruct` (today's preset minus the 8B models).

## How it plugs into Jarvis

**Roles and provider ids.** No new roles and no new provider: everything stays `provider: "local"`.

- `voice` model ids stay speech engines (`parakeet-mlx`, `mlx-whisper`, `whisper-server`, `apple-speech`), plus a new `qwen3-asr-mlx`. The voice **name** gets new values for Kokoro (`kokoro:af_heart`, and so on) and Qwen3-TTS, next to the `say` voices, so `tts_say.py` gains a sibling that implements `TextToSpeech`.
- The chat roles keep Ollama tags as model ids. `_CURATED["…"]["local"]` gets the lists above, first entry = default, and the `on_this_mac` preset ("All on this Mac") uses the default set.
- New thinking models need `reasoning_effort: "none"` on the local `/v1/chat/completions` call (Ollama accepts it [L5]); instruct models ignore it.

**Install paths.**

| What | Command | Where it lands |
|---|---|---|
| Parakeet | `pip install 'jarvis[parakeet]'` (exists) | `~/.cache/huggingface` |
| Whisper turbo | `pip install 'jarvis[mlx]'` (exists) | `~/.cache/huggingface` |
| Kokoro, Qwen3-ASR, Qwen3-TTS | new extra `tts = ["mlx-audio==<pin>"]` | `~/.cache/huggingface` |
| LLMs | `ollama pull qwen3.5:4b` | `~/.ollama/models` |

**Servers.** LLMs: Ollama at `127.0.0.1:11434/v1` (already probed by `local_server.py`, which refuses `:cloud` models). Speech: in-process MLX, as `parakeet-mlx` already is, so there is no new port. `mlx_audio.server` (OpenAI `/v1/audio/speech` and `/v1/audio/transcriptions`) [S1] is the fallback if loading MLX in the brain process costs too much.

**Settings list (phase 2).** Per role, one row per model as in Freefall: name, "Recommended" on the default, size, one line of trade-offs, and a state: **In use**, **Installed**, or **Download**. Download runs `ollama pull` or the Hugging Face download, after the user clicks; nothing downloads before that. The list shows the exact command for users who prefer the terminal.

## Open questions for phase 2

1. Does `reasoning_effort: "none"` turn qwen3.5's thinking off through Ollama 0.40 `/v1` in our client? If not, the default talk model stays `qwen3:4b-instruct-2507`.
2. Kokoro and Qwen3-TTS first-audio latency on this Mac, through `mlx-audio`.
3. Does loading MLX speech models in the brain process slow the event loop? If so, use `mlx_audio.server`.
4. Ollama keeps a model loaded for 5 minutes by default; a voice assistant wants `keep_alive` longer for the talk model.

## Sources

- [P1] Parakeet TDT 0.6B v3: [NVIDIA model card](https://build.nvidia.com/nvidia/parakeet-tdt-0_6b/modelcard), [NGC](https://catalog.ngc.nvidia.com/orgs/nim/nvidia/containers/parakeet-0.6b-tdt/-), [OpenASR sizes](https://huggingface.co/OpenASR/parakeet-tdt-0.6b-v3)
- [P2] [FluidInference Core ML build](https://huggingface.co/FluidInference/parakeet-tdt-0.6b-v3-coreml)
- [A1] [Soniqo: Qwen3-ASR vs Parakeet vs Whisper](https://soniqo.audio/benchmarks) (vendor)
- [A2] [Local ASR WER benchmark on Apple Silicon](https://github.com/Nathan-Roll1/speech-to-text-model-tester)
- [Q1] [Soniqo Qwen3-ASR MLX guide](https://soniqo.audio/guides/transcribe), [mlx-qwen3-asr](https://github.com/moona3k/mlx-qwen3-asr/)
- [Q2] [Qwen3-ASR technical report](https://arxiv.org/html/2601.21337v2)
- [Q3] [mlx-audio Qwen3-ASR README](https://github.com/Blaizzy/mlx-audio/blob/main/mlx_audio/stt/models/qwen3_asr/README.md)
- [W1] [openai/whisper-large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo), [mlx-community conversion](https://huggingface.co/mlx-community/whisper-large-v3-turbo), [Simon Willison](https://simonwillison.net/2024/Oct/1/whisper-large-v3-turbo-model/)
- [K1] [kokoro-mlx](https://github.com/gabrimatic/kokoro-mlx)
- [K2] [hexgrad/Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), [mlx-audio Kokoro docs](https://blaizzy.github.io/mlx-audio/models/tts/kokoro/)
- [S1] [mlx-audio](https://github.com/Blaizzy/mlx-audio), [its API server guide](https://blaizzy.github.io/mlx-audio/guides/web-ui-api-server/)
- [T1] [Qwen3-TTS technical report](https://arxiv.org/pdf/2601.15621v1)
- [T2] [voiced issue #65: Qwen3-TTS 0.6B on mlx-audio](https://github.com/JulianBeaulieu/voiced/issues/65)
- [T3] [AbstractVoice PR #4](https://github.com/lpalbou/AbstractVoice/pull/4), [Miyoria PR #103](https://github.com/owenliu0924/Miyoria/pull/103)
- [T4] [Phonon / Qwen3-TTS listing](https://sourceforge.net/software/product/Phonon/)
- [I1] [mlx-indextts](https://pypi.org/project/mlx-indextts/), [IndexTTS2 MLX fp16](https://huggingface.co/aufklarer/IndexTTS2-MLX-fp16), [IndexTTS 2.5 report](https://arxiv.org/html/2601.03888)
- [B1] [Breeze-TTS-2 GGUF](https://huggingface.co/EvoAwaken-Workshop/Breeze-TTS-2-gguf)
- [PI1] [piper1-gpl releases](https://github.com/OHF-Voice/piper1-gpl/releases), [Piper vs Kokoro](https://www.promptquorum.com/power-local-llm/piper-vs-kokoro-tts)
- [L1] [Ollama qwen3.5](https://ollama.com/library/qwen3.5), [tags](https://ollama.com/library/qwen3.5/tags)
- [L2] [llamaperf: Qwen3.5](https://llamaperf.com/model/qwen3-5), [siliconscore: Qwen3.5-4B](https://siliconscore.com/models/qwen3-5-4b/)
- [L3] [Qwen3.5 small models (VentureBeat)](https://venturebeat.com/technology/alibabas-small-open-source-qwen3-5-9b-beats-openais-gpt-oss-120b-and-can-run), [Gemma 4 under Apache 2.0 (The Decoder)](https://the-decoder.com/googles-gemma-4-is-now-available-with-apache-2-0-licensing-for-the-first-time/)
- [L4] [There is no 4B Qwen 3.8](https://systemdesignacademy.medium.com/there-is-no-4b-qwen-3-8-f21cc1038fcb), [Qwen 3.8 sizes](https://www.systemdesign.academy/explained/qwen-3-8)
- [L5] [Ollama OpenAI compatibility](https://docs.ollama.com/openai.md), [Ollama thinking](https://docs.ollama.com/capabilities/thinking.md), [hermes-agent #46131](https://github.com/NousResearch/hermes-agent/issues/46131), [#25758](https://github.com/NousResearch/hermes-agent/issues/25758)
- [G1] [Gemma 4 on Mac](https://ai-on-mac.com/articles/gemma4-mac-setup/), [Gemma 4 local benchmark](https://www.kartit.net/blog/gemma4-local-benchmark/), [Gemma 4 E4B specs](https://www.betterclaw.io/blog/gemma-4-e4b)
- [R1] [Local Agent Bench: 21 models on tool calling](https://mikeveerman.be/blog/github-2026-02-06-tool-calling-benchmark/), [repo](https://github.com/MikeVeerman/tool-calling-benchmark), [FunctionGemma](https://blog.google/technology/developers/functiongemma/)
- [V1] [Local vision models 2026](https://www.promptquorum.com/power-local-llm/local-vision-models-llava-ollama-2026)
- [V2] [Ollama models cheat sheet](https://computingforgeeks.com/ollama-models-cheat-sheet/)
- [V3] [Local LLM speed on a Mac (May 2026)](https://augmentedmind.io/research/local-ai/local-llm-speed-mac-may-2026/)
