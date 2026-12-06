# Réinitialiser la phrase secrète de confirmation

Identifiant à utiliser dans votre gestionnaire de mots de passe : **« Nelyqor Trading — Phrase secrète de confirmation »**.

C'est la phrase de signature, distincte du mot de passe de connexion. Elle est exigée pour :
- activer le trading réel ;
- liquider ;
- inscrire une clé Face ID ;
- installer une mise à jour sans Face ID.

## Pourquoi elle ne peut pas être « retrouvée »

Le serveur ne connaît pas la phrase. Il n'en garde qu'une clé dérivée (PBKDF2-SHA256, 600 000 itérations) et un sel public. L'iPhone dérive la même clé localement et signe la commande ; la phrase ne quitte jamais l'iPhone.

Personne ne peut donc l'afficher, ni sur le serveur, ni dans GitHub, ni dans les journaux. On peut seulement la **remplacer** depuis le serveur, avec un accès administrateur.

## Procédure (sur le serveur, en SSH)

Depuis votre ordinateur :

```bash
ssh <utilisateur>@<adresse-du-serveur>
cd /opt/nelyqor/nelyqor-trading          # adaptez si votre installation est ailleurs
sudo scripts/reinitialiser_phrase.sh --verifier
```

`--verifier` ne modifie rien. Il contrôle l'accès administrateur, l'image Docker, la présence des secrets et le drapeau du réel (toujours `false`).

Préparez ensuite la nouvelle phrase :
1. créez l'entrée **« Nelyqor Trading — Phrase secrète de confirmation »** dans votre gestionnaire de mots de passe ;
2. choisissez une phrase de 16 caractères au moins, différente du mot de passe de connexion ;
3. enregistrez-la **avant** de la saisir.

Puis lancez :

```bash
sudo scripts/reinitialiser_phrase.sh
```

La saisie est masquée : rien ne s'affiche pendant que vous tapez. Saisissez la phrase deux fois.

Le script enchaîne :
1. une copie de sécurité de l'ancienne clé dérivée et de l'ancien sel (`/var/lib/nelyqor/phrase/<date>/`, root, 600) ;
2. la saisie dans un conteneur **sans réseau** ; rien n'est écrit si la phrase est refusée (trop courte, différente à la confirmation, identique au mot de passe) ;
3. l'écriture du nouveau sel et de la nouvelle clé dérivée, avec les droits d'origine ;
4. le redémarrage du moteur (il ne lit sa clé qu'au démarrage) et l'attente de l'état « healthy » ;
5. la vérification que Caddy sert le nouveau sel à l'iPhone ;
6. une ligne datée dans `/var/lib/nelyqor/securite.log`, sans aucun secret.

Option `--fermer-sessions` : ferme aussi les sessions de tous les appareils. Utilisez-la si vous pensez que la phrase a pu être découverte par quelqu'un d'autre.

## Sur l'iPhone, ensuite

1. **Réglages › Sécurité et Face ID › « Vérifier ma phrase de signature… »** : saisissez la nouvelle phrase. Ce contrôle n'a aucun effet ; le moteur répond « Fait » si la phrase est la bonne.
2. **Face ID** : les clés inscrites avec l'ancienne phrase ne sont plus reconnues. C'est voulu : leur inscription était signée par l'ancienne phrase. « Configurer Face ID… » les réinscrit (mot de passe, code à 6 chiffres, nouvelle phrase, puis Face ID). Après la réinscription, utilisez « Vérifier le fonctionnement de Face ID ».

## Annuler

Retour à la phrase précédente, depuis la dernière copie de sécurité :

```bash
sudo scripts/reinitialiser_phrase.sh --annuler
```

## Ce qui ne change pas

- L'obligation de confirmation reste entière.
- Le trading réel reste désactivé ; la phrase seule ne l'active jamais (il faut aussi le drapeau serveur et une commande signée).
- Face ID n'est jamais accepté pour activer le réel ni pour liquider.
- Aucun autre secret n'est touché : mot de passe, clés Bitvavo, clé d'état du moteur, sauvegardes.

Test automatique : `tests/test_patch17_phrase.py`. Il exécute le vrai script et la vraie saisie, et vérifie notamment que la phrase n'apparaît dans aucun fichier écrit ni dans la sortie.
