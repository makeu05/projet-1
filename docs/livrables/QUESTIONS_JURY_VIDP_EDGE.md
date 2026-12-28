# Questions et réponses du jury VidP-Edge

**NexCQISolutions LLC · DATA. QUALITY. IMPACT.**

| Contrôle du document | |
|---|---|
| Document code | VIDP-QA-001 |
| Title | Questions et réponses du jury VidP-Edge |
| Version | 1.0 |
| Status | Brouillon à relire |
| Effective date | À renseigner |
| Owner | À renseigner |
| Author | Claude (assistant IA) |
| Approver | À renseigner |
| Classification | À renseigner |
| Supersedes | Aucun |
| Catalogue of record | INDEX-001 Document Library Index |

## Contents

- Section 01 · Architecture et répartition
- Section 02 · Intelligence artificielle
- Section 03 · Résilience
- Section 04 · Sécurité
- Section 05 · Latence, énergie, monitoring
- Section 06 · Limites et perspectives

## Section 01 · Architecture et répartition

**1. Pourquoi une architecture Edge-Cloud ?** Pour continuer à analyser pendant une coupure et ne transférer que l'utile. Le Cloud conserve et présente les résultats.

**2. Qu'est-ce qui reste sur l'Edge ?** Découpage, redimensionnement, détection de parole et d'animaux, file persistante. Les segments sans animal ni parole n'envoient que de la télémétrie.

**3. Quelle différence entre les trois modes ?** `cloud-only` envoie la vidéo brute ; `edge-first` analyse en 360p ; `adaptive-hybrid` choisit 480p ou 360p et peut déporter l'audio.

**4. Quand l'audio est-il déporté ?** CPU >= 80 %, débit mesuré >= 9 Mbit/s, backlog < 2, WAN joignable et état récent. Il revient à l'Edge à 7 Mbit/s ou moins.

**5. Comment évitez-vous l'oscillation ?** Bande morte 7 à 9 pour le déport ; 6 et 9 Mbit/s avec deux itérations et 30 s pour la résolution. Les valeurs sont des choix du projet : aucune expérience du dépôt ne les optimise.

**6. Pourquoi Compose et non Kubernetes ?** Un seul noeud de 2 vCPU : moins de mémoire consommée et contrôle réseau direct.

## Section 02 · Intelligence artificielle

**7. Quels modèles ?** `faster-whisper tiny` en int8 et YOLOv8n en ONNX, sur CPU.

**8. Quelle précision ?** Non établie. L'ablation mesure l'accord avec la configuration 480p complète, sur 10 segments, sans vérité terrain.

**9. À quoi sert le saut d'images sans mouvement ?** Ne pas lancer YOLO sur des images quasi identiques : 30 % d'inférences évitées dans l'ablation d'origine.

**10. Que se passe-t-il si l'analyse est trop lente ?** Après 45 s le segment part avec `analysis=timeout` et sa vidéo est conservée.

## Section 03 · Résilience

**11. Et pendant une coupure ?** La file SQLite (WAL, `synchronous=FULL`) et les clips restent sur disque ; envoi à la reprise, métadonnées d'abord.

**12. Si l'accusé de réception se perd ?** L'Edge renvoie ; l'identifiant déterministe et l'écriture conditionnelle rendent le rejeu sans effet.

**13. Est-ce du « exactement une fois » ?** Non : au moins une fois, avec des traitements idempotents.

**14. Disque plein ?** Les clips les plus anciens sont délestés, les métadonnées gardées, le Cloud notifié. Les vidéos brutes du mode `cloud-only` ne sont pas couvertes : limite connue.

**15. Et si le Cloud redémarre pendant une analyse ?** La tâche est sur disque et la source n'est supprimée qu'après remise du résultat.

**16. Quels défauts aviez-vous avant ?** Par exemple : après 20 erreurs 5xx un clip était supprimé, et un jeton erroné rejetait les segments définitivement. Des tests les reproduisent.

## Section 04 · Sécurité

**17. Comment l'API est-elle protégée ?** Quatre jetons à rôles distincts, comparaison en temps constant, refus avant lecture du corps, validation stricte, tailles bornées.

**18. Les communications sont-elles chiffrées ?** Pas dans le laboratoire local. Le playbook Cloud prévoit TLS, non exécuté pendant l'audit.

**19. Que se passe-t-il si un conteneur est compromis ?** Les services applicatifs sont non root, en lecture seule, sans capacités. Les sondes de supervision restent privilégiées.

## Section 05 · Latence, énergie, monitoring

**20. Que mesure l'E2E ?** De la prise en charge par le splitter jusqu'à l'état final Cloud. Il inclut l'attente réseau, pas le temps de la caméra.

**21. Pourquoi l'hybride est-il plus lent que cloud-only ?** L'IA tourne sur 1,8 vCPU à l'Edge contre 3,5 vCPU côté Cloud, et les vidéos de test sont petites.

**22. Que dire de l'énergie ?** RAPL mesure tout le processeur hôte, VM et Cloud local compris. La dispersion entre répétitions ne permet pas de conclure entre les modes.

**23. Expliquez la latence de 434 secondes.** Elle dépasse la durée de l'essai : probablement horloge ou veille, sans preuve. L'essai est conservé et signalé.

**24. Quelle différence entre métriques et traces ?** Nous avons des métriques et des journaux ; pas de traces distribuées.

## Section 06 · Limites et perspectives

**25. Qu'est-ce qui n'est pas prêt pour la production ?** TLS local, limitation de débit, identité par noeud, images signées, traces, essais sur AWS et sur matériel Edge réel.

**26. Première amélioration ?** Rejouer la campagne sur la version corrigée : sans elle, les performances actuelles sont inconnues.

---

> "Every system is perfectly designed to achieve exactly the results it achieves. What do you do if you want different results? CHANGE THE SYSTEM." - Dr. Paul Batalden

**Change by Design, Not by Chance.**

Email: info, services, academy, billing, legal @nexcqisolutions.com
+1 943 333 7568 | nexcqisolutions.com | Atlanta, GA, USA
LinkedIn · YouTube · Facebook
