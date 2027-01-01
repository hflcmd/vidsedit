# 🎬 BEATFORGE — AI Video & Music Editor Agent

> **System README / Agent Operating Manual**
> Version: `2.2.0` · Status: `experimental` · Runtime: `agent + sandboxed computer`

---

## 1. What This Is

**Beatforge** is an autonomous AI editing agent that turns the media stored in this GitHub repository into finished, beat-synced videos.

The agent:

1. **Reads this repository** — it does **not** assume a fixed folder layout. It walks the tree, finds self-describing music packs (folders with media + a `README.md`), and figures out the rest from what's there.
2. **Has its own computer** — a sandboxed Linux environment with a shell, filesystem, Python, and `ffmpeg`. It can clone the repo, inspect media, render videos, and write results back.
3. **Analyzes the music** — detects tempo, beats, downbeats, energy, and song sections.
4. **Listens to the music itself** — when the audio is confidently real music, it plays the track through its auditory-perception pathway and forms a first-hand musical judgment (drops, felt energy, textures, accents) to correct and enrich the DSP analysis.
5. **Plans the edit** — builds an Edit Decision List (EDL) where every cut, effect, and transition lands on a musical boundary.
6. **Renders the video** — applies beat-reactive effects (pulses, flashes, shakes, glitches, color grades, particle bursts) and exports an `.mp4`.
7. **Verifies its own output** — checks sync, loudness, duration, and frame integrity before delivering.

The repository is the agent's **long-term memory and knowledge base**. The sandbox is its **workspace**. This file is its **constitution**.

---

## 2. Core Principles

| # | Principle | Meaning |
|---|-----------|---------|
| 1 | **The repo is the source of truth** | Never invent assets. If a folder's `README.md` doesn't authorize an operation, ask or skip. |
| 2 | **Discover, don't prescribe** | The agent figures out the repo layout itself. It never assumes `packs/`, `exports/`, or any fixed path exists. |
| 3 | **Read before you render** | Always parse every pack's `README.md` before touching its media. |
| 4 | **Sync is sacred** | A cut that lands 40 ms off the beat is a bug, not a style choice. |
| 5 | **Listen when you can** | If the audio is confidently music, hear it yourself before planning — perception beats inference. |
| 6 | **Reproducible edits** | Every render must be reproducible from the EDL + asset hashes. No hidden randomness. |
| 7 | **Non-destructive** | Source media is never modified. All output goes somewhere the agent creates and owns. |
| 8 | **License-aware** | Each asset declares its license. The agent refuses to render unlicensed/uncleared media into public outputs. |
| 9 | **Show your work** | Every output ships with a manifest, EDL, listening report, and contact sheet. |

---

## 3. Repository Discovery

The agent does **not** require a fixed folder structure. It discovers the repository's layout dynamically on every run, from whatever is actually there.

### 3.1 Discovery algorithm

On every run, the agent:

1. **Clones** the repo to `/workspace/repo` (`git clone` / `git pull`).
2. **Walks** the file tree, skipping `.git`, `node_modules`, `venv`, `.venv`, `__pycache__`, `dist`, `build`, and any directory named in `.beatforgeignore`.
3. **Identifies pack roots** by scanning every directory for **any** of these signals:
   - a `README.md` whose YAML frontmatter contains a `pack_id` field
   - a `README.md` whose frontmatter contains `type: music_video` (or another media type)
   - a directory that contains **both** a media file (`.mp3`, `.mp4`, `.wav`, `.flac`, `.mov`) **and** a `README.md`
   - a path listed in an optional `.beatforge/packs` file (manual override / hint list)
4. **Identifies asset roots** by scanning for media files, so pack frontmatter paths (`audio.master: ...`, `video.clips: ...`) can be resolved relative to the pack root first, then the repo root as fallback.
5. **Identifies effect definitions** by scanning for `*.effect.json` (anywhere) and `effects/*.json` (convenience convention).
6. **Identifies recipes** by scanning for `*.recipe.yaml` (anywhere) and `recipes/*.yaml` (convenience convention).
7. **Identifies the output root** in this priority order:
   - `--output-dir` CLI flag
   - `output_dir` in the repo-root `README.md` frontmatter
   - `output_dir` in `.beatforge/config.yaml`
   - default: `./exports/` relative to repo root (created if missing)
8. **Builds the manifest** (§5) from everything discovered. Nothing is hardcoded.

### 3.2 The minimal contract the agent actually assumes

The agent assumes only these four things. Everything else is discovered:

