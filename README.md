# Orbit

**L'écosystème Apple. Sur tous les OS — et dans une vraie application.**

Presse-papiers universel, AirDrop, Handoff, notifications, **partage d'écran avec
le son**, **contrôle d'un autre appareil à la souris et au clavier**, et l'écran
visible **depuis le navigateur d'un téléphone** : les fonctions qui ne
marchent d'habitude qu'entre appareils de la même marque, ici entre **macOS,
Windows et Linux**, plus les téléphones par un simple lien.

![La fenêtre d'Orbit](docs/captures/bureau.png)

Une seule fenêtre, deux vues : **Presse-papiers & fichiers**, et **Écran &
contrôle**. Le reste tient dans une feuille discrète : réglages, notifications,
lien invité.

![La vue Écran](docs/captures/ecran.png)

| Appairage | Réglages | Téléphone invité |
|---|---|---|
| ![Appairage](docs/captures/appairage.png) | ![Réglages](docs/captures/reglages.png) | ![Invité](docs/captures/invite.png) |

## Lancer l'application

```bash
cd orbit
./bin/orbit app          # fenêtre native, aucun navigateur
```

Rien à installer : Python 3.10+ suffit (Tk est fourni avec Python). Aucun
`pip install`, aucun compte, aucune donnée qui sort du réseau local.

Autres façons de démarrer :

```bash
./bin/orbit app --geometry 1100x760   # taille de fenêtre
pip install -e . && orbit-app         # entrée `orbit-app` dans le PATH
open dist/Orbit.app                   # application empaquetée (macOS, voir plus bas)
```

Au premier lancement, macOS demande si Orbit peut accepter les connexions
entrantes : **Autoriser** est nécessaire pour que les autres appareils le
trouvent. Windows demande la même chose (pare-feu).

## Ce qu'Orbit remplace

| Chez Apple | Chez Orbit |
|---|---|
| Universal Clipboard | le presse-papiers est le même sur tous les appareils connectés |
| AirDrop | un fichier choisi ici, reçu dans `Orbit Transfers` là-bas |
| Handoff | « ouvrir ce lien là-bas » |
| Notifications de l'iPhone sur Mac | relais de notifications entre appareils |
| Universal Control | contrôle d'appareil : la souris et le clavier d'ici pilotent l'écran de là-bas |
| Partage d'écran macOS | l'écran de l'autre appareil s'affiche dans la fenêtre, en direct |
| Clavier distant | taper un texte sur l'autre appareil, depuis la vue Écran ou les outils |
| Batteries de tous les appareils | niveau de batterie de chaque appareil dans la liste |
| Compte iCloud | rien : un appairage local, six chiffres, une clé |
| AirWeb (partage vers un inconnu) | lien invité + QR code, sans installation |

## Connecter un appareil

1. Lance Orbit sur les deux machines, sur le même Wi-Fi.
2. Clique sur l'autre appareil dans la liste.
3. Compare les **six chiffres** affichés des deux côtés, puis accepte.

C'est tout. Ensuite : copie d'un côté, colle de l'autre. Les appareils se
reconnectent seuls au démarrage.

Sur un téléphone, sans rien installer : **Invité** dans la fenêtre → un QR code
apparaît. Le téléphone le scanne et peut envoyer fichiers et textes, et voir le
presse-papiers de l'ordinateur.

## Écran & contrôle

Deux appareils appairés, deux gestes :

```bash
orbit screen --peer Bravo --control     # depuis le terminal
```

ou, dans la fenêtre : **Écran & contrôle** ▸ l'appareil ▸ « Demander l'écran ».
L'autre côté reçoit une feuille « *Bravo veut voir ton écran* » et choisit
d'accepter, avec ou sans le contrôle. Tant que le partage dure, un bandeau
« ● Écran partagé » reste visible, et « Arrêter » coupe tout, d'un côté comme de
l'autre.

* **Partage** : capture PNG de l'écran (`screencapture` sur macOS, PowerShell sur
  Windows, `gnome-screenshot`/`grim`/`import` sur Linux), réduite à 960 px de large, et
  envoyée **dans le canal déjà chiffré** — aucun port de plus, rien en clair.
