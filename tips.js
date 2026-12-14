// Info tips of MPC60 Studio: what every button, menu and setting does, shown in one
// styled box under the pointer (name in bold, then the explanation). The texts are the
// elements' title="Name&#10;explanation" (in the pages), plus the list below.
(function () {
  "use strict";
  const page = location.pathname.replace(/^.*\//, "") || "index.html";

  // ------------------------------------------------------------ the texts
  const T = {};
  T["index.html"] = {
    "#imgpath": "Disk image\nThe MPC60 disk the Studio works on: the HD0.ISO of your ZuluSCSI SD card (card reader or USB), or a floppy .img. Type or paste a path, then Open.",
    "#bBrowse": "Browse\nPick the disk image in a file window: HD0.ISO on the SD card, or a copy on this computer.",
    "#bOpen": "Open\nOpens the disk image written in the box. Its partitions appear on the right.",
    "#bGrid": "Sequencer\nOpens the sequencer window: edit a sequence (.SEQ, or one of a .ALL) on a grid, with velocity, tune, decay, shift and swing per note. Double-clicking a .SEQ on the disk opens it too.",
    "#bDiskWin": "Disk window\nOpens the disk in a second window, to see two partitions at once: drag sounds from it onto the pads or into the other partition.",
    "#cRaw": "Unfiltered conversion\nWAVs are converted to 40 kHz with no anti-aliasing filter: everything above 20 kHz folds back (aliasing), as on old samplers. Mostly heard with 88.2 / 96 kHz files. Sounds already converted don't change.",
    "#pgmName": "Program name\nThe name of the program, as the MPC60 will show it (16 characters).",
    "#gauge": "Sample memory\nHow much of the MPC60's sample memory this program's sounds take. Keep it under 100 % or the program won't load whole.",
    "#bNew": "New\nStarts an empty program. The one in progress is lost unless exported (Undo brings it back).",
    "#bExport": "Export to partition\nWrites the program (.PGM) and all its sounds (.SND) to the partition chosen beside. Then load it on the MPC60: DISK, load program.",
    "#expPart": "Export partition\nThe partition the program and its sounds are written to.",
    "#bUndo": "Undo\nUndoes the last action, on the pads or on the disk (Ctrl+Z).",
    "#bRedo": "Redo\nRedoes what was just undone (Ctrl+Y).",
    "#banks": "Bank\nThe four banks of 16 pads, A to D, as on the MPC60.",
    "#bPlay": "Play\nPlays the selected pad as the MPC60 will, with its settings (also: click the pad, or its key on the keyboard).",
    "#bCopy": "Copy\nCopies the pad: its sound and all its settings (Ctrl+C).",
    "#bPaste": "Paste\nPuts the copied pad here: sound and settings (Ctrl+V).",
    "#bPasteSet": "Paste settings\nApplies the copied pad's settings to this pad and keeps this pad's sound (Ctrl+Shift+V).",
    "#bClear": "Clear\nEmpties the pad (Del). The sound stays on the disk.",
    "[data-f=attack]": "Attack\nFade-in at the start of the sound. 0 = the sound starts at once.",
    "[data-f=decay]": "Decay\nLength of the fade-out. With Dcy md END it ends the sound; with START it begins right at the start.",
    "[data-f=dcymd]": "Decay mode\nEND: the sound plays whole and fades at its end. START: the fade begins as soon as the sound starts (shorter, tighter hits).",
    "[data-f=level]": "Level\nThe pad's volume in the program, 0-100.",
    "[data-f=vel_attack]": "Velocity → Attack\nHow much a softer hit lengthens the attack.",
    "[data-f=vel_softst]": "Velocity → Soft start\nHow much a softer hit starts the sound later (skips its attack).",
    "[data-f=vel_volume]": "Velocity → Volume\nHow much the hit's strength changes the volume. 0 = always full level.",
    "[data-f=pan]": "Pan\nPosition in the stereo mix: 0 = left, 50 = center, 100 = right.",
    "[data-f=tune]": "Tune\nPitch of the pad in tenths of a semitone, −480 to +120 (−120 = one octave down). The sound gets longer when tuned down, as on the MPC.",
    "[data-f=poly]": "Poly\nPOLY: hits overlap. MONO: a new hit cuts the one before. NOTE OFF: the sound stops when the pad is released.",
    "[data-f=cut1]": "Mute group\nA pad cuts the sound of the other pads of its mute group (open / closed hi-hat).",
    "[data-f=cut2]": "Control group\nA second cut group, as on the MPC60XL.",
    "[data-f=bend]": "Bend\nThe sound starts this many semitones off and glides back to its pitch on every hit (RX5 style): −24 to +24, 0 = none.",
    "[data-f=bend_rate]": "Bend rate\nTime the pitch takes to glide back, 10 ms to 2.5 s. 0 = no bend.",
    "[data-f=vmode]": "Sound mode\nNORMAL: one sound. SIMULT: the pad also plays up to two other sounds, each with its delay. VEL SW: the hit's strength picks the sound. DCY SW: the Decay slider picks it.",
    "[data-f=vsw1]": "If over\nAbove this velocity (or slider value), the pad plays the sound beside instead.",
    "[data-f=vsw2]": "If over\nAbove this second threshold, the pad plays the second sound beside.",
    "[data-f=vnote1]": "Also play / use\nThe other pad's sound that this pad plays (SIMULT) or switches to (VEL SW / DCY SW).",
    "[data-f=vnote2]": "Also play / use\nA second sound, as the line above.",
    "[data-f=offset1]": "Offset\nThis sound starts later than the pad, 0-250 ms: e.g. a clap just behind the snare.",
    "[data-f=offset2]": "Offset\nThis sound starts later than the pad, 0-250 ms.",
    "#bFx": "Separate window\nOpens the effects in their own window, which follows the pad you select here.",
    ".tab:not([data-tab]), .tab[data-tab=disk]": "Disk\nThe partitions of the MPC60 disk image: listen, rename, delete, copy, and drag sounds onto the pads.",
    ".tab[data-tab=pc], #pc .tab.on": "User Library\nYour own sample folders on this computer: listen to WAV / AIFF files and put them on the pads. Nothing is written until you export.",
    "#part": "Partition\nThe partition shown, A to Z, with its number of files out of 224.",
    "#filter": "Filter\nShows only the files whose name contains what you type.",
    "#bDel": "Delete\nDeletes the selected files from the partition (Del). Undo brings them back.",
    "#bRen": "Rename\nRenames the selected file (16 characters, as the MPC60 shows them).",
    "#bOpenPgm": "Open program\nOpens the selected .PGM on the pads, with its sounds and settings.",
    "#bWav": "Export as WAV\nSaves the selected sound as a WAV file on this computer.",
    "#bExtract": "Copy to PC\nCopies the selected files as they are (.SND, .PGM, .SEQ…) into the \"extracted\" folder of the Studio.",
    "#bSend": "Send to card\nWrites the partitions changed in this image into the SD card's HD0.ISO. The card's partitions are backed up first.",
    "#bUndo2": "Undo\nUndoes the last action (Ctrl+Z).",
    "#drop": "Drop zone\nDrop WAV / AIFF files, folders, .SND or .PGM here: they are converted to the MPC60's format and written to this partition.",
    "#pcUp": "Parent folder\nGoes up one folder (Backspace or left arrow).",
    "#pcPath": "Folder\nThe folder shown. Paste a path and press Enter to go there.",
    "#pcFav": "Favorites and drives\nYour favorite folders, then the folders and disks of this computer.",
    "#pcStar": "Favorite\nAdds this folder to the favorites, or removes it.",
    "#pcFilter": "Filter\nShows only the files whose name contains what you type.",
    "#pcAuto": "Auto preview\nClicking a sound, or moving onto it with the arrows, plays it.",
    "#pcMpc": "MPC60 preview\nPlays the sounds as the MPC60 will (12 bits / 40 kHz) instead of the original file.",
    "#edTitle": "Sample editor\nThe selected pad's sound. Wheel = zoom · Shift+drag or right-click = pan · Drag = select · Click a cut = hear the slice · Drag a cut = move it · Double-click a cut = delete it.",
    "#eBig": "Enlarge\nMakes the waveform taller, or back to normal.",
    "#ePlaySel": "Play selection\nPlays what is selected in the waveform (Space).",
    "#ePlayAll": "Play all\nPlays the whole sound.",
    "#eStop": "Stop\nStops playing.",
    "#eZoomAll": "Show all\nShows the whole sound.",
    "#eZoomSel": "Zoom selection\nFills the view with the selection.",
    "#eSnap": "Zero crossing\nSelection edges and cuts land where the wave crosses zero, so slices never click.",
    "#eAuto": "Auto start / end\nWhen a sound opens, the selection goes from where the sound really starts to the end of its tail. Nothing is cut until you Trim.",
    "#eSens": "Transients\nSensitivity of the hit detection: to the right, more cuts.",
    "#eDetect": "Detect\nPlaces a cut on every hit found in the sound (transient chop, as on the MPC60XL).",
    "#eGrid": "Grid\nNumber of equal parts.",
    "#eGridB": "Cut\nCuts the sound (or the selection) into that many equal parts.",
    "#eAddMode": "Click = add a cut\nWhen ticked, each click on the waveform adds a cut there.",
    "#eLazy": "Lazy chop\nPlays the sound: each click on the waveform (or the L key) places a cut at that moment, as lazy chop on the MPC.",
    "#eLazyOff": "Lead\nEach lazy-chop cut lands this many ms before your click, to make up for reaction time.",
    "#eClearCuts": "Clear cuts\nRemoves all the cuts. The sound is not changed.",
    "#eToPads": "Slices → pads\nEach slice becomes a sound (NAME-01, NAME-02…) on the pads, starting from the pad chosen beside.",
    "#eFirst": "First pad\nThe pad that receives the first slice; the next slices go on the pads after it.",
    "#eSelToPad": "Trim\nKeeps only the selection (start and end cut off) as the pad's sound.",
  };
  T["grid.html"] = {
    "#part": "Partition\nThe partition the sequences are read from and saved to.",
    "#seq": "File\nThe sequence file opened: a .SEQ, or a .ALL (all sequences).",
    "#allSeq": "Sequence\nThe sequence shown, among those of the .ALL file.",
    "#trk": "Track\nThe track shown: one, or all tracks together.",
    "#pgm": "Sounds\nThe program whose sounds play the sequence here.",
    "#banks": "Bank\nThe pad bank shown in the rows, A to D.",
    "#res": "Resolution\nThe size of a step: 1/4 to 1/32, with triplets.",
    "#zoom": "Zoom\nHow many bars the screen shows.",
    "#barL": "Previous bar\nMoves the view one screen back.",
    "#barR": "Next bar\nMoves the view one screen forward.",
    "#play": "Play\nPlays the sequence with the program's sounds, looping (Space).",
    "#bpm": "Tempo\nPlayback tempo here, in BPM.",
    "#undo": "Undo\nUndoes the last change (Ctrl+Z).",
    "#redo": "Redo\nRedoes it (Ctrl+Y).",
    "#save": "Save\nWrites the sequence back to its file on the partition (Ctrl+S).",
    "#saveAs": "Save as\nWrites the sequence under a new name, as a .SEQ.",
    ".fld[data-f='0']": "Velocity\nShows and edits the velocity of the notes (key 1).",
    ".fld[data-f='1']": "Tune\nShows and edits the tune of each note (key 2).",
    ".fld[data-f='2']": "Decay\nShows and edits the decay of each note (key 3).",
    ".fld[data-f='3']": "Shift\nMoves notes earlier or later by ticks, ±96 (key 4).",
    ".fld[data-f='4']": "Swing\nDelays the off-beat steps of the notes (key 5).",
    "#minus": "Less\nLowers the chosen value for the selected notes (−).",
    "#plus": "More\nRaises the chosen value for the selected notes (+).",
    "#bDup": "Duplicate\nCopies the selection right after itself (Ctrl+D).",
    "#bCopy": "Copy\nCopies the selected notes (Ctrl+C).",
    "#bPaste": "Paste\nPastes the copied notes at the cursor (Ctrl+V).",
    "#bDel": "Erase\nErases the selected notes (Del).",
    "#scope": "Zone\nWhat row and column selections cover: the bars on screen, or the whole sequence.",
  };
  function applyTexts() {
    const t = T[page] || {};
    for (const sel in t) for (const el of document.querySelectorAll(sel)) {
      const host = el.matches("[data-f]") && el.closest("label") ? el.closest("label")
        : el.matches("input[type=checkbox]") && el.closest("label") ? el.closest("label") : el;
      host.title = t[sel];
    }
  }

  // ------------------------------------------------------------ the box
  // In the effects panel (a frame of the main window), the box is drawn by the main
  // window, so it is never cut by the frame.
  let host = window, frame = null;
  try { if (window.top !== window && window.top.document) { host = window.top; frame = window.frameElement; } } catch (e) {}
  function box() {
    const d = host.document;
    let b = d.getElementById("mpcTip");
    if (!b) {
      b = d.createElement("div"); b.id = "mpcTip";
      b.style.cssText = "position:fixed;z-index:99999;max-width:320px;padding:8px 11px;border-radius:5px;background:#26262a;color:#e9e9e9;" +
        "font:12.5px/1.45 'Segoe UI',-apple-system,Helvetica,Arial,sans-serif;box-shadow:0 6px 20px rgba(0,0,0,.35);pointer-events:none;" +
        "opacity:0;transition:opacity .12s;white-space:normal;text-transform:none;letter-spacing:0;font-weight:400;text-align:left";
      d.body.appendChild(b);
    }
    return b;
  }
  let timer = 0, cur = null;
  function hide() { clearTimeout(timer); cur = null; const b = host.document.getElementById("mpcTip"); if (b) b.style.opacity = "0"; }
  function show(el) {
    const text = el.dataset.tip; if (!text) return;
    const b = box(), [name, ...rest] = text.split("\n");
    b.textContent = "";
    const h = host.document.createElement("b"); h.textContent = name; h.style.cssText = "display:block;color:#fff;font-weight:600";
    b.appendChild(h);
    if (rest.length) { const p = host.document.createElement("span"); p.textContent = rest.join(" "); p.style.color = "#c9c9cc"; b.appendChild(p); }
    else h.style.fontWeight = "400";
    let r = el.getBoundingClientRect(), ox = 0, oy = 0;
    if (frame) { const f = frame.getBoundingClientRect(); ox = f.left; oy = f.top; }
    const W = host.innerWidth, H = host.innerHeight;
    b.style.left = "0px"; b.style.top = "0px"; b.style.opacity = "0";
    const bw = b.offsetWidth, bh = b.offsetHeight;
    let x = Math.max(6, Math.min(W - bw - 6, r.left + ox)), y = r.bottom + oy + 8;
    if (y + bh > H - 6) y = Math.max(6, r.top + oy - bh - 8);
    b.style.left = x + "px"; b.style.top = y + "px"; b.style.opacity = "1";
  }
  function target(ev) {
    let el = ev.target.nodeType === 1 ? ev.target : ev.target.parentElement;
    for (; el && el !== document.body; el = el.parentElement) {
      if (el.title) { el.dataset.tip = el.title; el.removeAttribute("title"); }   // no native tip on top of ours
      if (el.dataset && el.dataset.tip) return el;
    }
    return null;
  }
  document.addEventListener("mouseover", ev => {
    const el = target(ev);
    if (el === cur) return;
    hide(); cur = el;
    if (el) timer = setTimeout(() => { if (cur === el) show(el); }, 450);
  });
  document.addEventListener("mouseout", ev => { if (!ev.relatedTarget) hide(); });
  for (const e of ["mousedown", "keydown", "wheel", "blur"]) window.addEventListener(e, hide, true);

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", applyTexts); else applyTexts();
  window.__tips = { apply: applyTexts, missing: () => [...document.querySelectorAll("button,select,input")]
    .filter(e => e.offsetParent && !e.closest("[title],[data-tip]")).map(e => e.id || e.outerHTML.slice(0, 80)) };
})();
