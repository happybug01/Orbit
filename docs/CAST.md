# Orbit Cast — le téléphone sans câble ni options développeur

Orbit Cast est la petite application Android qui remplace ADB. Une fois
installée, elle envoie l'écran, le son et reçoit les gestes du doigt, sur le
réseau local, avec un code à six chiffres comme seul mot de passe. **Aucun
câble, aucun réglage dans les options développeur.**

C'est exactement ce que font les applications de miroir grand public : elles
demandent l'accord de l'utilisateur (capture d'écran, micro, accessibilité),
puis elles utilisent les API publiques d'Android. Orbit fait la même chose, en
local, sans compte ni serveur.

| Dans Orbit | Sur le téléphone |
|---|---|
| ![Feuille Orbit Cast](captures/orbit-cast.png) | ![Application Orbit Cast](captures/orbit-cast-phone.png) |

---

## 1. Installer

L'APK est dans `release/OrbitCast.apk` (signé, 28 Ko).

| Méthode | Commande |
|---|---|
| Par USB, une seule fois | `adb install -r release/OrbitCast.apk` |
| Sans ordinateur | copier l'APK sur le téléphone, le toucher, autoriser « Installer des applications inconnues » |

Au premier lancement, l'application affiche :

* un **code d'appairage** à six chiffres (il reste le même ensuite) ;
* l'**adresse** du téléphone sur le Wi-Fi, par exemple `192.168.1.42:27100` ;
* trois boutons : **Démarrer le partage**, **Arrêter**, **Activer le contrôle tactile**.

Les autorisations demandées, et pourquoi :

| Autorisation | Raison |
|---|---|
| Capture d'écran (MediaProjection) | envoyer l'image ; Android affiche sa propre demande, on ne peut pas la contourner |
| Micro / capture audio | Android exige `RECORD_AUDIO` pour capter le son des applications (Android 10+) |
| Notifications | afficher la notification permanente du partage |
| Accessibilité | rejouer les touchers et écrire dans le champ actif ; sans elle, l'écran reste visible mais passif |
| Batterie | demander à Android de ne pas couper le partage en veille (une fois) |

## 2. Se connecter depuis Orbit

Dans Orbit : vue **Écran** ▸ **Orbit Cast** (ou clic droit sur un appareil ▸
« Ouvrir Orbit Cast… »), ou dans le navigateur : bloc **Orbit Cast**.

1. **Chercher** : Orbit balaie le /24 local en parallèle (254 adresses, moins de
   deux secondes) et liste les téléphones qui écoutent sur le port 27100.
2. Choisir l'adresse, saisir le code affiché sur le téléphone.
3. **Connecter l'écran** : l'image arrive, le son se cale, le tactile suit.

L'adresse et le code sont retenus dans les réglages (`cast_host`, `cast_code`),
pour ne pas les retaper.

## 3. Ce que fait l'application

| Partie | Détail |
|---|---|
| Image | `MediaProjection` + `VirtualDisplay` + `MediaCodec` H.264, 30 i/s, 4 Mbit/s, largeur max 720 px, alignée sur 16 pixels |
| Son | `AudioPlaybackCapture` (Android 10+) en PCM 16 bits mono 44,1 kHz, dans le même flux que l'image |
| Contrôle | `AccessibilityService.dispatchGesture` : toucher, appui long, glissement, retour, accueil, applications récentes |
| Texte | `ACTION_SET_TEXT` sur le champ actif (ou le premier champ éditable), en UTF-8 |
| Batterie | exemption demandée à Android (`REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`) pour que la veille ne coupe pas le partage |
| Appairage | chaque connexion commence par `ORBIT1 <code>` ; un mauvais code est refusé et la socket fermée |
| Écran immobile | l'application garde le dernier groupe d'images (GOP) et le rejoue à la connexion : l'écran s'affiche tout de suite, même sans animation |

Le service tourne en premier plan (`foregroundServiceType="mediaProjection"`),
donc Android ne le tue pas pendant le partage.

Côté Orbit, le son est joué par `cast.Playback` : `ffmpeg -f audiotoolbox -` sur
macOS (un seul processus, aucune latence de démarrage), `paplay --raw` sur Linux,
et des WAV de 0,5 s ailleurs. Le mode retenu est visible dans l'état
(`cast_audio_mode`).

## 4. Protocole

Deux ports TCP, ouverts par le téléphone :

```
27100  image + son         27101  contrôle
```

### 4.1 Poignée de main

```
client → ORBIT1 123456\n
serveur → OK 720 1600 44100 1\n       (largeur, hauteur, taux audio, canaux)
```

`audio_rate = 0` signifie « pas de son » (Android 9 ou capture refusée).

### 4.2 Paquets du flux

En-tête de 13 octets, gros-boutiste :

```
octet 0      type : 0 = configuration (SPS/PPS), 1 = image, 2 = son
octets 1-8   estampille en millisecondes (horloge du téléphone)
octets 9-12  longueur de la charge utile
```

* type 0 : `csd-0` + `csd-1` de l'encodeur, à envoyer avant les images ;
* type 1 : une unité d'accès H.264 en Annex B ;
* type 2 : PCM 16 bits signé, petit-boutiste, mono.

### 4.3 Contrôle

Lignes ASCII, une par geste :

```
tap 540 1200          toucher
tap 540 1200 800      appui long de 800 ms
swipe 100 1800 100 400 300
key back|home|recents|notifications
text aMOpbGxv         écrire « héllo » (UTF-8 en base64, pour garder les espaces)
```

Les coordonnées sont en pixels de l'écran du téléphone.

### 4.4 Côté Orbit

`orbit/cast.py` :

* `scan()` — balayage du /24, ports ouverts ;
* `probe(host, code)` — vérifie le code et lit la taille annoncée ;
* `CastStream` — se comporte comme le lecteur ADB de `orbit/video.py`
  (`start`, `latest`, `running`, `stop`), et ajoute `tap`, `swipe`, `key`,
  `on_audio` ;
* le son est regroupé par 0,15 s dans `orbit/node.py` (`_cast_audio`) pour le
  navigateur et la lecture locale.

## 5. Construire l'APK

Sans Gradle : les outils du SDK et un JDK suffisent.

```sh
export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
cd android
./build.sh          # aapt2 → javac → d8 → zipalign → apksigner
```

Variables utiles : `ANDROID_SDK_ROOT`, `BUILD_TOOLS`, `ANDROID_JAR`, `OUT`,
`VERSION_NAME`, `VERSION_CODE`, `KEYSTORE`, `KEYSTORE_PASS`.

La première compilation crée `android/keystore.jks` avec le mot de passe fourni
par `KEYSTORE_PASS`. Conserver ce fichier : Android refuse une mise à jour signée
avec une autre clé. Ne jamais publier le keystore ni son mot de passe.

## 6. Vérifications faites

Sur un émulateur Android 37.2 (arm64), **installation propre** (désinstallation puis
`adb install`) de l'APK 1.1.1 (code 3), parcours complet piloté par l'interface :

| Étape | Résultat |
|---|---|
| Premier lancement | code à six chiffres, adresse `10.0.2.15:27100`, batterie « Optimisée » |
| Démarrer le partage | notifications → micro → capture d'écran, une demande à la fois, puis `RECORD_AUDIO: granted=true` |
| Écran entier | `Share screen`, service `foregroundId=1 types=0x00000020` |
| Code | mauvais code refusé (`code refusé par le téléphone`), bon code accepté |

Puis, depuis Orbit :

| Vérification | Résultat |
|---|---|
| Poignée de main | `OK 720 1600 44100 1` |
| Image | H.264 720×1600 : 6 images disponibles **sans aucun geste** (cache GOP), puis **17,1 i/s** en mouvement sur 4 s |
| Son | 44,1 kHz mono : 499 712 octets reçus en 6,09 s |
| Tactile | un `tap` a ouvert l'écran Accessibilité ; un `swipe` a fait défiler la page |
| Texte | `text` remplit le champ de recherche des Réglages : « test depuis l'APK » lu par `uiautomator` |
| Batterie | « Allow » → `user,ai.orbit.cast,10233` dans `cmd deviceidle whitelist`, l'app affiche « Sans restriction » |
| Cache GOP | 3 images disponibles dès la connexion, sans aucun geste |
| Arrêt | service supprimé, plus aucun port en écoute (`ss -ltn` vide), statut « Partage arrêté. » |
| Lecture du son | mode `stream` (`ffmpeg -f audiotoolbox`), 344 Ko joués en 4 s : temps réel, aucun morceau perdu |

## 7. Limites connues

* **Android 10 minimum** pour le son des applications (`AudioPlaybackCapture`).
  Sur Android 9, l'image et le tactile marchent, le son non.
* Les applications qui marquent leur audio comme protégé (Netflix, Spotify sur
  certains appareils) restent muettes : c'est une règle de DRM, pas un bug.
* La saisie écrit dans le champ qui a le focus. Certains champs très
  particuliers (mot de passe de certains claviers, jeux) refusent
  `ACTION_SET_TEXT` ; le tactile et le clavier affiché restent disponibles.
* Certains constructeurs (Xiaomi, Huawei, Samsung) coupent les services de
  second plan. L'application demande l'exemption batterie et affiche l'état
  (« Sans restriction » ou « Optimisée ») ; c'est un interrupteur de plus, mais
  il évite que le partage meure en veille.
* Le téléphone et l'ordinateur doivent être sur le même réseau, sans isolation
  des clients (certains Wi-Fi publics ou « invité » bloquent les ports).
* Le code d'appairage circule en clair sur le réseau local, comme celui d'ADB :
  il empêche un voisin de se brancher au hasard, pas une écoute active du Wi-Fi.
  Pour un réseau non sûr, préférer le partage par le canal chiffré d'Orbit.
