# Protocole Orbit

Version `orbit/1`. Tout se passe sur le réseau local, sans serveur.

## 1. Découverte

Chaque nœud écoute en UDP sur `47801` (`SO_REUSEADDR`) et diffuse toutes les 3
secondes une balise JSON, en broadcast (`255.255.255.255`) et en boucle locale :

```json
{
  "magic": "orbit/1",
  "t": "beacon",
  "id": "3f2a…",              // identifiant permanent de l'appareil
  "name": "MacBook de Victor",
  "platform": "macos",
  "port": 47800,              // port TCP d'écoute
  "public_key": "9c1d…",      // X25519, 32 octets en hexadécimal
  "version": "1.0.0",
  "ts": 1797505544.66
}
```

Un appareil ignore ses propres balises. Une entrée disparaît après 12 secondes
sans balise. La balise ne contient aucun secret : elle sert seulement à
savoir qui est là et où frapper.

## 2. Transport

Une session est une connexion TCP vers `port` (47800 par défaut). Toutes les
trames sont préfixées par leur longueur sur 4 octets, en big-endian.

### 2.1 Poignée de main (en clair)

Chaque côté envoie d'abord un `hello` :

```json
{"magic": "orbit/1", "t": "hello", "id": "…", "name": "…", "platform": "…",
 "public_key": "…", "version": "1.0.0", "nonce": "…"}
```

Puis :

```text
shared   = X25519(privé_local, public_distant)          // 32 octets, non nul
transcript = tri_lexicographique(nonce_local, nonce_distant)
salt     = SHA-256(transcript)
okm      = HKDF-SHA256(ikm=shared, salt=salt, info="orbit-session-v1", 64)
k_low    = okm[0:32]     k_high = okm[32:64]
```

La clé d'émission dépend de l'ordre des identifiants : l'appareil dont l'`id`
est le plus petit émet avec `k_low` et reçoit avec `k_high`, l'autre fait
l'inverse. Les deux côtés savent ainsi, sans négociation supplémentaire, quelle
clé sert à quelle direction : deux flux indépendants, deux compteurs de nonce.

### 2.2 Trames chiffrées

```text
+----------------+----------------+----------------------------+
| longueur (u32) | nonce (12 o)   | chiffré + tag (16 o)       |
+----------------+----------------+----------------------------+
```

- chiffrement : ChaCha20-Poly1305 (RFC 8439), AAD = `orbit-frame-v1` ;
- nonce : 4 octets nuls suivis du compteur de la direction, en big-endian ;
- taille maximale : 32 Mio ;
- le destinataire refuse tout compteur qui n'est pas exactement le suivant :
  une trame rejouée est rejetée. Une trame falsifiée échoue sur le tag.

Une erreur d'authentification ferme la session ; il n'y a pas de reprise
silencieuse.

## 3. Appairage

À la première connexion, le pair n'est pas encore de confiance. Les deux côtés
affichent un code, calculé localement, jamais transmis :

```text
sas = HKDF-SHA256(shared, salt="orbit-pairing", info="orbit-sas-v1" || transcript, 8)
code = (sas[0:6] lu en big-endian) mod 1_000_000, sur 6 chiffres
```

L'utilisateur compare les deux écrans. Un homme du milieu obtiendrait deux
secrets différents, donc deux codes différents : la comparaison le trahit.

- `{"t":"pair-accepted"}` : l'autre côté enregistre la clé publique et passe en
  session de confiance. L'acceptation d'un seul côté suffit, puisque le code a
  été vérifié à l'œil.
- `{"t":"pair-rejected"}` : la connexion est fermée.
- Le refus ou l'expiration (180 s) ne laisse aucune trace de confiance.

Les clés de confiance sont stockées dans `~/.orbit/trusted.json`. Une clé
publique différente pour le même identifiant invalide l'appairage.

## 4. Messages

Après `{"t":"ready", "device": {…}}`, les messages suivants circulent :

| Type | Champs | Sens |
|---|---|---|
| `clipboard` | `kind`, `text`, `ts` | presse-papiers universel |
| `clipboard-request` | — | demande le presse-papiers du pair |
| `file-start` | `id`, `name`, `size`, `mime` | début de transfert |
| `file-chunk` | `id`, `data` (base64, 192 Kio max) | morceau |
| `file-end` | `id`, `sha256` | fin et empreinte |
| `file-abort` | `id` | annulation |
| `notify` | `title`, `body`, `ts` | notification |
| `handoff` | `url` | ouverture d'un lien |
| `input` | `kind` (`text`/`key`), `value` | clavier distant |
| `screen` | `kind` : `request`, `accept`, `deny`, `frame`, `stop` | partage d'écran et de son (voir ci-dessous) |
| `audio` | `kind` : `chunk`, `stop` | son de l'appareil partagé (WAV 0,15 s, horodaté) |
| `control` | `action` : `move`, `down`, `up`, `click`, `scroll`, `key`, `text` | contrôle d'appareil |
| `status` | `battery`, `hostname`, `os`, `ip` | état de l'appareil |
| `ping` / `pong` | `ts` | maintien de session |

Un transfert est accepté dans un fichier `.orbit-<id>.part`, vérifié par
SHA-256, puis renommé vers son nom final (suffixé `(1)`, `(2)`… en cas de
collision). Un nom de fichier est nettoyé de tout séparateur de chemin.