* **Contrôle** : les coordonnées sont normalisées, donc un Mac Retina pilote un
  PC 1080p sans décalage. L'injection passe par CoreGraphics (macOS), `user32`
  (Windows) ou XTest/`xdotool` (Linux), via `ctypes` : aucune dépendance.
* **Son** : case « Son » au moment d'accepter (et curseur « Son » côté
  navigateur). Par ADB, pas de son depuis un Android (limite d'Android, affichée
  telle quelle) ; l'application **Orbit Cast** transporte le son, elle. Sur macOS la capture est
  **native** (CoreAudio via `ctypes`, aucun ffmpeg à installer) ; le son du
  système demande un pilote de bouclage (BlackHole/Loopback), une limite d'Apple.
  Windows et Linux passent par `ffmpeg`/`parec`.
* **Wayland** : le contrôle utilise `ydotool` (ou `wtype` pour le clavier seul) —
  plus besoin d'une session X11.
* **Téléphone** : la section « Écran » de l'interface web montre l'écran en
  direct, sans rien installer. Un navigateur ne peut pas injecter d'événements
  dans son propre système (iOS/Android l'interdisent), mais il peut **piloter un
  Android** branché sur l'ordinateur : coche « Contrôle » puis touche l'image.
* **Fluidité** : 15 images/s par défaut (jusqu'à 30), et un miroir **H.264** pour
  Android dès que `ffmpeg` est là (`screenrecord` + décodage en PNG) — 15 à 30
  i/s contre ~5 en capture image par image. Orbit cherche `ffmpeg` dans le
  `PATH`, puis dans `~/.orbit/bin/` : y déposer un binaire suffit, sans toucher
  au système. La vue Écran et `orbit doctor` disent lequel des deux chemins est
  actif (« vidéo fluide (H.264) » ou « capture PNG »).
* **Synchro son / image** : chaque trame et chaque morceau de son portent l'heure
  de capture de l'appareil. Le spectateur apprend le décalage en regardant les
  trames, puis pose le son à l'instant exact de l'image ; un morceau en retard de
  plus de 350 ms est jeté plutôt que de laisser un décalage s'installer.
* **Son dans le navigateur** : les morceaux font 150 ms et sont joués en WebAudio,
  calés sur l'horloge des trames — un téléphone qui regarde un ordinateur entend
  donc aussi le son, en même temps qu'il peut le toucher.
* **Économies** : une trame identique n'est pas renvoyée, et la qualité baisse
  puis remonte toute seule selon la vitesse réelle du lien.
* **Accord explicite** : le contrôle exige le réglage `allow_remote_control`
  *et* la case cochée au moment d'accepter. Sinon, on regarde seulement.

Détail, protocole et limites : [docs/SCREEN.md](docs/SCREEN.md).

## Orbit Cast : l'Android sans options développeur

L'application **Orbit Cast** (`release/OrbitCast.apk`, 28 Ko) envoie l'écran, le
son et reçoit le tactile **sans ADB** : rien à activer dans les options
développeur, aucun câble, même au premier lancement. C'est le chemin des
applications de miroir grand public, en local et sans compte.

1. Installer l'APK une fois (par `adb install`, ou en touchant le fichier sur le
   téléphone).
2. Ouvrir Orbit Cast, toucher **Démarrer le partage**, accepter la demande
   d'Android, puis **Activer le contrôle tactile** (un interrupteur
   d'accessibilité, une seule fois).
3. Dans Orbit : vue **Écran** ▸ **Orbit Cast** ▸ **Chercher**, choisir le
   téléphone, saisir le code affiché, **Connecter l'écran**.

| Ce qui passe | Comment |
|---|---|
| image | H.264 30 i/s (`MediaProjection` + `MediaCodec`), 720 px de large |
| son | `AudioPlaybackCapture` 44,1 kHz mono, dans le même flux que l'image |
| tactile | `AccessibilityService.dispatchGesture` : appui, appui long, glissement, retour, accueil |
| texte | `ACTION_SET_TEXT` dans le champ actif ; barre « Retour / Accueil / Récentes » à côté de l'écran |
| batteries | exemption demandée une fois : le partage survit à la veille |
| appairage | code à six chiffres affiché sur le téléphone, vérifié à chaque connexion |
| écran immobile | le dernier groupe d'images est rejoué à la connexion : l'image arrive tout de suite |

![Orbit Cast dans Orbit](docs/captures/orbit-cast.png)

Détails, protocole et construction de l'APK : [docs/CAST.md](docs/CAST.md).

## Contrôler un téléphone Android par ADB, sans fil

Orbit pilote aussi un Android **comme scrcpy**, sans rien installer sur le
téléphone et **sans aucun câble** — quand on préfère ne rien installer : c'est
`adb`, déjà présent pour le développement, qui fait le travail en Wi-Fi.

Orbit pilote un Android **comme scrcpy**, sans rien installer sur le téléphone et
**sans aucun câble** : c'est `adb`, déjà présent pour le développement, qui fait
le travail — en Wi-Fi.

1. Sur le téléphone : **Paramètres ▸ À propos ▸ Numéro de build** (7 fois) pour
   activer les options développeur, puis **Options développeur ▸ Débogage sans
   fil** (Android 11+).
2. Dans « Débogage sans fil », touche **Associer avec un code** : le téléphone
   affiche une adresse `192.168.1.42:41234` et un **code à 6 chiffres**.
3. Dans Orbit, vue **Écran** ▸ **Ajouter un Android** (ou la section « Android
   sans fil » du navigateur) : **Chercher**, choisis le téléphone, saisis le
   code, **Appairer**. C'est fini — et c'est à refaire une seule fois.

Ensuite le téléphone apparaît dans la liste comme un appareil, avec son modèle,
même après un redémarrage d'Orbit : il est retenu et **reconnecté tout seul**
toutes les 30 secondes tant qu'il est sur le Wi-Fi. Clic droit ▸ **Voir
l'écran**, ▸ **Contrôler**, ▸ **Déconnecter sans fil**, ▸ **Oublier**.

```bash
orbit peers                                     # le téléphone y est, en « sans fil »
orbit screen --peer android:192.168.1.50:40002 --control
```

Ce qui passe par ADB, et rien d'autre :

| Geste | Commande | Remarque |
|---|---|---|
| découverte | `adb mdns services` | mDNS : téléphones en attente d'appairage ou déjà appairés |
| appairage | `adb pair host:port code` | le code à 6 chiffres affiché sur le téléphone |
| connexion | `adb connect host:port` | relancée seule quand le téléphone revient |
| image | `adb exec-out screencap -p` | PNG, réduit à la largeur demandée |
| appui | `adb shell input tap x y` | coordonnées normalisées → pixels réels |
| glisser | `adb shell input swipe x1 y1 x2 y2 ms` | appui long = même point, 800 ms |
| molette | `adb shell input roll 0 dy` | repli en glissement si Android < 8 |
| texte | `adb shell input text …` | espaces encodés `%s` |
| touches | `adb shell input keyevent …` | retour, accueil, volume, récentes… |

* **Depuis un autre téléphone** : l'interface web d'Orbit montre l'Android en
  direct, et le même panneau « Android sans fil » permet de l'appairer, de le
  reconnecter et de le piloter (case « Contrôle ») — sans application.
* **Câble en secours** : un Android ancien (ou un Wi-Fi qui bloque le mDNS) se
  branche une fois en USB, puis `adb tcpip 5555` le rend sans fil. On peut aussi
  taper l'adresse à la main dans la feuille « Ajouter un Android ».
* **Réglages** : l'ADB du téléphone exige déjà l'accord « Débogage sans fil », et
  Orbit n'y touche que si le contrôle est demandé. La case reste décochée par
  défaut ; « Oublier » coupe la liaison et efface le téléphone de la liste.
* **Image fluide** : avec `ffmpeg`, le miroir passe en H.264 (`screenrecord`) —
  15 i/s mesurés dans l'application, jusqu'à 30 ; sans lui, capture PNG. Le
  chemin utilisé est affiché (« vidéo fluide (H.264) » / « capture PNG »).
* **Diagnostic** : `orbit doctor` affiche `Android vidéo`, `Android (ADB)` et `Android sans fil`
  (téléphones connectés, état de la découverte mDNS). Orbit trouve `adb` dans le
  `PATH`, dans le SDK macOS/Linux ou, sur Windows, dans
  `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe`.
* **Fichiers, presse-papiers, notifications** continuent de passer par le réseau
  Orbit entre appareils appairés ; ADB ne sert qu'à l'écran et au contrôle.

![Android sans fil dans Orbit](docs/captures/android-sans-fil.png)

## Ligne de commande

```text
orbit app                      ouvre l'application de bureau
orbit start                    démon + interface web (sans fenêtre)
orbit devices                  liste les appareils
orbit clip "un texte"          envoie un texte à tous les appareils
orbit send film.mp4 --to Pixel envoie un fichier
orbit notify "Réunion" "Salle 3"  envoie une notification
orbit handoff https://…        ouvre un lien sur l'autre appareil
orbit screen                   demande l'écran d'un appareil appairé
orbit web                      crée un lien invité
orbit status                   identité, ports, appairages
```

## Fabriquer une application autonome

L'application se construit sur **chaque** système (une compilation par OS, il n'y
a pas de compilation croisée) :

