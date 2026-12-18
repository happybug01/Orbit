# Écran, son & contrôle

Trois choses que l'écosystème Apple fait entre ses propres appareils, et
qu'Orbit fait entre **macOS, Windows, Linux et le navigateur d'un téléphone** :
voir l'écran de l'autre, **entendre son son**, et **le piloter** à la souris et
au clavier — y compris **un téléphone Android**, branché en USB, piloté depuis
l'ordinateur ou depuis un autre téléphone.

![La vue Écran d'Orbit](captures/ecran.png)

---

## 1. Ce qu'on peut faire

| Geste | Résultat |
|---|---|
| « Demander l'écran » | l'autre appareil reçoit une demande ; rien n'est capturé avant son accord |
| Demande acceptée | son écran s'affiche dans la vue **Écran** (ou dans le navigateur d'un téléphone) |
| Case « Son » | le microphone de l'autre appareil arrive ici, en direct |
| Souris dans la trame | déplace le pointeur là-bas, clique, glisse, fait défiler |
| Boutons ⌘C, ⌘V, ⏎, Tab, Échap… | envoie le raccourci à l'appareil distant |
| Champ de texte | tape un texte qui apparaît dans l'application au premier plan, là-bas |
| « Arrêter » (n'importe quel côté) | coupe immédiatement écran, son et contrôle |
| Bandeau « ● Écran partagé » | rappelle à tout moment qu'on partage |

Rien n'est accordé par défaut : le **contrôle** exige le réglage
`allow_remote_control` *et* la case cochée dans la feuille d'acceptation ; le
**son** exige `share_audio` et sa propre case.

## 2. La capture d'écran

Aucune dépendance Python. Chaque système fournit un outil, Orbit l'appelle et
récupère une image PNG :

| Système | Outil | Remarque |
|---|---|---|
| macOS | `screencapture` | autorisation **Enregistrement de l'écran** |
| Windows | PowerShell + `System.Drawing` | aucune autorisation particulière |
| Linux | `grim` (Wayland), `gnome-screenshot`, `import`, `scrot`, `spectacle`, `xwd` | le premier trouvé |

L'image est réduite à `screen_max_width` pixels de large (1024 par défaut) puis
envoyée **dans le canal chiffré existant** : X25519 + ChaCha20-Poly1305, le même
que le presse-papiers. Aucun port de plus, rien en clair.

### Trois économies qui changent tout

1. **Trame identique = rien à envoyer.** Chaque image est résumée (BLAKE2b) :
   un écran immobile ne consomme plus rien du tout, seule une trame de présence
   part toutes les deux secondes.
2. **Qualité adaptative.** Si « capture + envoi » dépasse le rythme demandé, la
   largeur baisse de 15 % par trame jusqu'à 480 px ; elle remonte quand la
   machine respire. Sur ce Mac : de 0,8 à 1,2 image/s sans réglage.
3. **Une capture à la fois.** La boucle ne s'empile jamais : elle ralentit au
   lieu de prendre du retard.

## 3. Le son

| Rôle | macOS | Windows | Linux |
|---|---|---|---|
| capture | **CoreAudio natif** (`orbit/audio_native.py`, ctypes + AudioQueue) puis `ffmpeg`/`sox` | `ffmpeg` (dshow) puis `sox` | `parec`, `pw-record`, `arecord`, `ffmpeg` |
| lecture | `afplay` | PowerShell `SoundPlayer` | `paplay`, `aplay`, `ffplay` |

Point important : **macOS n'a pas de capture du son du système sans pilote
virtuel.** Orbit capture donc le microphone **nativement**, sans rien installer
(CoreAudio `AudioQueue` via `ctypes`, exécuté dans un processus séparé pour
qu'une erreur ne puisse pas emporter l'application). Pour le son du système,
ajoute BlackHole ou Loopback et nomme-le dans `audio_source` — Orbit le
détecte et l'utilise automatiquement.

Le flux : PCM 16 bits mono 16 kHz, découpé en morceaux WAV de **0,15 s**
(4,8 Ko), envoyés dans le canal chiffré, puis joués par le lecteur du système ou,
dans le navigateur, par **WebAudio**. La file est **courte** : en direct, on jette
un morceau plutôt que de prendre du retard.

### Synchro son / image

Chaque trame et chaque morceau portent l'heure de capture de l'appareil (la même
horloge pour les deux). Le spectateur apprend le décalage entre cette horloge et
la sienne en regardant arriver les trames (moyenne lissée, une mesure aberrante
ne casse rien), puis :

* un morceau **à l'heure** est joué tout de suite (en WebAudio : à
  `currentTime + retard` près) ;
