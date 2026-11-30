# Booth

A private voiceover workshop that runs on your own computer. Write a script, pick a voice, render it. Edit the audio. Turn any recording into subtitles. Nothing is uploaded anywhere: after the first-time model downloads, Booth works offline.

Version 2.2.0 · Windows 10/11 (64-bit) · no account · no API key

## What is in it

**Studio** – paste or write a script, choose a voice, render to MP3, WAV or FLAC. Long scripts are split into natural chunks, with pause, speed, pitch and loudness controls, a rundown that shows each chunk and its tags, and a time estimate before you render.

**Reactions** – put tags in the script the way you would with ElevenLabs:

| Kind | Tags |
|---|---|
| Delivery (lasts until `[normal]`, another delivery tag, a closing tag such as `[/whisper]`, or the end of the paragraph) | `[whisper]` `[excited]` `[cheerful]` `[sad]` `[tired]` `[calm]` `[serious]` `[dramatic]` `[curious]` `[nervous]` `[sarcastic]` `[angry]` `[shout]` |
| Sounds (inserted at that point) | `[laugh]` `[chuckle]` `[giggle]` `[hmm]` `[ooh]` `[aww]` `[ahem]` `[sigh]` `[gasp]` `[breath]` `[sniff]` `[applause]` |

Example: `I did not expect that. [gasp] [excited] It actually worked! [laugh] [normal] Anyway, next step.`
The **Reactions** slider (0 = off, 1 = natural, up to 1.5) controls how strong they are.

**Edit audio** – open any audio or video file (or something from your Library) and make basic edits without touching the original: trim, cut, silence a part, fade in/out, volume, normalise (loudness or peak), tone presets (warm, broadcast, clarity, bright, de-ess, phone), noise reduction, remove long pauses, change speed, insert silence, reverse, make mono. Undo, redo and "back to original" all work, and you can download as MP3, WAV or FLAC.

**Transcribe** – drop in a recording and get subtitles (SRT or VTT) using Whisper running locally. Choose the caption style (standard, short, sentence), characters per line and lines per caption. You can import an existing SRT/VTT instead, fix the text and timings by hand, split and join cues, and export SRT, VTT, TXT or JSON.
**Add reactions** reads the transcript and suggests tags for each line (laughs, sighs, whispers, excitement) from the words, punctuation, capitals and, if you leave "use audio" on, how the speaker actually sounded. You can edit or remove any suggestion. **Send to Studio** turns the subtitles into a script so the same lines can be voiced again with reactions.

**Library** – everything you have rendered, with play, download, edit and subtitles buttons.

**Connect Claude** – turn on a private API key (Settings → Connect Claude) and Claude Desktop or Claude Code can speak scripts, transcribe, add reactions and edit audio for you. `Connect Claude.bat` sets up Claude Desktop in one step. Details in [API.md](API.md).

Optional: **voice cloning** (Chatterbox) from a short sample of a voice you have the right to use.

## Install

**Easiest: Booth.exe.** Download `Booth.exe` from the [latest release](../../releases/latest), put it in an empty folder and double-click it. It asks where to keep Booth, downloads it, installs everything inside that folder and starts it. Next time, double-click it again. Windows may warn that the file is from an unknown publisher (the exe is not code-signed); choose *More info* then *Run anyway* if you trust this repository.

**Or by hand:**

1. Unzip the folder somewhere with about 5 GB free (for example `C:\Booth`). Avoid folders that need admin rights, such as `C:\Program Files`.
2. Double-click **Install.bat**. It downloads a private copy of Python and the components, checks the downloads against known hashes, then fetches the default voices and the speech-recognition model. It needs internet once and takes 10–30 minutes depending on your connection. Nothing is installed outside the Booth folder.
3. Double-click **Start Booth.bat**. Your browser opens at `http://127.0.0.1:7861`.

To let Claude use Booth, double-click **Connect Claude.bat** (see [API.md](API.md)). Claude in a web browser cannot connect to a program on your computer; use Claude Desktop or Claude Code.

Voice cloning is separate: run **Install Voice Clone (optional).bat** (about 2 GB more).

Booth checks for new versions by itself (Settings > Updates, can be turned off) and installs them only when you press *Restart and update*. See [UPDATES.md](UPDATES.md).

To remove Booth, delete the folder.

Faster voices on an NVIDIA card: open PowerShell in the folder and run `powershell -ExecutionPolicy Bypass -File setup\install.ps1 -Gpu`.

## Honest limits

- **Reactions are approximations.** Booth's delivery tags change pitch, pace, loudness and tone with signal processing, and the sounds are short synthesised or voiced events. This is useful and fast, but it is not the learned emotion of a model like ElevenLabs'. A whispered line sounds whispered, not acted. Try a tag, listen, and adjust the Reactions slider.
- **Auto reactions are guesses.** They work from keywords and punctuation, and audio features if available. Review them before using the result.
- **Transcription quality depends on the model.** `small.en` is a good default on a normal PC; `base.en` is faster but makes more mistakes; non-English audio needs a multilingual model, and Booth switches to `small` for that. Names, jargon and noisy recordings need hand correction.
- **Speed.** Without a GPU, voices render slower than real time on weak CPUs. A GPU speeds up the voice engine; transcription stays on the CPU unless the NVIDIA libraries are present.
- **API key.** Anyone who has it can use Booth's voices and the inbox and exports files. It is off by default and never leaves your computer unless you share it.
- **Cloned voices** may only be made from voices you have permission to use.

