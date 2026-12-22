# Offline models: a proposal

Status: **proposal, nothing built yet** (December 2026). Pick the defaults at the end, then phase 2 builds the list in Settings.

The goal is to run Jarvis fully offline on an Apple Silicon Mac with **small, fast, open models**, and to show a **list of models per role**, as Freefall's voice screen does (`docs/inspiration/freefall/4-voice.png`): name, size, one line of trade-offs, and a Download button. The user asked for small models only, so there is no 27B or larger model here.

How to read the numbers:

- **Measured** means measured on this Mac (M5 Pro, 48 GB, Ollama 0.40.22) during this research. Everything else comes from the cited source, and most of those are third-party or vendor numbers. Phase 2 measures the chosen set on this Mac before anything is called tested.
- **Disk** is the download. **RAM** is the memory the model uses while loaded, roughly the disk size plus 10–30 % for the cache.
- **RTF** (real-time factor) is processing time divided by audio length. An RTF of 0.02 transcribes 5 s of speech in 0.1 s.

## The models we propose (21 December 2026)

These are the only models Settings offers. The first of each role is the default. The sections after this one keep the research, including the models that were not picked.

| Role | Model | Default | Disk | Languages | Licence | Runs through |
|---|---|---|---|---|---|---|
| Speech to text | Qwen3-ASR 0.6B | ✓ | ~0.7–1.0 GB | 30 + 22 Chinese dialects | Apache-2.0 | `mlx-audio` (new) |
| | Parakeet TDT 0.6B v3 | | ~0.65 GB (q4) to 1.2 GB | 25 European | CC-BY-4.0 | `parakeet-mlx` (wired today) |
| | Whisper small | | ~0.5 GB | 99 | MIT | `mlx-whisper` (wired today) |
| | Whisper large-v3-turbo | | ~1.6 GB | 99 | MIT | `mlx-whisper` (wired today) |
| Text to speech | Qwen3-TTS 0.6B | ✓ | ~1–1.5 GB | about 10; voice cloning | Apache-2.0 | `mlx-audio` (new) |
| | Kokoro-82M | | ~0.33 GB | 8, 54 voices | Apache-2.0 | `mlx-audio` (new) |
| LLM (talk, summary, worker, vision) | Qwen3.5-4B, 4-bit | ✓ | ~2.5–3.3 GB | 200+ | Apache-2.0 | MLX in the brain (new) |
| Decision ("Jev") | SelfJev-4B Vision (LoRA on the same Qwen3.5-4B) | ✓ | 0.23 GB more | As the base | See its card | MLX in the brain (new) |

