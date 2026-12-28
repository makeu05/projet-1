# Architecture de VidP-Edge (code livré)

## Vue d'ensemble

```mermaid
flowchart LR
  subgraph EDGE["Noeud Edge (VM, Docker Compose, Ansible)"]
    IN["data/inbox"] --> SPL["downscale-splitter<br/>FFmpeg : segments, WAV, 1 image/s"]
    SPL --> W["volume edge_work (disque)"]
    W --> LANG["lang-subtitle<br/>faster-whisper"]
    W --> ANI["animal-detect<br/>YOLOv8n ONNX"]
    LANG --> SND["buffer-sender<br/>SQLite + clips + outbox SHED"]
    ANI --> SND
  end
  SND -- "1. JSON + miniature (+WAV)<br/>2. MP4<br/>shed, lots de télémétrie" --> NGX
  subgraph CLOUD["Plan Cloud (PC local ou EC2)"]
    NGX["web-viewer (nginx)"] --> API["api-aggregator (FastAPI)"]
    API --> S3[(S3 / Floci)]
    API --> DDB[(DynamoDB / Floci)]
    API -- "volume cloud_tasks (disque)" --> DSP["cloud-ai-dispatcher"]
    DSP --> CW["cloud-lang / cloud-animal"]
    CW --> DSP -- "/internal/cloud_result" --> API
  end
  PROM[Prometheus] --> GRAF[Grafana]
  PROM -.-> SND
  PROM -.-> API
```

## Rôle des services

| Service | Rôle | Fichier |
|---|---|---|
| downscale-splitter | Surveille `inbox`, découpe en segments de 10 s, redimensionne (360p/480p), extrait audio et images, décide `OFFLOAD_AUDIO` | `edge/downscale-splitter/worker.py` |
| lang-subtitle | Détection de parole, langue, sous-titres VTT | `edge/lang-subtitle/worker.py` |
| animal-detect | Détection d'animaux, saut des images sans mouvement | `edge/animal-detect/worker.py` |
| buffer-sender | File persistante, priorité métadonnées puis vidéo, reprise, gouverneur de résolution, délestage | `edge/buffer-sender/sender.py` |
| api-aggregator | Authentification, validation, stockage, état des segments, métriques | `cloud/api-aggregator/app.py` |
| cloud-ai-dispatcher | Exécute les analyses déportées | `cloud/ai-worker/dispatcher.py` |
| web-viewer | Tableau de bord et mandataire `/api/` | `cloud/web-viewer/` |

## Modes

| Mode | Traitement |
|---|---|
| `cloud-only` | L'Edge découpe et envoie ; l'IA s'exécute dans le Cloud |
| `edge-first` | IA sur l'Edge en 360p (`TARGET_HEIGHT`) |
| `adaptive-hybrid` | IA sur l'Edge ; 480p ou 360p selon backlog et débit ; audio déporté si CPU >= 80 % et lien bon |

Déport audio : activé à partir de 9 Mbit/s, désactivé à 7 Mbit/s et en dessous, valeur précédente conservée entre les deux. Il exige CPU >= 80 %, backlog < 2, débit déjà mesuré et état WAN de moins de 30 s.
Résolution : passage en 360p après deux itérations dégradées (backlog >= 3, WAN coupé ou débit < 6 Mbit/s) ; retour en 480p si backlog nul, débit > 9 Mbit/s et 30 s depuis le dernier changement.

## Cycle de vie d'un segment

Côté Edge (SQLite) : `meta_status` = PENDING, SENT, REJECTED, CONFLICT, FAILED ; `media_status` = NONE, PENDING, SENT, SHED, REJECTED, CONFLICT, FAILED ; `shed_notify_status` = NONE, PENDING, SENT.

Côté Cloud : `PROCESSING` tant qu'un média est attendu ou qu'une analyse est en cours, puis `COMPLETED` (une seule transition, par écriture conditionnelle).

## Règles de non-perte

1. Le média Edge n'est supprimé qu'après réponse 2xx, ou par délestage quand le budget disque est dépassé.
2. Les erreurs passagères (réseau, 5xx, 401, 403, 408, 425, 429) sont réessayées sans limite, avec attente plafonnée.
3. L'identifiant `empreinte-mode-version-index` rend les rejeux sans effet.
4. La tâche Cloud n'est effacée qu'après remise du résultat ; une tâche perdue est recréée au rejeu Edge.
5. Un délestage est toujours notifié au Cloud, après acquittement des métadonnées.
