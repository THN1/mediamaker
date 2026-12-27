# Changes

## 1.2 (2026-12-27)

What is new since 1.1:

**Buttons, menus and keys**
- The buttons between the list and the preview are in two columns on one grid. Left: Remove, Up, Down, Duplicate | Crop, DeLogo, reference logo L, Media info M | Clear the list.
  Right: Seek end of commercial, Seek next commercial, Dedup scene, Analyze cut point | Auto crop (beside Crop), RemoveLogo (beside DeLogo; Shift + click on DeLogo still
  does it). Six new symbols; every tooltip names the key of the function.
- The menus are now *File*, *Segment* (what works on the selected segment, the same as the buttons, and *Media info*), *Tools* (the search and analysis functions), *Config* and
  *Help*. *Edit* is gone; *Create debug package* is the last entry of *Help* (Ctrl+Shift+F1 as before).
- **The keys are new** (the table is in the README): Esc cancels the running job or save (only while one runs), Ctrl+W closes the list, Del / Alt+Up / Alt+Down / Ctrl+D remove, move
  and duplicate a segment, F5 to F8 are the search and analysis functions, Ctrl+Shift+A is Auto crop, Ctrl+L / Ctrl+Shift+L / Ctrl+Alt+L are DeLogo, RemoveLogo and the reference
  logo. The keys of 1.1 (for example Ctrl+V for Dedup scene, Ctrl+C for cancel) no longer work.

**Settings**
- The settings are a JSON file now: `mediamaker.json` (options, profiles, tool paths, last file, copy mode, recent folders, counted files) and `segments.json` (the segment list)
  replace `MediaMaker.ini` and `MediaMaker.json`. At the first start of 1.2 the old files are taken over (the INI file is converted and removed). A damaged file is renamed to
  `mediamaker.json.bad`. The environment variable `MEDIAMAKER_INI` is now `MEDIAMAKER_SETTINGS`. Sessions of 1.1 and older can still be restored.
- Options => Technical: the button **Clear cache (NN)** beside `known_files` forgets the NN files whose frames have been counted (at once, independent of OK or Cancel).

**Preview and searches**
- The preview shows every film in its display format (2.35:1 with black bands above and below, 4:3 with bands at the sides) instead of stretching it to 16:9. Crop bands and the
  DeLogo rectangle follow the picture; stored rectangles keep their meaning.
- During a search for the end or the start of a commercial the slider under the preview runs with the pictures of the search (and returns if the search is cancelled).

**Network drives**
- Closing the program no longer freezes when VLC hangs in a file on a drive that has stopped answering (SMB via kio-fuse): VLC gets 3 seconds, then the program ends.
- The Open dialog starts in the folder of the last file only if that folder answers within 2 seconds, otherwise in the home folder. With `MEDIAMAKER_DEBUG=1` the program writes a
  log and, when the window does not react for 15 seconds, the stacks of all threads (`mediamaker_stacks.log`).

## 1.1 (2026-11-30)

What is new since 1.0:

**Menus**
- The menus are arranged anew. *File*: files, the list, saving, sessions (and *Chapters...*, which belongs to the whole list). *Edit*: only what works on the selected
  segment: *Reuse source A/V*, *Auto crop*, *Media info*, *Analyze cut point*, *Dedup scene*, the two seek entries. New menu *Config*: *Profile...*, *Load profile*,
  *Save profile*, *Copy mode*, *Estimate bitrate(s)*, *Options...*. All shortcuts are unchanged.
- The menu *Deploy* is gone from the public version.

**Size of the windows**
- All dialogs and message boxes now have the font and the size of the main window (the option for an enlarged window, 125 %), not only the profile, options and
  information dialogs: questions and messages, input boxes, target file, bit rates, sessions, tracks, Readme, About, the viewer of the cut point (font only), and the
  crop, chapters, media info and logo mask windows.

**Audio and subtitle tracks (option `multitrack`)**
- The option has a third value. `on`: the dialog for the tracks opens whenever you save. `off`: never (a DVD is then saved with its first sound track and no
  subtitles). `dvd` (the new default): only when the files are the video files of a DVD. The dialog always has the buttons OK, Defaults and Cancel.
  Attention: an INI file with `multitrack=off` now switches the dialog off for DVDs as well; write `dvd` there to get the old behaviour back.
- Saving with subtitles from a very large recording on a slow network drive: ffmpeg has to read the whole recording once before the picture starts. The program now
  measures the reading speed, tells you beforehand how long this will take (when it is a minute or more) and asks whether to go on; the bar then says
  "Reading subtitles (about 7 minutes)..." instead of "Preparing job...".

**Fixes**
- *Cancel* during saving always works: ffmpeg is stopped even when it hangs reading a file on a network drive (before, only `kill -9` helped).
- Crashes on some Linux systems (openSUSE: "deallocating None", "free(): invalid pointer", abort while scrubbing the slider): the pictures and the events of VLC no
  longer reach Qt from a foreign thread, and the AppImage uses PySide6 below 6.9 (6.12 has a leak that brought the program down after a few minutes).