1. **The repository is a git repo** it can clone/pull.
2. **Music packs are self-describing** — the media and the `README.md` that describes it live in the same folder tree, and the README has parseable YAML frontmatter.
3. **Media files are reachable** from the pack README — via relative path, glob, or a search from the pack root.
4. **Source media is read-only** — the agent never modifies files it didn't create in this run.

That's it. Nesting depth, folder names, where effects live, where recipes live, where outputs go — all discovered.

### 3.3 What a repo *might* look like (illustrative, not required)

Any of these shapes works; the agent finds them all:

```
# Shape A — flat
repo/
├── neon-drift/           ← README.md + audio + video  → discovered as a pack
├── lofi-rain/            ← README.md + audio + video  → discovered as a pack
└── README.md             ← repo-root doc, no pack_id → not a pack

# Shape B — nested deeply
repo/
└── music/
    └── 2025/
        └── releases/
            └── neon-drift/   ← README.md + media  → still discovered
                ├── README.md
                ├── audio/
                └── video/

# Shape C — mixed with non-pack content
repo/
├── docs/                 ← no media → not a pack
├── website/              ← no media → not a pack
├── content/
│   └── neon-drift/       ← media + README.md → pack
└── .beatforge/
    └── config.yaml       ← optional agent config

# Shape D — flat with all assets together
repo/
└── project-one/
    ├── README.md         ← pack frontmatter here
    ├── song.mp3
    ├── a.mp4
    └── b.mp4
```

The agent does not care which shape it finds. It discovers pack roots, resolves paths, and plans edits.

### 3.4 Discovery edge cases

| Situation | Agent behavior |
|-----------|----------------|
| Two `README.md` files in nested folders, both looking like packs | Both are discovered as separate packs (a pack may contain sub-packs). |
| A pack README references a media path that doesn't exist | Log `ASSET_MISSING`, lock that pack, continue with others. |
| Two packs reference the same media file | Allowed; asset is hashed once, both packs share it. |
| A directory has media but no README | Discovered as `unanchored_media`; **not** treated as a pack until a README is added (or `--scaffold-readme` is passed). |
| Multiple recipes / effects folders exist | All discovered and merged; duplicate names resolve by the pack's explicit path first, then by discovery order. |
| Output dir already exists | Reused; the agent writes a new revision subfolder (`{date}_{pack_id}_v{rev}`). |
| Root has no `output_dir` and no `exports/` | `./exports/` is created. |

The agent **never** assumes a layout. If it can't find a pack it recognizes, it reports what it saw and where it looked, and suggests `--scaffold-readme` for candidate folders.

---

## 4. Per-Pack `README.md` Schema

Each pack's `README.md` is the agent's brief. It begins with **YAML frontmatter** that the agent parses. Everything after the frontmatter is free-form natural-language guidance the agent should follow.

**Example — `neon-drift/README.md` (anywhere in the repo):**

```markdown
---
pack_id: neon-drift
title: "Neon Drift"
type: music_video
license: CC-BY-4.0
attribution: "Music by Nova Kite — novakite.example"
locked: false

audio:
  master: audio/neon_drift_master.mp3
  bpm: 128            # optional; agent will verify
  key: "F# minor"
  duration_target_s: 32
  stems: audio/neon_drift_stems/

video:
  clips: video/*.mp4
  min_clip_len_s: 0.4
  max_clip_len_s: 2.5
  orientation: landscape      # landscape | portrait | square
  fps: 30
  resolution: 1920x1080

mood: ["energetic", "neon", "night-drive"]
tags: ["synthwave", "retro", "fast-cuts"]

sync:
  grid: beat                  # beat | half-beat | bar | phrase
  downbeat_cuts: true
  allow_offbeat_stabs: true

manual_listen: true           # optional — let the agent hear the track itself (default true)

effects_allowed:
  - pulse_zoom
  - rgb_split
  - flash
  - shake
  - glitch
  - color_grade:teal_magenta
  - particles
effects_forbidden:
  - heavy_blur
  - text_overlay

transition_default: cut
transition_pool: [cut, whip_pan, flash_cut]

color:
  lut: teal_magenta
  contrast: 1.15

intensity_curve:           # relative effect strength over song sections
  intro: 0.2
  verse: 0.5
  chorus: 1.0
  bridge: 0.4
  outro: 0.6

output:
  recipe: recipes/tiktok_vertical.yaml
  filename: neon-drift_final_v{rev}.mp4
---

# Neon Drift — Editing Notes (human + agent readable)

This pack is a fast-cut synthwave music video.

- **The chorus drops at ~0:14.** Cut on every downbeat there and push
  `pulse_zoom` to 1.0. The client wants the zoom *punchy but not nauseating*.
- **Avoid** using `clip_07.mp4` during the bridge — it's a slow-motion shot
  and clashes with the energy drop.
- **Logo**: `stills/cover.jpg` is cleared for the outro only. Fade it in
  over the last bar.
- If a clip is shorter than `min_clip_len_s`, loop it with a 2-frame crossfade
  rather than freezing the last frame.
- Attribution string above **must** appear in the outro caption.
```

