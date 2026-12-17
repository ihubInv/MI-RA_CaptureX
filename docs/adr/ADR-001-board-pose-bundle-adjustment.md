# ADR-001: Bundle adjustment over camera poses and board poses

Status: accepted

## Context
Spec section 8.5 asks for joint refinement of all 16 camera poses with sub-millimetre repeatability.
Two formulations are common: (a) optimise 3D points directly, (b) optimise one rigid pose per
board frame and project the known board corners.

## Decision
Use (b). Parameters: 6 per camera (`T_cam_ref`) + 6 per board frame (`T_ref_board`), optionally
intrinsics. Residuals: reprojection of every detected ChArUco corner, Huber loss (f_scale 1.5 px),
SciPy `least_squares` (trf) with an explicit COO Jacobian sparsity pattern.

## Consequences
- The board's metric geometry is a hard constraint, so scale comes from the printed square size
  and cannot drift; the scale check (two boards, known separation) stays an independent test.
- 16 cameras × 300 frames ≈ 1,900 parameters and 316k residuals: 30 s on the lab workstation.
- Selective recalibration (spec 9.4) fixes the stable cameras' poses and frees only moved ones.
- A board print error (square size) becomes a global scale error; boards are measured at print time.
