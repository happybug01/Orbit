#!/bin/sh
# Construit Orbit Cast.apk : ressources, Java, dex, alignement, signature.
#
# Aucun Gradle : uniquement les outils du SDK Android (aapt2, d8, zipalign,
# apksigner) et un JDK. Le résultat est un APK signé, installable par
# « adb install » ou en touchant le fichier sur le téléphone.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
SDK=${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}
BUILD_TOOLS=${BUILD_TOOLS:-$SDK/build-tools/36.1.0}
ANDROID_JAR=${ANDROID_JAR:-$SDK/platforms/android-36/android.jar}
OUT=${OUT:-$HERE/../release/OrbitCast.apk}
VERSION_NAME=${VERSION_NAME:-1.1.1}
VERSION_CODE=${VERSION_CODE:-3}

if [ -z "${JAVA_HOME:-}" ]; then
    if [ -d "/Applications/Android Studio.app/Contents/jbr/Contents/Home" ]; then
        JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
    else
        JAVA_HOME=$(/usr/libexec/java_home 2>/dev/null || true)
    fi
fi
[ -n "${JAVA_HOME:-}" ] || { echo "JDK introuvable (définissez JAVA_HOME)" >&2; exit 1; }
export JAVA_HOME
export PATH="$JAVA_HOME/bin:$PATH"

[ -f "$ANDROID_JAR" ] || { echo "android.jar introuvable : $ANDROID_JAR" >&2; exit 1; }
[ -x "$BUILD_TOOLS/aapt2" ] || { echo "build-tools introuvables : $BUILD_TOOLS" >&2; exit 1; }

rm -rf "$HERE/build"
mkdir -p "$HERE/build/gen" "$HERE/build/classes" "$HERE/build/dex" "$(dirname "$OUT")"

echo "→ ressources"
"$BUILD_TOOLS/aapt2" compile --dir "$HERE/res" -o "$HERE/build/res.zip"
"$BUILD_TOOLS/aapt2" link \
    -o "$HERE/build/base.apk" \
    -I "$ANDROID_JAR" \
    --manifest "$HERE/AndroidManifest.xml" \
    --auto-add-overlay -R "$HERE/build/res.zip" \
    --java "$HERE/build/gen" \
    --min-sdk-version 29 \
    --target-sdk-version 35 \
    --version-code "$VERSION_CODE" \
    --version-name "$VERSION_NAME"

echo "→ java"
find "$HERE/src" "$HERE/build/gen" -name '*.java' > "$HERE/build/sources.txt"
javac -nowarn -source 11 -target 11 -classpath "$ANDROID_JAR" \
    -d "$HERE/build/classes" @"$HERE/build/sources.txt" 2>&1 | grep -v 'bootstrap class path' || true
[ -n "$(find "$HERE/build/classes" -name '*.class' | head -1)" ] || { echo "compilation vide" >&2; exit 1; }

echo "→ dex"
find "$HERE/build/classes" -name '*.class' > "$HERE/build/classes.txt"
"$BUILD_TOOLS/d8" --lib "$ANDROID_JAR" --min-api 29 --output "$HERE/build/dex" @"$HERE/build/classes.txt"

echo "→ assemblage"
(cd "$HERE/build/dex" && zip -q "$HERE/build/base.apk" classes.dex)
"$BUILD_TOOLS/zipalign" -f 4 "$HERE/build/base.apk" "$HERE/build/aligned.apk"

echo "→ signature"
KEYSTORE=${KEYSTORE:-$HERE/keystore.jks}
KEYSTORE_PASS=${KEYSTORE_PASS:-}
if [ -z "$KEYSTORE_PASS" ]; then
    echo "KEYSTORE_PASS requis pour signer l'APK (ne pas le publier)." >&2
    exit 1
fi
if [ ! -f "$KEYSTORE" ]; then
    keytool -genkeypair -keystore "$KEYSTORE" -alias orbit -keyalg RSA -keysize 2048 \
        -validity 10000 -storepass "$KEYSTORE_PASS" -keypass "$KEYSTORE_PASS" \
        -dname "CN=Orbit Cast, O=Orbit, C=FR" >/dev/null 2>&1
fi
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-pass "pass:$KEYSTORE_PASS" \
    --key-pass "pass:$KEYSTORE_PASS" --out "$OUT" "$HERE/build/aligned.apk"
"$BUILD_TOOLS/apksigner" verify --print-certs "$OUT" | head -3
ls -lh "$OUT"