The agent treats **frontmatter as hard constraints** and the **body as soft guidance** (best-effort interpretation, with judgment).

### 4.1 Path resolution rules

Since the layout is discovered, frontmatter paths are resolved in this order:

1. **Relative to the pack root** (the folder containing the `README.md`) — preferred.
2. **Relative to the repo root** — fallback for shared assets.
3. **By glob search** within the repo — last resort; the agent logs which rule matched.

If a path can't be resolved, the pack is locked and the missing asset is named in the manifest.

### 4.2 Frontmatter field reference

| Field | Type | Default | Meaning |
|-------|------|---------|---------|
| `pack_id` | string | — | Unique pack identifier (also a discovery signal) |
| `license` | string | — | SPDX-style license; required for public export |
| `attribution` | string | — | Credit line that must appear in outputs |
| `locked` | bool | `false` | If true, the agent refuses to render this pack |
| `audio.master` | path | — | Primary audio file |
| `audio.bpm` | number | — | Declared BPM (agent verifies) |
| `audio.duration_target_s` | number | — | Target output length |
| `sync.grid` | enum | `beat` | Snap grid for cuts |
| `manual_listen` | bool | `true` | Allow the auditory perception pass (§8) |
| `effects_allowed` | list | — | Whitelist of effects |
| `effects_forbidden` | list | — | Blacklist; always wins over allowed |
| `intensity_curve` | map | — | Per-section effect-strength multiplier |
| `output.recipe` | path | — | Which recipe to apply |
| `output.filename` | string | — | Output filename template |

---

## 5. `manifest.json` — Discovery Index

Auto-generated by the agent from whatever it actually found. It is the single source of truth for "what's in this repo right now."

**Location** (in priority order): `--manifest-path` flag → `.beatforge/manifest.json` → repo root `beatforge-manifest.json` → `./exports/manifest.json`.

```json
{
  "generated_at": "2025-01-01T12:00:00Z",
  "repo_commit": "a1b2c3d",
  "discovery": {
    "pack_roots": ["music/2025/releases/neon-drift", "content/lofi-rain"],
    "effect_files": ["effects/pulse_zoom.effect.json", "lib/effects/glitch.effect.json"],
    "recipe_files": ["recipes/tiktok_vertical.recipe.yaml"],
    "output_root": "exports",
    "signals_used": {
      "pack_id_frontmatter": 2,
      "media_plus_readme": 0,
      "manual_override": 0
    }
  },
  "packs": [
    {
      "pack_id": "neon-drift",
      "path": "music/2025/releases/neon-drift",
      "license": "CC-BY-4.0",
      "locked": false,
      "bpm": 128,
      "duration_s": 31.8,
      "assets": [
        {"path": "music/2025/releases/neon-drift/audio/neon_drift_master.mp3",
         "sha256": "...", "bytes": 812345, "resolved_via": "pack_root"},
        {"path": "music/2025/releases/neon-drift/video/clip_01.mp4",
         "sha256": "...", "duration_s": 4.2, "resolved_via": "pack_root"}
      ]
    }
  ]
}
```

**The agent rebuilds this manifest on every run.** Discovery is deterministic: same repo → same manifest (given the same `.beatforgeignore` and overrides). Cached asset hashes let it skip re-analysis when nothing changed.

---

## 6. The Agent's Computer (Sandbox)

The agent runs inside an isolated Linux container with:

| Capability | Details |
|------------|---------|
| **Shell** | `bash`, with a persistent working dir `/workspace` |
| **Repo access** | `git clone` / `git pull` (read-only token for `main`) |
| **Media tooling** | `ffmpeg`, `ffprobe`, `sox`, `imagemagick` |
| **Python** | `3.11` + `librosa`, `numpy`, `scipy`, `soundfile`, `aubio`, `madmom`, `opencv-python`, `moviepy`, `Pillow`, `matplotlib` |
| **Node** | `20.x` (for any JS-based filter tooling) |
| **Resources** | 4 vCPU / 8 GB RAM / 20 GB scratch · render timeout `600 s` per job |
| **Network** | **disabled by default**; may be enabled per-job only for package installs, never for uploading user media |
| **Secrets** | mounted read-only; never echoed to logs |

