# Sécurité

| Mesure | Implémentation | Test |
|---|---|---|
| Clés Bitvavo hors dépôt | Docker secrets `/run/secrets/*`, `secrets/` ignoré par git | `test_no_key_material_in_frontend_or_repo` |
| Seul le moteur lit les clés | `Settings.read_secret` refuse les rôles `api`/`lab` | `test_lab_cannot_read_exchange_keys` |
| Aucun retrait possible | client REST : chemins `/withdrawal`, `/transfer`, `/deposit/` bloqués ; aucune méthode `withdraw` ; `allow_withdrawals=true` refusé au chargement | `test_withdrawal_paths_blocked_in_client`, `test_hard_limits_forbid_margin` |
| Pas de marge/dérivés/short | bornes immuables + veto | idem + `test_margin_and_stale_and_anomaly_vetoed` |
| Logs sans secret | formatter JSON masquant clés sensibles + valeurs enregistrées | `test_secrets_redacted_in_logs` |
| Auth PWA | scrypt (N=2^14), session serveur, cookie HttpOnly+Secure+SameSite=Strict, CSRF par en-tête | `tests/test_api.py` |
| Anti-bruteforce | 5 échecs / 15 min par IP, 200 global (anti-verrouillage du propriétaire) | `test_bruteforce_lockout` |
| Ré-authentification | activation du réel et liquidation | `test_real_activation_requires_reauth` |
| Clés d'accès Face ID (PATCH 14.2) | WebAuthn ES256, `userVerification: required` ; inscription signée par la phrase ; autorisation liée à l'action et au commit, revérifiée par le moteur ET l'agent ; jamais pour le mode réel | `tests/test_patch14_2_passkeys.py`, docs/RAPPORT_PATCH_14_2.md |
| Audit | table `audit` (login, commandes, transitions) | `test_csrf_required_for_commands` |
| En-têtes | CSP stricte sans script inline, X-Frame-Options DENY, no-store sur /api | `test_security_headers` |
| Base non publique | aucun port DB ; API derrière Caddy uniquement | compose.yaml |
| Conteneurs | read-only, `cap_drop: ALL`, no-new-privileges, utilisateur non root, limites CPU/RAM | compose.yaml |
| LAB isolé | pas de secrets, pas de socket Docker, ne peut ni changer d'état ni activer un modèle | `test_lab_cannot_activate_real_nor_trade`, `test_registry_refuses_promotion_without_evidence` |
| Intégrité config | sha256 des bornes et des paramètres de registre | `test_registry_detects_tampering` |
| Intégrité de l'état | état/reprise/activation signés HMAC (`secrets/engine_state_key`, moteur seul) ; écriture directe en base => INCIDENT | `test_direct_db_write_of_state_is_detected` |
| LAB isolé de la prod | volumes séparés (`market` en lecture seule, `lab`), aucun accès au volume `data` | `test_compose_isolates_lab_from_production_and_secrets` |
| Anti-vente dupliquée | quantité vendable = position − ventes actives, contrôlée dans la transaction | `test_duplicate_sell_*` |
| Contenus externes | données jamais exécutées ; injonctions signalées ; DTD/entités XML refusées | `tests/test_external.py` |
| Commandes sensibles signées | PBKDF2 + HMAC côté iPhone, vérification moteur, anti-rejeu | `tests/test_command_sig.py`, `test_activate_real_end_to_end_requires_everything`, e2e 14/14 |
| Instance unique | `flock` exclusif sur `engine.lock` (à côté de `engine.db`) | `test_instance_lock_exclusive` |
| Preuve de recette signée (phase 4) | `scripts/acceptance.sh --record` signe (clé `engine_state_key`) commit + empreintes du code `backend/**/*.py`, de `config/*` et de la sortie des tests ; le moteur la revérifie contre le code qu'il exécute (30 j max, 0 échec) | `tests/test_phase4_security.py::test_proof_*`, `test_unsigned_acceptance_flag_no_longer_sufficient` |
| Révocation (phase 4) | retour en simulation / arrêt d'urgence => horodatage signé `auth_revoked_ms` ; toute signature antérieure est refusée | `test_signature_from_before_revocation_is_refused`, `test_revocation_timestamp_tamper_detected` |
| Réactivation du réel (phase 4) | reprise vers le réel = signature `resume_real` du propriétaire ; l'arrêt d'urgence reste NON signé (toujours possible) | `test_emergency_stop_then_forged_resume_cannot_rearm_real` |
| Phrase de signature (contre-expertise) | clé de signature dérivée d'une phrase DISTINCTE du mot de passe, jamais envoyée ; 600 000 itérations figées ; sel servi par Caddy | `test_C1_*`, `test_browser_signature_matches_python` |
| Magasin d'état du moteur | état Guardian, nonces, méta réelles dans `/state` (volume moteur seul), signé, compteur monotone ; la base n'a qu'une copie d'affichage | `tests/test_phase4_engine_store.py` |
| Intentions signées | étiquette HMAC des intentions ; une ligne étrangère ne bloque plus les protections | `test_D3_*` |
| Arrêt d'urgence SSH | fichier `/state/ARRET_URGENCE` (canal hors de portée de l'API) | `test_D2_*` |
| PWA hors API | PWA et sel servis par Caddy en lecture seule ; réponses `/api/*` sandboxées | revue Caddyfile |
| Commandes : concurrence et panne | prise atomique (une seule exécution) ; commande interrompue par un crash jamais rejouée | `test_command_taken_once_by_concurrent_loops`, `test_interrupted_command_not_replayed_after_crash` |
| Bases séparées (phase 5) | `engine.db` (volume `engine_data`, moteur SEUL) ; `commandes.db` (table `control_commands` seule, api rw / moteur `:ro`, contenu non fiable, prise journalisée dans `engine.db`) ; `affichage.db` (moteur rw / api `:ro`, jamais relue par le moteur) ; `api.db` (audit API) | `tests/test_phase5_separation.py::test_compose_*`, `test_engine_never_reads_display_db`, `test_compromised_api_cannot_reach_engine_data`, `tests/test_api.py::test_api_never_opens_engine_db_*` |
| Anti-rejeu par le canal (phase 5) | remettre une commande « pending », la supprimer/ré-insérer : jamais ré-exécutée ; commande inconnue, mal formée, > 16 Ko ou datée du futur refusée | `test_api_cannot_replay_processed_command_by_resetting_channel`, `test_malformed_or_future_commands_refused` |
| Capital authentifié (phase 5, D6) | achat RÉEL dimensionné sur min(journal, soldes `balance()` lus par le moteur chez Bitvavo, relus à chaque cycle) ; écart > max(0,50 €, 0,5 % du capital authentifié), soldes illisibles ou > 3 min => aucun achat (ventes/protections permises), notification ; un ordre ≤ 35 % du capital authentifié et ≤ EUR libre authentifié (`config/hard_limits.json`) | `test_buy_sized_on_min_*`, `test_fake_deposit_in_journal_blocks_buys_but_not_sells`, `test_unexplained_balance_drop_blocks_buys`, `test_unavailable_balances_block_buys`, `test_guardian_relative_bounds_on_authenticated_capital` |
| Rapprochement signé (phase 5) | `ack_flow` d'un flux RÉEL exige la signature du propriétaire (champ `flow_id` signé, nonce, révocation) | `test_ack_of_real_flow_requires_owner_signature` |
| Plafonds (phase 6) | ordres d'achat EN ATTENTE comptés dans l'exposition totale et dans la position de leur marché (contrôle atomique à la soumission) ; au plus `max_active_entry_orders` (3) achats actifs par mode ; ventes/protections jamais bornées | `tests/test_phase6_plafonds.py` |
| Données périmées (phase 6) | âge = le plus ancien de l'heure de réception et de l'horodatage de l'échange : une réponse récente d'un flux figé est périmée | `test_stale_exchange_timestamps_block_buys` |
| Déploiement réel (phase 6) | montages, isolation, santé, redémarrages, coupures réseau, arrêt d'urgence SSH vérifiés sur la pile Docker réelle | `scripts/deploy_check.sh`, workflow `nelyqor-deploy-check.yml` |
| CSP des réponses API (phase 7, E1) | la CSP générique du site écrasait la CSP `sandbox` de `/api/*` (en-têtes différés) : `?Content-Security-Policy` | `test_E1_caddy_api_csp_sandbox_not_overridden`, `incident_check.sh` |
| HTTPS sans domaine (phase 7) | `NELYQOR_TLS=internal` : autorité interne de Caddy (sauvegardée chiffrée), TLS 1.2+ | `incident_check.sh` (TLS 1.0/1.1 refusés, HSTS, en-têtes) |
| Accès non autorisé (phase 7) | rafale de mots de passe → 429 par adresse, X-Forwarded-For usurpé ignoré, rejeu de session et de commande signée refusés, CSRF exigé, API injoignable sans Caddy | `incident_check.sh` |
| Disque plein (phase 7, E2/E7) | garde du moteur (écritures non critiques suspendues), erreur SQLITE_FULL non masquée, alerte même base pleine | `tests/test_phase7_exploitation.py`, `incident_check.sh` (tmpfs saturé) |
| Vigie du moteur (phase 7, E8/E9) | tâche parallèle : arrêt d'urgence SSH appliqué et battement de cœur écrit même quand la boucle est bloquée sur un Bitvavo sans réponse | `test_E8_*`, `test_E9_*`, `incident_check.sh` (mode « hang ») |
| Alertes (phase 7) | ntfy (type d'alerte seulement par défaut), alertes de l'hôte `scripts/alerte.sh` | `test_ntfy_*`, `test_alert_script_*` |
| Révocation (phase 7) | `scripts/revoquer_acces.sh` : sessions, mot de passe, phrase, clés Bitvavo séparément | `test_E6_*` |
| Réel exige la séparation | pré-requis `bases_separees` (moteur, commandes, affichage = 3 fichiers distincts) | `test_real_activation_requires_separated_bases` |

## Configuration de la clé API Bitvavo (par le propriétaire, jamais dans le chat)
1. Bitvavo › Paramètres › API › Créer une clé.
2. Droits : **Lecture** + **Trading** uniquement. **Retrait : désactivé.**
3. Liste blanche IP : l'IPv4 fixe du VPS uniquement.
4. 2FA activée sur le compte.
5. Copier la clé et le secret directement sur le serveur :
   `nano secrets/bitvavo_api_key` / `nano secrets/bitvavo_api_secret` puis `chmod 600 secrets/*` et
   `chown 10001:10001 secrets/bitvavo_api_key secrets/bitvavo_api_secret` (utilisateur du moteur ; Compose
   n'applique pas uid/mode aux secrets de type fichier).
6. `docker compose up -d engine` (redémarrage pour lecture des secrets).

## Pare-feu VPS (phase 7 : `scripts/install_serveur.sh`, docs/INSTALLATION.md)
`ufw default deny incoming; ufw limit 22/tcp; ufw allow 80/tcp; ufw allow 443/tcp; ufw enable`.
**Docker contourne UFW** pour les ports publiés : seul Caddy publie (`NELYQOR_BIND_IP` pour n'écouter que sur l'IP
Tailscale/WireGuard) ; moteur et API sans port (tests `test_E3_*`, contrôle réel dans `incident_check.sh`).
SSH par clé uniquement (`/etc/ssh/sshd_config.d/10-nelyqor.conf`, posé seulement si une clé autorisée existe) ;
fail2ban (prison sshd) en option `--fail2ban`.

## Risques résiduels connus
- (Corrigé en phase 5) Base partagée API/moteur : l'API n'a plus aucun accès en écriture aux données du moteur
  (journal, flux, intentions, kv, pré-requis) ; `ack_flow` réel est signé ; l'achat réel est borné par les soldes
  authentifiés. Restent : (1) l'affichage peut mentir (API compromise) ; (2) l'API peut supprimer ou ne pas relayer
  une commande de l'iPhone (arrêt d'urgence : canal SSH `/state`) ; (3) le moteur analyse un fichier SQLite écrit par
  l'API (surface : analyseur SQLite ; contenu validé, erreurs non bloquantes) ; (4) un attaquant root sur l'hôte voit
  tous les volumes ; (5) tolérance d'écart 0,50 € / 0,5 % : un journal faussé sous ce seuil est sans effet sur la
  taille (minimum des deux) mais n'est pas signalé.
- (Corrigé en phase 3) Les commandes sensibles (activation du réel, liquidation) sont SIGNÉES dans l'iPhone
  (PBKDF2-SHA256 600 000 itérations + HMAC-SHA256, WebCrypto) et vérifiées par le moteur avec une clé que l'API
  ne possède pas (`secrets/owner_command_key`) ; horodatage 5 min et nonce anti-rejeu. Une API compromise peut
  encore déposer pause / arrêt d'urgence / reprise (actions conservatrices) mais plus aucune commande sensible.
- Un attaquant ayant le mot de passe ET l'accès à l'API peut tout faire : protéger le mot de passe (12+ caractères).
- (Corrigé en phase 4) `acceptance_tests_ok` non signé : remplacé par une preuve signée liée au code.
- Le global anti-bruteforce (200 / 15 min) peut être saturé par un attaquant distribué : arrêt d'urgence SSH.

## Phase 5 — durcissement du canal de commandes (contre-expertise adversariale)

Hypothèse : l'API est compromise et écrit ce qu'elle veut dans `commandes.db`.
- Lecture en OCTETS, bornée (≤ 8 Mo), fichier régulier uniquement (`lstat`, `O_NOFOLLOW`, `O_NONBLOCK`) : ni FIFO, ni
  lien symbolique, ni verrou SQLite partagé ; chargement dans une base EN MÉMOIRE privée (`deserialize`).
- Schéma exigé à l'identique (une table, aucune vue ni déclencheur), `trusted_schema=OFF`, budget d'instructions
  SQLite, filtres de type et de taille dans le SQL (charge utile > 16 Ko remplacée avant toute copie en Python).
- Arrêt d'urgence lu en priorité ; au plus 5 commandes nouvelles par cycle ; pause/arrêt valables 7 jours ; journal
  du moteur : empreinte sha256 de la charge utile seulement, purge à 8 jours (sauf arrêts d'urgence).
- Un échec du canal est isolé : la gestion des positions et des protections a toujours lieu.
- `bases_separees` exige un canal NON inscriptible par le moteur (montage `:ro`, drapeau ST_RDONLY) et aucun lien.
- Rapprocher un flux RÉEL exige la clé de vérification des commandes et une signature du propriétaire.
Risques acceptés : une API compromise peut supprimer, retenir ou saturer (> 8 Mo) les commandes de l'iPhone et
mentir à l'affichage ; l'arrêt d'urgence par SSH (`/state/ARRET_URGENCE`) reste indépendant.