```bash
packaging/build.sh
# → macOS   : dist/Orbit.app      (double-clic, Intel + Apple Silicon)
# → Windows : dist/Orbit/Orbit.exe
# → Linux   : dist/Orbit/Orbit
```

La recette [packaging/orbit.spec](packaging/orbit.spec) utilise PyInstaller et
embarque Python, Tk et l'interface web : le résultat est un paquet de ~55 Mo qui
n'a besoin de rien d'autre sur la machine.

Sur macOS, la compilation est **universelle** :

```bash
ORBIT_ARCH=universal2 packaging/build.sh     # un seul bundle, deux architectures
lipo -info dist/Orbit.app/Contents/MacOS/Orbit
# → x86_64 arm64
```

Pour Windows et Linux, la compilation se fait dans la CI
([.github/workflows/release.yml](.github/workflows/release.yml)), en parallèle :
`macos-14` (universal2), `windows-latest` (x64), `ubuntu-22.04` (x64), puis les
trois archives sont publiées avec un manifeste signé.

Les binaires ne sont pas signés : au premier lancement, macOS demande « Ouvrir
quand même » (Réglages ▸ Confidentialité et sécurité), Windows demande
« Informations complémentaires ▸ Exécuter ».

## Mises à jour

Orbit se met à jour tout seul, sans que le serveur ait besoin de faire confiance
au réseau : **le manifeste est signé en Ed25519, les archives sont vérifiées par
leur SHA-256**, et l'installation est faite par un assistant qui sauvegarde la
version précédente et sait revenir en arrière.