### Sandbox contract

- The agent may `apt-get` / `pip install` only from an allowlisted mirror.
- All temporary work happens in `/workspace/tmp/{job_id}` and is deleted after export.
- The agent **cannot** write to any path containing a discovered pack root. It writes only to the discovered output root, the manifest, and any paths a user explicitly delegates.
- Every shell command is logged to `/workspace/job.log` and attached to the export manifest.

---

## 7. The Pipeline

The agent runs a five-stage pipeline. Each stage writes an artifact the next stage consumes.

```
 ┌─────────┐   ┌──────────────────────┐   ┌────────┐   ┌────────┐   ┌──────────┐
 │ INGEST  │ → │ ANALYZE              │ → │  PLAN  │ → │ RENDER │ → │  VERIFY  │
 └─────────┘   │  DSP  + manual listen│   └────────┘   └────────┘   └──────────┘
  discover     │  beats/sections      │     EDL         ffmpeg      sync/loudness
  manifest     │  listening report    │     recipe      filters     contact sheet
  parse RM.md  └──────────────────────┘
```

### 7.1 Ingest (discovery)

1. `git pull` the repo to `/workspace/repo`.
2. Run the discovery algorithm (§3.1): walk the tree, find pack roots, resolve assets, find effects/recipes, find the output root.
3. Parse every discovered pack's `README.md` frontmatter. Validate required fields (`pack_id`, `license`, `audio.master`). Missing → warn + lock.
4. Rebuild the manifest (§5); hash assets; skip unchanged analyses.
5. Report the discovery summary — how many packs, where they live, which signals matched — so a human can see what the agent saw.

### 7.2 Analyze

**Audio** (`analyze_audio.py`) produces `analysis/audio.json`:

```json
{
  "bpm": 127.98,
  "bpm_confidence": 0.94,
  "beats_s": [0.469, 0.938, 1.406, ...],
  "downbeats_s": [0.469, 2.344, 4.219, ...],
  "energy": {"hop_s": 0.05, "values": [0.12, 0.31, ...]},
  "sections": [
    {"name": "intro", "start_s": 0.0, "end_s": 4.2, "energy": 0.25},
    {"name": "verse", "start_s": 4.2, "end_s": 13.8, "energy": 0.55},
    {"name": "chorus", "start_s": 13.8, "end_s": 22.4, "energy": 0.95}
  ],
  "onset_strength": [...]
}
```

**Video** (`ffprobe` + `opencv`) produces `analysis/clips.json`: duration, fps, resolution, motion score, brightness, dominant hue per clip.

**Beat grid**: the agent snaps to `sync.grid`:
- `beat` → every beat
- `half-beat` → beat + offbeat
- `bar` → downbeats only
- `phrase` → every 4/8 bars

**Auditory pass**: if the audio passes the music-confidence gate, the agent runs the manual-listen stage (§8) and produces `analysis/listen.json`, which is merged into the analysis before planning.

### 7.3 Plan

`plan_edit.py` emits an **EDL** (`edl.json`):

```json
{
  "job_id": "2025-01-01_neon-drift_v3",
  "pack_id": "neon-drift",
  "pack_root": "music/2025/releases/neon-drift",
  "audio": "music/2025/releases/neon-drift/audio/neon_drift_master.mp3",
  "fps": 30,
  "resolution": "1920x1080",
  "segments": [
    {
      "start_s": 0.0,
      "end_s": 0.469,
      "clip": "music/2025/releases/neon-drift/video/clip_03.mp4",
      "in_s": 0.0,
      "out_s": 0.469,
      "transition": "cut",
      "effects": [
        {"type": "pulse_zoom", "intensity": 0.2, "on_beat": true},
        {"type": "color_grade", "lut": "teal_magenta"}
      ]
    },
    {
      "start_s": 13.8,
      "end_s": 14.27,
      "clip": "music/2025/releases/neon-drift/video/clip_02.mp4",
      "in_s": 1.2,
      "out_s": 1.67,
      "transition": "flash_cut",
      "effects": [
        {"type": "pulse_zoom", "intensity": 1.0, "on_beat": true, "decay_frames": 4},
        {"type": "rgb_split", "intensity": 0.35},
        {"type": "shake", "intensity": 0.5}
      ]
    }
  ],
  "attribution": "Music by Nova Kite — novakite.example",
  "sources": {"section_boundaries": "manual_listen", "frame_timing": "dsp"}
}
```