* un morceau **en avance** attend, au plus 0,6 s ;
* un morceau **en retard** de plus de **0,35 s** est jeté — mieux vaut un trou
  qu'un décalage qui s'installe.

Le module `orbit/sync.py` porte ce calcul (8 tests) ; l'état de session expose
`sync.delay_ms` (retard appliqué) et `sync.dropped`, affichés dans la vue Écran.
Le son du navigateur est calé **sur l'image affichée**, pas sur l'heure d'arrivée.

## 4. Le contrôle

| Système | Mécanisme | Autorisation |
|---|---|---|
| macOS | `CGEventPost` (CoreGraphics) | **Accessibilité** |
| Windows | `user32` : `mouse_event`, `keybd_event` | aucune |
| Linux X11 | `xdotool`, ou XTest (`libXtst`) | — |
| Linux **Wayland** | **`ydotool`** (pointeur + clics + clavier), `wtype` (texte et combinaisons) | `ydotool` passe par `/dev/uinput` |

Sous Wayland, `XTest` n'existe pas : Orbit le sait, choisit `ydotool` quand il
est là, `wtype` quand seul le clavier est possible, et **le dit** au lieu de faire
semblant (`orbit doctor`, ligne d'état de la vue Écran). Les coordonnées sont
normalisées (0 → 1), donc un Mac Retina pilote un PC 1080p sans décalage.

### Android, par ADB et sans fil

![Android sans fil dans Orbit](captures/android-sans-fil.png)

Un téléphone Android est un appareil de plus dans Orbit : `android:<série>`,
avec son modèle. Il n'existe pas de canal réseau entre Orbit et lui, et il n'en
faut pas — `adb` fait tout, en local, exactement comme scrcpy. Et **tout se fait
sans fil** : Android 11+ annonce son débogage en mDNS, Orbit le découvre,
l'appaire avec le code affiché, puis s'y connecte.

| Besoin | Commande | Détail |
|---|---|---|
| découverte | `adb mdns services` | `_adb-tls-pairing._tcp` (en attente) et `_adb-tls-connect._tcp` (appairé) |
| appairage | `adb pair host:port code` | code à 6 chiffres ; « Successfully paired » |
| connexion | `adb connect host:port` | relancée seule toutes les 30 s si le téléphone est connu |
| appareils | `adb devices -l` | état `device`, `unauthorized`, `offline` |
| taille réelle | `adb shell wm size` | `Override size` prioritaire |
| vidéo fluide | `adb exec-out screenrecord --output-format=h264 -` → `ffmpeg` | 15 à 30 i/s, une trame de retard |
| image (repli) | `adb exec-out screencap -p` | PNG, réduit au plus grand côté |
| appui | `adb shell input tap x y` | `x = round(nx × (largeur − 1))` |
| appui long | `adb shell input swipe x y x y 800` | même point, 800 ms |
| glisser | `adb shell input swipe x1 y1 x2 y2 ms` | durée = vitesse du geste |
| molette | `adb shell input roll 0 dy` | repli en glissement (Android < 8) |
| texte | `adb shell input text 'bonjour%stoi'` | espaces en `%s`, `'` échappé |
| touches | `adb shell input keyevent KEYCODE_*` | retour, accueil, volume, récentes, lecture |

Le téléphone appairé est **retenu** dans les réglages (`android_wireless`), avec
son nom et son adresse. Au démarrage puis toutes les 30 secondes, Orbit tente
`adb connect` sur ceux qui ne répondent plus : un téléphone qui revient sur le
Wi-Fi se rebranche tout seul. S'il est absent, il reste dans la liste en « hors
ligne », avec un bouton **Connecter**. « Déconnecter sans fil » coupe la liaison
mais garde l'appairage ; « Oublier » efface les deux.

Les trames ADB alimentent **la même vue Écran** que le réseau : même rendu, même
bandeau, même bouton « Arrêter », et `screen_state.role = "viewer"`. Une trame
identique n'est pas renvoyée (empreinte BLAKE2b), donc un écran immobile ne
consomme rien. Le contrôle n'est actif que si la case « Contrôle » a été cochée
au moment de la demande ; sinon les appuis sont refusés, côté nœud comme côté
web. Si le port du débogage sans fil a changé, `screen.request` retente une
connexion avant d'échouer.

![Miroir Android en H.264, 14 i/s](captures/ecran-android-h264.png)

Pour la vidéo, deux chemins : si **`ffmpeg`** est présent (`brew install ffmpeg`,
ou un binaire posé dans `~/.orbit/bin/ffmpeg`), Orbit lance `screenrecord` et
décode le H.264 au fil de l'eau — **15 à 30 images/s**, latence d'une trame. Sans
lui, Orbit garde `screencap` (PNG, ~5 i/s) et le dit (`orbit doctor`,
`android_mode`). Le flux est relancé seul avant la limite de 180 s de
`screenrecord` ; s'il meurt deux fois sans donner d'image (débogage refusé,
`ffmpeg` cassé), la session **repasse toute seule en capture PNG** au lieu de
tourner à vide. L'état expose `android_stream_ready` / `android_stream_reason`,
`android.stream` et `android_mode` (`h264` ou `png`).

Ce qu'ADB **ne** fait pas : **pas de son** — `screenrecord` n'enregistre pas
l'audio et `adb shell` n'expose aucun flux audio ; c'est une limite d'Android, et
Orbit l'affiche au lieu de faire semblant. Pas de multitouch à deux doigts non
plus, et la latence dépend du Wi-Fi. Pour le son — et pour se passer des options
développeur — c'est **Orbit Cast** ci-dessous.

### Orbit Cast : sans ADB, avec le son

![L'écran du téléphone dans Orbit, par Orbit Cast](captures/ecran-cast.png)

![L'application Orbit Cast sur le téléphone](captures/orbit-cast-phone.png)

L'application `release/OrbitCast.apk` fait le même travail sans `adb` : un code à
six chiffres, deux ports TCP, et Android demande lui-même son accord pour la
capture d'écran, le son et l'accessibilité. Rien dans les options développeur,
aucun câble, même la première fois.

| Ce qui passe | Détail |
|---|---|
| image | `MediaProjection` → `VirtualDisplay` → `MediaCodec` H.264, 30 i/s, jusqu'à 720 px de large |
| son | `AudioPlaybackCapture` 44,1 kHz mono, même flux, même horloge que l'image |
| tactile | `AccessibilityService.dispatchGesture` : appui, appui long, glissement, retour, accueil |
| texte | `text <base64>` → `ACTION_SET_TEXT` sur le champ actif |
| batterie | exemption Android demandée par l'application, état affiché |
| appairage | `ORBIT1 <code>` puis `OK <largeur> <hauteur> <taux> <canaux>` |
| écran immobile | dernier GOP rejoué à la connexion, pour afficher tout de suite |

Sous l'écran, une barre apparaît pendant une session Android : **Retour**,
**Accueil**, **Récentes**, **Notifications** et un champ « Écrire sur le
téléphone ». Le navigateur a les mêmes boutons (`control.send` avec `back`,
`home`, `key: [recents]` ou `text`).

Côté nœud, la session se comporte comme une session ADB (`role = "viewer"`,
`android_serial = "cast:<hôte>"`, `android_mode = "cast"`), sauf que
`allow_audio` est vrai et que le son est joué localement **et** publié pour le
navigateur (`/api/screen/audio`). Les gestes passent par le même
`send_control` : `click`, `down`/`up`, `scroll`, `key`, `back`, `home`.

Actions HTTP : `cast.scan` (liste les adresses qui écoutent) et `cast.connect`
(`host`, `code`, `control`, `width`). La feuille « Orbit Cast » et le panneau du
navigateur les utilisent ; l'adresse et le code sont retenus dans les réglages
(`cast_host`, `cast_code`).

Détails complets, protocole et construction de l'APK : [CAST.md](CAST.md).

Préparation, une seule fois : **Options développeur ▸ Débogage sans fil ▸
Associer avec un code**. `orbit doctor` affiche
`Android (ADB) : oui — 1/1 prêt(s) : Pixel 8 (device)`, `Android vidéo :
flux H.264 (ffmpeg)` puis `Android sans fil : 1 connecté(s) — découverte mDNS
prête`. Un Android plus
ancien, ou un Wi-Fi qui bloque le mDNS, peut être branché une fois en USB puis
passé en sans fil avec `adb tcpip 5555` ; l'adresse se saisit aussi à la main.

![Android sans fil dans le navigateur](captures/web-android.png)

Côté API locale, cinq actions : `android.discover`, `android.pair`
(`address`, `code`), `android.connect` (`address`), `android.disconnect` et
`android.forget` (`peer`). L'état `android` de `/api/state` expose `ready`,
`devices`, `known`, `pairing`, `connect` et `wireless`.

## 5. Depuis un téléphone, sans rien installer

L'interface web (`http://<ip>:47802`) a une section **Écran** : on choisit un
appareil connecté, « Demander l'écran », et l'image arrive en `<img>` rafraîchie
toutes les 110 ms depuis `/api/screen/frame`.

![La vue Écran dans le navigateur, avec le son](captures/web-son.png)

L'image est récupérée en `fetch` toutes les 110 ms (les en-têtes
`X-Orbit-At` / `X-Orbit-Seq` donnent l'heure de la trame), et le **son** arrive
par `/api/screen/audio` : des morceaux de 150 ms, joués en **WebAudio** à
l'instant calculé par la synchro. Un téléphone qui regarde un ordinateur a donc
l'image, le son et le tactile en même temps.

Un navigateur ne peut pas injecter d'événements dans son **propre** système
(iOS et Android l'interdisent, c'est la limite d'Apple et de Google, pas
d'Orbit) : voir suffit pour surveiller une machine. En revanche, il peut
**piloter un Android** : la case « Contrôle » de la section Écran envoie
`control.send` (`mode: "click"`, coordonnées normalisées) à chaque appui sur
l'image, et le nœud les traduit en `adb shell input tap`. On contrôle donc son
téléphone depuis l'ordinateur **ou depuis un autre téléphone**, sans rien
installer.

## 6. Le protocole ajouté

Deux types de messages, dans le canal déjà chiffré :

```json
{"t": "screen", "kind": "request", "control": true,  "audio": true}
{"t": "screen", "kind": "accept",  "control": true,  "audio": true}
{"t": "screen", "kind": "deny",    "reason": "refusé"}
{"t": "screen", "kind": "frame",   "seq": 12, "w": 1024, "h": 662,
 "scale": 1.0, "at": 1797509824.9, "data": "<PNG en base64>"}
{"t": "screen", "kind": "stop"}

{"t": "audio", "kind": "chunk", "seq": 4, "data": "<WAV en base64>"}
{"t": "audio", "kind": "stop"}

{"t": "control", "action": "move",   "x": 0.42, "y": 0.31}
{"t": "control", "action": "down",   "x": 0.42, "y": 0.31, "button": "left"}
{"t": "control", "action": "up",     "x": 0.42, "y": 0.31, "button": "left"}
{"t": "control", "action": "click",  "x": 0.5,  "y": 0.5,  "button": "right", "count": 1}
{"t": "control", "action": "scroll", "amount": -2}
{"t": "control", "action": "key",    "keys": ["cmd", "c"]}
{"t": "control", "action": "text",   "text": "bonjour"}
```

Règles appliquées par l'appareil qui partage : canaux appairés uniquement, une
seule session, contrôle seulement si accordé, son seulement si accordé et si la
capture existe, mouvements plafonnés à ~60/s, texte à 400 caractères, tout
journalisé dans l'activité.

## 7. Réglages

```json
{
  "settings": {
    "allow_screen_share": true,
    "allow_remote_control": false,
    "share_audio": true,
    "audio_source": "",
    "screen_max_width": 1024,
    "screen_fps": 2.5
  }
}
```

* `audio_source` : nom du périphérique d'entrée (BlackHole, « Stereo Mix »,
  `@DEFAULT_MONITOR@`…) ; vide = choix automatique ;
* `screen_max_width` et `screen_fps` : point de départ, la qualité s'adapte
  ensuite d'elle-même.

## 8. Ligne de commande et API

```bash
orbit screen --peer Bravo --control          # regarder (et piloter) depuis le terminal
orbit screen --seconds 10 --out /tmp/trame.png
orbit doctor                                 # capture, contrôle, son : ce qui manque, et pourquoi
```

```bash
curl -X POST -H "x-orbit-token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"action":"screen.request","peer":"<id>","control":false,"audio":true}' \
  http://127.0.0.1:47802/api/action

curl -H "x-orbit-token: $TOKEN" http://127.0.0.1:47802/api/screen/frame -o trame.png
```

## 9. Limites qui restent (et pourquoi)

- **Le son du système sur macOS** demande un pilote virtuel : c'est une
  restriction d'Apple, pas d'Orbit. Microphone : aucun problème, c'est natif.
- **Wayland** : le pointeur passe par `ydotool` ; sans lui, `wtype` ne fait que
  le clavier, et Orbit l'affiche clairement.
- **Le défilement sous Wayland** dépend de la version de `ydotool`
  (`wheel`/`scroll` détecté à l'exécution).
- **Le navigateur** ne peut pas piloter la machine qui l'affiche : aucun
  navigateur ne laisse injecter des événements système. Il peut en revanche
  piloter un Android par ADB (appuis et glissements), jamais en multitouch.
- **Android** demande le débogage USB activé et l'accord une fois donné sur le
  téléphone ; sans câble, le débogage sans fil (Android 11+) tient la connexion.
- **Le son du navigateur** demande un geste de l'utilisateur (règle des
  navigateurs) : il démarre au premier appui sur la page, pas avant.
- **Pas de son depuis un Android** : ADB ne transporte pas l'audio. Le son
  fonctionne entre macOS, Windows et Linux, et dans le navigateur.

## 10. Vérifications faites

- `tests/test_sync.py` (8 tests) et `tests/test_video.py` (10 tests) : horloge
  média et décision de lecture, découpage du flux PNG, faux `ffmpeg`, et — avec
  un vrai `ffmpeg` — un flux H.264 réel décodé en PNG 324×720.
- `tests/test_screen.py` (21 tests) : trames, refus, contrôle non autorisé,
  partage désactivé, trames figées non renvoyées, son négocié et transporté,
  son refusé sans capture, `ydotool`/`wtype`/`xdotool` (Wayland et X11), API
  HTTP, visionneuse web.
- `tests/test_android.py` (20 tests) : un **faux `adb`** (script Python qui
  journalise chaque commande et répond comme un Pixel 7) vérifie la liste des
  appareils, `wm size`, la capture PNG, les coordonnées réellement envoyées
  (`input tap 270 600` pour un appui à 25 % d'un écran 1080×2400), le glisser, le
  texte, les touches, la session d'écran complète avec contrôle, le refus sans
  contrôle, l'appareil non autorisé, et la case « Contrôle » du web.
- `tests/real_screen_check.py`, exécuté ici : capture réelle (900×582, 333 Ko),
  trames reçues par le canal chiffré, **morceaux audio réels**
  capturés par CoreAudio et reçus, **lecture réelle** via `afplay`, puis un
  mouvement de souris **réellement injecté** — le pointeur est arrivé à
  `(640, 414)`, la moitié de l'écran.
