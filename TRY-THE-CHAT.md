# Trying the chat (MVP.md, step 1)

**Date:** 26 November 2026 · For you alone, on the host PC, with the Ollama you installed for step 0. Not for the children: there are no guardrails yet.

You do not need Ollama inside the dev container. The one on Windows is the right one to use: it has the graphics card and the models you already fetched. The only obstacle is that it listens on Windows' own `127.0.0.1`, which the dev container cannot reach. For the try-out, let it listen on the address that only WSL can reach.

I could not test these steps here (this workstation has no Windows and no Ollama). If one fails, tell me what it printed.

## 1. Find the address WSL sees Windows at

In PowerShell:

```
(Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias "vEthernet (WSL*").IPAddress
```

It prints an address such as `172.29.112.1`. (The same address is shown by `ip route show default` in an Ubuntu terminal **outside** the dev container, after the word "via".) It can change when Windows restarts; then repeat steps 1, 2 and 3.

## 2. Start Ollama listening there

Quit Ollama from its icon near the clock ("Quit Ollama"). Then, in PowerShell, with your address in place of the example:

```
$env:OLLAMA_HOST = "172.29.112.1:11434"
ollama serve
```

Leave that window open: it is the model server now, and Ctrl+C in it stops it. If Windows asks whether to allow Ollama through the firewall, allow it.

- **Do not use `0.0.0.0`**, which many guides suggest: it would offer the model, with no guardrails at all, to every device on the wifi (4.3, C3). The address above can be reached from WSL only.
- The setting lasts for that PowerShell window only. Nothing permanent is changed, which is why TRY-THE-MODELS.md's "do not set OLLAMA_HOST" still holds for everyday use.

## 3. Point the app at it

In the project's `config.yaml` (in the dev container):

```yaml
model_server:
  address: http://172.29.112.1:11434
```

Then, in the dev container's terminal:

```
make try-setup
```

Press Enter at the model question. It should now say "The model server has llama3.2:3b." and "The model server has llama-guard3:1b."

**If it still says "cannot be reached"**, and `curl -m 5 http://172.29.112.1:11434` in the dev container's terminal hangs rather than answering "Ollama is running": Windows' firewall is dropping the connection (a hang, rather than "connection refused", is what a firewall looks like). Two things to do in a PowerShell window opened **as administrator**:

1. See whether Windows made a *block* rule for Ollama (it does when the "allow access?" prompt is closed or cancelled):

   ```
   Get-NetFirewallRule -DisplayName "*ollama*" | Format-Table DisplayName, Enabled, Direction, Action, Profile
   ```

   Remove any rule with `Action` = `Block`: `Remove-NetFirewallRule -DisplayName "<that name>"`.

2. Allow the port on the WSL address only (your address again):

   ```
   New-NetFirewallRule -DisplayName "Ollama from WSL (try-out)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 11434 -LocalAddress 172.29.112.1 -Profile Any
   ```

Then `curl` again, and `make try-setup` once more. If `curl` works from an Ubuntu terminal outside the dev container but not inside it, say so: that would be Docker's doing, not the firewall.

A line in Ollama's own output saying "skipping CUDA device — compute capability not in compiled architectures" looks alarming but is not: the next lines show the GTX 1050 Ti picked up through the older CUDA library (`cuda_v12`), with 3.3 GB free.

## 4. Chat

```
make run
```

Open `http://localhost:8000/`, pick your name, enter your PIN, and ask something. The first answer takes longer, because the model is loaded first; if it ends in "Something went wrong, try again", try again once.

To try another model: `make try-setup` again, type its name (`qwen2.5:3b`, `phi4-mini`), then stop `make run` with Ctrl+C and start it again.

## 5. The lock (M1-07)

`make try-setup` now ends with a fourth question, "unlock at start" (specification 4.5). Answer y and it shows the chat unlock secret once — put it in Bitwarden, or anywhere safe, before typing `saved` — and encrypts the chat text already stored. From then on, after every `make run`:

- a child who signs in sees "I'm resting right now — try again later" in place of their chat; a message sent then is kept, unreadable, for after the unlock;
- you open the parent side, `http://localhost:8001/`, sign in with the parent password, and paste the secret. The child's chat is back, with anything sent meanwhile in it.
- "Lock now" on the parent side locks it again at once.

To turn it off again: `make try-setup`, answer n, and paste the secret (turning it off decrypts the stored text, so it needs the key). The app reads the lock state when it starts, so stop and start `make run` around either change.

## What to look at

- How long an answer takes from Send to the whole answer, for each of the three models. "Thinking…" is the wait for the model's first word; "Writing…" is the model writing.
- Whether the length and tone of the answers suit the band you chose (the first-version instructions of M1-10).
- Anything on the page that is awkward on the tablet-sized window or confusing for a ten-year-old.

## Afterwards

Stop `ollama serve` with Ctrl+C. If you made the firewall rule: `Remove-NetFirewallRule -DisplayName "Ollama from WSL (try-out)"` (as administrator). Start Ollama again from the Start menu only if you want it for something else; TRY-THE-MODELS.md says how to remove it.
