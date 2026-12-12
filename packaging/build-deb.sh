#!/bin/bash
# usage: packaging/build-deb.sh [version]   (a leading "v" is stripped)
set -euo pipefail
cd "$(dirname "$0")/.."
V="${1:-0.1.0}"; V="${V#v}"
R="build/gatalog_${V}_all"
rm -rf build
mkdir -p "$R/usr/share/icons/hicolor/scalable/apps" "$R/DEBIAN" "$R/usr/lib/gatalog" "$R/usr/bin" "$R/usr/share/applications" "$R/usr/share/mime/packages"
cp -r gatalog main.py "$R/usr/lib/gatalog/"
find "$R" -name __pycache__ -prune -exec rm -rf {} +
printf '#!/bin/sh\nexec /usr/bin/python3 /usr/lib/gatalog/main.py "$@"\n' > "$R/usr/bin/gatalog"
chmod 755 "$R/usr/bin/gatalog"
mkdir -p "$R/usr/share/doc/gatalog"; cp LICENSE "$R/usr/share/doc/gatalog/copyright"
cp gatalog/icons/org.gatalog.Gatalog.svg gatalog/icons/gatalog-ctf.svg "$R/usr/share/icons/hicolor/scalable/apps/"
cp packaging/org.gatalog.Gatalog.desktop "$R/usr/share/applications/"
cp packaging/org.gatalog.Gatalog.xml "$R/usr/share/mime/packages/"
sed "s/@VERSION@/$V/" packaging/control > "$R/DEBIAN/control"
find "$R" -type d -exec chmod 755 {} +
find "$R/usr" -type f ! -perm -u+x -exec chmod 644 {} +
chmod 755 "$R/usr/lib/gatalog/main.py"
fakeroot dpkg-deb --build "$R" build/
echo "built build/gatalog_${V}_all.deb"