## Where things are

| Folder | Contents |
|---|---|
| `runtime\` | private Python and installed components |
| `models\` | downloaded voice and speech models |
| `data\` | your projects, edit sessions and transcripts |
| `output\` | rendered audio |
| `voices\` | voice samples for cloning |
| `inbox\` | audio you want Claude to work on (Claude reads only from here) |
| `exports\` | audio Claude's edits produce |

Port 7861 is in use? Set `BOOTH_PORT` before starting, for example `set BOOTH_PORT=7870` in a Command Prompt, then run `Start Booth.bat` from it.

Keyboard: in the editor, Space plays, Delete removes the selection, Ctrl+Z / Ctrl+Y undo and redo, Esc clears the selection. Press Ctrl+Shift+F for a frame-rate meter.

## Security

Booth listens only on your own computer (127.0.0.1). It rejects requests from other websites, other hosts, and anything that did not come from its own page.

---

# Booth (বাংলা)

আপনার নিজের কম্পিউটারে চলা একটি ব্যক্তিগত ভয়েসওভার ওয়ার্কশপ। স্ক্রিপ্ট লিখুন, ভয়েস বেছে নিন, রেন্ডার করুন। অডিও এডিট করুন। যেকোনো রেকর্ডিং থেকে সাবটাইটেল বানান। কিছুই অনলাইনে আপলোড হয় না; প্রথমবার মডেল নামানোর পর ইন্টারনেট ছাড়াই চলে।

## কী কী আছে

- **Studio**: স্ক্রিপ্ট থেকে MP3, WAV বা FLAC। গতি, পিচ, বিরতি ও জোর নিয়ন্ত্রণ করা যায়।
- **Reactions (ElevenLabs-এর মতো ট্যাগ)**: স্ক্রিপ্টের ভেতরে `[whisper]`, `[excited]`, `[sad]`, `[angry]`, `[shout]` ইত্যাদি লিখলে বলার ধরন বদলায় (`[normal]` লিখলে স্বাভাবিক)। `[laugh]`, `[sigh]`, `[gasp]`, `[hmm]`, `[ahem]`, `[breath]`, `[applause]` ইত্যাদি লিখলে ওই জায়গায় শব্দ বসে। “Reactions” স্লাইডারে মাত্রা ঠিক করুন।
- **Edit audio**: ট্রিম, কাট, নীরব করা, ফেড, ভলিউম, নরমালাইজ, টোন, নয়েজ কমানো, লম্বা বিরতি বাদ, গতি বদল, উল্টো করা, মনো। Undo/Redo আছে, মূল ফাইল অক্ষত থাকে।
- **Transcribe**: অডিও থেকে SRT/VTT (Whisper, নিজের পিসিতেই)। লেখা ও সময় হাতে ঠিক করা যায়। **Add reactions** চাপলে প্রতিটি লাইনে উপযুক্ত ট্যাগ প্রস্তাব করে; **Send to Studio** দিয়ে সাবটাইটেলকে স্ক্রিপ্ট বানিয়ে আবার ভয়েস করা যায়।
- **Library**: আগের সব রেন্ডার।
- ঐচ্ছিক: ভয়েস ক্লোনিং (শুধু যে কণ্ঠ ব্যবহারের অনুমতি আপনার আছে)।

## ইনস্টল

1. জিপ খুলে ৫ GB খালি জায়গা আছে এমন ফোল্ডারে রাখুন (যেমন `C:\Booth`)।
2. **Install.bat** ডাবল-ক্লিক করুন। একবার ইন্টারনেট লাগবে, ১০–৩০ মিনিট সময় নিতে পারে। ফোল্ডারের বাইরে কিছু ইনস্টল হয় না।
3. **Start Booth.bat** ডাবল-ক্লিক করুন। ব্রাউজারে `http://127.0.0.1:7861` খুলবে।
4. ভয়েস ক্লোনিং চাইলে **Install Voice Clone (optional).bat** চালান।

## সৎ সীমাবদ্ধতা

- Reactions হলো সিগন্যাল প্রসেসিংয়ের আনুমানিক রূপ; ElevenLabs-এর মতো শেখা আবেগ নয়। শুনে দেখুন এবং স্লাইডার ঠিক করুন।
- অটো-রিঅ্যাকশন শব্দ ও চিহ্ন দেখে অনুমান করে; ব্যবহারের আগে দেখে নিন।
- ট্রান্সক্রিপশনের মান মডেলের ওপর নির্ভর করে; নাম, পরিভাষা ও কোলাহলপূর্ণ রেকর্ডিং হাতে ঠিক করতে হবে। বাংলা বা অন্য ভাষার জন্য বহুভাষী মডেল দরকার (Booth নিজে `small` মডেলে বদলে নেয়), এবং মান ইংরেজির চেয়ে কম হতে পারে।
- জিপিইউ ছাড়া দুর্বল সিপিইউতে রেন্ডার ধীর হতে পারে।