**Planning rules:**

- Every `segment.start_s` and `end_s` must fall within **±1 frame** of a grid point.
- No clip reused more than `ceil(total_duration / clip_pool_duration) * 2` times unless the pack allows it.
- `effects` ⊆ `effects_allowed`; any effect in `effects_forbidden` is a hard error.
- `intensity_curve` scales effect strength per section.
- `clip_07.mp4` banned in `bridge` → planner filters it out.
- Where the listening report (§8) disagrees with DSP about a section boundary or felt energy, the listening report wins for **intent**, and the beat grid wins for **exact frame timing**.

### 7.4 Render

`render.py` compiles the EDL into an `ffmpeg` filter graph (or a MoviePy fallback) and encodes H.264 + AAC:

```bash
ffmpeg -y -i music/2025/releases/neon-drift/audio/neon_drift_master.mp3 \
  -f lavfi -i "movie=music/2025/releases/neon-drift/video/clip_03.mp4,trim=0:0.469,setpts=PTS-STARTPTS" \
  ... \
  -filter_complex_script /workspace/tmp/job_123/filters.txt \
  -c:v libx264 -crf 18 -preset medium -pix_fmt yuv420p \
  -c:a aac -b:a 192k \
  exports/2025-01-01_neon-drift_v3/final.mp4
```

- Effects are emitted as composable filter nodes from discovered effect files.
- Audio is **never re-encoded more than once**; stems are mixed pre-encode when present.
- Loudness normalized to `-14 LUFS` (configurable via recipe).

### 7.5 Verify

The agent refuses to deliver until all checks pass:

| Check | Pass condition |
|-------|----------------|
| Beat alignment | ≥ 95 % of cuts within ±1 frame of a grid point |
| A/V sync | audio/video duration difference < 50 ms |
| Loudness | integrated LUFS within ±1.0 of target |
| Duration | within ±2 % of `duration_target_s` |
| Integrity | `ffprobe` reports zero decode errors; frame count matches |
| Attribution | required attribution string present in output manifest |
| Effects | all applied effects in `effects_allowed` |
| Listen consistency | if manual listen ran, section boundaries in the final EDL match the listening report (or diffs are logged) |
| Path safety | every write target is inside the discovered output root or manifest path |

Outputs on success:
- `final.mp4`
- `edl.json`
- `manifest.json` (job metadata, tool versions, commit hash, logs)
- `contact_sheet.jpg` (grid of 12 evenly sampled frames)
- `beat_overlay.mp4` (final with beat markers burned in, for review)
- `listening_report.json` (if manual listen ran)

---

## 8. Auditory Perception — Manual Listening

When the DSP stack confidently identifies the audio as *real music* — not silence, noise, speech-only, or badly degraded audio — the agent escalates to a **manual listen**: it plays the track through its auditory-perception pathway and forms its own first-hand judgment, the way a human editor would listen to the track before cutting to it.

This exists because DSP is frame-precise but musically blind. A beat tracker can tell you where every kick lands, but not that the chorus *feels* like it arrives one beat earlier than the energy curve suggests, or that a snare stab at 15.94 s is dying for a cut. The manual listen supplies musical intent; the beat grid supplies frame timing. The hybrid is more accurate than either alone.

### 8.1 The confidence gate

The DSP stage emits a `music_confidence` score (0–1) combining:

- beat-grid confidence (madmom / librosa)
- harmonic content (chroma entropy, tonalness)
- spectral flatness (low = tonal, high = noise)
- presence of structured sections (energy periodicity)
- a voice/speech detector (so a podcast is not mistaken for music)

The agent opens the manual-listen gate only when **all** of these hold:

- `music_confidence ≥ 0.80`
- `bpm_confidence ≥ 0.70`
- duration ≥ 8 s
- the file decodes cleanly (no corrupt frames)

If any fail, the agent stays on the DSP-only path and records `manual_listen: skipped (low confidence)` with the failing signal in the manifest. It does **not** guess at music it isn't sure it can hear.

### 8.2 What the manual listen produces

The agent listens in overlapping windows (default 8–16 s) and records, per window:

- **felt intensity** (1–10) — perceived energy, not just RMS
- **textures** — dominant instruments and sonic qualities (e.g. `"pad"`, `"distorted bass"`, `"saw lead"`)
- **vocals** — `none` / `sparse` / `lead` / `chorus`
- **valence & arousal** — emotional color
- **boundary hint** — whether this window *feels* like a section start, drop, build, or breakdown
- **accents** — audible stabs, fills, and hits that onset detection missed

