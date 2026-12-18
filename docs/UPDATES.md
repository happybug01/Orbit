# Mises à jour d'Orbit

Ce document décrit le système de mise à jour complet : ce qu'il garantit, comment
publier une version, comment elle s'installe sur la machine de l'utilisateur, et
comment revenir en arrière.

Résumé du modèle : **chaque archive est vérifiée par son empreinte SHA-256, et le
manifeste qui la décrit est signé en Ed25519 avec une clé privée qui ne quitte
jamais la machine de publication.** Un client refuse tout manifeste dont la
signature ne correspond pas à la clé publique qu'il embarque, et toute archive
dont l'empreinte ne correspond pas au manifeste.

---

## 1. Ce que voit l'utilisateur

| Moment | Comportement |
|---|---|
| Démarrage | vérification silencieuse 5 s après l'ouverture de la fenêtre |
| Ensuite | nouvelle vérification toutes les 6 h tant que l'application tourne |
| Version disponible | lien accentué dans la barre latérale : « Mise à jour 1.2.0 disponible ↗ » |
| Ouverture | feuille « Mise à jour » : notes de version, taille, boutons **Installer et redémarrer** / **Plus tard** |
| Installation | libellé de progression « Installation… 42 % », puis l'application se ferme, l'assistant remplace le bundle et relance la nouvelle version |
| Réglages | « Vérifier les mises à jour » (interrupteur) et **Vérifier maintenant** |
| En ligne de commande | `orbit update --check`, `orbit update`, `orbit update --rollback`, `orbit doctor` |

Rien n'est téléchargé ni installé sans un clic sur **Installer et redémarrer**.
La vérification, elle, est automatique et peut être coupée dans les réglages.

## 2. Modèle de confiance

```
clé privée Ed25519            manifeste latest.json           archives
(hors ligne, hors dépôt)  →   {version, assets, …}       →   Orbit-macos-universal.zip
        signe                     + signature                 Orbit-windows-x64.zip
                                  vérifiée par                  Orbit-linux-x64.tar.gz
                                  la clé publique                    │
                                  embarquée                          SHA-256 comparé
                                                                     au manifeste
```

* **Clé privée** : une graine Ed25519 de 32 octets, produite par `orbit keygen`,
  conservée hors du dépôt (`~/.orbit/update-keys.json` en local, secret
  `UPDATE_SIGNING_KEY` dans GitHub Actions). Elle ne sert qu'à signer des
  manifestes.
* **Clé publique** : embarquée dans `orbit/config.py` (`UPDATE_PUBLIC_KEY`), donc
  dans chaque binaire compilé, et publiée dans
  [`packaging/update_public_key.txt`](../packaging/update_public_key.txt) pour
  que n'importe qui puisse vérifier une release indépendamment.
* **Signature** : Ed25519 sur une forme canonique du manifeste (JSON trié,
  séparateurs compacts, champ `signature` exclu). Reformater le JSON ne casse donc
  pas la signature, mais changer un octet du contenu la casse.
* **Intégrité des archives** : le manifeste donne le SHA-256 et la taille de
  chaque archive ; le client calcule l'empreinte **pendant** le téléchargement et
  refuse l'installation si elle diffère.
* **Extraction** : refus des chemins absolus, des `..`, des liens symboliques et
  des fichiers spéciaux dans les archives zip/tar (protection zip-slip).

### Ce que ce système ne protège pas

* **Il ne remplace pas la signature de code du système.** Le bundle macOS n'est
  ni signé avec un certificat Apple ni notarisé ; Windows et Linux ne sont pas
  signés non plus. La signature Ed25519 couvre le *manifeste*, pas le binaire
  lui-même vis-à-vis de l'OS : un utilisateur qui télécharge l'archive à la main
  ne bénéficie pas de cette vérification.
* **Une machine déjà compromise** peut modifier le binaire installé : la
  protection est contre un manifeste ou une archive altérés en transit, pas
  contre un attaquant local root.
