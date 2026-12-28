# Sécurité : mesures en place et limites

## Mesures

- Jetons distincts : noeud, administrateur, lecture, interne ; comparaison en temps constant.
- Envois refusés avant lecture du corps sans jeton valide ou au-delà de la taille maximale.
- Validation Pydantic stricte (`extra="forbid"`, énumérations pour le mode et la résolution).
- Conteneurs applicatifs : UID non root, `read_only`, `cap_drop: ALL`, `no-new-privileges`.
- FFmpeg : protocole `file` uniquement, formats en liste blanche, délai maximal, taille d'entrée bornée.
- Services d'administration et de supervision liés à `127.0.0.1` (Cloud) ou à l'IP Edge.
- Scripts `tc` : arguments validés avant exécution en root.
- Secrets hors Git : `.env`, `.vault_pass`, Ansible Vault.

## Limites connues (non corrigées)

| Limite | Risque | Piste |
|---|---|---|
| HTTP en clair dans le laboratoire local | Jetons et vidéos lisibles sur le réseau | Utiliser le déploiement TLS de `deploy/cloud.yml` |
| Pas de limitation de débit | Essais répétés de jetons, saturation | `limit_req` dans nginx, après mesure du trafic réel |
| cAdvisor, exportateur RAPL et ebpf_exporter privilégiés | Compromission de l'hôte si le conteneur est pris | Retirer hors démonstration, ou capacités ciblées |
| Images `latest` non épinglées, non signées | Contenu variable d'un jour à l'autre | Épingler par empreinte (`docker image inspect`) et signer (cosign) |
| Vulnérabilités des images de base | Voir `docs/security_scan*.txt` (antérieurs aux corrections) | Reconstruire puis rescanner avec Trivy |
| Jeton noeud unique dans Compose | Pas d'identité par noeud | Brancher `NODE_TOKENS_JSON` |
| Ports Edge sans authentification (métriques) | Lecture des métriques sur le LAN | Filtrage nftables limité à l'IP Cloud |
| `/metrics` RAPL | Canal auxiliaire énergétique | Port conservé sur `127.0.0.1` |

## Signaler un problème

Ouvrir un ticket privé auprès de l'auteur du dépôt. Ne pas publier de jeton ni de journal contenant un secret.
