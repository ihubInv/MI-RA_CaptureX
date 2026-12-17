# SOP-01 Full rig calibration (about 45 minutes)

1. Dashboard → Cameras: all 16 Online, lens values as intended, timecode locked.
2. **Intrinsics** (only after a lens/focus change, or first time): per camera, move the A1 board
   through the whole frame, near and far, tilted ±30°. 40–80 frames. Session type *intrinsic*.
3. **Extrinsics**: session type *extrinsic*. Record all 16 cameras together (Sessions → Record all).
   Walk the board slowly around the volume at 1.0–1.6 m height, turning it so each neighbouring
   pair of cameras sees it together. 2–3 minutes.
4. **World reference**: session type *world_ref*. Lay the board flat at the volume centre, long
   side along the room's +X, 10 s.
5. Copy media from the cameras, then Sessions → Import (one `CAM_xx` folder per camera).
6. Extract frames (2 fps for extrinsics), Detect, review QC: reject blurred or clipped frames.
7. Calibration → Run extrinsic. If the result says *graph disconnected*, record extra frames
   where the named cameras see the board together (the message lists suggested positions).
8. Check the report: mean reprojection ≤ 0.5 px, scale check ≤ 1 mm, no camera above 1 px.
9. Approve (role: approver). The profile becomes the baseline; take a reference verification now.