* **Pas de TLS obligatoire** : `file://` est accepté (tests, réseau local). En
  production, servir le manifeste en HTTPS, sans quoi un attaquant peut rejouer
  un ancien manifeste signé (attaque par retour arrière — refusée côté client
  parce qu'une version plus ancienne n'est jamais proposée, mais un manifeste
  valide peut cibler n'importe quelle machine).
* **Pas de binaire universel Windows/Linux** : la matrice CI produit x64 pour
  Windows et Linux, arm64 possible en changeant `arch` dans la matrice.

## 3. Le manifeste

`latest.json`, publié à côté des archives :

```json
{
  "schema": 1,
  "app": "Orbit",
  "channel": "stable",
  "version": "1.2.0",
  "released_at": 1797508000.0,
  "notes": "Corrections et nouvelle feuille de mise à jour.",
  "assets": {
    "macos-universal": {
      "url": "https://…/Orbit-macos-universal.zip",
      "sha256": "…64 caractères hexadécimaux…",
      "size": 61234567,
      "kind": "zip"
    },
    "windows-x64":   {"url": "…", "sha256": "…", "size": 41234567, "kind": "zip"},
    "linux-x64":     {"url": "…", "sha256": "…", "size": 39876543, "kind": "tar.gz"}
  },
  "signature": "base64 de la signature Ed25519"
}
```

Les clés d'archive reconnues sont `macos-universal`, `windows-x64`,
`windows-arm64`, `linux-x64` et `linux-arm64`. Le client choisit la sienne via
`updater.platform_key()`. Une plateforme absente du manifeste signifie simplement
« pas de mise à jour pour cette machine ».

Le manifeste est produit par `orbit release` (voir plus bas) : il est écrit avec
l'empreinte réelle des archives, puis signé. Aucun champ n'est ajouté après
signature.

## 4. Publier une version

### 4.1 Une fois pour toutes : la paire de clés

```bash
./bin/orbit keygen --out ~/.orbit/update-keys.json
```

Sortie : la graine (à garder secrète) et la clé publique. Inscrire la clé publique
à deux endroits :

1. `packaging/update_public_key.txt` (publiée, pour vérifier les releases) ;
2. `UPDATE_PUBLIC_KEY` dans `orbit/config.py` (embarquée dans les binaires).

Puis, dans GitHub : *Settings → Secrets and variables → Actions → New secret*,
nom `UPDATE_SIGNING_KEY`, valeur = la graine de 64 caractères hexadécimaux.

> Sauvegarder la graine dans un gestionnaire de mots de passe. Perdue, plus
> aucune mise à jour ne peut être signée pour les clients existants (il faut
> alors une nouvelle clé embarquée dans une version… distribuée à la main).

### 4.2 À chaque version

```bash
# 1. incrémenter la version, une seule source de vérité
$EDITOR orbit/config.py         # VERSION = "1.2.0"

# 2. compiler pour la machine courante (facultatif, pour essayer)
ORBIT_ARCH=universal2 ORBIT_UPDATE_URL="https://…/latest.json" packaging/build.sh

# 3. taguer : la CI construit macOS + Windows + Linux, signe, publie
git tag v1.2.0 && git push origin v1.2.0
```

Le workflow [`release.yml`](../.github/workflows/release.yml) :

1. vérifie que `orbit/config.py` annonce exactement la version du tag (sinon
   échec — pas de release dont le binaire mentirait sur sa version) ;
2. grave l'URL du manifeste dans la compilation (`orbit/_buildinfo.py`) ;
3. compile les trois plateformes (`macos-14` universal2, `windows-latest`,
   `ubuntu-22.04`) et empaquette `Orbit.app` / `Orbit/` ;
4. calcule les empreintes et affiche-les dans le journal ;
5. signe `latest.json` avec `UPDATE_SIGNING_KEY` ;
6. **revérifie la signature avec le client lui-même**
   (`packaging/verify_manifest.py` + la clé publique committée) ;
7. publie la release GitHub avec les archives et `latest.json`.

### 4.3 Publication à la main (sans CI)

```bash
mkdir -p release
ditto -c -k --sequesterRsrc --keepParent dist/Orbit.app release/Orbit-macos-universal.zip

./bin/orbit release \
  --version 1.2.0 \
  --assets release \
  --base-url "https://exemple.org/orbit/downloads" \
  --notes "Notes de version" \
  --key ~/.orbit/update-keys.json \
  --out release/latest.json

python3 packaging/verify_manifest.py release/latest.json packaging/update_public_key.txt
```

`--assets` désigne le dossier qui contient les archives (toutes celles qu'il
trouve en `.zip` / `.tar.gz` sont publiées) ; `--base-url` préfixe les URL, sans
lui le manifeste ne contient que les noms de fichiers (pratique avec `file://`
ou quand les archives sont servies depuis le même dossier).

## 5. Côté client : ce qui se passe pendant l'installation

1. `Updater.check()` télécharge le manifeste, **vérifie la signature**, compare
   les versions et retient l'archive de la plateforme.
2. `Updater.download()` récupère l'archive dans
   `~/.orbit/updates/downloads/` en calculant le SHA-256 en flux ; toute
   différence supprime le fichier et lève une erreur.
3. `Updater.stage()` extrait dans `~/.orbit/updates/staging/<version>/` en
   refusant les chemins dangereux, puis vérifie que l'application attendue est
   bien là (`Orbit.app`, `Orbit/`, `Orbit.exe`).
4. `Updater.install()` lance un **assistant hors de l'application** :

```
Orbit --apply-update <payload> <racine installée> <pid parent> --relaunch
```

5. L'assistant attend la fin du processus parent, copie la version actuelle dans
   `~/.orbit/updates/backup/<horodatage>/`, remplace la racine installée par la
   nouvelle, relance l'application, puis vérifie qu'elle démarre. Si le
   remplacement ou la relance échoue, il **restaure la sauvegarde** et relance
   l'ancienne version.
6. L'application redémarre en 1.2.0 ; le diagnostic (`orbit doctor`,
   `Orbit --diagnose`) affiche la version installée, le dossier détecté et
   l'historique des mises à jour.