```bash
orbit update --check     # une version est-elle disponible ?
orbit update             # télécharger, vérifier, installer au prochain arrêt
orbit update --rollback  # revenir à la version sauvegardée
orbit keygen             # créer la paire de clés de publication
orbit release --version 1.2.0 --assets release --key ~/.orbit/update-keys.json
```

Côté interface : une vérification silencieuse au démarrage puis toutes les six
heures, un lien « Mise à jour 1.2.0 disponible ↗ » dans la barre latérale, une
feuille avec les notes de version et un bouton **Installer et redémarrer**, et un
interrupteur dans les réglages.

Tout est décrit dans [docs/UPDATES.md](docs/UPDATES.md) : modèle de confiance,
cycle de publication, schéma du manifeste, assistant d'installation, retour
arrière, rotation de clé et dépannage.

## Comment ça marche

- **Découverte** : une balise UDP sur le réseau local, aucune configuration.
- **Session** : TCP, poignée de main X25519, HKDF-SHA256, puis ChaCha20-Poly1305
  avec un compteur de nonce par direction.
- **Appairage** : un code à six chiffres dérivé de la clé partagée, comparé à
  l'œil. Ensuite les appareils se reconnaissent par leur clé publique.
- **Transferts** : morceaux de 192 Ko, empreinte SHA-256 vérifiée, écriture dans
  un fichier temporaire puis renommage — pas de fichier corrompu.

