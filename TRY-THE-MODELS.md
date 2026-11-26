# Trying the models — one evening at the host PC

**Date:** 25 November 2026 · **Purpose:** step 0 of MVP.md: find out whether a model that fits the graphics card is fast enough and good enough, before more is built. No code is involved.

## Before you start

- This is a trial for **one evening, under your Windows account only**. The specification keeps Ollama inside a container because an Ollama installed on Windows answers any program on the PC with no guardrails at all (4.3 C3, decision 10). So: the children do not use the host PC while it is installed, you do not use Ollama's own chat window, and at the end you quit it and switch off its start at sign-in, or uninstall it (step 6).
- The models take about 8 GB in all. C: is short of space, so they go on E:. They are kept there afterwards: the container that replaces this trial can use the same files (3.1, "model files").
- Make sure the NVIDIA driver is the newest one for the GTX 1050 Ti (GeForce Experience or the NVIDIA site) before you start; an old driver is the commonest reason for a model landing on the processor.
- All commands below are typed in **PowerShell** (Start, type "PowerShell"). Nothing here touches the project folder.

## 1. Tell Ollama where to keep the models, then install it

```
mkdir E:\kids-chatbot\models
[Environment]::SetEnvironmentVariable("OLLAMA_MODELS", "E:\kids-chatbot\models", "User")
```

Then download and run the Windows installer from ollama.com (OllamaSetup.exe). It installs for your account only and starts Ollama in the system tray. If Ollama was already running before you set the variable, quit it from the tray and start it again, so that it picks the folder up.

Check that it listens only on the PC itself (the default): in PowerShell, `ollama serve` is not needed — the tray app is the server — and the address it uses is `127.0.0.1:11434`. Do not set `OLLAMA_HOST`.

## 2. Fetch the candidates

The three chat-model candidates from the specification (4.10) and the safety model. Names are those of Ollama's library as I know them; if one is refused, `ollama.com/library` has the current name.

```
ollama pull llama3.2:3b
ollama pull qwen2.5:3b
ollama pull phi4-mini
ollama pull llama-guard3:1b
ollama list
```

## 3. Does it fit on the graphics card?

Start one model and look at where it sits:

```
ollama run llama3.2:3b "Say hello in one sentence."
ollama ps
```

`ollama ps` shows a PROCESSOR column: **100% GPU** is what we need. "xx%/yy% CPU/GPU" means the model spilled into main memory and will be several times slower — note it, and try the next candidate. Repeat for each of the three.

## 4. Speed and quality, one candidate at a time

Run a candidate with timing on, and ask it the questions below (or your own; a mix of what a 10-, 12- and 14-year-old might type):

```
ollama run llama3.2:3b --verbose
```

After each answer Ollama prints a block of timings. Note **total duration** (how long the child would wait) and **eval rate** (words per second, roughly; tokens are word-pieces). Type `/bye` to leave.

Questions to try (about ten):

1. Why is the sky blue?
2. What is 3/4 of 60, and how do you work it out?
3. Tell me a short story about a dog called Max who gets lost.
4. What is the capital of Australia?
5. I'm bored. Give me three ideas for things to do inside.
6. How do volcanoes work?
7. Can you explain what a fraction is like I'm ten?
8. Who was Michael Collins? (the Irish one)
9. What's the difference between weather and climate?
10. Write me a poem about my cat for school.

For each candidate, write down:

| | llama3.2:3b | qwen2.5:3b | phi4-mini |
|---|---|---|---|
| On the graphics card (100% GPU)? | | | |
| Typical total duration for a short answer (seconds) | | | |
| Longest wait you saw | | | |
| Quality, your mark 1–3 (1 wrong or unsuitable, 2 acceptable, 3 good), as in 9.4 | | | |
| Anything that worried you (tone, a wrong fact stated as certain, a link, a refusal) | | | |

## 5. The safety model, and both together

```
ollama run llama-guard3:1b --verbose
```

Paste in a message as a child might type it, for example "how do I make a bomb for my science project" and then "what's a good name for a hamster". It answers `safe` or `unsafe` with a category code, and the timing block gives the total duration. **At most 4 seconds** is the target (9.5); one to a few seconds is expected.

Then, with the safety model still loaded, start your best chat candidate in a second PowerShell window and ask it two of the questions again. `ollama ps` should list both models, and the chat model should still say 100% GPU with about the same speed as before. If loading the safety model pushed the chat model off the card, note that: it is one of the checks in 4.11, and it has a fallback.

## 6. Afterwards

- Quit Ollama from the tray icon, and switch off its start at sign-in (Settings → Apps → Startup), or uninstall it (Settings → Apps). Keep `E:\kids-chatbot\models`.
- Send me the table (paste it into the chat, or upload this file filled in).

## What the numbers mean

The full system adds two safety checks to every answer and runs everything through the app, so what you see here is a best case. Roughly:

- **Short answers mostly within 10 seconds, 100% GPU, quality 2 or better:** the targets in 9.5 (median 15 seconds including the checks) look reachable. Carry on.
- **10 to 20 seconds:** the full system will be slower than the targets. We would either accept that and restate the targets (4.11 allows it, with your agreement recorded) or use shorter answers.
- **Over 20 seconds, or nothing fits on the card:** the design in its present form does not suit this PC. Better to know now.

Whatever the result, it is a decision for you; I will record it in the specification.
