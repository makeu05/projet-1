# API Cloud (FastAPI)

Via nginx : `http://<cloud>:8082/api/...`. En direct (hôte Cloud uniquement) : `127.0.0.1:8000`.

| Méthode et route | Authentification | Corps | Réponses principales |
|---|---|---|---|
| `GET /health` (8000) | aucune | | 200 |
| `GET /metrics` (8000) | aucune (port local) | | 200 |
| `POST /api/segments` | `X-Node-Token` | multipart : `metadata` (JSON), `video`, `thumbnail`, `audio`, `subtitles` | 200, 400, 401, 409, 413, 422 |
| `POST /api/segments/{id}/media` | `X-Node-Token` | `video`, `content_hash` | 200, 401, 404, 409, 413 |
| `POST /api/segments/{id}/shed` | `X-Node-Token` | `content_hash` | 200, 401, 404, 409 |
| `POST /api/segments/batch` | `X-Node-Token` | JSON `{"items": [...]}` (1 à 25, télémétrie seule) | 200 (`conflict_ids`), 401, 403, 409, 422 |
| `POST /internal/cloud_result` (8000) | `X-Internal-Token` | JSON résultat IA | 200, 401, 404 |
| `GET /api/segments` | `X-Read-Token`, `X-Admin-Token` ou Basic (mot de passe = jeton de lecture) | | 200, 401 |
| `GET /api/media/{clé}` | idem | | 200, 400, 401, 404 |
| `DELETE /api/segments` | `X-Admin-Token` | | 200, 403 |

Limites : vidéo 100 Mo (`MAX_UPLOAD_BYTES`), miniature 2 Mo, audio 16 Mo, sous-titres 1 Mo, requête 120 Mo.
La documentation interactive FastAPI reste sur `http://127.0.0.1:8000/docs`.
