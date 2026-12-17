# Blackmagic camera REST API

`openapi/` holds Blackmagic's OpenAPI files for the PYXIS 6K REST API (copied from `OpenAPI's/`).
`vrcs/camera/blackmagic_api.py` implements the subset VRCS uses:

| Use | Endpoint |
|---|---|
| health / model | `GET /system`, `GET /system/product` |
| record / stop | `POST /transports/0/record`, `POST /transports/0/stop` (falls back to deprecated `PUT /transports/0/record`) |
| timecode | `GET /transports/0/timecode`, `GET /transports/0/timecode/source` |
| lens | `GET /lens/focus` (normalised only), `/lens/zoom` (focal length mm), `/lens/iris` |
| exposure | `/video/iso`, `/video/shutter`, `/video/whiteBalance` |
| sync | `GET /camera/timingReferenceLock` |
| media | `GET /clips` (list only; there is no download endpoint) |

Endpoints that return 404/405/501 raise `NotSupported`; the UI shows "not supported by this
firmware" rather than an error.