### 4.1 Partage d'écran

```
A (spectateur)                      B (hôte)
      {"screen":"request", "control":false, "audio":false} ──▶
                                        feuille d'acceptation
      ◀── {"screen":"accept", "control":false, "audio":false}
      ◀── {"audio":"chunk", seq, at, data}         (0,15 s, 16 kHz mono)
      ◀── {"screen":"frame", seq, w, h, scale, at, data}
      ◀── {"screen":"frame", …}                    (15 i/s par défaut)
      {"screen":"stop"} ──▶   ou   ◀── {"screen":"stop"}
      ◀── {"screen":"deny", "reason"}  (si refus, ou partage désactivé)
```

Une trame ne contient qu'un PNG en base64 : pas d'état partagé, donc une trame
perdue n'a aucune conséquence. `at` est l'heure de capture, sur l'horloge de
l'hôte ; les morceaux de son portent la même horloge (`{"t":"audio","kind":
"chunk","seq","at","data"}`), ce qui permet au spectateur de poser le son sur
l'image (voir `orbit/sync.py`). `scale` est le rapport entre la largeur de
l'image et celle de l'écran en points, ce qui permet de convertir un clic dans
l'image en coordonnées réelles, même si les deux écrans ont des tailles
différentes. Le spectateur ne peut ni demander plusieurs sessions, ni recevoir
les trames d'un autre appareil : l'hôte ne diffuse qu'à l'invité de la session.

### 4.2 Contrôle d'appareil

| Action | Champs | Effet |
|---|---|---|
| `move` | `x`, `y` (0 → 1) | déplace le pointeur |
| `down` / `up` | `x`, `y`, `button` | appui/relâchement (glisser-déposer) |
| `click` | `x`, `y`, `button`, `count` | clic simple ou double |
| `scroll` | `amount` | défilement (positif = bas) |
| `key` | `keys` : `["cmd","c"]` | combinaison de touches |
| `text` | `text` (400 caractères max) | saisie de texte |

L'hôte n'applique un `control` que si **quatre** conditions sont réunies : canal
appairé, session de partage active dont il est l'hôte, contrôle accordé, et même
identifiant d'appareil que l'invité. Les mouvements sont plafonnés à ~60 par
seconde, et chaque action est journalisée.

### 4.3 Téléphone Android (ADB, sans fil)

Un Android est un pair **local**, identifié `android:<numéro de série>` — en
sans-fil le numéro de série ADB est l'adresse `192.168.1.42:37035` — de transport
`adb` : aucun message ne traverse le réseau, et cette section ne change donc rien
au protocole. `screen.request` sur cet identifiant capture l'écran par
`adb exec-out screencap -p` dans une tâche du nœud, et les `control.send` reçus
(y compris depuis l'interface web, sur le même `/api/action`) deviennent des
`adb shell input …`. Les conditions restent les mêmes : contrôle demandé et
accordé, sinon `ValueError` → HTTP 409.

L'appairage sans fil se fait en trois commandes, derrière cinq actions HTTP :
`android.discover` (`adb mdns services`), `android.pair` (`address`, `code` →
`adb pair`), `android.connect` (`address` → `adb connect`), `android.disconnect`
et `android.forget` (`peer`). Les adresses appairées sont conservées dans
`settings.android_wireless` ; le nœud retente `adb connect` dessus toutes les 30
secondes et expose le résultat dans `state.android` (`ready`, `devices`,
`known`, `pairing`, `connect`, `wireless`).

## 5. Reconnexion

L'appareil dont l'identifiant est le plus petit est celui qui compose ; l'autre
ne fait qu'accepter. Une balise reçue d'un appareil de confiance déclenche une
tentative immédiate, puis une tentative toutes les 5 secondes tant qu'il est
visible. Une session inactive depuis 90 secondes est fermée et reconstruite.

## 6. API locale (HTTP)

L'interface écoute sur `47802`. Le jeton d'interface est exigé partout
(`?t=…`, en-tête `X-Orbit-Token` ou cookie) :

| Route | Rôle |
|---|---|
| `GET /api/state` | état complet (appareils, transferts, journal) |
| `GET /api/events` | flux SSE : `peers`, `transfer`, `activity`, `pairing`… |
| `POST /api/action` | `clipboard.push`, `file.send`, `notify.send`, `handoff.send`, `input.*`, `screen.request`, `screen.answer`, `screen.stop`, `control.send`, `android.discover`, `android.pair`, `android.connect`, `android.disconnect`, `android.forget`, `pair.confirm`, `peer.connect`, `peer.forget`, `settings.update`, `guest.link` |
| `GET /api/screen/frame` | dernière trame PNG, en-têtes `X-Orbit-At` et `X-Orbit-Seq` |
| `GET /api/screen/audio?since=N` | dernier morceau de son reçu après `N` (`{seq, at, wav}`), ou `204` |
| `POST /api/upload` | envoi d'un fichier brut vers un appareil |
| `GET /api/file/<id>` | récupération d'un fichier reçu |
| `GET /join?t=…` | page invitée (jeton séparé, portée limitée) |
| `POST /api/guest/upload` · `/api/guest/text` | envoi par un invité |

Un jeton invité ne peut ni lister les appareils, ni appairer, ni oublier un
appareil, ni lire le journal.