Détail complet : [docs/PROTOCOL.md](docs/PROTOCOL.md).

L'application de bureau et l'interface web sont deux vues du **même nœud** : la
fenêtre Tk et la page `http://127.0.0.1:47802` parlent au même moteur, dans le
même processus.

## Ce qui marche où

| Fonction | macOS | Windows | Linux | Téléphone |
|---|---|---|---|---|
| Fenêtre native | ✅ | ✅ | ✅ | — |
| Presse-papiers universel | ✅ | ✅ | ✅ (X11 + Wayland) | ✅ navigateur |
| Envoi de fichiers | ✅ | ✅ | ✅ | ✅ navigateur |
| Notifications | ✅ | ✅ | ✅ (`notify-send`) | ✅ navigateur |
| Handoff (ouvrir un lien) | ✅ | ✅ | ✅ | — |
| Clavier distant | ✅ | ✅ | ✅ (`xdotool`/`wtype`) | ✅ navigateur |
| Partage d'écran | ✅ `screencapture` | ✅ PowerShell | ✅ `grim`/`import`/`scrot` | ✅ navigateur (lecture) |
| Son pendant le partage | ✅ CoreAudio natif | ✅ `ffmpeg` | ✅ `parec`/`arecord` | — |
| Contrôle d'appareil | ✅ CoreGraphics | ✅ `user32` | ✅ X11 et **Wayland** (`ydotool`) | — |
| Contrôle d'un Android | ✅ ADB sans fil, ou Orbit Cast | ✅ ADB sans fil, ou Orbit Cast | ✅ ADB sans fil, ou Orbit Cast | ✅ appairage et appuis |
| Son d'un Android | ✅ Orbit Cast | ✅ Orbit Cast | ✅ Orbit Cast | ✅ navigateur |
| Batterie des appareils | ✅ | ✅ | ✅ | — |

Sur macOS, le partage d'écran demande l'autorisation **Enregistrement de
l'écran**, le contrôle l'autorisation **Accessibilité**, et le son l'autorisation
**Microphone**. `orbit doctor` dit exactement ce qui manque ; sans ces
autorisations, le reste d'Orbit continue de fonctionner. Sur Linux, `ydotool`
(Wayland) ou `xdotool` (X11) pour le contrôle, `grim` pour la capture, `parec`
pour le son.

**Les téléphones passent par le navigateur** : iOS interdit à une application de
lire le presse-papiers en arrière-plan ; aucun des deux systèmes ne laisse une
application voir l'écran d'une autre. Le lien invité donne les transferts et le
texte, sans installation — et, pour un Android branché en USB sur l'ordinateur,
l'écran et le contrôle en plus (ADB).

## Sécurité

- Aucune donnée ne quitte le réseau local ; pas de serveur, pas de télémétrie.
- ChaCha20-Poly1305 avec clés éphémères par session ; identité vérifiée à
  l'appairage ; trame rejouée ou falsifiée = session fermée.
