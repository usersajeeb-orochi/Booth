// Small hand-offs between pages (Library -> Edit audio, Edit audio -> Transcribe, Transcribe -> Studio).
// Kept in one module so pages never import each other and cannot form import cycles.
export const handoff = { edit: null, transcribe: null };

/** Open something in the audio editor: {project_id} or {transcript_id}. */
export function goEdit(spec) { handoff.edit = spec; location.hash = "#/edit"; }

/** Transcribe something: {edit_id} or {project_id}. */
export function goTranscribe(spec) { handoff.transcribe = spec; location.hash = "#/transcribe"; }

/** Epoch seconds from the server -> ISO string for fmtDate. */
export const isoFromEpoch = (sec) => new Date((sec || 0) * 1000).toISOString();
