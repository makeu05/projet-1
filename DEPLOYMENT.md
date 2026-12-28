# Déploiement

Les prérequis détaillés (paquets, VM Edge, Terraform) sont dans `README.md`, sections 2 à 4.

## Laboratoire local

```bash
cp .env.example .env            # puis remplacer chaque valeur : openssl rand -hex 24
chmod 600 .env
openssl rand -hex 24 > .vault_pass && chmod 600 .vault_pass
cp deploy/group_vars/edge/vault.yml.example deploy/group_vars/edge/vault.yml
# mettre dans vault.yml la valeur de VIDP_NODE_TOKEN
ansible-vault encrypt --vault-password-file .vault_pass deploy/group_vars/edge/vault.yml

./scripts/set_ips.sh <IP_EDGE> <IP_CLOUD> <USER_EDGE>
docker compose -f docker-compose.local.yml up -d --build
ansible-playbook -i deploy/inventory.ini deploy/edge.yml --vault-password-file .vault_pass -K
docker compose -f docker-compose.local.yml restart prometheus
```

## Mise à jour depuis l'ancienne version

Les volumes ont changé. Vider les files avant (ou accepter de perdre les segments en attente) :

```bash
docker compose -f docker-compose.local.yml down
docker volume ls | grep -E "cloud_queue|edge_tmpfs"      # anciens volumes, supprimables ensuite
```

Les images doivent être reconstruites : sans cela, les nouveaux volumes appartiennent à root et les services ne peuvent pas écrire. `-e build_images=false` n'est à utiliser qu'après une première construction de cette version.

## HTTPS / AWS

`deploy/cloud.yml` exige `deploy/group_vars/cloud/vault.yml` (modèle : `vault.yml.example`). Côté Edge, définir `cloud_scheme: "https"` et `cloud_port: 443` dans `deploy/group_vars/edge/vars.yml`. Ce chemin n'a pas été exécuté pendant l'audit.
