"""Spatial synchronisation: one common 3D coordinate system for every camera.

Temporal synchronisation (which frame was taken when) lives in
``vrcs.camera.clock_sync``, ``vrcs.camera.sync_check`` and
``vrcs.acquisition.clip_sync``; this package does not touch it. Spatial
synchronisation answers *where* every camera is and keeps that answer
current when a camera is knocked:

* ``geometry``    pose summaries, all N(N-1)/2 camera-pair transforms, rig checks
* ``pose_graph``  SE(3) pose-graph optimisation of the camera graph
* ``update``      new draft profile for cameras a movement check found moved
* ``live_check``  grab frames of the fixed reference targets from the live streams
* ``service``     database glue (profiles, verifications) for the API and CLI
* ``jobs``        background jobs ``spatial_check`` and ``spatial_update``
* ``watch``       optional periodic spatial check

Conventions are the project's (``vrcs.calibration.transforms``):

* ``T_<to>_<from>`` is a 4x4 homogeneous matrix, ``X_to = T_to_from @ X_from``.
* Extrinsics are ``T_cam_world``; the camera centre is ``C = -R.T @ t``.
* Camera axes are OpenCV's: x right, y down, z forward (the viewing direction).
* World: metres, Z up, origin and axes fixed by the world_ref board on the
  floor (spec 8.6). Monitoring keeps it fixed with physical reference
  targets that never move, never with network reachability.
"""
