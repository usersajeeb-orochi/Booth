import { h, clear, pageHead } from "./ui.js";

const code = (t) => h("pre", { class: "code", text: t });

export function mountHelp(view) {
  clear(view).append(pageHead("Help", "Everything runs on this computer. No account, no upload, no internet needed after setup."),
    h("div", { class: "stack", style: { maxWidth: "800px" } },
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Directives you can write in a script" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Put these in square brackets anywhere in the script." }),
        code("[pause 1.5s]      silence. Also 800ms, or just 2 for two seconds\n[voice George]     switch voice from here on. [voice default] goes back\n[speed 0.9]        change speaking speed from here on. [speed default] resets\n// a note         ignored. Also works after a sentence on the same line"),
        h("p", { class: "muted", text: "A blank line between paragraphs adds a longer pause. Change how long pauses are with the Pauses slider." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Reactions" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Tags change how a line is delivered or add a sound. Use the Reaction menu above the script, or type them." }),
        code("[whisper] I should not tell you this.      delivery: lasts until [normal], another delivery tag,\n                                                 [/whisper], or the end of the paragraph\n[excited] We won! [normal] Anyway.\nThat was close. [sigh] Let us move on.         sound: placed where the tag is\n[laugh] Ha, no way.                            laughs, chuckles, gasps, sniffs, applause and more"),
        h("p", { class: "muted", text: "Deliveries: whisper, excited, cheerful, sad, tired, calm, serious, dramatic, curious, nervous, sarcastic, angry, shout. Sounds: laugh, chuckle, giggle, hmm, ooh, aww, ahem, sigh, gasp, breath, sniff, applause." }),
        h("p", { class: "faint small", text: "Be realistic about these. Booth does not have an emotion model. Deliveries adjust speed, pitch, loudness and tone, and whispering is a processing effect. Laughs and hums are spoken by the voice itself; sighs, gasps and breaths are synthesised. They are convincing in small doses and obvious when overused. The Reactions slider in the Sound group scales all of it, and Off ignores every tag." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Edit audio and Transcribe" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Edit audio trims, cuts, fades, levels, cleans noise, shortens long pauses and changes speed on any recording. Drag across the waveform to select, then use the tools. Every step is kept, so Undo always works, and your original file is never touched." }),
        h("p", { class: "muted", text: "Transcribe turns speech into an SRT or VTT file on this computer. After that, Add reactions suggests a tag for each line from its words, punctuation and how it was spoken. Check the suggestions, then export subtitles or Send to Studio to speak the script with the tags." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "What the voice does with numbers and symbols" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Booth spells these out before speaking, so the voice does not guess. Every sentence in the Rundown shows what it will actually say." }),
        code("$5 million            five million dollars\n2024                  twenty twenty-four\n1905                  nineteen oh five\n3:30 pm               three thirty P.M.\n80%                   eighty percent\nMarch 5th, 2021       March fifth, twenty twenty-one\n5km, 3/4 cup          five kilometers, three quarters cup\nDr. Smith             Doctor Smith"),
        h("p", { class: "muted", text: "Anything it still says wrongly goes in the Pronunciation list." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Working fast" })), h("div", { class: "p stack" },
        h("p", {}, "Edit one line of a long script and render again: only that sentence is spoken again. The rest comes from the sentence cache."),
        h("p", {}, h("span", { class: "kbd", text: "Ctrl" }), " + ", h("span", { class: "kbd", text: "Enter" }), " renders. ", h("span", { class: "kbd", text: "Space" }), " plays and pauses when you are not typing."),
        h("p", {}, "Fit to a target length changes the speaking speed within a natural range so a script lands on 60 seconds, for example. If the script is far too long or short, Booth tells you what it reached."))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Loudness" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "−16 LUFS suits YouTube, podcasts and social video. −14 is louder. The true-peak ceiling keeps the loudest moment under the limit even after MP3 or platform re-encoding. The readout on the transport shows what the finished file measured." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Using Booth from Claude" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Settings > Connect Claude turns on a private API key and shows ready-to-paste setup for Claude Desktop and Claude Code. Then you can ask Claude things like: speak this script with a sigh in the middle, transcribe interview.mp3 and add reactions, or remove the long pauses from this recording." }),
        h("p", { class: "muted", text: "Claude reads audio only from the inbox folder next to Booth and saves edited audio to the exports folder. Claude in the browser (claude.ai) cannot connect to a program on your computer." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Updates" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Booth looks for a new version on GitHub every few hours and downloads it quietly. Nothing changes until you press Restart and update (in Settings > Updates or in the bar at the top). Your projects, voices, models and settings are never touched. If the new version does not start, Booth goes back to the old one by itself. You can turn the background check off in Settings." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "If something goes wrong" })), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "The first render after starting is slower because the model loads. Closing the Booth window stops the app. If the page says it cannot reach Booth, start Booth again from Start Booth.bat. A log is kept in data/logs/booth.log inside the Booth folder." })))),
    h("div", { class: "view-end" }));
}