Default set: Qwen3-ASR 0.6B + Qwen3-TTS 0.6B + Qwen3.5-4B with SelfJev, about 4.4–6 GB of disk and 6–7.5 GB of memory. Neither Qwen3-ASR nor Qwen3-TTS has a 4B: both come in 0.6B and 1.7B only [Q2][T1]. macOS `say` stays as the voice that needs no download. Whisper small (244M parameters, [mlx-community/whisper-small-mlx](https://huggingface.co/mlx-community/whisper-small-mlx)) is the smallest choice, but Freefall says it is weak on single words.

## The default: one Qwen3.5-4B for answers and decisions

The user chose this over the small set (21 December 2026), and lifted the "2B at most" limit for it. The small models stay in the lists as choices.

**What it is.** [SelfJev-4B Vision](https://huggingface.co/Jwuthrich/selfjev-4b-vision) [SJ1] is the user's own decision model: a rank-64 LoRA, 230 MB, on the `Qwen/Qwen3.5-4B` base, trained on attention and DeltaNet projections only, with no extra output layer. Its engine scores the answer choices with forward passes, and does not generate text [SJ2]. So one base can do two jobs:

| Job | Adapter | What Jarvis gets |
|---|---|---|
| Talk, summary, worker, vision (zoom) | Off | Ordinary chat answers, with image input (Qwen3.5's own vision encoder) |
| Decisions ("answer, start a job, or zoom?", yes/no, one choice, multi-select) | On | Typed answers with probabilities, as Jev's API gives them |

Published scores [SJ1]: 96.1 on eval2 (Jev 97.2), 84.1 on the development benchmark (Jev 82.7), 92.5 on LLM prompts (Jev 92.5); 90.4 on its image test. Speed on one NVIDIA L40S: 73 ms for one text question, 97 ms for one image question. The 4-bit build is about 1 point below bf16 [SJ2].

**How it runs on the Mac.** In the brain process with MLX, not Ollama:

- **Built** (`brain/jarvis/providers/mlx_model.py`, extra `selfjev`): the 4-bit base (`mlx-community/Qwen3.5-4B-MLX-4bit`) loads once through mlx-vlm 0.8.5, at the first use, and the LoRA wraps its 152 target layers behind one switch: off for chat (no extra work), on for a decision. One copy of the weights is in memory, and every MLX call runs on one thread of the brain, one at a time.
- Chat (model id `qwen3.5-4b-selfjev` on the `local` provider) answers the talk, summary, zoom and worker roles with the chat template's thinking turned off; images and Qwen3.5's tool calls work. Control keeps its model server for now.
- Decisions (`brain/jarvis/providers/selfjev_mlx.py`, model id `selfjev-4b-vision`): `decide(state, {"name": Noul(...) | Choice(...) | Score(...) | Multi(...)})` on a state of text and images, a port of SelfJev's prompt (`challenger-state-first-v1`), option lists and yes/no readout, in Jarvis (SelfJev's own engines need torch). The state runs once for all questions about it; each answer candidate then costs one short pass. Before the adapter is downloaded, decisions run on the base model alone (far less accurate, see below). A standalone API: nothing in Jarvis asks for a decision yet.
- Ollama cannot do this: a base with an adapter is a second model in Ollama, so it would load the 4B twice. llama.cpp's server can switch LoRAs per request, but converting a Qwen3.5 DeltaNet LoRA to GGUF is not confirmed, and SelfJev's scoring would have to be rebuilt on token probabilities: a fallback only.

**Size and speed, measured on this Mac** (M5 Pro, 48 GB, 21 December 2026, mlx-vlm 0.8.5, mlx 0.33.0, warm):

| | Value |
|---|---|
| Disk | 3.03 GB base (4-bit, vision tower included) + 0.23 GB adapter |
| Load | 2.3–2.9 s (files already in the disk cache) |
| Memory | 3.03 GB once loaded (adapter included); 3.2 GB in use and 4.2 GB at peak after chat, an image and long decisions; brain process 3.8 GB at most |
| Chat, adapter off | First token 47–49 ms on a short prompt (125–131 ms the first time); 73–77 tok/s; a 15-token sentence in ~0.25 s. Prompt reading ~1,000–1,600 tok/s, so a 2,000-token prompt adds ~1.5 s |
| Zoom | "What is the total due?" on a 900 × 400 image: 1.5 s, correct |
| Tool calls | talk started `run_task` for "summarise the PDF in my Downloads folder"; a worker turn called `list_dir`, then answered from its result |
| One decision, adapter on | Yes/no on a one-sentence state: 60–100 ms; a 3-way choice: ~230 ms; yes/no + choice + 3-way multi on one state: ~410 ms; yes/no on an image: 0.5–0.8 s. A long state costs its reading time first (1,400 tokens ~1 s) |

**Decisions agree with SelfJev.** Scored with this engine on seeded random samples of SelfJev's own eval data (the copies with options listed, `data/ova/`): eval2 196 of 200 right (98.0 %; binary 104/107, multiclass 50/51, multilabel 42/42), image questions (`eval_images_v1`) 48 of 50 (96.0 %). SelfJev publishes 96.1 and 90.4 on the full sets with bf16 on CUDA, so the 4-bit base with the bf16 adapter keeps its accuracy on these samples. With the adapter off, the same base scored 40/60 and 15/20 on smaller samples: the switch matters.

Compared with the small set (`qwen3:1.7b` + `qwen3.5:0.8b` + Laya, ~3.7 GB of memory), it uses about the same memory with one model instead of three, gives better answers, and its decisions score far higher than Laya's (0.43 vs Jev's 0.87 on 77 options [J3]). It talks about half as fast.

**Risks.** A decision before every answer adds its time to the turn, and on one GPU the decision and the answer cannot overlap: Jarvis should ask for a decision only where a turn branches (start a job, zoom). MLX training on Qwen3.5 is slow [M2], which matters only for fine-tuning on the Mac.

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

**Measured on this Mac** (M5 Pro, 48 GB, 21 December 2026, mlx-audio 0.6.12, through Jarvis's engine): Qwen3-ASR 0.6B 8-bit transcribes a 3.6 s clip in 0.10–0.11 s once warm (RTF ~0.03), words exact; it loads in 1–5 s, and the first call after loading takes ~0.8 s. Another MLX job on the GPU made the same clip take ~1 s.

**Default: Qwen3-ASR 0.6B** (the user's pick): the most languages of the small models and accuracy close to Parakeet's, through `mlx-audio`, which Jarvis does not have yet. Parakeet v3 is the fastest and is already wired; Whisper turbo covers any other language. The user's list named QwenASR + Whisper; both are here. The 1.7B Qwen3-ASR is more accurate but about 3× slower and 2–3 GB, so it is left out.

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

**Measured on this Mac** (same setup; a two-sentence reply, spoken one sentence at a time as the local voice does; first audio = the first sentence ready):

| Voice | Download | Load | First audio (first sentence, ~4 s of speech) | RTF |
|---|---|---|---|---|
| Qwen3-TTS 0.6B CustomVoice 8-bit (`qwen3-tts:ryan`) | 1.97 GB (`mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-8bit`; no ~1.5 GB build: the 0.68 GB speech tokenizer stays unquantized) | ~4 s | 1.0–3.1 s, median ~1.9 s | 0.29–0.38 |
| Kokoro-82M bf16 (`kokoro:af_heart`) | 0.39 GB (`mlx-community/Kokoro-82M-bf16`) | ~5 s (the English text front end) | 0.12 s | 0.03 |

Qwen3-TTS samples its speech, so one sentence came out 4–9 s long, and once it added a "Hmm". Both voices read back word for word through Qwen3-ASR.

**Default: Qwen3-TTS 0.6B** (the user's pick): a more natural voice and voice cloning, at 3–4× Kokoro's size and a slower first sound. Kokoro-82M is the light choice, and `say` the one with no download.

## 3. Small LLM for the voice and turns (`talk`)

After the first draft the user asked for something smaller than 4B: **0.6B to 1.7B**. These rows were **measured on this Mac** (M5 Pro, Ollama 0.40.22) through Ollama's `/v1/chat/completions` with `reasoning_effort: "none"`, a warm model, a short system prompt and "Why is the sky blue?". "Tool choice" uses four requests: two should start a job and two should not.

| Model (Ollama tag) | Disk | RAM, 8K context | First token | Speed | Thinking off? | Tool choice | Answer quality | Licence |
|---|---|---|---|---|---|---|---|---|
| **`qwen3:1.7b`** | 1.4 GB | 2.0 GB | 17–101 ms | 80–160 tok/s | Yes | 2–3 of 4 | Correct and clear | Apache-2.0 |
| `qwen3.5:0.8b` | 1.2 GB | 1.3 GB (MLX runner) | 32 ms (1.1 s on the first call) | 155–200 tok/s | Yes | 2–3 of 4 | Fluent but loose on facts | Apache-2.0 |
| `qwen3:0.6b` | 0.5 GB | ~1.5 GB (not measured at 8K) | 14–18 ms | 200–250 tok/s | Yes | 2–3 of 4 | **Wrong** (said water vapour makes the sky blue) and a Chinese word slipped in | Apache-2.0 |
| `qwen3:4b` (reference) | 2.5 GB | ~4 GB | 65 ms | 44–90 tok/s | **No**: the thinking came back as the answer ("Okay, the user is asking…") | 3 of 4 | — | Apache-2.0 |

Other small options, not measured: `lfm2.5:1.2b` (~1 GB, LFM licence with a revenue cap) and `gemma3:1b`.

What the measurements say:

- **Speed is no longer the bottleneck** at this size. Every model gave its first token in under 0.1 s once loaded, and a 15-token sentence in about 0.1–0.2 s.
- **Quality falls off fast below 1.5B.** The 0.6B gave a wrong answer to a basic question. The 0.8B was fluent but vaguer.
- **Every small model is unreliable at deciding to start a job**: all of them missed "summarise the PDF in Downloads" at least once. Talk keeps its "Ask every time" note for job approval. A public tool-calling bench agrees on the order: `qwen3:1.7b` 0.96 and `qwen3:0.6b` 0.88 in its latest run, though an earlier run of the same bench ranked the 1.7B lower [R1][R2].
- `reasoning_effort: "none"` works for `qwen3:1.7b`, `qwen3:0.6b` and `qwen3.5:0.8b`, but not for the hybrid `qwen3:4b`. That is why today's catalog uses `qwen3:4b-instruct-2507`.

**Among the small models: `qwen3:1.7b`** for talk (the default is the shared Qwen3.5-4B above). Choose `qwen3.5:0.8b` for the smallest set. Don't use `qwen3:0.6b` for answers.

## 4. Decision / router model (`summary`, quick decisions)

In the cloud this is gpt-6-luna. Locally the job is short: classify, pick a tool, write a short summary.

| Model (Ollama tag) | Disk | Routing evidence | Licence | Notes |
|---|---|---|---|---|
| **Share the talk model** (`qwen3:1.7b`) | 0 extra | 0.96 on Local Agent Bench (latest run) [R2] | Apache-2.0 | No second model in memory |
| `qwen3:0.6b` | 0.5 GB | 0.88 on the same bench [R2]; wrong facts in our test | Apache-2.0 | Good enough to classify, not to summarise facts |
| `lfm2.5:1.2b` (Liquid) | ~1 GB | 0.88–0.92, best at not calling a tool when it should not [R1][R2] | LFM Open License (free under a revenue cap) | |
| `functiongemma` (270M) | ~0.3 GB | 0.64, ~435 ms; picks the wrong tool on keyword traps [R1] | Gemma terms | Too weak alone |

**Default: SelfJev-4B Vision** on the shared Qwen3.5-4B. Among the small models, share `qwen3:1.7b` with talk.

## 4b. Decision models (Jev-style)

A decision model does not write text: it reads the request and a list of options, and returns one option, so it is fast and its answer always fits. Jev is a closed, hosted one; Laya, Kev and NanoJev are open ones [J1]. In Jarvis it would decide things such as "answer, start a job, or zoom", before the talk model writes anything. That is a new step in the turn, for phase 2.

| Model | Size | How it runs | Licence | Evidence |
|---|---|---|---|---|
| **Laya** | 421M parameters (ModernBERT-large; an mmBERT checkpoint for other languages) [J2] | GGUF for llama.cpp (`ggml-org/Laya-GGUF`, Q8_0) [J4]; not an Ollama tag | Apache-2.0 [J2] | Fast, best with 20 options or fewer; 0.43 vs Jev's 0.87 on Banking77 (77 options) [J3] |
| Kev 0.8B | 0.8–1.5 GB (Qwen3.5-0.8B base) [J5] | `ollama pull kev:0.8b` [J5]; also MLX via its own `kev.serve` [J6] | Not confirmed | Kev-9B trails Jev by ~4.5 points (author's numbers) [J1] |
| NanoJev | Not published | Not found: only a listing, by TianyuCodings, September 2026 [J7] | Not confirmed | None found |

**Among the other decision models: Laya**, because it is the smallest and its licence is clear, with Kev 0.8B as the Ollama option. NanoJev stays in the list as asked, marked "not tested", until its runner and licence are found. Note that Laya and Kev do not run in Ollama the same way as the chat models, so phase 2 needs a small llama.cpp path for Laya.

## 5. Vision (`vision`, optional) and control

`qwen3:1.7b` reads text only, so vision needs its own model.

| Model (Ollama tag) | Disk | Notes |
|---|---|---|
| **`qwen3.5:0.8b`** | 1.2 GB | Image input and tools [L1]; text measured above; **images not tested yet** |
| `qwen3-vl:2b` | ~1.9 GB [V1] | Proven vision family. The MLX 4-bit 2B build loops on some images [V3]; the Ollama build is not tested |
| `qwen3-vl:4b-instruct` | ~3.3 GB [V1] | Today's default; the most reliable here, but bigger |
| `moondream` | ~1.7 GB [V1] | Captions only, no tool calls: zoom only, never control |

**Default:** the shared Qwen3.5-4B (adapter off). Among the small models: `qwen3.5:0.8b`, if it reads screenshots well in phase 2, else `qwen3-vl:2b`. Control (mouse and keyboard) needs reliable clicks, and a sub-2B model will often miss them: keep control on a cloud model, or on `qwen3-vl:4b-instruct` with Dry run, and say so in Settings.

The **worker** role (file jobs) is outside this brief. Sub-2B models are poor at multi-step file work: the default is the shared Qwen3.5-4B, still weak at long file jobs, with a cloud model as the upgrade.

## Recommended default set ("All on this Mac")

| Role | Model | Disk | RAM loaded |
|---|---|---|---|
| Speech to text | Qwen3-ASR 0.6B (`mlx-audio`), 8-bit | ~0.7–1.0 GB | ~1.3 GB [Q1] |
| Text to speech | Qwen3-TTS 0.6B (`mlx-audio`) | ~1–1.5 GB | ~1.5–2 GB (not verified) |
| Talk, summary, worker, vision, decisions | Qwen3.5-4B 4-bit + SelfJev-4B Vision LoRA (MLX, in the brain) | 3.26 GB | 3.0–4.2 GB (measured) |
| **Total** | | **~4.4–6 GB** | **~6–7.5 GB** |

Today's `on_this_mac` preset needs about 11 GB of disk and four models. This set needs a 16 GB Mac. On an 8 GB Mac, pick Parakeet and Kokoro instead (both in the list), which saves about 1.5–2 GB of memory.

**Voice round trip, measured on this Mac** (M5 Pro, 48 GB, 21 December 2026; main at `db76f69`). Real engines, warm, three to five runs each: a 3–4 s question spoken by the TTS, transcribed, answered by `qwen3.5-4b-selfjev` (adapter off, a `start_job` tool offered, 19-token answer), then the start of the answer synthesized. The end-of-speech wait is Jarvis's VAD setting, not measured.

| Step | Qwen3-TTS 0.6B, streamed (default) | Qwen3-TTS 0.6B, whole sentence (before) | Kokoro-82M |
|---|---|---|---|
| End-of-speech wait (`end_silence_ms`) | 700 ms | 700 ms | 700 ms |
| Speech to text, Qwen3-ASR 0.6B | 100–130 ms | 95–180 ms | 85–95 ms |
| Answer, Qwen3.5-4B (whole answer, not streamed) | 420–610 ms | 400–540 ms | 305–385 ms |
| Speech until the first sound can play | first 0.32 s chunk: **135–185 ms** | whole first sentence (~5–6 s of audio): 1,390–2,020 ms | whole first sentence: 145–285 ms |
| App prebuffer before playing | 80 ms | 80 ms | 80 ms |
| **End of speech to first sound** | **~1.5–1.7 s** | ~2.7–3.5 s | ~1.3–1.5 s |
| Memory (MLX active, all three loaded) | 6.1 GB (peak 6.9 GB) | 6.1 GB (peak 9.7 GB) | 4.4 GB (peak 6.0 GB) |
| First load | ASR 1.2 s, TTS 1.5 s, LLM 1.7 s | ASR 1.0–1.2 s, TTS 2.0–2.2 s, LLM 1.4–1.6 s | same |

The streamed column was measured on 21 December 2026 after the streaming change, five warm runs: the brain hands Qwen3-TTS audio to the app every 0.32 s of speech as the model makes it (mlx-audio's `stream=True`, `streaming_interval=0.32`), instead of after the whole sentence. Qwen3-TTS makes speech about 3× faster than real time (5.9–7.4 s of audio in 1.8–2.6 s), so the chunks stay ahead of playback. Talk-over still cancels the reply: the brain stops the model at its next chunk and the app flushes what it holds. Kokoro and `say` still give a sentence whole. Decisions were not in this path.

**After two changes, 22 December 2026.** Two small models on this Mac (Silero for speech, Smart Turn for "have you finished?") now end a turn, and the first sentence is spoken while the model still writes the rest. Medians of three runs, end of speech to first sound:

| Talk model | Before | After |
|---|---|---|
| Qwen3.5-4B on this Mac | 2.38 s | **1.16 s** |
| OpenAI `gpt-6-luna` | 2.52 s | **1.61 s** |

The silence waited for before a turn ends fell from a median of 704 ms to 307 ms. Synthetic voices only: with a 400 ms pause inside a sentence, 7 of 16 were taken for the end (0 before); with 800 ms, 13 of 16 (16 before). When you go on before any sound of the answer was played, Jarvis drops that answer and takes both parts as one turn.

**Decisions, measured on this Mac** (21 December 2026, main at `ff111bf`): `make_decider("local:selfjev-4b-vision")`, adapter on, through `jarvis.decide`; a frame is a 1,400 × 1,000 app screenshot (JPEG). Two fresh processes, five warm calls each.

| Questions | Cold (first call, model load included) | Warm median (min–max) |
|---|---|---|
| `route` (quick or task), text only | 2.3–2.4 s | 100–180 ms (97–233) |
| `addressed_to_agent` + `risk` + `step_done`, one frame | 3.1 s (vision encoder loads too) | 820–890 ms (766–1,102) |
| `target` among 4 options, one frame | — | 560–575 ms (454–719) |

The frame costs most of the time: each call encodes the screenshot again. Memory with only the decision path loaded: 3.2 GB MLX active (peak 4.2 GB). Answers were sensible: route = task for a rename job, risk 2.5/4 for "click Send", target = the Settings gear.

Alternative sets for the picker:

- **Smallest** (~2.2 GB disk): Parakeet q4, `say`, `qwen3.5:0.8b` for everything.
- **Most languages**: Whisper turbo or Qwen3-ASR 0.6B, Qwen3-TTS 0.6B, `qwen3:1.7b` (Qwen3 covers 100+ languages).
- **Safest today** (no new code): Parakeet, `say`, `qwen3:4b-instruct-2507` + `qwen3-vl:4b-instruct` (today's preset minus the 8B models).

## How it plugs into Jarvis

**Roles and provider ids.** No new roles and no new provider: everything stays `provider: "local"`.

- `voice` model ids stay speech engines (`parakeet-mlx`, `mlx-whisper`, `whisper-server`, `apple-speech`), plus a new `qwen3-asr-mlx`. The voice **name** gets new values for Kokoro (`kokoro:af_heart`, and so on) and Qwen3-TTS, next to the `say` voices, so `tts_say.py` gains a sibling that implements `TextToSpeech`.
- The chat roles keep Ollama tags as model ids. `_CURATED["…"]["local"]` gets the lists above, first entry = default, and the `on_this_mac` preset ("All on this Mac") uses the default set.
- Send `reasoning_effort: "none"` on the local `/v1/chat/completions` call [L5]. It turns thinking off for `qwen3:1.7b`, `qwen3:0.6b` and `qwen3.5:0.8b` (measured), and instruct models ignore it.

**Install paths.**

| What | Command | Where it lands |
|---|---|---|
| Parakeet | `pip install 'jarvis[parakeet]'` (exists) | `~/.cache/huggingface` |
| Whisper turbo | `pip install 'jarvis[mlx]'` (exists) | `~/.cache/huggingface` |
| Kokoro, Qwen3-ASR, Qwen3-TTS | new extra `tts = ["mlx-audio==<pin>"]` | `~/.cache/huggingface` |
| Default LLM and decisions | `pip install 'jarvis[selfjev]'` (mlx-vlm 0.8.5, mlx-lm 0.32.2); weights `mlx-community/Qwen3.5-4B-MLX-4bit` and `Jwuthrich/selfjev-4b-vision` (the engine only reads them from the cache, never downloads) | `~/.cache/huggingface` |
| Small LLMs | `ollama pull qwen3:1.7b` and `ollama pull qwen3.5:0.8b` | `~/.ollama/models` |

**Servers.** The default LLM runs in the brain process (MLX), so it needs no server; it becomes a new local engine next to the Ollama path, with the ids `qwen3.5-4b-selfjev` (chat) and `selfjev-4b-vision` (decisions). Other LLMs: Ollama at `127.0.0.1:11434/v1` (already probed by `local_server.py`, which refuses `:cloud` models). Speech: in-process MLX, as `parakeet-mlx` already is, so there is no new port. `mlx_audio.server` (OpenAI `/v1/audio/speech` and `/v1/audio/transcriptions`) [S1] is the fallback if loading MLX in the brain process costs too much.

**Settings list (phase 2).** Per role, one row per model as in Freefall: name, "Recommended" on the default, size, one line of trade-offs, and a state: **In use**, **Installed**, or **Download**. Download runs `ollama pull` or the Hugging Face download, after the user clicks; nothing downloads before that. The list shows the exact command for users who prefer the terminal.

## Open questions for phase 2

1. ~~Port SelfJev's `Qwen35Scorer` to MLX~~ Done; its accuracy on SelfJev's eval data matches the published scores (above).
2. Kokoro and Qwen3-TTS first-audio latency on this Mac, through `mlx-audio`.
3. Does loading MLX speech models in the brain process slow the event loop? If so, use `mlx_audio.server`.
4. ~~Can the 4-bit base with a bf16 LoRA keep SelfJev's scores?~~ Yes on the samples measured (above).
5. ~~Chat with the adapter off~~ Measured (above); screenshot reading checked on one made-up invoice only.
6. Ollama keeps a model loaded for 5 minutes by default; a voice assistant wants `keep_alive` longer for the talk model. Ollama also defaults to a 32K context, which doubles the memory of `qwen3:1.7b` (4.9 GB measured vs 2.0 GB at 8K), so Jarvis should send `num_ctx`.
7. Tool choice on Jarvis's real prompts and tools, on more than four requests.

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
- [R1] [Local Agent Bench: 21 models on tool calling](https://mikeveerman.be/blog/github-2026-02-06-tool-calling-benchmark/) (earlier run), [FunctionGemma](https://blog.google/technology/developers/functiongemma/)
- [R2] [Local Agent Bench repo](https://github.com/MikeVeerman/tool-calling-benchmark) (latest run), [Tool calling with small Ollama models](https://ankurm.com/tool-calling-small-local-models-ollama-langchain4j/)
- [V1] [Local vision models 2026](https://www.promptquorum.com/power-local-llm/local-vision-models-llava-ollama-2026)
- [V2] [Ollama models cheat sheet](https://computingforgeeks.com/ollama-models-cheat-sheet/)
- [V3] [Local LLM speed on a Mac (May 2026)](https://augmentedmind.io/research/local-ai/local-llm-speed-mac-may-2026/)
- [J1] [Top open-source Jev alternatives (DataCamp)](https://www.datacamp.com/blog/top-open-source-jev-alternatives), [Laya vs Nimble vs Kev](https://www.besthub.dev/articles/laya-vs-nimble-vs-kev-choosing-the-right-open-source-jev-for-agents-e8628c2704aa)
- [J2] [What is Laya? Laya vs Jev](https://pub.towardsai.net/what-is-laya-laya-vs-jev-explained-simply-f7125dd3e582), [Kerala engineer built an open-source Jev alternative](https://analyticsindiamag.com/ai-features/this-kerala-engineer-built-open-source-jev-alternative-a-year-before-the-hype)
- [J3] [Laya vs Jev (layer3labs)](https://www.layer3labs.io/comparisons/laya-vs-jev), [Laya vs Jev: speed wins, zero-shot fails](https://www.besthub.dev/articles/open-source-decision-model-laya-vs-jev-speed-wins-zero-shot-fails-befced0a2228)
- [J4] [alas issue #1775: typed-decision models on device](https://github.com/mrmans0n/alas/issues/1775)
- [J5] [Ollama kev](https://ollama.com/library/kev), [ollaya-dev/kev](https://huggingface.co/ollaya-dev/kev), [Kev README](https://raw.githubusercontent.com/jaredpalmer/kev/main/README.md)
- [J6] [Kev, run locally (DEV)](https://dev.to/ayush7614/kev-an-open-source-jev-alternative-i-ran-locally-gek)
- [J7] [NanoJev listing](https://www.gradually.ai/en/ai-models/nanojev/)
- [SJ1] [Jwuthrich/selfjev-4b-vision](https://huggingface.co/Jwuthrich/selfjev-4b-vision) (model card, `adapter_config.json`, `model.json`)
- [SJ2] [SelfJev on GitHub](https://github.com/Jwuthri/SelfJev), [4-bit build](https://huggingface.co/Jwuthrich/selfjev-4b-vision-4bit)
- [M1] [Qwen3.5-4B MLX card (mlx-lm ≥ 0.32.2)](https://huggingface.co/ytfsic/Qwen3.5-4B-Hindsight-Synthesis-MLX-8bit), [Rapid-MLX: Qwen3.5 LoRA serving](https://github.com/raullenchai/Rapid-MLX/pull/5971)
- [M2] [mlx-lm #1956: LoRA on Qwen3.5 is slow](https://github.com/ml-explore/mlx-lm/issues/1956), [mlx-vlm #2688](https://github.com/Neywa-Labs/mlx-vlm/issues/2688)
