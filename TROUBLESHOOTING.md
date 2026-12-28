# Résolution des problèmes

| Symptôme | Cause probable | Action |
|---|---|---|
| Une vidéo redéposée n'apparaît pas | Même contenu = même identifiant (déduplication) | `ffmpeg -i demo/sample.mp4 -c copy -metadata comment=$(date +%s) /tmp/v.mp4` |
| `Permission denied` sur `/data/processed` | Image ancienne non reconstruite | `docker compose build`, puis supprimer le volume `edge_work` et redémarrer |
| Segments en file, `HTTP 401` dans les journaux | Jeton Edge différent du jeton Cloud | Corriger le vault, redéployer : la file repart seule |
| Segment `PROCESSING` | Média attendu ou analyse Cloud en cours | Journaux `vidp-cloud-dispatcher` ; dossier `failed/` du volume `cloud_tasks` |
| `vidp_edge_wan_up` reste à 1 pendant une coupure | Détection passive : rien à envoyer | Déposer une vidéo |
| Latence plus longue que la durée de l'essai | Saut d'horloge ou mise en veille | `chronyc tracking` sur les deux machines, écarter l'essai |
| RAPL absent | VM sans accès au compteur | Lancer l'exportateur sur l'hôte physique Intel |
| Coupure WAN restée active | Script interrompu | `sudo /usr/local/sbin/tc_cut_2min.sh --restore <IP_CLOUD> 8082` |
