# Notifications sur l'iPhone (ntfy)

Deux sortes de notifications partent du moteur vers votre sujet ntfy (`secrets/ntfy_url`).

## 1. Alertes critiques (inchangées)

Exemples : panne, incident, sécurité, ordre inconnu, protection, disque.
- Elles arrivent en priorité **haute**.
- Elles passent **toujours avant** les transactions.
- Elles ont leur propre quota : les transactions ne peuvent ni les retarder, ni les évincer, ni épuiser ce quota.

## 2. Transactions exécutées (nouveau)

Une notification part pour chaque ordre **réellement exécuté**, achat ou vente :

| Cas | Titre | Message (exemple) |
|---|---|---|
| Achat en simulation | `Nelyqor SIMULATION : achat BTC` | `[SIMULATION — argent fictif] Achat BTC : 20,05 € investis (frais 0,05 € compris), prix moyen 85 432,10 €.` |
| Vente en simulation | `Nelyqor SIMULATION : vente BTC` | `[SIMULATION — argent fictif] Vente BTC : 21,94 € récupérés (frais 0,06 € déduits). Résultat net : +1,89 € (+9,4 %), frais d'achat et de vente déduits.` |
| Réel (si un jour activé) | `Nelyqor REEL : achat BTC` | `[ARGENT RÉEL] Achat BTC : …` (priorité haute, icône 🚨) |

Ce que fait ce mécanisme :
- **Résultat net d'une vente** : celui de la comptabilité du robot (coût moyen pondéré), après les frais d'achat **et**
  de vente.
- **Aucune notification sans exécution** : rien pour une analyse, un signal, un ordre refusé, ou un ordre annulé sans
  exécution.
- **Ordre exécuté en plusieurs morceaux** : **une seule** notification, quand l'ordre est terminé.
- **Pas de doublon**, même après un redémarrage du moteur.
- **Pas de rattrapage de l'historique** : à la mise à jour, les transactions passées ne sont pas envoyées. La première
  notification arrive à la prochaine exécution.
- **Envoi en arrière-plan** : il ne bloque jamais le moteur. En cas d'échec d'envoi (réseau, ntfy indisponible), le
  moteur continue normalement.
- **Rien n'est modifié** côté trading : ni stratégie, ni ordre, ni historique, ni capital. Le module lit les
  exécutions enregistrées et la comptabilité, et n'écrit que deux repères de notification.
- **Liste « Incidents » de l'application** : les transactions n'y apparaissent pas ; elles sont dans la page Capital (accueil › « Détail financier »).

## 3. Confidentialité des montants

Le contenu des notifications passe par le serveur ntfy (ntfy.sh par défaut), comme pour toute notification push.
Protections en place :
- **Contenu minimal** : la cryptomonnaie, le montant de la transaction et le résultat net. **Jamais** le capital
  total, le solde, un identifiant d'ordre, de compte ou de serveur.
- **Chiffrement en transit** : les montants ne partent que vers une adresse `https://`. Avec une adresse `http://`,
  aucune transaction n'est envoyée.
- **Nom du sujet** : le nom du sujet ntfy est le secret, car quiconque le connaît peut lire les messages. Il doit être
  long et aléatoire (c'est le cas s'il a été créé par `install_serveur.sh`), et ne jamais être partagé.
- **Réglage** `NELYQOR_NTFY_TRANSACTIONS` dans le fichier `.env` du serveur :
  - `details` (défaut) : cryptomonnaie, montants et résultat ;
  - `sans_montants` : « Achat BTC exécuté », montants visibles seulement dans l'application ;
  - `off` : aucune notification de transaction (les alertes critiques continuent).

  Après un changement : `sudo docker compose up -d engine`.

## 4. Mettre à jour le VPS (sauvegarde préalable, retour arrière possible)

Sur le serveur, dans le dossier de l'application (par exemple `/opt/nelyqor/nelyqor-trading`) :

```bash
cd /opt/nelyqor/nelyqor-trading
sudo scripts/mise_a_jour.sh --verifier     # affiche la nouvelle version disponible (rien n'est modifié)
sudo scripts/mise_a_jour.sh --appliquer    # sauvegarde vérifiée, construction, contrôle de santé, retour auto si échec
```

En cas de souci après la mise à jour :

```bash
sudo scripts/mise_a_jour.sh --revenir      # version précédente, données conservées
```

Détails : `docs/SAUVEGARDES.md`, § 3 et 4.
