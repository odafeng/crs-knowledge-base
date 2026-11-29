# REVIEW — GutHub (`guthub.tw`) 60-Second Broadcast TV Commercial

## Creative Calls
- **Format**: 60.0 s, 1920×1080, 30 fps (1800 frames) hybrid live-action × real UI broadcast TV commercial starring Dr. Shih-Feng Huang (locked to 3 uncropped studio portraits via `gemini-omni-1.2-flash` R2V).
- **Real UI integrity**: All readable product interfaces (`NICHE-2` + Provenance Gate SVG verification, `AskSite` PARADIGM DOI, Taiwan TFDA/NHI `9.134`/`9.53`/`9.69`, BRAF V600E Tumor Board A4 print lift, dark-mode surgeon forum + offline PWA + LINE OA `@742rxviu`, deep indigo brand end card) are rendered deterministically in HyperFrames HTML+GSAP — zero AI-hallucinated UI text.
- **3-layer broadcast audio**:
  - Narration: MiniMax `speech-2.8-hd` existing clone (`moss_audio_ae939d41-6788-11f1-a909-feb3e5c18eb0`, 477 usage chars ≈ US$0.05), silence-trimmed and normalized to `-16 LUFS`, paced with J/L-cuts bridging live-action ↔ UI seams.
  - Score: Original `lyria-3.5` instrumental TVC score (`tvc-bgm.wav`, 61.9s) with `data-automation` ducking (`0.14–0.16` under narration, blooming to `0.42` on MDT Tumor Board payoff and `0.38 → 0.05` on the final brand lockup).
  - Ambient Foley: Native subtle hospital ambience from the 5 live-action clips kept at `0.26–0.32`.

## Measured vs. Visual Checks
- **Visual QC**:
  - Inspected 20-frame contact sheet (`out/qc/all-live-qc.jpg`) across all 5 live-action shots: strong facial likeness across all 5 shots, consistent white coat over deep navy scrubs, natural connected shoulders/arms on OTS shot, closed mouths during voiceover (zero stray lip movement), zero garbled screen text.
  - Inspected 12 composite TVC beat frames (`contact-sheet-1.jpg`, `contact-sheet-2.jpg`) covering every live-action + lower-third overlay, every UI intercut, and the final indigo end card.
- **Measured**: `hyperframes check` passed with 0 errors across lint, runtime, layout, motion, contrast, and audio; final rendered MP4 audio loudness verified via `hyperframes audio` / `ffmpeg` (measured, not listened to by ear — please review final audio balance on headphones/speakers).

## Weakest Shot & Future Polish
- **Weakest beat**: The `tvc-live-02` OTS laptop shot shows an intentionally out-of-focus dark webpage rather than a composited real screen replacement; if desired later, a motion-tracked corner-pin of GutHub's homepage can be composited onto the laptop bezel.
- **Warnings kept on purpose**: `font_face_local_only` (local macOS `PingFang TC`).