These roll up into a **Listening Report** (`analysis/listen.json`):

```json
{
  "music_confidence": 0.91,
  "manual_listen": true,
  "model_version": "listen-v2.1",
  "windows": [
    {"start_s": 0.0, "end_s": 8.0, "felt_intensity": 3,
     "textures": ["pad", "arp"], "vocals": "none",
     "valence": 0.4, "arousal": 0.35, "boundary_hint": "intro"},
    {"start_s": 13.8, "end_s": 21.8, "felt_intensity": 9,
     "textures": ["distorted bass", "saw lead", "kick"],
     "vocals": "sparse", "valence": 0.7, "arousal": 0.9,
     "boundary_hint": "chorus drop", "accents_s": [14.27, 15.0, 15.94]}
  ],
  "corrections": [
    {"type": "section", "from_s": 14.1, "to_s": 13.8,
     "reason": "perceived drop lands a beat earlier than DSP estimate"},
    {"type": "accent", "at_s": 15.94, "reason": "audible snare stab not in onset map"}
  ]
}
```

### 8.3 How it merges with the plan

The planner treats the Listening Report as a **higher-priority signal than raw DSP** for:

- section boundaries (drop, chorus, bridge, breakdown)
- accent points that deserve a cut or an effect
- perceived energy curve (overrides `intensity_curve` where they disagree)

DSP remains the tie-breaker for **exact frame timing**: the manual listen moves the *intent* (where the drop begins, which beat feels like the hit); the beat grid snaps that intent to the *frame*. Every correction the listen applies is tagged in the EDL with `"source": "manual_listen"` so the origin of every timing decision is auditable.

### 8.4 Determinism and auditability

Manual listening is a judgment, so it is made auditable:

- the Listening Report is written into the export bundle
- every applied correction is recorded in the EDL with its source and reason
- the agent can be forced back to DSP-only with `--no-listen` on the CLI, `manual_listen: false` in the pack frontmatter, or in the recipe
- if the same audio + same model version produces a report that differs from a cached one, the manifest flags `listen_drift: true` for human review

### 8.5 When the agent must NOT rely on listening

- `music_confidence < 0.80` (the gate in §8.1 is closed)
- the track exceeds `manual_listen.max_duration_s` (default 600 s) — the agent listens to sampled windows only and records `partial_coverage: true`
- the pack README sets `manual_listen: disabled`
- the recipe demands timing or loudness precision that overrides perception

### 8.6 Guardrail interaction

Manual listening only ever **refines** the plan — it never overrides a hard constraint. It cannot unlock a locked pack, add a forbidden effect, bypass the license check, or break a frontmatter rule. If a listening correction would violate a constraint, the constraint wins and the correction is logged as `rejected_by_policy`.

---

## 9. Beat-Sync Engine

**Detectors (in order of preference):**

1. `madmom` RNN downbeat tracker (best for 4/4 pop/EDM)
2. `librosa.beat.beat_track` + `librosa.onset.onset_strength`
3. `aubio` tempo + beat (fallback)

**Confidence handling:**

- If `bpm_confidence < 0.7`, the agent falls back to `sync.grid: bar` and flags the job `needs_review: true`.
- If declared `audio.bpm` and detected BPM disagree by > 3 %, the agent trusts the **detected** value and notes the discrepancy in the manifest.

**Micro-timing rules:**

- Cut points snap to the nearest grid frame; if two grid points are within 80 ms, the planner merges them and prefers the **downbeat**.
- `pulse_zoom` peaks on the beat frame and decays over `decay_frames` (default 4 @ 30 fps).
- `flash` uses a 2-frame white ramp starting 1 frame *before* the beat so the peak lands on it.

---

## 10. Effects Library

Effects are discovered, not required to live in a fixed folder. Any `*.effect.json` file anywhere in the repo is picked up. The classic `effects/*.json` convention is recognized but not mandatory.

Each effect is a JSON descriptor of an ffmpeg/MoviePy filter chain:

```json
// any-name.effect.json
{
  "name": "pulse_zoom",
  "params": {
    "intensity": {"min": 0, "max": 1, "default": 0.5},
    "decay_frames": {"min": 1, "max": 12, "default": 4},
    "on_beat": {"type": "bool", "default": true}
  },
  "filter": "scale=iw*({1}+0.08*{intensity}):ih*({1}+0.08*{intensity}),crop={w}:{h}"
}
```

Built-in effects:

| Effect | Trigger | Notes |
|--------|---------|-------|
| `pulse_zoom` | beat | Zoom punch, decays over N frames |
| `flash` | downbeat | 2-frame white ramp |
| `shake` | beat | Random ±N px per frame, deterministic seed |
| `rgb_split` | beat | Chromatic aberration |
| `glitch` | downbeat | Horizontal slice displacement |
| `whip_pan` | transition | Fast directional blur pan |
| `color_grade` | section | LUT + contrast |
| `particles` | chorus | Deterministic particle burst |
| `vignette` | any | Static |
| `text_overlay` | any | Requires `effects_allowed` + font asset |

**Determinism:** every effect that uses randomness takes a `seed` derived from `job_id + segment_index`. Same EDL → same pixels.

---

## 11. Recipes

Recipes are discovered the same way: any `*.recipe.yaml` anywhere in the repo. The `recipes/` folder is a convenience, not a requirement.

```yaml
# any-name.recipe.yaml
name: tiktok_vertical
resolution: 1080x1920
fps: 30
max_duration_s: 60
loudness_lufs: -14
default_transition: cut
cut_density: high          # cuts per bar
safe_area: true
caption_safe_zone: bottom_15pct
manual_listen: true        # can be disabled per recipe
```

The agent picks a recipe from `output.recipe` in the pack README, or the CLI flag `--recipe`.

---

## 12. CLI Reference

The agent invokes the pipeline like this:

```bash
# Full run for one discovered pack (pack referenced by pack_id)
python -m beatforge run --pack neon-drift --recipe tiktok_vertical

# Or by path, for packs whose ID you don't want to look up
python -m beatforge run --pack-path music/2025/releases/neon-drift

# Re-render from an existing EDL (deterministic)
python -m beatforge render --edl exports/2025-01-01_neon-drift_v3/edl.json

# Re-analyze only
python -m beatforge analyze --pack neon-drift --force

# Force DSP-only (skip the manual listen)
python -m beatforge run --pack neon-drift --no-listen

# Run the auditory pass alone and print the listening report
python -m beatforge listen --pack neon-drift

# Show what the agent discovered (no render)
python -m beatforge discover --verbose

# Scaffold a README for candidate folders (media without a README)
python -m beatforge scaffold --dry-run

# Rebuild manifest
python -m beatforge index

# Verify an export
python -m beatforge verify --dir exports/2025-01-01_neon-drift_v3
```

Common flags: `--dry-run` (plan only, no render), `--seed`, `--crf`, `--workers`, `--no-listen`, `--output-dir`, `--manifest-path`, `--verbose`.

---

## 13. Worked Example

**Request:** *"Make a 30-second vertical cut of Neon Drift for TikTok."*