- L'interface écoute sur le réseau local mais exige un jeton ; le jeton invité ne
  permet que d'envoyer des fichiers et des textes.
- Le code cryptographique est du Python pur, vérifié contre les vecteurs des
  RFC 7748 et 8439 **et** contre OpenSSL (`tests/test_crypto.py`).

Aucun audit externe : Orbit est un outil personnel pour un réseau de confiance,
pas un VPN.

## Performances

Le chiffrement est en Python pur pour tenir la promesse « zéro dépendance » :
environ **1 Mo/s**. Si le module `cryptography` est présent, Orbit l'utilise
automatiquement et dépasse les **100 Mo/s** (346 Mo/s mesurés ici). Sur un Mac :

```bash
pip install cryptography
```

## Tests

```bash
python3 -m unittest discover -s tests -v     # 153 tests
```

- `test_crypto.py` — vecteurs RFC, rejet de falsification, blocs ChaCha20.
- `test_transport.py` — découverte, poignée de main, appairage, anti-rejeu.
- `test_integration.py` — deux nœuds complets : appairage, presse-papiers dans les
  deux sens, fichier de 420 Ko comparé octet par octet, notifications, clavier,
  API HTTP, jeton invité, oubli d'un appareil.
- `test_qr.py` — générateur de QR code (recoupé avec `segno` et `python-qrcode`,
  55 codes décodés par OpenCV).
- `test_web_ui.py` — cohérence HTML/JS/CSS : identifiants, ressources, CSP.
- `test_ed25519.py` — courbe, vecteurs RFC 8032, signatures identiques à OpenSSL,
  rejet des points d'ordre faible.
- `test_screen.py` — trames PNG, demande et refus, contrôle non autorisé,
  partage désactivé, trames figées non renvoyées, son négocié et transporté,
  `ydotool`/`wtype`/`xdotool`, API HTTP et visionneuse web
  (`tests/real_screen_check.py` fait la même chose en vrai : capture réelle, son
  réel capturé et joué, mouvement de souris réellement injecté).
- `test_cast.py` — Orbit Cast : un **faux téléphone** (deux ports, code, paquets
   estampillés) vérifie l'appairage, l'image, le son et les gestes ; un vrai
  ffmpeg décode un flux H.264 généré pour l'occasion.
- `test_android.py` — Android : un **faux `adb`** journalise les commandes et
  répond comme un Pixel 7 en USB et un Pixel 8 **sans fil** (`devices`, `mdns
  services`, `pair`, `connect`, `disconnect`, `wm size`, `screencap`) ;
  découverte mDNS, appairage avec code (bon et mauvais), connexion, session
  d'écran et contrôle sur l'appareil sans fil, appui/glisser/texte/touches avec
  les coordonnées réellement envoyées, refus sans contrôle, appareil non
  autorisé, déconnexion qui garde le téléphone, reconnexion, oubli, mémoire entre
  deux lancements, et panneau « Android sans fil » du web.
- `test_config.py` — réglages par défaut (15 i/s, 960 px) et migration unique
  des anciennes valeurs, sans écraser un choix explicite.
- `test_sync.py` — horloge média, aberration ignorée, son en avance / à l'heure /
  en retard (jeté), conversion en millisecondes.
- `test_video.py` — découpage du flux PNG en morceaux de 7 octets, en-tête IHDR,
  faux `ffmpeg`, arrêt propre, commande `screenrecord` et taille du flux ; avec
  un vrai `ffmpeg` (`ORBIT_TEST_FFMPEG`), un flux H.264 réel est décodé en PNG
  (324×720).
- `test_updater.py` — comparaison de versions, manifeste signé (et falsifié),
  empreinte d'archive, rejet du zip-slip et des liens qui sortent de l'archive,
  bascule réelle d'un bundle avec sauvegarde et retour arrière.