Les états sont conservés dans `~/.orbit/updates/state.json` (`last_check`,
`history`), et les fichiers téléchargés sont réutilisés d'une tentative à l'autre
tant que l'empreinte correspond.

## 6. Revenir en arrière

```bash
orbit update --rollback          # restaure la sauvegarde la plus récente
```

L'assistant est relancé avec `--apply-update <sauvegarde> <racine>`, donc le
retour arrière suit exactement le même chemin que l'installation, avec la même
sécurité. Les sauvegardes ne sont jamais supprimées automatiquement : pour
libérer de la place, `rm -rf ~/.orbit/updates/backup/<date>`. Pour les lister :

```bash
ls -1 ~/.orbit/updates/backup
```

## 7. Rotation ou compromission de clé

| Situation | Marche à suivre |
|---|---|
| La graine a peut-être fuité | `orbit keygen --out ~/.orbit/update-keys.new` ; publier une version signée avec **l'ancienne** clé qui embarque la **nouvelle** clé publique (donc modifier `UPDATE_PUBLIC_KEY` et `packaging/update_public_key.txt`, puis taguer) ; remplacer le secret `UPDATE_SIGNING_KEY` ; à partir de là, les clients vérifient avec la nouvelle clé |
| La graine est perdue | Les clients existants n'acceptent plus que l'ancienne clé : distribuer une version à la main (téléchargement direct) qui embarque la nouvelle clé, et prévenir les utilisateurs |
| Un manifeste est publié par erreur | Republier le manifeste précédent (même version) : le client ne propose jamais une version plus ancienne que la sienne, donc un manifeste fautif de version supérieure doit être remplacé, pas retiré — retirer le manifeste fait échouer la vérification, ce qui est sûr |

Une clé par canal est possible : `--channel beta` dans `orbit release`, et une
URL de manifeste différente par canal.

## 8. Dépannage

```bash
orbit doctor                      # version, plateforme, dossier installé, source de MAJ, état
Orbit --diagnose                  # même chose depuis l'application empaquetée
orbit update --check --manifest-url https://…/latest.json
```

| Symptôme | Cause probable |
|---|---|
| « source de MAJ : — » | `update_url` vide dans `~/.orbit/config.json` et URL non gravée à la compilation |
| « signature invalide » | manifeste signé avec une autre clé que `UPDATE_PUBLIC_KEY`, ou contenu modifié après signature |
| « empreinte de l'archive invalide » | archive remplacée ou tronquée ; relancer le téléchargement |
| « Orbit n'est pas lancé depuis une application empaquetée » | l'application tourne depuis les sources : l'installation automatique est refusée par conception |
| L'application ne redémarre pas après installation | l'assistant a restauré la sauvegarde ; regarder `~/.orbit/updates/state.json` et relancer `orbit update --rollback` |

## 9. Tests

```bash
python3 -m unittest discover -s tests          # suite complète
python3 -m unittest tests.test_updater -v      # manifeste, signature, extraction, assistant
python3 -m unittest tests.test_ed25519 -v      # courbe, vecteurs RFC 8032, comparaison OpenSSL
```

`tests/test_updater.py` couvre : comparaison de versions, refus d'une signature
falsifiée, refus d'un mauvais schéma, refus d'une empreinte invalide, rejet des
archives zip-slip et des liens qui sortent de l'archive, conservation des droits
d'exécution, restauration après une copie interrompue, installation réelle d'un
bundle synthétique avec sauvegarde, et retour arrière.

### Vérification de bout en bout (faite à la main, sur macOS)

1. bundle 1.1.0 installé dans `/tmp/orbit-e2e/install/Orbit.app` ;
2. bundle 1.2.0 compilé (`ORBIT_ARCH=universal2`), zippé, manifeste signé en
   `file://` par `orbit release` ;
3. application lancée sur ce dossier, action `update.install` déclenchée par
   l'API locale (`POST /api/action`), application fermée ;
4. l'assistant a sauvegardé 1.1.0, copié 1.2.0 (liens symboliques et bit
   exécutable conservés), relancé l'application : `--diagnose` annonce **1.2.0** ;
5. `--apply-update <sauvegarde> <racine> 0` a remis **1.1.0** en place.

Un bug réel a été trouvé et corrigé grâce à ce test : `zipfile` ne restitue pas
les droits d'exécution, et les bundles macOS contiennent des liens symboliques
légitimes. Les deux sont désormais traités explicitement.
