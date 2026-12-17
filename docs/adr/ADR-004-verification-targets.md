# ADR-004: Verification uses several boards per camera and a joint pose

Status: accepted

A camera that sees one A1 board head-on at 2–3 m measures its own position along the optical
axis with 3–4 mm noise: above the 3 mm "Moved" threshold. With an 8-face target tower (each face
a board with a distinct `marker_id_offset`) every camera sees 2–3 boards at different angles,
and a joint PnP over all their world points gives ≤ 0.7 mm / 0.012° (synthetic, 0.3 px noise).

Target misplacement is tested per target by rigid consensus: each camera's apparent target
motion is a hypothesis, plus "target did not move"; ties prefer "did not move". If a majority of
cameras agree the target moved, that target is excluded and the operator is told to re-place it.

A camera seeing only one target is still verified but its result carries a warning.