## Structure

```text
orbit/
├── bin/orbit              lanceur sans installation
├── packaging/             recette PyInstaller, build.sh, clé publique de MAJ
├── .github/workflows/     tests (matrice) et release (3 OS + manifeste signé)
├── orbit/
│   ├── app.py             fenêtre native (Tk) : la vraie application
│   ├── cli.py             ligne de commande
│   ├── config.py          identité, réglages, appareils de confiance
│   ├── crypto.py          X25519, HKDF, ChaCha20-Poly1305 (pur Python)
│   ├── ed25519.py         signatures Ed25519 (pur Python, RFC 8032)
│   ├── discovery.py       balises UDP
│   ├── protocol.py        canal chiffré et tramé
│   ├── node.py            presse-papiers, fichiers, notifications, clavier
│   ├── clipboard.py       surveillance du presse-papiers système
│   ├── httpserver.py      API locale + SSE + page invitée
│   ├── system.py          intégration macOS / Windows / Linux
│   ├── screen.py          capture d'écran (3 systèmes) et trames PNG
│   ├── android.py         téléphone Android via ADB (image, appuis, touches)
│   ├── control.py         souris et clavier injectés (ctypes, Wayland)
│   ├── audio.py           son : capture et lecture, morceaux WAV
│   ├── sync.py            alignement du son sur l'image (horloge de l'hôte)
│   ├── video.py           H.264 -> PNG (screenrecord + ffmpeg), fluide
│   ├── audio_native.py    capture CoreAudio native (macOS, ctypes)
│   ├── updater.py         manifeste signé, vérification, assistant de bascule
│   ├── qr.py              QR codes sans dépendance
│   └── web/               interface web (même design, pour les téléphones)
├── docs/PROTOCOL.md       spécification du protocole
├── docs/UPDATES.md        système de mise à jour (confiance, publication, rollback)
├── docs/SCREEN.md         partage d'écran et contrôle d'appareil
└── tests/                 153 tests, unitaires et de bout en bout
```

## Limites connues

- iOS et Android ne peuvent pas exécuter Orbit en arrière-plan : le navigateur
  est le chemin prévu, il faut garder l'onglet ouvert.
- La découverte UDP ne traverse pas les sous-réseaux ni les Wi-Fi publics qui
  isolent les clients ; la connexion manuelle par `adresse:port` reste possible.
- Le clavier distant écrit dans l'application au premier plan ; Orbit n'enregistre
  ni les frappes ni les écrans.
- Le son du **système** sur macOS demande un pilote de bouclage (BlackHole ou
  Loopback) : le microphone, lui, est capturé nativement. Le navigateur voit
  l'écran et peut piloter un Android par appuis, mais ne reçoit pas le son.
- Le contrôle d'un Android passe par ADB : il faut activer le **débogage sans
  fil** et appairer le téléphone une fois avec son code. Un Wi-Fi qui isole les
  clients (réseau public, « AP isolation ») empêche la découverte mDNS : on
  saisit alors l'adresse `host:port` à la main. ADB n'envoie pas de son, ne gère
  pas le multitouch à deux doigts, et son débit d'image dépend du Wi-Fi (≈ 2 à
  10 images/s, largement assez pour lire et piloter).
- Les binaires ne sont pas signés avec un certificat Apple/Microsoft et ne sont
  pas notarisés : seule la mise à jour est cryptographiquement vérifiée, pas le
  premier téléchargement. Pour une distribution large, ajouter une signature de
  code (Developer ID + notarisation, Authenticode) au workflow de release.
- La mise à jour automatique remplace le dossier de l'application : elle est
  refusée quand Orbit tourne depuis les sources (`orbit app`), cas où il faut
  `git pull` ou `pip install --upgrade`.

## Licence

MIT. Orbit n'a aucun lien avec Apple ; les marques citées servent uniquement à
expliquer à quoi chaque fonction correspond.