- *Close all* left the last picture in the preview; the preview is empty now.
- Cropping a 4:3 DVD (black bands left and right in the 16:9 preview): the red crop bands and the logo rectangle are now measured against the picture and stay inside it (before, 14 pixels of the file looked like 90 on the screen). Logo rectangles stored with 4:3 DVDs before may have to be placed again.
- Saving: after the dialog for the tracks the window showed nothing for a long time (a DVD with subtitles on a network drive: 40 s); the bar now says "Preparing job...  reading the files" at once, the window does not freeze, and Cancel works in this phase too.
- Saving: the file name is asked first; the tracks are then read in the background (with a message and Cancel), and the warning about the long reading time for subtitles is now shown inside the track dialog instead of in a separate question.
- The preview that stopped following the slider after hectic scrubbing on a network drive is reloaded by the program.
- ffmpeg without its own H.264 / H.265 decoder (openSUSE): the program says so when you open a file, with the way out (Packman, RPM Fusion).
- The Readme dialog showed this file broken after some entry; fixed.

**For bug reports**
- Ctrl+Shift+F1 makes a debug package. With the environment variable `MEDIAMAKER_DEBUG=1` the program writes a log (`mediamaker_debug.log`, in the configuration
  folder) that includes what ffmpeg says and does while saving.

**Only one MediaMaker at a time**
- A second MediaMaker with the same configuration folder is refused with a message, as the segment list, the chapters and the settings exist only once. The lock is released by the system when the program ends, also after a crash.

**Playing the result**
- In the AppImage on MX Linux, playing the saved video from the program ("Cannot mix incompatible Qt library") failed; the player of the system no longer gets variables that point into the AppImage.

**Help menu**
- *Help => Website* opens https://github.com/THN1/mediamaker.
- *Help => Update...* is switched on when the website has a newer AppImage (a candidate also looks for candidates) and opens the page of that release. The check is one request to github.com at the start, in the background; `update_check=off` in the INI file switches it off.
- The About window shows the number of the last commit and its date in the AppImage as well (it said "unknown" there).

**Progress bar while saving and for the cut point preview**
- The long waiting phases no longer look like a freeze. Reading the audio and subtitle tracks, preparing the job, reading the subtitles and writing the file each get an estimate of their duration (from the size of the files and the measured reading speed). The progress bar is divided among them and shows percent and remaining time in every phase, and it no longer drops to 0 between them. If a phase takes longer than estimated, the bar creeps on and the remaining time is left out until the phase is over. The estimate for writing improves with every save of the same session.
- The warning in the track dialog (subtitles need the whole recording to be read) now says that the bar shows how far the reading has got.
- Analyze cut point: "Creating preview" is estimated in the same way (first until the cut points are reached, then the clip) and shows percent and remaining time. In DVD mode this takes long because ffmpeg has to read and decode the film from its beginning up to the cut.

**Four DVD profiles**
- A new INI file now gets `DVD_PAL_AC3`, `DVD_PAL_PCM`, `DVD_NTSC_AC3` and `DVD_NTSC_PCM` instead of two DVD profiles. The profile chooses the sound track in every title set: some discs have the music on a PCM track and a commentary on the AC3 track. `acodec_in=pcm` also finds `pcm_dvd`. Existing INI files are not changed.

**Sound track of a VOB file with several tracks**
- The track is now chosen by its stream id (the first one with the codec of the profile is the one with the lowest id), not by its position. Before, the film could have a stuttering sound out of step with the picture from a part on (VTS_08_1 of a disc), because the position was not the same when the file was loaded and when ffmpeg saved it.

**Several title sets in one job**
- Saving VOB files of different title sets of one disc (e.g. VTS_06, 05, 07, 08, 10, 09) stopped after two parts, and later the film came out too short (52:22 instead of 56:50) with wrong chapter marks after the fourth part. The parts are now cut by counting, as for a DVD of one title set. The Media info of a VOB file whose sound starts late in the file or whose time stamps jump (sampling rate, video and sound rate) shows the right values after loading the file again.

**Saving a DVD with the option multitrack=off**
- Nothing is read before saving any more (that took about 10 seconds per part on a network drive). The sound track is the first one with the codec `acodec_in` of the profile; if the DVD file has none, the usual message appears when the file is loaded. No subtitles, as before.

## 1.0 (2026-11-18)

The first public version. Cuts, unifies and joins videos and TV recordings (segment list, frame-exact timeline, profiles, MP4 / MKV / AVI / TS, chapters, several audio
tracks and subtitles), finds the end of commercial breaks, removes black borders and the station logo, saves in batch jobs and sessions, DVD mode for the video files of a
DVD, preview with VLC, work done by ffmpeg. The history of the versions 0.1 to 1.0 (development) is in the git history of the project.