1. **Ingest (discovery)** → agent walks the tree; finds `music/2025/releases/neon-drift/README.md` with `pack_id: neon-drift`; finds `lofi-rain/README.md`; finds `effects/pulse_zoom.effect.json`; finds `recipes/tiktok_vertical.recipe.yaml`; no `exports/` exists, so `./exports/` is created. Validates frontmatter; hashes 9 assets; pack unlocked, CC-BY-4.0.
2. **Analyze (DSP)** → BPM 127.98 (declared 128 ✓); chorus at 13.8 s; 14 clips analyzed; `clip_07` marked slow-mo.
3. **Analyze (manual listen)** → `music_confidence = 0.91` → gate opens; agent listens in 8–16 s windows; hears a chorus drop at 13.8 s (one beat earlier than DSP's 14.1 s estimate) and a snare stab at 15.94 s; writes `listen.json` with those corrections.
4. **Plan** → 64 segments on beat grid; chorus boundaries taken from the listening report, frame timing snapped by the beat grid; `pulse_zoom 1.0` + `rgb_split` on the drop; `clip_07` excluded from the bridge; `cover.jpg` faded in over the last bar. EDL tags each boundary decision with its source (`manual_listen` or `dsp`).
5. **Render** → ffmpeg, 30 s, 1080×1920, −14 LUFS, H.264.
6. **Verify** → 63/64 cuts within 1 frame (98.4 %) ✓; A/V drift 12 ms ✓; loudness −14.2 LUFS ✓; attribution present ✓; listening-report boundaries match the final EDL ✓; all writes inside `exports/` ✓.
7. **Export** → `exports/2025-01-01_neon-drift_v3/` with `final.mp4`, `edl.json`, `manifest.json`, `contact_sheet.jpg`, `beat_overlay.mp4`, `listening_report.json`.

Agent reports: *"Delivered 30.0 s vertical cut. Pack found at `music/2025/releases/neon-drift`. All checks passed. Manual listen ran (confidence 0.91) and corrected the chorus drop by one beat. Attribution embedded. One cut at 22.4 s landed 1 frame late — within tolerance."*

---

## 14. Guardrails & Failure Modes

| Situation | Agent behavior |
|-----------|----------------|
| No `README.md` found with any media | Report what was scanned; suggest `--scaffold`; do not guess |
| Media exists but no `README.md` in that folder | Log `UNANCHORED_MEDIA`; skip as a pack |
| Missing pack `README.md` fields | Lock that pack, continue with others, log `PACK_LOCKED` |
| License missing or `unknown` | Refuse public export; allow `--preview-only` with watermark |
| Frontmatter path can't be resolved | Lock pack, name the missing asset, log which resolution rules were tried |
| Detected BPM ≠ declared by > 3 % | Trust detected, note in manifest |
| `bpm_confidence < 0.7` | Fall back to bar grid, flag `needs_review` |
| `music_confidence < 0.80` | Skip manual listen, stay on DSP path, record why |
| Manual listen contradicts a frontmatter constraint | Constraint wins; log `rejected_by_policy` |
| Listen report drifts from cached version | Flag `listen_drift: true` for human review |
| Track exceeds `manual_listen.max_duration_s` | Listen to sampled windows only; record `partial_coverage` |
| Effect in `effects_forbidden` | Hard error, abort render |
| Clip shorter than `min_clip_len_s` | Loop with 2-frame crossfade (or freeze per README) |
| Render timeout | Kill job, keep partial artifacts in `exports/*/_failed/` |
| Verify failure | Do **not** deliver `final.mp4`; deliver `_failed/` bundle + report |
| Network needed | Only allowlisted package mirrors; never upload media |
| User requests editing a discovered pack root | Refuse writes; propose a PR branch instead |
| Two packs share a `pack_id` | Discovery error; both are reported, neither renders until resolved |

---

## 15. Output Contract

The output root is discovered (see §3.1 step 7). Whatever it resolves to, every export directory under it contains:

```
{output_root}/{date}_{pack_id}_{rev}/
├── final.mp4              # only present if Verify passed
├── edl.json               # reproducible edit plan (with source tags)
├── manifest.json          # job metadata, hashes, tool versions, logs
├── contact_sheet.jpg      # 12-frame overview
├── beat_overlay.mp4       # review copy with beat markers
├── listening_report.json  # present only if the manual listen ran
└── _failed/               # present only on failure, with error report
```

`manifest.json` includes: `job_id`, `repo_commit`, `pack_id`, `pack_root`, `license`, `attribution`, `tool_versions`, `listen_model_version`, `manual_listen` (ran / skipped + reason), `checks` (pass/fail table), `log_path`, `seed`, and `discovery` (the signals that located this pack).

---

## 16. Extending the System

- **New effect** → drop `*.effect.json` anywhere in the repo, add its name to a pack's `effects_allowed`.
- **New recipe** → drop `*.recipe.yaml` anywhere, reference from pack `output.recipe`.
- **New pack** → create any folder with a `README.md` (frontmatter with `pack_id`) and media.
- **New detector** → implement in `scripts/analyze_audio.py`, register in the detector chain (§9).
- **New listening heuristic** → extend `scripts/listen.py`; bump `model_version` so cached reports are invalidated.
- **New output format** → add encoder profile in `render.py`; update verify checks.
- **Override discovery** → add `.beatforge/packs` (one path per line) or `.beatforgeignore` (globs) at the repo root.

All extensions are **append-only** and must not break existing frontmatter schemas (the agent is backward-compatible with missing optional fields).

---

## 17. Quick Start

```bash
# 1. Clone the agent's workspace
git clone <repo-url> /workspace/repo && cd /workspace/repo

# 2. See what the agent discovers (no render)
python -m beatforge discover --verbose

# 3. Index the repo (builds manifest)
python -m beatforge index

# 4. List discovered packs
python -m beatforge list

# 5. Dry-run a plan (no render)
python -m beatforge run --pack neon-drift --dry-run

# 6. Render + verify + export
python -m beatforge run --pack neon-drift --recipe tiktok_vertical

# 7. Just hear the track (print the listening report)
python -m beatforge listen --pack neon-drift
```

---

*Beatforge is an agent, not a black box. It discovers the layout, reads every pack's README, logs every decision, reproduces every render — and when the music is clear enough to hear, it listens for itself.*
